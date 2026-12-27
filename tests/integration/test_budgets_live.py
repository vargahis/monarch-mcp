"""Live e2e tests for set_budget_amount.

Amounts are only ever changed on a throwaway ``MCP-Test-`` category, never on a
real budget.
"""
# pylint: disable=missing-function-docstring,redefined-outer-name

import pytest

pytestmark = pytest.mark.integration

_MONTH = "2026-01-01"
_OK = {"total": 1, "succeeded": 1, "failed": 0}


async def _get_budgets(client, call_json):
    return await call_json(
        client, "get_budgets", {"start_date": _MONTH, "end_date": "2026-01-31"}
    )


async def _planned_amount(client, call_json, category_id):
    budgets = await _get_budgets(client, call_json)
    for entry in budgets["budgetData"]["monthlyAmountsByCategory"]:
        if entry["category"]["id"] == category_id:
            return entry["monthlyAmounts"][0]["plannedCashFlowAmount"]
    return None


@pytest.fixture
async def budget_category_id(live_write_client, call_json, extract_id):
    """Create a throwaway expense category; delete it on teardown."""
    groups = (await _get_budgets(live_write_client, call_json))["categoryGroups"]
    group_id = next(g["id"] for g in groups if g["type"] == "expense")
    created = await call_json(
        live_write_client, "create_transaction_category",
        {"group_id": group_id, "name": "MCP-Test-Budget"},
    )
    new_id = extract_id(created)
    assert new_id, f"could not create a category for budget tests: {created}"
    try:
        yield new_id
    finally:
        await live_write_client.call_tool(
            "delete_transaction_category", {"category_id": new_id}
        )


async def test_set_then_clear_budget(live_write_client, call_json, budget_category_id):
    for amount in (12.0, 0):
        result = await call_json(
            live_write_client, "set_budget_amount",
            {
                "budgets": [{"category_id": budget_category_id, "amount": amount}],
                "start_date": _MONTH,
            },
        )
        assert result == _OK
        planned = await _planned_amount(live_write_client, call_json, budget_category_id)
        assert (planned or 0) == amount


async def test_group_budget_rejected_when_group_budgeting_is_off(live_write_client, call_json):
    groups = (await _get_budgets(live_write_client, call_json))["categoryGroups"]
    group_id = next(
        (g["id"] for g in groups if g["groupLevelBudgetingEnabled"] is False), None
    )
    if group_id is None:
        pytest.skip("every category group has group-level budgeting turned on")

    # Amount 0, so nothing visible changes even if the rejection ever stops working.
    result = await call_json(
        live_write_client, "set_budget_amount",
        {"budgets": [{"category_group_id": group_id, "amount": 0}], "start_date": _MONTH},
    )
    assert result["failed"] == 1, result
    assert "group-level budgeting" in result["failures"][0]["error"]
