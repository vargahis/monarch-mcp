"""Phase 6: Transaction CRUD tests.

Batch behaviour (partial failure, concurrency, auth) is covered in test_bulk.py.
"""
# pylint: disable=missing-function-docstring

import json

import pytest
from fastmcp.exceptions import ToolError
from gql.transport.exceptions import TransportServerError


# ===================================================================
# Helpers
# ===================================================================


def _api_txn(**overrides):
    """Minimal API-shaped transaction response."""
    txn = {
        "id": "txn-new",
        "date": "2025-01-15",
        "amount": -42.50,
        "merchant": {"name": "Coffee Shop"},
        "category": {"name": "Food & Drink"},
    }
    txn.update(overrides)
    return txn


# ===================================================================
# CREATE
# ===================================================================


async def test_create_happy(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.return_value = _api_txn()

    result = json.loads(
        (await mcp_write_client.call_tool(
            "create_transaction",
            {
                "account_id": "acc-1",
                "amount": -42.50,
                "merchant_name": "Coffee Shop",
                "category_id": "cat-1",
                "date": "2025-01-15",
                "notes": "Morning coffee",
            },
        )).content[0].text
    )

    assert result["id"] == "txn-new"
    mock_monarch_client.create_transaction.assert_called_once_with(
        date="2025-01-15",
        account_id="acc-1",
        amount=-42.50,
        merchant_name="Coffee Shop",
        category_id="cat-1",
        notes="Morning coffee",
        update_balance=False,
    )


async def test_create_positive_amount(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.return_value = _api_txn(amount=500.00)

    result = json.loads(
        (await mcp_write_client.call_tool(
            "create_transaction",
            {
                "account_id": "acc-1",
                "amount": 500.00,
                "merchant_name": "Employer",
                "category_id": "cat-income",
                "date": "2025-01-15",
            },
        )).content[0].text
    )

    assert result["amount"] == 500.00


async def test_create_no_notes(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.return_value = _api_txn()

    await mcp_write_client.call_tool(
        "create_transaction",
        {
            "account_id": "acc-1",
            "amount": -10.0,
            "merchant_name": "Store",
            "category_id": "cat-1",
            "date": "2025-01-15",
        },
    )

    # notes defaults to "" when not provided
    call_kwargs = mock_monarch_client.create_transaction.call_args[1]
    assert call_kwargs["notes"] == ""


async def test_create_invalid_account(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.side_effect = Exception(
        "Account not found"
    )

    result = (await mcp_write_client.call_tool(
        "create_transaction",
        {
            "account_id": "bad-acc",
            "amount": -10.0,
            "merchant_name": "Store",
            "category_id": "cat-1",
            "date": "2025-01-15",
        },
    )).content[0].text

    assert "Error" in result
    assert "Account not found" in result


async def test_create_invalid_category(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.side_effect = Exception(
        "Category not found"
    )

    result = (await mcp_write_client.call_tool(
        "create_transaction",
        {
            "account_id": "acc-1",
            "amount": -10.0,
            "merchant_name": "Store",
            "category_id": "bad-cat",
            "date": "2025-01-15",
        },
    )).content[0].text

    assert "Error" in result
    assert "Category not found" in result


async def test_create_invalid_date(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.side_effect = Exception("Invalid date")

    result = (await mcp_write_client.call_tool(
        "create_transaction",
        {
            "account_id": "acc-1",
            "amount": -10.0,
            "merchant_name": "Store",
            "category_id": "cat-1",
            "date": "not-a-date",
        },
    )).content[0].text

    assert "Error" in result


async def test_create_zero_amount(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.return_value = _api_txn(amount=0.0)

    result = json.loads(
        (await mcp_write_client.call_tool(
            "create_transaction",
            {
                "account_id": "acc-1",
                "amount": 0.0,
                "merchant_name": "Adjustment",
                "category_id": "cat-1",
                "date": "2025-01-15",
            },
        )).content[0].text
    )

    assert result["amount"] == 0.0


async def test_create_large_amount(mcp_write_client, mock_monarch_client):
    big = 9999999.99
    mock_monarch_client.create_transaction.return_value = _api_txn(amount=big)

    result = json.loads(
        (await mcp_write_client.call_tool(
            "create_transaction",
            {
                "account_id": "acc-1",
                "amount": big,
                "merchant_name": "Mega Corp",
                "category_id": "cat-1",
                "date": "2025-01-15",
            },
        )).content[0].text
    )

    assert result["amount"] == big


async def test_create_unicode_merchant(mcp_write_client, mock_monarch_client):
    name = "\u5496\u5561\u5e97 \u2615"
    mock_monarch_client.create_transaction.return_value = _api_txn(
        merchant={"name": name}
    )

    result = json.loads(
        (await mcp_write_client.call_tool(
            "create_transaction",
            {
                "account_id": "acc-1",
                "amount": -5.0,
                "merchant_name": name,
                "category_id": "cat-1",
                "date": "2025-01-15",
            },
        )).content[0].text
    )

    assert result["merchant"]["name"] == name


async def test_create_with_update_balance(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.return_value = _api_txn()

    await mcp_write_client.call_tool(
        "create_transaction",
        {
            "account_id": "acc-1",
            "amount": -42.50,
            "merchant_name": "Coffee Shop",
            "category_id": "cat-1",
            "date": "2025-01-15",
            "update_balance": True,
        },
    )

    call_kwargs = mock_monarch_client.create_transaction.call_args[1]
    assert call_kwargs["update_balance"] is True


async def test_create_default_update_balance(mcp_write_client, mock_monarch_client):
    mock_monarch_client.create_transaction.return_value = _api_txn()

    await mcp_write_client.call_tool(
        "create_transaction",
        {
            "account_id": "acc-1",
            "amount": -10.0,
            "merchant_name": "Store",
            "category_id": "cat-1",
            "date": "2025-01-15",
        },
    )

    call_kwargs = mock_monarch_client.create_transaction.call_args[1]
    assert call_kwargs["update_balance"] is False


# ===================================================================
# UPDATE
# ===================================================================

_OK = {"total": 1, "succeeded": 1, "failed": 0}


async def _update_one(client, **fields):
    """Call update_transaction with a list of one; return the parsed result."""
    response = await client.call_tool(
        "update_transaction", {"updates": [{"transaction_id": "txn-1", **fields}]}
    )
    return json.loads(response.content[0].text)


@pytest.mark.parametrize(
    "fields,forwarded",
    [
        ({"notes": "Updated note"}, {"notes": "Updated note"}),
        ({"notes": "N" * 5000}, {"notes": "N" * 5000}),
        # "" must be forwarded (not dropped) so the API clears the field.
        ({"notes": ""}, {"notes": ""}),
        # The client-friendly way to clear: no empty string needed.
        ({"clear_notes": True}, {"notes": ""}),
        # Redundant agreement (both mean "clear"), not a conflict.
        ({"notes": "", "clear_notes": True}, {"notes": ""}),
        ({"goal_id": "goal-42"}, {"goal_id": "goal-42"}),
        ({"clear_goal": True}, {"goal_id": ""}),
        ({"amount": -99.99}, {"amount": -99.99}),
        ({"merchant_name": "New Name"}, {"merchant_name": "New Name"}),
        ({"date": "2025-06-15"}, {"date": "2025-06-15"}),
        ({"hide_from_reports": True}, {"hide_from_reports": True}),
        ({"needs_review": False}, {"needs_review": False}),
        ({"category_id": "cat-2"}, {"category_id": "cat-2"}),
        # null means "leave unchanged", so it is not forwarded.
        ({"category_id": "cat-2", "notes": None}, {"category_id": "cat-2"}),
        (
            {"amount": -25.0, "notes": "multi", "date": "2025-02-01"},
            {"amount": -25.0, "notes": "multi", "date": "2025-02-01"},
        ),
    ],
)
async def test_update_forwards_only_given_fields(
    mcp_write_client, mock_monarch_client, fields, forwarded
):
    result = await _update_one(mcp_write_client, **fields)

    assert result == _OK
    mock_monarch_client.update_transaction.assert_called_once_with(
        transaction_id="txn-1", **forwarded
    )
    mock_monarch_client.set_transaction_tags.assert_not_called()


@pytest.mark.parametrize(
    "fields,message",
    [
        ({"notes": "keep", "clear_notes": True}, "not both"),
        ({"goal_id": "goal-42", "clear_goal": True}, "not both"),
        ({}, "at least one"),
        ({"notes": None}, "at least one"),
        ({"clear_notes": False}, "at least one"),
        # Monarch or the library silently ignores these, so accepting them
        # would report a success that changed nothing.
        ({"amount": 0}, "amount"),
        ({"category_id": ""}, "category_id"),
        ({"merchant_name": ""}, "merchant_name"),
        ({"date": ""}, "date"),
        ({"merchant_name": "  "}, "merchant_name"),
        ({"category_id": " "}, "category_id"),
        ({"categoryy_id": "typo"}, "categoryy_id"),
    ],
)
async def test_update_rejects_invalid_item(
    mcp_write_client, mock_monarch_client, fields, message
):
    # The valid first item must not be written either.
    with pytest.raises(ToolError, match=message):
        await mcp_write_client.call_tool(
            "update_transaction",
            {
                "updates": [
                    {"transaction_id": "txn-ok", "notes": "fine"},
                    {"transaction_id": "txn-1", **fields},
                ]
            },
        )
    mock_monarch_client.update_transaction.assert_not_called()


async def test_update_old_single_item_arguments_rejected(
    mcp_write_client, mock_monarch_client
):
    with pytest.raises(ToolError, match="updates"):
        await mcp_write_client.call_tool(
            "update_transaction", {"transaction_id": "txn-1", "notes": "x"}
        )
    mock_monarch_client.update_transaction.assert_not_called()


async def test_update_invalid_id(mcp_write_client, mock_monarch_client):
    mock_monarch_client.update_transaction.side_effect = Exception(
        "Transaction not found"
    )

    result = await _update_one(mcp_write_client, notes="x")

    assert result["failed"] == 1
    assert result["failures"] == [
        {"transaction_id": "txn-1", "error": "Transaction not found"}
    ]


async def test_update_html_xss_merchant(mcp_write_client, mock_monarch_client):
    """WAF blocks HTML-like merchant names with 403 + text/html."""
    cause = Exception("403 Forbidden")
    cause.headers = {"content-type": "text/html"}
    exc = TransportServerError("Forbidden", code=403)
    exc.__cause__ = cause
    mock_monarch_client.update_transaction.side_effect = exc

    result = await _update_one(
        mcp_write_client, merchant_name="<script>alert('xss')</script>"
    )

    # WAF 403 is NOT treated as auth error — just reported as that item's failure
    assert "Forbidden" in result["failures"][0]["error"]


# ===================================================================
# DELETE
# ===================================================================


async def test_delete_happy(mcp_write_client, mock_monarch_client):
    mock_monarch_client.delete_transaction.return_value = True

    result = json.loads(
        (await mcp_write_client.call_tool(
            "delete_transaction", {"transaction_ids": ["txn-1"]}
        )).content[0].text
    )

    assert result == _OK
    mock_monarch_client.delete_transaction.assert_called_once_with("txn-1")


async def test_delete_invalid_id(mcp_write_client, mock_monarch_client):
    mock_monarch_client.delete_transaction.side_effect = Exception(
        "Transaction not found"
    )

    result = json.loads(
        (await mcp_write_client.call_tool(
            "delete_transaction", {"transaction_ids": ["bad-id"]}
        )).content[0].text
    )

    assert result["failures"] == [
        {"transaction_id": "bad-id", "error": "Transaction not found"}
    ]
