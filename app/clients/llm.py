"""LLM 构造：把 ``app_config.llm.*`` 的配置翻译成 langchain 的 ChatOpenAI。

与其它客户端的区别：``ChatOpenAI`` 构造期不建连、也没有廉价探活接口，
因此**不纳入** :class:`app.clients.manager.ClientManager` 的生命周期，
只按 ``LLMProfile`` 构造一次并注入到节点闭包里（构造本身无副作用）。

占位符（``<LLM_API_KEY>`` 等）在这里直接拦截，否则会得到一个
指向 ``<OPENAI_COMPATIBLE_BASE_URL>`` 的 DNS 错误，排查成本极高。
"""

from __future__ import annotations

from langchain_openai import ChatOpenAI

from app.conf import LLMProfile
from app.conf.app_config import PLACEHOLDER_RE

__all__ = ["LLMConfigError", "build_chat_model"]

ENV_PREFIX = "MEDQ_LLM"


class LLMConfigError(RuntimeError):
    """LLM 配置未就绪（占位符未替换）。"""


def _ensure(value: str, field: str, purpose: str) -> str:
    text = (value or "").strip()
    if not text or PLACEHOLDER_RE.match(text):
        env_key = f"{ENV_PREFIX}__{purpose.upper()}__{field.upper()}"
        raise LLMConfigError(
            f"LLM 配置未就绪：llm.{purpose}.{field} 仍是占位符，"
            f"请通过环境变量或 .env 设置 {env_key}"
        )
    return text


def build_chat_model(profile: LLMProfile, *, purpose: str = "chat") -> ChatOpenAI:
    """按 profile 构造 ChatOpenAI（异步调用用 ``ainvoke``）。

    ``purpose`` 只用于把报错信息指到正确的环境变量（``chat`` / ``fast``）。
    """
    model = _ensure(profile.model, "model", purpose)
    base_url = _ensure(profile.base_url, "base_url", purpose)
    api_key = _ensure(profile.api_key.get_secret_value(), "api_key", purpose)

    return ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,  # type: ignore[arg-type]  # langchain 接受 str，pydantic 会包成 SecretStr
        temperature=profile.temperature,
        max_tokens=profile.max_tokens,
        timeout=profile.timeout_seconds,
    )
