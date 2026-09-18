"""Live e2e tests for ``get_budgets`` — tool robustness against the real API.

There was previously no live coverage of this tool at all; the mocked unit
tests validate the normalizer against a realistic fixture, but only a real
account can confirm the fixture itself is accurate. Read-only throughout —
``get_budgets`` makes no mutations, so no cleanup is needed.
"""
# pylint: disable=missing-function-docstring,redefined-outer-name

import pytest

pytestmark = pytest.mark.integration


async def test_get_budgets_default_range_returns_real_shape(live_mcp_client, call_json):
    data = await call_json(live_mcp_client, "get_budgets")

    assert data["error"] is None
    assert isinstance(data["months"], list)
    assert data["months"], "expected at least one month in the default range"

    month = data["months"][0]
    expected_keys = {
        "month", "income_planned", "income_actual",
        "expenses_planned", "expenses_actual", "categories",
    }
    assert expected_keys <= month.keys()
    assert isinstance(month["categories"], list)

    for category in month["categories"]:
        assert category["id"]
        assert category["name"]
        assert category["group"]
        assert isinstance(category["budgeted"], (int, float))
        assert isinstance(category["spent"], (int, float))
        assert isinstance(category["remaining"], (int, float))


async def test_get_budgets_explicit_single_month_range(live_mcp_client, call_json):
    data = await call_json(
        live_mcp_client, "get_budgets",
        {"start_date": "2025-01-01", "end_date": "2025-01-31"},
    )

    assert data["error"] is None
    assert data["months"], "expected at least one month for an explicit January range"
    assert all(m["month"].startswith("2025-01") for m in data["months"])


async def test_get_budgets_mismatched_dates_is_graceful(live_mcp_client, call_json):
    data = await call_json(live_mcp_client, "get_budgets", {"start_date": "2025-01-01"})

    assert data["months"] == []
    assert "both" in (data["error"] or "").lower()


async def test_get_budgets_future_dates_no_crash(live_mcp_client, call_text, maybe_json):
    text = await call_text(
        live_mcp_client, "get_budgets",
        {"start_date": "2099-01-01", "end_date": "2099-12-31"},
    )

    assert "Traceback" not in text, text[:300]
    data = maybe_json(text)
    assert isinstance(data, dict) and isinstance(data.get("months"), list), text[:300]
