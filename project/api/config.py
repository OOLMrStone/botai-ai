"""Typed settings, loaded from the environment (and `.env` when present).

Every knob is flat and prefixed so it maps cleanly onto docker compose
`environment:` blocks.  Grouping happens here, not in the variable names'
nesting, because `LLM_MODEL` is far easier to override in a shell than
`LLM__MODEL`.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)



Environment = Literal["local", "dev", "prod"]
StructuredMode = Literal["auto", "json_schema", "json_object", "prompt"]
TokenParam = Literal["auto", "max_tokens", "max_completion_tokens"]
TriState = Literal["auto", "true", "false"]

_BASE_CONFIG = SettingsConfigDict(
    env_file=".env",
    env_file_encoding="utf-8",
    extra="ignore",
    protected_namespaces=(),
)


class AppSettings(BaseSettings):
    model_config = _BASE_CONFIG | SettingsConfigDict(env_prefix="APP_")

    env: Environment = "local"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"
    # Comma separated. Kept as a plain string because pydantic-settings would
    # otherwise try to JSON-decode a list-typed field and choke on `*`.
    cors_origins: str = "*"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


class LLMSettings(BaseSettings):
    model_config = _BASE_CONFIG | SettingsConfigDict(env_prefix="LLM_")

    provider: Literal["openai", "mock"] = "openai"
    api_key: str | None = None
    base_url: str | None = None
    model: str = "gpt-5"
    timeout_s: float = 120.0
    max_retries: int = 3
    temperature: float = 0.2
    max_output_tokens: int = 4000
    # How to ask the model for JSON. `auto` starts at json_schema and walks
    # down the ladder when the provider rejects it -- see llm/client.py.
    structured_mode: StructuredMode = "auto"
    # Newer OpenAI models renamed `max_tokens` -> `max_completion_tokens` and
    # dropped custom temperatures. `auto` guesses, then self-corrects on 400.
    token_param: TokenParam = "auto"
    supports_temperature: TriState = "auto"
    concurrency: int = 8
    # Additional provider parameters. The pipeline's reasoning policy takes
    # precedence: DeepSeek thinking follows the active stage, including retries.
    extra_body: dict[str, Any] | None = None
    # Rate overrides for cost reporting, USD per million tokens:
    #   LLM_PRICING={"deepseek-v4-flash":{"input":0.28,"output":0.42}}
    # Merged over the built-in table; see llm/pricing.py.
    pricing: dict[str, Any] | None = None

    @field_validator("extra_body", "pricing", mode="before")
    @classmethod
    def _parse_extra_body(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"EXTRA_BODY must be a JSON object: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("EXTRA_BODY must be a JSON object")
            return parsed
        return value


class VisionOverrides(BaseSettings):
    """Stage-1-only overrides, prefixed `LLM_VISION_`.

    Stage 1 reads a photograph; stages 2 and 3 only read text. Those are
    different capabilities and may use different vendors. Verify image support
    against the actual provider and model. Any field left empty falls
    back to the corresponding `LLM_*` value.
    """

    model_config = _BASE_CONFIG | SettingsConfigDict(env_prefix="LLM_VISION_")

    provider: Literal["openai", "mock"] | None = None
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    max_output_tokens: int | None = None
    extra_body: dict[str, Any] | None = None

    @field_validator(
        "provider", "api_key", "base_url", "model", "max_output_tokens", "extra_body",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: Any) -> Any:
        # `LLM_VISION_MODEL=` in a .env means "not configured", not "empty model".
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("extra_body", mode="before")
    @classmethod
    def _parse_extra_body(cls, value: Any) -> Any:
        return LLMSettings._parse_extra_body(value)








class PhotoSettings(BaseSettings):
    model_config = _BASE_CONFIG | SettingsConfigDict(env_prefix="PHOTO_")
    deadline_seconds: float = Field(default=360, gt=0, le=360)
    max_model_turns: int = Field(default=32, ge=12, le=48)
    concurrency: int = Field(default=2, ge=1, le=8)


class InternalGradingSettings(BaseSettings):
    model_config = _BASE_CONFIG | SettingsConfigDict(env_prefix="INTERNAL_GRADING_")
    enabled: bool = False
    token: SecretStr | None = None

    def check_enabled(self):
        if self.enabled and (self.token is None or not self.token.get_secret_value().strip()):
            raise ValueError("INTERNAL_GRADING_TOKEN is required when internal grading is enabled")


class LocalDemoAISettings(BaseSettings):
    model_config = _BASE_CONFIG | SettingsConfigDict(env_prefix="LOCAL_DEMO_AI_")
    enabled: bool = False
    allow_live: bool = False
    figures_enabled: bool = False


class Settings(BaseModel):
    app: AppSettings
    llm: LLMSettings
    vision: VisionOverrides
    photo: PhotoSettings = Field(default_factory=PhotoSettings)
    internal_grading: InternalGradingSettings = Field(default_factory=InternalGradingSettings)
    local_demo_ai: LocalDemoAISettings = Field(default_factory=LocalDemoAISettings)

    @property
    def vision_llm(self) -> LLMSettings:
        """`LLM_*` with any `LLM_VISION_*` override applied."""
        overrides = {k: v for k, v in self.vision.model_dump().items() if v is not None}
        if not overrides:
            return self.llm
        return self.llm.model_copy(update=overrides)


def build_settings() -> Settings:
    settings = Settings(app=AppSettings(), llm=LLMSettings(), vision=VisionOverrides())
    settings.internal_grading.check_enabled()
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return build_settings()


def reset_settings_cache() -> None:
    """Drop cached settings between isolated tests."""
    get_settings.cache_clear()
