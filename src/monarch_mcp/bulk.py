"""Input models and the shared runner for the list-based write tools.

``update_transaction``, ``delete_transaction`` and ``set_budget_amount`` take a
list so an LLM can send many different changes in one tool call. Monarch is
still called once per item: its own bulk endpoint applies one identical change
to every transaction and does not report which item failed.
"""

import asyncio
import logging
from collections import Counter
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Optional, Sequence, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from monarch_mcp.secure_session import is_auth_error
from monarch_mcp.transaction_rules import extract_payload_errors

logger = logging.getLogger(__name__)

MAX_BATCH_SIZE = 100
MAX_CONCURRENCY = 5

ItemT = TypeVar("ItemT")
NonEmptyStr = Annotated[str, Field(min_length=1)]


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


async def apply_transaction_update(client: Any, update: TransactionUpdate) -> None:
    """Apply one transaction's field changes, then its tags."""
    changes = update.field_changes()
    if changes:
        result = await client.update_transaction(
            transaction_id=update.transaction_id, **changes
        )
        raise_for_payload_errors(result, "updateTransaction")

    if update.tag_ids is None:
        return
    try:
        result = await client.set_transaction_tags(update.transaction_id, update.tag_ids)
        raise_for_payload_errors(result, "setTransactionTags")
    except Exception as exc:
        if not changes or is_auth_error(exc):
            raise
        raise RuntimeError(
            f"The other changes were saved, but setting tags failed: {_describe_error(exc)}"
        ) from exc


def _describe_error(exc: Exception) -> str:
    """Return the exception text, or its type when it has none (e.g. timeouts)."""
    return str(exc) or type(exc).__name__


async def run_bulk(
    items: Sequence[ItemT],
    operation: Callable[[ItemT], Awaitable[Any]],
    describe: Callable[[ItemT], Dict[str, str]],
) -> Dict[str, Any]:
    """Run ``operation`` for every item and summarize the outcome.

    One item's failure never stops the others. The exception is an expired
    session on the first item, which runs alone: that propagates so the caller
    can trigger a single re-login before anything else is attempted.

    Args:
        items: The items to process.
        operation: Coroutine function applied to each item.
        describe: Returns the ID field(s) that identify an item in ``failures``.
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def _run(item: ItemT) -> Optional[Exception]:
        async with semaphore:
            try:
                await operation(item)
                return None
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.error("Bulk item %s failed: %s", describe(item), _describe_error(exc))
                return exc

    first = await _run(items[0])
    if first is not None and is_auth_error(first):
        raise first
    outcomes = [first, *await asyncio.gather(*(_run(item) for item in items[1:]))]

    failures = [
        {**describe(item), "error": _describe_error(exc)}
        for item, exc in zip(items, outcomes)
        if exc is not None
    ]
    summary: Dict[str, Any] = {
        "total": len(items),
        "succeeded": len(items) - len(failures),
        "failed": len(failures),
    }
    if failures:
        summary["failures"] = failures
    return summary
