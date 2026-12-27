"""Phase 7: Transaction tagging tests (tag_ids on update_transaction)."""
# pylint: disable=missing-function-docstring

import json
from unittest.mock import patch

import pytest
from gql.transport.exceptions import TransportServerError


async def _update_one(client, **fields):
    response = await client.call_tool(
        "update_transaction", {"updates": [{"transaction_id": "txn-1", **fields}]}
    )
    return json.loads(response.content[0].text)


@pytest.mark.parametrize("tag_ids", [["tag-1"], ["tag-1", "tag-2"], []])
async def test_tags_only(mcp_write_client, mock_monarch_client, tag_ids):
    # An empty list is a real change (remove all tags), not "nothing given".
    result = await _update_one(mcp_write_client, tag_ids=tag_ids)

    assert result == {"total": 1, "succeeded": 1, "failed": 0}
    mock_monarch_client.set_transaction_tags.assert_called_once_with("txn-1", tag_ids)
    mock_monarch_client.update_transaction.assert_not_called()


async def test_category_and_tags_together(mcp_write_client, mock_monarch_client):
    result = await _update_one(mcp_write_client, category_id="cat-1", tag_ids=["tag-1"])

    assert result["succeeded"] == 1
    mock_monarch_client.update_transaction.assert_called_once_with(
        transaction_id="txn-1", category_id="cat-1"
    )
    mock_monarch_client.set_transaction_tags.assert_called_once_with("txn-1", ["tag-1"])


async def test_tags_only_failure(mcp_write_client, mock_monarch_client):
    mock_monarch_client.set_transaction_tags.side_effect = Exception("Tag not found")

    result = await _update_one(mcp_write_client, tag_ids=["bad-tag"])

    assert result["failures"] == [
        {"transaction_id": "txn-1", "error": "Tag not found"}
    ]


async def test_fields_saved_but_tags_failed(mcp_write_client, mock_monarch_client):
    mock_monarch_client.set_transaction_tags.side_effect = Exception("Tag not found")

    result = await _update_one(
        mcp_write_client, category_id="cat-1", tag_ids=["bad-tag"]
    )

    error = result["failures"][0]["error"]
    assert "other changes were saved" in error
    assert "Tag not found" in error


async def test_tags_not_attempted_when_fields_fail(mcp_write_client, mock_monarch_client):
    mock_monarch_client.update_transaction.side_effect = Exception("Bad category")

    result = await _update_one(mcp_write_client, category_id="bad", tag_ids=["tag-1"])

    assert result["failed"] == 1
    mock_monarch_client.set_transaction_tags.assert_not_called()


async def test_tag_payload_error_is_a_failure(mcp_write_client, mock_monarch_client):
    mock_monarch_client.set_transaction_tags.return_value = {
        "setTransactionTags": {"errors": {"message": "Tag refused"}, "transaction": None}
    }

    result = await _update_one(mcp_write_client, tag_ids=["tag-1"])

    assert result["failures"][0]["error"] == "Tag refused"


@pytest.mark.parametrize("payload", [None, {"errors": None, "transaction": None}])
async def test_tags_without_transaction_is_a_failure(
    mcp_write_client, mock_monarch_client, payload
):
    mock_monarch_client.set_transaction_tags.return_value = {"setTransactionTags": payload}

    result = await _update_one(mcp_write_client, tag_ids=["tag-1"])

    assert result["failed"] == 1
    assert "did not confirm" in result["failures"][0]["error"]


async def test_session_expiring_before_tags_reports_saved_fields(
    mcp_write_client, mock_monarch_client
):
    mock_monarch_client.set_transaction_tags.side_effect = TransportServerError(
        "Unauthorized", code=401
    )

    with patch("monarch_mcp.auth_server.trigger_auth_flow") as login:
        response = await mcp_write_client.call_tool(
            "update_transaction",
            {
                "updates": [
                    {"transaction_id": "txn-1", "category_id": "cat-1", "tag_ids": ["tag-1"]},
                    {"transaction_id": "txn-2", "category_id": "cat-1"},
                ]
            },
        )
    result = json.loads(response.content[0].text)

    login.assert_called_once()
    assert "other changes were saved" in result["failures"][0]["error"]
    assert result["not_attempted"] == [{"transaction_id": "txn-2"}]
    assert "session has expired" in result["message"]
