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


settings = Settings()
