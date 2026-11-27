"""CLI：不启动 FastAPI，直接在终端跑通节点 1-8（抽取 -> 召回 -> 上下文 -> 生成 -> 校验闭环）。

用法::

    # 离线自检：全部依赖用假件，不需要任何基础设施，用来验证节点接线是否正确
    python -m app.scripts.run_nodes_demo --mock "统计心内科上个月的门诊量"

    # 真实链路：需要 .env 里配好 MySQL/Qdrant/ES/Embedding/LLM（LLM 必填）
    python -m app.scripts.run_nodes_demo "统计心内科上个月的门诊量"

真实链路会真实建连（lifespan 之外单独跑），结束时统一关闭。
节点 7 会真的对业务库跑 EXPLAIN，因此需要先执行 ``python -m app.scripts.init_demo_dw``
建出演示业务表；节点 8 只在校验失败时触发，最多 ``agent.sql_loop.max_retries`` 轮。
注意：本脚本不执行 SQL、也不走图调度（便于逐段看中间产物）；
要走编译后的图并拿到 ``result``，用 ``python -m app.scripts.run_graph_demo``。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.agent.nodes import (
    make_build_context_node,
    make_extract_keywords_node,
    make_fix_sql_node,
    make_generate_sql_node,
    make_recall_fields_node,
    make_recall_metrics_node,
    make_recall_values_node,
    make_validate_sql_node,
)
from app.agent.state import AgentState, Keywords, initial_state
from app.clients import ClientManager
from app.conf import get_app_config
from app.core import logger, request_context, setup_logging
from app.scripts.demo_deps import build_mock_deps, build_real_deps

DEFAULT_QUESTION = "统计心内科上个月的门诊量"


# --- 主流程 ------------------------------------------------------------------


async def run(question: str, *, mock: bool) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)

    with request_context() as request_id:
        manager: ClientManager | None = None
        try:
            if mock:
                deps = build_mock_deps(cfg)
                logger.info("以 mock 模式运行，不连接任何外部服务")
            else:
                cfg.assert_ready()  # 占位符未替换时给出明确报错，而不是 DNS 失败
                manager = ClientManager(cfg)
                await manager.connect(verify=False)
                deps = build_real_deps(cfg, manager)

            state: AgentState = initial_state(request_id, question, cfg.agent.sql_loop.max_retries)
            nodes = (
                ("extract_keywords", make_extract_keywords_node(deps.fast_model)),
                ("recall_fields", make_recall_fields_node(deps.qdrant, deps.embedder)),
                ("recall_metrics", make_recall_metrics_node(deps.qdrant, deps.embedder)),
                ("recall_values", make_recall_values_node(deps.elasticsearch)),
                ("build_context", make_build_context_node()),
                ("generate_sql", make_generate_sql_node(deps.chat_model)),
                ("validate_sql", make_validate_sql_node(deps.mysql)),
            )
            for name, node in nodes:
                delta = await node(state)
                state.update(delta)  # type: ignore[typeddict-item]
                logger.info("节点完成 | node={} fields={}", name, sorted(delta))

            # 校验失败 -> 修正 -> 再校验，最多 max_retries 轮（图上由条件边完成）
            fix = make_fix_sql_node(deps.chat_model)
            validate = make_validate_sql_node(deps.mysql)
            while not state.get("sql_valid") and state.get("error"):
                loop = state.get("sql_loop") or {}
                if int(loop.get("retry_count") or 0) >= int(loop.get("max_retries") or 0):
                    break
                for name, node in (("fix_sql", fix), ("validate_sql", validate)):
                    delta = await node(state)
                    state.update(delta)  # type: ignore[typeddict-item]
                    logger.info("节点完成 | node={} fields={}", name, sorted(delta))
                if state.get("sql_valid"):
                    break

            _print_report(state)
            return 0
        except Exception as exc:
            logger.error("运行失败 | error={}", exc)
            print(f"\n[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        finally:
            if manager is not None:
                await manager.close()


def _print_report(state: AgentState) -> None:
    keywords: Keywords = state.get("keywords") or Keywords()
    fields = state.get("recalled_fields") or []
    metrics = state.get("recalled_metrics") or []
    values = state.get("recalled_values") or []

    print("\n" + "=" * 72)
    print(f"request_id : {state.get('request_id')}")
    print(f"question   : {state.get('query')}")
    if state.get("error"):
        print(f"error      : {state['error']}")
    print("-" * 72)
    print("[keywords]")
    print(json.dumps(keywords.model_dump(), ensure_ascii=False, indent=2))

    print(f"\n[recalled_fields] {len(fields)} 条")
    for item in fields:
        print(f"  {item.score:.3f}  {item.table}.{item.column}  {item.description}")
    print(f"\n[recalled_metrics] {len(metrics)} 条")
    for item in metrics:
        print(f"  {item.score:.3f}  {item.name} = {item.expression}  ({item.caliber})")
    print(f"\n[recalled_values] {len(values)} 条")
    for item in values:
        print(f"  {item.score:.3f}  {item.field} -> {item.value}  alias={item.alias or '-'}")

    context = state.get("context") or ""
    print(f"\n[context] {len(context)} 字符")
    print(context or "  （空：召回结果被白名单/口径规则全部过滤）")

    sql = state.get("sql") or ""
    print(f"\n[sql] {len(sql)} 字符")
    print(sql or "  （空：生成失败，见上方 error）")

    loop = state.get("sql_loop") or {}
    print(
        f"\n[sql_valid] {state.get('sql_valid')}  修正次数={loop.get('retry_count', 0)}"
        f"/{loop.get('max_retries', 0)}"
    )
    if not state.get("sql_valid") and state.get("error"):
        print(f"  失败原因: {state['error']}")

    print("=" * 72 + "\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="跑通节点 1-8（不启动 FastAPI）")
    parser.add_argument("question", nargs="?", default=DEFAULT_QUESTION, help="自然语言问题")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="用假模型/假客户端运行，不连接任何外部服务",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(run(args.question, mock=args.mock))


if __name__ == "__main__":
    raise SystemExit(main())
