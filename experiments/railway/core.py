"""铁路在线数据源验证模块（Issue #12 / W01）。

仅用 Python 标准库。默认函数不访问网络；只有显式调用 probe_unauthenticated()
或 verify_live() 才会发出 HTTP 请求。所有脱敏逻辑避免把 appkey/AppCode/
Authorization 写入样本或日志。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parents[1]
FIXTURES_DIR = BASE_DIR / "fixtures"
SAMPLES_DIR = FIXTURES_DIR / "samples"

CST = timezone(timedelta(hours=8))
BUDGET_CAP_FEN = 3000  # 30 元
UA = "RailMind-Validation-Probe/1.0 (unauthenticated reachability check)"

REDACTED = "REDACTED"
SENSITIVE_KEY_RE = re.compile(
    r"(appkey|appcode|authorization|x-ca-key|x-ca-signature|token|secret|password|signature|api[_-]?key)",
    re.IGNORECASE,
)

# 仅保留不含敏感信息的响应头
SAFE_RESPONSE_HEADERS = {
    "content-type",
    "x-ca-error-code",
    "x-ca-error-message",
}

CREDENTIAL_ENV_NAMES = (
    "RAILWAY_JISU_APPKEY",
    "JISU_API_KEY",
    "JISU_APPKEY",
    "RAILWAY_ALIYUN_APPCODE",
    "ALIYUN_APPCODE",
    "ALIBABA_CLOUD_APPCODE",
    "RAILWAY_API_KEY",
    "DEEPSEEK_API_KEY",
)


def load_json(name: str, base: Path = FIXTURES_DIR) -> Any:
    path = base / name
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_candidates() -> list[dict[str, Any]]:
    data = load_json("candidates.json")
    return data["candidates"]


def load_routes() -> list[dict[str, Any]]:
    return load_json("routes.json")["routes"]


def load_probe_targets() -> list[dict[str, Any]]:
    return load_json("probe_targets.json")["targets"]


def load_evidence_matrix() -> dict[str, Any]:
    return load_json("evidence_matrix.json")


# ---------------------------------------------------------------------------
# 脱敏
# ---------------------------------------------------------------------------

def redact_url(url: str) -> str:
    """隐藏 URL 查询参数中的凭据值，保留结构与参数名。"""
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return url
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    redacted_pairs = []
    for k, v in pairs:
        if SENSITIVE_KEY_RE.search(k):
            redacted_pairs.append((k, REDACTED))
        else:
            redacted_pairs.append((k, v))
    return urllib.parse.urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urllib.parse.urlencode(redacted_pairs),
            parts.fragment,
        )
    )


def redact_text(text: str) -> str:
    """遮蔽常见凭据形式；用于样本与错误消息写入前兜底。"""
    if not text:
        return text
    out = re.sub(
        r"(?i)\b(appkey|appcode|api[_-]?key|token|secret|password)=([^&\s\"']+)",
        lambda m: f"{m.group(1)}={REDACTED}",
        text,
    )
    def _mask_auth(match: re.Match[str]) -> str:
        token = match.group(2)
        if token.strip("`") in {"...", REDACTED, "<appcode>"}:
            return match.group(1) + token
        return match.group(1) + REDACTED

    out = re.sub(
        r"(?i)(Authorization\s*:\s*(?:APPCODE|Bearer)\s+)([^\s\"',}]+)",
        _mask_auth,
        out,
    )
    out = re.sub(
        r"(?i)(X-Ca-(?:Key|Signature)\s*:\s*)([^\s\"',}]+)",
        lambda m: f"{m.group(1)}{REDACTED}",
        out,
    )
    return out


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """仅保留允许公开的诊断头，丢弃 Authorization/Cookie/请求凭据。"""
    safe: dict[str, str] = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in SAFE_RESPONSE_HEADERS and not SENSITIVE_KEY_RE.search(lk):
            safe[lk] = redact_text(str(v))
    return safe


def load_env_file(path: Path) -> dict[str, str]:
    """解析简单 KEY=VALUE 格式的 .env 文件，忽略空行与 # 注释，不记录值。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def resolve_env(
    env: dict[str, str] | None = None,
    env_file: Path | None = None,
) -> dict[str, str]:
    """显式传入的 env 原样使用；否则读取仓库根目录 .env 并由进程环境变量覆盖。"""
    if env is not None:
        return dict(env)
    path = env_file if env_file is not None else REPO_ROOT / ".env"
    merged = load_env_file(path)
    merged.update(os.environ)
    return merged


def scan_credential_env(
    env: dict[str, str] | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """只报告存在的环境变量名，永不返回或打印值。"""
    source = resolve_env(env, env_file)
    present = [name for name in CREDENTIAL_ENV_NAMES if source.get(name)]
    return {"present_names": present, "values_exposed": False}


# ---------------------------------------------------------------------------
# 基础解析
# ---------------------------------------------------------------------------

def parse_price_fen(value: Any) -> int | None:
    """人民币元字符串/数字 -> 分；空串、'--'、<=0（文档用于无席位）返回 None。"""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s in {"--", "-", "无"}:
        return None
    try:
        amount = Decimal(s)
    except InvalidOperation:
        return None
    if amount <= 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_duration_minutes(value: Any) -> int | None:
    """兼容文档中出现的 '5时49分'、'06:40'、'21'（分钟）三种格式。"""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s in {"-", "--"}:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.fullmatch(r"(?:(\d+)\s*(?:小时|时|h))?\s*(?:(\d+)\s*(?:分钟|分|min))?", s)
    if m and (m.group(1) is not None or m.group(2) is not None):
        return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    if re.fullmatch(r"\d+", s):
        return int(s)
    return None


def parse_int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    s = str(value).strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return None


def parse_availability_text(raw: Any) -> dict[str, Any]:
    """统一解析余票文本。

    支持：
      - 数字字符串 -> COUNT，remaining=n
      - '无' -> NO，remaining=0
      - '--' -> NOT_OFFERED（无此席别）
      - '有'/'充足' -> YES_UNKNOWN_COUNT（可用但无张数）
      - 缺失/空/未知值 -> UNKNOWN
    未知绝不当成可用。
    """
    if raw is None:
        return {"status": "UNKNOWN", "available": None, "remaining": None, "raw": None}
    s = str(raw).strip()
    if s == "":
        return {"status": "UNKNOWN", "available": None, "remaining": None, "raw": raw}
    if s in {"-", "--", "—"}:
        return {"status": "NOT_OFFERED", "available": False, "remaining": None, "raw": raw}
    if s == "无":
        return {"status": "NO", "available": False, "remaining": 0, "raw": raw}
    if re.fullmatch(r"\d+", s):
        n = int(s)
        return {"status": "COUNT", "available": n > 0, "remaining": n, "raw": raw}
    if s in {"有", "充足"}:
        return {"status": "YES_UNKNOWN_COUNT", "available": True, "remaining": None, "raw": raw}
    return {"status": "UNKNOWN", "available": None, "remaining": None, "raw": raw}


def check_passenger_fit(availability: dict[str, Any], passenger_count: int) -> str:
    """根据余票语义判断能否满足人数：返回 YES / NO / UNKNOWN。

    - 数字余票：直接比较；
    - 无票/无此席别：NO；
    - 只有“有/充足”而无张数：1 人可判定 YES，>=2 人返回 UNKNOWN（待核实）；
    - 未知：UNKNOWN（不得当作可用）。
    """
    if not 1 <= passenger_count <= 5:
        raise ValueError("passenger_count must be between 1 and 5")
    status = availability.get("status")
    if status == "COUNT":
        remaining = availability.get("remaining")
        return "YES" if remaining is not None and remaining >= passenger_count else "NO"
    if status in {"NO", "NOT_OFFERED"}:
        return "NO"
    if status == "YES_UNKNOWN_COUNT":
        return "YES" if passenger_count == 1 else "UNKNOWN"
    return "UNKNOWN"

