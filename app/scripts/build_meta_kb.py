"""CLI：重建元数据知识库（MySQL -> Qdrant + Elasticsearch）。

用法::

    # 全量重建（默认：删集合/索引后重建，保证与 MySQL 完全一致）
    python -m app.scripts.build_meta_kb

    # 只增量覆盖，不删集合（点 ID 确定性，重复执行幂等）
    python -m app.scripts.build_meta_kb --no-recreate

    # 只看「会写什么」：读 MySQL、拼文本与 payload，不调 embedding、不写索引
    python -m app.scripts.build_meta_kb --dry-run

    # 调小批次观察分批行为
    python -m app.scripts.build_meta_kb --batch-size 20

退出码：0 成功且条数校验通过；1 前置依赖不可用；2 写入条数与索引条数不一致。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.clients import ClientManager
from app.conf import get_app_config, get_meta_config
from app.core import logger, request_context, setup_logging
from app.repositories import build_repositories
from app.services.meta_kb import (
    KBBuildReport,
    KBDocuments,
    MetaKBBuilder,
    field_payload,
    field_text,
    metric_text,
    value_document,
)

#: 依赖不可用时给一条能直接照做的提示，而不是让用户去读堆栈
DEPENDENCY_HINTS = {
    "mysql": "检查 .env 的 MEDQ_MYSQL__* ，以及 MySQL 是否可连、元数据表是否已建",
    "qdrant": "检查 MEDQ_QDRANT__HOST / HTTP_PORT，以及 Qdrant 服务是否在运行",
    "elasticsearch": "检查 MEDQ_ELASTICSEARCH__HOSTS，以及 ES 服务是否在运行",
    "embedding": "检查 MEDQ_EMBEDDING__BASE_URL，以及 TEI embedding 服务是否在运行",
}


def _print_preview(builder: MetaKBBuilder, docs: KBDocuments, sample: int = 3) -> None:
    """dry-run 预览：把「要写进索引的东西」原样打出来，方便人工核对契约。"""
    print("\n" + "=" * 78)
    print("DRY-RUN：仅读取 MySQL 并拼装文档，未调用 embedding、未写任何索引")
    print("-" * 78)
    print(f"待写入 fields  : {len(docs.fields)} 条（跳过 {docs.skipped_fields}）")
    print(f"待写入 metrics : {len(docs.metrics)} 条（跳过 {docs.skipped_metrics}）")
    print(f"待写入 values  : {len(docs.values)} 条（跳过 {docs.skipped_values}）")
    print(f"目标集合       : {builder.fields_collection} / {builder.metrics_collection}")
    print(f"目标索引       : {builder.values_index}")

    for title, rows, text_fn, payload_fn in (
        ("meta_fields", docs.fields, field_text, field_payload),
        ("meta_metrics", docs.metrics, metric_text, lambda row: {}),
    ):
        print("-" * 78)
        print(f"[{title}] 前 {min(sample, len(rows))} 条：")
        for row in rows[:sample]:
            print(f"  embedding 文本 : {text_fn(row)}")
            payload = payload_fn(row)
            if payload:
                print(f"  payload       : {json.dumps(payload, ensure_ascii=False)}")

    print("-" * 78)
    print(f"[{builder.values_index}] 前 {min(sample, len(docs.values))} 条：")
    for row in docs.values[:sample]:
        print(f"  document       : {json.dumps(value_document(row), ensure_ascii=False)}")
    print("=" * 78 + "\n")


def _print_report(report: KBBuildReport) -> None:
    rows = (
        ("Qdrant meta_fields", report.fields, report.field_batches, report.index_fields),
        ("Qdrant meta_metrics", report.metrics, report.metric_batches, report.index_metrics),
        ("ES meta_values", report.values, report.value_batches, report.index_values),
    )
    print("\n" + "=" * 78)
    print("知识库构建结果")
    print("-" * 78)
    print(f"{'目标':<22}{'写入':>8}{'批次':>8}{'索引条数':>12}")
    for name, written, batches, indexed in rows:
        print(f"{name:<22}{written:>8}{batches:>8}{indexed:>12}")
    print("-" * 78)
    print(f"是否重建集合/索引 : {report.recreated}")
    print(f"条数校验          : {'通过' if report.verified else '不一致'}")
    print("=" * 78 + "\n")


async def run(args: argparse.Namespace) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)
    meta = get_meta_config()

    with request_context():
        required = (
            {"mysql"}
            if args.dry_run
            else {
                "mysql",
                "qdrant",
                "elasticsearch",
                "embedding",
            }
        )
        manager = ClientManager(cfg)
        try:
            # 占位符未替换是最常见的首次运行失败，单独拦截给可读提示，不抛整段堆栈
            try:
                cfg.assert_ready(require=required)
            except RuntimeError as exc:
                print(f"\n[配置未就绪] {exc}", file=sys.stderr)
                print("提示：复制 .env.example 为 .env 并填入必填项。", file=sys.stderr)
                return 1
            await manager.connect(verify=False)
            health = await manager.check_health()
            down = {name: value for name, value in health.items() if value != "ok"}
            blocking = {name: value for name, value in down.items() if name in required}
            if blocking:
                print("\n[前置条件不满足] 以下依赖不可用：", file=sys.stderr)
                for name, detail in blocking.items():
                    print(f"  - {name}: {detail}", file=sys.stderr)
                    print(f"    -> {DEPENDENCY_HINTS.get(name, '')}", file=sys.stderr)
                print(
                    "\n提示：先用 python -m app.scripts.init_meta_db 建表并写入示例元数据。",
                    file=sys.stderr,
                )
                return 1

            repos = build_repositories(
                manager.mysql, manager.qdrant, manager.elasticsearch, meta=meta
            )
            builder = MetaKBBuilder(
                repos.mysql,
                repos.qdrant,
                repos.elasticsearch,
                manager.embedding,
                meta=meta,
                batch_size=args.batch_size,
                recreate=not args.no_recreate,
            )

            if args.dry_run:
                docs = await builder.collect()
                _print_preview(builder, docs)
                return 0

            report = await builder.build()
            _print_report(report)
            if not report.verified:
                print(
                    "[警告] 写入条数与索引条数不一致，请查看日志中的 error 行。",
                    file=sys.stderr,
                )
                return 2
            return 0
        except Exception as exc:
            logger.exception("知识库构建失败 | error={}", exc)
            print(f"\n[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        finally:
            await manager.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="重建元数据知识库（MySQL -> Qdrant + ES）")
    parser.add_argument(
        "--no-recreate",
        action="store_true",
        help="不删除已有集合/索引，直接覆盖写入（点 ID 确定性，可重复执行）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读 MySQL 并打印将写入的文本/payload，不调 embedding、不写索引",
    )
    parser.add_argument("--batch-size", type=int, default=100, help="每批条数，默认 100")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
