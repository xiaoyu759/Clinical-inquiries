"""Prompt 加载与变量替换。

刻意不用 Jinja2（CLAUDE.md「不要引入未选型组件」）：模板里只用 ``{变量名}``
这一种语法，靠正则替换完成，行为可预测、零依赖。

约定：模板中的 JSON 示例必须是**合法 JSON**（键带引号），
因为 ``{key}`` 后面紧跟引号，不会被识别成占位符；若某天真需要输出裸花括号，
请显式写成带引号的 JSON。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from app.conf.app_config import REPO_ROOT

__all__ = [
    "PROMPTS_DIR",
    "PromptNotFoundError",
    "PromptVariableError",
    "load_prompt",
    "placeholders",
    "render",
    "render_text",
]

PROMPTS_DIR = REPO_ROOT / "prompts"

# 只接受「单层文件名.txt」，从根上阻断 ../ 之类的路径穿越
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+\.txt$")
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class PromptNotFoundError(FileNotFoundError):
    """Prompt 文件不存在。"""


class PromptVariableError(ValueError):
    """模板占位符与传入变量不匹配（通常是漏传）。"""


def _resolve(name: str) -> Path:
    raw = name.strip()
    if not raw:
        raise PromptVariableError("Prompt 名称不能为空")
    if not raw.endswith(".txt"):
        raw = f"{raw}.txt"
    if not _NAME_RE.match(raw):
        raise PromptVariableError(
            f"非法的 Prompt 名称: {name!r}（只允许 prompts/ 下的单层 .txt 文件）"
        )
    path = PROMPTS_DIR / raw
    if not path.is_file():
        raise PromptNotFoundError(f"Prompt 文件不存在: {path}")
    return path


@lru_cache(maxsize=64)
def load_prompt(name: str) -> str:
    """按名称读取 Prompt 原文（``keyword_extract`` 与 ``keyword_extract.txt`` 等价）。"""
    return _resolve(name).read_text(encoding="utf-8")


def placeholders(template: str) -> set[str]:
    """返回模板里出现的 ``{变量名}`` 集合，便于自检与测试。"""
    return set(PLACEHOLDER_RE.findall(template))


def render_text(template: str, variables: Mapping[str, object]) -> str:
    """替换 ``{变量名}``；缺失变量直接报错，避免把未替换的占位符发给模型。"""
    required = placeholders(template)
    missing = sorted(required - set(variables))
    if missing:
        raise PromptVariableError(f"Prompt 缺少变量: {missing}")

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in variables:
            return match.group(0)
        value = variables[key]
        return value if isinstance(value, str) else str(value)

    return PLACEHOLDER_RE.sub(_sub, template)


def render(name: str, /, **variables: object) -> str:
    """读取并渲染 Prompt。用法：``render("keyword_extract", query="...")``。"""
    return render_text(load_prompt(name), variables)
