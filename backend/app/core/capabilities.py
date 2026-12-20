from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings


@dataclass(frozen=True)
class Capability:
    name: str
    label: str
    available: bool
    reason: str | None


def evaluate_capabilities(settings: Settings) -> dict[str, Capability]:
    """仅根据本机配置与已交付资源判断能力，不发起任何外部请求或付费调用。"""

    return {
        "deepseek": _credential_capability(
            "deepseek",
            "DeepSeek 对话生成",
            settings.deepseek_api_key is not None,
            "未配置 DEEPSEEK_API_KEY",
        ),
        "railway_query": _credential_capability(
            "railway_query",
            "在线铁路查询",
            settings.railway_api_key is not None,
            "未配置 RAILWAY_API_KEY",
        ),
        "nlp_model": _artifact_capability(
            "nlp_model",
            "本地语义模型",
            settings.nlp_model_dir,
            "本地语义模型尚未安装",
        ),
        "knowledge_index": _artifact_capability(
            "knowledge_index",
            "铁路知识索引",
            settings.knowledge_index_dir,
            "铁路知识索引尚未构建",
        ),
        "speech": _artifact_capability(
            "speech",
            "本地语音转写",
            settings.speech_model_dir,
            "本地语音模型尚未安装",
        ),
    }


def missing_capabilities(capabilities: dict[str, Capability]) -> list[str]:
    return [name for name, capability in capabilities.items() if not capability.available]


def _credential_capability(
    name: str,
    label: str,
    available: bool,
    missing_reason: str,
) -> Capability:
    return Capability(
        name=name,
        label=label,
        available=available,
        reason=None if available else missing_reason,
    )


def _artifact_capability(
    name: str,
    label: str,
    directory: Path,
    missing_reason: str,
) -> Capability:
    available = _has_artifact_content(directory)
    return Capability(
        name=name,
        label=label,
        available=available,
        reason=None if available else missing_reason,
    )


def _has_artifact_content(directory: Path) -> bool:
    try:
        resolved = directory.resolve(strict=True)
    except OSError:
        return False
    if not resolved.is_dir():
        return False
    try:
        return any(candidate.is_file() for candidate in resolved.rglob("*"))
    except OSError:
        return False
