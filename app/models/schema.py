"""元数据表的建表/校验入口。

**为什么同时存在 ORM ``create_all`` 和 ``docker/mysql/init`` 里的 DDL？**

- ``docker/mysql/init/01_meta_schema.sql`` 是**权威形态**：字符集、引擎、注释、索引
  都写死，容器首次启动自动执行，不需要 Python 参与。
- ``create_meta_tables()`` 是**开发便利**：本机已有 MySQL、不想手动跑 SQL 时,
  ``python -m app.scripts.init_meta_db`` 一条命令建表（``checkfirst=True``，可重复执行）。

两条路径必须产出同一张表，因此 ``tests/models/test_meta_schema.py`` 会解析 DDL 并
逐列比对 ORM 定义——DDL 改了忘记同步 ORM、或者反过来，测试立刻失败。
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from app.conf import MetaConfig, get_meta_config
from app.models.base import Base
from app.models.meta import MetaField, MetaMetric, MetaValue

__all__ = [
    "META_DDL_PATH",
    "SchemaConfigMismatch",
    "assert_schema_matches_config",
    "create_meta_tables",
    "drop_meta_tables",
    "meta_table_names",
]

#: 权威 DDL 文件（容器初始化与文档都以它为准）
META_DDL_PATH = (
    Path(__file__).resolve().parents[2] / "docker" / "mysql" / "init" / "01_meta_schema.sql"
)


class SchemaConfigMismatch(RuntimeError):
    """``conf/meta_config.yaml`` 的 source 表名与 ORM 模型不一致。"""


def meta_table_names() -> dict[str, str]:
    """返回 ``{"metric": "meta_metric", ...}``，供脚本与测试核对。"""
    return {
        "metric": MetaMetric.__tablename__,
        "field": MetaField.__tablename__,
        "value": MetaValue.__tablename__,
    }


def assert_schema_matches_config(meta: MetaConfig | None = None) -> None:
    """校验元数据配置里的表名与 ORM 完全一致，不一致立即失败。

    这个检查放在建表/建库之前：如果配置写的是 ``meta_field_v2`` 而 ORM 是
    ``meta_field``，脚本会「读一张空表 -> 建一个空知识库 -> 召回恒为 0 条」，
    排查成本极高。宁可启动就报错。
    """
    cfg = meta or get_meta_config()
    expected = meta_table_names()
    actual = {
        "metric": cfg.source.metric_table.strip().strip("`"),
        "field": cfg.source.field_table.strip().strip("`"),
        "value": cfg.source.value_table.strip().strip("`"),
    }
    mismatch = {
        kind: (actual[kind], expected[kind]) for kind in expected if actual[kind] != expected[kind]
    }
    if mismatch:
        detail = "；".join(
            f"配置 {kind}={got!r} 与 ORM 期望 {want!r}" for kind, (got, want) in mismatch.items()
        )
        raise SchemaConfigMismatch(
            f"conf/meta_config.yaml 的 source 表名与 ORM 模型不一致：{detail}。"
            "请改配置或改 app/models/meta.py 的 __tablename__，两边必须相同。"
        )


async def create_meta_tables(engine: AsyncEngine) -> list[str]:
    """建表（存在则跳过），返回本次涉及的物理表名。"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return sorted(Base.metadata.tables)


async def drop_meta_tables(engine: AsyncEngine) -> list[str]:
    """删表，供 ``init_meta_db --reset`` 使用；**不可**在生产库上调用。"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    return sorted(Base.metadata.tables)
