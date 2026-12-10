from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ai_provider: str = "fixture"          # fixture | gemini | groq
    gemini_api_key: str = ""
    groq_api_key: str = ""
    repository: str = "memory"            # memory | mongo
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "content_planner"
    ai_timeout_seconds: int = 30
    ai_max_retries: int = 2
    cors_origins: str = "http://localhost:3000"