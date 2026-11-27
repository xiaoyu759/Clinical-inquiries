"""口径校验：把 ``meta_metric`` 的口径定义变成可判定的检查。

设计原则（按重要性排序）：

1. **只告警，不阻断**。判定结果由调用方（``validate_sql``）累加进 ``warnings``，
   **永不**返回 ``sql_valid=False``——误判一次就要白跑一轮 ``fix_sql``（多花一次
   LLM 调用），还可能把原本正确的 SQL 改坏。宁可不报，不可错杀。
2. **不猜语义**。``COUNT(DISTINCT CASE WHEN ... END)`` 与 ``COUNT(DISTINCT visit_id)``
   是否等价，字面无法判定，一律归入 ``unverified``，不冒充 ``conflict``。
3. **没用到就不说话**。召回会给回 5-6 个指标，一次 SQL 通常只用 1-2 个；
   没出现在 SQL 里的指标必须静默，否则正常查询会挂满无关告警。
4. **优先按别名对齐**。``count(*) AS 门诊量`` 里那个聚合**就是**「门诊量」的取值，
   这比「全局找同名列」精确得多，也是唯一能抓住 ``SUM(total_fee) AS 门诊量``
   这类错误的信号。

判定三态：

=================  ==========================================================
``ok``             三元组（函数 / 列 / DISTINCT）与登记口径一致，且过滤谓词满足
``conflict``       明确矛盾：别名对齐后发现聚合不同，或出现了口径禁止的过滤
``unverified``     无法确认：必需过滤缺失，或写法差异（CASE、算术组合）无法判定
=================  ==========================================================
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:  # 只用于类型；运行时不 import，避免 nodes 与 state 的循环引用
    from app.agent.state import RecalledMetric

__all__ = [
    "Aggregate",
    "CaliberCheck",
    "MetricRule",
    "build_metric_rules",
    "caliber_messages",
    "check_sql_caliber",
    "extract_aggregates",
]

#: 认得的聚合函数。刻意不做扩展：不认识的写法一律 ``unverified``，而不是当成没有。
_AGG_RE = re.compile(r"\b(count|sum|avg|max|min)\s*\(", re.I)
_IDENT_RE = re.compile(r"[a-z_][a-z0-9_]*")
_FILTER_SPLIT_RE = re.compile(r"[;；,，]")
_SELECT_RE = re.compile(r"\bselect\b(.*?)\bfrom\b", re.S)

#: 无法静态判定的信号：出现这些词就说明表达式里含分支或算术组合
_UNDECIDABLE = ("case", " when ", " then ", "nullif", "ifnull", "coalesce", "+", "-", "/", "*")

CaliberState = Literal["ok", "conflict", "unverified"]


@dataclass(frozen=True, slots=True)
class Aggregate:
    """一个聚合调用：``函数(列)``，是否 DISTINCT 单独记。"""

    func: str
    column: str  # 小写列名；``*`` 表示 COUNT(*)；空串表示无法判定
    distinct: bool
    raw: str = ""


@dataclass(frozen=True, slots=True)
class MetricRule:
    """参与校验的口径规则。来自 MySQL 的 ``meta_metric``（实时，不用向量库快照）。"""

    name: str
    expression: str = ""
    caliber: str = ""
    required_filters: str = ""
    forbidden_filters: str = ""


@dataclass(frozen=True, slots=True)
class CaliberCheck:
    """单个指标的判定结果。``message`` 已是给业务人员看的人话。"""

    metric: str
    state: CaliberState
    message: str = ""


def _normalize(sql: str) -> str:
    """去反引号、转小写、压缩空白。保留结构，供正则扫描。"""
    text = (sql or "").replace("`", "").lower()
    return re.sub(r"\s+", " ", text).strip()


def _squash(sql: str) -> str:
    """去掉全部空白，供谓词子串匹配（``is_refunded = 0`` 与 ``is_refunded=0`` 视为同一件事）。"""
    return re.sub(r"\s+", "", (sql or "").replace("`", "").lower())


def _match_paren(text: str, open_index: int) -> int | None:
    """从 ``(`` 的位置开始找配对的 ``)``，处理嵌套（``SUM(a)/NULLIF(SUM(b),0)``）。"""
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def _last_identifier(inner: str) -> str:
    """取表达式里最后一个标识符作为「被聚合的列」。

    ``v.visit_id`` / ``hospital_dw.dwd_outpatient_visit.visit_id`` 都归一到 ``visit_id``，
    这样别名、库名前缀写不写都不影响判定。
    """
    stripped = inner.strip()
    if stripped == "*":
        return "*"
    lowered = f" {stripped.lower()} "
    if any(token in lowered for token in _UNDECIDABLE):
        return ""  # 分支/算术组合：不猜
    identifiers = _IDENT_RE.findall(stripped.lower())
    return identifiers[-1] if identifiers else ""


def extract_aggregates(sql: str) -> list[Aggregate]:
    """从 SQL 里提取全部聚合调用（含嵌套的）。"""
    text = _normalize(sql)
    found: list[Aggregate] = []
    for match in _AGG_RE.finditer(text):
        func = match.group(1).lower()
        open_index = match.end() - 1
        close_index = _match_paren(text, open_index)
        if close_index is None:
            continue
        inner = text[open_index + 1 : close_index].strip()
        distinct = False
        if inner.startswith("distinct"):
            distinct = True
            inner = inner[len("distinct") :].strip()
        found.append(
            Aggregate(
                func=func,
                column=_last_identifier(inner),
                distinct=distinct,
                raw=text[match.start() : close_index + 1],
            )
        )
    return found


def _split_top_level(body: str) -> list[str]:
    """按顶层逗号切 select 列表（``NULLIF(x, 0)`` 里的逗号不能切）。"""
    items: list[str] = []
    depth = 0
    current: list[str] = []
    for char in body:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            items.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return [item for item in items if item]


def _select_items(normalized: str) -> list[str]:
    """取外层 select 的投影项（子查询会被 ``from`` 截断，属已知边界）。"""
    match = _SELECT_RE.search(normalized)
    body = match.group(1) if match else normalized
    body = re.sub(r"^\s*distinct\b", "", body)
    return _split_top_level(body)


def _aggregate_for_alias(normalized: str, name: str) -> Aggregate | None:
    """找 ``... AS <指标名>`` 那一项里的聚合，这是最可靠的归属信号。"""
    if not name:
        return None
    pattern = re.compile(rf"(?:\bas\s+)?{re.escape(name.lower())}\s*$")
    for item in _select_items(normalized):
        if not pattern.search(item):
            continue
        aggregates = extract_aggregates(item)
        if aggregates:
            return aggregates[-1]
    return None


def _parse_expression(expression: str) -> Aggregate | None:
    """解析指标登记的表达式，取第一个聚合作为「主聚合」。"""
    for aggregate in extract_aggregates(expression or ""):
        if aggregate.column:
            return aggregate
    return None


def _parse_filters(value: str | None) -> list[str]:
    """把 ``is_refunded=0;los_days>0`` 拆成归一化谓词列表。"""
    if not value:
        return []
    return [
        re.sub(r"\s+", "", item).lower()
        for item in _FILTER_SPLIT_RE.split(str(value))
        if item and item.strip()
    ]


def _appears(squashed_sql: str, predicate: str) -> bool:
    """谓词是否真的出现在 SQL 里。

    ``NOT is_refunded=0`` 从字面上包含 ``is_refunded=0``，但语义相反；
    因此命中位置前 3 个字符是 ``not`` 的，一律不算命中。
    """
    if not predicate:
        return False
    start = 0
    while True:
        index = squashed_sql.find(predicate, start)
        if index < 0:
            return False
        if not squashed_sql[max(0, index - 3) : index].endswith("not"):
            return True
        start = index + 1


def _caliber_text(caliber: str | None) -> str:
    return (caliber or "").strip() or "未登记"


def conflict_message(metric: str, caliber: str | None) -> str:
    return (
        f"「{metric}」的计算方式与登记口径不一致"
        f"（口径：{_caliber_text(caliber)}），结果可能不准确，请核对后使用。"
    )


def unverified_message(metric: str, caliber: str | None) -> str:
    return (
        f"「{metric}」的计算方式未能与登记口径自动核对"
        f"（口径：{_caliber_text(caliber)}），请确认结果是否符合预期。"
    )


def build_metric_rules(
    recalled: list[RecalledMetric] | list[Any] | None,
    rows: list[dict[str, Any]] | None,
) -> list[MetricRule]:
    """把「召回到的指标」与「MySQL 里的实时口径」合成校验规则。

    以召回结果为准决定**校验哪些指标**（用户问的就是这些），
    以 MySQL 为准决定**口径是什么**（``required_filters`` 只存在于库里，向量库 payload 没有）。
    """
    by_name = {
        str(row.get("metric_name") or "").strip(): row
        for row in (rows or [])
        if str(row.get("metric_name") or "").strip()
    }
    rules: list[MetricRule] = []
    seen: set[str] = set()
    for metric in recalled or []:
        name = str(getattr(metric, "name", "") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        row = by_name.get(name, {})
        rules.append(
            MetricRule(
                name=name,
                expression=str(
                    row.get("expression") or getattr(metric, "expression", "") or ""
                ),
                caliber=str(row.get("caliber") or getattr(metric, "caliber", "") or ""),
                required_filters=str(row.get("required_filters") or ""),
                forbidden_filters=str(row.get("forbidden_filters") or ""),
            )
        )
    return rules


def check_sql_caliber(
    sql: str,
    metrics: list[MetricRule] | list[Any],
) -> list[CaliberCheck]:
    """逐个指标判定本次 SQL 是否守住口径。

    不需要知道库名：列名已按「最后一个标识符」归一，
    ``db.table.col`` / ``alias.col`` / ``col`` 三种写法都会落到同一个列名上。
    """
    normalized = _normalize(sql)
    if not normalized:
        return []
    squashed = _squash(sql)
    aggregates = extract_aggregates(sql)

    results: list[CaliberCheck] = []
    for metric in metrics or []:
        name = str(getattr(metric, "name", "") or "").strip()
        if not name:
            continue

        expected = _parse_expression(str(getattr(metric, "expression", "") or ""))
        required = _parse_filters(getattr(metric, "required_filters", ""))
        forbidden = _parse_filters(getattr(metric, "forbidden_filters", ""))
        caliber = getattr(metric, "caliber", "")

        if expected is None and not required and not forbidden:
            continue  # 没有任何可校验的信息，静默

        # 「这个指标有没有被这次查询用到」：列出现，或 SQL 里写了指标名做别名。
        # 不看这个就会给没参与查询的指标全部报一遍，噪音压不住。
        used = name in normalized
        if expected and expected.column and expected.column != "*":
            used = used or expected.column in normalized
        if not used:
            continue

        hit = next((item for item in forbidden if _appears(squashed, item)), None)
        if hit:
            results.append(CaliberCheck(name, "conflict", conflict_message(name, caliber)))
            continue

        missing = [item for item in required if not _appears(squashed, item)]
        if missing:
            results.append(CaliberCheck(name, "unverified", unverified_message(name, caliber)))
            continue

        if expected is None:
            results.append(CaliberCheck(name, "ok"))
            continue

        # 1) 别名对齐：最可靠，能把「这个聚合就是该指标」的归属钉死
        aliased = _aggregate_for_alias(normalized, name)
        if aliased is not None:
            if not aliased.column:
                # CASE / 算术组合：形状认得，语义判不了，不冒充冲突
                results.append(
                    CaliberCheck(name, "unverified", unverified_message(name, caliber))
                )
            elif (
                aliased.func == expected.func
                and aliased.column == expected.column
                and aliased.distinct == expected.distinct
            ):
                results.append(CaliberCheck(name, "ok"))
            else:
                results.append(
                    CaliberCheck(name, "conflict", conflict_message(name, caliber))
                )
            continue

        # 2) 没有别名时退回全局比对（别名可能被模型写成英文或省略）
        matched = any(
            item.func == expected.func
            and item.column == expected.column
            and item.distinct == expected.distinct
            for item in aggregates
        )
        if matched:
            results.append(CaliberCheck(name, "ok"))
            continue

        same_column = any(
            item.column == expected.column
            or (expected.func == "count" and item.column == "*")
            for item in aggregates
        )
        if same_column:
            results.append(CaliberCheck(name, "conflict", conflict_message(name, caliber)))
        else:
            # 列出现了但没被聚合（可能只做了过滤），写法差异无法判定
            results.append(CaliberCheck(name, "unverified", unverified_message(name, caliber)))

    return results


def caliber_messages(checks: list[CaliberCheck]) -> list[str]:
    """只取需要提示的文案，按出现顺序去重。``ok`` 不产出任何东西。"""
    messages: list[str] = []
    for check in checks:
        if check.state == "ok" or not check.message:
            continue
        if check.message not in messages:
            messages.append(check.message)
    return messages
