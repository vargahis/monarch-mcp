"""Batch behaviour shared by the list-based write tools."""
# pylint: disable=missing-function-docstring

import asyncio
import json
from unittest.mock import patch

import pytest
from fastmcp.exceptions import ToolError
from gql.transport.exceptions import TransportServerError

from monarch_mcp.bulk import MAX_BATCH_SIZE, MAX_CONCURRENCY


async def _call(client, tool, args):
    return (await client.call_tool(tool, args)).content[0].text


def _updates(count):
    return [{"transaction_id": f"txn-{i}", "category_id": f"cat-{i}"} for i in range(count)]


async def test_thirty_different_categories_in_one_call(mcp_write_client, mock_monarch_client):
    result = json.loads(
        await _call(mcp_write_client, "update_transaction", {"updates": _updates(30)})
    )

    assert result == {"total": 30, "succeeded": 30, "failed": 0}
    sent = {
        c.kwargs["transaction_id"]: c.kwargs["category_id"]
        for c in mock_monarch_client.update_transaction.call_args_list
    }
    assert sent == {f"txn-{i}": f"cat-{i}" for i in range(30)}


@pytest.mark.parametrize("bad", ["txn-0", "txn-3"])
async def test_one_failure_does_not_stop_the_rest(mcp_write_client, mock_monarch_client, bad):
    async def _update(transaction_id, **_):
        if transaction_id == bad:
            raise RuntimeError("Transaction not found")
        return {"updateTransaction": {"transaction": {"id": transaction_id}, "errors": None}}

    mock_monarch_client.update_transaction.side_effect = _update

    result = json.loads(
        await _call(mcp_write_client, "update_transaction", {"updates": _updates(6)})
    )

    assert result == {
        "total": 6, "succeeded": 5, "failed": 1,
        "failures": [{"transaction_id": bad, "error": "Transaction not found"}],
    }


@pytest.mark.parametrize(
    "errors,expected",
    [
        ({"message": "Refused"}, "Refused"),
        ([{"message": "Refused"}], "Refused"),
        (
            {"message": None, "fieldErrors": [{"field": "date", "messages": ["is invalid"]}]},
            "date: is invalid",
        ),
    ],
)
async def test_errors_inside_successful_response(
    mcp_write_client, mock_monarch_client, errors, expected
):
    mock_monarch_client.update_transaction.return_value = {
        "updateTransaction": {"transaction": None, "errors": errors}
    }

    result = json.loads(
        await _call(mcp_write_client, "update_transaction", {"updates": _updates(1)})
    )

    assert result["failures"][0]["error"] == expected


async def test_error_without_message_is_named(mcp_write_client, mock_monarch_client):
    mock_monarch_client.delete_transaction.side_effect = asyncio.TimeoutError()

    result = json.loads(
        await _call(mcp_write_client, "delete_transaction", {"transaction_ids": ["a"]})
    )

    assert result["failures"][0]["error"] == "TimeoutError"


async def test_expired_session_stops_batch_and_logs_in_once(
    mcp_write_client, mock_monarch_client
):
    mock_monarch_client.update_transaction.side_effect = TransportServerError(
        "Unauthorized", code=401
    )

    with patch("monarch_mcp.auth_server.trigger_auth_flow") as login:
        text = await _call(
            mcp_write_client, "update_transaction", {"updates": _updates(10)}
        )

    assert "session has expired" in text
    login.assert_called_once()
    assert mock_monarch_client.update_transaction.call_count == 1


async def test_session_expiring_mid_batch_stops_and_keeps_results(
    mcp_write_client, mock_monarch_client
):
    ids = [f"txn-{i}" for i in range(30)]

    async def _delete(transaction_id):
        await asyncio.sleep(0)
        if int(transaction_id.split("-")[1]) >= 10:
            raise TransportServerError("Unauthorized", code=401)
        return True

    mock_monarch_client.delete_transaction.side_effect = _delete

    with (
        patch("monarch_mcp.auth_server.trigger_auth_flow") as login,
        patch("monarch_mcp.auth_server.secure_session.delete_token") as delete_token,
    ):
        result = json.loads(
            await _call(mcp_write_client, "delete_transaction", {"transaction_ids": ids})
        )

    login.assert_called_once()
    delete_token.assert_called_once()
    assert "session has expired" in result["message"]
    assert result["succeeded"] == 10
    # Only requests already in flight may still fail; nothing new is started.
    assert 1 <= result["failed"] <= MAX_CONCURRENCY
    unfinished = result["failures"] + result["not_attempted"]
    assert [item["transaction_id"] for item in unfinished] == ids[10:]
    assert mock_monarch_client.delete_transaction.call_count == 10 + result["failed"]


async def test_session_expiring_on_last_item_still_opens_login(
    mcp_write_client, mock_monarch_client
):
    mock_monarch_client.delete_transaction.side_effect = [
        True, TransportServerError("Unauthorized", code=401),
    ]

    with patch("monarch_mcp.auth_server.trigger_auth_flow") as login:
        result = json.loads(
            await _call(
                mcp_write_client, "delete_transaction", {"transaction_ids": ["a", "b"]}
            )
        )

    login.assert_called_once()
    assert (result["succeeded"], result["failed"]) == (1, 1)
    assert "session has expired" in result["message"]
    assert "not_attempted" not in result


async def test_time_limit_returns_partial_results(mcp_write_client, mock_monarch_client):
    mock_monarch_client.delete_transaction.return_value = True

    with patch("monarch_mcp.bulk.BATCH_TIME_LIMIT", 0):
        result = json.loads(
            await _call(
                mcp_write_client, "delete_transaction", {"transaction_ids": ["a", "b", "c"]}
            )
        )

    # The first item always runs, so a retry always makes progress.
    mock_monarch_client.delete_transaction.assert_called_once_with("a")
    assert (result["total"], result["succeeded"], result["failed"]) == (3, 1, 0)
    assert result["not_attempted"] == [{"transaction_id": "b"}, {"transaction_id": "c"}]
    assert "time limit" in result["message"]


async def test_each_success_is_logged(mcp_write_client, mock_monarch_client, caplog):
    # If the client gives up on the call, the log is the only record of deletions.
    mock_monarch_client.delete_transaction.return_value = True

    with caplog.at_level("INFO", logger="monarch_mcp.bulk"):
        await _call(
            mcp_write_client, "delete_transaction", {"transaction_ids": ["txn-a", "txn-b"]}
        )

    assert "txn-a" in caplog.text
    assert "txn-b" in caplog.text


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        {"updateTransaction": None},
        {"updateTransaction": {"transaction": None, "errors": None}},
    ],
)
async def test_update_without_transaction_is_a_failure(
    mcp_write_client, mock_monarch_client, response
):
    mock_monarch_client.update_transaction.return_value = response

    result = json.loads(
        await _call(mcp_write_client, "update_transaction", {"updates": _updates(1)})
    )

    assert (result["succeeded"], result["failed"]) == (0, 1)
    assert "did not confirm" in result["failures"][0]["error"]


async def test_concurrency_is_limited(mcp_write_client, mock_monarch_client):
    running = 0
    peak = 0

    async def _delete(_):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.005)
        running -= 1
        return True

    mock_monarch_client.delete_transaction.side_effect = _delete

    await _call(
        mcp_write_client, "delete_transaction",
        {"transaction_ids": [str(i) for i in range(30)]},
    )

    assert peak == MAX_CONCURRENCY


@pytest.mark.parametrize("count", [0, MAX_BATCH_SIZE + 1])
async def test_batch_size_limits(mcp_write_client, mock_monarch_client, count):
    budgets = [{"category_id": str(i), "amount": 1} for i in range(count)]
    for tool, args in (
        ("update_transaction", {"updates": _updates(count)}),
        ("delete_transaction", {"transaction_ids": [str(i) for i in range(count)]}),
        ("set_budget_amount", {"budgets": budgets}),
    ):
        with pytest.raises(ToolError):
            await _call(mcp_write_client, tool, args)

    mock_monarch_client.update_transaction.assert_not_called()
    mock_monarch_client.delete_transaction.assert_not_called()
    mock_monarch_client.set_budget_amount.assert_not_called()


async def test_duplicate_transactions_rejected(mcp_write_client, mock_monarch_client):
    # Parallel edits to one transaction would land in an unpredictable order.
    for tool, args in (
        ("update_transaction", {"updates": _updates(2) + _updates(1)}),
        ("delete_transaction", {"transaction_ids": ["txn-0", "txn-1", "txn-0"]}),
    ):
        result = json.loads(await _call(mcp_write_client, tool, args))
        assert "txn-0" in result["error"]
        assert "txn-1" not in result["error"]

    mock_monarch_client.update_transaction.assert_not_called()
    mock_monarch_client.delete_transaction.assert_not_called()


async def test_empty_transaction_id_rejected(mcp_write_client, mock_monarch_client):
    with pytest.raises(ToolError):
        await _call(mcp_write_client, "delete_transaction", {"transaction_ids": [""]})
    mock_monarch_client.delete_transaction.assert_not_called()


async def test_partial_results_survive_login_page_failure(
    mcp_write_client, mock_monarch_client
):
    mock_monarch_client.delete_transaction.side_effect = [
        True, TransportServerError("Unauthorized", code=401),
    ]

    with patch(
        "monarch_mcp.auth_server.trigger_auth_flow", side_effect=OSError("cannot bind")
    ):
        result = json.loads(
            await _call(
                mcp_write_client, "delete_transaction", {"transaction_ids": ["a", "b"]}
            )
        )

    assert (result["succeeded"], result["failed"]) == (1, 1)
    assert "could not be opened" in result["message"]


async def test_blank_transaction_id_rejected(mcp_write_client, mock_monarch_client):
    with pytest.raises(ToolError):
        await _call(mcp_write_client, "delete_transaction", {"transaction_ids": ["  "]})
    mock_monarch_client.delete_transaction.assert_not_called()
