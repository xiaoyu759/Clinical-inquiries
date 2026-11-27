"""``_shared`` 的小工具：消息文本提取与截断识别（都是纯函数）。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from app.agent.nodes._shared import (
    TRUNCATED_HINT,
    dedupe,
    finish_reason,
    join_keywords,
    message_text,
    truncation_note,
)


def test_dedupe_keeps_order_and_drops_blank() -> None:
    assert dedupe([" 科室 ", "", "科室", "月份"]) == ["科室", "月份"]


def test_join_keywords_merges_groups() -> None:
    assert join_keywords([["科室"], ["月份", "科室"], []]) == "科室 月份"


def test_message_text_reads_string_content() -> None:
    assert message_text(AIMessage(content="hello")) == "hello"


def test_message_text_reads_content_blocks() -> None:
    """有的网关把文本放在内容块数组里，节点不能因此丢掉整段输出。"""
    message = AIMessage(content=[{"type": "text", "text": "SELECT 1"}])  # type: ignore[arg-type]
    assert message_text(message) == "SELECT 1"


def test_finish_reason_defaults_to_empty() -> None:
    assert finish_reason(AIMessage(content="x")) == ""
    assert finish_reason(object()) == ""


def test_truncation_note_only_for_length() -> None:
    truncated = AIMessage(content="", response_metadata={"finish_reason": "length"})
    stopped = AIMessage(content="ok", response_metadata={"finish_reason": "stop"})

    assert truncation_note(truncated) == TRUNCATED_HINT
    assert truncation_note(stopped) == ""
