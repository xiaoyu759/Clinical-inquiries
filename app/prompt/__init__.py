"""Prompt 层：从 ``prompts/`` 加载模板并做变量替换。

用法::

    from app.prompt import render
    prompt = render("keyword_extract", query="统计心内科上个月的门诊量")

约定（CLAUDE.md）：所有 Prompt 落 ``prompts/*.txt``，代码里不内联长 Prompt；
改模板要同步 ``prompts/CHANGELOG.md``。
"""

from __future__ import annotations

from app.prompt.loader import (
    PLACEHOLDER_RE,
    PROMPTS_DIR,
    PromptNotFoundError,
    PromptVariableError,
    load_prompt,
    placeholders,
    render,
    render_text,
)

__all__ = [
    "PLACEHOLDER_RE",
    "PROMPTS_DIR",
    "PromptNotFoundError",
    "PromptVariableError",
    "load_prompt",
    "placeholders",
    "render",
    "render_text",
]
