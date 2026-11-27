"""节点 8 ``fix_sql``：改写、计数自增、上限终止、格式失败。"""

from __future__ import annotations

import pytest

from app.agent.nodes.fix_sql import PROMPT_NAME, make_fix_sql_node
from app.agent.state import initial_state
from app.prompt import load_prompt, placeholders, render
from tests.agent.conftest import FakeChatModel

CONTEXT = """【表信息】
- 表名: dwd_outpatient_visit (门诊就诊明细)

【字段信息】
- 字段: dwd_outpatient_visit.dept_name (varchar(64)) -> 就诊科室名称"""

FIXED = """```sql
SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量
FROM dwd_outpatient_visit
WHERE visit_date >= DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01')
GROUP BY dept_name
```"""

BAD_SQL = "SELECT doctor_name FROM dwd_outpatient_visit"


def state(retry_count: int = 0, max_retries: int = 2, **overrides) -> dict:
    st = dict(initial_state("req-fix", "统计心内科上个月的门诊量", max_retries))
    st.update(
        sql=BAD_SQL,
        error="引用了上下文中不存在的列 dwd_outpatient_visit.doctor_name",
        context=CONTEXT,
        sql_valid=False,
    )
    st["sql_loop"] = {"retry_count": retry_count, "max_retries": max_retries}
    st.update(overrides)
    return st


# --- Prompt 契约 --------------------------------------------------------------


def test_prompt_placeholders() -> None:
    template = load_prompt(PROMPT_NAME)
    assert placeholders(template) == {"sql", "error", "context"}
    assert "```sql" in template


def test_prompt_renders_failure_reason() -> None:
    text = render(PROMPT_NAME, sql=BAD_SQL, error="列不存在", context=CONTEXT)
    assert BAD_SQL in text and "列不存在" in text and CONTEXT in text


# --- 节点行为 -----------------------------------------------------------------


async def test_fix_success_updates_sql_and_counter() -> None:
    model = FakeChatModel(FIXED)
    node = make_fix_sql_node(model)  # type: ignore[arg-type]

    delta = await node(state())  # type: ignore[arg-type]

    assert delta["sql"].startswith("SELECT dept_name AS 科室")
    assert not delta["sql"].endswith(";")
    assert delta["error"] == ""
    assert delta["sql_valid"] is False  # 待重新校验
    assert delta["sql_loop"] == {"retry_count": 1}
    assert len(model.calls) == 1


async def test_fix_stops_at_max_retries() -> None:
    model = FakeChatModel(FIXED)
    node = make_fix_sql_node(model)  # type: ignore[arg-type]

    delta = await node(state(retry_count=2, max_retries=2))  # type: ignore[arg-type]

    assert delta["sql"] == ""
    assert "上限" in delta["error"]
    assert model.calls == []  # 到上限不再烧 token


async def test_fix_extract_failure_reports_raw() -> None:
    model = FakeChatModel("这段 SQL 我改好了：SELECT 1")
    node = make_fix_sql_node(model)  # type: ignore[arg-type]

    delta = await node(state())  # type: ignore[arg-type]

    assert delta["sql"] == ""
    assert "未找到 ```sql 代码块" in delta["error"]
    assert delta["sql_loop"] == {"retry_count": 1}


async def test_fix_llm_error_is_reported() -> None:
    model = FakeChatModel(error=RuntimeError("timeout"))
    node = make_fix_sql_node(model)  # type: ignore[arg-type]

    delta = await node(state())  # type: ignore[arg-type]

    assert delta["sql"] == ""
    assert delta["error"].startswith("SQL 修正调用 LLM 失败")


@pytest.mark.parametrize("missing", ["sql", "error"])
async def test_fix_skips_without_inputs(missing: str) -> None:
    model = FakeChatModel(FIXED)
    node = make_fix_sql_node(model)  # type: ignore[arg-type]

    overrides = {missing: ""}
    delta = await node(state(**overrides))  # type: ignore[arg-type]

    assert delta["sql"] == ""
    assert "缺少待修正的 SQL 或失败原因" in delta["error"]
    assert model.calls == []
    # 必须自增：否则条件边一直判「还能再试」，图上会空转不退出
    assert delta["sql_loop"]["retry_count"] == 1
