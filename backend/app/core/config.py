from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "artifacts" / "database" / "railmind.db"
DEFAULT_NLP_MODEL_DIR = PROJECT_ROOT / "artifacts" / "models" / "nlp"
DEFAULT_KNOWLEDGE_INDEX_DIR = PROJECT_ROOT / "artifacts" / "indexes" / "knowledge"
DEFAULT_KNOWLEDGE_EMBEDDING_MODEL_DIR = (
    PROJECT_ROOT / "artifacts" / "models" / "bge-small-zh-v1.5"
)
DEFAULT_KNOWLEDGE_RERANKER_MODEL_DIR = (
    PROJECT_ROOT / "artifacts" / "models" / "bge-reranker-base"
)
DEFAULT_SPEECH_MODEL_DIR = PROJECT_ROOT / "artifacts" / "models" / "speech"
DEFAULT_EXPERIMENTS_DIR = PROJECT_ROOT / "artifacts" / "experiments"


class Settings(BaseSettings):
    """运行时配置。密钥仅由后端读取，不进入日志、响应或错误文案。"""

    model_config = SettingsConfigDict(
        env_prefix="RAILMIND_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_mode: Literal["development", "production"] = "production"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    database_url: str = Field(default=f"sqlite:///{DEFAULT_DATABASE_PATH.as_posix()}")
    frontend_dist: Path = Field(default=PROJECT_ROOT / "frontend" / "dist")
    nlp_model_dir: Path = Field(default=DEFAULT_NLP_MODEL_DIR)
    knowledge_index_dir: Path = Field(default=DEFAULT_KNOWLEDGE_INDEX_DIR)
    knowledge_embedding_model_dir: Path = Field(
        default=DEFAULT_KNOWLEDGE_EMBEDDING_MODEL_DIR
    )
    knowledge_reranker_model_dir: Path = Field(
        default=DEFAULT_KNOWLEDGE_RERANKER_MODEL_DIR
    )
    speech_model_dir: Path = Field(default=DEFAULT_SPEECH_MODEL_DIR)
    experiments_dir: Path = Field(default=DEFAULT_EXPERIMENTS_DIR)
    deepseek_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("DEEPSEEK_API_KEY"),
    )
    deepseek_model: str = Field(
        default="deepseek-flash",
        validation_alias=AliasChoices("DEEPSEEK_MODEL"),
    )
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com",
        validation_alias=AliasChoices("DEEPSEEK_BASE_URL"),
    )
    deepseek_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias=AliasChoices("DEEPSEEK_TIMEOUT_SECONDS"),
    )
    railway_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_API_KEY"),
    )
    # 兼容极速数据官方/历史别名；各字段分别读取，避免 .env 中空占位值遮蔽非空别名。
    railway_jisu_appkey: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_JISU_APPKEY"),
    )
    jisu_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("JISU_API_KEY"),
    )
    jisu_appkey: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("JISU_APPKEY"),
    )
    railway_timeout_seconds: float = Field(
        default=8.0,
        gt=0,
        le=60,
        allow_inf_nan=False,
        validation_alias=AliasChoices("RAILWAY_TIMEOUT_SECONDS"),
    )
    railway_jisu_base_url: str = Field(
        default="https://api.jisuapi.com",
        validation_alias=AliasChoices("RAILWAY_JISU_BASE_URL"),
    )

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        normalized = value.strip()
        if normalized != "127.0.0.1":
            raise ValueError("应用只允许监听 127.0.0.1，避免暴露到本机之外")
        return normalized

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        normalized = value.strip()
        prefix = "sqlite:///"
        if not normalized.startswith(prefix):
            raise ValueError("仅支持 SQLite 数据库，格式为 sqlite:///路径")
        path = normalized.removeprefix(prefix)
        if not path or path == ":memory:" or path.startswith(":memory:"):
            raise ValueError("SQLite 数据库必须使用持久化文件路径")
        return normalized

    @field_validator("deepseek_model")
    @classmethod
    def _validate_deepseek_model(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("DEEPSEEK_MODEL 不能为空")
        return normalized

    @field_validator("deepseek_base_url")
    @classmethod
    def _validate_deepseek_base_url(cls, value: str) -> str:
        normalized = value.strip()
        if not (normalized.startswith("http://") or normalized.startswith("https://")):
            raise ValueError("DEEPSEEK_BASE_URL 必须以 http:// 或 https:// 开头")
        return normalized

    @field_validator("railway_jisu_base_url")
    @classmethod
    def _validate_railway_jisu_base_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if not (
            normalized.startswith("https://") or normalized.startswith("http://")
        ):
            raise ValueError("RAILWAY_JISU_BASE_URL 必须以 http:// 或 https:// 开头")
        return normalized

    @field_validator(
        "deepseek_api_key",
        "railway_api_key",
        "railway_jisu_appkey",
        "jisu_api_key",
        "jisu_appkey",
        mode="before",
    )
    @classmethod
    def _normalize_secret(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip()
            return normalized or None
        return value

    @model_validator(mode="after")
    def _resolve_railway_credential(self) -> Settings:
        candidates = (
            self.railway_jisu_appkey,
            self.jisu_api_key,
            self.jisu_appkey,
            self.railway_api_key,
        )
        resolved = next((item for item in candidates if item is not None), None)
        if resolved is not None:
            self.railway_api_key = resolved
        return self

    @property
    def sqlite_path(self) -> Path:
        return Path(self.database_url.removeprefix("sqlite:///"))


def format_config_error(error: ValidationError) -> str:
    messages = []
    for detail in error.errors(include_input=False):
        location = ".".join(str(part) for part in detail.get("loc", ())) or "配置"
        messages.append(f"{location}: {detail.get('msg', '配置不合法')}")
    return "；".join(messages)
