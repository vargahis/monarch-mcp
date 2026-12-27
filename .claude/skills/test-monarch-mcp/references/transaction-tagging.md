# Phase 7 — Transaction Tagging (4 tests)

This phase tests the `tag_ids` field of `update_transaction` by creating temporary test tags, applying them to the test transaction, and cleaning up.

> **Scope:** Happy paths (apply one, apply many, remove all) plus one invalid-transaction-id error.
> The "non-existent tag id" behavior check now lives in the live e2e suite (`tests/integration/`).

**Setup:** Before running tests, create two temporary tags:
```
create_transaction_tag(name = "MCP-Test-TagA", color = "#AA0000")
create_transaction_tag(name = "MCP-Test-TagB", color = "#00AA00")
```
Record both IDs as `tag_a_id` and `tag_b_id`. Add both to `created_resources.tags` immediately.

---

## Test 7.1 — update_transaction tag_ids: Apply Single Tag

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", tag_ids: ["{tag_a_id}"] }
])
```

**Expected:** Success response indicating the tag was applied.

**Validation:** `failed` is 0.

---

## Test 7.2 — update_transaction tag_ids: Apply Multiple Tags

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", tag_ids: ["{tag_a_id}", "{tag_b_id}"] }
])
```

**Expected:** Success response indicating both tags were applied.

**Validation:** `failed` is 0.

---

## Test 7.3 — update_transaction tag_ids: Remove All Tags (Empty List)

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "{test_transaction_id}", tag_ids: [] }
])
```

**Expected:** Success response. All tags removed from the transaction.

**Validation:** `failed` is 0.

---

## Test 7.4 — update_transaction tag_ids: Invalid transaction_id

**Tool call:**
```
update_transaction(updates = [
  { transaction_id: "invalid-txn-id-00000", tag_ids: ["{tag_a_id}"] }
])
```

**Expected:** A graceful error indicating the transaction was not found.

**Validation:** `failed` is 1 and `failures[0]` names "invalid-txn-id-00000". No unhandled exception.

**Cleanup note:** Test 7.3 already cleared all tags from `{test_transaction_id}`. If you ran tests
out of order, run `update_transaction(updates = [{ transaction_id: "{test_transaction_id}", tag_ids: [] }])` to
clear any remaining tags before finishing the phase.
