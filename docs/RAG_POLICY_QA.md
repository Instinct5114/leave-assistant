# RAG 制度问答模块设计说明

> 定位：请假主流程之外的**独立能力模块**，用来回答员工反复咨询的制度问题（年假折算、跨年、余额冻结、审批流程等），并展示 Agent 的决策、记忆、工具调用与执行控制。

## 1. 为什么不是轻量关键词匹配

| 能力 | 实现 |
| --- | --- |
| 文档切片 | 按 `## [Pxx]` 稳定编号切分 10 个条款，编号作为引用锚点 |
| 向量检索 | jieba 中文分词 → `TfidfVectorizer` → 余弦相似度 top-k |
| 检索增强 | 停用词过滤（消除共性词压平）、标题 ×2 + 常见问法 ×2 字段加权 |
| 多轮指代消解 | 结合 SQLite 长期记忆，把「那它呢？」改写为「那它呢？ 年假 跨年」 |
| 置信度拒答 | 领域门槛 + 最高相似度 `< 0.12` 拒答，不硬凑条款 |
| 生成 | 有 LLM 时 grounded 生成（只能用检索片段、标注 `[Pxx]`）；无 LLM 时抽取条款原文关键句兜底 |
| 引用溯源 | 返回 `chunkId / title / score / excerpt`，回复附「依据条款」 |
| 可观测 | `traceId` 贯穿，`rag_answer` / `rag_reject` / `policy_ask` 结构化事件 |
| 持久化 | SQLite 存长期会话、查询审计、人工反馈 |
| 评估闭环 | `tests/eval_set.json` 中 10 条 RAG 用例，引用命中率纳入 CI 硬门禁 |

## 2. 链路图（文字版）

```
员工提问
  → [意图层] _rule_intent / INTENT_PROMPT 判定 policy
  → [改写层] rewrite_query(history)  ← SQLite 长期记忆
  → [检索层] TF-IDF 向量检索 top-3（标题/常见问法加权）
  → [门槛层] 领域相关性 + 置信度 ≥ 0.12，否则拒答
  → [生成层] LLM grounded（标注 Pxx） / 抽取式兜底
  → [溯源层] references + 「依据条款：Pxx」
  → [记忆层] 写回 session_messages + query_logs
  → [反馈层] POST /policy/feedback 打分，供后续复盘
```

## 3. 关键取舍

**为什么用 TF-IDF 而不是向量库 + embedding**：知识库只有 10 个切片、领域词表高度确定（年假/事假/跨年/半天…），本地 TF-IDF 完全离线可复现，CI 无需 API Key 或向量服务；换成向量库会带来部署复杂度和不可复现的评测结果。规模扩大到几百份制度文档、同义表述泛化需求变强时，再换 embedding + 重排模型，并用同一套 Evals 对比召回率——这才是选型依据，不是为了用向量库而用。

**实测过的检索缺陷与修复**：最初所有切片相似度集中在 0.69~0.74（共性词「的/会/申请/拒绝」压平分数），"有哪些错误码会拒绝我的申请" 召回了 P06/P08 而非 P09。经停用词过滤 + 标题/常见问法加权后，区分度拉开到 0.4~0.76，P09 正确进入 top-3，RAG 引用命中率从 40% → 100%。这个过程本身就是通过评测数据定位问题、持续提升准确率的证据。

**为什么独立做长期记忆**：原有 `sessions.py` 是内存会话（TTL 30min），保持不动以维持既有行为；制度问答需要跨进程重启仍保留的长期记忆，故用 SQLite 单独落库。短期记忆与长期记忆按生命周期分层，是不污染原有代码的增量做法。

## 4. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/agent/policy/ask` | 制度问答，返回 answer / references / confidence / grounded / rewrittenQuery / traceId |
| POST | `/api/agent/policy/feedback` | 对 traceId 打分 1-5，评测闭环 |
| GET | `/api/agent/policy/stats` | chunk 数、向量维度、平均置信度、反馈数 |
| DELETE | `/api/agent/policy/session/{id}` | 清空长期会话记忆 |
| POST | `/api/agent/chat` | 主聊天入口的 `policy` 意图，走同一 RAG 引擎 |

所有接口响应头带 `X-Trace-Id`；链路日志落 `leave-agent/logs/agent-trace.jsonl`。

## 5. dev / prod 建议

| 项 | dev | prod |
| --- | --- | --- |
| 日志 | 本地 `logs/` 逐条落盘 | `AGENT_LOG_DIR` 指向采集目录 / stdout，接集中式日志 |
| SQLite | 本地文件即可 | 换 PostgreSQL 或共享存储（多实例不能各写各的 SQLite） |
| LLM | 可不配 Key，走抽取式兜底 | 配 Key 走 grounded 生成，并监控 `grounded=false` 比例 |
| 知识库 | 仓库内 markdown | 制度变更后触发重建索引 + 跑一次 `--compare` 回归 |

## 6. 已知边界

- 抽取式兜底会拼接 top-2 条款的关键句，答案偏「条文风」，不如 LLM 自然；这是刻意保留的降级可读性。
- 10 个切片规模下 TF-IDF 足够；同义表述（如「能不能连着休」）可能召回不准，靠「常见问法」元数据缓解。
- SQLite 单写者，多实例部署需换共享存储；`policy_store` 已用 `RLock` + WAL 处理单进程并发。
