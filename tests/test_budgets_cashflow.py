"""Phase 4: Budget and cashflow tool tests (14 tests)."""
# pylint: disable=missing-function-docstring

import json


# A structurally realistic ``GetJointPlanningData`` payload (field names and
# nesting confirmed against a live account) — not the raw shape's full
# breadth (``monthlyAmountsByCategoryGroup``, ``monthlyAmountsForFlexExpense``,
# ``goalsV2`` are omitted; ``normalize_budgets`` tolerates their absence via
# ``.get(...) or []``), but everything ``normalize_budgets`` reads is real:
# category amounts only carry a bare id, names live in the separate
# ``categoryGroups`` list, and every node repeats ``__typename``.
SAMPLE_BUDGET_RAW = {
    "budgetData": {
        "monthlyAmountsByCategory": [
            {
                "category": {"id": "cat-groceries", "__typename": "Category"},
                "monthlyAmounts": [{
                    "month": "2025-01-01",
                    "plannedCashFlowAmount": 500.0,
                    "plannedSetAsideAmount": 0.0,
                    "actualAmount": 620.0,
                    "remainingAmount": -120.0,
                    "previousMonthRolloverAmount": None,
                    "rolloverType": None,
                    "__typename": "BudgetMonthlyAmounts",
                }],
            },
            {
                "category": {"id": "cat-rent", "__typename": "Category"},
                "monthlyAmounts": [{
                    "month": "2025-01-01",
                    "plannedCashFlowAmount": 2000.0,
                    "plannedSetAsideAmount": 0.0,
                    "actualAmount": 2000.0,
                    "remainingAmount": 0.0,
                    "previousMonthRolloverAmount": 15.0,
                    "rolloverType": "monthly",
                    "__typename": "BudgetMonthlyAmounts",
                }],
            },
        ],
        "totalsByMonth": [{
            "month": "2025-01-01",
            "totalIncome": {
                "plannedAmount": 5000.0, "actualAmount": 5100.0,
                "remainingAmount": 100.0, "previousMonthRolloverAmount": 0.0,
                "__typename": "BudgetTotals",
            },
            "totalExpenses": {
                "plannedAmount": 2500.0, "actualAmount": 2620.0,
                "remainingAmount": -120.0, "previousMonthRolloverAmount": 0.0,
                "__typename": "BudgetTotals",
            },
            "__typename": "BudgetTotals",
        }],
        "__typename": "BudgetData",
    },
    "categoryGroups": [
        {
            "id": "grp-food", "name": "Food & Dining", "order": 0,
            "groupLevelBudgetingEnabled": False, "budgetVariability": None,
            "rolloverPeriod": None,
            "categories": [{
                "id": "cat-groceries", "name": "Groceries", "order": 0,
                "budgetVariability": "flexible", "rolloverPeriod": None,
                "__typename": "Category",
            }],
            "type": "expense", "__typename": "CategoryGroup",
        },
        {
            "id": "grp-housing", "name": "Housing", "order": 1,
            "groupLevelBudgetingEnabled": False, "budgetVariability": None,
            "rolloverPeriod": None,
            "categories": [{
                "id": "cat-rent", "name": "Rent", "order": 0,
                "budgetVariability": "fixed", "rolloverPeriod": None,
                "__typename": "Category",
            }],
            "type": "expense", "__typename": "CategoryGroup",
        },
    ],
    "goalsV2": [],
    "budgetSystem": "groups_and_categories",
}

SAMPLE_CASHFLOW = {
    "summary": [{"summary": {"sumIncome": 6000, "sumExpense": -4000, "savings": 2000}}]
}


# ===================================================================
# get_budgets (8 tests)
# ===================================================================


async def test_budgets_both_dates(mcp_client, mock_monarch_client):
    mock_monarch_client.get_budgets.return_value = SAMPLE_BUDGET_RAW

    result = await mcp_client.call_tool(
        "get_budgets", {"start_date": "2025-01-01", "end_date": "2025-01-31"}
    )

    assert result.structured_content["error"] is None
    months = result.structured_content["months"]
    assert len(months) == 1
    month = months[0]
    assert month["month"] == "2025-01-01"
    assert month["income_planned"] == 5000.0
    assert month["expenses_actual"] == 2620.0

    by_name = {c["name"]: c for c in month["categories"]}
    assert by_name["Groceries"] == {
        "id": "cat-groceries", "name": "Groceries", "group": "Food & Dining",
        "budgeted": 500.0, "spent": 620.0, "remaining": -120.0, "rollover": None,
    }
    assert by_name["Rent"]["group"] == "Housing"
    assert by_name["Rent"]["rollover"] == 15.0

    # output_schema=None means fastmcp has no schema to reconstruct .data
    # against, so it stays a plain dict — same content as structured_content.
    assert result.data == result.structured_content

    mock_monarch_client.get_budgets.assert_called_once_with(
        use_v2_goals=True, start_date="2025-01-01", end_date="2025-01-31"
    )


async def test_budgets_no_dates(mcp_client, mock_monarch_client):
    mock_monarch_client.get_budgets.return_value = SAMPLE_BUDGET_RAW

    result = await mcp_client.call_tool("get_budgets")

    assert len(result.structured_content["months"]) == 1
    mock_monarch_client.get_budgets.assert_called_once_with(use_v2_goals=True)


async def test_budgets_only_start(mcp_client):
    result = await mcp_client.call_tool("get_budgets", {"start_date": "2025-01-01"})

    assert result.structured_content["months"] == []
    assert "both" in result.structured_content["error"].lower()


async def test_budgets_only_end(mcp_client):
    result = await mcp_client.call_tool("get_budgets", {"end_date": "2025-01-31"})

    assert result.structured_content["months"] == []
    assert "both" in result.structured_content["error"].lower()


async def test_budgets_invalid_format(mcp_client, mock_monarch_client):
    mock_monarch_client.get_budgets.side_effect = Exception("Invalid date")

    result = await mcp_client.call_tool(
        "get_budgets", {"start_date": "bad", "end_date": "bad"}
    )

    # Decorator-level failure: a bare error string, not a BudgetResult — the
    # documented seam (output_schema=None means this doesn't crash, but it
    # also means no structured_content for this one failure path).
    assert result.structured_content is None
    assert "Error" in result.content[0].text
    assert "Invalid date" in result.content[0].text


async def test_budgets_future_dates(mcp_client, mock_monarch_client):
    mock_monarch_client.get_budgets.return_value = {"budgetData": None}

    result = await mcp_client.call_tool(
        "get_budgets", {"start_date": "2099-01-01", "end_date": "2099-12-31"}
    )

    assert result.structured_content == {"months": [], "error": None}


async def test_budgets_v2_goals_default(mcp_client, mock_monarch_client):
    mock_monarch_client.get_budgets.return_value = SAMPLE_BUDGET_RAW

    await mcp_client.call_tool("get_budgets")

    mock_monarch_client.get_budgets.assert_called_once_with(use_v2_goals=True)


async def test_budgets_v2_goals_disabled(mcp_client, mock_monarch_client):
    mock_monarch_client.get_budgets.return_value = SAMPLE_BUDGET_RAW

    await mcp_client.call_tool("get_budgets", {"use_v2_goals": False})

    mock_monarch_client.get_budgets.assert_called_once_with(use_v2_goals=False)


# ===================================================================
# MCP Apps widget wiring (2 tests)
# ===================================================================


async def test_get_budgets_declares_ui_resource(mcp_client):
    tools = await mcp_client.list_tools()
    tool = next(t for t in tools if t.name == "get_budgets")

    assert tool.meta["ui"]["resourceUri"] == "ui://monarch/budget.html"


async def test_budget_widget_resource_registered(mcp_client):
    resources = await mcp_client.list_resources()
    resource = next(r for r in resources if str(r.uri) == "ui://monarch/budget.html")
    assert resource.mimeType == "text/html;profile=mcp-app"

    contents = await mcp_client.read_resource("ui://monarch/budget.html")
    assert "<html" in contents[0].text
    assert contents[0].mimeType == "text/html;profile=mcp-app"


# ===================================================================
# get_cashflow (6 tests)
# ===================================================================


async def test_cashflow_both_dates(mcp_client, mock_monarch_client):
    mock_monarch_client.get_cashflow.return_value = SAMPLE_CASHFLOW

    result = json.loads(
        (await mcp_client.call_tool(
            "get_cashflow", {"start_date": "2025-01-01", "end_date": "2025-01-31"}
        )).content[0].text
    )

    assert "summary" in result
    mock_monarch_client.get_cashflow.assert_called_once_with(
        start_date="2025-01-01", end_date="2025-01-31"
    )


async def test_cashflow_no_dates(mcp_client, mock_monarch_client):
    mock_monarch_client.get_cashflow.return_value = SAMPLE_CASHFLOW

    result = json.loads((await mcp_client.call_tool("get_cashflow")).content[0].text)

    assert "summary" in result
    mock_monarch_client.get_cashflow.assert_called_once_with()


async def test_cashflow_only_start(mcp_client):
    result = json.loads(
        (await mcp_client.call_tool("get_cashflow", {"start_date": "2025-01-01"})).content[0].text
    )
    assert "error" in result


async def test_cashflow_only_end(mcp_client):
    result = json.loads(
        (await mcp_client.call_tool("get_cashflow", {"end_date": "2025-01-31"})).content[0].text
    )
    assert "error" in result


async def test_cashflow_invalid_format(mcp_client, mock_monarch_client):
    mock_monarch_client.get_cashflow.side_effect = Exception("Invalid date")

    result = (await mcp_client.call_tool(
        "get_cashflow", {"start_date": "bad", "end_date": "bad"}
    )).content[0].text

    assert "Error" in result
    assert "Invalid date" in result


async def test_cashflow_future_dates(mcp_client, mock_monarch_client):
    mock_monarch_client.get_cashflow.return_value = {"summary": []}

    result = json.loads(
        (await mcp_client.call_tool(
            "get_cashflow", {"start_date": "2099-01-01", "end_date": "2099-12-31"}
        )).content[0].text
    )

    assert result["summary"] == []
