"""RAG 引擎：制度文档 → 结构感知切片 → 语义向量化 → 向量库检索 → 词面校验 → 引用式回答。

完整链路（不是关键词 if-else）：
  1. 文档加载：`knowledge/handbook/*.md` 多文档加载（制度正文 39 条 + 系统说明 12 条）；
  2. 切片：按 `### [Pxx]` 条款边界切分，保留所属章节、条款标题与常见问法元数据；
  3. 向量化：bge-small-zh-v1.5 语义模型（512 维，ONNX）编码「标题 + 正文」；
  4. 向量库：向量与元数据持久化到 SQLite（data/vector_store.db），
     进程重启直接加载；知识库指纹变化时自动重建；
  5. 检索：query 编码后与向量库做余弦相似度取候选池，再用词面锚定重排；
  6. 查询改写：结合长期会话历史，把「那它呢」这类指代补全为可检索的问题；
  7. 作答门槛：语义高分直接采纳；中分段要求词面锚定佐证；低分直接拒答；
  8. 生成：有 LLM 时做 grounded 生成（只允许用检索片段），无 LLM 时抽取原文兜底；
  9. 溯源：答案附带 chunkId / 文档 / 章节 / 标题 / 相似度。
"""
from __future__ import annotations

import re
from pathlib import Path

from ..config import settings
from ..observability import emit
from .chunker import Chunk, load_knowledge
from .lexical import build_corpus_stats, extract_terms, rerank_and_gate
from .vector_store import VectorStore, ensure_index

_BASE = Path(__file__).resolve().parent.parent.parent
_DEFAULT_KNOWLEDGE = _BASE / "knowledge" / "handbook"
_DEFAULT_DB = _BASE / "data" / "vector_store.db"

# 指代/省略词：出现这些且无实质业务词时，需要用历史改写
_COREFERENCE = ("它", "那", "这个", "那个", "上面", "刚才", "呢", "怎么办", "为什么")
# 泛问词：单独出现时不构成可检索的业务概念，先请员工说具体（而非硬答一条不对题条款）。
# 与业务实体词（统计/冻结/不够/错误码…）区分，避免把正常术语提问误判为澄清。
_GENERIC_TOPIC = {
    "规则", "制度", "规定", "条款", "说明", "内容", "情况", "问题",
    "办法", "要求", "标准", "政策", "资料", "信息", "文件",
}
_TOPIC_WORDS = {
    "年假": "年假", "事假": "事假", "余额": "年假余额", "额度": "年假额度",
    "折算": "年假折算", "跨年": "跨年", "半天": "半天", "工作日": "工作日",
    "节假日": "节假日", "调休": "调休补班", "重叠": "时间重叠", "审批": "审批",
    "统计": "月度统计", "提交": "提交", "冻结": "余额冻结", "幂等": "幂等提交",
    "病假": "病假", "婚假": "婚假", "产假": "产假", "撤回": "撤回与变更",
    "驳回": "驳回", "错误码": "错误码", "离职": "离职",
}


class RAGEngine:
    def __init__(self, knowledge_dir: Path | None = None, db_path: Path | None = None,
                 backend: str | None = None, model_name: str | None = None,
                 cache_dir: str | None = None) -> None:
        self.knowledge_dir = Path(knowledge_dir or settings.RAG_KNOWLEDGE_DIR or _DEFAULT_KNOWLEDGE)
        self.db_path = Path(db_path or settings.RAG_VECTOR_DB or _DEFAULT_DB)
        self.backend = (backend or settings.RAG_EMBEDDING_BACKEND or "auto").lower()
        self.model_name = model_name or settings.RAG_EMBEDDING_MODEL
        self.cache_dir = cache_dir or settings.RAG_MODEL_CACHE_DIR or ""

        self.kb = load_knowledge(self.knowledge_dir)
        self.store = VectorStore(self.db_path)
        self.embedder = ensure_index(self.store, self.kb, self.backend, self.model_name,
                                     self.cache_dir)
        self.chunks: list[Chunk] = self.store._chunks  # noqa: SLF001 - 同进程共享只读切片
        self.high_confidence = self.embedder.high_confidence
        self.low_confidence = self.embedder.low_confidence
        # 语料统计：IDF 权重（词面锚定）与标题概念词（极简提问的澄清判据）
        self._idf, self._title_terms, self._unseen_idf = build_corpus_stats(self.chunks)
        self._corpus_terms = set(self._idf)

    # ---------- 查询改写（长期记忆参与）----------
    def rewrite_query(self, question: str, history: list[dict]) -> str:
        """把「那跨年呢？」补全为「跨年规则是什么」，提升检索召回。"""
        q = (question or "").strip()
        if not history:
            return q
        has_topic = any(word in q for word in _TOPIC_WORDS)
        has_coref = any(word in q for word in _COREFERENCE)
        if has_topic or not has_coref:
            return q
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
    def _search(self, query: str) -> tuple[list[tuple[Chunk, float, float]], bool, float]:
        """语义召回 + 词面重排 + 门槛判定。返回 (scored, accepted, dense_top)。"""
        qv = self.embedder.encode_query(query)
        candidates = self.store.search_vector(qv, settings.RAG_CANDIDATE_K)
        if not candidates:
            return [], False, 0.0
        scored, accepted = rerank_and_gate(
            extract_terms(query), candidates, self.high_confidence, self.low_confidence,
            self._idf, self._unseen_idf,
        )
        dense_top = max(d for _, d, _ in scored)
        return scored, accepted, dense_top

    def retrieve(self, query: str, top_k: int | None = None) -> list[tuple[Chunk, float]]:
        scored, _, _ = self._search(query)
        return [(chunk, dense) for chunk, dense, _ in scored[: top_k or settings.RAG_TOP_K]]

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
        """有 LLM 时做 grounded 生成，要求只用检索片段作答并标注条款编号。

        容错导入：离线环境可能没装 langchain，此时静默降级到抽取式兜底。
        """
        try:
            from ..agent import _llm_client, _clean_json_text
        except Exception:
            return None

        llm = _llm_client()
        if llm is None:
            return None
        context = "\n".join(
            f"[{c.chunk_id}]《{c.title}》（{c.chapter}）：{c.content}" for c, _ in results
        )
        prompt = (
            "下面是公司请假制度条款，请严格依据条款回答员工问题。\n"
            "要求：1) 只能使用条款中的事实，不得编造；2) 回答中涉及条款处标注条款编号，如 [P04]；\n"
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

        scored, accepted, dense_top = self._search(rewritten)
        best_cov = max((c for _, _, c in scored), default=0.0)

        # 澄清判据：只有一个实词、且它是泛问词（「规则」「制度」）时，先引导说具体。
        # 业务实体型单实词（「统计」「冻结」「不够」）不作澄清，正常走检索门槛。
        terms = extract_terms(rewritten)
        has_business_topic = any(word in rewritten for word in _TOPIC_WORDS)
        if len(terms) == 1 and terms[0] in _GENERIC_TOPIC and not has_business_topic:
            emit("rag_clarify", question=q, term=terms[0], confidence=round(dense_top, 4))
            return {
                "answer": "你想了解哪方面的具体规定？可以说得再具体一些，例如：年假怎么折算、能不能跨年、半天怎么算天数、审批要走几步。",
                "references": [],
                "confidence": round(dense_top, 4),
                "lexicalCoverage": 0.0,
                "rewritten": rewritten,
                "grounded": False,
                "rejected": True,
                "clarify": True,
            }

        if not accepted:
            emit("rag_reject", question=q, rewritten=rewritten,
                 confidence=round(dense_top, 4), lexical_coverage=round(best_cov, 4),
                 high=self.high_confidence, low=self.low_confidence)
            return {
                "answer": "抱歉，制度知识库里没有找到相关规定。你可以换个说法，或直接咨询人力资源部。",
                "references": [],
                "confidence": round(dense_top, 4),
                "lexicalCoverage": round(best_cov, 4),
                "rewritten": rewritten,
                "grounded": False,
                "rejected": True,
                "clarify": False,
            }

        top = scored[: settings.RAG_TOP_K]
        results: list[tuple[Chunk, float]] = [(c, d) for c, d, _ in top]

        answer_text = self._grounded_llm_answer(rewritten, results)
        grounded = answer_text is not None
        if answer_text is None:
            answer_text = self._extractive_answer(results)
        refs = [chunk.as_ref(score) for chunk, score in results]
        emit("rag_answer", question=question, rewritten=rewritten,
             confidence=round(dense_top, 4), lexical_coverage=round(best_cov, 4),
             grounded=grounded, refs=[r["chunkId"] for r in refs])
        return {
            "answer": answer_text,
            "references": refs,
            "confidence": round(dense_top, 4),
            "lexicalCoverage": round(best_cov, 4),
            "rewritten": rewritten,
            "grounded": grounded,
            "rejected": False,
            "clarify": False,
        }

    def stats(self) -> dict:
        documents = sorted({c.doc_id for c in self.chunks})
        chapters = sorted({c.chapter for c in self.chunks if c.chapter})
        return {
            "chunkCount": len(self.chunks),
            "documentCount": len(documents),
            "documents": documents,
            "chapterCount": len(chapters),
            "knowledgePath": str(self.knowledge_dir),
            "vectorDim": self.embedder.dim,
            "minConfidence": self.low_confidence,
            "highConfidence": self.high_confidence,
            "chunkIds": [c.chunk_id for c in self.chunks],
            "vectorStore": self.store.stats(),
        }


rag_engine = RAGEngine()
