from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).parent.parent / ".env",
        extra="ignore",
        hide_input_in_errors=True,  # a bad secret must not be printed at startup
    )

    database_url: str
    test_database_url: str | None = None  # only the tests need it
    sim_step_seconds: int = 20  # how long a simulated order stays in each status
    simulator_enabled: bool = True
    jwt_secret: str = Field(min_length=32)
    cookie_secure: bool = True
    eval_tokens_enabled: bool = True


settings = Settings()
