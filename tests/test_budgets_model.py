"""Tests for the ``budgets`` module's Pydantic models and normalizer."""
# pylint: disable=missing-function-docstring

from monarch_mcp.budgets import BudgetResult, normalize_budgets


def _amount(month, planned=0.0, actual=0.0, remaining=0.0, rollover=None):
    return {
        "month": month,
        "plannedCashFlowAmount": planned,
        "plannedSetAsideAmount": 0.0,
        "actualAmount": actual,
        "remainingAmount": remaining,
        "previousMonthRolloverAmount": rollover,
        "rolloverType": "monthly" if rollover else None,
        "__typename": "BudgetMonthlyAmounts",
    }


def _totals(month, income_planned=0.0, income_actual=0.0,
            expenses_planned=0.0, expenses_actual=0.0):
    return {
        "month": month,
        "totalIncome": {
            "plannedAmount": income_planned, "actualAmount": income_actual,
            "remainingAmount": income_actual - income_planned,
            "previousMonthRolloverAmount": 0.0, "__typename": "BudgetTotals",
        },
        "totalExpenses": {
            "plannedAmount": expenses_planned, "actualAmount": expenses_actual,
            "remainingAmount": expenses_planned - expenses_actual,
            "previousMonthRolloverAmount": 0.0, "__typename": "BudgetTotals",
        },
        "__typename": "BudgetTotals",
    }


# ── Normal case ─────────────────────────────────────────────────────────


def test_normalize_joins_names_and_flattens_totals():
    raw = {
        "budgetData": {
            "monthlyAmountsByCategory": [
                {
                    "category": {"id": "cat-1", "__typename": "Category"},
                    "monthlyAmounts": [_amount("2025-01-01", 500.0, 620.0, -120.0)],
                },
            ],
            "totalsByMonth": [_totals("2025-01-01", 5000.0, 5100.0, 500.0, 620.0)],
        },
        "categoryGroups": [
            {
                "id": "grp-1", "name": "Food & Dining",
                "categories": [{"id": "cat-1", "name": "Groceries"}],
            },
        ],
    }

    result = normalize_budgets(raw)

    assert isinstance(result, BudgetResult)
    assert result.error is None
    assert len(result.months) == 1
    month = result.months[0]
    assert month.month == "2025-01-01"
    assert month.income_planned == 5000.0
    assert month.expenses_actual == 620.0

    category = month.categories[0]
    assert category.id == "cat-1"
    assert category.name == "Groceries"
    assert category.group == "Food & Dining"
    assert category.budgeted == 500.0
    assert category.spent == 620.0
    assert category.remaining == -120.0
    assert category.rollover is None


# ── Edge cases ──────────────────────────────────────────────────────────


def test_normalize_handles_category_missing_from_groups():
    """A category id with no entry in ``categoryGroups`` never crashes."""
    raw = {
        "budgetData": {
            "monthlyAmountsByCategory": [
                {
                    "category": {"id": "cat-orphan"},
                    "monthlyAmounts": [_amount("2025-01-01", 100.0, 50.0, 50.0)],
                },
            ],
            "totalsByMonth": [],
        },
        "categoryGroups": [],
    }

    result = normalize_budgets(raw)

    category = result.months[0].categories[0]
    assert category.id == "cat-orphan"
    assert category.name == "Unknown category"
    assert category.group == "Uncategorized"


def test_normalize_preserves_non_null_rollover():
    raw = {
        "budgetData": {
            "monthlyAmountsByCategory": [
                {
                    "category": {"id": "cat-1"},
                    "monthlyAmounts": [_amount("2025-01-01", 2000.0, 2000.0, 0.0, rollover=15.0)],
                },
            ],
            "totalsByMonth": [],
        },
        "categoryGroups": [
            {"id": "grp-1", "name": "Housing", "categories": [{"id": "cat-1", "name": "Rent"}]},
        ],
    }

    result = normalize_budgets(raw)

    assert result.months[0].categories[0].rollover == 15.0


def test_normalize_empty_budget_data_returns_no_months():
    assert normalize_budgets({"budgetData": None}) == BudgetResult(months=[])
    assert normalize_budgets({}) == BudgetResult(months=[])


def test_normalize_multiple_months_sorted_chronologically():
    raw = {
        "budgetData": {
            "monthlyAmountsByCategory": [
                {
                    "category": {"id": "cat-1"},
                    "monthlyAmounts": [
                        _amount("2025-02-01", 100.0, 90.0, 10.0),
                        _amount("2025-01-01", 100.0, 80.0, 20.0),
                    ],
                },
            ],
            "totalsByMonth": [_totals("2025-01-01"), _totals("2025-02-01")],
        },
        "categoryGroups": [
            {"id": "grp-1", "name": "Misc", "categories": [{"id": "cat-1", "name": "Other"}]},
        ],
    }

    result = normalize_budgets(raw)

    assert [m.month for m in result.months] == ["2025-01-01", "2025-02-01"]


def test_normalize_missing_totals_by_month_defaults_to_zero():
    raw = {
        "budgetData": {
            "monthlyAmountsByCategory": [
                {
                    "category": {"id": "cat-1"},
                    "monthlyAmounts": [_amount("2025-01-01", 50.0, 50.0, 0.0)],
                },
            ],
            "totalsByMonth": [],
        },
        "categoryGroups": [
            {"id": "grp-1", "name": "Misc", "categories": [{"id": "cat-1", "name": "Other"}]},
        ],
    }

    result = normalize_budgets(raw)

    month = result.months[0]
    assert month.income_planned == 0.0
    assert month.expenses_actual == 0.0
