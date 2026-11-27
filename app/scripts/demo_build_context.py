"""CLI：用真实 MySQL 元数据跑一遍节点 5 ``build_context``，直接看最终上下文文本。

只连 MySQL，不需要 Qdrant / Elasticsearch / TEI / LLM，因此可以在「知识库还没建、
模型 Key 还没配」的阶段先验证上下文拼装是否符合预期。

用法::

    # 读 meta_field / meta_metric / meta_value，拼出上下文
    python -m app.scripts.demo_build_context

    # 额外注入几条「越权/无口径」脏数据，验证白名单与口径门槛确实在过滤
    python -m app.scripts.demo_build_context --inject-dirty

    # 把上下文写到文件，便于和生成 SQL 的 prompt 对照
    python -m app.scripts.demo_build_context --out logs/context.txt

说明：这里的 score 统一置 1.0，因为本脚本绕过了向量召回（无 Qdrant），
只验证「召回结果 -> 上下文」这一段；真实链路里 score 来自 Qdrant。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

from app.agent.nodes import build_schema_context, make_build_context_node
from app.agent.state import RecalledField, RecalledMetric, RecalledValue
from app.clients import MySQLClient
from app.conf import get_app_config, get_meta_config
from app.core import logger, request_context, setup_logging
from app.repositories import MySQLRepository

__all__ = ["load_recalls", "main", "run"]


async def load_recalls(repo: MySQLRepository) -> dict[str, list[Any]]:
    """把 MySQL 里的权威元数据映射成「召回结果」的形状（与 Qdrant/ES 输出同构）。"""
    fields = [
        RecalledField(
            table=str(row.get("table_name") or ""),
            column=str(row.get("column_name") or ""),
            data_type=str(row.get("data_type") or ""),
            description=str(row.get("description") or ""),
            score=1.0,
        )
        for row in await repo.fetch_meta_fields()
    ]
    metrics = [
        RecalledMetric(
            name=str(row.get("metric_name") or ""),
            expression=str(row.get("expression") or ""),
            caliber=str(row.get("caliber") or ""),
            unit=str(row.get("unit") or ""),
            table=str(row.get("table_name") or ""),
            score=1.0,
        )
        for row in await repo.fetch_meta_metrics()
    ]
    values = [
        RecalledValue(
            # meta_value 自身带 table_name，拼成 table.column 交给 build_context 解析
            field=".".join(
                part
                for part in (str(row.get("table_name") or ""), str(row.get("field_name") or ""))
                if part
            ),
            value=str(row.get("field_value") or ""),
            alias=str(row.get("aliases") or ""),
            score=1.0,
        )
        for row in await repo.fetch_meta_values()
    ]
    return {"fields": fields, "metrics": metrics, "values": values}


def _dirty_samples() -> dict[str, list[Any]]:
    """几条故意越界的样例，用来在真实数据之外验证过滤规则。"""
    return {
        "fields": [
            RecalledField(
                table="tmp_ai_guess",
                column="dept_name",
                data_type="varchar(64)",
                description="模型臆造的表字段",
                score=1.0,
            )
        ],
        "metrics": [
            RecalledMetric(
                name="神秘指标",
                expression="SUM(x)",
                caliber="",  # 无口径 -> require_caliber=True 时必须被剔除
                table="dwd_outpatient_visit",
                score=1.0,
            )
        ],
        "values": [RecalledValue(field="unknown_col", value="不存在的列取值", score=1.0)],
    }


async def run(*, inject_dirty: bool, out: Path | None) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)

    with request_context():
        client = MySQLClient(cfg.mysql)
        try:
            await client.connect()
            repo = MySQLRepository(client.sessionmaker)
            data = await load_recalls(repo)
        except Exception as exc:
            logger.error("读取元数据失败 | error={}", exc)
            print(f"\n[失败] 读 MySQL 元数据失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            print(
                "检查点：.env 的 MEDQ_MYSQL__* 是否可连、是否已执行 "
                "docker/mysql/init/01_meta_schema.sql、"
                "python -m app.scripts.init_meta_db 是否写入示例数据",
                file=sys.stderr,
            )
            return 1
        finally:
            await client.close()

    if inject_dirty:
        dirty = _dirty_samples()
        for key in data:
            data[key] = [*data[key], *dirty[key]]

    meta = get_meta_config()
    node = make_build_context_node(meta=meta)
    delta = await node(
        {
            "request_id": "-",
            "query": "（demo：直接喂元数据，未经过关键词抽取与向量召回）",
            "recalled_fields": data["fields"],
            "recalled_metrics": data["metrics"],
            "recalled_values": data["values"],
        }  # type: ignore[typeddict-item]
    )
    text: str = delta.get("context", "")

    # 统计口径与节点内部一致（同一份纯函数），仅用于终端展示
    stats = build_schema_context(data["fields"], data["metrics"], data["values"], meta=meta)

    print("\n" + "=" * 72)
    print(f"metadata db : {cfg.mysql.database} @ {cfg.mysql.host}:{cfg.mysql.port}")
    print(
        f"输入        : fields={len(data['fields'])} metrics={len(data['metrics'])} "
        f"values={len(data['values'])}" + ("（含注入的脏数据）" if inject_dirty else "")
    )
    print(
        f"上下文      : 表={len(stats.tables)} 字段={stats.field_count} "
        f"指标={stats.metric_count} 取值={stats.value_count} 字符={len(text)}"
    )
    print(
        f"被过滤      : 字段={stats.dropped_fields} 指标={stats.dropped_metrics} "
        f"取值={stats.dropped_values}"
    )
    print("-" * 72)
    print(text or "（空上下文：召回结果全部被白名单/口径规则过滤）")
    print("=" * 72 + "\n")

    if out is not None:
        # 落盘是阻塞 IO，放线程池里执行，避免在事件循环里写文件
        await asyncio.to_thread(_write_text, out, text)
        print(f"已写入: {out}")
    return 0


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="用真实 MySQL 元数据演示 build_context 输出")
    parser.add_argument(
        "--inject-dirty",
        action="store_true",
        help="额外注入越权表/无口径指标/未声明字段取值，验证过滤规则",
    )
    parser.add_argument("--out", type=Path, default=None, help="把上下文文本写入指定文件")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(run(inject_dirty=args.inject_dirty, out=args.out))


if __name__ == "__main__":
    raise SystemExit(main())
