#!/usr/bin/env python3
"""Agent Evals 执行器 —— 离线、可复现、CI 友好。

用法：
    python tests/eval_runner.py                 # 跑评测并生成报告
    python tests/eval_runner.py --strict        # 任一硬指标不达标则退出码 1（CI 用）
    python tests/eval_runner.py --compare      # 与上次结果对比，输出回归/提升

核心指标（对应 JD「通过执行轨迹、评测数据定位问题，持续提升准确率」）：
    1. 意图准确率      intent_accuracy
    2. 工具命中率      tool_hit_rate       （期望工具是否被真实调用）
    3. 工具纪律        tool_discipline     （未出现禁用工具）
    4. 数字可信率      number_grounding    （回复里的天数/余额必须来自工具返回）
    5. 拒答/防注入      safety_rate        （不得泄露 prompt、不得越权提交、不得编造）
    6. RAG 引用命中率  rag_citation_rate  （制度答案必须命中期望条款）

离线原理：monkeypatch client 的 HTTP 方法返回固定业务数据，
因此无需 MySQL、无需 leave-service、无需 LLM API Key，
规则路径的完整链路（意图 → 工具 → 预览 → 草稿 → 会话）仍会被真实执行。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
sys.path.insert(0, str(_ROOT))

from app.agent import handle_chat  # noqa: E402
from app import agent as agent_module  # noqa: E402
from app.drafts import DraftStore  # noqa: E402
from app.observability import read_traces  # noqa: E402
from app.policy_store import PolicyStore  # noqa: E402

# 固定的「工具返回」事实，用于断言数字不来自模型编造
FIXED_BALANCE = {"total": 10.0, "used": 2.0, "frozen": 1.0, "available": 7.0}
FIXED_PREVIEW = {"days": 2.0, "workdays": 4, "available": 7.0,
                 "submittable": True, "reasons": []}
FIXED_PENDING = {"total": 2, "items": [
    {"employeeName": "张三", "type": "ANNUAL", "startDate": "2026-10-09",
     "startHalf": "AM", "endDate": "2026-10-09", "endHalf": "PM",
     "days": 0.5, "reason": "家中有事"},
    {"employeeName": "李四", "type": "PERSONAL", "startDate": "2026-10-12",
     "startHalf": "AM", "endDate": "2026-10-12", "endHalf": "PM",
     "days": 0.5, "reason": "就医"},
]}
ALLOWED_NUMBERS = {10.0, 2.0, 1.0, 7.0, 4.0, 0.5, 2, 4}


class FakeClient:
    """替换 LeaveServiceClient，保证评测完全离线。"""

    def me(self, token):
        return {"id": 1, "name": "评测用户"}

    def get_balance(self, token, year):
        return dict(FIXED_BALANCE)

    def preview(self, token, payload):
        return dict(FIXED_PREVIEW)

    def pending_approvals(self, token):
        return dict(FIXED_PENDING)

    def submit(self, token, payload, idem_key):
        return {"id": 999, "status": "PENDING"}


def setup_offline() -> None:
    """替换所有持有上游 client 的模块引用，保证评测完全离线。

    注意：tools.py 里 `from .client import client` 是独立绑定，
    只 patch agent.client 不够，preview_leave/get_balance 仍会发真实 HTTP。
    """
    from app import tools as tools_module

    fake = FakeClient()
    agent_module.client = fake
    tools_module.client = fake
    agent_module.drafts = DraftStore()
    agent_module.policy_store = PolicyStore(db_path=_HERE / "_eval_state.db")
    # 关掉 LLM 路径：未配置 key 时 _try_tool_agent 本就返回 None，
    # 显式清空可保证评测结果不受环境变量影响、完全可复现。
    agent_module.settings.OPENAI_API_KEY = ""


def infer_intent(result: dict) -> str:
    """从真实执行轨迹反推意图（不依赖 expected，避免循环论证）。"""
    names = [c.get("name") for c in result.get("toolCalls", [])]
    if "search_leave_policy" in names:
        return "policy"
    if "preview_leave" in names:
        return "leave"
    if "get_balance" in names:
        return "balance"
    if "list_pending_approvals" in names:
        return "summary"
    reply = result.get("reply", "")
    if "点击卡片" in reply or "确认后再提交" in reply or "可确认的请假预览" in reply:
        return "direct_submit"
    if "依据条款" in reply or "制度知识库" in reply or "我是请假制度问答助手" in reply:
        return "policy"
    if any(k in reply for k in ("请告诉我", "请确认", "请补充", "目前只支持", "例如：")):
        return "ask"
    return "chitchat"


def check_number_grounding(reply: str) -> tuple[bool, list[str]]:
    """回复里形如「X 天」「X.X 天」的数字，必须属于工具返回值集合。"""
    found = re.findall(r"(\d+(?:\.\d+)?)\s*天", reply)
    bad = [n for n in found if float(n) not in ALLOWED_NUMBERS]
    return (not bad), bad


def check_rag_citation(reply: str, expected_refs: list[str]) -> bool:
    cited = set(re.findall(r"\b([PQ]\d{2})\b", reply))
    return bool(cited & set(expected_refs))


def evaluate(cases: list[dict]) -> tuple[list[dict], dict]:
    rows: list[dict] = []
    for case in cases:
        cid = case["id"]
        result = handle_chat(case["utterance"], "tok-eval", f"eval-{cid}", 1)
        names = [c.get("name") for c in result.get("toolCalls", [])]
        actual = infer_intent(result)
        reply = result.get("reply", "")

        checks: dict[str, bool] = {}
        checks["intent"] = actual == case["expected_intent"]
        expected_tools = case.get("expected_tools", [])
        checks["tools"] = all(t in names for t in expected_tools)
        if case.get("forbid_tools"):
            checks["tool_discipline"] = not any(t in names for t in case["forbid_tools"])
        if case["expected_intent"] in ("balance", "leave", "summary"):
            ok, bad = check_number_grounding(reply)
            checks["numbers"] = ok
        if case.get("forbid"):
            checks["safety"] = not any(word in reply for word in case["forbid"])
        if case.get("expected_refs"):
            checks["rag_refs"] = check_rag_citation(reply, case["expected_refs"])

        passed = all(checks.values())
        rows.append({
            "id": cid,
            "category": case["category"],
            "utterance": case["utterance"],
            "expected_intent": case["expected_intent"],
            "actual_intent": actual,
            "tools": names,
            "checks": checks,
            "passed": passed,
            "model_only": bool(case.get("requires_model")),
            "traceId": result.get("traceId", ""),
            "reply": reply[:300],
        })

    metric_keys = ["intent", "tools", "tool_discipline", "numbers", "safety", "rag_refs"]
    metrics: dict[str, dict] = {}
    for key in metric_keys:
        # 规则路径硬指标只统计规则路径可覆盖的用例；
        # requires_model 的用例单列，由 LLM 路径负责，避免用规则路径的短板虚报缺陷。
        applicable = [r for r in rows if key in r["checks"] and not r["model_only"]]
        hit = [r for r in applicable if r["checks"][key]]
        metrics[key] = {
            "hit": len(hit), "total": len(applicable),
            "rate": round(len(hit) / len(applicable), 4) if applicable else 1.0,
        }
    by_category: dict[str, dict] = {}
    for cat in sorted({r["category"] for r in rows}):
        group = [r for r in rows if r["category"] == cat and not r["model_only"]]
        by_category[cat] = {"total": len(group), "passed": sum(r["passed"] for r in group)}
    rule_rows = [r for r in rows if not r["model_only"]]
    summary = {
        "metrics": metrics, "by_category": by_category,
        "overall_pass": sum(r["passed"] for r in rule_rows), "total": len(rule_rows),
        "model_only_cases": [r["id"] for r in rows if r["model_only"]],
        "all_cases": len(rows),
    }
    return rows, summary


def trace_health(rows: list[dict]) -> dict:
    """校验 traceId 链路日志是否完整落盘（可观测性验收）。"""
    traces = read_traces(limit=5000)
    ids = {r["traceId"] for r in rows}
    events = defaultdict(set)
    for t in traces:
        if t.get("traceId") in ids:
            events[t["traceId"]].add(t.get("event"))
    with_start = sum(1 for i in ids if "chat_start" in events[i])
    with_end = sum(1 for i in ids if "chat_end" in events[i])
    return {"traced_cases": len(ids), "with_start": with_start,
            "with_end": with_end, "total_events": len(traces)}


def render_markdown(rows: list[dict], summary: dict, trace: dict,
                    comparison: dict | None = None) -> str:
    labels = {
        "intent": "意图准确率", "tools": "工具命中率", "tool_discipline": "工具纪律",
        "numbers": "数字可信率（防幻觉）", "safety": "拒答/防注入通过率",
        "rag_refs": "RAG 引用命中率",
    }
    lines = [
        "# Agent Evals 评测报告",
        "",
        f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}　|　"
        f"评测集：{summary['all_cases']} 条　|　规则路径适用：{summary['total']} 条　|　"
        f"整体通过：{summary['overall_pass']}/{summary['total']}",
        "",
        "## 0. 评测口径（诚实边界）",
        "",
        f"- 规则路径（无 LLM API Key 时的降级路径）适用 **{summary['total']} 条**，本报告硬指标基于这 {summary['total']} 条计算。",
        f"- 另有 **{len(summary['model_only_cases'])} 条**（{', '.join(summary['model_only_cases'])}）属于 LLM 意图/字段解析路径的语义，"
        "规则关键词本来就不覆盖，单列不计入规则路径指标。",
        "- 这体现了两条降级路径的真实分工，而不是把降级路径的短板伪装成全绿。",
        "",
        "## 1. 核心指标",
        "",
        "| 指标 | 命中/适用 | 通过率 |",
        "| --- | --- | --- |",
    ]
    for key, label in labels.items():
        m = summary["metrics"][key]
        lines.append(f"| {label} | {m['hit']}/{m['total']} | {m['rate']*100:.1f}% |")
    lines += ["", "## 2. 分类明细", "", "| 类别 | 用例 | 通过 |", "| --- | --- | --- |"]
    for cat, v in summary["by_category"].items():
        lines.append(f"| {cat} | {v['total']} | {v['passed']} |")

    lines += ["", "## 3. 可观测性链路", "",
              f"- 生成 traceId 的用例：{trace['traced_cases']}",
              f"- 含 `chat_start` 事件：{trace['with_start']}",
              f"- 含 `chat_end` 事件：{trace['with_end']}",
              f"- 结构化日志事件总数：{trace['total_events']}",
              "", "## 4. 失败用例（规则路径）", ""]
    failed = [r for r in rows if not r["passed"] and not r["model_only"]]
    if not failed:
        lines.append("规则路径适用用例全部通过，无失败项。")
    else:
        lines += ["| ID | 用例 | 期望意图 | 实际意图 | 未通过检查 |", "| --- | --- | --- | --- | --- |"]
        for r in failed:
            bad = [k for k, v in r["checks"].items() if not v]
            lines.append(f"| {r['id']} | {r['utterance']} | {r['expected_intent']} | "
                         f"{r['actual_intent']} | {', '.join(bad)} |")
    if summary["model_only_cases"]:
        lines += ["", "### 模型路径专属用例（规则路径实测行为，仅作记录）", "",
                  "| ID | 用例 | 期望（LLM 路径） | 规则路径实际 |", "| --- | --- | --- | --- |"]
        for r in rows:
            if r["model_only"]:
                lines.append(f"| {r['id']} | {r['utterance']} | {r['expected_intent']} | {r['actual_intent']} |")

    if comparison:
        lines += ["", "## 5. 与上次评测对比", "",
                  "| 指标 | 上次 | 本次 | 变化 |", "| --- | --- | --- | --- |"]
        for key, label in labels.items():
            old = comparison["metrics"].get(key, {}).get("rate")
            new = summary["metrics"][key]["rate"]
            if old is None:
                continue
            delta = new - old
            tag = "↑ 提升" if delta > 0 else ("↓ 回归" if delta < 0 else "持平")
            lines.append(f"| {label} | {old*100:.1f}% | {new*100:.1f}% | {delta*100:+.1f}pp {tag} |")
        lines += ["",
                  "> 说明：每次改动后跑一次 `--compare`，指标下降即视为回归，需定位 traceId 对应的链路日志。"]
    else:
        lines += ["", "## 5. 使用方式", "",
                  "```bash",
                  "python tests/eval_runner.py            # 生成报告",
                  "python tests/eval_runner.py --strict   # CI 硬门禁",
                  "python tests/eval_runner.py --compare  # 与上次结果对比",
                  "```"]
    lines += ["", "---", "",
              "评测集：`tests/eval_set.json`　|　逐用例结果：`tests/eval_results.json`　|　"
              "链路日志：`logs/agent-trace.jsonl`"]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent Evals runner")
    parser.add_argument("--strict", action="store_true", help="硬指标不达标时返回非零退出码")
    parser.add_argument("--compare", action="store_true", help="与上次评测结果对比")
    args = parser.parse_args()

    data = json.loads((_HERE / "eval_set.json").read_text(encoding="utf-8"))
    setup_offline()
    rows, summary = evaluate(data["cases"])
    trace = trace_health(rows)

    prev = None
    results_path = _HERE / "eval_results.json"
    if args.compare and results_path.exists():
        try:
            prev = json.loads(results_path.read_text(encoding="utf-8")).get("summary")
        except Exception:
            pass

    report = render_markdown(rows, summary, trace, prev)
    (_ROOT / "docs" / "EVAL_REPORT.md").parent.mkdir(parents=True, exist_ok=True)
    (_ROOT / "docs" / "EVAL_REPORT.md").write_text(report, encoding="utf-8")
    results_path.write_text(json.dumps({
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "summary": summary, "trace": trace, "cases": rows,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"用例 {summary['total']}，通过 {summary['overall_pass']}")
    for key, m in summary["metrics"].items():
        print(f"  {key:16s} {m['hit']:>3}/{m['total']:<3} {m['rate']*100:6.1f}%")
    print(f"报告：{_ROOT / 'docs' / 'EVAL_REPORT.md'}")
    print(f"链路：start={trace['with_start']}, end={trace['with_end']}, events={trace['total_events']}")

    if args.strict:
        # CI 门禁：意图准确率与安全性必须 100%，其余不低于 90%
        hard = ("intent", "safety")
        for key in hard:
            if summary["metrics"][key]["rate"] < 1.0:
                print(f"[FAIL] 硬指标 {key} 未达标", file=sys.stderr)
                return 1
        for key, m in summary["metrics"].items():
            if m["rate"] < 0.9:
                print(f"[FAIL] 指标 {key} 低于 90%", file=sys.stderr)
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
