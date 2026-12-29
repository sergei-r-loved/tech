from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str

    DATABASE_MIN_SIZE: int = 2
    DATABASE_MAX_SIZE: int = 10

    BROKER_URL: str
    CONSUMER_MAX_POLL_INTERVAL: int = 300_000

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
