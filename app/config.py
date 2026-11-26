from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    BOT_TOKEN: str
    PROXY_URL: str
    CACHE_DB_PATH: str = "/data/file_ids.sqlite3"
    INSTAGRAM_COOKIES_FILE: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
