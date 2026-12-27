# Phase 6 — Transaction CRUD (17 tests)

> **Scope:** Happy create/update/delete paths plus one representative invalid-id error. Adversarial
> create/update inputs (invalid account/category/date, huge amounts, unicode, 1000-char notes, XSS
> merchants) and delete error paths live in the live e2e suite
> (`tests/integration/test_transactions_live.py`).

**Important:** After every successful `create_transaction` call, immediately append the returned transaction ID to `created_resources.transactions` in the state file before running the next test.

---

## Create Tests (4 tests)

### Test 6.1 — create_transaction: Happy Path

**Tool call:**
```
create_transaction(
  account_id    = "{checking_account_id}",
  amount        = -15.50,
  merchant_name = "MCP-Test-Coffee-Shop",
  category_id   = "{valid_category_id}",
  date          = "2025-06-15",
  notes         = "Test transaction created by MCP test skill"
)
```

**Expected:** Returns a transaction object with all fields populated: `id`, `amount`, `merchant` or `merchantName`, `date`, `category`.

**Validation:**
- Response contains an `id` field.
- `amount` is -15.50 (or close to it).
- Merchant name matches or contains "MCP-Test-Coffee-Shop".

**Immediately after:** Add the returned `id` to `created_resources.transactions`. Save as `{created_txn_id}` for later tests.

---

### Test 6.2 — create_transaction: Positive Amount (Income)

**Tool call:**
```
create_transaction(
  account_id    = "{checking_account_id}",
  amount        = 100.00,
  merchant_name = "MCP-Test-Income",
  category_id   = "{valid_category_id}",
  date          = "2025-06-15"
)
```

**Expected:** Transaction created successfully with positive amount.

**Validation:** Response contains an `id` field. Amount is positive.

**Immediately after:** Add ID to `created_resources.transactions`.

---

### Test 6.3 — create_transaction: Without Optional Notes

**Tool call:**
```
create_transaction(
  account_id    = "{checking_account_id}",
  amount        = -5.00,
  merchant_name = "MCP-Test-No-Notes",
  category_id   = "{valid_category_id}",
  date          = "2025-06-15"
)
```

**Expected:** Transaction created; notes field is empty/null.

**Validation:** Response contains an `id` field. No crash.

**Immediately after:** Add ID to `created_resources.transactions`.

---

### Test 6.4 — create_transaction: Amount = 0

**Tool call:**
```
create_transaction(
  account_id    = "{checking_account_id}",
  amount        = 0,
  merchant_name = "MCP-Test-Zero-Amount",
  category_id   = "{valid_category_id}",
  date          = "2025-06-15"
)
```

**Expected:** Either succeeds or returns a graceful error about zero amount.

**Validation:** Response is either a valid transaction with `id`, or an error string. No crash.

**Cleanup:** If created, add ID to `created_resources.transactions`.

---

## Update Tests (12 tests)

`update_transaction` takes a list and returns only counts (`total`, `succeeded`, `failed`), plus
`failures` when something failed, and `not_attempted` plus `message` when the batch stopped early
(expired session or time limit). To check new field values, read the transaction back with
`get_transaction_details`.

Tests 6.5-6.15 use `{test_transaction_id}` from discovery. After all update tests, the original values will be restored during cleanup.

### Test 6.5 — update_transaction: Update Notes

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", notes: "MCP-Test-Updated notes" }
])
```

**Expected:** The transaction reflects the updated notes.

**Validation:** `failed` is 0. Read back: Notes field contains "MCP-Test-Updated notes".

---

### Test 6.6 — update_transaction: No Changes Given -> error

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}" }
])
```

**Expected:** Rejected before anything is sent to Monarch.

**Validation:** Response is an error containing "at least one field". No crash.

---

### Test 6.7 — update_transaction: Update Amount

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", amount: -99.99 }
])
```

**Expected:** The transaction reflects the new amount.

**Validation:** `failed` is 0. Read back: Amount field is -99.99.

---

### Test 6.8 — update_transaction: Update Merchant Name

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", merchant_name: "MCP-Test-Updated-Merchant" }
])
```

**Expected:** The transaction reflects the new merchant name.

**Validation:** `failed` is 0. Read back: Merchant field contains "MCP-Test-Updated-Merchant".

---

### Test 6.9 — update_transaction: Update Date

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", date: "2025-07-04" }
])
```

**Expected:** The transaction reflects the new date.

**Validation:** `failed` is 0. Read back: Date field contains "2025-07-04".

---

### Test 6.10 — update_transaction: Toggle hide_from_reports=true

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", hide_from_reports: true }
])
```

**Expected:** The transaction reflects `hide_from_reports` = true.

**Validation:** `failed` is 0. Read back: The `hideFromReports` or `hide_from_reports` field is true.

---

### Test 6.11 — update_transaction: Toggle needs_review=false

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", needs_review: false }
])
```

**Expected:** The transaction reflects `needs_review` = false.

**Validation:** `failed` is 0. Read back: The `needsReview` or `needs_review` field is false.

---

### Test 6.12 — update_transaction: Multiple Fields at Once

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", merchant_name: "MCP-Test-Multi-Update", amount: -42.00, notes: "MCP-Test-Multi-field update test" }
])
```

**Expected:** All three fields updated in a single call.

**Validation:** `failed` is 0. Read back: Merchant, amount, and notes all reflect new values.

---

### Test 6.13 — update_transaction: Update category_id

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", category_id: "{valid_category_id}" }
])
```

**Expected:** Category updated (or unchanged if already this category).

**Validation:** `failed` is 0. Read back: Category field matches `{valid_category_id}`.

---

### Test 6.14 — update_transaction: Clear Notes via clear_notes Flag

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", clear_notes: true }
])
```

**Expected:** The notes field is cleared (empty). `clear_notes=true` is the client-friendly way to clear notes without passing an empty string.

**Validation:** `failed` is 0. Read back: The `notes` field is empty/null. No crash.

---

### Test 6.15 — update_transaction: Invalid transaction_id

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "invalid-txn-id-00000", notes: "This should fail" }
])
```

**Expected:** The failure is reported for that transaction.

**Validation:** `failed` is 1 and `failures[0]` has `transaction_id` = "invalid-txn-id-00000" and an
`error`. No unhandled exception.

---

### Test 6.16 — update_transaction: Different Changes in One Call (agent judgment)

**Setup:** Create two more transactions as in test 6.1, with merchants `MCP-Test-Batch-A` and
`MCP-Test-Batch-B`, and record both IDs in `created_resources.transactions`. Pick three different
category IDs from `get_transaction_categories`.

**Task (no tool call is given on purpose):** "Put `{created_txn_id}`, MCP-Test-Batch-A and
MCP-Test-Batch-B into three different categories."

**Expected:** The agent makes exactly **one** `update_transaction` call with three entries, each with
its own `category_id`.

**Validation:** `total` = 3, `succeeded` = 3, `failed` = 0. FAIL if more than one
`update_transaction` call was made.

---

## Delete Tests (1 test)

### Test 6.17 — delete_transaction: Several in One Call

**Prerequisite:** `{created_txn_id}` from test 6.1 and the two transactions from test 6.16 must exist.

**Tool call:**
```
delete_transaction(transaction_ids = ["{created_txn_id}", "{batch_a_id}", "{batch_b_id}"])
```

**Expected:** All three are deleted by a single call.

**Validation:** `total` = 3, `succeeded` = 3, `failed` = 0.

**Immediately after:** Remove all three IDs from `created_resources.transactions`.
