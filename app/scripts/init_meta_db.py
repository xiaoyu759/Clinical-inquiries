"""CLI：建元数据表（开发环境）并可写入一份示例元数据。

两种建表路径的分工见 :mod:`app.models.schema`：生产/容器用
``docker/mysql/init/01_meta_schema.sql``，本机开发用这个脚本的 ``create_all``。

用法::

    # 建表 + 写入示例元数据（幂等：唯一键冲突时更新，不重复插入）
    python -m app.scripts.init_meta_db

    # 只建表，不写示例数据
    python -m app.scripts.init_meta_db --no-seed

    # 删表重建（会清空三张元数据表，必须显式加 --yes）
    python -m app.scripts.init_meta_db --reset --yes

示例数据的作用：没有元数据时三路召回恒为 0 条，节点测试能过但真实链路跑不出结果。
写完之后执行 ``python -m app.scripts.build_meta_kb`` 即可得到可检索的知识库。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from sqlalchemy import text

from app.clients import ClientManager
from app.conf import get_app_config, get_meta_config
from app.core import logger, request_context, setup_logging
from app.models import (
    SchemaConfigMismatch,
    assert_schema_matches_config,
    create_meta_tables,
    drop_meta_tables,
    meta_table_names,
)
from app.repositories import MySQLRepository

# --- 示例元数据 ---------------------------------------------------------------
# 只覆盖 README 里 5 条样例问题所需的表/字段/指标，够跑通端到端，不作为业务口径依据。

DEMO_FIELDS: list[dict[str, Any]] = [
    # (table_name, column_name, data_type, description, aliases, is_dimension)
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "visit_id",
        "data_type": "bigint",
        "description": "就诊流水号",
        "aliases": "就诊ID,门诊流水号",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "patient_id",
        "data_type": "varchar(64)",
        "description": "患者ID",
        "aliases": "病历号,患者编号",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "dept_name",
        "data_type": "varchar(64)",
        "description": "就诊科室名称",
        "aliases": "科室,就诊科室",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "doctor_name",
        "data_type": "varchar(64)",
        "description": "出诊医生姓名",
        "aliases": "医生,出诊医生",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "visit_date",
        "data_type": "date",
        "description": "就诊日期",
        "aliases": "就诊时间,就诊日",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "visit_type",
        "data_type": "varchar(32)",
        "description": "门诊类型（普通/专家/急诊）",
        "aliases": "号别,挂号类型",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "total_fee",
        "data_type": "decimal(12,2)",
        "description": "就诊总费用",
        "aliases": "费用,金额,门诊费用",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_outpatient_visit",
        "column_name": "is_refunded",
        "data_type": "tinyint",
        "description": "是否退号（1 退号）",
        "aliases": "退号,是否退费",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dws_dept_monthly_ops",
        "column_name": "stat_month",
        "data_type": "varchar(7)",
        "description": "统计月份（YYYY-MM）",
        "aliases": "月份,月度",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dws_dept_monthly_ops",
        "column_name": "dept_name",
        "data_type": "varchar(64)",
        "description": "科室名称",
        "aliases": "科室",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dws_dept_monthly_ops",
        "column_name": "outpatient_visits",
        "data_type": "int",
        "description": "科室月度门诊人次",
        "aliases": "门诊量,门诊人次",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dws_dept_monthly_ops",
        "column_name": "drug_revenue",
        "data_type": "decimal(14,2)",
        "description": "科室月度药品收入",
        "aliases": "药品收入,药品销售额",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_inpatient_discharge",
        "column_name": "discharge_id",
        "data_type": "bigint",
        "description": "出院流水号",
        "aliases": "出院记录ID",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_inpatient_discharge",
        "column_name": "dept_name",
        "data_type": "varchar(64)",
        "description": "出院科室名称",
        "aliases": "出院科室,科室",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_inpatient_discharge",
        "column_name": "admit_date",
        "data_type": "date",
        "description": "入院日期",
        "aliases": "入院时间",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_inpatient_discharge",
        "column_name": "discharge_date",
        "data_type": "date",
        "description": "出院日期",
        "aliases": "出院时间",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_inpatient_discharge",
        "column_name": "los_days",
        "data_type": "int",
        "description": "住院天数（出院日期 - 入院日期）",
        "aliases": "住院日,住院时长",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_drug_revenue",
        "column_name": "drug_name",
        "data_type": "varchar(128)",
        "description": "药品名称",
        "aliases": "药名,药品",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_drug_revenue",
        "column_name": "dept_name",
        "data_type": "varchar(64)",
        "description": "开单科室名称",
        "aliases": "开单科室,科室",
        "is_dimension": 1,
        "status": 1,
    },
    {
        "table_name": "dwd_drug_revenue",
        "column_name": "sale_amount",
        "data_type": "decimal(14,2)",
        "description": "药品销售金额",
        "aliases": "药品收入,销售额",
        "is_dimension": 0,
        "status": 1,
    },
    {
        "table_name": "dwd_drug_revenue",
        "column_name": "stat_date",
        "data_type": "date",
        "description": "统计日期",
        "aliases": "日期,业务日期",
        "is_dimension": 1,
        "status": 1,
    },
]

DEMO_METRICS: list[dict[str, Any]] = [
    {
        "metric_name": "门诊量",
        "expression": "COUNT(DISTINCT visit_id)",
        "caliber": "按就诊人次统计，包含已退号记录；同一天同一患者多次就诊计多次",
        # 口径明确「包含已退号」，所以出现 is_refunded=0 就是违背口径
        "required_filters": "",
        "forbidden_filters": "is_refunded=0",
        "unit": "人次",
        "table_name": "dwd_outpatient_visit",
        "aliases": "门诊人次,门诊就诊量",
        "status": 1,
    },
    {
        "metric_name": "门诊收入",
        "expression": "SUM(total_fee)",
        "caliber": "就诊总费用合计，含挂号费与诊疗费，不含已退号记录",
        "required_filters": "is_refunded=0",
        "forbidden_filters": "",
        "unit": "元",
        "table_name": "dwd_outpatient_visit",
        "aliases": "门诊费用,门诊总收入",
        "status": 1,
    },
    {
        "metric_name": "药品收入",
        "expression": "SUM(sale_amount)",
        "caliber": "按开单科室归集的药品销售金额，不含耗材与检查收入",
        "required_filters": "",
        "forbidden_filters": "",
        "unit": "元",
        "table_name": "dwd_drug_revenue",
        "aliases": "药品销售额,药品费用",
        "status": 1,
    },
    {
        "metric_name": "药品收入占比",
        "expression": "SUM(sale_amount) / NULLIF(SUM(sale_amount) + SUM(total_fee), 0)",
        "caliber": "药品收入占医疗总收入的比例，按开单科室归集，分母为药品收入加门诊收入",
        "required_filters": "",
        "forbidden_filters": "",
        "unit": "%",
        "table_name": "dwd_drug_revenue",
        "aliases": "药占比,药品占比",
        "status": 1,
    },
    {
        "metric_name": "平均住院日",
        "expression": "AVG(los_days)",
        "caliber": "出院患者住院天数均值，排除当日入院当日出院记录",
        # 字面检测只能覆盖「los_days>0」这种写法；admission_date<>discharge_date
        # 之类的等价写法判不出来，会落到 unverified 而不是 conflict。
        "required_filters": "los_days>0",
        "forbidden_filters": "",
        "unit": "天",
        "table_name": "dwd_inpatient_discharge",
        "aliases": "平均住院天数,住院日",
        "status": 1,
    },
    {
        "metric_name": "出院人次",
        "expression": "COUNT(DISTINCT discharge_id)",
        "caliber": "统计期内办理出院的人次，按出院日期归集",
        "required_filters": "",
        "forbidden_filters": "",
        "unit": "人次",
        "table_name": "dwd_inpatient_discharge",
        "aliases": "出院人数,出院量",
        "status": 1,
    },
]

DEMO_VALUES: list[dict[str, Any]] = [
    {
        "field_name": "dept_name",
        "field_value": "心血管内科",
        "aliases": "心内科,心内,心血管科",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "dept_name",
        "field_value": "呼吸内科",
        "aliases": "呼吸科,呼内",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "dept_name",
        "field_value": "消化内科",
        "aliases": "消化科,消内",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "dept_name",
        "field_value": "普通外科",
        "aliases": "普外科,普外",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "dept_name",
        "field_value": "儿科",
        "aliases": "小儿科,儿内",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "visit_type",
        "field_value": "普通门诊",
        "aliases": "普诊,普通号",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "visit_type",
        "field_value": "专家门诊",
        "aliases": "专家号,特需门诊",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "visit_type",
        "field_value": "急诊",
        "aliases": "急诊号,急诊门诊",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    },
    {
        "field_name": "drug_name",
        "field_value": "阿托伐他汀钙片",
        "aliases": "立普妥,阿托伐他汀",
        "table_name": "dwd_drug_revenue",
        "status": 1,
    },
    {
        "field_name": "drug_name",
        "field_value": "注射用头孢曲松钠",
        "aliases": "头孢曲松,罗氏芬",
        "table_name": "dwd_drug_revenue",
        "status": 1,
    },
]

_FIELD_UPDATE_COLUMNS = ["data_type", "description", "aliases", "is_dimension", "status"]
_METRIC_UPDATE_COLUMNS = [
    "expression",
    "caliber",
    "required_filters",
    "forbidden_filters",
    "unit",
    "table_name",
    "aliases",
    "status",
]
_VALUE_UPDATE_COLUMNS = ["aliases", "table_name", "status"]


async def _ensure_metric_filter_columns(engine: Any) -> list[str]:
    """给存量库补口径筛选列（幂等）。

    ``create_all`` 只建「不存在的表」，不会给已存在的表加列；容器里的
    ``01_meta_schema.sql`` 也只在数据卷为空时跑一次。所以新增列必须单独 ALTER，
    否则老库上 ``SELECT meta_metric.required_filters`` 会直接报「列不存在」。

    先查 ``information_schema`` 再 ALTER，重复执行安全（MySQL 8.0 的
    ``ADD COLUMN IF NOT EXISTS`` 并未完全兼容所有分支，显式判断更稳）。
    """
    added: list[str] = []
    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = 'meta_metric'"
            )
        )
        existing = {str(row[0]).lower() for row in rows}
        for column, comment in (
            ("required_filters", "口径要求的筛选谓词，分号分隔"),
            ("forbidden_filters", "口径禁止的筛选谓词，分号分隔"),
        ):
            if column in existing:
                continue
            await conn.execute(
                text(
                    f"ALTER TABLE `meta_metric` ADD COLUMN `{column}` "
                    f"VARCHAR(512) NOT NULL DEFAULT '' COMMENT '{comment}'"
                )
            )
            added.append(column)
    return added


async def _seed(repo: MySQLRepository) -> dict[str, int]:
    """写入示例元数据；唯一键冲突时更新，可重复执行。"""
    return {
        "fields": await repo.bulk_upsert_fields(DEMO_FIELDS, update_columns=_FIELD_UPDATE_COLUMNS),
        "metrics": await repo.bulk_upsert_metrics(
            DEMO_METRICS, update_columns=_METRIC_UPDATE_COLUMNS
        ),
        "values": await repo.bulk_upsert_values(DEMO_VALUES, update_columns=_VALUE_UPDATE_COLUMNS),
    }


async def run(args: argparse.Namespace) -> int:
    cfg = get_app_config()
    setup_logging(cfg.logging)
    meta = get_meta_config()

    with request_context():
        manager = ClientManager(cfg)
        try:
            # 占位符未替换是最常见的首次运行失败，单独拦截给可读提示，不抛整段堆栈
            try:
                # 本脚本只用 MySQL：LLM / 向量库的 Key 还没配也不该拦住建表
                cfg.assert_ready(require=("mysql",))
            except RuntimeError as exc:
                print(f"\n[配置未就绪] {exc}", file=sys.stderr)
                print("提示：复制 .env.example 为 .env 并填入必填项。", file=sys.stderr)
                return 1

            try:
                assert_schema_matches_config(meta)
            except SchemaConfigMismatch as exc:
                print(f"\n[配置错误] {exc}", file=sys.stderr)
                return 1

            await manager.connect(verify=False)
            health = await manager.check_health()
            if health.get("mysql") != "ok":
                print("\n[前置条件不满足] MySQL 不可用：", file=sys.stderr)
                print(f"  {health.get('mysql')}", file=sys.stderr)
                print("  -> 检查 .env 的 MEDQ_MYSQL__* 与数据库是否已创建", file=sys.stderr)
                return 1

            engine = manager.mysql.engine
            if args.reset:
                if not args.yes:
                    print(
                        "\n[已拒绝] --reset 会 DROP 三张元数据表，必须同时加 --yes 确认。",
                        file=sys.stderr,
                    )
                    return 1
                dropped = await drop_meta_tables(engine)
                logger.warning("已删除元数据表 | tables={}", dropped)
                print(f"[reset] 已删除：{', '.join(dropped)}")

            tables = await create_meta_tables(engine)
            print(f"[建表] 已就绪：{', '.join(tables)}")

            added = await _ensure_metric_filter_columns(engine)
            if added:
                logger.info("已补口径筛选列 | columns={}", added)
                print(f"[迁移] meta_metric 新增列：{', '.join(added)}")
            else:
                print("[迁移] meta_metric 口径筛选列已存在，跳过")

            if not args.no_seed:
                repo = MySQLRepository(manager.mysql.sessionmaker, meta=meta)
                affected = await _seed(repo)
                for kind, count in affected.items():
                    # MySQL 对「更新」计 2 行，故这里说明是受影响行数而非条数
                    print(f"[示例数据] {kind}: 影响 {count} 行（含更新计 2 行）")

            names = meta_table_names()
            source = f"{names['metric']} / {names['field']} / {names['value']}"
            print("\n" + "=" * 70)
            print(f"元数据表已就绪（source 配置：{source}）")
            print("下一步：python -m app.scripts.build_meta_kb --dry-run   # 先看会写什么")
            print("然后  ：python -m app.scripts.build_meta_kb             # 真正写 Qdrant + ES")
            print("=" * 70 + "\n")
            return 0
        except Exception as exc:
            logger.exception("初始化失败 | error={}", exc)
            print(f"\n[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        finally:
            await manager.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="建元数据表并写入示例元数据（开发环境）")
    parser.add_argument(
        "--reset", action="store_true", help="先 DROP 三张元数据表再重建（需配合 --yes）"
    )
    parser.add_argument("--yes", action="store_true", help="确认执行 --reset 的破坏性操作")
    parser.add_argument("--no-seed", action="store_true", help="只建表，不写示例元数据")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
