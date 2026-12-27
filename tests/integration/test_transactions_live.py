"""Live e2e tests for transaction tools — robustness + live error paths.

Update/stress cases operate on a throwaway ``MCP-Test-`` transaction (created,
mutated, deleted) — never on the user's real transactions, so there is nothing
to revert.
"""
# pylint: disable=missing-function-docstring,redefined-outer-name

import json
import uuid

import pytest

pytestmark = pytest.mark.integration


async def _create_txn(client, call_json, extract_id, account_id, category_id, **overrides):
    """Create a throwaway MCP-Test- transaction; return (id, raw_result)."""
    args = {
        "account_id": account_id,
        "amount": -12.34,
        "merchant_name": "MCP-Test-Txn",
        "category_id": category_id,
        "date": "2026-01-15",
    }
    args.update(overrides)
    result = await call_json(client, "create_transaction", args)
    return extract_id(result), result


# ── happy path ─────────────────────────────────────────────────────────

async def test_create_transaction_happy_path_and_cleanup(
    live_write_client, call_json, extract_id, checking_account_id, category_id
):
    txn_id, result = await _create_txn(
        live_write_client, call_json, extract_id,
        checking_account_id, category_id,
        amount=-15.50, merchant_name="MCP-Test-Coffee-Shop",
        notes="MCP-Test e2e happy path",
    )
    assert txn_id, f"expected a created transaction id, got: {result}"
    try:
        details = await call_json(
            live_write_client, "get_transaction_details", {"transaction_id": txn_id}
        )
        assert "MCP-Test-Coffee-Shop" in json.dumps(details)
    finally:
        deleted = await call_json(
            live_write_client, "delete_transaction", {"transaction_ids": [txn_id]}
        )
        assert deleted == {"total": 1, "succeeded": 1, "failed": 0}


# ── robustness: adversarial create inputs ──────────────────────────────

@pytest.mark.parametrize(
    "label,overrides",
    [
        ("large_amount", {"amount": -999999999.99, "merchant_name": "MCP-Test-Large-Amount"}),
        ("unicode_merchant", {"amount": -8.00, "merchant_name": "MCP-Test-カフェ-☕"}),
    ],
)
async def test_create_transaction_adversarial_input_is_graceful(
    live_write_client, call_text, extract_id, maybe_json,
    checking_account_id, category_id, label, overrides,
):
    args = {
        "account_id": checking_account_id,
        "category_id": category_id,
        "date": "2026-01-15",
        "amount": -1.00,
        "merchant_name": f"MCP-Test-{label}",
    }
    args.update(overrides)
    text = await call_text(live_write_client, "create_transaction", args)

    # The MCP layer must never crash — either a created object or a clean error.
    assert "Traceback" not in text, text[:300]
    data = maybe_json(text)
    created_id = extract_id(data) if data is not None else None
    if created_id:
        await live_write_client.call_tool(
            "delete_transaction", {"transaction_ids": [created_id]}
        )
    else:
        assert (isinstance(data, dict) and "error" in data) or text.startswith("Error "), \
            f"expected created object or graceful error, got: {text[:300]}"


# ── robustness: update with adversarial inputs (throwaway txn) ──────────

@pytest.mark.parametrize(
    "label,update_args_fn",
    [
        ("long_notes", lambda: {"notes": "MCP-Test-" + "X" * 1000}),
        ("html_merchant", lambda: {"merchant_name": "MCP-Test-<script>alert('xss')</script>"}),
    ],
)
async def test_update_transaction_adversarial_input_is_graceful(
    live_write_client, call_json, call_text, extract_id, maybe_json,
    checking_account_id, category_id, label, update_args_fn,
):
    txn_id, result = await _create_txn(
        live_write_client, call_json, extract_id, checking_account_id, category_id
    )
    assert txn_id, f"setup failed to create throwaway txn: {result}"
    try:
        args = {"updates": [{"transaction_id": txn_id, **update_args_fn()}]}
        text = await call_text(live_write_client, "update_transaction", args)
        # Monarch's WAF may 403 on <script>; both success and a clean error are OK.
        assert "Traceback" not in text, text[:300]
        data = maybe_json(text)
        assert data is not None or text.startswith("Error "), \
            f"expected JSON or graceful error, got: {text[:300]}"
    finally:
        await live_write_client.call_tool(
            "delete_transaction", {"transaction_ids": [txn_id]}
        )


# ── robustness: clear_notes flag actually clears on the live API ───────

async def test_update_transaction_clear_notes_flag_clears_live(
    live_write_client, call_json, extract_id, checking_account_id, category_id
):
    # The clear_notes flag exists because some clients can't transmit notes="".
    # Verify it really empties the note on Monarch's side (not just locally).
    txn_id, result = await _create_txn(
        live_write_client, call_json, extract_id, checking_account_id, category_id,
        notes="MCP-Test-note-to-clear",
    )
    assert txn_id, f"setup failed to create throwaway txn: {result}"
    try:
        before = await call_json(
            live_write_client, "get_transaction_details", {"transaction_id": txn_id}
        )
        assert "MCP-Test-note-to-clear" in json.dumps(before)

        await call_json(
            live_write_client, "update_transaction",
            {"updates": [{"transaction_id": txn_id, "clear_notes": True}]},
        )

        after = await call_json(
            live_write_client, "get_transaction_details", {"transaction_id": txn_id}
        )
        assert "MCP-Test-note-to-clear" not in json.dumps(after), \
            f"clear_notes did not clear the note: {json.dumps(after)[:300]}"
    finally:
        await live_write_client.call_tool(
            "delete_transaction", {"transaction_ids": [txn_id]}
        )


# ── batches: different changes per transaction, partial failure ────────

def _category_and_tag_ids(details):
    """Pull the category id and tag ids out of get_transaction_details."""
    txn = details["getTransaction"]
    return txn["category"]["id"], {tag["id"] for tag in txn.get("tags") or []}


async def test_batch_update_and_delete_with_partial_failure(
    live_write_client, call_json, extract_id,
    checking_account_id, category_id, second_category_id, tag_id,
):
    bad_id = "invalid-id-000000000000"
    ids = []
    try:
        for i in range(3):
            txn_id, result = await _create_txn(
                live_write_client, call_json, extract_id,
                checking_account_id, category_id,
                merchant_name=f"MCP-Test-Batch-{i}",
            )
            assert txn_id, f"setup failed to create throwaway txn: {result}"
            ids.append(txn_id)

        result = await call_json(
            live_write_client, "update_transaction",
            {"updates": [
                {"transaction_id": ids[0], "category_id": second_category_id},
                {"transaction_id": bad_id, "category_id": category_id},
                {"transaction_id": ids[1], "category_id": category_id, "tag_ids": [tag_id]},
                {"transaction_id": ids[2], "tag_ids": [tag_id]},
            ]},
        )
        assert (result["total"], result["succeeded"], result["failed"]) == (4, 3, 1), result
        assert result["failures"][0]["transaction_id"] == bad_id

        expected = [
            (second_category_id, set()),
            (category_id, {tag_id}),
            (category_id, {tag_id}),
        ]
        for txn_id, want in zip(ids, expected):
            details = await call_json(
                live_write_client, "get_transaction_details", {"transaction_id": txn_id}
            )
            assert _category_and_tag_ids(details) == want
    finally:
        if ids:
            deleted = await call_json(
                live_write_client, "delete_transaction", {"transaction_ids": ids}
            )
            assert deleted == {"total": len(ids), "succeeded": len(ids), "failed": 0}


# ── batches: concurrent renames to one new merchant ────────────────────

async def test_batch_rename_to_same_new_merchant_creates_one_merchant(
    live_write_client, call_json, extract_id, checking_account_id, category_id
):
    # The first item of a batch runs alone, so it must not be the one that creates
    # the merchant: the other five then race to create it.
    new_name = f"MCP-Test-Shared-{uuid.uuid4().hex[:8]}"
    ids = []
    try:
        for i in range(6):
            txn_id, result = await _create_txn(
                live_write_client, call_json, extract_id,
                checking_account_id, category_id,
                merchant_name=f"MCP-Test-Rename-{i}",
            )
            assert txn_id, f"setup failed to create throwaway txn: {result}"
            ids.append(txn_id)

        updates = [{"transaction_id": ids[0], "notes": "MCP-Test first item"}]
        updates += [{"transaction_id": i, "merchant_name": new_name} for i in ids[1:]]
        result = await call_json(live_write_client, "update_transaction", {"updates": updates})
        assert result == {"total": 6, "succeeded": 6, "failed": 0}

        merchants = []
        for txn_id in ids[1:]:
            details = await call_json(
                live_write_client, "get_transaction_details", {"transaction_id": txn_id}
            )
            merchants.append(details["getTransaction"]["merchant"])
        assert {m["name"] for m in merchants} == {new_name}
        assert len({m["id"] for m in merchants}) == 1, merchants
    finally:
        if ids:
            deleted = await call_json(
                live_write_client, "delete_transaction", {"transaction_ids": ids}
            )
            assert deleted["succeeded"] == len(ids), deleted


# ── live error path: server-side invalid date on create ────────────────

async def test_create_transaction_invalid_date_is_graceful(
    live_write_client, call_text, maybe_json, extract_id, checking_account_id, category_id
):
    text = await call_text(
        live_write_client, "create_transaction",
        {
            "account_id": checking_account_id,
            "amount": -10.00,
            "merchant_name": "MCP-Test-Bad-Date",
            "category_id": category_id,
            "date": "not-a-date",
        },
    )
    assert "Traceback" not in text, text[:300]
    data = maybe_json(text)
    created_id = extract_id(data) if data is not None else None
    if created_id:
        # If the API unexpectedly accepted it, don't leave residue.
        await live_write_client.call_tool(
            "delete_transaction", {"transaction_ids": [created_id]}
        )
        pytest.fail("expected invalid date to be rejected, but a transaction was created")
    assert (isinstance(data, dict) and "error" in data) or text.startswith("Error "), text[:300]


# ── robustness: pagination edge cases (read-only) ──────────────────────

@pytest.mark.parametrize(
    "args",
    [
        {"limit": 10, "offset": 999999},
        {"limit": 0},
        {"limit": -1},
        {"limit": 10, "offset": -1},
        {"limit": 10000},
    ],
)
async def test_get_transactions_pagination_edges_are_graceful(
    live_mcp_client, call_text, maybe_json, args
):
    text = await call_text(live_mcp_client, "get_transactions", args)
    assert "Traceback" not in text, text[:300]
    data = maybe_json(text)
    # Either a list of results, an {"error": ...} object, or a clean error string.
    assert isinstance(data, list) or (isinstance(data, dict) and "error" in data) \
        or text.startswith("Error "), f"unexpected response: {text[:300]}"
