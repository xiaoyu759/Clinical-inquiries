"""CLI：建演示业务表并灌入确定性 demo 数据（``docker/mysql/init/02_demo_dw.sql``）。

为什么需要它：

- 容器**只在数据卷为空时**执行 ``/docker-entrypoint-initdb.d``，已有卷不会再跑 DDL；
- ``validate_sql`` 要 EXPLAIN 真实对象、``execute_sql`` 要真实数据，缺表就只能一路报错。

脚本与容器初始化读取同一份 SQL，因此两条路径产出的表结构完全一致（不再重复维护 DDL）。
SQL 里的种子数据用 ``CURDATE()`` 表达式，且每段先按固定 ID 区间 DELETE，
所以**重复执行不会翻倍，日期也永远相对当天**。

用法::

    python -m app.scripts.init_demo_dw            # 建表 + 灌数据
    python -m app.scripts.init_demo_dw --check    # 只看当前行数，不执行
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import text

from app.clients import ClientManager
from app.conf import get_app_config, get_meta_config
from app.core import logger, request_context, setup_logging

__all__ = ["DDL_PATH", "run", "split_statements"]

#: 与容器初始化共用同一份 SQL
DDL_PATH = Path(__file__).resolve().parents[2] / "docker" / "mysql" / "init" / "02_demo_dw.sql"


def split_statements(sql: str) -> list[str]:
    """把整份 SQL 切成单条语句。

    只支持本项目 DDL 的写法：``--`` 行注释、语句以行尾分号结束、字符串字面量里
    不含分号。刻意不引入 sqlparse——多一个依赖只为跑一个 demo 脚本不划算。
    """
    lines = [line for line in sql.splitlines() if not line.lstrip().startswith("--")]
    body = "\n".join(lines)
    return [stmt.strip() for stmt in body.split(";") if stmt.strip()]


async def _counts(manager: ClientManager, tables: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in tables:
        async with manager.mysql.sessionmaker() as session:
            counts[table] = int(
                (await session.execute(text(f"SELECT COUNT(*) FROM {table}"))).scalar() or 0
            )
    return counts


async def run(args: argparse.Namespace) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)
    meta = get_meta_config()

    if not DDL_PATH.is_file():
        print(f"\n[文件缺失] 找不到 {DDL_PATH}", file=sys.stderr)
        return 1

    tables = meta.whitelist.ordered_names()

    with request_context():
        manager = ClientManager(cfg)
        try:
            cfg.assert_ready(require=("mysql",))
        except RuntimeError as exc:
            print(f"\n[配置未就绪] {exc}", file=sys.stderr)
            return 1

        try:
            await manager.connect(verify=False)
            health = await manager.check_health()
            if health.get("mysql") != "ok":
                print("\n[前置条件不满足] MySQL 不可用：", file=sys.stderr)
                print(f"  {health.get('mysql')}", file=sys.stderr)
                return 1

            if args.check:
                counts = await _counts(manager, tables)
                print("\n当前行数：")
                for table, count in counts.items():
                    print(f"  {table:26} {count}")
                return 0

            statements = split_statements(DDL_PATH.read_text(encoding="utf-8"))
            async with manager.mysql.sessionmaker() as session:
                for index, statement in enumerate(statements, 1):
                    try:
                        await session.execute(text(statement))
                    except Exception as exc:
                        head = " ".join(statement.split())[:120]
                        print(
                            f"\n[执行失败] 第 {index} 条语句：{head}…\n  {exc}",
                            file=sys.stderr,
                        )
                        await session.rollback()
                        return 1
                await session.commit()

            counts = await _counts(manager, tables)
            logger.info("演示业务表就绪 | tables={} statements={}", len(tables), len(statements))
            print("\n演示业务表已就绪：")
            for table, count in counts.items():
                print(f"  {table:26} {count} 行")
            print('\n下一步：python -m app.scripts.run_nodes_demo "统计心内科上个月的门诊量"')
            return 0
        finally:
            await manager.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="建演示业务表并灌入 demo 数据")
    parser.add_argument("--check", action="store_true", help="只统计行数，不执行 DDL/DML")
    return parser


def main() -> int:
    return asyncio.run(run(build_parser().parse_args()))


if __name__ == "__main__":
    sys.exit(main())
