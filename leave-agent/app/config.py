import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
    OPENAI_MODEL = os.getenv("OPENAI_MODEL", "deepseek-chat")
    LEAVE_SERVICE_BASE = os.getenv("LEAVE_SERVICE_BASE", "http://localhost:8080")
    LEAVE_TODAY = os.getenv("LEAVE_TODAY")
    # RAG 制度问答开关：默认开启；设为 0 可关闭（用于 A/B 或回退演练）
    RAG_ENABLED = os.getenv("RAG_ENABLED", "1").lower() not in ("0", "false", "no")
    # RAG 向量库配置
    # 知识库目录（默认 leave-agent/knowledge/handbook，仅由 HandbookPath 覆盖时生效）
    RAG_KNOWLEDGE_DIR = os.getenv("RAG_KNOWLEDGE_DIR", "")
    # 向量库落盘路径（SQLite），默认 leave-agent/data/vector_store.db
    RAG_VECTOR_DB = os.getenv("RAG_VECTOR_DB", "")
    # 向量化后端：auto（优先语义模型，失败降级 tfidf）/ bge / tfidf
    RAG_EMBEDDING_BACKEND = os.getenv("RAG_EMBEDDING_BACKEND", "auto")
    # 语义向量模型（bge 中文模型，ONNX 推理，无需 torch）
    RAG_EMBEDDING_MODEL = os.getenv("RAG_EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")
    # 模型缓存目录（镜像内预下载到 /app/models，避免每次启动重新下载）
    RAG_MODEL_CACHE_DIR = os.getenv("RAG_MODEL_CACHE_DIR", "")
    # 检索 top-k 与候选池大小
    RAG_TOP_K = int(os.getenv("RAG_TOP_K", "3"))
    RAG_CANDIDATE_K = int(os.getenv("RAG_CANDIDATE_K", "10"))


settings = Settings()
