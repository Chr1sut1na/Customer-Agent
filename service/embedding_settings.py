"""向量检索配置的纯校验与解析层。

这个模块刻意不联网、不依赖 Qt，也不复用 ``utils.llm_provider`` 的能力校验：
那边会把任何名字里带 embedding 的模型判为「不支持工具调用」并直接拒绝，
而向量模型本来就只负责把文本转成向量。

调用方（设置页、脚本、索引服务）都从这里取同一份规范化结果，避免三处
各自解释一遍配置。
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

VECTOR_BACKENDS = ("auto", "chroma", "numpy")
BACKEND_LABELS = {
    "auto": "auto（优先 Chroma，不可用时降级 numpy）",
    "chroma": "chroma（向量库，缺失即报错）",
    "numpy": "numpy（直接读 SQLite 向量）",
}

#: 界面下拉里给出的常见 embedding 模型，仍允许自由输入其它名称。
SUGGESTED_MODELS = (
    "BAAI/bge-m3",
    "BAAI/bge-large-zh-v1.5",
    "BAAI/bge-small-zh-v1.5",
    "netease-youdao/bce-embedding-base_v1",
    "Pro/BAAI/bge-m3",
    "text-embedding-3-small",
    "text-embedding-3-large",
)

#: 这些环境变量会覆盖配置文件里的同名字段，界面上必须显式告警。
ENV_OVERRIDES = (
    ("EMBEDDING_MODEL", "model_name", "模型名称"),
    ("EMBEDDING_API_KEY", "api_key", "API Key"),
    ("EMBEDDING_API_BASE", "api_base", "API Base URL"),
)


class EmbeddingSettingsError(ValueError):
    """带安全文案的配置错误，可以直接展示给用户。"""

    def __init__(self, code: str, message: str, field: str = ""):
        super().__init__(message)
        self.code = code
        self.safe_message = message
        self.field = field


@dataclass(frozen=True)
class EmbeddingSettings:
    """规范化后的向量检索配置快照。"""

    enabled: bool
    vector_backend: str
    model_name: str
    api_key: str
    api_base: str
    allow_local_endpoint: bool
    dim: int
    batch_size: int
    query_timeout: float
    build_timeout: float
    top_k: int
    min_score: float

    @property
    def usable(self) -> bool:
        """是否有足够的参数真正发起向量化调用。"""
        return bool(self.enabled and self.model_name and self.api_key)

    def to_config_dict(self) -> dict[str, Any]:
        """写回 config.json 的 ``embedding`` 段。"""
        return {
            "enabled": self.enabled,
            "vector_backend": self.vector_backend,
            "model_name": self.model_name,
            "api_key": self.api_key,
            "api_base": self.api_base,
            "allow_local_endpoint": self.allow_local_endpoint,
            "dim": self.dim,
            "batch_size": self.batch_size,
            "query_timeout": self.query_timeout,
            "build_timeout": self.build_timeout,
            "top_k": self.top_k,
            "min_score": self.min_score,
        }


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "y"}


def _as_int(value: Any, default: int, field: str, label: str, minimum: int) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise EmbeddingSettingsError(
            "invalid_number", f"{label}必须是整数", field
        ) from exc
    if parsed < minimum:
        raise EmbeddingSettingsError(
            "invalid_number", f"{label}不能小于 {minimum}", field
        )
    return parsed


def _as_float(
    value: Any,
    default: float,
    field: str,
    label: str,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
) -> float:
    if value is None or value == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise EmbeddingSettingsError(
            "invalid_number", f"{label}必须是数字", field
        ) from exc
    if minimum is not None and parsed < minimum:
        raise EmbeddingSettingsError(
            "invalid_number", f"{label}不能小于 {minimum:g}", field
        )
    if maximum is not None and parsed > maximum:
        raise EmbeddingSettingsError(
            "invalid_number", f"{label}不能大于 {maximum:g}", field
        )
    return parsed


def _host_is_local_or_private(host: str) -> bool:
    normalized = (host or "").strip("[]").lower()
    if not normalized:
        return False
    if normalized in {"localhost", "localhost.localdomain"} or normalized.endswith(
        ".localhost"
    ):
        return True
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
        or address.is_multicast
        or address in ipaddress.ip_network("100.64.0.0/10")
    )


def normalize_api_base(api_base: str, allow_local_endpoint: bool) -> str:
    """校验 Base URL；留空表示复用 LLM 的地址。

    与 LLM 端的策略保持一致：远程端点必须是 HTTPS，http 或本地/私有地址
    只有在用户显式勾选「允许本地端点」后才放行。
    """
    base = (api_base or "").strip().rstrip("/")
    if not base:
        return ""
    parsed = urlsplit(base)
    if not parsed.scheme or not parsed.netloc or parsed.username or parsed.password:
        raise EmbeddingSettingsError(
            "invalid_api_base",
            "API Base URL 格式无效，且不能包含账号或密码",
            "api_base",
        )
    if parsed.query or parsed.fragment:
        raise EmbeddingSettingsError(
            "invalid_api_base",
            "API Base URL 不能包含 query 或 fragment",
            "api_base",
        )

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise EmbeddingSettingsError(
            "insecure_api_base", "API Base URL 只支持 HTTP 或 HTTPS", "api_base"
        )

    host = (parsed.hostname or "").lower()
    if _host_is_local_or_private(host):
        if not allow_local_endpoint:
            raise EmbeddingSettingsError(
                "endpoint_trust_required",
                "本地或私有网络的 Base URL 需要先勾选「允许本地端点」",
                "api_base",
            )
        return base

    if scheme != "https":
        raise EmbeddingSettingsError(
            "insecure_api_base",
            "远程 API Base URL 必须使用 HTTPS；本地端点请勾选「允许本地端点」",
            "api_base",
        )
    return base


def normalize_settings(raw: Mapping[str, Any] | None) -> EmbeddingSettings:
    """把任意来源的字典规范化成强类型快照，非法值抛 ``EmbeddingSettingsError``。"""
    data: Mapping[str, Any] = raw or {}

    backend = str(data.get("vector_backend") or "auto").strip().lower()
    if backend not in VECTOR_BACKENDS:
        raise EmbeddingSettingsError(
            "invalid_backend",
            "向量库后端必须为 auto、chroma 或 numpy",
            "vector_backend",
        )

    enabled = _as_bool(data.get("enabled"))
    allow_local = _as_bool(data.get("allow_local_endpoint"))
    model_name = str(data.get("model_name") or "").strip()
    api_base = normalize_api_base(str(data.get("api_base") or ""), allow_local)

    # 先校验所有数值字段，再检查必填项：格式错误比"没填模型名"更具体，
    # 用户按提示改完数字后才会遇到下一条提示。
    dim = _as_int(data.get("dim"), 0, "dim", "向量维度", 0)
    batch_size = _as_int(data.get("batch_size"), 32, "batch_size", "批大小", 1)
    query_timeout = _as_float(
        data.get("query_timeout"), 1.5, "query_timeout", "查询超时", minimum=0.1
    )
    build_timeout = _as_float(
        data.get("build_timeout"), 60.0, "build_timeout", "建库超时", minimum=1.0
    )
    top_k = _as_int(data.get("top_k"), 5, "top_k", "召回数量", 1)
    min_score = _as_float(
        data.get("min_score"),
        0.35,
        "min_score",
        "最低相似度",
        minimum=0.0,
        maximum=1.0,
    )

    if enabled and not model_name:
        raise EmbeddingSettingsError(
            "missing_model_name",
            "启用向量检索时必须填写 embedding 模型名称",
            "model_name",
        )

    return EmbeddingSettings(
        enabled=enabled,
        vector_backend=backend,
        model_name=model_name,
        api_key=str(data.get("api_key") or "").strip(),
        api_base=api_base,
        allow_local_endpoint=allow_local,
        dim=dim,
        batch_size=batch_size,
        query_timeout=query_timeout,
        build_timeout=build_timeout,
        top_k=top_k,
        min_score=min_score,
    )


def inspect_embedding_draft(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """无副作用地检查一份草稿，供界面即时反馈使用。

    返回 ``state``：``disabled``（未启用）、``incomplete``（启用但缺参数）、
    ``ready``（参数齐全）、``invalid``（格式错误）。
    """
    try:
        settings = normalize_settings(raw)
    except EmbeddingSettingsError as exc:
        state = "incomplete" if exc.code == "missing_model_name" else "invalid"
        return {
            "state": state,
            "error": exc,
            "settings": None,
            "message": exc.safe_message,
        }

    if not settings.enabled:
        return {
            "state": "disabled",
            "error": None,
            "settings": settings,
            "message": "向量检索已关闭，检索将只走关键词通道",
        }
    if not settings.model_name:
        return {
            "state": "incomplete",
            "error": None,
            "settings": settings,
            "message": "缺少模型名称",
        }
    if not settings.api_key:
        return {
            "state": "incomplete",
            "error": None,
            "settings": settings,
            "message": "缺少 API Key（留空时才会复用 LLM 的 Key）",
        }
    return {
        "state": "ready",
        "error": None,
        "settings": settings,
        "message": "参数齐全",
    }


def env_overrides() -> list[dict[str, str]]:
    """列出当前被环境变量覆盖、导致界面值不生效的字段。"""
    found: list[dict[str, str]] = []
    for env_name, field, label in ENV_OVERRIDES:
        value = os.getenv(env_name)
        if value:
            found.append({"env": env_name, "field": field, "label": label})
    return found


def effective_value(settings: EmbeddingSettings, field: str) -> str:
    """返回运行时真正生效的值：环境变量优先，其次配置，最后回落 LLM。"""
    env_name = next((name for name, target, _ in ENV_OVERRIDES if target == field), "")
    if env_name:
        value = os.getenv(env_name)
        if value:
            return value
    return getattr(settings, field, "")


def resolve_credentials(settings: EmbeddingSettings) -> tuple[str, str]:
    """解析实际使用的 (api_key, api_base)，与 ``EmbeddingClient.from_config`` 一致。"""
    from config import config

    api_key = (
        os.getenv("EMBEDDING_API_KEY")
        or settings.api_key
        or config.get("llm.api_key", "")
        or ""
    )
    api_base = (
        os.getenv("EMBEDDING_API_BASE")
        or settings.api_base
        or config.get("llm.api_base", "")
        or ""
    )
    return str(api_key), str(api_base)


def fingerprint(settings: EmbeddingSettings) -> str:
    """模型身份指纹：模型名 + 维度，用于判断索引是否由别的模型生成。"""
    return f"{settings.model_name}|{settings.dim}"
