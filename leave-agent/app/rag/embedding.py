"""向量化后端：把文本编码成 L2 归一化的稠密向量，供向量库检索。

两个后端，可插拔（同一套向量库与检索代码，只换编码器）：
  - bge（默认）：`BAAI/bge-small-zh-v1.5` 中文语义模型，512 维，ONNX Runtime 推理
    （fastembed，不依赖 torch），能召回「余额被冻住了」≈「冻结天数」这类同义表达；
  - tfidf（降级）：无网络/离线 CI 用 sklearn TfidfVectorizer 生成词法向量，
    词表与 idf 随向量库一起持久化，保证进程重启后 query 编到同一向量空间。

query 与 document 分两个编码入口：bge 这类检索模型对 query 需要加指令前缀，
混用会让相似度分布整体偏移，因此显式区分，避免踩这个坑。
"""
from __future__ import annotations

import os
import pickle
from pathlib import Path
from typing import Protocol

import numpy as np

from ..observability import emit

# 词法停用词：既用于 tfidf 分词，也用于「词面锚定」的查询有效词提取
STOPWORDS = {
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "都", "一", "一个", "上",
    "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好", "自己",
    "这", "那", "吗", "呢", "把", "被", "给", "从", "对", "与", "及", "或", "等", "中",
    "为", "以", "可", "能", "哪些", "什么", "怎么", "如何", "请问", "一下", "可以",
    "是否", "多少", "几", "个", "之", "其", "该", "并", "而", "则", "若", "由", "将",
    "谁", "哪里", "哪儿", "什么时候", "为什么", "怎么办", "意思", "含义", "请问",
    " ", "",
}


def normalize(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.ndim == 1:
        matrix = matrix.reshape(1, -1)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


class Embedder(Protocol):
    name: str
    dim: int
    high_confidence: float   # 语义分数高于此值可直接采纳
    low_confidence: float    # 低于此值直接拒答；中间灰区需词面锚定佐证

    def encode_documents(self, texts: list[str]) -> np.ndarray: ...
    def encode_query(self, text: str) -> np.ndarray: ...
    def state(self) -> bytes | None: ...


def _default_cache_dir() -> str:
    return os.getenv("RAG_MODEL_CACHE_DIR") or str(
        Path.home() / ".cache" / "fastembed"
    )


class BgeEmbedder:
    """中文语义向量后端（默认）：bge-small-zh-v1.5，ONNX 推理。"""

    # 实测：51 条制度切片下，正例 top1 分布 0.547~0.829，无关问句 0.33~0.548，
    # 两个分布在高分段重叠，因此设 high/low 双阈值 + 词面锚定做灰区判定。
    high_confidence = 0.60
    low_confidence = 0.40

    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5", cache_dir: str | None = None) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self.name = f"bge:{model_name}"
        self._cache_dir = cache_dir or _default_cache_dir()
        self._model = TextEmbedding(model_name=model_name, cache_dir=self._cache_dir)
        probe = normalize(next(iter(self._model.passage_embed(["年假"]))))
        self.dim = int(probe.shape[1])
        emit("rag_embedder_ready", backend="bge", model=model_name, dim=self.dim)

    def encode_documents(self, texts: list[str]) -> np.ndarray:
        return normalize(np.array(list(self._model.passage_embed(texts)), dtype=np.float32))

    def encode_query(self, text: str) -> np.ndarray:
        return normalize(np.array(list(self._model.query_embed([text])), dtype=np.float32))

    def state(self) -> bytes | None:
        return None  # 模型本身即状态


def _tokenize(text: str) -> list[str]:
    import jieba

    return [t for t in jieba.lcut(text) if t.strip() and t not in STOPWORDS]


class TfidfEmbedder:
    """词法向量后端（离线降级）。"""

    high_confidence = 0.18
    low_confidence = 0.10

    def __init__(self, vectorizer=None) -> None:
        self.model_name = "sklearn-tfidf"
        self.name = "tfidf"
        self._vectorizer = vectorizer
        self.dim = len(vectorizer.vocabulary_) if vectorizer is not None else 0

    def fit(self, texts: list[str]) -> "TfidfEmbedder":
        from sklearn.feature_extraction.text import TfidfVectorizer

        self._vectorizer = TfidfVectorizer(
            tokenizer=_tokenize, token_pattern=None, lowercase=False, sublinear_tf=True,
        )
        self._vectorizer.fit(texts)
        self.dim = len(self._vectorizer.vocabulary_)
        emit("rag_embedder_ready", backend="tfidf", model="sklearn-tfidf", dim=self.dim)
        return self

    def _transform(self, texts: list[str]) -> np.ndarray:
        if self._vectorizer is None:
            raise RuntimeError("TfidfEmbedder 尚未 fit 或从向量库恢复")
        return normalize(self._vectorizer.transform(texts).toarray())

    def encode_documents(self, texts: list[str]) -> np.ndarray:
        return self._transform(texts)

    def encode_query(self, text: str) -> np.ndarray:
        return self._transform([text])

    def state(self) -> bytes | None:
        return pickle.dumps(self._vectorizer) if self._vectorizer is not None else None

    @classmethod
    def from_state(cls, blob: bytes) -> "TfidfEmbedder":
        return cls(vectorizer=pickle.loads(blob))


def build_embedder(backend: str, model_name: str, cache_dir: str, corpus: list[str]) -> Embedder:
    """按配置构建向量化后端；auto 优先语义模型，失败降级词法并记录原因。"""
    backend = (backend or "auto").lower()
    if backend in ("auto", "bge"):
        try:
            return BgeEmbedder(model_name, cache_dir or None)
        except Exception as exc:  # 模型未缓存且无网络、或 onnxruntime 缺失
            if backend == "bge":
                raise
            emit("rag_embedder_fallback", reason=str(exc)[:200], backend="tfidf")
    return TfidfEmbedder().fit(corpus)


def restore_embedder(backend: str, model_name: str, cache_dir: str,
                     state: bytes | None) -> Embedder:
    """进程重启后按向量库里的元数据恢复同一个向量空间。"""
    if backend == "tfidf":
        if not state:
            raise RuntimeError("向量库缺少 tfidf 状态，无法恢复检索")
        return TfidfEmbedder.from_state(state)
    if backend == "bge":
        return BgeEmbedder(model_name, cache_dir or None)
    raise RuntimeError(f"未知向量后端: {backend}")
