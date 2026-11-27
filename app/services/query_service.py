"""问数查询服务：把「一次问数」翻译成一条 SSE 帧序列。

分层职责（见 CLAUDE.md 目录职责）：

- 本模块只做**编排与事件翻译**：不认识 FastAPI，不拼 SQL，不碰数据库；
- 节点负责业务，``app/core/sse.py`` 负责帧格式，``app/api`` 只负责 HTTP；
- 图事件 → SSE 事件的映射只在这里定义一次，前端契约集中在 ``app/agent/state.py``。

为什么用「后台生产者 + 队列 + 心跳」而不是直接 ``async for`` 转发：

1. 单个节点可能跑十几秒（LLM 生成 SQL），期间图一条事件都不发。直接转发会让
   中间代理/浏览器认为连接空闲并断开；这里由主协程按
   ``server.sse_heartbeat_seconds`` 投喂注释帧（``: ping``），与业务事件互不阻塞。
2. 总时限（``server.sse_deadline_seconds``）无法靠 LangGraph 自己中断，必须由外层
   计时并取消生产者任务。取消后仍然是一条完整的 SSE 流，客户端拿到的是 ``error``
   帧而不是被掐断的连接。
3. 图内异常（节点抛错、模型鉴权失败、驱动异常）在生产者里兜住，先补一条
   ``progress/failed`` 指明是哪个节点，再给流程级 ``error``，不会出现「半截流」。

事件映射（与 AGENTS.md 的流程登记一一对应）::

    节点 on_chain_start  -> progress(status=started；fix_sql 为 retrying)
    节点 on_chain_end    -> progress(status=succeeded，message 是产出摘要)
    图   on_chain_end    -> result（有 result 且无 error）
                          | error（有 error 或没有 result）
    节点抛异常           -> progress(status=failed) + error
    超过总时限           -> error（随后正常结束流）

终态只发一条：``error`` 与 ``result`` 互斥，前端只需处理一个结束分支。
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator
from typing import Any, cast

from app.agent.graph import GRAPH_NODE_NAMES, RECURSION_LIMIT, GraphDeps, build_graph
from app.agent.state import (
    Keywords,
    NodeName,
    QueryResult,
    initial_state,
)
from app.clients.llm import build_chat_model
from app.clients.manager import ClientManager
from app.conf import AppConfig, get_app_config
from app.core import (
    ERROR_INTERNAL,
    ERROR_NO_RESULT,
    ERROR_QUERY_FAILED,
    ERROR_TIMEOUT,
    logger,
    sse_error,
    sse_heartbeat,
    sse_progress,
    sse_result,
)
from app.repositories import Repositories
from app.repositories.query_log_repo import SENSITIVE_COLUMN_TOKENS, QueryLogRepo

__all__ = [
    "SSE_MEDIA_TYPE",
    "QueryService",
    "build_graph_deps",
]

#: SSE 响应的媒体类型；Starlette 会补成 ``text/event-stream; charset=utf-8``
SSE_MEDIA_TYPE = "text/event-stream"

#: LangGraph 根节点事件名：只有它的 output 是「最终状态」，节点事件的 output 是状态增量
_ROOT_EVENT_NAME = "LangGraph"

#: 节点名集合：用于把图事件里的嵌套 runnable（``route_after_validate`` 等）过滤掉。
#: 直接复用 ``GRAPH_NODE_NAMES``，避免图新增节点后这里静默漏推进度。
_NODE_NAMES: frozenset[str] = frozenset(GRAPH_NODE_NAMES)

#: 节点开始时的说明文案（前端进度条标题）
_START_MESSAGES: dict[str, str] = {
    "extract_keywords": "抽取指标 / 维度 / 取值关键词",
    "recall_fields": "召回字段元数据",
    "recall_metrics": "召回指标口径",
    "recall_values": "召回字段取值",
    "build_context": "拼装受控 schema 上下文",
    "generate_sql": "生成 SQL",
    "validate_sql": "校验 SQL（只读 / 白名单 / 列契约 / EXPLAIN）",
    "fix_sql": "按错误信息修正 SQL",
    "execute_sql": "执行 SQL",
}

#: progress.message 的长度上限：SSE 帧要能一眼看完，错误详情看日志
_MESSAGE_LIMIT = 120

#: LangGraph 在节点抛错时会用 ``add_note()`` 补一句
#: ``During task with name '<节点>' and id '<id>'``。这是唯一能精确定位「哪个节点挂了」
#: 的线索——并行召回时靠事件顺序猜会张冠李戴（把失败算到刚成功过的节点上）。
_ERROR_NODE_RE = re.compile(r"During task with name '(?P<node>[A-Za-z0-9_]+)'")


def _failed_node(exc: BaseException, pending: dict[NodeName, None]) -> NodeName | None:
    """定位抛异常的节点：先解异常里的任务名，再退回「唯一未收尾的节点」。

    LangGraph 用 ``add_note()`` 把任务名挂在异常上（``args`` 保持原样），所以两处都要看。
    找不到就返回 ``None``——宁可不标节点，也不要给一个刚成功过的节点打 ``failed``。
    """
    text = " ".join(
        [str(part) for part in getattr(exc, "args", ()) if isinstance(part, str)]
        + [str(note) for note in getattr(exc, "__notes__", ()) or ()]
    )
    match = _ERROR_NODE_RE.search(text)
    if match and match.group("node") in _NODE_NAMES:
        return cast(NodeName, match.group("node"))
    if len(pending) == 1:
        return next(iter(pending))
    return None


def _exception_detail(exc: BaseException, limit: int = 200) -> str:
    """把异常压成一句可读文案（去掉 LangGraph 追加的任务上下文，避免刷屏）。"""
    parts = [str(part) for part in getattr(exc, "args", ()) if isinstance(part, str)]
    message = _ERROR_NODE_RE.sub("", " ".join(parts)).strip()
    prefix = type(exc).__name__
    return _clip(f"{prefix}: {message}" if message else prefix, limit)


def _clip(text: Any, limit: int = _MESSAGE_LIMIT) -> str:
    value = str(text or "").strip().replace("\n", " ")
    return value if len(value) <= limit else value[:limit] + "…"


def _summarize(node: str, delta: Any) -> str:
    """把节点产出压成一句人话（失败时给出原因摘要）。

    只读 ``AgentState`` 里已登记的字段，节点内部结构变化不会让这里崩；
    任何取不到的情况都退回空串——进度文案不该成为流程失败的原因。
    """
    if not isinstance(delta, dict):
        return ""
    try:
        if node == "extract_keywords":
            raw = delta.get("keywords") or {}
            keywords = raw if isinstance(raw, Keywords) else Keywords.model_validate(raw)
            return (
                f"指标 {len(keywords.metrics)} / 维度 {len(keywords.dimensions)} / "
                f"取值 {len(keywords.values)}"
            )
        if node in ("recall_fields", "recall_metrics", "recall_values"):
            field, label = {
                "recall_fields": ("recalled_fields", "字段"),
                "recall_metrics": ("recalled_metrics", "指标"),
                "recall_values": ("recalled_values", "取值"),
            }[node]
            return f"命中 {len(delta.get(field) or [])} 个{label}"
        if node == "build_context":
            return f"上下文 {len(delta.get('context') or '')} 字符"
        if node == "generate_sql":
            sql = (delta.get("sql") or "").strip()
            return f"SQL {len(sql)} 字符" if sql else _clip(delta.get("error") or "未生成 SQL")
        if node == "validate_sql":
            if delta.get("sql_valid"):
                return "校验通过"
            return _clip(f"校验未通过：{delta.get('error') or '未知原因'}")
        if node == "fix_sql":
            return "已重写 SQL" if (delta.get("sql") or "").strip() else "修正未产出 SQL"
        if node == "execute_sql":
            result = delta.get("result")
            if isinstance(result, QueryResult):
                note = "（已截断）" if result.truncated else ""
                return f"返回 {result.row_count} 行{note}"
            return _clip(delta.get("error") or "")
    except Exception:  # 摘要失败不影响主流程
        logger.debug("节点摘要生成失败 | node={}", node)
    return ""


def build_graph_deps(cfg: AppConfig, clients: ClientManager, repos: Repositories) -> GraphDeps:
    """按配置与 lifespan 已建好的客户端组装图依赖。

    模型对象在这里才构造（``ChatOpenAI`` 构造期不建连），因此「没有 LLM Key 也能启动
    服务、``/health`` 正常」的约定不被破坏：占位符只在真正发起问数时才会报错。
    """
    return GraphDeps(
        fast_model=build_chat_model(cfg.llm.fast, purpose="fast"),
        chat_model=build_chat_model(cfg.llm.chat, purpose="chat"),
        embedder=clients.embedding,
        qdrant=repos.qdrant,
        elasticsearch=repos.elasticsearch,
        mysql=repos.mysql,
    )


class QueryService:
    """一次问数 = 一条 SSE 流。实例可复用，``stream()`` 之间不共享可变状态。"""

    def __init__(
        self,
        deps: GraphDeps,
        *,
        settings: AppConfig | None = None,
        max_retries: int | None = None,
        max_result_rows: int | None = None,
        heartbeat_seconds: float | None = None,
        deadline_seconds: float | None = None,
        audit: QueryLogRepo | None = None,
    ) -> None:
        """``max_retries`` / ``max_result_rows`` / 心跳与时限缺省全部取配置。

        显式参数只给测试与脚本用：不想为了「把超时调成 0.05 秒」去伪造一个
        ``AppConfig``，也不想让测试真的等 15 秒心跳。

        ``audit`` 为 ``None`` 时不写审计（脚本、单测默认），生产由 ``deps`` 注入。
        """
        cfg = settings or get_app_config()
        self._max_retries = (
            max_retries if max_retries is not None else cfg.agent.sql_loop.max_retries
        )
        self._max_result_rows = (
            max_result_rows if max_result_rows is not None else cfg.agent.max_result_rows
        )
        # 图只编译一次：编译本身不建连，但没必要每个请求重做一遍
        self._graph = build_graph(deps, max_result_rows=self._max_result_rows)
        self._heartbeat = max(
            heartbeat_seconds
            if heartbeat_seconds is not None
            else float(cfg.server.sse_heartbeat_seconds),
            0.05,
        )
        self._deadline = max(
            deadline_seconds
            if deadline_seconds is not None
            else float(cfg.server.sse_deadline_seconds),
            0.05,
        )
        self._audit = audit
        #: 审计写入的后台任务引用。不持有引用的话任务可能被 GC 回收，
        #: 表现为「偶发丢审计」，而且无法复现——比直接报错更难查。
        self._background: set[asyncio.Task[None]] = set()

    async def stream(self, question: str, request_id: str) -> AsyncIterator[str]:
        """产出 SSE 帧（已是可直接写进响应的完整文本）。

        永不抛异常：任何失败都变成 ``error`` 帧，保证「连接不硬断」。
        调用方（路由）只负责把它塞进 ``StreamingResponse``。
        """
        started = time.monotonic()
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        state = initial_state(request_id, question, self._max_retries)
        #: 生产者→消费者的终态交接：``final`` 是图的最终状态，``error`` 是异常详情。
        #: 消费侧拿到它才能知道该记 success 还是 error（队列里只有序列化后的帧，取不出数据）。
        holder: dict[str, Any] = {}
        timed_out = False
        logger.info("问数开始 | question={}", _clip(question, 80))

        producer = asyncio.create_task(
            self._produce(state, request_id, queue, holder),
            name=f"query-stream-{request_id}",
        )

        try:
            while True:
                remaining = self._deadline - (time.monotonic() - started)
                if remaining <= 0:
                    timed_out = True
                    yield self._timeout_frame(request_id, started)
                    break

                try:
                    frame = await asyncio.wait_for(
                        queue.get(), timeout=min(self._heartbeat, remaining)
                    )
                except TimeoutError:
                    if time.monotonic() - started >= self._deadline:
                        timed_out = True
                        yield self._timeout_frame(request_id, started)
                        break
                    yield sse_heartbeat()
                    continue

                if frame is None:  # 生产者收尾哨兵
                    break
                yield frame
        finally:
            # 客户端断开 / 超时 / 正常结束都走这里：取消图任务，避免 LLM 白跑
            if not producer.done():
                producer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await producer
            elapsed_ms = int((time.monotonic() - started) * 1000)
            # 审计必须用 create_task：这里可能处于 GeneratorExit 传播中
            # （客户端断开 → StreamingResponse 关闭生成器），此时任何 await 都可能
            # 触发 "async generator ignored GeneratorExit"。同步调度是唯一安全写法。
            self._schedule_audit(state, holder, request_id, elapsed_ms, timed_out)
            logger.info("问数流结束 | 耗时 {}ms", elapsed_ms)

    def _schedule_audit(
        self,
        state: dict[str, Any],
        holder: dict[str, Any],
        request_id: str,
        duration_ms: int,
        timed_out: bool,
    ) -> None:
        """把审计写入丢到后台；没有审计仓储时直接返回。"""
        if self._audit is None:
            return
        record = self._build_audit(state, holder, request_id, duration_ms, timed_out)
        if record is None:
            return
        task = asyncio.create_task(self._write_audit(record), name=f"audit-{request_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _write_audit(self, record: dict[str, Any]) -> None:
        """写审计；失败只记日志，绝不影响已经发出去的响应。"""
        assert self._audit is not None
        try:
            await self._audit.insert(record)
        except Exception as exc:
            logger.warning(
                "审计写入失败（不影响问数） | request_id={} error={}",
                record.get("request_id"),
                exc,
            )

    def _build_audit(
        self,
        state: dict[str, Any],
        holder: dict[str, Any],
        request_id: str,
        duration_ms: int,
        timed_out: bool,
    ) -> dict[str, Any] | None:
        """把最终状态压成一行审计记录。终态判定见 ``_resolve_status``。"""
        final = holder.get("final")
        failed = holder.get("error")
        status, error_code = _resolve_status(final, failed, timed_out)

        # 关键：``state`` 是**进入图之前**的初始字典，LangGraph 不会原地改写它。
        # 最终状态只存在于 ``holder["final"]``（图的根节点 output）。直接读 state
        # 会拿到 sql_valid=False、warnings=[]、sql 为空——审计表全是空值且不报错。
        snapshot = dict(state)
        if isinstance(final, dict):
            snapshot.update(final)

        result = _result_of(final)
        columns = list(result.columns) if result is not None else []
        rows = list(result.rows) if result is not None else []
        warnings = [str(item) for item in (snapshot.get("warnings") or []) if str(item).strip()]

        try:
            # 注意：状态里的字段叫 ``query``，审计列的字段叫 ``question``（更贴近业务语义）
            question = str(snapshot.get("query") or "")[:1000]
            sql = str(snapshot.get("sql") or "")
            retry = int((snapshot.get("sql_loop") or {}).get("retry_count") or 0)
            return {
                "request_id": request_id,
                "question": question,
                "final_sql": sql,
                "sql_valid": bool(snapshot.get("sql_valid")),
                "retry_count": retry,
                "status": status,
                "error_code": error_code,
                "result_columns": columns or None,
                "row_count": int(result.row_count) if result is not None else 0,
                "rows_preview": _preview_rows(columns, rows) or None,
                "warnings": warnings or None,
                "duration_ms": max(0, int(duration_ms)),
            }
        except Exception as exc:  # 兜底：数据形状异常也不该影响主流程
            logger.warning("审计记录构造失败 | request_id={} error={}", request_id, exc)
            return None

    async def _produce(
        self,
        state: dict[str, Any],
        request_id: str,
        queue: asyncio.Queue[str | None],
        holder: dict[str, Any],
    ) -> None:
        """消费 ``astream_events``，把每个事件翻译成帧放进队列。

        ``finally`` 里一定投递收尾哨兵：消费者靠它判断「流结束」，而不是靠超时。
        ``holder`` 用于把终态（final / error）交接给消费者，供审计落库使用。
        """
        # 已开始但还没收尾的节点（保持开始顺序）：异常时用来定位「卡/炸在哪个节点」
        pending: dict[NodeName, None] = {}
        final: dict[str, Any] | None = None
        try:
            async for event in self._graph.astream_events(
                state,  # type: ignore[arg-type]  # AgentState 是 TypedDict，运行期就是 dict
                {"recursion_limit": RECURSION_LIMIT},
                version="v2",
            ):
                kind = event.get("event")
                name = event.get("name")
                if not isinstance(name, str):
                    continue

                if name == _ROOT_EVENT_NAME:
                    if kind == "on_chain_end":
                        output = (event.get("data") or {}).get("output")
                        if isinstance(output, dict):
                            final = output
                    continue

                if name not in _NODE_NAMES:
                    continue  # route_after_validate 等内部 runnable，不是节点

                node = cast(NodeName, name)
                if kind == "on_chain_start":
                    pending[node] = None
                    # fix_sql 语义上是「重试」，用 retrying 而不是 started
                    first_status = "retrying" if node == "fix_sql" else "started"
                    queue.put_nowait(
                        sse_progress(
                            request_id,
                            node,
                            first_status,
                            _START_MESSAGES.get(node, ""),
                        )
                    )
                elif kind == "on_chain_end":
                    pending.pop(node, None)
                    delta = (event.get("data") or {}).get("output")
                    queue.put_nowait(
                        sse_progress(request_id, node, "succeeded", _summarize(node, delta))
                    )
        except asyncio.CancelledError:
            logger.info("问数被取消（超时或客户端断开） | pending={}", list(pending))
            raise
        except Exception as exc:
            detail = _exception_detail(exc)
            failed = _failed_node(exc, pending)
            logger.exception("问数流程异常 | node={} error={}", failed, detail)
            holder["error"] = detail
            if failed is not None:
                queue.put_nowait(sse_progress(request_id, failed, "failed", detail))
            queue.put_nowait(
                sse_error(request_id, f"问数流程异常终止：{detail}", failed, code=ERROR_INTERNAL)
            )
        else:
            holder["final"] = final
            queue.put_nowait(self._terminal_frame(final, request_id))
        finally:
            queue.put_nowait(None)

    def _terminal_frame(self, final: dict[str, Any] | None, request_id: str) -> str:
        """终态帧：``error`` 优先（有失败原因就不该给结果）；否则发 ``result``。"""
        if not isinstance(final, dict):
            return sse_error(
                request_id,
                "问数流程异常结束：未拿到最终状态",
                code=ERROR_INTERNAL,
            )

        error = str(final.get("error") or "").strip()
        if error:
            return sse_error(request_id, error, code=ERROR_QUERY_FAILED)

        # 非致命提示（如取值未命中知识库、只能模糊推断）随 result 一起下发：
        # 结果是"能跑通"还是"猜出来的"，前端必须能区分。
        warnings = [str(item) for item in (final.get("warnings") or []) if str(item).strip()]

        raw = final.get("result")
        if isinstance(raw, QueryResult):
            return sse_result(request_id, raw, warnings)
        if isinstance(raw, dict):
            return sse_result(request_id, QueryResult.model_validate(raw), warnings)
        return sse_error(
            request_id,
            "问数流程结束但未返回查询结果",
            code=ERROR_NO_RESULT,
        )

    def _timeout_frame(self, request_id: str, started: float) -> str:
        elapsed = time.monotonic() - started
        logger.warning(
            "问数超时 | deadline={}s elapsed={:.2f}s request_id={}",
            self._deadline,
            elapsed,
            request_id,
        )
        return sse_error(
            request_id,
            f"查询超时：已超过 {self._deadline:g} 秒，请缩小查询范围或稍后重试",
            code=ERROR_TIMEOUT,
        )


# --- 审计辅助 -----------------------------------------------------------------


def _result_of(final: dict[str, Any] | None) -> QueryResult | None:
    """从最终状态里取出 ``QueryResult``；形状异常时返回 ``None``（不影响出帧）。"""
    if not isinstance(final, dict):
        return None
    raw = final.get("result")
    if isinstance(raw, QueryResult):
        return raw
    if isinstance(raw, dict):
        try:
            return QueryResult.model_validate(raw)
        except Exception:
            return None
    return None


def _resolve_status(
    final: Any,
    failed: str | None,
    timed_out: bool,
) -> tuple[str, str]:
    """判定审计的终态与错误码。

    ``error`` 优先于 ``result``：图里带了 ``error`` 字段就不该把它记成成功，
    哪怕执行节点已经产出了部分结果。
    """
    if failed:
        return "error", ERROR_INTERNAL
    if not isinstance(final, dict):
        # 生产者被取消，且是我们主动超时取消的；否则视作客户端断开
        return ("timeout", ERROR_TIMEOUT) if timed_out else ("cancelled", "")
    if str(final.get("error") or "").strip():
        return "error", ERROR_QUERY_FAILED
    result = _result_of(final)
    if result is None:
        return "no_result", ERROR_NO_RESULT
    return ("success", "") if result.rows else ("no_result", ERROR_NO_RESULT)


def _is_sensitive(column: str) -> bool:
    lowered = str(column).lower()
    return any(token in lowered for token in SENSITIVE_COLUMN_TOKENS)


def _jsonable(value: Any) -> Any:
    """把 Decimal / date 这类值压成可写 JSON 的形态（审计表是 JSON 列）。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _preview_rows(
    columns: list[str],
    rows: list[dict[str, Any]],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """只留前 3 行，并整列丢弃敏感字段。

    不存全量结果：体积不可控，且一旦含患者信息就成了新的泄漏面。
    3 行足以支撑「当时返回了什么」的复盘，也能看出列与量级是否合理。
    """
    safe_columns = [column for column in columns if not _is_sensitive(column)]
    preview: list[dict[str, Any]] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        preview.append(
            {column: _jsonable(row.get(column)) for column in safe_columns if column in row}
        )
    return preview
