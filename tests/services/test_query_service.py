"""问数服务的离线测试：图事件 → SSE 帧（顺序、终态、异常、心跳、超时）。

全部走**编译后的真实图**，只把外部依赖换成假件，因此测的是「服务层真的能驱动图
并正确翻译事件」，而不是手工拼出来的帧。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.conf import AppConfig
from app.repositories.base import QueryExecutionError
from app.services import QueryService
from tests.agent.conftest import FakeES
from tests.query_fakes import (
    ExplodingQdrant,
    FakeMySQL,
    PassThroughChatModel,
    SlowQdrant,
    make_deps,
)
from tests.sse_parser import heartbeat_count, parse_sse

QUESTION = "统计心内科上个月的门诊量"
RID = "req-service-test"


async def collect(
    service: QueryService, question: str = QUESTION, request_id: str = RID
) -> tuple[str, list[dict[str, Any]]]:
    """把整条流读干，返回 (原始文本, 解析后的事件)。"""
    text = "".join([frame async for frame in service.stream(question, request_id)])
    return text, parse_sse(text)


def progress(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if event["event"] == "progress"]


async def test_happy_path_emits_progress_then_result(app_config: AppConfig) -> None:
    text, events = await collect(QueryService(make_deps(), settings=app_config))

    assert events[0]["event"] == "progress"
    assert events[0]["data"]["node"] == "extract_keywords"
    assert events[0]["data"]["status"] == "started"

    assert events[-1]["event"] == "result"
    assert [event["event"] for event in events].count("result") == 1
    assert "error" not in {event["event"] for event in events}

    result = events[-1]["data"]["result"]
    assert result["rows"] == [{"科室": "心血管内科", "门诊量": 3}]
    assert result["columns"] == ["科室", "门诊量"]
    assert result["row_count"] == 1
    assert result["truncated"] is False

    assert all(event["data"]["request_id"] == RID for event in events)
    assert heartbeat_count(text) == 0  # 快路径不需要心跳
    assert events[-1]["data"]["warnings"] == []  # 无告警也要给空数组，前端不用判字段存在


async def test_result_carries_warnings_when_value_is_not_in_knowledge_base(
    app_config: AppConfig,
) -> None:
    """取值召回为空：结果照常返回，但必须带 warnings，让前端能提示「这是推断出来的」。"""
    service = QueryService(make_deps(elasticsearch=FakeES()), settings=app_config)

    _, events = await collect(service)

    assert events[-1]["event"] == "result"
    warnings = events[-1]["data"]["warnings"]
    assert warnings == ["知识库中未找到「心内科」，已尝试按名称近似匹配，结果可能不准确。"]
    assert events[-1]["data"]["result"]["row_count"] == 1  # 结果本身不受影响


async def test_progress_covers_every_node_in_order(app_config: AppConfig) -> None:
    _, events = await collect(QueryService(make_deps(), settings=app_config))

    started = [e["data"]["node"] for e in progress(events) if e["data"]["status"] == "started"]
    assert started == [
        "extract_keywords",
        "recall_fields",
        "recall_metrics",
        "recall_values",
        "build_context",
        "generate_sql",
        "validate_sql",
        "execute_sql",
    ]

    # 每个 started 都有对应的 succeeded，且 succeeded 在 started 之后
    for node in started:
        positions = [
            index
            for index, event in enumerate(events)
            if event["event"] == "progress" and event["data"]["node"] == node
        ]
        assert [events[i]["data"]["status"] for i in positions] == ["started", "succeeded"]


async def test_result_is_absent_when_pipeline_ends_with_error(app_config: AppConfig) -> None:
    """生成阶段失败：终态是 error，绝不能给一个空 result 让前端误判「查到 0 行」。"""
    _, events = await collect(
        QueryService(
            make_deps(chat_model=PassThroughChatModel("抱歉，我无法回答这个问题。")),
            settings=app_config,
        )
    )

    assert events[-1]["event"] == "error"
    assert events[-1]["data"]["node"] is None  # 流程级错误，不是某个节点抛的
    assert events[-1]["data"]["code"] == "query_failed"  # 图正常结束、state.error 非空
    assert "未找到 ```sql 代码块" in events[-1]["data"]["message"]
    assert "result" not in {event["event"] for event in events}


async def test_node_exception_reports_failed_node_then_error(app_config: AppConfig) -> None:
    _, events = await collect(
        QueryService(make_deps(qdrant=ExplodingQdrant()), settings=app_config)
    )

    failed = [e for e in progress(events) if e["data"]["status"] == "failed"]
    assert [event["data"]["node"] for event in failed] == ["recall_fields"], (
        "并行召回时不能把失败算到已经成功的节点头上"
    )

    assert events[-1]["event"] == "error"
    assert events[-1]["data"]["node"] == "recall_fields"
    assert events[-1]["data"]["code"] == "internal_error"  # 未预期异常，不是业务失败
    assert "qdrant 连接被重置" in events[-1]["data"]["message"]
    assert "result" not in {event["event"] for event in events}


async def test_sql_execution_failure_becomes_error_event(app_config: AppConfig) -> None:
    mysql = FakeMySQL(execute_error=QueryExecutionError("(1146, \"Table 'x' doesn't exist\")"))
    _, events = await collect(
        QueryService(make_deps(mysql=mysql), settings=app_config)  # type: ignore[arg-type]
    )

    assert events[-1]["event"] == "error"
    assert "SQL 执行失败" in events[-1]["data"]["message"]
    assert events[-1]["data"]["node"] is None
    assert events[-1]["data"]["code"] == "query_failed"
    assert len(mysql.executed) == 1


async def test_heartbeat_is_emitted_while_a_node_is_slow(app_config: AppConfig) -> None:
    """节点长时间无事件时必须补心跳注释帧，否则中间层会掐断空闲连接。"""
    service = QueryService(
        make_deps(qdrant=SlowQdrant(0.2)),
        settings=app_config,
        heartbeat_seconds=0.05,
    )

    text, events = await collect(service)

    assert heartbeat_count(text) >= 1
    assert events[-1]["event"] == "error"  # 召回全空 -> 上下文为空 -> 正常失败收尾


async def test_deadline_stops_the_stream_with_error(app_config: AppConfig) -> None:
    service = QueryService(
        make_deps(qdrant=SlowQdrant(5.0)),
        settings=app_config,
        heartbeat_seconds=0.05,
        deadline_seconds=0.15,
    )

    started = time.monotonic()
    _, events = await collect(service)
    elapsed = time.monotonic() - started

    assert elapsed < 2, f"超时没有生效，实际耗时 {elapsed:.2f}s"
    assert events[-1]["event"] == "error"
    assert events[-1]["data"]["code"] == "timeout"  # 前端据此提示「缩小范围重试」
    assert "查询超时" in events[-1]["data"]["message"]
    assert "result" not in {event["event"] for event in events}


def test_terminal_error_codes_distinguish_causes(app_config: AppConfig) -> None:
    """终态错误码：前端按 code 分支，不能去匹配会变的 message 文案。"""
    service = QueryService(make_deps(), settings=app_config)

    no_result = service._terminal_frame({}, "rid")
    no_state = service._terminal_frame(None, "rid")

    assert '"code":"no_result"' in no_result
    assert '"code":"internal_error"' in no_state


async def test_aclose_cancels_the_graph_task(app_config: AppConfig) -> None:
    """客户端提前断开：生成器收尾要能取消图任务，不能把 LLM 空跑到底。"""
    service = QueryService(
        make_deps(qdrant=SlowQdrant(5.0)),
        settings=app_config,
        heartbeat_seconds=0.05,
    )
    stream = service.stream(QUESTION, "req-close")

    first = await anext(stream)
    assert "progress" in first

    started = time.monotonic()
    await stream.aclose()
    assert time.monotonic() - started < 2


async def test_concurrent_streams_do_not_mix(app_config: AppConfig) -> None:
    """服务实例是共享的（挂在 app.state 上），并发问数不能串帧、串 request_id。"""
    service = QueryService(make_deps(), settings=app_config)

    results = await asyncio.gather(
        *(collect(service, request_id=f"rid-{index}") for index in range(3))
    )

    for index, (_, events) in enumerate(results):
        assert events[-1]["event"] == "result"
        assert {event["data"]["request_id"] for event in events} == {f"rid-{index}"}
        assert events[-1]["data"]["result"]["row_count"] == 1


# --- 审计落库 -----------------------------------------------------------------


class FakeAudit:
    """收集审计记录；``error`` 非空时模拟写库失败。"""

    def __init__(self, error: Exception | None = None) -> None:
        self.records: list[dict[str, Any]] = []
        self.error = error

    async def insert(self, record: dict[str, Any]) -> None:
        if self.error is not None:
            raise self.error
        self.records.append(record)


async def test_audit_record_written_on_success(app_config: AppConfig) -> None:
    audit = FakeAudit()
    service = QueryService(make_deps(), settings=app_config, audit=audit)  # type: ignore[arg-type]

    await collect(service)
    await asyncio.gather(*service._background)  # 审计是后台任务，等它落地

    assert len(audit.records) == 1
    record = audit.records[0]
    assert record["request_id"] == RID
    assert record["question"] == QUESTION
    assert record["status"] == "success"
    assert record["error_code"] == ""
    assert record["sql_valid"] is True
    assert record["retry_count"] == 0
    assert record["row_count"] == 1
    assert record["result_columns"] == ["科室", "门诊量"]
    assert record["rows_preview"] == [{"科室": "心血管内科", "门诊量": 3}]
    assert record["duration_ms"] >= 0
    assert "SELECT" in record["final_sql"].upper()


async def test_audit_failure_does_not_break_the_stream(app_config: AppConfig) -> None:
    """审计写失败只记日志：用户该拿到的结果必须照常拿到。"""
    audit = FakeAudit(error=RuntimeError("db is down"))
    service = QueryService(make_deps(), settings=app_config, audit=audit)  # type: ignore[arg-type]

    _, events = await collect(service)
    await asyncio.gather(*service._background)

    assert events[-1]["event"] == "result"
    assert events[-1]["data"]["result"]["row_count"] == 1


async def test_no_audit_when_repo_absent(app_config: AppConfig) -> None:
    """没注入审计仓储（脚本/单测）时不该产生任何后台任务。"""
    service = QueryService(make_deps(), settings=app_config)

    await collect(service)

    assert service._background == set()


async def test_audit_records_error_status(app_config: AppConfig) -> None:
    """图在召回阶段就炸：审计要记成 error，而不是 success。"""
    audit = FakeAudit()
    service = QueryService(  # type: ignore[arg-type]
        make_deps(qdrant=ExplodingQdrant()), settings=app_config, audit=audit
    )

    _, events = await collect(service)
    await asyncio.gather(*service._background)

    assert events[-1]["event"] == "error"
    assert len(audit.records) == 1
    assert audit.records[0]["status"] == "error"
    assert audit.records[0]["error_code"] != ""


def test_preview_rows_drops_sensitive_columns() -> None:
    """预览只留前 3 行，且敏感列整列丢弃（不做掩码：张*伟仍能对到人）。"""
    from app.services.query_service import _preview_rows

    columns = ["科室", "门诊量", "patient_id", "患者姓名", "phone"]
    rows = [
        {"科室": "内科", "门诊量": 3, "patient_id": "P1", "患者姓名": "张三", "phone": "138"},
        {"科室": "外科", "门诊量": 2, "patient_id": "P2", "患者姓名": "李四", "phone": "139"},
        {"科室": "儿科", "门诊量": 1, "patient_id": "P3", "患者姓名": "王五", "phone": "137"},
        {"科室": "急诊", "门诊量": 9, "patient_id": "P4", "患者姓名": "赵六", "phone": "136"},
    ]

    preview = _preview_rows(columns, rows)

    assert len(preview) == 3  # 第 4 行被截掉
    assert preview[0] == {"科室": "内科", "门诊量": 3}
    assert all("patient_id" not in row and "患者姓名" not in row for row in preview)


def test_preview_rows_stringifies_non_json_values() -> None:
    """Decimal / date 不能直接写 JSON 列，必须转字符串。"""
    from decimal import Decimal

    from app.services.query_service import _preview_rows

    preview = _preview_rows(["金额"], [{"金额": Decimal("128.50")}])
    assert preview == [{"金额": "128.50"}]


def test_resolve_status_variants() -> None:
    from app.services.query_service import _resolve_status

    ok = {"result": {"columns": ["a"], "rows": [{"a": 1}], "row_count": 1}}
    empty = {"result": {"columns": ["a"], "rows": [], "row_count": 0}}

    assert _resolve_status(ok, None, False) == ("success", "")
    assert _resolve_status(empty, None, False)[0] == "no_result"
    assert _resolve_status({"error": "boom"}, None, False)[0] == "error"
    assert _resolve_status(None, None, True)[0] == "timeout"
    assert _resolve_status(None, None, False)[0] == "cancelled"
    assert _resolve_status(None, "traceback details", False)[0] == "error"
