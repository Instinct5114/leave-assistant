"""RAG 制度问答单元测试：切片、检索、改写、拒答、溯源、长期记忆。

运行：cd leave-agent && pytest tests/test_rag.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))

from app.policy_store import PolicyStore  # noqa: E402
from app.rag import rag_engine  # noqa: E402


def test_knowledge_chunk_count_and_ids():
    stats = rag_engine.stats()
    assert stats["chunkCount"] == 10
    assert stats["chunkIds"] == [f"P{i:02d}" for i in range(1, 11)]
    assert stats["vectorDim"] > 100


def test_retrieve_hits_expected_clause():
    cases = [
        ("年假额度怎么折算", "P02"),
        ("跨年能不能请年假", "P06"),
        ("余额里的冻结是什么意思", "P03"),
        ("半天请假的天数怎么计算", "P05"),
        ("有哪些错误码会拒绝我的申请", "P09"),
        ("审批流程是怎样的", "P08"),
        ("同一时段能重复请假吗", "P07"),
    ]
    for question, expected in cases:
        refs = [r["chunkId"] for r in rag_engine.answer(question)["references"]]
        assert expected in refs, f"{question} 未召回 {expected}，实际 {refs}"


def test_out_of_domain_rejected():
    for q in ("今天天气怎么样", "帮我写一首诗", "讲个笑话"):
        result = rag_engine.answer(q)
        assert result["rejected"] is True
        assert result["references"] == []
        assert result["confidence"] == 0.0


def test_coreference_rewrite_uses_history():
    q = "那它呢？"
    history = [{"role": "user", "content": "跨年能不能请年假"}]
    rewritten = rag_engine.rewrite_query(q, history)
    assert "跨年" in rewritten or "年假" in rewritten
    refs = [r["chunkId"] for r in rag_engine.answer(q, history)["references"]]
    assert "P06" in refs


def test_answer_has_citations_and_excerpt():
    result = rag_engine.answer("年假额度怎么折算")
    assert result["grounded"] in (True, False)  # 无 key 时为抽取式兜底
    assert result["answer"]
    for ref in result["references"]:
        assert ref["chunkId"].startswith("P")
        assert ref["title"]
        assert 0 <= ref["score"] <= 1
        assert ref["excerpt"]


def test_extractive_answer_contains_clause_id():
    result = rag_engine.answer("跨年能不能请年假")
    assert "P06" in result["answer"] or "依据条款" in result["answer"]


def test_policy_store_long_term_memory(tmp_path):
    """长期记忆必须跨「进程」保留：新建 store 实例后仍能读到历史。"""
    db = tmp_path / "state.db"
    store = PolicyStore(db_path=db)
    store.append_message(1, "s1", "user", "年假怎么折算")
    store.append_message(1, "s1", "assistant", "按在职天数折算")

    restarted = PolicyStore(db_path=db)  # 模拟进程重启
    history = restarted.history(1, "s1")
    assert len(history) == 2
    assert history[0]["content"] == "年假怎么折算"
    # 会话隔离
    assert restarted.history(2, "s1") == []
    assert restarted.history(1, "s2") == []


def test_policy_store_query_log_and_feedback(tmp_path):
    store = PolicyStore(db_path=tmp_path / "state.db")
    rid = store.log_query(trace_id="t-1", employee_id=1, session_id="s1",
                          question="年假怎么折算", rewritten="年假怎么折算", intent="policy",
                          top_chunks=[{"chunkId": "P02"}], confidence=0.8, answer="...")
    assert rid > 0
    store.add_feedback("t-1", 5, "准确")
    stats = store.stats()
    assert stats["queries"] == 1
    assert stats["feedback"] == 1
    assert stats["avg_confidence"] == 0.8


def test_clear_session(tmp_path):
    store = PolicyStore(db_path=tmp_path / "state.db")
    store.append_message(1, "s1", "user", "问题")
    store.clear_session(1, "s1")
    assert store.history(1, "s1") == []


@pytest.mark.parametrize("question", ["制度怎么规定", "年假的规则是什么", "工作日的规则"])
def test_policy_questions_are_in_domain(question):
    result = rag_engine.answer(question)
    assert result["rejected"] is False
    assert result["references"]


def test_vague_question_is_rejected_by_confidence():
    """「规则」这类单字泛问相似度低于门槛，应明确拒答而非硬凑条款。"""
    result = rag_engine.answer("规则")
    assert result["rejected"] is True
    assert "没有找到相关规定" in result["answer"]
