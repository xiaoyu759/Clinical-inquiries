"""LLM 构造测试：占位符拦截、参数透传。不发起任何网络请求。"""

from __future__ import annotations

import pytest

from app.clients import LLMConfigError, build_chat_model
from app.conf import LLMProfile


def test_placeholder_profile_raises_with_env_hint() -> None:
    with pytest.raises(LLMConfigError) as exc:
        build_chat_model(LLMProfile(), purpose="fast")

    message = str(exc.value)
    assert "MEDQ_LLM__FAST__MODEL" in message  # 明确指出该配哪个变量


def test_builds_model_from_profile() -> None:
    profile = LLMProfile(
        base_url="https://api.example.com/v1",
        api_key="sk-test",
        model="test-model",
        temperature=0.2,
        max_tokens=256,
        timeout_seconds=15,
    )

    model = build_chat_model(profile)

    assert model.model_name == "test-model"
    assert model.temperature == 0.2
    assert model.max_tokens == 256
    assert "api.example.com" in str(model.openai_api_base)


def test_empty_string_credentials_are_rejected() -> None:
    profile = LLMProfile(base_url="", api_key="k", model="m")
    with pytest.raises(LLMConfigError):
        build_chat_model(profile)
