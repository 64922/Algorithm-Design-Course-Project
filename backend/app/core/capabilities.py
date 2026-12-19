from __future__ import annotations

from dataclasses import dataclass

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
        "nlp_model": _missing("nlp_model", "本地语义模型", "本地语义模型尚未安装"),
        "knowledge_index": _missing("knowledge_index", "铁路知识索引", "铁路知识索引尚未构建"),
        "speech": _missing("speech", "本地语音转写", "本地语音模型尚未安装"),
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


def _missing(name: str, label: str, reason: str) -> Capability:
    return Capability(name=name, label=label, available=False, reason=reason)
