from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    enable_eval_hooks: bool = False
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_rpm: int = 25
    tms_timeout_sec: float = 10.0
    tms_max_retries: int = 4

    enable_poller: bool = False
    tms_poll_interval_sec: int = 60
    tms_poll_per_page: int = 50
    pilot_data_dir: str = "../project_data_Accio"

    llm_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"

    database_url: str = "sqlite:///./ndr_rescue.db"
    cors_origins: str = "*"


@lru_cache
def get_settings() -> Settings:
    return Settings()
