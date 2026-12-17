# 智能请假助手（leave-assistant）

单仓三服务：**Python/FastAPI 后端** `leave-service`、Python 智能体 `leave-agent`、Vue3 前端 `leave-web`。
技术栈：FastAPI、SQLAlchemy、PyMySQL、MySQL 8、LangChain、Vite/Vue3/TypeScript。

> 说明：后端为 Python/FastAPI 实现，业务规则、接口契约、错误码、事务与并发控制、时区处理集中在 `leave-service`；说明文档集中在 `docs/`。

## 0. 项目定位与业务价值

**一句话定位**：三服务全栈 AI 应用，把「填表请假」与「自然语言请假」统一到同一套后端规则中心，并让主管审批、余额一致性、月度统计在同一个数据模型下闭环。

面向业务视角的价值说明：

| 业务问题 | 系统的解法 | 可验证的价值 |
| --- | --- | --- |
| HR 请假口径分散，网页与聊天各算一套，容易算出不同天数 | 所有天数、余额、跨年、重叠规则收敛到 `leave-service` 的 `WorkdayService.calc()` 与公共组件，前端与 Agent 都只消费后端预览结果 | 10 线程并发竞争 2 天年假，稳定 2 成功 / 8 拒绝，余额不为负 |
| 员工反复问「年假怎么折算」「能不能跨年」，HR 重复答疑 | 新增 RAG 制度问答，回答必须引用 `[Pxx]` 条款，低置信度拒答 | 2 份制度文档共 51 条切片、语义向量库检索，Evals 引用命中率 100% |
| AI 助手可能算错天数、越权提交、泄露规则 | 卡片数字来自 preview 工具、Agent 无提交工具、token 逐请求注入、防提示注入断言进 Evals | 27 条规则路径评测全绿，数字可信率 100% |
| AI 效果说不清、改完不知道有没有变坏 | 建立 Evals 评估集 + traceId 执行轨迹 + CI 硬门禁 | 每次改动 `--compare` 对比指标下降，CI 自动拦截回归 |

**适用规模与演进**：当前为 8 名种子员工、20 条节假日数据的单实例部署，适合中小团队开箱验收。规模扩大后的演进点见 `docs/DESIGN.md`：聚合 SQL 替代 N+1、数据库约束/Redis 锁替代进程内锁、ANN 索引（FAISS/Qdrant）+ 重排模型替代暴力余弦。

## 1. 目录

```text
leave-assistant/
├── README.md / AGENTS.md
├── docker-compose.yml
├── sql/leave_service_init.sql
├── docs/                  说明文档、API 文档、截图
├── .github/workflows/     CI：后端测试 / 前端构建 / Agent Evals 硬门禁
├── leave-service/         Python/FastAPI 后端 :8080
├── leave-agent/           智能体 :8000（含 RAG 制度问答、Evals、traceId）
│   ├── knowledge/handbook/  制度知识库（2 份文档 / 51 条 [Pxx][Qxx] 条款）
│   ├── tests/            eval_set.json / eval_runner.py / test_rag.py
│   └── docs/EVAL_REPORT.md
└── leave-web/             前端 :5173
```

## 2. 启动顺序

### 0. 前置条件

- Python 3.10+（推荐 3.11）
- MySQL 8+
- Node 18+ / npm

### 1. 数据库

```bash
mysql -uroot -p < sql/leave_service_init.sql
```

脚本建立 `leave_service` 库、7 张表、8 名员工、2 个部门、20 条节假日与 2026 年额度账。

### 2. 后端 leave-service（:8080）

```bash
cd leave-service
pip install -r requirements.txt
export DB_PASSWORD="你的数据库密码"
python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

验证：`curl http://localhost:8080/api/health` → `{"status":"UP"}`  
Swagger：`http://localhost:8080/docs`（兼容别名 `/swagger-ui.html`）  
调试验证台：`http://localhost:8080/debug/index.html`

后端代码结构：

```text
leave-service/app/
├── main.py          应用入口：时区、CORS、全局异常、路由注册、启动加载节假日
├── config.py        环境变量配置
├── database.py      数据库引擎与事务边界（unit_of_work）
├── auth.py          鉴权（Bearer Token，对应 AuthInterceptor）
├── schemas.py       Pydantic 出入参模型（对应 dto/）
├── mappers.py       数据访问层（对应 mapper/，保留 FOR UPDATE / INSERT IGNORE）
├── common/          WorkdayCalculator、错误码、异常、用户上下文、Decimal/时间工具
├── services/        业务规则（Workday/Employee/Balance/LeaveRequest/Stats）
├── controllers/     HTTP 入口（Employee/LeaveRequest/Stats/Debug）
└── static/debug/    调试验证台静态页
```

关键约定：日期 `yyyy-MM-dd`；半天 `AM/PM`；状态 `PENDING/APPROVED/REJECTED`；时间戳带 `+08:00`；错误体固定 `{"code","message"}`；工作日计算只能走 `workday_service.calc()`。

### 3. 智能体 leave-agent（:8000）

```bash
cd leave-agent
pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

接口文档：`http://localhost:8000/docs`  
环境变量：`OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_MODEL`、`LEAVE_SERVICE_BASE`、`LEAVE_TODAY`、`RAG_ENABLED`、`RAG_EMBEDDING_BACKEND` 等（见 `.env.example`）。DeepSeek 默认地址为 `https://api.deepseek.com/v1`，默认模型为 `deepseek-chat`；真实 Key 只放用户环境变量或本地 `.env`，不要写入代码。

五个工具：`get_current_time`（相对日期唯一来源）、`get_balance`、`preview_leave`、`list_pending_approvals`、`search_leave_policy`（RAG 制度检索）。
智能体没有提交工具，只能生成预览卡片；用户确认时才以 `draftId` 作幂等键提交。
若配置了有效的 `OPENAI_API_KEY`，模型作为决策层解析用户意图；未配置、余额不足或解析失败时自动回退到规则解析。所有天数与余额仍来自工具，不由模型编造。

**RAG 制度问答**：`POST /api/agent/policy/ask` 走「2 份制度文档 → 51 条结构化切片 → bge-small-zh 语义向量（512 维，ONNX）→ SQLite 持久化向量库 → 余弦召回 + IDF 词面锚定重排 → 双阈值/澄清/拒答 → 引用式生成」完整链路；知识库指纹变化时自动重建索引。会话长期记忆、查询审计与人工反馈另落 SQLite，`traceId` 贯穿全链路。详见 `docs/RAG_POLICY_QA.md`。

### 4. 前端 leave-web（:5173）

```bash
cd leave-web
npm install
npm run dev
```

打开：`http://localhost:5173/`  
代理顺序：`/api/agent` → `http://localhost:8000`，`/api` → `http://localhost:8080`。

页面：请假申请/助手面板、我的申请、待我审批、请假统计。主管菜单由 `/api/me` 的 `isManager` 控制。
前端硬约定：日期字符串不转 `Date`；预览 300ms 防抖 + 取消旧请求；提交按钮防重复且复用幂等键；切身份清空全部状态。

### 5. 一键 Docker 部署（推荐）

```bash
docker compose up -d --build     # 构建并启动 mysql / leave-service / leave-agent / leave-web
docker compose ps                # 查看四个服务状态
docker compose logs -f leave-web # 查看日志
docker compose down              # 停止（保留 agent 数据卷）
```

| 容器 | 端口 | 说明 |
| --- | ---: | --- |
| `leave-mysql` | 3306 | 首次启动自动执行 `sql/leave_service_init.sql` |
| `leave-service` | 8080 | 带 healthcheck，其他服务等它 healthy 后再启动 |
| `leave-agent` | 8000 | SQLite 长期记忆与日志挂载到数据卷 `agent-data` / `agent-logs` |
| `leave-web` | 5173 | nginx 托管静态页并反代 `/api/agent` → agent、`/api` → service |

`leave-agent` 的 `OPENAI_API_KEY` 从宿主机环境变量透传（`OPENAI_API_KEY=sk-xxx docker compose up -d`）；不配置时自动走规则路径与抽取式兜底。

## 3. 端口与验收入口

| 服务 | 端口 | 入口 |
|---|---:|---|
| leave-service | 8080 | `/docs`（或 `/swagger-ui.html`）、`/debug/index.html` |
| leave-agent | 8000 | `/docs`、`/api/agent/chat` |
| leave-web | 5173 | 前端主页面 |

## 4. 环境变量（15 个）

| 变量 | 默认值 | 作用 |
|---|---|---|
| `SERVER_PORT` | `8080` | 后端端口 |
| `DB_HOST` | `localhost` | MySQL 地址 |
| `DB_PORT` | `3306` | MySQL 端口 |
| `DB_NAME` | `leave_service` | 库名 |
| `DB_USER` | `root` | 数据库用户 |
| `DB_PASSWORD` | `root` | 数据库密码 |
| `OPENAI_BASE_URL` | `https://api.deepseek.com/v1` | 模型服务地址 |
| `OPENAI_API_KEY` | 空 | 模型 Key，只放环境变量或本地 `.env`，禁止写源码 |
| `OPENAI_MODEL` | `deepseek-chat` | 模型名 |
| `LEAVE_SERVICE_BASE` | `http://localhost:8080` | 智能体调用后端地址 |
| `LEAVE_TODAY` | 空 | 固定“今天”，用于确定性验收 |
| `RAG_ENABLED` | `1` | 制度问答开关，设为 `0` 可关闭做回退演练 |
| `RAG_EMBEDDING_BACKEND` | `bge` | 向量化后端：`bge` 语义 / `tfidf` 词法降级 / `auto` 自动 |
| `RAG_EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 中文语义向量模型 |
| `RAG_MODEL_CACHE_DIR` | 空 | 模型缓存目录，镜像内预置 `/app/models` |
| `RAG_VECTOR_DB` | `leave-agent/data/vector_store.db` | 语义向量库落盘路径（SQLite） |
| `RAG_TOP_K` / `RAG_CANDIDATE_K` | `3` / `10` | 返回条数 / 候选池大小 |
| `AGENT_DB_PATH` | `leave-agent/data/agent_state.db` | 长期记忆与审计日志的 SQLite 库路径 |
| `AGENT_LOG_DIR` | `leave-agent/logs` | traceId 结构化日志目录 |
| `AGENT_TRACE_OFF` | 空 | 设为 `1` 关闭链路日志（CI 用） |

## 5. 测试账号

| token | 身份 | 说明 |
|---|---|---|
| `tok-wanghai` | 王海 | 主管 |
| `tok-zhangsan` | 张三 | 年假 10 天 |
| `tok-lisi` | 李四 | 2026 年假 2 天 |
| `tok-chenjing` | 陈静 | 主管 |
| `tok-zhouba` | 周八 | 员工 |

鉴权头：`Authorization: Bearer <token>`

## 6. 验证命令

```bash
cd leave-service && pip install -r requirements.txt
python -m pytest tests/test_workday_calculator.py tests/test_preview_service.py -q   # 26/26（无需 DB）
# 需要真实 MySQL 的并发测试：
# RUN_DB_TESTS=1 DB_HOST=... DB_PASSWORD=... python -m pytest tests/test_concurrency.py -q
cd ../leave-web && npm run build       # vue-tsc + vite build
cd ../leave-agent && python -m compileall app
cd ../leave-agent && pytest tests/test_rag.py -q          # RAG 单测 30 项
cd ../leave-agent && python tests/eval_runner.py --strict # Evals 硬门禁（27 条）
cd ../leave-agent && python tests/eval_runner.py --compare # 与上次指标对比，检测回归
bash scripts/smoke.sh                  # 需三服务已启动
```

CI 位于 `.github/workflows/ci.yml`：MySQL service 跑后端全量测试、Node 跑前端构建、Agent 跑 RAG 单测与 Evals 硬门禁，并上传评测报告产物。

## 7. 文档索引

- 设计说明：`docs/DESIGN.md`
- RAG 制度问答设计：`docs/RAG_POLICY_QA.md`
- 能力覆盖矩阵：`docs/CAPABILITY_MATRIX.md`
- Agent 评测报告：`leave-agent/docs/EVAL_REPORT.md`
- API 文档：`docs/api/openapi.json`、`docs/api/`
- 界面截图：`docs/screenshots/`

提交前不要带 `node_modules/__pycache__/dist/.env/*.db/logs`。
