# 智能体镜像（FastAPI + LangChain + RAG）
FROM python:3.11-slim

ENV TZ=Asia/Shanghai
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY knowledge ./knowledge

# 长期记忆（SQLite）与链路日志目录，compose 中挂载为数据卷
RUN mkdir -p /app/data /app/logs

ENV LEAVE_SERVICE_BASE=http://leave-service:8080
ENV AGENT_DB_PATH=/app/data/agent_state.db
ENV AGENT_LOG_DIR=/app/logs

EXPOSE 8000
ENTRYPOINT ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
