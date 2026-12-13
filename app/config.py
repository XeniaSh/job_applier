import math

from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path
from pydantic import BaseModel, Field, ValidationError, field_validator
from pydantic_settings import NoDecode
from typing import Annotated

_TELEGRAM_MIN_MATCH_ALIASES = {
    "STRONG": "STRONG",
    "STRONG_MATCH": "STRONG",
    "POTENTIAL": "POTENTIAL",
    "POTENTIAL_MATCH": "POTENTIAL",
}


def normalize_telegram_min_match(value: object) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return "STRONG"
    text = str(value).strip().upper().replace("-", "_")
    if text not in _TELEGRAM_MIN_MATCH_ALIASES:
        raise ValueError("telegram min_match must be STRONG or POTENTIAL")
    return _TELEGRAM_MIN_MATCH_ALIASES[text]


class TelegramChannelSettings(BaseModel):
    min_match: str = "STRONG"

    @field_validator("min_match", mode="before")
    @classmethod
    def parse_min_match(cls, value: object) -> str:
        return normalize_telegram_min_match(value)


class TelegramSettings(BaseModel):
    bot_token: str = ""
    chat_id: str = ""
    linkedin_chat_id: str = ""
    target_companies_chat_id: str = ""
    job_feed: TelegramChannelSettings = Field(default_factory=TelegramChannelSettings)


class PrepareFeatureSettings(BaseSettings):
    """Read Prepare rollout flags without requiring unrelated LLM credentials."""

    smartrecruiters_prepare_enabled: bool = False
    # Global ATS Prepare (browser autofill) switch for every provider. When
    # false, no Prepare button is offered and Prepare callbacks are rejected
    # before any browser is launched. Provider switches still apply when true.
    application_prepare_enabled: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_nested_delimiter="__",
    )


def smartrecruiters_prepare_enabled() -> bool:
    """Check current configuration at each routing boundary; fail closed."""
    try:
        return PrepareFeatureSettings().smartrecruiters_prepare_enabled
    except (ValidationError, OSError):
        return False


def application_prepare_enabled() -> bool:
    """Check the global ATS Prepare switch at each routing boundary; fail closed."""
    try:
        return PrepareFeatureSettings().application_prepare_enabled
    except (ValidationError, OSError):
        return False


class Settings(PrepareFeatureSettings):
    llm_api_url: str
    llm_api_key: str
    llm_model: str
    # Standalone (user-requested) cover letters only; unset or empty uses LLM_MODEL.
    # Vacancy analysis, salary estimates and ATS Prepare always use LLM_MODEL.
    cover_letter_llm_model: str | None = None
    hh_user_agent: str = "job-vacancy-analyzer/0.1 contact@example.com"
    linkedin_email_imap_host: str = "imap.gmail.com"
    linkedin_email_imap_port: int = 993
    linkedin_email_username: str = ""
    linkedin_email_password: str = ""
    linkedin_email_folder: str = "INBOX"
    linkedin_email_search_days: int = 7
    linkedin_email_mark_as_read: bool = False
    linkedin_email_incremental_enabled: bool = True
    linkedin_email_bootstrap_message_limit: int = 500
    linkedin_email_bootstrap_lookback_days: int = 7
    linkedin_email_batch_size: int = 200
    linkedin_email_enabled: bool = True
    linkedin_email_imap_timeout_seconds: float = 30.0
    linkedin_email_collection_timeout_seconds: float = 75.0
    # Bounded CHECK_MANUALLY delivery of incomplete LinkedIn RETAIN cards; 0 disables it.
    linkedin_manual_review_daily_limit: int = Field(default=5, ge=0, le=50)
    # At most this many of the daily slots may go to carry-over cards (first
    # discovered before the current local day). Unset keeps the previous
    # behaviour: carry-overs may use the whole daily limit. Fresh cards are
    # always considered first and may use every remaining slot.
    linkedin_manual_review_carryover_daily_limit: int | None = Field(default=None, ge=0, le=50)
    # Separate NZ priority CHECK_MANUALLY lane for incomplete NZ POTENTIAL cards
    # with credible software-engineering titles (stack unknown). 0 disables it.
    linkedin_nz_review_daily_limit: int = Field(default=0, ge=0, le=50)
    # Research software lane: separate ledger; runs after the general and NZ lanes (docs/research-software.md).
    linkedin_research_review_daily_limit: int = Field(default=3, ge=0, le=20)
    linkedin_manual_review_timezone: str = "Pacific/Auckland"
    linkedin_manual_review_lookback_days: int = Field(default=7, ge=1, le=30)
    # HH saved-search email discovery (same IMAP account as LinkedIn email,
    # its own folder/label, checkpoint and UIDVALIDITY). Read-only, off by default.
    hh_email_enabled: bool = False
    hh_email_folder: str = "HH Jobs"
    hh_email_bootstrap_lookback_days: int = Field(default=2, ge=1, le=7)
    hh_email_bootstrap_message_limit: int = Field(default=50, ge=1, le=200)
    hh_email_batch_size: int = Field(default=100, ge=1, le=500)
    # Marks only fully processed saved-search alerts read, after the backlog write.
    hh_email_mark_as_read: bool = False
    # Capped CHECK_MANUALLY lane for generic engineering titles from the language-agnostic saved searches in
    # config/hh_language_agnostic_searches.yaml (own ledger; no other quota is used). 0 disables it.
    hh_language_agnostic_review_daily_limit: int = Field(default=2, ge=0, le=10)
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    resumes_dir: Path = Path("resumes")
    resume_profiles_path: Path = Path(__file__).resolve().parent.parent / "resume_profiles.yaml"
    prepared_artifacts_dir: Path = Path("data/prepared")
    candidate_name: str = ""
    cover_letter_pdf_font_path: Path | None = None
    candidate_preferred_language: str = "en"
    candidate_grammatical_gender: str = "neutral"
    pipeline_interval_seconds: int = 300
    telegram_poll_interval_seconds: int = 2
    preparing_recovery_timeout_seconds: int = 600
    undo_window_seconds: int = 600
    auto_submit_enabled: bool = False
    greenhouse_boards: Annotated[list[str], NoDecode] = []
    habr_discovery_enabled: bool = False
    habr_discovery_config_path: Path = Path("config/habr_discovery.yaml")
    uzum_discovery_enabled: bool = False
    datacom_discovery_enabled: bool = False
    # Target Companies discovery cycles only. Delivered Target Companies cards,
    # their chat authorization and caches are unaffected when false.
    target_companies_enabled: bool = True
    # Independent Target Companies cadence: the job boards are fetched at most
    # once per interval (persisted across restarts), not on every email cycle.
    target_companies_interval_seconds: int = Field(default=3600, ge=300, le=86400)
    # Daily cap of the Target Companies unknown-sponsorship manual-review lane (STRONG matches in
    # approved countries only). 0 disables the lane; it counts separately from the LinkedIn quotas.
    target_companies_review_daily_limit: int = Field(default=0, ge=0, le=20)
    uzum_discovery_config_path: Path = Path("config/uzum_discovery.yaml")

    @field_validator(
        "linkedin_email_imap_timeout_seconds",
        "linkedin_email_collection_timeout_seconds",
    )
    @classmethod
    def validate_positive_finite_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("timeout must be a positive finite number of seconds")
        return value

    @property
    def standalone_cover_letter_model(self) -> str:
        """COVER_LETTER_LLM_MODEL when set, otherwise LLM_MODEL (backward compatible)."""
        return (self.cover_letter_llm_model or "").strip() or self.llm_model

    @field_validator("linkedin_manual_review_timezone")
    @classmethod
    def validate_manual_review_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {value}") from exc
        return value

    @field_validator("greenhouse_boards", mode="before")
    @classmethod
    def parse_greenhouse_boards(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            chunks = value.replace("\r", "\n").replace(",", "\n").split("\n")
            return [item.strip() for item in chunks if item.strip()]
        if isinstance(value, list):
            cleaned: list[str] = []
            for item in value:
                if isinstance(item, str) and item.strip():
                    cleaned.append(item.strip())
            return cleaned
        return []
