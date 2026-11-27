"""节点 1 ``extract_keywords`` 测试：解析容错、兜底、Prompt 渲染与增量返回。"""

from __future__ import annotations

import json

import pytest

from app.agent.nodes import make_extract_keywords_node, parse_keywords
from app.agent.state import Keywords, initial_state
from tests.agent.conftest import FakeChatModel

GOOD_JSON = json.dumps(
    {
        "metric_keywords": ["门诊量"],
        "dimension_keywords": ["科室", "月份"],
        "value_keywords": ["心内科"],
    },
    ensure_ascii=False,
)


def state_of(query: str = "统计心内科上个月的门诊量") -> dict:
    return dict(initial_state("req-test", query, 2))


# --- 解析层（纯函数） ---------------------------------------------------------


def test_parse_plain_json() -> None:
    keywords = parse_keywords(GOOD_JSON)

    assert keywords is not None
    assert keywords.metrics == ["门诊量"]
    assert keywords.dimensions == ["科室", "月份"]
    assert keywords.values == ["心内科"]


def test_parse_fenced_json() -> None:
    raw = f"```json\n{GOOD_JSON}\n```"

    keywords = parse_keywords(raw)

    assert keywords is not None
    assert keywords.metrics == ["门诊量"]


def test_parse_fence_without_language() -> None:
    assert parse_keywords(f"```\n{GOOD_JSON}\n```").metrics == ["门诊量"]  # type: ignore[union-attr]


def test_parse_json_with_leading_prose() -> None:
    raw = f"好的，抽取结果如下：\n{GOOD_JSON}\n希望有帮助。"

    keywords = parse_keywords(raw)

    assert keywords is not None
    assert keywords.values == ["心内科"]


@pytest.mark.parametrize(
    "raw",
    [
        "抱歉，我无法理解这个问题。",
        "{不是合法 JSON}",
        "",
        "[]",
        '{"metric_keywords": ["门诊量"]',
    ],
)
def test_parse_returns_none_for_garbage(raw: str) -> None:
    assert parse_keywords(raw) is None


def test_parse_accepts_alias_keys() -> None:
    raw = json.dumps(
        {"metrics": ["门诊量"], "dimensions": ["科室"], "values": ["心内科"]},
        ensure_ascii=False,
    )

    keywords = parse_keywords(raw)

    assert keywords is not None
    assert (keywords.metrics, keywords.dimensions, keywords.values) == (
        ["门诊量"],
        ["科室"],
        ["心内科"],
    )


def test_parse_splits_string_values_and_dedupes() -> None:
    raw = json.dumps(
        {"metric_keywords": "门诊量，平均住院日", "dimension_keywords": ["科室", " 科室 ", ""]},
        ensure_ascii=False,
    )

    keywords = parse_keywords(raw)

    assert keywords is not None
    assert keywords.metrics == ["门诊量", "平均住院日"]
    assert keywords.dimensions == ["科室"]


def test_parse_missing_keys_gives_empty_lists() -> None:
    keywords = parse_keywords("{}")

    assert keywords == Keywords()


# --- 节点层 ------------------------------------------------------------------


async def test_node_writes_only_keywords_increment() -> None:
    model = FakeChatModel(GOOD_JSON)
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    delta = await node(state_of())  # type: ignore[arg-type]

    assert set(delta) == {"keywords"}
    assert isinstance(delta["keywords"], Keywords)
    assert delta["keywords"].metrics == ["门诊量"]


async def test_node_renders_question_into_prompt() -> None:
    model = FakeChatModel(GOOD_JSON)
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    await node(state_of("按科室统计本季度药品收入占比"))  # type: ignore[arg-type]

    messages = model.calls[0]
    assert len(messages) == 1
    assert "按科室统计本季度药品收入占比" in messages[0].content
    assert "{query}" not in messages[0].content  # 占位符已被替换


async def test_node_handles_fenced_output_end_to_end() -> None:
    model = FakeChatModel(f"```json\n{GOOD_JSON}\n```")
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    delta = await node(state_of())  # type: ignore[arg-type]

    assert delta["keywords"].values == ["心内科"]  # type: ignore[union-attr]


async def test_node_falls_back_to_empty_keywords_on_garbage() -> None:
    model = FakeChatModel("我不会做这个")
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    delta = await node(state_of())  # type: ignore[arg-type]

    assert delta == {"keywords": Keywords()}  # 不写 error，交给下游自然降级


async def test_node_reports_truncated_output_as_error() -> None:
    """``finish_reason=length``：正文为空不是模型「不会」，而是预算被思维链吃满。

    这种情况必须写 error（不能静默降级），否则下游只会报「上下文为空」，
    根因要翻日志才能找到。
    """
    model = FakeChatModel("", metadata={"finish_reason": "length"})
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    delta = await node(state_of())  # type: ignore[arg-type]

    assert delta["keywords"] == Keywords()
    assert "截断" in delta["error"] and "max_tokens" in delta["error"]


async def test_node_records_error_when_llm_call_fails() -> None:
    model = FakeChatModel(error=TimeoutError("upstream timeout"))
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    delta = await node(state_of())  # type: ignore[arg-type]

    assert delta["keywords"] == Keywords()
    assert "upstream timeout" in delta["error"]


async def test_empty_query_skips_model_call() -> None:
    model = FakeChatModel(GOOD_JSON)
    node = make_extract_keywords_node(model)  # type: ignore[arg-type]

    delta = await node(state_of("   "))  # type: ignore[arg-type]

    assert delta == {"keywords": Keywords()}
    assert model.calls == []
