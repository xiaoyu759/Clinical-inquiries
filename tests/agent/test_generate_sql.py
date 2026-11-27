"""节点 6 ``generate_sql`` 的离线测试。

两部分：
1. :func:`extract_sql` —— 纯正则提取，覆盖「模型话多」「分号」「大小写」
   「无语言标记」「忘闭合围栏」「把 json 块混进来」等真实返回形态；
2. 节点契约 —— mock 模型返回，断言 ``state["sql"]`` / ``state["error"]`` 的增量，
   以及「上下文为空时不许调模型」这条安全底线。
"""

from __future__ import annotations

import pytest

from app.agent.nodes.generate_sql import PROMPT_NAME, extract_sql, make_generate_sql_node
from app.prompt import load_prompt, placeholders, render
from tests.agent.conftest import FakeChatModel

SQL = """SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量
FROM dwd_outpatient_visit
GROUP BY dept_name"""
CONTEXT = """【表信息】
- 表名: dwd_outpatient_visit (门诊就诊明细)

【字段信息】
- 字段: dwd_outpatient_visit.dept_name (varchar(64)) -> 就诊科室名称"""


# --- 正则提取 ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"```sql\n{SQL}\n```", SQL),
        (f"```SQL\n{SQL}\n```", SQL),  # 大写的语言标记
        (f"```mysql\n{SQL}\n```", SQL),
        (f"```sql\r\n{SQL}\r\n```", SQL),  # CRLF
        (f"```sql\n{SQL};\n```", SQL),  # 结尾单个分号
        (f"```sql\n{SQL};;;\n```", SQL),  # 结尾多个分号
        (f"好的，SQL 如下：\n```sql\n{SQL}\n```\n以上 SQL 只取了门诊表。", SQL),  # 前后多余解释
        (f"```sql\n\n{SQL}\n\n```", SQL),  # 首尾空行
        (f"```\n{SQL}\n```", SQL),  # 无语言标记但以 SELECT 开头
        (f"```sql\n{SQL}", SQL),  # 忘写闭合围栏
        ("```sql\n-- 注释\nSELECT 1\n```", "-- 注释\nSELECT 1"),  # 保留前导注释
    ],
)
def test_extract_sql_accepts_real_world_shapes(raw: str, expected: str) -> None:
    assert extract_sql(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "我不知道怎么查。",
        "```sql\n\n```",  # 空代码块
        '```json\n{"sql": "SELECT 1"}\n```',  # json 块里的 sql 不算
        "```python\nprint('SELECT 1')\n```",  # 语言标记不是 SQL
        "```\n{'not': 'sql'}\n```",  # 无标记但内容不是 SELECT/WITH
        "SELECT 1",  # 裸 SQL 无围栏：按约定视为格式失败，不猜
    ],
)
def test_extract_sql_rejects_unusable_output(raw: str) -> None:
    assert extract_sql(raw) is None


def test_extract_sql_prefers_sql_fence_over_other_blocks() -> None:
    raw = (
        '先看字段：\n```json\n{"table": "dwd_outpatient_visit"}\n```\n'
        f"再给 SQL：\n```sql\n{SQL}\n```"
    )
    assert extract_sql(raw) == SQL


# --- Prompt 契约 --------------------------------------------------------------


def test_prompt_only_needs_query_and_context() -> None:
    template = load_prompt(PROMPT_NAME)
    assert placeholders(template) == {"query", "context"}
    assert "```sql" in template
    assert "只输出一个" in template


def test_prompt_renders_context_verbatim() -> None:
    text = render(PROMPT_NAME, query="统计心内科上个月的门诊量", context=CONTEXT)
    assert "统计心内科上个月的门诊量" in text
    assert CONTEXT in text
    assert "{query}" not in text and "{context}" not in text


# --- 节点契约 -----------------------------------------------------------------


async def test_node_writes_sql_and_clears_error() -> None:
    model = FakeChatModel(content=f"```sql\n{SQL};\n```")
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量", "context": CONTEXT, "error": "上次的旧错误"})

    assert delta == {"sql": SQL, "error": ""}
    prompt = model.calls[0][0].content
    assert "统计各科室门诊量" in prompt
    assert CONTEXT in prompt


async def test_node_handles_content_blocks() -> None:
    """部分 OpenAI 兼容网关把文本放在 content 块数组里。"""
    model = FakeChatModel(content=[{"type": "text", "text": f"```sql\n{SQL}\n```"}])
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量", "context": CONTEXT})

    assert delta["sql"] == SQL


async def test_node_reports_format_failure_without_writing_sql() -> None:
    model = FakeChatModel(content="这个问题需要先确认科室口径，建议您补充时间范围。")
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量", "context": CONTEXT})

    assert delta["sql"] == ""
    assert "未找到 ```sql 代码块" in delta["error"]
    assert "建议您补充时间范围" in delta["error"]  # 带原始输出片段，便于前端/日志定位


async def test_node_reports_llm_failure() -> None:
    model = FakeChatModel(error=RuntimeError("401 Unauthorized"))
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量", "context": CONTEXT})

    assert delta["sql"] == ""
    assert delta["error"].startswith("SQL 生成调用 LLM 失败")
    assert "401" in delta["error"]


async def test_node_refuses_to_generate_without_context() -> None:
    model = FakeChatModel(content=f"```sql\n{SQL}\n```")
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量"})

    assert delta["sql"] == ""
    assert "上下文为空" in delta["error"]
    assert model.calls == []  # 没有元数据就不该让模型自由发挥


async def test_node_carries_upstream_error_when_context_empty() -> None:
    """上下文为空往往只是表象：真正的原因（如关键词抽取被截断）要一起带出去。"""
    model = FakeChatModel(content=f"```sql\n{SQL}\n```")
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量", "error": "关键词抽取失败：模型输出被截断"})

    assert "上下文为空" in delta["error"]
    assert "关键词抽取失败" in delta["error"]
    assert model.calls == []


async def test_node_reports_truncated_output() -> None:
    """``finish_reason=length`` 不是「话太多」，而是预算被截断，错误文案要能区分。"""
    model = FakeChatModel(content="", metadata={"finish_reason": "length"})
    node = make_generate_sql_node(model)

    delta = await node({"query": "统计各科室门诊量", "context": CONTEXT})

    assert delta["sql"] == ""
    assert "不完整" in delta["error"]
    assert "max_tokens" in delta["error"]


async def test_node_rejects_empty_query() -> None:
    model = FakeChatModel(content=f"```sql\n{SQL}\n```")
    node = make_generate_sql_node(model)

    assert (await node({"context": CONTEXT}))["error"] == "问题为空，无法生成 SQL"
    assert model.calls == []
