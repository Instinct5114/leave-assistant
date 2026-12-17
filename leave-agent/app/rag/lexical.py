"""词面锚定（lexical grounding）：语义检索的第二道校验与轻量重排信号。

为什么需要：
  纯语义模型（bge-small-zh）对制度类短问句表现很好，但偶尔会给无关问句打出
  0.5 左右的「虚假高相似」（例如「工资什么时候发」→ 标准工作时间条款，因为
  「工资/工作」词形接近）。单靠一个相似度阈值，无论怎么调都会误放或误拒。

做法：
  1. 把 query 切成有效词（长度 ≥ 2、非停用词、非疑问词）；
  2. 按 IDF 加权计算这些词在候选条款（标题 + 正文 + 常见问法）中的命中比例：
     coverage = Σ idf(命中词) / Σ idf(全部有效词)。
     用 IDF 加权而不是简单计数，是因为「公司/员工/申请」这类泛词在几乎每条条款
     都出现，若等权计分会让「公司年会在哪里办」靠一个「公司」就过关；
  3. coverage 用作两条判据：
     - 重排：fused = 0.8 * dense + 0.2 * coverage，让术语型问句（错误码/调休）
       排到语义相近但不对题的条款前面；
     - 拒答灰区：dense 落在 [low, high) 之间时，要求 coverage ≥ 0.5 才作答。

取值说明：0.8/0.2 的权重是保守的（语义主导），coverage 只在排序接近时起作用。
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .chunker import Chunk
from .embedding import STOPWORDS

try:
    import jieba
except ImportError:  # 无 jieba 时退化为 2-gram 提取
    jieba = None

_ASCII_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{1,}")
COVERAGE_ACCEPT = 0.5


def extract_terms(text: str) -> list[str]:
    """抽查询有效词：过滤停用词与单字，去重保序。"""
    if jieba is not None:
        tokens = [t.strip() for t in jieba.lcut(text or "")]
    else:  # 兜底：英文词 + 中文 2-gram
        tokens = _ASCII_WORD.findall(text or "") + [
            (text or "")[i:i + 2] for i in range(max(len(text or "") - 1, 0))
        ]
    terms: list[str] = []
    for token in tokens:
        if len(token) < 2 or token in STOPWORDS or not token.strip():
            continue
        if token not in terms:
            terms.append(token)
    return terms


def build_corpus_stats(chunks: list[Chunk]) -> tuple[dict[str, float], set[str], float]:
    """从条款语料统计每个词的 IDF、标题概念词集合、未登录词默认 IDF。"""
    total = len(chunks)
    df: Counter[str] = Counter()
    titles: set[str] = set()
    for chunk in chunks:
        haystack = f"{chunk.title} {chunk.content} {chunk.queries}"
        for term in set(extract_terms(haystack)):
            df[term] += 1
        titles.update(extract_terms(chunk.title))
    idf = {term: math.log((total + 1) / (count + 1)) + 1.0 for term, count in df.items()}
    # 未在语料出现过的词：按最高 IDF 处理（它命中不了，等价于拉低 coverage）
    unseen_idf = math.log(total + 1) + 1.0
    return idf, titles, unseen_idf


def weight_of(term: str, idf: dict[str, float], unseen_idf: float) -> float:
    return idf.get(term, unseen_idf)


def coverage(terms: list[str], chunk: Chunk, idf: dict[str, float] | None = None,
             unseen_idf: float = 1.0) -> float:
    """查询有效词在条款中的 IDF 加权命中比例。"""
    if not terms:
        return 0.0
    haystack = f"{chunk.title} {chunk.content} {chunk.queries}"
    idf = idf or {}
    total = sum(weight_of(t, idf, unseen_idf) for t in terms)
    if total <= 0:
        return 0.0
    matched = sum(weight_of(t, idf, unseen_idf) for t in terms if t in haystack)
    return matched / total


def rerank_and_gate(
    terms: list[str],
    candidates: list[tuple[Chunk, float]],
    high_confidence: float,
    low_confidence: float,
    idf: dict[str, float] | None = None,
    unseen_idf: float = 1.0,
) -> tuple[list[tuple[Chunk, float, float]], bool]:
    """对语义候选做词面重排，并给出是否达到作答门槛。

    返回 (排序后的 [(chunk, dense_score, coverage)], 是否可答)。
    """
    if not candidates:
        return [], False

    scored: list[tuple[Chunk, float, float]] = [
        (chunk, dense, coverage(terms, chunk, idf, unseen_idf)) for chunk, dense in candidates
    ]
    scored.sort(key=lambda item: 0.8 * item[1] + 0.2 * item[2], reverse=True)

    # 语义最强候选（而非全局任意候选）决定门槛：
    # 若用「全局最大 coverage」，无关问句只要在某个候选里蹭到一个泛词就能过关
    # （例如「公司年会在哪里办」靠「公司」命中 P07）。
    dense_leader = max(scored, key=lambda item: item[1])
    dense_top, leader_cov = dense_leader[1], dense_leader[2]

    if dense_top >= high_confidence:
        accepted = True
    elif dense_top < low_confidence:
        accepted = False
    else:  # 灰区：语义不够强，要求「领头条款」自身有词面锚定佐证
        accepted = leader_cov >= COVERAGE_ACCEPT
    return scored, accepted
