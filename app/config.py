from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # The docker-compose Postgres. Never SQLite: it ignores SELECT ... FOR
    # UPDATE, so booking would lose its row lock.
    DATABASE_URL: str = (
        "postgresql+asyncpg://sessionbook_user:localdevpassword@localhost:5432/sessionbook"
    )
    PORT: int = 8000
    ENV: str = "development"
    PUBLIC_API_BASE_URL: str = ""
    ASSEMBLYAI_API_KEY: str = ""

    model_config = {"env_file": ".env", "extra": "ignore"}


settings = Settings()
