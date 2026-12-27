"""Tests for set_budget_amount tool."""
# pylint: disable=missing-function-docstring

import asyncio
import json
from unittest.mock import patch

import pytest
from fastmcp.exceptions import ToolError
from gql.transport.exceptions import TransportServerError


async def _set(client, budgets, **shared):
    response = await client.call_tool("set_budget_amount", {"budgets": budgets, **shared})
    return json.loads(response.content[0].text)


def _groups(**enabled):
    return {
        "categoryGroups": [
            {"id": group_id, "groupLevelBudgetingEnabled": value}
            for group_id, value in enabled.items()
        ]
    }


async def test_set_several_budgets(mcp_write_client, mock_monarch_client):
    mock_monarch_client.get_budgets.return_value = _groups(**{"grp-1": True})
    result = await _set(
        mcp_write_client,
        [
            {"category_id": "cat-1", "amount": 500.0},
            {"category_group_id": "grp-1", "amount": 2000.0},
            {"category_id": "cat-2", "amount": 0},  # 0 clears a budget
        ],
    )

    assert result == {"total": 3, "succeeded": 3, "failed": 0}
    shared = {"timeframe": "month", "apply_to_future": False}
    calls = [c.kwargs for c in mock_monarch_client.set_budget_amount.call_args_list]
    assert calls == [
        {"category_id": "cat-1", "amount": 500.0, **shared},
        {"category_group_id": "grp-1", "amount": 2000.0, **shared},
        {"category_id": "cat-2", "amount": 0, **shared},
    ]


async def test_shared_options_apply_to_every_budget(mcp_write_client, mock_monarch_client):
    await _set(
        mcp_write_client,
        [{"category_id": "cat-1", "amount": 1}, {"category_id": "cat-2", "amount": 2}],
        start_date="2025-02-01",
        apply_to_future=True,
    )

    for call in mock_monarch_client.set_budget_amount.call_args_list:
        assert call.kwargs["start_date"] == "2025-02-01"
        assert call.kwargs["apply_to_future"] is True


@pytest.mark.parametrize("target", [{}, {"category_id": "c", "category_group_id": "g"}])
async def test_requires_exactly_one_target(mcp_write_client, mock_monarch_client, target):
    with pytest.raises(ToolError, match="exactly one"):
        await _set(mcp_write_client, [{"amount": 100.0, **target}])
    mock_monarch_client.set_budget_amount.assert_not_called()


async def test_duplicate_target_rejected(mcp_write_client, mock_monarch_client):
    result = await _set(
        mcp_write_client,
        [{"category_id": "cat-1", "amount": 1}, {"category_id": "cat-1", "amount": 2}],
    )
    assert "cat-1" in result["error"]
    mock_monarch_client.set_budget_amount.assert_not_called()


async def test_failure_names_the_category(mcp_write_client, mock_monarch_client):
    mock_monarch_client.set_budget_amount.side_effect = Exception("Invalid category")

    result = await _set(mcp_write_client, [{"category_id": "bad-cat", "amount": 100.0}])

    assert result["failures"] == [{"category_id": "bad-cat", "error": "Invalid category"}]


@pytest.mark.parametrize(
    "amount,payload",
    [(100.0, None), (100.0, {"budgetItem": None}), (0, {"budgetItem": None})],
)
async def test_unsaved_budget_is_a_failure(
    mcp_write_client, mock_monarch_client, amount, payload
):
    mock_monarch_client.set_budget_amount.return_value = {
        "updateOrCreateBudgetItem": payload
    }

    result = await _set(mcp_write_client, [{"category_id": "cat-1", "amount": amount}])

    assert (result["succeeded"], result["failed"]) == (0, 1)
    assert "did not confirm" in result["failures"][0]["error"]


async def test_group_without_group_budgeting_is_a_failure(
    mcp_write_client, mock_monarch_client
):
    # Monarch accepts such a budget but ignores it, so sending it would look like success.
    mock_monarch_client.get_budgets.return_value = _groups(off=False, on=True)

    result = await _set(
        mcp_write_client,
        [
            {"category_group_id": "off", "amount": 800},
            {"category_group_id": "on", "amount": 900},
            {"category_id": "cat-1", "amount": 5},
        ],
    )

    assert (result["succeeded"], result["failed"]) == (2, 1)
    assert result["failures"][0]["category_group_id"] == "off"
    assert "group-level budgeting" in result["failures"][0]["error"]
    sent = [c.kwargs for c in mock_monarch_client.set_budget_amount.call_args_list]
    assert [c.get("category_group_id") or c["category_id"] for c in sent] == ["on", "cat-1"]


async def test_group_settings_not_fetched_for_categories(
    mcp_write_client, mock_monarch_client
):
    await _set(mcp_write_client, [{"category_id": "cat-1", "amount": 5}])
    mock_monarch_client.get_budgets.assert_not_called()


async def test_failed_group_check_only_fails_the_groups(mcp_write_client, mock_monarch_client):
    mock_monarch_client.get_budgets.side_effect = asyncio.TimeoutError()

    result = await _set(
        mcp_write_client,
        [{"category_id": "cat-1", "amount": 1}, {"category_group_id": "grp-1", "amount": 2}],
    )

    assert (result["succeeded"], result["failed"]) == (1, 1)
    assert result["failures"][0]["category_group_id"] == "grp-1"
    assert "TimeoutError" in result["failures"][0]["error"]
    mock_monarch_client.set_budget_amount.assert_called_once()


async def test_expired_session_in_group_check_opens_login(
    mcp_write_client, mock_monarch_client
):
    mock_monarch_client.get_budgets.side_effect = TransportServerError(
        "Unauthorized", code=401
    )

    with patch("monarch_mcp.auth_server.trigger_auth_flow") as login:
        response = await mcp_write_client.call_tool(
            "set_budget_amount", {"budgets": [{"category_group_id": "grp-1", "amount": 2}]}
        )

    login.assert_called_once()
    assert "session has expired" in response.content[0].text
    mock_monarch_client.set_budget_amount.assert_not_called()
