from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    BOT_TOKEN: str
    PROXY_URL: str
    CACHE_DB_PATH: str = "/data/file_ids.sqlite3"
    INSTAGRAM_COOKIES_FILE: str | None = None
    INSTAGRAM_USERNAME: str | None = None
    INSTAGRAM_PASSWORD: str | None = None
    INSTAGRAM_VERIFICATION_CODE: str | None = None
    INSTAGRAM_SESSION_FILE: str = "/data/instagram_session.json"
    INSTAGRAM_AUTO_COOKIES_FILE: str = "/data/instagram_auto_cookies.txt"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
