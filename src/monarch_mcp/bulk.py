"""Input models and the shared runner for the list-based write tools.

``update_transaction``, ``delete_transaction`` and ``set_budget_amount`` take a
list so an LLM can send many different changes in one tool call. Monarch is
still called once per item: its own bulk endpoint applies one identical change
to every transaction and does not report which item failed.
"""

import asyncio
import logging
import time
from collections import Counter
from typing import (
    Annotated, Any, Awaitable, Callable, Dict, List, Optional, Sequence, TypeVar
)

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from monarch_mcp.auth_server import restart_login
from monarch_mcp.secure_session import is_auth_error
from monarch_mcp.transaction_rules import extract_payload_errors

logger = logging.getLogger(__name__)

MAX_BATCH_SIZE = 100
MAX_CONCURRENCY = 5
# Seconds after which no new item is started. MCP clients commonly give up on a
# call after 60 seconds, and an update already running may need another 20 (two
# requests with the client library's 10-second timeout).
BATCH_TIME_LIMIT = 35

ItemT = TypeVar("ItemT")
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


# ── Input models ───────────────────────────────────────────────────────


class TransactionUpdate(BaseModel):
    """Changes for one transaction. Omitted or null fields stay unchanged."""

    model_config = ConfigDict(extra="forbid")

    transaction_id: NonEmptyStr = Field(description="ID of the transaction to update")
    category_id: Optional[NonEmptyStr] = Field(None, description="New category ID")
    merchant_name: Optional[NonEmptyStr] = Field(None, description="New merchant name")
    goal_id: Optional[str] = Field(
        None, description="Goal ID to link (use clear_goal to unlink)"
    )
    amount: Optional[float] = Field(None, description="New amount; cannot be 0")
    date: Optional[NonEmptyStr] = Field(None, description="New date in YYYY-MM-DD format")
    hide_from_reports: Optional[bool] = Field(
        None, description="Whether to hide the transaction from reports"
    )
    needs_review: Optional[bool] = Field(
        None, description="Whether the transaction needs review"
    )
    notes: Optional[str] = Field(None, description="New notes (use clear_notes to clear)")
    tag_ids: Optional[List[NonEmptyStr]] = Field(
        None,
        description="Tag IDs that replace all existing tags; an empty list removes all tags",
    )
    clear_notes: bool = Field(
        False, description="Clear the notes. Cannot be combined with notes."
    )
    clear_goal: bool = Field(
        False, description="Unlink the goal. Cannot be combined with goal_id."
    )

    @model_validator(mode="after")
    def _check_changes(self) -> "TransactionUpdate":
        if self.clear_notes and self.notes:
            raise ValueError(
                "Pass either notes (to set) or clear_notes=true (to clear), not both."
            )
        if self.clear_goal and self.goal_id:
            raise ValueError(
                "Pass either goal_id (to set) or clear_goal=true (to unlink), not both."
            )
        if self.amount == 0:
            # The client library drops a zero amount without an error.
            raise ValueError("amount cannot be changed to 0.")
        if self.tag_ids is None and not self.field_changes():
            raise ValueError("Pass at least one field to change.")
        return self

    def field_changes(self) -> Dict[str, Any]:
        """Return the client keyword arguments for every change except tags."""
        changes = self.model_dump(
            exclude={"transaction_id", "tag_ids", "clear_notes", "clear_goal"},
            exclude_none=True,
        )
        if self.clear_notes:
            changes["notes"] = ""
        if self.clear_goal:
            changes["goal_id"] = ""
        return changes


class BudgetAmount(BaseModel):
    """The budget amount for one category or category group."""

    model_config = ConfigDict(extra="forbid")

    amount: float = Field(description="Budget amount to set; 0 clears the budget")
    category_id: Optional[NonEmptyStr] = Field(
        None, description="Category ID (mutually exclusive with category_group_id)"
    )
    category_group_id: Optional[NonEmptyStr] = Field(
        None, description="Category group ID (mutually exclusive with category_id)"
    )

    @model_validator(mode="after")
    def _check_target(self) -> "BudgetAmount":
        if (self.category_id is None) == (self.category_group_id is None):
            raise ValueError("Provide exactly one of category_id or category_group_id.")
        return self

    def target(self) -> Dict[str, str]:
        """Return the category or group this budget applies to."""
        return self.model_dump(exclude={"amount"}, exclude_none=True)


# ── Helpers ────────────────────────────────────────────────────────────


def find_duplicates(ids: Sequence[str]) -> List[str]:
    """Return the IDs that occur more than once, in first-seen order."""
    return [value for value, count in Counter(ids).items() if count > 1]


def raise_for_payload_errors(result: Any, field: str) -> None:
    """Raise if Monarch refused a change inside an otherwise successful response."""
    messages = []
    for error in extract_payload_errors(result, field):
        field_messages = [
            f"{item.get('field')}: {', '.join(item.get('messages') or [])}"
            for item in error.get("fieldErrors") or []
        ]
        messages.append(error.get("message") or "; ".join(field_messages) or "Unknown error")
    if messages:
        raise RuntimeError("; ".join(messages))


def raise_unless_saved(result: Any, field: str, saved_object: str) -> None:
    """Raise if Monarch refused a change or did not confirm that it was saved.

    Args:
        result: The raw response of the mutation.
        field: The mutation field name (e.g. ``updateTransaction``).
        saved_object: Key of the saved object the payload must contain.
    """
    raise_for_payload_errors(result, field)
    payload = result.get(field) if isinstance(result, dict) else None
    if not payload or not payload.get(saved_object):
        raise RuntimeError("Monarch did not confirm the change, so it may not have been saved.")


async def apply_transaction_update(client: Any, update: TransactionUpdate) -> None:
    """Apply one transaction's field changes, then its tags."""
    changes = update.field_changes()
    if changes:
        result = await client.update_transaction(
            transaction_id=update.transaction_id, **changes
        )
        raise_unless_saved(result, "updateTransaction", "transaction")

    if update.tag_ids is None:
        return
    try:
        result = await client.set_transaction_tags(update.transaction_id, update.tag_ids)
        raise_unless_saved(result, "setTransactionTags", "transaction")
    except Exception as exc:
        if not changes:
            raise
        raise RuntimeError(
            f"The other changes were saved, but setting tags failed: {_describe_error(exc)}"
        ) from exc


async def find_blocked_groups(client: Any, budgets: Sequence[BudgetAmount]) -> Dict[str, str]:
    """Return the category groups that must not be sent, each with the reason.

    Monarch confirms a budget for a group whose group-level budgeting is off,
    but keeps using the sum of its categories. If the setting cannot be read,
    every group is blocked, so that category budgets can still be set.

    Only asks Monarch when ``budgets`` contains a category group.
    """
    group_ids = [b.category_group_id for b in budgets if b.category_group_id is not None]
    if not group_ids:
        return {}
    try:
        result = await client.get_budgets()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        if is_auth_error(exc):
            raise
        reason = (
            "Not sent, because checking whether group-level budgeting is on failed: "
            f"{_describe_error(exc)}"
        )
        return dict.fromkeys(group_ids, reason)
    return {
        group["id"]: (
            "This group has group-level budgeting turned off, so its budget is the sum of "
            "its categories. Set the category budgets instead, or turn on group-level "
            "budgeting for the group in Monarch."
        )
        for group in result.get("categoryGroups") or []
        if group.get("groupLevelBudgetingEnabled") is False
    }


async def apply_budget_amount(
    client: Any, budget: BudgetAmount, blocked_groups: Dict[str, str], **shared: Any
) -> None:
    """Set one budget.

    Args:
        client: The Monarch client.
        budget: The budget to set.
        blocked_groups: Result of :func:`find_blocked_groups`.
        shared: Options common to the whole batch.
    """
    if budget.category_group_id in blocked_groups:
        raise RuntimeError(blocked_groups[budget.category_group_id])
    result = await client.set_budget_amount(
        amount=budget.amount, **budget.target(), **shared
    )
    raise_unless_saved(result, "updateOrCreateBudgetItem", "budgetItem")


def _describe_error(exc: Exception) -> str:
    """Return the exception text, or its type when it has none (e.g. timeouts)."""
    return str(exc) or type(exc).__name__


class _NotAttempted(Exception):
    """Outcome of an item that was never sent to Monarch."""


async def run_bulk(
    items: Sequence[ItemT],
    operation: Callable[[ItemT], Awaitable[Any]],
    describe: Callable[[ItemT], Dict[str, str]],
) -> Dict[str, Any]:
    """Run ``operation`` for every item and summarize the outcome.

    One item's failure never stops the others. Two things do stop the batch:
    an expired session and ``BATCH_TIME_LIMIT``. Items not yet started are then
    listed under ``not_attempted``, so the caller always learns what was done.

    The first item runs alone. If it finds the session expired, nothing was
    done yet, so the error propagates and the caller triggers the re-login.

    Args:
        items: The items to process.
        operation: Coroutine function applied to each item.
        describe: Returns the ID field(s) that identify an item in the summary.
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    deadline = time.monotonic() + BATCH_TIME_LIMIT
    session_expired = False

    async def _run(item: ItemT) -> Optional[Exception]:
        nonlocal session_expired
        try:
            await operation(item)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.error("Bulk item %s failed: %s", describe(item), _describe_error(exc))
            # A partly saved item wraps the auth error to say what was saved.
            session_expired = (
                session_expired or is_auth_error(exc) or is_auth_error(exc.__cause__)
            )
            return exc
        # If the client stops waiting, the log is the only record of what was done.
        logger.info("Bulk item %s succeeded", describe(item))
        return None

    async def _run_unless_stopped(item: ItemT) -> Optional[Exception]:
        async with semaphore:
            if session_expired or time.monotonic() >= deadline:
                return _NotAttempted()
            return await _run(item)

    first = await _run(items[0])
    if first is not None and is_auth_error(first):
        raise first
    outcomes = [
        first, *await asyncio.gather(*(_run_unless_stopped(item) for item in items[1:]))
    ]

    summary = _summarize([describe(item) for item in items], outcomes)
    if session_expired:
        summary["message"] = _login_again()
    return summary


def _login_again() -> str:
    """Open the login page and return the message for the user. Never raises."""
    try:
        restart_login()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.error("Could not open the login page: %s", _describe_error(exc))
        page = f"The login page could not be opened ({_describe_error(exc)})."
    else:
        page = "A login page has been opened in your browser."
    return (
        f"Your session has expired. {page} Sign in, then retry only the items that "
        "failed or were not attempted."
    )


def _summarize(
    ids: Sequence[Dict[str, str]],
    outcomes: Sequence[Optional[Exception]],
) -> Dict[str, Any]:
    """Build the tool result; an outcome of ``None`` means the item succeeded."""
    results = list(zip(ids, outcomes))
    not_attempted = [item for item, exc in results if isinstance(exc, _NotAttempted)]
    failures = [
        {**item, "error": _describe_error(exc)}
        for item, exc in results
        if exc is not None and not isinstance(exc, _NotAttempted)
    ]
    summary: Dict[str, Any] = {
        "total": len(ids),
        "succeeded": len(ids) - len(failures) - len(not_attempted),
        "failed": len(failures),
    }
    if failures:
        summary["failures"] = failures
    if not_attempted:
        summary["not_attempted"] = not_attempted
        summary["message"] = (
            "The batch reached its time limit. Call the tool again with only the "
            "items that were not attempted."
        )
    return summary
