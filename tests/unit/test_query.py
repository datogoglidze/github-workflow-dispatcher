from __future__ import annotations

from starlette.datastructures import QueryParams

from app.infra.fastapi.query import parse_query_filters


def test_parse_query_filters_ignores_sort_by_param() -> None:
    parsed = parse_query_filters(QueryParams("sort_by=abc&name[eq]=alpha"))
    assert parsed == {"name__eq": "alpha", "sort_by": None}


def test_parse_query_filters_preserves_sort_when_sort_by_present() -> None:
    parsed = parse_query_filters(QueryParams("sort=-name,full_name&sort_by=abc"))
    assert parsed == {"sort_by": ["-name", "full_name"]}
