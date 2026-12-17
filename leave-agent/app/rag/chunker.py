"""文档切片器：把 knowledge/handbook 下的制度文档切成可检索的条款切片。

切片策略（结构感知切片，而非固定字数硬切）：
  1. 以 `### [Pxx] 标题` / `### [Qxx] 标题` 作为条款边界，一条款一切片；
     制度文档天然以「条」为语义单元，按条切分不会把一条规则拆成两半；
  2. 记录所属 `## 第X章` 作为 chapter 元数据，便于回答展示与按章过滤；
  3. 条款正文里的 `> 常见问法：` 抽出来作为 queries 元数据（检索增强），
     不进入答案正文，避免答案里出现「常见问法：...」这类噪音；
  4. 记录文档 sha256，知识库变更时向量库可自动判定需要重建。

支持多文档：`knowledge/handbook/*.md` 全部加载，切片编号全局唯一。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

# 条款标题：`### [P01] 标题`；兼容 `## [P01] 标题`
_CLAUSE_RE = re.compile(r"^#{2,3}\s*\[([PQ]\d{2})\]\s*(.+?)\s*$", re.MULTILINE)
# 章标题：`## 第一章 总则` / `## 一、登录与身份`
_CHAPTER_RE = re.compile(r"^##\s+(第[^\n#]+|[一二三四五六七八九十]+、[^\n#]+)\s*$", re.MULTILINE)
_QUERY_LINE_RE = re.compile(r"^>\s*常见问法[：:]\s*(.+)$", re.MULTILINE)


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str          # 来源文档（文件名去掉扩展名）
    chapter: str         # 所属章节标题
    title: str
    content: str
    queries: str = ""    # 常见问法（检索增强元数据，不进入答案正文）
    ordinal: int = 0     # 文档内顺序，用于稳定排序

    def as_ref(self, score: float) -> dict:
        return {
            "chunkId": self.chunk_id,
            "docId": self.doc_id,
            "chapter": self.chapter,
            "title": self.title,
            "score": round(float(score), 4),
            "excerpt": self.content[:120],
        }

    def searchable_text(self) -> str:
        """向量化文本：标题 + 正文。常见问法走词法通道补充，不稀释正文语义。"""
        return f"{self.title}。{self.content}"


@dataclass
class KnowledgeBase:
    chunks: list[Chunk]
    document_hashes: dict[str, str] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        """知识库指纹：文档内容 + 切片编号集合，任一变化都会触发向量库重建。"""
        h = hashlib.sha256()
        for doc_id in sorted(self.document_hashes):
            h.update(doc_id.encode("utf-8"))
            h.update(self.document_hashes[doc_id].encode("utf-8"))
        for c in self.chunks:
            h.update(f"{c.chunk_id}|{c.title}".encode("utf-8"))
        return h.hexdigest()


def split_markdown(markdown: str, doc_id: str) -> list[Chunk]:
    """把单篇文档按条款切成切片，并带上所属章节。"""
    # 预扫描所有章标题位置，便于判断某条款落在哪一章
    chapters = [(m.start(), m.group(1).strip()) for m in _CHAPTER_RE.finditer(markdown)]

    def chapter_of(pos: int) -> str:
        name = ""
        for start, title in chapters:
            if start < pos:
                name = title
            else:
                break
        return name

    matches = list(_CLAUSE_RE.finditer(markdown))
    chunks: list[Chunk] = []
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(markdown)
        raw = markdown[match.end():end]
        # 章标题若出现在本条款尾部（即下一章开头），截断掉，避免混入正文
        next_chapter = _CHAPTER_RE.search(raw)
        if next_chapter:
            raw = raw[:next_chapter.start()]
        queries = " ".join(q.strip() for q in _QUERY_LINE_RE.findall(raw))
        body = _QUERY_LINE_RE.sub("", raw)
        body = re.sub(r"^>.*$", "", body, flags=re.MULTILINE)  # 其余引用行（文档说明等）
        body = re.sub(r"\s+", " ", body).strip()
        # 去掉正文里残留的 markdown 粗体/表格符号，让答案更干净
        body = body.replace("**", "").replace("`", "")
        if not body:
            continue
        chunks.append(Chunk(
            chunk_id=match.group(1),
            doc_id=doc_id,
            chapter=chapter_of(match.start()),
            title=match.group(2).strip().replace("**", ""),
            content=body,
            queries=queries,
            ordinal=idx,
        ))
    return chunks


def load_knowledge(directory: Path) -> KnowledgeBase:
    """加载知识库目录下所有 markdown 文档。"""
    if not directory.exists():
        raise FileNotFoundError(f"知识库目录不存在: {directory}")
    chunks: list[Chunk] = []
    hashes: dict[str, str] = {}
    files = sorted(directory.glob("*.md"))
    if not files:
        raise FileNotFoundError(f"知识库目录下没有 markdown 文档: {directory}")
    for path in files:
        text = path.read_text(encoding="utf-8")
        doc_id = path.stem
        hashes[doc_id] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        chunks.extend(split_markdown(text, doc_id))

    # 切片编号必须全局唯一，否则引用溯源会指向错误条款
    seen: set[str] = set()
    for c in chunks:
        if c.chunk_id in seen:
            raise ValueError(f"切片编号重复: {c.chunk_id}（文档 {c.doc_id}）")
        seen.add(c.chunk_id)
    return KnowledgeBase(chunks=chunks, document_hashes=hashes)
