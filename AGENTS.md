# AGENTS.md — 本仓库协作约定

> 适用于在本仓库工作的开发者与 AI 编程助手。改代码前先读本文件，提交前跑完文末的验证命令。

## 1. 代码与测试

1. 后端 Python 3.11 / FastAPI / SQLAlchemy / PyMySQL / MySQL 8；工作日与年假折算只能调用 `workday_service.calc()`，不要在业务代码里另写一套日期计算。
2. 错误码与 HTTP 状态码固定，错误体固定 `{"code","message"}`。
3. 日期字符串统一 `YYYY-MM-DD`，时间戳带 `+08:00`；前端禁止 `toISOString()` 做日期转换。
4. 前端要防日期错位、预览竞态、重复提交、切身份残留：预览 300ms 防抖 + 取消/丢弃过期响应，表单变化时重置幂等键。
5. 智能体没有提交工具；用户确认时才用 `draftId` 作幂等键提交。
6. 制度问答（RAG）内容必须能在 `leave-agent/knowledge/` 找到依据，回答要带 `[Pxx]` 引用，低置信度要拒答。

## 2. 提交与分支

1. 一个任务一个 commit，提交信息格式：`feat: ...` / `fix: ...` / `docs: ...` / `chore: ...`。
2. 数据库密码通过环境变量 `DB_PASSWORD` 传入；真实密码、API Key 不写入源码，`.env` 不提交。
3. 本地验证命令：

```bash
cd leave-service && pytest -q                      # 后端单测
cd leave-agent   && pytest tests/test_rag.py -q     # RAG 单测
cd leave-agent   && python tests/eval_runner.py --strict   # Evals 硬门禁
cd leave-web     && npm run build                   # 前端类型检查 + 构建
```

4. 提交前确认 `git status` 里没有 `node_modules/`、`dist/`、`__pycache__/`、`.env`、`*.db`、`logs/`。

## 3. 容器与部署

1. `docker compose up -d --build` 可拉起 mysql / leave-service / leave-agent / leave-web 四个服务。
2. 容器时区统一 `TZ=Asia/Shanghai`；`leave-agent` 的 SQLite 与日志挂载到数据卷，容器重建不丢长期记忆。

## 4. 文档

- 说明文档集中在 `docs/`，仅 `README.md` 与 `AGENTS.md` 在根目录。
- 新增能力时同步更新 `README.md` 的能力说明与 `docs/DESIGN.md` 的对应章节。
