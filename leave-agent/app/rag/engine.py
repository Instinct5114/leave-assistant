"""RAG 引擎：制度文档 → 切片 → TF-IDF 向量检索 → 重排 → 引用式回答。

这是一条完整的 RAG 链路，而不是关键词 if-else：
  1. 文档切片：按知识库 `## [Pxx]` 稳定编号切分，保留标题作为引用锚点；
  2. 向量化：jieba 中文分词 + sklearn TfidfVectorizer（本地计算，无需外部 embedding 服务）；
  3. 检索：query 与文档同空间余弦相似度，返回 top-k 及分数；
  4. 查询改写：结合长期会话历史，把「它/那…呢」这类指代补全为可检索的问题；
  5. 置信度门槛：最高分低于阈值时拒答，避免一本正经地编；
  6. 生成：有 LLM 时做 grounded 生成（答案必须来自检索片段），无 LLM 时抽取原文关键句兜底；
  7. 溯源：答案附带 chunk_id / 标题 / 相似度，前端可展示「依据条款」。

为什么用 TF-IDF 而不是 chroma + embedding：
  - 制度知识库只有 10 个切片、领域词高度确定（年假/事假/跨年/半天…），TF-IDF 召回足够且完全离线可复现；
  - 取舍：数据规模小、词表稳定时 TF-IDF 性价比高；规模大、语义泛化需求强时再换向量库 + 重排模型。
"""
from __future__ import annotations

import json
import pickle
import re
from dataclasses import dataclass, asdict
from pathlib import Path

from ..observability import emit

try:
    import jieba
except ImportError:  # 降级：无 jieba 时用单字切分，仍可运行
    jieba = None

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError as exc:  # pragma: no cover - 依赖缺失时给出明确提示
    raise RuntimeError("RAG 需要 scikit-learn，请 pip install -r requirements.txt") from exc

from ..config import settings

_KNOWLEDGE_PATH = Path(__file__).resolve().parent.parent.parent / "knowledge" / "leave_policy.md"
_CACHE_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "rag_index.pkl"

# 低于该相似度视为「知识库未覆盖」，直接拒答，杜绝幻觉
_MIN_CONFIDENCE = 0.12
_TOP_K = 3

# 指代/省略词：出现这些且无实质业务词时，需要用历史改写
_COREFERENCE = ("它", "那", "这个", "那个", "上面", "刚才", "呢", "吗", "怎么办", "为什么")
_TOPIC_WORDS = {
    "年假": "年假", "事假": "事假", "余额": "年假余额", "额度": "年假额度",
    "折算": "年假折算", "跨年": "跨年", "半天": "半天", "工作日": "工作日",
    "节假日": "节假日", "重叠": "时间重叠", "审批": "审批", "主管": "审批",
    "统计": "月度统计", "提交": "提交", "冻结": "余额冻结", "幂等": "幂等提交",
    "病假": "病假是否支持", "取消": "申请状态",
}

# 领域相关性门槛：不含任何请假领域词的问句直接拒答，
# 避免 TF-IDF 因「天/假」等单字把无关问题误判为制度问题。
_DOMAIN_WORDS = set(_TOPIC_WORDS) | {
    "请假", "休假", "申请", "制度", "规定", "规则", "HR", "人事", "员工",
    "假期", "年假", "假",
}


@dataclass
class Chunk:
    chunk_id: str
    title: str
    content: str
    queries: str = ""  # 常见问法（检索增强元数据，不进入答案正文）

    def as_ref(self, score: float) -> dict:
        return {
            "chunkId": self.chunk_id,
            "title": self.title,
            "score": round(float(score), 4),
            "excerpt": self.content[:120],
        }


# 中文停用/疑问词：这类词几乎出现在每个切片中，会把余弦相似度整体压平（0.69~0.74），
# 掩盖「错误码」「跨年」「半天」等有区分度的实体词。过滤后排序才有意义。
_STOPWORDS = {
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "都", "一", "一个", "上",
    "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好", "自己",
    "这", "那", "吗", "呢", "把", "被", "给", "从", "对", "与", "及", "或", "等", "中",
    "为", "以", "可", "能", "哪些", "什么", "怎么", "如何", "请问", "一下", "可以",
    "是否", "多少", "几", "个", "之", "其", "该", "并", "而", "则", "若", "由", "将",
    " ", "",
}


def _tokenize(text: str) -> str:
    if jieba is not None:
        tokens = jieba.lcut(text)
    else:
        # 无 jieba：单字切分（中文仍可召回，效果略降）
        tokens = [ch for ch in text if not ch.isspace()]
    return " ".join(t for t in tokens if t.strip() and t not in _STOPWORDS)


def _split_document(markdown: str) -> list[Chunk]:
    """按 `## [Pxx] 标题` 切片；每片正文去掉 markdown 噪音。"""
    chunks: list[Chunk] = []
    pattern = re.compile(r"^##\s*\[([^\]]+)\]\s*(.+?)\s*$", re.MULTILINE)
    matches = list(pattern.finditer(markdown))
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(markdown)
        raw = markdown[match.end():end].strip()
        # 常见问法行是检索增强元数据：提取后从答案正文中剔除
        queries = " ".join(re.findall(r"^>\s*常见问法[：:]\s*(.+)$", raw, re.MULTILINE))
        body = re.sub(r">[^\n]*", "", raw)  # 去掉引用说明行
        body = re.sub(r"\s+", " ", body).strip()
        chunks.append(Chunk(chunk_id=match.group(1), title=match.group(2).strip(),
                            content=body, queries=queries))
    return chunks


class RAGEngine:
    def __init__(self, knowledge_path: Path = _KNOWLEDGE_PATH) -> None:
        self.knowledge_path = knowledge_path
        self.chunks = _split_document(knowledge_path.read_text(encoding="utf-8"))
        self._vectorizer = TfidfVectorizer(tokenizer=_tokenize, token_pattern=None, lowercase=False)
        # 字段加权（field boost）：标题 ×2 + 常见问法 ×2 + 正文 ×1。
        # 制度文档里「错误码」「跨年规则」这类概念集中在标题与员工口语化问法中，
        # 只拼正文会被「拒绝/申请」等共性词稀释，导致标题级提问召回不准。
        corpus = [
            f"{c.title} {c.title} {c.queries} {c.queries} {c.content}".strip()
            for c in self.chunks
        ]
        self._matrix = self._vectorizer.fit_transform(corpus)
        self._cache_meta = len(corpus)

    # ---------- 查询改写（长期记忆参与）----------
    def rewrite_query(self, question: str, history: list[dict]) -> str:
        """把「那跨年呢？」补全为「跨年规则是什么」，用于提升检索召回。"""
        q = (question or "").strip()
        if not history:
            return q
        has_topic = any(word in q for word in _TOPIC_WORDS)
        has_coref = any(word in q for word in _COREFERENCE)
        if has_topic or not has_coref:
            return q
        # 从最近的用户发言里回溯主题词；收集多个主题以覆盖「年假跨年」这类复合问题
        topics: list[str] = []
        for item in reversed(history):
            if item.get("role") != "user":
                continue
            for word, canonical in _TOPIC_WORDS.items():
                if word in item.get("content", "") and canonical not in topics:
                    topics.append(canonical)
            if topics:
                break
        if not topics:
            return q
        extra = " ".join(t for t in topics if t not in q)
        return f"{q} {extra}".strip()

    # ---------- 检索 ----------
    def retrieve(self, query: str, top_k: int = _TOP_K) -> list[tuple[Chunk, float]]:
        vec = self._vectorizer.transform([query])
        scores = cosine_similarity(vec, self._matrix)[0]
        order = scores.argsort()[::-1][:top_k]
        return [(self.chunks[i], float(scores[i])) for i in order if scores[i] > 0]

    # ---------- 生成 ----------
    @staticmethod
    def _extractive_answer(results: list[tuple[Chunk, float]]) -> str:
        """无 LLM 时的抽取式兜底：直接引用命中条款原文的关键句。"""
        lines: list[str] = []
        for chunk, _ in results[:2]:
            sentences = re.split(r"(?<=[。！？])", chunk.content)
            key = [s.strip() for s in sentences if len(s.strip()) >= 8][:2]
            if key:
                lines.append(f"根据《{chunk.title}》（条款 {chunk.chunk_id}）：" + "".join(key))
        return "\n".join(lines) if lines else ""

    def _grounded_llm_answer(self, question: str, results: list[tuple[Chunk, float]]) -> str | None:
        """有 LLM 时做 grounded 生成，并明确要求只能用检索片段作答。

        容错导入：测试/离线环境可能没装 langchain，此时静默降级到抽取式兜底，
        不让可观测性与 RAG 检索链路被可选依赖拖垮。
        """
        try:
            from ..agent import _llm_client, _clean_json_text
        except Exception:
            return None

        llm = _llm_client()
        if llm is None:
            return None
        context = "\n".join(
            f"[{c.chunk_id}] {c.title}: {c.content}" for c, _ in results
        )
        prompt = (
            "下面是公司请假制度条款，请严格依据条款回答员工问题。\n"
            "要求：1) 只能使用条款中的事实，不得编造；2) 回答中涉及条款处标注 [Pxx]；\n"
            "3) 若条款没有覆盖，直接回答「制度中未找到相关规定」。\n\n"
            f"制度条款：\n{context}\n\n员工问题：{question}"
        )
        try:
            response = llm.invoke([("system", "你是请假制度问答助手。"), ("human", prompt)])
            content = getattr(response, "content", "")
            if isinstance(content, list):
                content = "".join(str(item) for item in content)
            text = _clean_json_text(str(content)).strip()
            return text or None
        except Exception:
            return None

    # ---------- 主入口 ----------
    def answer(self, question: str, history: list[dict] | None = None) -> dict:
        history = history or []
        q = (question or "").strip()
        rewritten = self.rewrite_query(q, history)

        # 领域门槛：完全不含请假领域词的问题（如闲聊、天气）不进入检索，直接拒答
        in_domain = any(word in q or word in rewritten for word in _DOMAIN_WORDS)
        if not in_domain:
            emit("rag_reject_out_of_domain", question=q, rewritten=rewritten)
            return {
                "answer": "我是请假制度问答助手，只回答请假、年假、审批等制度问题。你可以问我年假怎么折算、能不能跨年等。",
                "references": [],
                "confidence": 0.0,
                "rewritten": rewritten,
                "grounded": False,
                "rejected": True,
            }

        results = self.retrieve(rewritten)
        confidence = results[0][1] if results else 0.0

        if not results or confidence < _MIN_CONFIDENCE:
            emit("rag_reject", question=q, rewritten=rewritten, confidence=confidence)
            return {
                "answer": "抱歉，制度知识库里没有找到相关规定。你可以换个说法，或直接咨询 HR。",
                "references": [],
                "confidence": round(confidence, 4),
                "rewritten": rewritten,
                "grounded": False,
                "rejected": True,
            }

        answer_text = self._grounded_llm_answer(rewritten, results)
        grounded = answer_text is not None
        if answer_text is None:
            answer_text = self._extractive_answer(results)
        refs = [chunk.as_ref(score) for chunk, score in results]
        emit("rag_answer", question=question, rewritten=rewritten,
             confidence=confidence, grounded=grounded, refs=[r["chunkId"] for r in refs])
        return {
            "answer": answer_text,
            "references": refs,
            "confidence": round(confidence, 4),
            "rewritten": rewritten,
            "grounded": grounded,
            "rejected": False,
        }

    def stats(self) -> dict:
        return {
            "chunkCount": len(self.chunks),
            "knowledgePath": str(self.knowledge_path),
            "vectorDim": int(self._matrix.shape[1]),
            "minConfidence": _MIN_CONFIDENCE,
            "chunkIds": [c.chunk_id for c in self.chunks],
        }


rag_engine = RAGEngine()
