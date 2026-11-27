"""元数据知识库配置加载器（meta_config.yaml）。

与 :mod:`app.conf.app_config` 的分工：
- app_config 描述基础设施连接与运行时参数；
- meta_config 描述领域知识：召回索引命名、权威元数据来源表、表白名单、口径规则。

本文件不涉及任何凭据，因此不做环境变量覆盖，纯 YAML 加载 + 校验 + 缓存。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF_DIR = REPO_ROOT / "conf"
DEFAULT_META_CONFIG_PATH = CONF_DIR / "meta_config.yaml"
ENV_META_CONFIG_FILE = "MEDQ_META_CONFIG_FILE"


class MetaInfo(BaseModel):
    version: str = "0.1.0"
    business_db: str = "<BUSINESS_DB>"
    description: str = ""


class QdrantCollections(BaseModel):
    fields: str = "meta_fields"
    metrics: str = "meta_metrics"


class ElasticsearchIndices(BaseModel):
    values: str = "meta_values"


class CollectionsConfig(BaseModel):
    qdrant: QdrantCollections = Field(default_factory=QdrantCollections)
    elasticsearch: ElasticsearchIndices = Field(default_factory=ElasticsearchIndices)


class SourceTables(BaseModel):
    """权威元数据所在的 MySQL 表，知识库构建脚本从这里读取。"""

    metric_table: str = "meta_metric"
    field_table: str = "meta_field"
    value_table: str = "meta_value"


class TableWhitelist(BaseModel):
    """允许进入 SQL 上下文的表。build_context 只从这里取表。

    ``tables`` 支持两种写法（YAML 里可以混用）：

    ```yaml
    tables:
      - dwd_outpatient_visit                 # 只有表名
      - name: dws_dept_monthly_ops           # 带中文注释，build_context 会写进【表信息】
        comment: 科室月度运营汇总
    ```

    对象写法会被展开成 ``tables`` + ``comments``，下游代码拿到的仍是字符串列表，
    因此新增注释能力不影响任何既有调用方。
    """

    tables: list[str] = Field(default_factory=list)
    comments: dict[str, str] = Field(default_factory=dict)
    exclude_prefixes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _flatten_table_entries(cls, data: Any) -> Any:
        """把 ``- {name, comment}`` 展开成 ``tables`` + ``comments``。"""
        if not isinstance(data, dict) or not isinstance(data.get("tables"), list):
            return data

        names: list[str] = []
        comments: dict[str, str] = {
            str(k): str(v) for k, v in dict(data.get("comments") or {}).items()
        }
        for entry in data["tables"]:
            if isinstance(entry, str):
                name, comment = entry.strip(), ""
            elif isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                comment = str(entry.get("comment") or "").strip()
            else:
                raise ValueError(
                    f"whitelist.tables 的元素只能是字符串或 {{name, comment}}，收到: {entry!r}"
                )
            if not name:
                continue
            names.append(name)
            if comment:
                comments[name] = comment
        return {**data, "tables": names, "comments": comments}

    @staticmethod
    def normalize_name(table: str) -> str:
        """统一成「不带库名、不带反引号、小写」的比较形式。"""
        return table.strip().split(".")[-1].strip("`").strip().lower()

    def allows(self, table: str) -> bool:
        """先看黑名单前缀，再看白名单（忽略库名前缀与大小写）。"""
        name = self.normalize_name(table)
        if not name:
            return False
        if any(name.startswith(p.lower()) for p in self.exclude_prefixes):
            return False
        return name in {self.normalize_name(t) for t in self.tables}

    def comment_of(self, table: str) -> str:
        """表注释，没配则返回空串。"""
        name = self.normalize_name(table)
        for key, value in self.comments.items():
            if self.normalize_name(key) == name:
                return value.strip()
        return ""

    def ordered_names(self) -> list[str]:
        """按配置顺序返回规范表名（用于让上下文里的【表信息】顺序稳定）。"""
        return [self.normalize_name(t) for t in self.tables if self.normalize_name(t)]


class MetricRules(BaseModel):
    require_caliber: bool = True
    #: 生成 SQL 后是否比对「登记口径」。只告警不阻断，线上出问题可一键关掉。
    check_caliber: bool = True
    default_time_field: str = "stat_date"
    supported_grains: list[Literal["day", "month", "quarter", "year"]] = Field(
        default_factory=lambda: ["day", "month", "quarter", "year"]
    )


class TimeConfig(BaseModel):
    timezone: str = "Asia/Shanghai"
    # 相对时间词 -> SQL 时间表达式，避免模型自行编造日期字面量
    relative_terms: dict[str, str] = Field(default_factory=dict)


class MetaConfig(BaseModel):
    meta: MetaInfo = Field(default_factory=MetaInfo)
    collections: CollectionsConfig = Field(default_factory=CollectionsConfig)
    source: SourceTables = Field(default_factory=SourceTables)
    whitelist: TableWhitelist = Field(default_factory=TableWhitelist)
    metric_rules: MetricRules = Field(default_factory=MetricRules)
    time: TimeConfig = Field(default_factory=TimeConfig)


def _resolve_path(path: Path | None) -> Path:
    if path is not None:
        return Path(path).expanduser()
    override = os.getenv(ENV_META_CONFIG_FILE)
    return Path(override).expanduser() if override else DEFAULT_META_CONFIG_PATH


@lru_cache(maxsize=4)
def _load(path: Path) -> MetaConfig:
    if not path.is_file():
        raise FileNotFoundError(f"元数据配置文件不存在: {path}")
    with path.open("r", encoding="utf-8") as fp:
        raw = yaml.safe_load(fp) or {}
    if not isinstance(raw, dict):
        raise TypeError(f"元数据配置根节点必须是 mapping: {path}")
    return MetaConfig.model_validate(raw)


def get_meta_config(path: Path | None = None) -> MetaConfig:
    """读取并校验元数据配置，按路径缓存。"""
    return _load(_resolve_path(path))


def reload_meta_config(path: Path | None = None) -> MetaConfig:
    _load.cache_clear()
    return get_meta_config(path)
