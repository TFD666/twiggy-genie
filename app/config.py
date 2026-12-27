from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).parent.parent / ".env", extra="ignore"
    )

    database_url: str
    test_database_url: str | None = None  # only the tests need it
    sim_step_seconds: int = 20  # how long a simulated order stays in each status


settings = Settings()
