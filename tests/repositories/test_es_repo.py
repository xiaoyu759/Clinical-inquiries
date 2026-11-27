"""Elasticsearch 仓储测试：DSL 构造、命中映射、边界与异常转译。"""

from __future__ import annotations

from typing import Any

import pytest

from app.repositories import ElasticsearchRepository, RetrievalError, build_values_query
from tests.repositories.conftest import FakeElasticsearch

# --- DSL 构造（纯函数，可离线断言） -------------------------------------------


def test_query_adds_field_filter() -> None:
    body = build_values_query("dept_name", "心内科", 5)
    filters = body["query"]["bool"]["filter"]
    assert filters == [{"match": {"field": "dept_name"}}]
    assert body["size"] == 5
    assert body["_source"] == ["field", "value", "alias"]


def test_query_without_field_name_has_no_filter() -> None:
    body = build_values_query(None, "心内科", 5)
    assert "filter" not in body["query"]["bool"]


def test_chinese_keyword_uses_minimum_should_match_not_fuzzy() -> None:
    body = build_values_query("dept_name", "心内科", 5)
    should = body["query"]["bool"]["should"]

    assert not any("fuzziness" in clause.get("match", {}) for clause in should), (
        "中文开 fuzziness 会把整库召回"
    )
    assert should[-1]["match"]["value"]["minimum_should_match"] == "60%"


def test_ascii_keyword_uses_fuzziness() -> None:
    body = build_values_query("drug_name", "CT", 5)
    fuzzy = [clause for clause in body["query"]["bool"]["should"] if "match" in clause]
    assert fuzzy[0]["match"]["value"]["fuzziness"] == "AUTO"


def test_query_size_is_clamped() -> None:
    assert build_values_query(None, "x", 0)["size"] == 1
    assert build_values_query(None, "x", 10_000)["size"] == 100


def test_query_has_phrase_and_multi_match() -> None:
    body = build_values_query("dept_name", "心内科", 5)
    should = body["query"]["bool"]["should"]

    assert should[0]["match_phrase"]["value"]["query"] == "心内科"
    assert should[1]["multi_match"]["fields"] == ["value^3", "alias^2"]
    assert body["query"]["bool"]["minimum_should_match"] == 1


# --- 检索调用 ----------------------------------------------------------------


async def test_search_values_maps_hits(
    es_repo: tuple[ElasticsearchRepository, FakeElasticsearch],
) -> None:
    repo, fake = es_repo
    fake.hits = [
        {
            "_score": 6.2,
            "_source": {"field": "dept_name", "value": "心血管内科", "alias": "心内科"},
        }
    ]

    values = await repo.search_values("dept_name", "心内科", 5)

    assert values[0].field == "dept_name"
    assert values[0].value == "心血管内科"
    assert values[0].alias == "心内科"
    assert values[0].score == pytest.approx(6.2)

    call = fake.calls[0]
    assert call["index"] == repo.index
    assert call["size"] == 5
    assert call["source"] == ["field", "value", "alias"]
    assert call["query"]["bool"]["filter"] == [{"match": {"field": "dept_name"}}]


async def test_search_values_skips_hits_without_value(
    es_repo: tuple[ElasticsearchRepository, FakeElasticsearch],
) -> None:
    repo, fake = es_repo
    fake.hits = [{"_score": 1.0, "_source": {"field": "dept_name"}}, {"_score": 2.0, "_source": {}}]

    assert await repo.search_values("dept_name", "心内科", 5) == []


async def test_search_values_falls_back_to_requested_field(
    es_repo: tuple[ElasticsearchRepository, FakeElasticsearch],
) -> None:
    repo, fake = es_repo
    fake.hits = [{"_score": 1.0, "_source": {"value": "心内科"}}]

    values = await repo.search_values("dept_name", "心内科", 5)

    assert values[0].field == "dept_name"


async def test_blank_keyword_returns_empty_without_query(
    es_repo: tuple[ElasticsearchRepository, FakeElasticsearch],
) -> None:
    repo, fake = es_repo
    assert await repo.search_values("dept_name", "   ", 5) == []
    assert fake.calls == []


async def test_backend_failure_becomes_retrieval_error(meta: Any) -> None:
    class Broken:
        async def search(self, **kwargs: Any) -> None:
            raise ConnectionError("connection refused")

    repo = ElasticsearchRepository(Broken(), meta=meta)  # type: ignore[arg-type]

    with pytest.raises(RetrievalError) as exc:
        await repo.search_values("dept_name", "心内科", 5)
    assert "connection refused" in str(exc.value)
    assert isinstance(exc.value.__cause__, ConnectionError)
