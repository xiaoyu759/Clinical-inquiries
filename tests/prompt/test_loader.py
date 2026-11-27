"""Prompt 加载器测试：替换语义、缺变量报错、路径穿越拦截。"""

from __future__ import annotations

import pytest

from app.prompt import (
    PromptNotFoundError,
    PromptVariableError,
    load_prompt,
    placeholders,
    render,
    render_text,
)


def test_load_prompt_accepts_name_with_or_without_suffix() -> None:
    assert load_prompt("keyword_extract") == load_prompt("keyword_extract.txt")


def test_render_replaces_placeholder() -> None:
    text = render("keyword_extract", query="统计心内科上个月的门诊量")

    assert "统计心内科上个月的门诊量" in text
    assert "{query}" not in text


def test_template_json_example_is_not_treated_as_placeholder() -> None:
    """Prompt 里的 {"metric_keywords": [...]} 是合法 JSON，不应被当成占位符。"""
    template = load_prompt("keyword_extract")

    assert placeholders(template) == {"query"}
    assert '{"metric_keywords"' in template


def test_missing_variable_raises() -> None:
    with pytest.raises(PromptVariableError) as exc:
        render("keyword_extract")
    assert "query" in str(exc.value)


def test_extra_variables_are_ignored() -> None:
    assert render_text("你好 {name}", {"name": "世界", "unused": 1}) == "你好 世界"


def test_render_text_converts_non_string_values() -> None:
    assert render_text("前 {n} 条", {"n": 5}) == "前 5 条"


@pytest.mark.parametrize("name", ["../conf/app_config", "/etc/passwd", "a/b", ""])
def test_rejects_path_traversal(name: str) -> None:
    with pytest.raises(PromptVariableError):
        load_prompt(name)


def test_missing_file_raises() -> None:
    with pytest.raises(PromptNotFoundError):
        load_prompt("no_such_prompt")
