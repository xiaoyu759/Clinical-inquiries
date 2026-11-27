"""审计表 DDL 与 ORM 的一致性测试。

和 ``test_meta_schema.py`` 同样的思路，只是对象换成 ``03_query_log.sql``：
DDL 给容器初始化用，ORM 给应用写入用，两边列顺序一旦错位，
写入时会报「Unknown column」或者静默写错列——这类错误在生产上极难定位。
"""

from __future__ import annotations

import re
from pathlib import Path

from app.models.audit import QueryLog

DDL_PATH = Path(__file__).resolve().parents[2] / "docker" / "mysql" / "init" / "03_query_log.sql"

_CREATE_RE = re.compile(
    r"CREATE TABLE IF NOT EXISTS `(?P<name>\w+)` \((?P<body>.*?)\n\) ENGINE", re.S
)
#: 只匹配「行首 + 反引号列名」，PRIMARY/UNIQUE/KEY 行不会被误认为列
_COLUMN_RE = re.compile(r"^\s+`(?P<name>\w+)`\s+[A-Za-z]", re.M)


def _ddl_columns() -> list[str]:
    text = DDL_PATH.read_text(encoding="utf-8")
    match = _CREATE_RE.search(text)
    assert match, f"未在 {DDL_PATH.name} 中找到 query_log 的建表语句"
    assert match.group("name") == QueryLog.__tablename__
    return [item.group("name") for item in _COLUMN_RE.finditer(match.group("body"))]


def test_ddl_file_exists() -> None:
    assert DDL_PATH.is_file(), f"缺少审计表 DDL：{DDL_PATH}"


def test_ddl_columns_match_orm() -> None:
    ddl_columns = _ddl_columns()
    orm_columns = [column.name for column in QueryLog.__table__.columns]
    assert ddl_columns == orm_columns, (
        "query_log 的 DDL 列与 ORM 不一致：\n"
        f"  DDL: {ddl_columns}\n  ORM: {orm_columns}"
    )


def test_ddl_has_expected_indexes() -> None:
    text = DDL_PATH.read_text(encoding="utf-8")
    assert "UNIQUE KEY `uq_query_log_request_id`" in text
    assert "KEY `ix_query_log_created_at`" in text
    assert "KEY `ix_query_log_status`" in text


def test_ddl_uses_utf8mb4_and_innodb() -> None:
    text = DDL_PATH.read_text(encoding="utf-8")
    assert "ENGINE = InnoDB" in text
    assert "utf8mb4" in text
