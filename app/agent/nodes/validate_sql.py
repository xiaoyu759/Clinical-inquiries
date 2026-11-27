"""节点 7 ``validate_sql``：规则检查 + 真实 ``EXPLAIN``，不调模型、不做改写。

校验顺序（任一步失败即返回，错误文本直接给 ``fix_sql`` 用）：

1. **非空** —— 空 SQL 说明上游生成失败，不必再往下走；
2. **只读闸门** —— 复用 :func:`assert_readonly_sql`：仅 SELECT/WITH、禁多语句、禁写关键字；
3. **表白名单** —— ``FROM`` / ``JOIN`` 后的每个表都必须过 ``meta_config.whitelist``
   （含 ``exclude_prefixes``），否则模型等于在查未授权的表；
4. **列契约** —— 形如 ``t.col`` / ``alias.col`` 的引用必须出现在 ``context`` 的
   【字段信息】里。上下文就是节点 6 的唯一 schema 依据，因此「上下文里没有的列」
   一律判失败——真缺列应该去扩召回，而不是放宽校验；
5. **可执行性** —— 拼 ``EXPLAIN`` 真跑一次，语法错误/表不存在/字段不存在都在这里暴露。

为什么不在这里调模型：校验必须确定性可复现。语义层面的「SQL 是否真的回答了问题」
交给 ``fix_sql`` 之后的人工复核或后续评估节点，不混进安全闸门。

``SELECT '元数据缺失' AS 说明`` 是 ``sql_generate`` 约定的「无法作答」信号，单独识别成
一条可读错误，避免它被当成待修正的 SQL 白白耗掉一次回环。
"""

from __future__ import annotations

import re
from typing import Any

from app.agent.nodes._caliber import build_metric_rules, caliber_messages, check_sql_caliber
from app.agent.state import AgentState
from app.conf import MetaConfig, get_meta_config
from app.core import logger
from app.repositories.base import ReadOnlyViolation
from app.repositories.mysql_repo import MySQLRepository, assert_readonly_sql

__all__ = [
    "MISSING_SENTINEL",
    "make_validate_sql_node",
    "parse_context_columns",
    "validate_sql_text",
]

#: ``sql_generate`` 在元数据不足时被要求返回的单行哨兵语句
MISSING_SENTINEL = "元数据缺失"

_ERROR_PREVIEW = 300

#: 上下文里的字段行：``- 字段: dwd_x.col (type) -> 说明``
_CONTEXT_FIELD_RE = re.compile(
    r"^-\s*字段:\s*(?P<table>[^\s.]+)\.(?P<column>[^\s(（]+)", re.MULTILINE
)

#: FROM / JOIN 后的表引用（可带库名）
_TABLE_REF_RE = re.compile(
    r"\b(?:from|join)\s+([A-Za-z_][\w$]*(?:\.[A-Za-z_][\w$]*)?)", re.IGNORECASE
)
#: FROM / JOIN 后的别名：``from dwd_x t`` / ``from dwd_x as t``
_ALIAS_RE = re.compile(
    r"\b(?:from|join)\s+([A-Za-z_][\w$]*(?:\.[A-Za-z_][\w$]*)?)\s+(?:as\s+)?([A-Za-z_][\w$]*)",
    re.IGNORECASE,
)
#: 限定列引用：``t.col`` / ``db.table``
_QUALIFIED_RE = re.compile(r"\b([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)\b")

#: 出现在表名位置但其后紧跟的是关键字，不是别名
_NON_ALIAS = frozenset(
    {
        "where",
        "on",
        "group",
        "order",
        "limit",
        "having",
        "join",
        "left",
        "right",
        "inner",
        "outer",
        "cross",
        "natural",
        "straight_join",
        "union",
        "using",
        "window",
        "offset",
        "for",
        "as",
        "set",
    }
)


def _mask_literals(sql: str) -> str:
    """把字符串字面量替换成空格，避免把取值里的点号/关键字误认成标识符。"""
    out: list[str] = []
    quote = ""
    for char in sql:
        if quote:
            if char == quote:
                quote = ""
            out.append(" ")
            continue
        if char in ("'", '"'):
            quote = char
            out.append(" ")
            continue
        out.append(char)
    return "".join(out)


def _strip_backticks(sql: str) -> str:
    return sql.replace("`", "")


def parse_context_columns(context: str) -> dict[str, set[str]]:
    """从 ``context`` 的【字段信息】段解析 ``表 -> {列}``（全部小写）。"""
    columns: dict[str, set[str]] = {}
    for match in _CONTEXT_FIELD_RE.finditer(context or ""):
        table = match.group("table").strip().strip("`").lower()
        column = match.group("column").strip().strip("`").lower()
        if table and column:
            columns.setdefault(table, set()).add(column)
    return columns


def validate_sql_text(
    sql: str,
    context: str,
    *,
    meta: MetaConfig | None = None,
    columns: dict[str, set[str]] | None = None,
) -> str:
    """纯函数校验（不含 EXPLAIN）。通过返回空串，失败返回原因。"""
    cfg = meta or get_meta_config()
    body = _strip_backticks((sql or "").strip())
    if not body:
        return "SQL 为空，无法校验"

    if MISSING_SENTINEL in body:
        return (
            "模型判定元数据不足，返回了哨兵语句（SELECT '元数据缺失'）；"
            "请检查召回是否遗漏了时间/分组列或指标口径"
        )

    try:
        assert_readonly_sql(sql)
    except ReadOnlyViolation as exc:
        return f"只读校验未通过：{exc}"

    masked = _mask_literals(body)

    tables = {
        match.group(1).split(".")[-1].strip().lower() for match in _TABLE_REF_RE.finditer(masked)
    }
    if not tables:
        return "未在 SQL 中找到 FROM 子句引用的表"

    disallowed = sorted(name for name in tables if not cfg.whitelist.allows(name))
    if disallowed:
        allowed = ", ".join(cfg.whitelist.ordered_names()) or "<空>"
        return f"访问了白名单外的表：{', '.join(disallowed)}（允许的表：{allowed}）"

    aliases: dict[str, str] = {}
    for match in _ALIAS_RE.finditer(masked):
        table = match.group(1).split(".")[-1].strip().lower()
        alias = match.group(2).strip().lower()
        if alias and alias not in _NON_ALIAS and cfg.whitelist.allows(table):
            aliases[alias] = table

    known = columns if columns is not None else parse_context_columns(context)
    business_db = cfg.meta.business_db.strip().lower()
    for match in _QUALIFIED_RE.finditer(masked):
        left, column = match.group(1).lower(), match.group(2).lower()
        if left == business_db or left in tables:
            table = left
        elif left in aliases:
            table = aliases[left]
        else:
            # 子查询别名、库名以外的未知前缀：无法静态判定，交给 EXPLAIN
            continue
        expected = known.get(table)
        if expected and column not in expected:
            return f"引用了上下文中不存在的列 {table}.{column}；只能使用【字段信息】里列出的列"

    return ""


def make_validate_sql_node(
    mysql: MySQLRepository,
    *,
    meta: MetaConfig | None = None,
    columns: dict[str, set[str]] | None = None,
):
    """构造节点 7。``mysql`` 只用于 ``EXPLAIN``，不执行查询本身。"""
    cfg = meta or get_meta_config()

    async def validate_sql(state: AgentState) -> dict[str, Any]:
        sql = (state.get("sql") or "").strip()
        if not sql:
            # 空 SQL 一定来自上游失败（格式不符 / LLM 异常）。这里必须保留上游原因，
            # 否则最终对外的 error 会退化成一句没信息量的「SQL 为空」。
            upstream = (state.get("error") or "").strip()
            reason = "SQL 为空，无法校验（上游未产出 SQL）"
            if upstream:
                reason = f"{reason}；上游错误：{upstream}"
            logger.warning("SQL 校验失败 | reason={}", reason)
            return {"sql_valid": False, "error": reason}

        reason = validate_sql_text(sql, state.get("context") or "", meta=cfg, columns=columns)
        if reason:
            logger.warning("SQL 规则校验失败 | reason={}", reason)
            return {"sql_valid": False, "error": reason}

        try:
            plan = await mysql.explain(sql)
        except ReadOnlyViolation as exc:  # 理论上到不了这里，防御性兜底
            logger.warning("EXPLAIN 前置校验失败 | error={}", exc)
            return {"sql_valid": False, "error": f"只读校验未通过：{exc}"}
        except Exception as exc:
            logger.warning("EXPLAIN 失败 | error={}", exc)
            detail = str(exc).strip().replace("\n", " ")[:_ERROR_PREVIEW]
            return {"sql_valid": False, "error": f"EXPLAIN 失败：{detail}"}

        logger.info(
            "SQL 校验通过 | exec_plan_rows={} tables={}",
            len(plan),
            sorted({str(row.get("table") or "") for row in plan}),
        )
        logger.debug("EXPLAIN 结果 | plan={}", plan)

        # 口径校验放在 EXPLAIN 之后：只有「合法且能执行」的 SQL 才值得谈口径，
        # 否则会拿一个根本跑不通的 SQL 给用户报口径问题，噪音大于价值。
        delta: dict[str, Any] = {"sql_valid": True, "error": ""}
        fresh = await _caliber_warnings(sql, state, mysql, cfg)
        if fresh:
            delta["warnings"] = fresh
        return delta

    return validate_sql


async def _caliber_warnings(
    sql: str,
    state: AgentState,
    mysql: MySQLRepository,
    cfg: MetaConfig,
) -> list[str]:
    """算出「需要提示给业务人员」的口径告警；任何异常都降级为静默。

    为什么自己去查 MySQL 而不是用召回结果：``required_filters`` /
    ``forbidden_filters`` 是后加的口径字段，向量库里没有；而且校验要的是
    **当前生效**的口径，不是建库那一刻的快照。

    为什么要和已有 ``warnings`` 去重：``validate_sql`` 在 ``fix_sql`` 回环里会
    被多次调用，而 ``warnings`` 的 reducer 是 ``operator.add``（只累加不去重），
    同一句口径提示会重复出现两三遍。
    """
    if not cfg.metric_rules.check_caliber:
        return []
    recalled = state.get("recalled_metrics") or []
    if not recalled:
        return []

    try:
        rows = await mysql.fetch_meta_metrics()
    except Exception as exc:  # 口径校验是增强项，不能因为它让查询失败
        logger.warning("口径校验跳过（元数据读取失败） | error={}", exc)
        return []

    rules = build_metric_rules(recalled, rows)
    if not rules:
        return []

    checks = check_sql_caliber(sql, rules)
    messages = caliber_messages(checks)
    if not messages:
        return []

    conflicts = sum(1 for check in checks if check.state == "conflict")
    logger.info(
        "口径校验提示 | conflicts={} unverified={} messages={}",
        conflicts,
        sum(1 for check in checks if check.state == "unverified"),
        messages,
    )

    existing = set(state.get("warnings") or [])
    return [message for message in messages if message not in existing]
