from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # App
    app_name: str = "Omowe"
    app_env: Literal["development", "staging", "production"] = "development"
    app_base_url: str = "http://localhost:8000"

    # Database
    database_url: str = "sqlite:///./omowe.db"

    # LLM
    llm_provider: Literal["gemini", "groq", "openrouter"] = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"
    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3.8-27b"
    openrouter_api_key: str = ""
    openrouter_model: str = "openrouter/free"

    # Search
    search_provider: Literal["tinyfish", "exa", "ddgs"] = "tinyfish"
    tinyfish_api_key: str = ""
    tinyfish_search_url: str = "https://api.tinyfish.ai/v1/search"
    exa_api_key: str = ""
    exa_search_url: str = "https://api.exa.ai/search"

    # Email (Slice 4, Gmail SMTP only)
    email_provider: Literal["smtp"] = "smtp"
    email_from: str = ""
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_timeout_seconds: int = Field(default=20, ge=5, le=120)
    email_verification_minutes: int = Field(default=30, ge=5, le=1440)

    # Optional Google Sheets sync
    google_service_account_file: str = ""
    google_sheets_id: str = ""
    google_service_account_json: str = ""
    # Scraper
    scraper_user_agent: str = (
        "OmoweScholarshipBot/0.1 (+https://github.com/your-handle/omowe)"
    )
    scraper_max_concurrency: int = Field(default=4, ge=1, le=10)
    scraper_timeout_seconds: int = Field(default=20, ge=5, le=60)
    scraper_domain_delay_seconds: float = Field(default=1.5, ge=0.0, le=30.0)
    scraper_allow_playwright: bool = False

    # Agent pipeline
    llm_timeout_seconds: int = Field(default=60, ge=5, le=180)
    pipeline_search_results_per_query: int = Field(default=8, ge=1, le=20)
    pipeline_max_retries: int = Field(default=2, ge=0, le=5)
    pipeline_retry_backoff_seconds: float = Field(default=2.0, ge=0.0, le=30.0)
    pipeline_search_concurrency: int = Field(default=2, ge=1, le=5)

    # ML (Slice 3)
    ml_embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    ml_artifacts_dir: str = "ml/artifacts"
    ml_confidence_min_samples: int = Field(default=12, ge=6, le=5000)
    ml_reranker_min_labels: int = Field(default=2, ge=1, le=50)
    ml_auto_rescore: bool = True

    def active_llm_key_present(self) -> bool:
        keys = {
            "gemini": self.gemini_api_key,
            "groq": self.groq_api_key,
            "openrouter": self.openrouter_api_key,
        }
        return bool(keys[self.llm_provider].strip())

    def active_search_key_present(self) -> bool:
        if self.search_provider == "ddgs":
            return True  # No API key required
        keys = {
            "tinyfish": self.tinyfish_api_key,
            "exa": self.exa_api_key,
        }
        return bool(keys[self.search_provider].strip())

    def email_configured(self) -> bool:
        return bool(
            self.email_from.strip()
            and self.smtp_host.strip()
            and self.smtp_port
            and self.smtp_user.strip()
            and self.smtp_password.strip()
        )

    def google_sheets_configured(self) -> bool:
        return bool(
            (self.google_service_account_json.strip() or self.google_service_account_file.strip())
            and self.google_sheets_id.strip()
        )

    def status_summary(self) -> dict[str, object]:
        return {
            "app_name": self.app_name,
            "app_env": self.app_env,
            "database_backend": "postgres"
            if self.database_url.startswith(("postgres://", "postgresql://"))
            else "sqlite",
            "llm_provider": self.llm_provider,
            "llm_key_configured": self.active_llm_key_present(),
            "search_provider": self.search_provider,
            "search_key_configured": self.active_search_key_present(),
            "email_provider": self.email_provider,
            "email_configured": self.email_configured(),
            "google_sheets_configured": self.google_sheets_configured(),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
