"""节点 5 ``build_context``：三路召回 -> 受控 schema 上下文。

三条硬规则（都在本文件落地，不依赖模型自律）：

1. **白名单是唯一入口**：字段/指标所属表不在 ``meta_config.whitelist.tables`` 内，
   或命中 ``exclude_prefixes``，一律丢弃。模型看不到的表，写不出查询它的 SQL。
2. **无口径的指标不进上下文**：``metric_rules.require_caliber=True`` 时，缺 ``caliber``
   的指标被过滤——口径缺失的指标被生成 SQL，等价于让模型猜业务含义。
3. **取值必须挂到已声明字段上**：``【枚举取值】`` 只输出 ``【字段信息】`` 里出现过的
   ``表.列``，避免上下文自相矛盾（出现一个没声明过的列）。

节点内部是纯内存拼接：不调 LLM、不建连、不读库，因此可以完全离线测试。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.agent.state import AgentState, RecalledField, RecalledMetric, RecalledValue
from app.conf import MetaConfig, get_meta_config
from app.core import logger

__all__ = [
    "HEADER",
    "MAX_VALUES_PER_FIELD",
    "ContextResult",
    "build_context_text",
    "build_schema_context",
    "make_build_context_node",
]

#: 每个字段最多列出的枚举取值数量：召回 top_k 已限流，这里再兜一层，防上下文超长
MAX_VALUES_PER_FIELD = 8

#: 上下文首行：明确「只能用下面这些」，比在 system prompt 里口头约束更有效
HEADER = "# 本次问数可用的元数据（只允许使用下列表与字段，禁止编造不存在的表或列）"


@dataclass(frozen=True, slots=True)
class ContextResult:
    """拼接结果 + 统计信息。统计用于日志与测试断言，不进入 ``state``。"""

    text: str
    tables: tuple[str, ...] = ()
    field_count: int = 0
    metric_count: int = 0
    value_count: int = 0
    missing_count: int = 0
    dropped_fields: int = 0
    dropped_metrics: int = 0
    dropped_values: int = 0

    @property
    def empty(self) -> bool:
        """是否**没有任何可用元数据**。

        只看实体（表/字段/指标/取值），不看【取值告警】——告警是"没有东西可用"的
        说明，不能反过来让一个空上下文显得非空，否则模型会凭常识编 SQL。
        """
        return not (self.tables or self.field_count or self.metric_count or self.value_count)


# --- 入参归一 -----------------------------------------------------------------


def _coerce[ModelT: BaseModel](raw: Any, model: type[ModelT]) -> list[ModelT]:
    """把 ``state`` 里的召回结果统一成模型列表。

    三种来源都要吃得下：节点直传的模型、图状态被序列化后的 dict、以及脏数据。
    """
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    items: list[ModelT] = []
    for item in raw:
        if isinstance(item, model):
            items.append(item)
        elif isinstance(item, dict):
            try:
                items.append(model.model_validate(item))
            except ValidationError:
                logger.debug(
                    "上下文构建忽略无法解析的召回项 | model={} item={}", model.__name__, item
                )
    return items


# --- 纯函数：拼接 -------------------------------------------------------------


def build_schema_context(
    fields: Sequence[RecalledField],
    metrics: Sequence[RecalledMetric],
    values: Sequence[RecalledValue],
    *,
    meta: MetaConfig | None = None,
    missing: Sequence[str] = (),
) -> ContextResult:
    """把三路召回拼成一段文本。无任何 IO，可离线断言。

    ``missing`` 是「用户提到了、但知识库里没召回到」的取值。它们会单列一段
    【取值告警】——不写进【枚举取值】以免模型把猜测当成事实，同时明确要求
    模型要么用包含关系匹配、要么在结论里说明这是模糊匹配。
    """
    cfg = meta or get_meta_config()
    whitelist = cfg.whitelist

    # --- 1. 字段：白名单过滤 + (表, 列) 去重（保留高分）---
    best_fields: dict[tuple[str, str], RecalledField] = {}
    dropped_fields = 0
    for item in fields:
        table = whitelist.normalize_name(item.table)
        column = item.column.strip()
        if not table or not column or not whitelist.allows(table):
            dropped_fields += 1
            continue
        key = (table, column)
        current = best_fields.get(key)
        if current is None or item.score > current.score:
            best_fields[key] = item.model_copy(update={"table": table, "column": column})
    ordered_fields = sorted(best_fields.values(), key=lambda f: (-f.score, f.table, f.column))

    # --- 2. 指标：白名单 + 口径门槛 + 指标名去重 ---
    best_metrics: dict[str, RecalledMetric] = {}
    dropped_metrics = 0
    for item in metrics:
        name = item.name.strip()
        table = whitelist.normalize_name(item.table) if item.table.strip() else ""
        if not name:
            dropped_metrics += 1
            continue
        # 表名留空 = 指标口径不绑定单表（如跨表汇总），不因此丢弃；绑定了就必须在白名单内
        if table and not whitelist.allows(table):
            dropped_metrics += 1
            continue
        if cfg.metric_rules.require_caliber and not item.caliber.strip():
            dropped_metrics += 1
            continue
        key = name.lower()
        current = best_metrics.get(key)
        if current is None or item.score > current.score:
            best_metrics[key] = item.model_copy(update={"name": name, "table": table})
    ordered_metrics = sorted(best_metrics.values(), key=lambda m: (-m.score, m.name))

    # --- 3. 表清单：按白名单配置顺序，只保留「有字段或有指标」的表 ---
    present = {f.table for f in ordered_fields} | {m.table for m in ordered_metrics if m.table}
    tables = tuple(name for name in whitelist.ordered_names() if name in present)

    # --- 4. 取值：解析到「表.列」并挂到已声明字段上 ---
    declared = {(f.table, f.column) for f in ordered_fields}
    # 同名列可能出现在多张表（如 dept_name），挂到相关性最高的那张（ordered_fields 已按分数降序）
    column_to_table: dict[str, str] = {}
    for field in ordered_fields:
        column_to_table.setdefault(field.column.lower(), field.table)

    grouped_values: dict[tuple[str, str], list[str]] = {}
    seen_values: set[tuple[str, str, str]] = set()
    dropped_values = 0
    for item in values:
        value = item.value.strip()
        raw_field = item.field.strip().replace("`", "")
        if not value or not raw_field:
            dropped_values += 1
            continue
        parts = [part.strip() for part in raw_field.split(".") if part.strip()]
        column = parts[-1] if parts else ""
        table = (
            whitelist.normalize_name(parts[-2])
            if len(parts) >= 2
            else column_to_table.get(column.lower(), "")
        )
        if not table or not column or (table, column) not in declared:
            dropped_values += 1
            continue
        key = (table, column, value)
        if key in seen_values:
            continue
        bucket = grouped_values.setdefault((table, column), [])
        if len(bucket) >= MAX_VALUES_PER_FIELD:
            dropped_values += 1
            continue
        seen_values.add(key)
        bucket.append(value)

    # --- 5. 拼装：空小节整段省略，全空则返回空串 ---
    blocks: list[str] = []
    if tables:
        lines = ["【表信息】"]
        for name in tables:
            comment = whitelist.comment_of(name)
            lines.append(f"- 表名: {name}" + (f" ({comment})" if comment else ""))
        blocks.append("\n".join(lines))

    if ordered_fields:
        lines = ["【字段信息】"]
        for field in ordered_fields:
            line = f"- 字段: {field.table}.{field.column}"
            if field.data_type:
                line += f" ({field.data_type})"
            if field.description:
                line += f" -> {field.description}"
            lines.append(line)
        blocks.append("\n".join(lines))

    if ordered_metrics:
        lines = ["【指标口径】"]
        for metric in ordered_metrics:
            line = f"- 指标: {metric.name}"
            if metric.expression:
                line += f" = {metric.expression}"
            extras = [
                part
                for part in (
                    metric.caliber.strip(),
                    f"单位: {metric.unit}" if metric.unit.strip() else "",
                    f"表: {metric.table}" if metric.table else "",
                )
                if part
            ]
            if extras:
                line += " (" + " | ".join(extras) + ")"
            lines.append(line)
        blocks.append("\n".join(lines))

    if grouped_values:
        lines = ["【枚举取值】"]
        for (table, column), items in grouped_values.items():
            joined = ", ".join(f"'{value}'" for value in items)
            lines.append(f"- 字段: {table}.{column} 取值包含 {joined}")
        blocks.append("\n".join(lines))

    # --- 6. 取值告警：用户说了、但库里没有。放在最后，离生成 SQL 最近 ---
    # 注意：告警不算「可用元数据」，没有实体段时整段上下文仍为空串（见 ContextResult.empty）
    warn_block = ""
    if missing:
        lines = ["【取值告警】"]
        for value in missing:
            lines.append(
                f"- 取值 '{value}' 未在知识库中找到：禁止编造该取值；"
                "确需匹配时只能用包含关系（如 LIKE '%..%'），"
                "并在结论中说明这是模糊匹配、不是精确命中。"
            )
        warn_block = "\n".join(lines)

    body = f"{HEADER}\n\n" + "\n\n".join(blocks) if blocks else ""
    text = f"{body}\n\n{warn_block}" if body and warn_block else body

    return ContextResult(
        text=text,
        tables=tables,
        field_count=len(ordered_fields),
        metric_count=len(ordered_metrics),
        value_count=sum(len(items) for items in grouped_values.values()),
        missing_count=len(missing),
        dropped_fields=dropped_fields,
        dropped_metrics=dropped_metrics,
        dropped_values=dropped_values,
    )


def build_context_text(
    fields: Sequence[RecalledField],
    metrics: Sequence[RecalledMetric],
    values: Sequence[RecalledValue],
    *,
    meta: MetaConfig | None = None,
) -> str:
    """:func:`build_schema_context` 的文本快捷方式（测试/脚本常用）。"""
    return build_schema_context(fields, metrics, values, meta=meta).text


# --- 节点工厂 -----------------------------------------------------------------


def make_build_context_node(*, meta: MetaConfig | None = None):
    """构造节点 5。配置在构造期读一次，节点体内不重复读 YAML。"""
    cfg = meta or get_meta_config()

    async def build_context(state: AgentState) -> dict[str, Any]:
        recalled_values = _coerce(state.get("recalled_values"), RecalledValue)
        # 缺失取值由 recall_values 判定（它知道每个关键词的 ES 命中情况）。
        # 这里不重算，避免两套口径打架。
        missing = [
            str(item).strip() for item in (state.get("missing_values") or []) if str(item).strip()
        ]
        result = build_schema_context(
            _coerce(state.get("recalled_fields"), RecalledField),
            _coerce(state.get("recalled_metrics"), RecalledMetric),
            recalled_values,
            meta=cfg,
            missing=missing,
        )
        if result.empty:
            logger.warning(
                "schema 上下文为空 | 召回结果被白名单/口径规则全部过滤，"
                "后续 generate_sql 将没有可用元数据 | missing_values={}",
                missing,
            )
            if missing:
                # 把「为什么空」写进 error：否则下游只会说「上下文为空」，
                # 用户根本不知道自己问的取值压根不在知识库里。
                return {
                    "context": "",
                    "error": (
                        f"未找到与「{'、'.join(missing)}」匹配的取值，"
                        "也没有召回任何可用字段，请改用具体的科室名或指标名"
                    ),
                }
        logger.info(
            "上下文构建完成 | tables={} fields={} metrics={} values={} chars={} "
            "missing_values={} dropped(fields/metrics/values)={}/{}/{}",
            len(result.tables),
            result.field_count,
            result.metric_count,
            result.value_count,
            len(result.text),
            missing,
            result.dropped_fields,
            result.dropped_metrics,
            result.dropped_values,
        )
        return {"context": result.text}

    return build_context
