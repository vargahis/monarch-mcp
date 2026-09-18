# pylint: disable=too-few-public-methods
"""Typed response models and a normalizer for ``get_budgets``.

The raw ``GetJointPlanningData`` GraphQL query (driven by
``monarchmoneycommunity``'s ``get_budgets()``) returns a large, deeply
nested payload: per-category monthly amounts reference their category by
bare ``id`` only, names live in a *separate* top-level ``categoryGroups``
list, and every node repeats a ``__typename`` tag. On a real account this
routinely runs past 100KB for the tool's own default 3-month range.

What this module exposes for the MCP server:

* :class:`BudgetCategory`, :class:`MonthBudget`, :class:`BudgetResult` —
  the curated response shape. FastMCP derives the tool's structured
  output from these, so an MCP Apps widget (or any client) gets a typed,
  documented contract instead of Monarch's raw GraphQL shape.
* :func:`normalize_budgets` — joins the category/group names onto the
  per-category monthly amounts, flattens the per-month totals, and
  drops GraphQL noise (``__typename``), with **no loss of categories or
  months** — every category and every month present in the raw response
  is preserved.

Deliberately not modeled in this first pass (easy to add once a
consumer actually needs them): ``goalsV2``, ``rolloverType``,
``budgetVariability``, and the category-group-level and flex-expense
monthly amounts (``monthlyAmountsByCategoryGroup`` /
``monthlyAmountsForFlexExpense``) — the per-category amounts already
carry everything a category-level view needs.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel


# ── Response models ─────────────────────────────────────────────────────


class BudgetCategory(BaseModel):
    """One category's budgeted/spent amounts for a single month."""

    id: str
    name: str
    group: str
    budgeted: float
    spent: float
    remaining: float
    rollover: Optional[float] = None


class MonthBudget(BaseModel):
    """One month's category breakdown plus income/expense totals."""

    month: str  # YYYY-MM-01
    income_planned: float
    income_actual: float
    expenses_planned: float
    expenses_actual: float
    categories: List[BudgetCategory]


class BudgetResult(BaseModel):
    """The structured return shape of the ``get_budgets`` tool."""

    months: List[MonthBudget]
    error: Optional[str] = None


# ── Normalizer ───────────────────────────────────────────────────────────


def _category_lookup(
    category_groups: List[Dict[str, Any]]
) -> "tuple[Dict[str, str], Dict[str, str]]":
    """Build id -> name and id -> group-name maps from ``categoryGroups``."""
    category_name: Dict[str, str] = {}
    category_group: Dict[str, str] = {}
    for group in category_groups or []:
        group_name = group.get("name") or "Uncategorized"
        for category in group.get("categories") or []:
            category_id = category.get("id")
            if not category_id:
                continue
            category_name[category_id] = category.get("name") or "Unnamed category"
            category_group[category_id] = group_name
    return category_name, category_group


def _amounts_by_month(
    entries: List[Dict[str, Any]]
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Reshape ``monthlyAmountsByCategory`` to ``{month: {category_id: amount}}``."""
    by_month: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for entry in entries or []:
        category_id = (entry.get("category") or {}).get("id")
        if not category_id:
            continue
        for amount in entry.get("monthlyAmounts") or []:
            month = amount.get("month")
            if not month:
                continue
            by_month.setdefault(month, {})[category_id] = amount
    return by_month


def _build_categories(
    amounts: Dict[str, Dict[str, Any]],
    category_name: Dict[str, str],
    category_group: Dict[str, str],
) -> List[BudgetCategory]:
    """Turn one month's ``{category_id: amount}`` map into sorted categories."""
    categories = [
        BudgetCategory(
            id=category_id,
            name=category_name.get(category_id, "Unknown category"),
            group=category_group.get(category_id, "Uncategorized"),
            budgeted=amount.get("plannedCashFlowAmount") or 0.0,
            spent=amount.get("actualAmount") or 0.0,
            remaining=amount.get("remainingAmount") or 0.0,
            rollover=amount.get("previousMonthRolloverAmount"),
        )
        for category_id, amount in amounts.items()
    ]
    categories.sort(key=lambda c: (c.group, c.name))
    return categories


def _build_month(
    month: str, categories: List[BudgetCategory], totals: Dict[str, Any]
) -> MonthBudget:
    """Combine one month's categories with its flattened income/expense totals."""
    income = totals.get("totalIncome") or {}
    expenses = totals.get("totalExpenses") or {}
    return MonthBudget(
        month=month,
        income_planned=income.get("plannedAmount") or 0.0,
        income_actual=income.get("actualAmount") or 0.0,
        expenses_planned=expenses.get("plannedAmount") or 0.0,
        expenses_actual=expenses.get("actualAmount") or 0.0,
        categories=categories,
    )


def normalize_budgets(raw: Dict[str, Any]) -> BudgetResult:
    """Flatten a raw ``GetJointPlanningData`` payload into a :class:`BudgetResult`.

    Joins ``categoryGroups[].categories[]`` (id -> name, id -> group name)
    onto ``budgetData.monthlyAmountsByCategory``, and pairs each month with
    its entry in ``budgetData.totalsByMonth``. Tolerant of a category id
    that has no match in ``categoryGroups`` (falls back to a placeholder
    name rather than raising) and of a missing/empty ``budgetData``.
    """
    raw = raw or {}
    budget_data = raw.get("budgetData") or {}

    category_name, category_group = _category_lookup(raw.get("categoryGroups") or [])
    amounts_by_month = _amounts_by_month(budget_data.get("monthlyAmountsByCategory") or [])
    totals_by_month = {
        totals["month"]: totals
        for totals in (budget_data.get("totalsByMonth") or [])
        if totals.get("month")
    }

    months = [
        _build_month(
            month,
            _build_categories(amounts_by_month[month], category_name, category_group),
            totals_by_month.get(month) or {},
        )
        for month in sorted(amounts_by_month)
    ]

    return BudgetResult(months=months)


__all__ = (
    "BudgetCategory",
    "MonthBudget",
    "BudgetResult",
    "normalize_budgets",
)
