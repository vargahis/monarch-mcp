# Phase 4 — Budgets, Cashflow & Budget Amounts (10 tests)

> **Read-only mode:** Run tests 4.1-4.8 only. Skip 4.9-4.10 (set_budget_amount requires write mode).

> **Scope:** Keeps happy paths plus one representative "missing date" / "mutually exclusive args"
> validation error per tool. Other validation permutations are covered by the mocked unit tests.

---

> **Note:** `get_budgets` also declares an MCP Apps UI resource (an
> interactive budget dashboard). You cannot click a widget — skip verifying
> it; just call the tool as usual and judge the response below.

## Test 4.1 — get_budgets: Both Dates (Jan 2025)

**Tool call:**
```
get_budgets(start_date = "2025-01-01", end_date = "2025-01-31")
```

**Expected:** A dict with a `months` key (a list) and an `error` key (`null` on success). Each entry in `months` has `month`, `income_planned`, `income_actual`, `expenses_planned`, `expenses_actual`, and a `categories` list; each category has `id`, `name`, `group`, `budgeted`, `spent`, `remaining`.

**Validation:** `error` is `null`. `months` is non-empty and every month falls within January 2025.

**Cleanup:** None.

---

## Test 4.2 — get_budgets: No Dates (Defaults)

**Tool call:**
```
get_budgets()
```

**Expected:** Same shape as 4.1, using the tool's default date range (spans last/this/next month — so `months` will typically have 3 entries).

**Validation:** `error` is `null`. `months` is non-empty.

**Cleanup:** None.

---

## Test 4.3 — get_budgets: Only start_date

**Tool call:**
```
get_budgets(start_date = "2025-01-01")
```

**Expected:** The same `{months, error}` shape, but `months` is empty and `error` explains both dates are required.

**Validation:** `months` is `[]`. `error` contains "both" (case-insensitive).

**Cleanup:** None.

---

## Test 4.4 — get_budgets: Future Dates (2030)

**Tool call:**
```
get_budgets(start_date = "2030-01-01", end_date = "2030-12-31")
```

**Expected:** The same `{months, error}` shape, possibly with an empty `months` list or categories at zero. Should not crash.

**Validation:** `error` is `null`. No crash.

**Cleanup:** None.

---

## Test 4.5 — get_cashflow: Both Dates (Jan 2025)

**Tool call:**
```
get_cashflow(start_date = "2025-01-01", end_date = "2025-01-31")
```

**Expected:** A dict containing cashflow summary data. Look for a `summary` key or income/expense fields.

**Validation:** Response is a dict/structured object (not an error string). Contains cashflow-related keys.

**Cleanup:** None.

---

## Test 4.6 — get_cashflow: No Dates (Defaults)

**Tool call:**
```
get_cashflow()
```

**Expected:** A dict with cashflow data using the tool's default date range (current month).

**Validation:** Response is a dict/structured object (not an error string). Contains cashflow-related keys.

**Cleanup:** None.

---

## Test 4.7 — get_cashflow: Only start_date

**Tool call:**
```
get_cashflow(start_date = "2025-01-01")
```

**Expected:** An error message indicating both dates are required.

**Validation:** Response is a string containing "both" or "required" or "end_date" (case-insensitive).

**Cleanup:** None.

---

## Test 4.8 — get_cashflow: Future Dates (2030)

**Tool call:**
```
get_cashflow(start_date = "2030-01-01", end_date = "2030-12-31")
```

**Expected:** A dict with cashflow data, likely showing zero sums for income and expenses.

**Validation:** Response is a dict/structured object (not an error string). No crash.

**Cleanup:** None.

---

## Test 4.9 — set_budget_amount: with category_id

Pick a `category_id` from discovery (or use `{valid_category_id}`).

**Tool call:**
```
set_budget_amount(amount=500.0, category_id={valid_category_id})
```

**Expected:** Success response.

**Validation:** Response is a dict/structured object (not an error string).

**Cleanup:** None.

---

## Test 4.10 — set_budget_amount: both IDs -> error

**Tool call:**
```
set_budget_amount(amount=100.0, category_id="cat-1", category_group_id="grp-1")
```

**Expected:** JSON with `error` key about providing exactly one.

**Validation:** Response contains "error" key with "exactly one" (case-insensitive).

**Cleanup:** None.
