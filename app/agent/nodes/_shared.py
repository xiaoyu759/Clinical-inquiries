"""节点间共用的小工具（不涉及任何 IO）。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from app.agent.state import Keywords

__all__ = [
    "TRUNCATED_HINT",
    "dedupe",
    "finish_reason",
    "fuzzy_like_patterns",
    "get_keywords",
    "join_keywords",
    "message_text",
    "truncation_note",
]

#: SQL 里两侧都带通配符的 LIKE：``LIKE '%科%'``。这不是精确匹配，结果必然可能夹带
#: 名称相近的记录；用户要知道这一点，否则会把 4 行当成"就是这 4 个科室"。
_FUZZY_LIKE_RE = re.compile(r"""like\s+['"]%([^%'"]{1,32})%['"]""", re.IGNORECASE)

#: 输出被 ``max_tokens`` 截断时的提示：推理型模型（qwen4-max 等）的思维链也计入
#: ``max_tokens``，预算给小了就会出现「思维链吃满、正文为空」，报错却看不出来。
TRUNCATED_HINT = (
    "模型输出被截断（finish_reason=length，推理 token 吃满 max_tokens），"
    "请调大 llm.fast / llm.chat 的 max_tokens"
)


def dedupe(items: Iterable[str]) -> list[str]:
    """去空白、去空串、按首次出现顺序去重。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def fuzzy_like_patterns(sql: str) -> list[str]:
    """SQL 里 ``LIKE '%x%'`` 的 x（两侧都通配 = 包含匹配，不是精确匹配）。"""
    return dedupe(match.group(1) for match in _FUZZY_LIKE_RE.finditer(sql or ""))


def join_keywords(groups: Iterable[Sequence[str]]) -> str:
    """把多组关键词拼成一句检索文本（供 embedding 使用）。"""
    merged: list[str] = []
    for group in groups:
        merged.extend(group)
    return " ".join(dedupe(merged))


def get_keywords(state: dict) -> Keywords:
    """容错读取 ``state["keywords"]``：可能是模型、dict 或缺失。"""
    raw = state.get("keywords")
    if isinstance(raw, Keywords):
        return raw
    if isinstance(raw, dict):
        return Keywords.model_validate(raw)
    return Keywords()


def finish_reason(message: Any) -> str:
    """读取模型返回的 ``finish_reason``（``length`` 表示被 ``max_tokens`` 截断）。"""
    meta = getattr(message, "response_metadata", None) or {}
    if not isinstance(meta, dict):
        return ""
    return str(meta.get("finish_reason") or "")


def truncation_note(message: Any) -> str:
    """被截断时返回一句可操作提示，否则空串（供日志与 error 文本拼接）。"""
    return TRUNCATED_HINT if finish_reason(message) == "length" else ""


def message_text(message: Any) -> str:
    """取模型输出的纯文本（兼容 ``content`` 为字符串或内容块数组）。

    OpenAI 兼容网关、Anthropic 风格的多模态返回都可能把文本放在
    ``content=[{"type": "text", "text": ...}]`` 里，节点只关心拼起来的文本。
    """
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return str(content)
