"""CLI：建审计表 ``query_log``（幂等）。

为什么需要单独一个脚本：容器**只在数据卷为空时**执行 ``/docker-entrypoint-initdb.d``，
已有卷不会再跑 DDL；而审计表是新增表，存量库必须显式补建一次。

与演示业务表一样的约定：脚本与容器初始化读**同一份 SQL**（``03_query_log.sql``），
因此两条路径产出的表结构完全一致，不重复维护 DDL。

用法::

    python -m app.scripts.init_query_log            # 建表（已存在则跳过）
    python -m app.scripts.init_query_log --check    # 只看表是否存在、有多少行
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import text

from app.clients import ClientManager
from app.conf import get_app_config
from app.core import logger, request_context, setup_logging
from app.scripts.init_demo_dw import split_statements

__all__ = ["DDL_PATH", "run"]

DDL_PATH = Path(__file__).resolve().parents[2] / "docker" / "mysql" / "init" / "03_query_log.sql"

_TABLE = "query_log"


async def _exists(manager: ClientManager) -> bool:
    async with manager.mysql.sessionmaker() as session:
        result = await session.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = :name"
            ),
            {"name": _TABLE},
        )
        return int(result.scalar() or 0) > 0


async def _count(manager: ClientManager) -> int:
    async with manager.mysql.sessionmaker() as session:
        result = await session.execute(text(f"SELECT COUNT(*) FROM `{_TABLE}`"))
        return int(result.scalar() or 0)


async def run(args: argparse.Namespace) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)

    if not DDL_PATH.is_file():
        print(f"\n[文件缺失] 找不到 {DDL_PATH}", file=sys.stderr)
        return 1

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
                if not await _exists(manager):
                    print(f"\n[未建表] 数据库中没有 {_TABLE}", file=sys.stderr)
                    print("  -> 执行：python -m app.scripts.init_query_log", file=sys.stderr)
                    return 1
                print(f"\n{_TABLE} 已存在，当前 {await _count(manager)} 行")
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

            logger.info("审计表就绪 | table={} statements={}", _TABLE, len(statements))
            print(f"\n审计表已就绪：{_TABLE}（当前 {await _count(manager)} 行）")
            return 0
        finally:
            await manager.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="建审计表 query_log（幂等）")
    parser.add_argument("--check", action="store_true", help="只检查表是否存在与行数")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
