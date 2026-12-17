# RAG 制度问答模块设计说明

> 定位：请假主流程之外的**独立能力模块**，回答员工反复咨询的制度问题（年假折算、跨年、余额冻结、审批流程、错误码等），并展示 Agent 的意图路由、长期记忆、工具调用、检索决策与执行控制。

## 1. 知识库与切分

知识库是仓库内可直接阅读、可版本管理的两份 Markdown 制度文档，不是几行硬编码规则：

| 文档 | 条款编号 | 条数 | 内容 |
| --- | --- | --- | --- |
| `knowledge/handbook/01_leave_attendance_policy.md` | `P01`–`P39` | 39 | 适用范围与假期类型、术语定义、年假额度折算、余额构成与冻结、跨自然年限制、工作日与半天粒度、审批流程、业务错误码、并发与幂等、月度统计、数据权限等，共 13 章 |
| `knowledge/handbook/02_system_guide.md` | `Q01`–`Q12` | 12 | 系统使用说明与常见问题：身份切换、菜单可见性、预览五态、提交与幂等、审批操作、余额异常排查、助手能力边界等 |

合计 **51 个切片、约 9,100 字、17 个章节**。每条切片保留 `docId / chapter / title / content / queries`：

- `queries` 是「常见问法」元数据，检索时拼进可检索文本以增强召回（doc augmentation），但**不进入答案正文**，避免污染引用内容；
- `chunkId`（如 `P04`）既是引用锚点，也用于评测断言和日志追踪；
- 切片按稳定的三级标题边界切分，不按固定字数硬切，保证一条制度不会被截断成两句。

## 2. 向量库（真实落盘，不是内存临时 fit）

```
knowledge/handbook/*.md
  → chunker.load_knowledge()          # 51 条 Chunk，计算知识库指纹 fingerprint
  → embedder.encode_documents()       # bge-small-zh-v1.5，512 维，L2 归一化
  → VectorStore.rebuild()             # 向量以 float32 blob + 元数据写入 SQLite
  → data/vector_store.db              # 持久化：chunks / vectors / meta
```

- 向量库用 SQLite 表存 `chunk_id / doc_id / chapter / title / content / queries / vector_blob`，`meta` 表存 `fingerprint / backend / model / dim / builtAt`；
- **启动时校验指纹**：知识库内容与后端、模型都一致 → 直接加载（毫秒级，不重新编码）；知识库改了或换了模型 → 自动重建索引；
- query 与 document 走不同编码入口（`query_embed` 会加检索指令前缀），避免混用导致相似度分布整体偏移；
- 无网络 / 无 ONNX 运行时，`auto` 后端自动降级为 TF-IDF 词法向量，且把 `TfidfVectorizer` 状态 pickle 进向量库，保证重启后 query 仍编到同一向量空间。

## 3. 检索链路

```
员工提问
  → [意图层] _rule_intent / INTENT_PROMPT 判定 policy，路由到 search_leave_policy 工具
  → [改写层] rewrite_query(history)  ← SQLite 长期会话记忆，补全「那它呢？」
  → [编码层] query_embed → 512 维向量
  → [召回层] 与向量库全量余弦相似度，取 top-10 候选池
  → [重排层] 词面锚定：IDF 加权 coverage，fused = 0.8·dense + 0.2·coverage
  → [门槛层] 高分(≥0.60)直接采纳 / 低分(<0.40)拒答 / 灰区要求领头条款 coverage≥0.5
  → [澄清层] 单一泛问词（「规则」「制度」）先请员工说具体
  → [生成层] LLM grounded（只能用检索片段、标注 [Pxx]）/ 抽取式兜底
  → [溯源层] references: chunkId / docId / chapter / title / score / excerpt
  → [记忆层] 写回 session_messages + query_logs
  → [反馈层] POST /policy/feedback 打分，供后续复盘
```

**为什么语义向量之外还要词面锚定**：`bge-small-zh` 在 51 条制度切片上正例 top1 为 0.547~0.829，无关问句为 0.33~0.548，两个分布在高分段有重叠，单靠一个相似度阈值必然误放或误拒。因此用「语义分数 + IDF 加权词面覆盖率」双层判据：泛词（公司/员工/申请）IDF 低、撑不起覆盖率，术语（错误码/调休/冻结）IDF 高、能有效锚定。灰区判定取**语义领头条款自身**的覆盖率，而不是全局最大覆盖率——后者会让「公司年会在哪里办」靠某个候选里的「公司」蒙混过关。

实测效果：23 条业务正例 top3 命中 **23/23**、全部作答；8 条域外问句 **8/8 正确拒答**；`Evals` 中 10 条 RAG 引用断言 **10/10**。

## 4. 关键取舍

**为什么要真向量库而不是 TF-IDF**：需求是"正常流程的 RAG"——真实制度文档、切分、写入向量库、基于向量库内容检索。语义向量能召回「余额被冻住了是什么意思」≈「冻结天数」这类同义表达，词法向量做不到。代价是引入 91MB 的 ONNX 模型，通过**构建期预下载进镜像**解决：容器启动无需联网，CI 用 `actions/cache` 缓存模型；离线场景仍保留 TF-IDF 降级，两套后端共用同一套向量库与评测代码。

**为什么独立做长期记忆**：原有 `sessions.py` 是内存会话（TTL 30min），保持不动以维持既有行为；制度问答需要跨进程重启仍保留的长期记忆，故用 SQLite（WAL + RLock）单独落库。短期记忆与长期记忆按生命周期分层，是不污染原有代码的增量做法。

**评测驱动调优**：本次改造中，纯语义模型正例 top3 仅 15/23、负例无法用阈值区分；引入词面重排、IDF 加权、领头条款判定与泛问澄清后提升到 23/23 与 8/8。每次调整都用 `eval_runner.py --compare` 对比数据决定，而不是凭感觉调参。

## 5. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/agent/policy/ask` | 制度问答，返回 answer / references / confidence / lexicalCoverage / grounded / rewrittenQuery / clarify / traceId |
| POST | `/api/agent/policy/feedback` | 对 traceId 打分 1-5，评测闭环 |
| GET | `/api/agent/policy/stats` | 切片数、文档数、章节数、向量维度、指纹与向量库状态、平均置信度、反馈数 |
| DELETE | `/api/agent/policy/session/{id}` | 清空长期会话记忆 |
| POST | `/api/agent/chat` | 主聊天入口的 `policy` 意图，走同一 RAG 引擎 |

所有接口响应头带 `X-Trace-Id`；链路日志落 `leave-agent/logs/agent-trace.jsonl`。

## 6. dev / prod 建议

| 项 | dev | prod |
| --- | --- | --- |
| 模型缓存 | `~/.cache/fastembed` 自动下载 | 镜像内预置 `/app/models`，`RAG_MODEL_CACHE_DIR` 显式指定 |
| 向量库 | 本地 `data/vector_store.db` | 挂载数据卷；知识库变更触发重建索引 + 跑一次 `--compare` 回归 |
| 日志 | 本地 `logs/` 逐条落盘 | `AGENT_LOG_DIR` 指向采集目录 / stdout，接集中式日志 |
| SQLite | 本地文件即可 | 多实例需换 PostgreSQL / 共享存储，SQLite 单写者是当前边界 |
| LLM | 可不配 Key，走抽取式兜底 | 配 Key 走 grounded 生成，监控 `grounded=false` 比例 |

## 7. 已知边界与演进路径

- 抽取式兜底拼接 top-2 条款关键句，答案偏「条文风」；配 LLM 后走 grounded 生成。
- 51 切片规模下暴力余弦检索完全够用；文档涨到几千条时换 FAISS / Qdrant 做 ANN，检索层接口（`search_vector`）不变。
- 语义模型是静态中文小模型，专业术语扩写可换更大 embedding 或加重排模型；**换模型时保留同一套 Evals 与引用断言，用 `--compare` 数据决定是否上线**。
- SQLite 单写者；`policy_store` 已用 `RLock` + WAL 处理单进程并发，多实例需共享存储。
