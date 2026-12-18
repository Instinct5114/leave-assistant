"""持久化向量库：条款向量与元数据落 SQLite，进程重启后直接加载，不必重算。

为什么自己落一层而不是直接用 chroma：
  - 依赖零膨胀（SQLite 标准库 + numpy），镜像小、离线可复现、CI 稳定；
  - 需要控制的东西只有三件事：条款元数据、向量矩阵、检索。这正是向量库的核心；
  - 对外只暴露 `rebuild / load / search_vector / stats`，将来换 Chroma、Milvus
    或 pgvector 时替换本文件实现即可，RAG 引擎不用动。

表结构：
  rag_chunk  一条款一行：chunk_id / doc_id / chapter / title / content / queries / 向量 BLOB
  rag_meta   索引元数据：向量后端、模型名、维度、知识库指纹、构建时间、tfidf 词表状态

重建策略：比对知识库指纹（文档内容 + 切片编号）与向量后端/模型名，
一致则直接加载，不一致或缺失则整表重建，避免知识库更新后索引过期。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np

from ..observability import emit
from .chunker import Chunk, KnowledgeBase
from .embedding import Embedder, build_embedder, restore_embedder

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rag_chunk (
    chunk_id  TEXT PRIMARY KEY,
    doc_id    TEXT NOT NULL,
    chapter   TEXT NOT NULL DEFAULT '',
    title     TEXT NOT NULL,
    content   TEXT NOT NULL,
    queries   TEXT NOT NULL DEFAULT '',
    ordinal   INTEGER NOT NULL DEFAULT 0,
    dim       INTEGER NOT NULL,
    model     TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rag_chunk_doc ON rag_chunk(doc_id);
CREATE TABLE IF NOT EXISTS rag_meta (
    key   TEXT PRIMARY KEY,
    value
);
"""


class VectorStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._chunks: list[Chunk] = []
        self._matrix: np.ndarray | None = None
        self._meta: dict[str, str] = {}
        self._embedder: Embedder | None = None

    # ---------- 连接与建表 ----------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        return conn

    # ---------- 读取元数据 ----------
    def load_meta(self) -> dict[str, str]:
        if not self.db_path.exists():
            return {}
        conn = sqlite3.connect(self.db_path)
        try:
            rows = conn.execute("SELECT key, value FROM rag_meta").fetchall()
        except sqlite3.OperationalError:
            return {}
        finally:
            conn.close()
        # embedder_state 是 tf-idf 词表的二进制 pickle，不是 UTF-8 文本；
        # 它只在 load() 里按 bytes 读取，此处必须跳过，否则降级后端重启会 UnicodeDecodeError。
        return {
            k: (v.decode("utf-8") if isinstance(v, bytes) else str(v))
            for k, v in rows if k != "embedder_state"
        }

    # ---------- 构建索引 ----------
    def rebuild(self, kb: KnowledgeBase, backend: str, model_name: str,
                cache_dir: str = "", embedder: Embedder | None = None) -> Embedder:
        """重新向量化全部切片并写入向量库（整表替换，保证与知识库一致）。"""
        texts = [c.searchable_text() for c in kb.chunks]
        if embedder is None:
            embedder = build_embedder(backend, model_name, cache_dir, texts)
        vectors = embedder.encode_documents(texts)
        store_backend = "tfidf" if embedder.name == "tfidf" else "bge"
        model = getattr(embedder, "model_name", "sklearn-tfidf")

        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM rag_chunk")
                conn.execute("DELETE FROM rag_meta")
                conn.executemany(
                    "INSERT INTO rag_chunk (chunk_id, doc_id, chapter, title, content, queries,"
                    " ordinal, dim, model, embedding) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [
                        (c.chunk_id, c.doc_id, c.chapter, c.title, c.content, c.queries,
                         c.ordinal, embedder.dim, embedder.name,
                         vectors[i].astype(np.float32).tobytes())
                        for i, c in enumerate(kb.chunks)
                    ],
                )
                meta = {
                    "backend": store_backend,
                    "model": model,
                    "embedder_name": embedder.name,
                    "dim": str(embedder.dim),
                    "fingerprint": kb.fingerprint,
                    "chunk_count": str(len(kb.chunks)),
                    "doc_count": str(len(kb.document_hashes)),
                    "built_at": datetime.now().isoformat(timespec="seconds"),
                    "high_confidence": str(embedder.high_confidence),
                    "low_confidence": str(embedder.low_confidence),
                }
                conn.executemany("INSERT INTO rag_meta (key, value) VALUES (?,?)", list(meta.items()))
                state = embedder.state()
                if state is not None:
                    conn.execute(
                        "INSERT INTO rag_meta (key, value) VALUES (?,?)",
                        ("embedder_state", sqlite3.Binary(state)),
                    )
        finally:
            conn.close()

        self._chunks = kb.chunks
        self._matrix = vectors.astype(np.float32)
        self._meta = meta
        self._embedder = embedder
        emit("rag_index_built", chunks=len(kb.chunks), dim=embedder.dim,
             backend=store_backend, path=str(self.db_path))
        return embedder

    # ---------- 加载索引 ----------
    def load(self, cache_dir: str = "") -> tuple[list[Chunk], np.ndarray, Embedder]:
        """从 SQLite 读回切片、向量矩阵与向量化后端。"""
        conn = sqlite3.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT chunk_id, doc_id, chapter, title, content, queries, ordinal, embedding"
                " FROM rag_chunk ORDER BY ordinal, chunk_id"
            ).fetchall()
            meta_rows = conn.execute("SELECT key, value FROM rag_meta").fetchall()
        finally:
            conn.close()
        if not rows:
            raise RuntimeError("向量库为空")

        # 跳过二进制 embedder_state：它只在下面按 bytes 单独提取，不能 UTF-8 解码
        meta = {
            k: (v.decode("utf-8") if isinstance(v, bytes) else str(v))
            for k, v in meta_rows if k != "embedder_state"
        }
        raw_state = dict(meta_rows).get("embedder_state")
        state = bytes(raw_state) if isinstance(raw_state, (bytes, bytearray, memoryview)) else None

        chunks = [
            Chunk(chunk_id=r[0], doc_id=r[1], chapter=r[2], title=r[3], content=r[4],
                  queries=r[5], ordinal=r[6])
            for r in rows
        ]
        matrix = np.vstack([np.frombuffer(r[7], dtype=np.float32) for r in rows]).astype(np.float32)

        embedder = restore_embedder(
            meta.get("backend", "tfidf"), meta.get("model", "sklearn-tfidf"), cache_dir, state
        )
        self._chunks = chunks
        self._matrix = matrix
        self._meta = meta
        self._embedder = embedder
        emit("rag_index_loaded", chunks=len(chunks), path=str(self.db_path))
        return chunks, matrix, embedder

    # ---------- 检索 ----------
    def search_vector(self, query_vector: np.ndarray, top_k: int = 3) -> list[tuple[Chunk, float]]:
        if self._matrix is None or not len(self._chunks):
            raise RuntimeError("向量库尚未加载")
        qv = np.asarray(query_vector, dtype=np.float32).reshape(-1)
        scores = self._matrix @ qv
        order = np.argsort(-scores)[:top_k]
        return [(self._chunks[i], float(scores[i])) for i in order if scores[i] > 0]

    # ---------- 状态 ----------
    @property
    def meta(self) -> dict[str, str]:
        return dict(self._meta)

    def stats(self) -> dict:
        return {
            "path": str(self.db_path),
            "chunks": len(self._chunks),
            "dim": int(self._matrix.shape[1]) if self._matrix is not None else 0,
            "backend": self._meta.get("embedder_name", ""),
            "model": self._meta.get("model", ""),
            "fingerprint": self._meta.get("fingerprint", "")[:12],
            "builtAt": self._meta.get("built_at", ""),
            "storage": "sqlite-blob",
        }


def ensure_index(store: VectorStore, kb: KnowledgeBase, backend: str,
                 model_name: str, cache_dir: str = "") -> Embedder:
    """保证向量库与当前知识库、当前向量后端一致。

    一致 → 直接加载（毫秒级，不必重算向量）；不一致/缺失 → 重建。
    """
    meta = store.load_meta()
    stored_backend = meta.get("backend", "")
    stored_model = meta.get("model", "")
    fingerprint_ok = bool(meta) and meta.get("fingerprint") == kb.fingerprint

    def try_load() -> Embedder | None:
        try:
            _, _, embedder = store.load(cache_dir)
            return embedder
        except Exception as exc:  # 模型缺失或库损坏
            emit("rag_index_load_failed", reason=str(exc)[:200])
            return None

    if fingerprint_ok:
        if backend == "tfidf":
            if stored_backend == "tfidf":
                embedder = try_load()
                if embedder is not None:
                    return embedder
            return store.rebuild(kb, "tfidf", "", cache_dir)
        if backend == "bge":
            if stored_backend == "bge" and stored_model == model_name:
                embedder = try_load()
                if embedder is not None:
                    return embedder
            return store.rebuild(kb, "bge", model_name, cache_dir)
        # auto：存量已是同一语义空间就直接加载
        if stored_backend == "bge" and stored_model == model_name:
            embedder = try_load()
            if embedder is not None:
                return embedder
        if stored_backend == "tfidf":
            # 存量是降级索引：语义模型可用则升级，不可用则继续用 tfidf
            try:
                return store.rebuild(kb, "bge", model_name, cache_dir)
            except Exception as exc:
                emit("rag_embedder_fallback", reason=str(exc)[:200], backend="tfidf")
                embedder = try_load()
                if embedder is not None:
                    return embedder
        embedder = try_load()
        if embedder is not None:
            return embedder

    emit("rag_index_rebuild", chunks=len(kb.chunks), reason="missing_or_outdated")
    return store.rebuild(kb, backend, model_name, cache_dir)
