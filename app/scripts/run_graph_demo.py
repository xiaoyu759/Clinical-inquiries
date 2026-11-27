"""CLI：走**编译后的 LangGraph** 跑一次完整问数（自然语言 -> SQL -> 结果）。

与 ``run_nodes_demo`` 的区别：后者按顺序手工调用节点（便于逐段看中间产物），
本脚本把图交给 LangGraph 调度——并行召回、条件边回环、终止判断都由图完成。
这正是 API 层将来要做的事，只少了 SSE 推送。

用法::

    # 离线自检：全假件，不连接任何服务
    python -m app.scripts.run_graph_demo --mock "统计心内科上个月的门诊量"

    # 真实链路：需要 .env 里配好 MySQL/Qdrant/ES/TEI + LLM，并已建演示业务表
    python -m app.scripts.run_graph_demo "统计心内科上个月的门诊量"

    # 打印图的节点与边，确认接线
    python -m app.scripts.run_graph_demo --mock --show-graph

退出码：0 = SQL 校验通过且执行成功（0 行也算成功）；1 = 生成/校验/执行失败。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from typing import Any

from app.agent.graph import RECURSION_LIMIT, build_graph
from app.agent.state import AgentState, Keywords, QueryResult, initial_state
from app.clients import ClientManager
from app.conf import get_app_config
from app.core import logger, request_context, setup_logging
from app.scripts.demo_deps import build_mock_deps, build_real_deps

DEFAULT_QUESTION = "统计心内科上个月的门诊量"

#: 结果表格最多打印这么多行，避免终端被刷爆（真实行数仍来自 QueryResult）
MAX_PRINT_ROWS = 20


def _print_graph(graph: Any) -> None:
    view = graph.get_graph()
    print("\n[graph] nodes")
    for node in view.nodes:
        print(f"  - {node}")
    print("[graph] edges")
    for edge in view.edges:
        arrow = "-->" if not getattr(edge, "conditional", False) else "--?-->"
        print(f"  {edge.source} {arrow} {edge.target}")


def _print_result(result: QueryResult) -> None:
    if not result.columns:
        print("  （无结果：见上方 error）")
        return
    header = " | ".join(result.columns)
    print("  " + header)
    print("  " + "-" * len(header))
    for row in result.rows[:MAX_PRINT_ROWS]:
        print(
            "  " + " | ".join("" if row.get(c) is None else str(row.get(c)) for c in result.columns)
        )
    if result.row_count > MAX_PRINT_ROWS:
        print(f"  …（仅显示前 {MAX_PRINT_ROWS} 行，共 {result.row_count} 行）")
    note = "（已按 max_result_rows 截断）" if result.truncated else ""
    print(f"  row_count={result.row_count} truncated={result.truncated} {note}".rstrip())


def _print_report(state: AgentState, elapsed: float, *, show_context: bool) -> None:
    keywords: Keywords = state.get("keywords") or Keywords()
    loop = state.get("sql_loop") or {}
    result = state.get("result") or QueryResult()

    print("\n" + "=" * 72)
    print(f"request_id : {state.get('request_id')}")
    print(f"question   : {state.get('query')}")
    print(f"耗时       : {elapsed:.2f}s")
    print("-" * 72)
    print("[keywords] " + json.dumps(keywords.model_dump(), ensure_ascii=False))
    print(
        f"[recall]   fields={len(state.get('recalled_fields') or [])}"
        f" metrics={len(state.get('recalled_metrics') or [])}"
        f" values={len(state.get('recalled_values') or [])}"
    )
    context = state.get("context") or ""
    print(f"[context]  {len(context)} 字符" + ("（见下方）" if show_context else ""))
    if show_context:
        print(context)

    sql = state.get("sql") or ""
    print(f"\n[sql] {len(sql)} 字符")
    print(sql or "  （空：生成失败，见 error）")
    print(
        f"\n[sql_valid] {state.get('sql_valid')}  修正次数="
        f"{loop.get('retry_count', 0)}/{loop.get('max_retries', 0)}"
    )
    if state.get("error"):
        print(f"[error] {state['error']}")

    print("\n[result]")
    _print_result(result)
    print("=" * 72 + "\n")


async def run(
    question: str,
    *,
    mock: bool,
    show_graph: bool,
    show_context: bool,
    max_retries: int | None,
) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)

    with request_context() as request_id:
        manager: ClientManager | None = None
        try:
            if mock:
                deps = build_mock_deps(cfg)
                logger.info("以 mock 模式运行，不连接任何外部服务")
            else:
                cfg.assert_ready()  # 占位符未替换时立即报错，而不是 DNS/连接超时
                manager = ClientManager(cfg)
                await manager.connect(verify=False)
                deps = build_real_deps(cfg, manager)

            graph = build_graph(deps)
            if show_graph:
                _print_graph(graph)

            limit = max_retries if max_retries is not None else cfg.agent.sql_loop.max_retries
            state = initial_state(request_id, question, limit)

            started = time.perf_counter()
            out: AgentState = await graph.ainvoke(state, {"recursion_limit": RECURSION_LIMIT})
            elapsed = time.perf_counter() - started

            _print_report(out, elapsed, show_context=show_context)
            ok = bool(out.get("sql_valid")) and not out.get("error")
            return 0 if ok else 1
        except Exception as exc:
            logger.error("图执行失败 | type={} error={}", type(exc).__name__, exc)
            print(f"\n[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        finally:
            if manager is not None:
                await manager.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="走编译后的 LangGraph 跑通问数（不启动 FastAPI）")
    parser.add_argument("question", nargs="?", default=DEFAULT_QUESTION, help="自然语言问题")
    parser.add_argument("--mock", action="store_true", help="全部依赖用假件，不连外部服务")
    parser.add_argument("--show-graph", action="store_true", help="打印节点与边")
    parser.add_argument("--show-context", action="store_true", help="打印完整上下文")
    parser.add_argument(
        "--max-retries",
        type=int,
        default=None,
        help="覆盖 agent.sql_loop.max_retries（只影响本次运行）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(
        run(
            args.question,
            mock=args.mock,
            show_graph=args.show_graph,
            show_context=args.show_context,
            max_retries=args.max_retries,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
