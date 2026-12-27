from pathlib import Path

from pydantic import Field, SecretStr, field_validator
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
    port: int = 8000  # the port this server listens on
    mcp_url: str | None = None  # where Genie finds our MCP server, by default this server
    app_url: str | None = None  # the public address of the site, for the Google sign-in
    google_client_id: str | None = None  # without these three, the Google button is hidden
    google_client_secret: SecretStr | None = None
    gemini_api_key: SecretStr | None = None  # without it, only the chat is unavailable
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.1-flash-lite"  # when the daily quota is used up. Empty for none

    @field_validator("database_url", "test_database_url")
    @classmethod
    def use_psycopg(cls, url: str | None) -> str | None:
        """Hosts such as Railway and Supabase hand out URLs that do not name the driver."""
        for prefix in ("postgres://", "postgresql://"):
            if url and url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url


settings = Settings()
