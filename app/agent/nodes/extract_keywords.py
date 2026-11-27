"""节点 1 ``extract_keywords``：把自然语言问题抽成三类关键词。

解析容错分三层，保证「模型输出不规范」不会直接炸掉整个问数流程：

1. 去掉 Markdown 代码围栏（```json / ```）与首尾空白；
2. ``json.loads`` 失败时，截取第一个 ``{`` 到最后一个 ``}`` 再试一次（模型爱在前后加解释）；
3. 仍失败则记 warning 并返回空 ``Keywords``，由下游自然降级。

唯一会上写 ``state["error"]`` 的情况是 LLM 调用本身失败（网络/鉴权），
因为这属于基础设施故障，需要由统一错误节点决定重试还是终止（CLAUDE.md 规则 8）。
"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from app.agent.nodes._shared import dedupe, message_text, truncation_note
from app.agent.state import AgentState, Keywords
from app.core import logger
from app.prompt import PromptVariableError, render

__all__ = [
    "PROMPT_NAME",
    "make_extract_keywords_node",
    "parse_keywords",
    "strip_code_fence",
]

#: 兼容旧调用名：文本提取逻辑已上移到 ``_shared.message_text`` 供多个节点复用
_message_text = message_text

PROMPT_NAME = "keyword_extract"

_FENCE_RE = re.compile(r"```[A-Za-z]*\s*")
# 兼容模型可能用的近义键名
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "metrics": ("metric_keywords", "metrics", "metric"),
    "dimensions": ("dimension_keywords", "dimensions", "dimension"),
    "values": ("value_keywords", "values", "value"),
}
_LIST_SPLIT_RE = re.compile(r"[,，、;；]")


def strip_code_fence(raw: str) -> str:
    """去掉 Markdown 代码围栏，保留内部文本。"""
    return _FENCE_RE.sub("", raw).strip()


def _loads(text: str) -> Any | None:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _json_slice(text: str) -> str | None:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return text[start : end + 1]


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return dedupe(_LIST_SPLIT_RE.split(value))
    if isinstance(value, (list, tuple, set)):
        return dedupe(str(item) for item in value if item is not None)
    return dedupe([str(value)])


def parse_keywords(raw: str) -> Keywords | None:
    """解析模型输出；完全无法解析时返回 ``None``（由调用方兜底）。"""
    text = strip_code_fence(raw or "")
    if not text:
        return None

    data = _loads(text)
    if data is None:
        sliced = _json_slice(text)
        data = _loads(sliced) if sliced else None
    if not isinstance(data, dict):
        return None

    return Keywords(
        metrics=_as_list(next((data[k] for k in _FIELD_ALIASES["metrics"] if k in data), None)),
        dimensions=_as_list(
            next((data[k] for k in _FIELD_ALIASES["dimensions"] if k in data), None)
        ),
        values=_as_list(next((data[k] for k in _FIELD_ALIASES["values"] if k in data), None)),
    )


def make_extract_keywords_node(
    model: BaseChatModel,
    *,
    prompt_name: str = PROMPT_NAME,
):
    """构造节点 1。``model`` 建议用 ``build_chat_model(cfg.llm.fast, purpose="fast")``。"""

    async def extract_keywords(state: AgentState) -> dict[str, Any]:
        query = (state.get("query") or "").strip()
        if not query:
            logger.warning("关键词抽取跳过：query 为空")
            return {"keywords": Keywords()}

        try:
            prompt = render(prompt_name, query=query)
        except PromptVariableError as exc:  # 模板损坏属于部署问题，直接暴露
            logger.error("Prompt 渲染失败 | prompt={} error={}", prompt_name, exc)
            raise

        try:
            message = await model.ainvoke([HumanMessage(content=prompt)])
        except Exception as exc:
            logger.error("关键词抽取调用 LLM 失败 | error={}", exc)
            return {"keywords": Keywords(), "error": f"关键词抽取失败: {exc}"}

        keywords = parse_keywords(message_text(message))
        if keywords is None:
            note = truncation_note(message)
            if note:
                # 截断属于配置问题（max_tokens 太小），必须让调用方看见而不是静默降级
                logger.error(
                    "关键词抽取输出不完整 | {} | raw={}", note, message_text(message)[:200]
                )
                return {"keywords": Keywords(), "error": f"关键词抽取失败：{note}"}
            logger.warning(
                "关键词抽取解析失败，返回空关键词兜底 | raw={}", message_text(message)[:200]
            )
            return {"keywords": Keywords()}

        logger.info(
            "关键词抽取完成 | metrics={} dimensions={} values={}",
            keywords.metrics,
            keywords.dimensions,
            keywords.values,
        )
        return {"keywords": keywords}

    return extract_keywords
