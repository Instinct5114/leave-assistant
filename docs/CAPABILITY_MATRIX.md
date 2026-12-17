# 能力覆盖矩阵

> 对照 AI 应用 / 交付工程师岗位的常见能力要求，逐项标注本项目的落地情况与验证方式。

## 1. 能力项与落地证据

| 能力项 | 落地内容 | 证据 |
| --- | --- | --- |
| 全栈开发（前端+后端+API） | FastAPI 后端 + LangChain 智能体 + Vue3 前端三服务 | `leave-service/` `leave-agent/` `leave-web/` |
| 端到端交付 | 一键 compose 启动、冒烟脚本、CI 全量验证 | `docker-compose.yml`、`scripts/smoke.sh`、`.github/workflows/ci.yml` |
| 需求结构化 | 把口头请假（「下周三下午到周五请年假」）解析成结构化字段并走统一规则校验 | `leave-agent/app/agent.py`、`preview` 接口 |
| 商业价值表达 | README §0 业务问题 → 解法 → 可验证价值 四行表 | `README.md` §0 |
| Agent 工具调用 | 5 个 `StructuredTool`（时间/余额/预览/待审批/制度检索），`bind_tools` 自主选择 | `leave-agent/app/tools.py`、`agent.py` |
| Agent 核心机理（规划/状态/记忆/执行控制） | 意图路由 + query 改写 + 长期记忆 + 置信度拒答 + 引用校验 + 双路径降级 | `app/agent.py`、`app/rag/engine.py`、`app/policy_store.py` |
| Prompt / 结构化输出 | 意图 JSON、字段解析 JSON、grounded 制度回答（强制 `[Pxx]`） | `agent.py` 提示词常量 |
| 评估体系 Evals / 效果量化 | 30 条评测集、6 项指标、`--strict`/`--compare`、CI 门禁 | `leave-agent/tests/eval_set.json`、`docs/EVAL_REPORT.md` |
| RAG / 检索 | 2 份制度文档 51 切片 + bge 语义向量（512 维 ONNX）+ SQLite 持久化向量库 + 词面锚定重排 + 双阈值拒答 + 引用溯源 + 长期记忆 | `docs/RAG_POLICY_QA.md` |
| 可靠性工程 | 超时/错误码/事务/行锁/幂等/降级 | `leave-service/app/services/`、`leave-agent/app/client.py` |
| 可观测性 / 执行轨迹 | traceId + JSON Lines 结构化日志 + `X-Trace-Id` 响应头 | `leave-agent/app/observability.py` |
| 测试 / CI-CD / 文档 | 后端 26 单测 + RAG 30 单测 + 三 Job CI | `leave-service/tests/`、`leave-agent/tests/`、`.github/workflows/ci.yml` |
| 可复用资产 | 制度知识库、评测集、CI 模板均可直接复用 | `leave-agent/knowledge/`、`leave-agent/tests/` |
| 容器化部署 | mysql / leave-service / leave-agent / leave-web 四服务 compose | `docker-compose.yml` 及各服务 Dockerfile |

## 2. 量化验收结果

| 项目 | 结果 |
| --- | --- |
| 后端单元测试 | 26 passed, 1 skipped（并发测试需真实 MySQL，按设计跳过） |
| RAG 单元测试 | 30 passed |
| Agent Evals | 规则路径适用 27 条全部通过；意图准确率 / 工具命中率 / 工具纪律 / 数字可信率 / 防注入 / RAG 引用命中率 **均 100%** |
| 前端构建 | `vue-tsc --noEmit && vite build` 通过 |
| 可观测性链路 | 30/30 用例具备 `chat_start` 与 `chat_end` |
| CI 门禁 | `--strict` 退出码 0 |

## 3. 设计取舍与边界

以下为有意的设计边界，演进方向写在 `docs/DESIGN.md` §7：

- 并发控制：单实例下用「进程内按员工锁 + 行锁」，多实例需换分布式锁；`leave_quota` 行锁始终是最终一致性锚点。
- Agent 双路径：LLM 不可用或解析失败时回退规则路径，保证可用性；`modelUsed` 让前端可解释。
- 统计查询：8 人规模直接用多次查询；上万员工时改聚合 SQL + 窗口函数。
- 安全默认值：demo 环境允许 root 口令与全开 CORS；生产需 fail-fast 校验与配置化 CORS。
- 年假跨年判断：按自然年比较起止年份，与制度口径一致。
