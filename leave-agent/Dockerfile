# 智能体镜像（FastAPI + LangChain + RAG 语义向量库）
FROM python:3.11-slim

ENV TZ=Asia/Shanghai
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 构建期预下载中文语义向量模型到镜像内，容器启动无需联网。
# 运行时若模型缺失且无网络，向量化后端会自动降级为 TF-IDF 词法向量。
ENV RAG_MODEL_CACHE_DIR=/app/models \
    RAG_EMBEDDING_BACKEND=bge \
    RAG_EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
RUN mkdir -p /app/models && python -c "\
from fastembed import TextEmbedding; \
m = TextEmbedding(model_name='BAAI/bge-small-zh-v1.5', cache_dir='/app/models'); \
print('dim=', next(iter(m.passage_embed(['年假']))).shape)"

COPY app ./app
COPY knowledge ./knowledge

# 长期记忆（SQLite）、向量库与链路日志目录，compose 中挂载为数据卷
RUN mkdir -p /app/data /app/logs

ENV LEAVE_SERVICE_BASE=http://leave-service:8080
ENV AGENT_DB_PATH=/app/data/agent_state.db
ENV AGENT_LOG_DIR=/app/logs
ENV RAG_VECTOR_DB=/app/data/vector_store.db

EXPOSE 8000
ENTRYPOINT ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
