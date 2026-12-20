"""Monarch Money MCP Server - Main server implementation."""
# pylint: disable=too-many-lines

import argparse
import asyncio
import functools
import inspect
import json
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastmcp import FastMCP
from gql import gql
from gql.transport.exceptions import TransportServerError, TransportQueryError, TransportError
from monarchmoney import MonarchMoney
from monarchmoney.monarchmoney import BalanceHistoryRow

from monarch_mcp import account_transfer
from monarch_mcp.secure_session import secure_session
from monarch_mcp.auth_server import trigger_auth_flow, with_auth_recovery
from monarch_mcp.transaction_rules import (
    CREATE_RULE_MUTATION,
    DELETE_RULE_MUTATION,
    GET_RULES_QUERY,
    UPDATE_RULE_MUTATION,
    CreateTransactionRuleInput,
    UpdateTransactionRuleInput,
    extract_payload_errors,
    normalize_rule,
    rule_to_update_input,
)

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv()

# ── Read-only mode (write tools disabled by default) ─────────────────
_arg_parser = argparse.ArgumentParser(
    description="Monarch Money MCP Server — read-only by default; "
                "pass --enable-write to expose write tools.",
)
_arg_parser.add_argument(
    "--enable-write",
    nargs="?",
    const="true",
    default="false",
    type=str,
    help="Enable write tools (create, update, delete). "
         "Accepts: --enable-write, --enable-write=true, --enable-write=false. "
         "Default: false (read-only mode).",
)
_PARSED_ARGS, _ = _arg_parser.parse_known_args()
_WRITE_ENABLED = _PARSED_ARGS.enable_write.lower() in ("true", "1")

# Initialize FastMCP server
mcp = FastMCP("Monarch Money MCP Server")


# ── MCP tool error handling ────────────────────────────────────────────

def _format_mcp_error(operation: str, exc: Exception) -> str:
    """Format an exception as a user-readable MCP tool error string.

    Centralizes the error-classification logic shared by both the
    sync and async branches of :func:`_handle_mcp_errors`.
    """
    if isinstance(exc, RuntimeError):
        logger.error("Runtime error %s: %s", operation, exc)
        return f"Error {operation}: {exc}"
    if isinstance(exc, TransportServerError):
        code = getattr(exc, "code", "unknown")
        logger.error("Monarch API HTTP %s error %s: %s", code, operation, exc)
        return f"Error {operation}: Monarch API returned HTTP {code}: {exc}"
    if isinstance(exc, TransportQueryError):
        logger.error("Monarch API query error %s: %s", operation, exc)
        return f"Error {operation}: API query failed: {exc}"
    if isinstance(exc, TransportError):
        logger.error("Monarch API connection error %s: %s", operation, exc)
        return f"Error {operation}: connection error: {exc}"
    logger.error(
        "Unexpected error %s: %s (%s)",
        operation, exc, type(exc).__name__,
    )
    return f"Error {operation}: {exc}"


def _handle_mcp_errors(operation: str):
    """Decorator providing granular exception handling for MCP tool functions.

    Detects whether the wrapped function is a coroutine function and
    returns the matching wrapper.  Both sync and async tools share the
    same exception classification (see :func:`_format_mcp_error`) so
    every path returns a user-readable error string and the MCP tool
    never crashes.
    """
    def decorator(func):
        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args, **kwargs):
                try:
                    return await func(*args, **kwargs)
                except Exception as exc:  # pylint: disable=broad-exception-caught
                    return _format_mcp_error(operation, exc)
            return async_wrapper

        @functools.wraps(func)
        def sync_wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                return _format_mcp_error(operation, exc)
        return sync_wrapper
    return decorator


# ── Client helpers ─────────────────────────────────────────────────────

async def _get_monarch_client() -> MonarchMoney:
    """Get or create MonarchMoney client instance using secure session storage."""
    # Try to get authenticated client from secure session
    client = secure_session.get_authenticated_client()

    if client is not None:
        logger.info("Using authenticated client from keyring storage")
        return client

    # If no secure session, try environment credentials
    email = os.getenv("MONARCH_EMAIL")
    password = os.getenv("MONARCH_PASSWORD")

    if email and password:
        try:
            client = MonarchMoney()
            await client.login(email, password)
            logger.info(
                "Successfully logged into Monarch Money with environment credentials"
            )

            # Save the session securely
            secure_session.save_authenticated_session(client)

            return client
        except Exception as e:
            logger.error("Failed to login to Monarch Money: %s", e)
            raise

    # No credentials anywhere — open browser login and tell the user
    trigger_auth_flow()
    raise RuntimeError(
        "Authentication needed! A login page has been opened in your "
        "browser — please sign in and try again."
    )


# ── Tools ──────────────────────────────────────────────────────────────

@mcp.tool()
def setup_authentication() -> str:
    """Get instructions for setting up secure authentication with Monarch Money."""
    return """Monarch Money - Authentication

Authentication happens automatically in your browser:

1. When the MCP server starts without a saved session, a login page
   opens in your browser automatically

2. Enter your Monarch Money email and password

3. Provide your 2FA code if you have MFA enabled

4. Once authenticated, the token is saved to your system keyring

Then start using Monarch tools in Claude Desktop:
   - get_accounts - View all accounts
   - get_transactions - Recent transactions
   - get_budgets - Budget information

Session persists across Claude restarts (weeks/months).
Expired sessions are re-authenticated automatically.
Credentials are entered in your browser, never through Claude.

Alternative: run `python login_setup.py` in a terminal for
headless environments where a browser is not available."""


@mcp.tool()
def check_auth_status() -> str:
    """Check if already authenticated with Monarch Money."""
    try:
        if secure_session.load_cookies():
            status = "Authentication cookies found in configured keyring storage\n"
        elif secure_session.load_token():
            status = "Authentication token found in configured keyring storage\n"
        else:
            status = "No authentication token found in keyring\n"

        if os.getenv("MONARCH_EMAIL"):
            status += "Environment credentials configured: yes\n"

        status += (
            "\nTry get_accounts to test connection or run login_setup.py if needed."
        )

        return status
    except Exception as e:  # pylint: disable=broad-exception-caught
        return f"Error checking auth status: {e}"


@mcp.tool()
def debug_session_loading() -> str:
    """Debug keyring session loading issues."""
    try:
        # Check keyring access
        if secure_session.load_cookies():
            return "Cookies found in keyring."
        token = secure_session.load_token()
        if token:
            return "Token found in keyring."
        return "No token found in keyring. Run login_setup.py to authenticate."
    except Exception as e:  # pylint: disable=broad-exception-caught
        logger.error("Keyring access failed: %s", e, exc_info=True)
        return "Keyring access failed. See the server logs for details."


@mcp.tool()
@_handle_mcp_errors("getting accounts")
async def get_accounts() -> str:
    """Get all financial accounts from Monarch Money."""

    async def _get_accounts():
        client = await _get_monarch_client()
        return await client.get_accounts()

    accounts = await with_auth_recovery(_get_accounts())

    # Format accounts for display
    account_list = []
    for account in accounts.get("accounts", []):
        account_info = {
            "id": account.get("id"),
            "name": account.get("displayName") or account.get("name"),
            "type": (account.get("type") or {}).get("name"),
            "balance": account.get("currentBalance"),
            "institution": (account.get("institution") or {}).get("name"),
            "is_active": account.get("isActive")
            if "isActive" in account
            else not account.get("deactivatedAt"),
        }
        account_list.append(account_info)

    return json.dumps(account_list, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting transactions")
async def get_transactions(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals,too-many-branches
    limit: int = 100,
    offset: int = 0,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    account_id: Optional[str] = None,
    search: Optional[str] = None,
    category_ids: Optional[List[str]] = None,
    account_ids: Optional[List[str]] = None,
    tag_ids: Optional[List[str]] = None,
    has_attachments: Optional[bool] = None,
    has_notes: Optional[bool] = None,
    hidden_from_reports: Optional[bool] = None,
    is_split: Optional[bool] = None,
    is_recurring: Optional[bool] = None,
    synced_from_institution: Optional[bool] = None,
    needs_review: Optional[bool] = None,
) -> str:
    """
    Get transactions from Monarch Money.

    Args:
        limit: Number of transactions to retrieve (default: 100)
        offset: Number of transactions to skip (default: 0)
        start_date: Start date in YYYY-MM-DD format (requires end_date)
        end_date: End date in YYYY-MM-DD format (requires start_date)
        account_id: Specific account ID to filter by (shorthand for account_ids with one ID)
        search: Free text search query
        category_ids: List of category IDs to filter by
        account_ids: List of account IDs to filter by (cannot use with account_id)
        tag_ids: List of tag IDs to filter by
        has_attachments: Filter transactions with/without attachments
        has_notes: Filter transactions with/without notes
        hidden_from_reports: Filter transactions hidden/visible in reports
        is_split: Filter split/unsplit transactions
        is_recurring: Filter recurring/non-recurring transactions
        synced_from_institution: Filter synced/manual transactions
        needs_review: Filter transactions that need review
    """
    if bool(start_date) != bool(end_date):
        return json.dumps(
            {"error": "Both start_date and end_date are required when filtering by date."},
            indent=2,
        )

    if account_id and account_ids:
        return json.dumps(
            {"error": "Cannot use both account_id and account_ids. Use one or the other."},
            indent=2,
        )

    async def _get_transactions():
        client = await _get_monarch_client()

        filters = {}
        if start_date:
            filters["start_date"] = start_date
        if end_date:
            filters["end_date"] = end_date
        if account_id:
            filters["account_ids"] = [account_id]
        if account_ids:
            filters["account_ids"] = account_ids
        if search:
            filters["search"] = search
        if category_ids:
            filters["category_ids"] = category_ids
        if tag_ids:
            filters["tag_ids"] = tag_ids
        if has_attachments is not None:
            filters["has_attachments"] = has_attachments
        if has_notes is not None:
            filters["has_notes"] = has_notes
        if hidden_from_reports is not None:
            filters["hidden_from_reports"] = hidden_from_reports
        if is_split is not None:
            filters["is_split"] = is_split
        if is_recurring is not None:
            filters["is_recurring"] = is_recurring
        if synced_from_institution is not None:
            filters["synced_from_institution"] = synced_from_institution
        if needs_review is not None:
            filters["needs_review"] = needs_review

        return await client.get_transactions(limit=limit, offset=offset, **filters)

    transactions = await with_auth_recovery(_get_transactions())

    # Format transactions for display — omit falsy/empty fields to reduce response size
    transaction_list = []
    for txn in transactions.get("allTransactions", {}).get("results", []):
        transaction_info: Dict[str, Any] = {
            "id": txn.get("id"),
            "date": txn.get("date"),
            "amount": txn.get("amount"),
            "original_name": txn.get("plaidName"),
            "category": txn.get("category", {}).get("name")
            if txn.get("category")
            else None,
            "account": txn.get("account", {}).get("displayName"),
            "merchant": txn.get("merchant", {}).get("name")
            if txn.get("merchant")
            else None,
        }
        # Only include optional fields when they carry signal
        if txn.get("notes"):
            transaction_info["notes"] = txn["notes"]
        if txn.get("pending"):
            transaction_info["is_pending"] = True
        if txn.get("isRecurring"):
            transaction_info["is_recurring"] = True
        if txn.get("needsReview"):
            transaction_info["needs_review"] = True
        tags = txn.get("tags") or []
        if tags:
            transaction_info["tags"] = [
                {"id": t.get("id"), "name": t.get("name")} for t in tags
            ]
        transaction_list.append(transaction_info)

    return json.dumps(transaction_list, separators=(",", ":"), default=str)


@mcp.tool()
@_handle_mcp_errors("getting budgets")
async def get_budgets(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    use_v2_goals: bool = True,
) -> str:
    """
    Get budget information from Monarch Money.

    Args:
        start_date: Start date in YYYY-MM-DD format (default: last month)
        end_date: End date in YYYY-MM-DD format (default: next month)
        use_v2_goals: Whether to use v2 goals format (default: True)
    """
    if bool(start_date) != bool(end_date):
        return json.dumps(
            {"error": "Both start_date and end_date are required when filtering by date."},
            indent=2,
        )

    async def _get_budgets():
        client = await _get_monarch_client()
        filters = {}
        if start_date is not None:
            filters["start_date"] = start_date
        if end_date is not None:
            filters["end_date"] = end_date
        return await client.get_budgets(use_v2_goals=use_v2_goals, **filters)

    budgets = await with_auth_recovery(_get_budgets())

    return json.dumps(budgets, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting cashflow")
async def get_cashflow(
    start_date: Optional[str] = None, end_date: Optional[str] = None
) -> str:
    """
    Get cashflow analysis from Monarch Money.

    Args:
        start_date: Start date in YYYY-MM-DD format (requires end_date; defaults to current month)
        end_date: End date in YYYY-MM-DD format (requires start_date; defaults to current month)
    """
    if bool(start_date) != bool(end_date):
        return json.dumps(
            {"error": "Both start_date and end_date are required when filtering by date."},
            indent=2,
        )

    async def _get_cashflow():
        client = await _get_monarch_client()

        filters = {}
        if start_date:
            filters["start_date"] = start_date
        if end_date:
            filters["end_date"] = end_date

        return await client.get_cashflow(**filters)

    cashflow = await with_auth_recovery(_get_cashflow())

    return json.dumps(cashflow, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting account holdings")
async def get_account_holdings(account_id: str) -> str:
    """
    Get investment holdings for a specific account.

    Args:
        account_id: The ID of the investment account
    """

    async def _get_holdings():
        client = await _get_monarch_client()
        return await client.get_account_holdings(account_id)

    holdings = await with_auth_recovery(_get_holdings())

    return json.dumps(holdings, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("creating transaction")
async def create_transaction(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    account_id: str,
    amount: float,
    merchant_name: str,
    category_id: str,
    date: str,
    notes: Optional[str] = None,
    update_balance: bool = False,
) -> str:
    """
    Create a new transaction in Monarch Money.

    Args:
        account_id: The account ID to add the transaction to
        amount: Transaction amount (positive for income, negative for expenses)
        merchant_name: Merchant name for the transaction
        category_id: Category ID for the transaction
        date: Transaction date in YYYY-MM-DD format
        notes: Optional transaction notes
        update_balance: Whether to update the account balance (default: False)
    """

    async def _create_transaction():
        client = await _get_monarch_client()
        return await client.create_transaction(
            date=date,
            account_id=account_id,
            amount=amount,
            merchant_name=merchant_name,
            category_id=category_id,
            notes=notes or "",
            update_balance=update_balance,
        )

    result = await with_auth_recovery(_create_transaction())

    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("updating transaction")
async def update_transaction(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    transaction_id: str,
    category_id: Optional[str] = None,
    merchant_name: Optional[str] = None,
    goal_id: Optional[str] = None,
    amount: Optional[float] = None,
    date: Optional[str] = None,
    hide_from_reports: Optional[bool] = None,
    needs_review: Optional[bool] = None,
    notes: Optional[str] = None,
    clear_notes: bool = False,
    clear_goal: bool = False,
) -> str:
    """
    Update an existing transaction in Monarch Money.

    Clearing fields: omitting a field (or passing null) leaves it unchanged.
    To *clear* the notes, pass ``clear_notes=true``; to *unlink* the goal, pass
    ``clear_goal=true``. (Passing ``notes=""`` / ``goal_id=""`` also clears, but
    some clients cannot transmit an empty string — prefer the flags.) ``clear_notes``
    and ``notes`` are mutually exclusive, as are ``clear_goal`` and ``goal_id``.

    Args:
        transaction_id: The ID of the transaction to update
        category_id: New category ID
        merchant_name: New merchant name
        goal_id: Goal ID to associate with the transaction (use clear_goal to unlink)
        amount: New transaction amount
        date: New transaction date in YYYY-MM-DD format
        hide_from_reports: Whether to hide the transaction from reports
        needs_review: Whether the transaction needs review
        notes: New transaction notes (use clear_notes to clear; null = unchanged)
        clear_notes: Clear the existing notes. Cannot be combined with notes.
        clear_goal: Unlink the existing goal. Cannot be combined with goal_id.
    """

    if clear_notes and notes:
        return json.dumps(
            {"error": "Pass either notes (to set) or clear_notes=true (to clear), not both."},
            indent=2,
        )
    if clear_goal and goal_id:
        return json.dumps(
            {"error": "Pass either goal_id (to set) or clear_goal=true (to unlink), not both."},
            indent=2,
        )

    async def _update_transaction():
        client = await _get_monarch_client()

        update_data = {"transaction_id": transaction_id}

        if category_id is not None:
            update_data["category_id"] = category_id
        if merchant_name is not None:
            update_data["merchant_name"] = merchant_name
        if clear_goal or goal_id is not None:
            update_data["goal_id"] = "" if clear_goal else goal_id
        if amount is not None:
            update_data["amount"] = amount
        if date is not None:
            update_data["date"] = date
        if hide_from_reports is not None:
            update_data["hide_from_reports"] = hide_from_reports
        if needs_review is not None:
            update_data["needs_review"] = needs_review
        if clear_notes or notes is not None:
            update_data["notes"] = "" if clear_notes else notes

        return await client.update_transaction(**update_data)

    result = await with_auth_recovery(_update_transaction())

    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("deleting transaction")
async def delete_transaction(transaction_id: str) -> str:
    """
    Delete a transaction from Monarch Money.

    Args:
        transaction_id: The ID of the transaction to delete
    """

    async def _delete_transaction():
        client = await _get_monarch_client()
        return await client.delete_transaction(transaction_id)

    await with_auth_recovery(_delete_transaction())

    return json.dumps({"deleted": True, "transaction_id": transaction_id}, indent=2)


# Gated like the write tools: it changes nothing in Monarch's data, but it makes
# Monarch re-sync every linked institution, which can trigger bank MFA prompts or
# lockouts, so an unauthenticated reader must not be able to call it.
@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("refreshing accounts")
async def refresh_accounts() -> str:
    """Request account data refresh from financial institutions."""

    async def _refresh_accounts():
        client = await _get_monarch_client()
        accounts = await client.get_accounts()
        account_ids = [
            account["id"]
            for account in accounts.get("accounts", [])
            if account.get("id")
        ]
        if not account_ids:
            return {"error": "No accounts found to refresh."}
        return await client.request_accounts_refresh(account_ids)

    result = await with_auth_recovery(_refresh_accounts())

    return json.dumps(result, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting transaction tags")
async def get_transaction_tags() -> str:
    """Get all transaction tags from Monarch Money."""

    async def _get_transaction_tags():
        client = await _get_monarch_client()
        return await client.get_transaction_tags()

    tags = await with_auth_recovery(_get_transaction_tags())

    # Format tags for display
    tag_list = []
    for tag in tags.get("householdTransactionTags", []):
        tag_info = {
            "id": tag.get("id"),
            "name": tag.get("name"),
            "color": tag.get("color"),
            "order": tag.get("order"),
            "transactionCount": tag.get("transactionCount"),
        }
        tag_list.append(tag_info)

    return json.dumps(tag_list, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("creating transaction tag")
async def create_transaction_tag(name: str, color: str) -> str:
    """
    Create a new transaction tag in Monarch Money.

    Args:
        name: Tag name (required)
        color: Hex RGB color including # (required, e.g., "#19D2A5")
    """
    # Validate color format
    if not re.match(r"^#[0-9A-Fa-f]{6}$", color):
        return json.dumps(
            {
                "error": "Invalid color format. Use hex RGB with # (e.g., '#19D2A5')"
            },
            indent=2,
        )

    # Validate name
    if not name or not name.strip():
        return json.dumps({"error": "Tag name cannot be empty"}, indent=2)

    async def _create_transaction_tag():
        client = await _get_monarch_client()
        return await client.create_transaction_tag(name, color)

    result = await with_auth_recovery(_create_transaction_tag())

    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("deleting transaction tag")
async def delete_transaction_tag(tag_id: str) -> str:
    """
    Delete a transaction tag from Monarch Money.

    Args:
        tag_id: The ID of the tag to delete
    """

    async def _delete_transaction_tag():
        client = await _get_monarch_client()
        mutation = gql(
            """
            mutation Common_DeleteTransactionTag($tagId: ID!) {
                deleteTransactionTag(tagId: $tagId) {
                    __typename
                }
            }
            """
        )
        variables = {"tagId": tag_id}
        return await client.gql_call(
            operation="Common_DeleteTransactionTag",
            graphql_query=mutation,
            variables=variables,
        )

    await with_auth_recovery(_delete_transaction_tag())

    return json.dumps({"deleted": True, "tag_id": tag_id}, indent=2)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("setting transaction tags")
async def set_transaction_tags(transaction_id: str, tag_ids: List[str]) -> str:
    """
    Set tags on a transaction (replaces existing tags).

    Args:
        transaction_id: Transaction UUID (required)
        tag_ids: List of tag IDs to apply (required, empty list removes all tags)

    Note: This overwrites existing tags. To remove all tags, pass an empty list.
    """

    async def _set_transaction_tags():
        client = await _get_monarch_client()
        return await client.set_transaction_tags(transaction_id, tag_ids)

    result = await with_auth_recovery(_set_transaction_tags())

    return json.dumps(result, indent=2, default=str)


# ── Phase 2: Read-only tools ──────────────────────────────────────────


@mcp.tool()
@_handle_mcp_errors("getting transaction categories")
async def get_transaction_categories() -> str:
    """Get all transaction categories from Monarch Money."""

    async def _get_transaction_categories():
        client = await _get_monarch_client()
        return await client.get_transaction_categories()

    categories = await with_auth_recovery(_get_transaction_categories())

    slim = [
        {
            "id": c.get("id"),
            "name": c.get("name"),
            "is_disabled": c.get("isDisabled", False),
            "group_name": (c.get("group") or {}).get("name"),
            "group_type": (c.get("group") or {}).get("type"),
        }
        for c in categories.get("categories", [])
    ]
    return json.dumps(slim, indent=2)


@mcp.tool()
@_handle_mcp_errors("getting transaction category groups")
async def get_transaction_category_groups() -> str:
    """Get all transaction category groups from Monarch Money."""

    async def _get_transaction_category_groups():
        client = await _get_monarch_client()
        return await client.get_transaction_category_groups()

    groups = await with_auth_recovery(_get_transaction_category_groups())

    return json.dumps(groups, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting transaction details")
async def get_transaction_details(
    transaction_id: str,
    redirect_posted: bool = True,
) -> str:
    """
    Get detailed information about a specific transaction.

    Args:
        transaction_id: The ID of the transaction
        redirect_posted: Whether to redirect to posted transaction (default: True)
    """

    async def _get_transaction_details():
        client = await _get_monarch_client()
        return await client.get_transaction_details(
            transaction_id, redirect_posted=redirect_posted,
        )

    details = await with_auth_recovery(_get_transaction_details())

    return json.dumps(details, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting recurring transactions")
async def get_recurring_transactions(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> str:
    """
    Get recurring transactions from Monarch Money.

    Args:
        start_date: Start date in YYYY-MM-DD format (requires end_date)
        end_date: End date in YYYY-MM-DD format (requires start_date)
    """
    if bool(start_date) != bool(end_date):
        return json.dumps(
            {"error": "Both start_date and end_date are required when filtering by date."},
            indent=2,
        )

    async def _get_recurring_transactions():
        client = await _get_monarch_client()
        filters = {}
        if start_date:
            filters["start_date"] = start_date
        if end_date:
            filters["end_date"] = end_date
        return await client.get_recurring_transactions(**filters)

    result = await with_auth_recovery(_get_recurring_transactions())

    return json.dumps(result, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("finding merchant id by name")
async def find_merchant_id_by_name(
    name: str,
    limit: int = 5,
) -> str:
    """Find merchant IDs by (partial) name.

    Searches recent transactions matching ``name`` and returns the
    distinct merchants seen, with their IDs.  Useful before calling
    ``update_recurring_merchant``: Monarch's mutation operates on a
    merchant, not a name, so you need the ID.

    Args:
        name: Free-text search query (matched against merchant + description).
        limit: Maximum number of distinct merchants to return.
    """

    async def _search() -> Dict[str, Any]:
        client = await _get_monarch_client()
        return await client.get_transactions(search=name, limit=200)

    result = await with_auth_recovery(_search())
    seen: Dict[str, Dict[str, Any]] = {}
    for txn in result.get("allTransactions", {}).get("results", []):
        merchant = txn.get("merchant") or {}
        mid = merchant.get("id")
        mname = merchant.get("name")
        if not mid:
            continue
        if mid not in seen:
            seen[mid] = {
                "merchant_id": mid,
                "merchant_name": mname,
                "sample_amount": txn.get("amount"),
                "sample_date": txn.get("date"),
                "sample_account": (txn.get("account") or {}).get("displayName"),
            }
        if len(seen) >= limit:
            break
    return json.dumps(list(seen.values()), indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("updating recurring merchant")
async def update_recurring_merchant(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    merchant_id: str,
    name: str,
    is_recurring: bool,
    frequency: Optional[str] = None,
    base_date: Optional[str] = None,
    amount: Optional[float] = None,
    is_active: Optional[bool] = None,
) -> str:
    """Update or create the recurring-merchant settings for a merchant.

    The Monarch UI's "recurring transactions" list is backed by a
    per-merchant ``recurringTransactionStream``.  This tool wraps the
    library's ``update_reoccuring`` mutation.  ``is_recurring`` is
    **required** on every call: Monarch rejects a recurrence change that
    doesn't state it, so it must always be passed.

    - **Mark recurring / set the full schedule** — ``is_recurring=True``
      with ``frequency`` / ``base_date`` / ``amount``.
    - **Adjust an existing recurrence** (change the amount, or switch it
      on/off) — keep ``is_recurring=True`` and pass only the field you are
      changing; Monarch keeps the rest of the schedule. Omitting
      ``is_recurring`` here is what produced the opaque
      "Something went wrong" error, hence it is now mandatory.
    - **Deactivate without deleting** — ``is_recurring=True,
      is_active=False`` keeps the recurrence defined but stops surfacing it
      as a bill.
    - **Clear the recurring flag entirely** — ``is_recurring=False``.

    Args:
        merchant_id: Monarch merchant ID (use ``find_merchant_id_by_name``).
        name: Merchant display name (required by Monarch's mutation).
        is_recurring: Required. True to mark/keep recurring, False to unmark.
        frequency: Recurrence cadence — e.g. ``monthly``, ``weekly``,
            ``biweekly``, ``yearly``. Optional when adjusting an existing
            recurrence (Monarch keeps the current cadence).
        base_date: Recurrence anchor date in YYYY-MM-DD format. Optional
            when adjusting an existing recurrence.
        amount: Expected recurring amount (negative for expenses).
        is_active: True to surface as an upcoming bill; False to keep
            the recurrence definition but stop showing it.
    """

    async def _update() -> Dict[str, Any]:
        client = await _get_monarch_client()
        return await client.update_reoccuring(
            merchant_id=merchant_id,
            name=name,
            is_recurring=is_recurring,
            frequency=frequency,
            base_date=base_date,
            amount=amount,
            is_active=is_active,
        )

    result = await with_auth_recovery(_update())
    return json.dumps(result, indent=2, default=str)


# ── Transaction rules (CRUD) ──────────────────────────────────────────


async def _fetch_transaction_rules(client) -> Dict[str, Any]:
    """Run ``GetTransactionRules``, tolerating field-level errors that still
    return partial data.

    A rule whose stored value can't be serialized by the current schema (e.g. an
    ``amountType`` enum) makes Monarch return partial ``data`` alongside
    ``errors``; gql raises ``TransportQueryError`` carrying that partial data. We
    log it and use the partial data so one bad rule can't break listing — or
    updating — the rest. A query error with no data still propagates.
    """
    try:
        return await client.gql_call(
            operation="GetTransactionRules",
            graphql_query=gql(GET_RULES_QUERY),
            variables={},
        )
    except TransportQueryError as exc:
        if exc.data and isinstance(exc.data, dict):
            logger.warning(
                "get_transaction_rules: partial data returned due to field error(s): %s",
                exc.errors,
            )
            return exc.data
        raise


@mcp.tool()
@_handle_mcp_errors("getting transaction rules")
async def get_transaction_rules() -> str:
    """List every transaction rule on the household.

    Returns each rule flattened to a clean shape: its ``id``, the category
    it sets, all match criteria (merchant name / original statement /
    merchant / amount), the actions it applies (tags, merchant rename,
    goals, splits, review status), and application stats
    (``recent_application_count``, ``last_applied_at``). Use the ``id``
    values with ``update_transaction_rule`` or ``delete_transaction_rule``.

    Note: Monarch lowercases criteria values, so a rule created to match
    "Amazon" is stored and returned as "amazon".
    """

    async def _get_transaction_rules():
        client = await _get_monarch_client()
        return await _fetch_transaction_rules(client)

    result = await with_auth_recovery(_get_transaction_rules())
    rules = result.get("transactionRules", []) if isinstance(result, dict) else []
    return json.dumps([normalize_rule(r) for r in rules], indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("creating transaction rule")
async def create_transaction_rule(rule: CreateTransactionRuleInput) -> str:
    """Create a transaction rule (criteria + actions).

    Provide at least one criterion and at least one action. Examples:

    - Category rule: ``merchant_name_criteria=[{"operator": "contains",
      "value": "Amazon"}]`` + ``set_category_action="<category_id>"``.
    - Tagging rule: also pass ``add_tags_action=["<tag_id>", ...]``.
    - Merchant rename: ``set_merchant_action="New Name"``.
    - Amount rule: ``amount_criteria={"operator": "gt", "isExpense": true,
      "value": 100}`` (operator is ``gt`` / ``lt`` / ``eq``).
    - Split rule: ``split_transactions_action={"amountType": "PERCENTAGE",
      "splitsInfo": [{"categoryId": "<id>", "amount": 0.6},
      {"categoryId": "<id>", "amount": 0.4}]}`` — ``amountType`` is
      ``ABSOLUTE`` (dollar amounts) or ``PERCENTAGE`` (fractions summing to 1);
      at least two splits.

    Set ``apply_to_existing_transactions=true`` to also re-apply to past
    transactions. Field names follow Monarch's schema (camelCase aliases
    are accepted too).
    """
    input_data = rule.model_dump(by_alias=True, exclude_none=True)

    async def _create_transaction_rule():
        client = await _get_monarch_client()
        return await client.gql_call(
            operation="Common_CreateTransactionRuleMutationV2",
            graphql_query=gql(CREATE_RULE_MUTATION),
            variables={"input": input_data},
        )

    result = await with_auth_recovery(_create_transaction_rule())
    errors = extract_payload_errors(result, "createTransactionRuleV2")
    if errors:
        return json.dumps(
            {"error": errors[0].get("message", "Unknown error"), "errors": errors},
            indent=2,
            default=str,
        )
    return json.dumps({"created": True, "input": input_data}, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("updating transaction rule")
async def update_transaction_rule(
    rule_id: str,
    overrides: UpdateTransactionRuleInput,
) -> str:
    """Update an existing transaction rule (handles REPLACE semantics).

    Monarch's ``updateTransactionRuleV2`` mutation has *replace*
    semantics — any field omitted from the input is reset to ``null``
    server-side. To avoid clobbering the rest of the rule, this tool
    fetches the current rule, layers only the fields you set in
    ``overrides`` on top, and submits the merged payload. So to change
    just the category, pass ``overrides={"set_category_action":
    "<category_id>"}`` and the criteria/tags/etc. are preserved.

    Args:
        rule_id: The ID of the rule to update (see get_transaction_rules).
        overrides: Only the fields to change.
    """

    async def _fetch_rules():
        client = await _get_monarch_client()
        return await _fetch_transaction_rules(client)

    rules_payload = await with_auth_recovery(_fetch_rules())
    rules = (rules_payload or {}).get("transactionRules") or []
    target = next((r for r in rules if r.get("id") == rule_id), None)
    if target is None:
        raise RuntimeError(
            f"Transaction rule {rule_id!r} not found; "
            f"call get_transaction_rules to list valid IDs."
        )

    override_data = overrides.model_dump(by_alias=True, exclude_unset=True)
    payload = rule_to_update_input(target, override_data)

    async def _update_rule():
        client = await _get_monarch_client()
        return await client.gql_call(
            operation="Common_UpdateTransactionRuleMutationV2",
            graphql_query=gql(UPDATE_RULE_MUTATION),
            variables={"input": payload},
        )

    result = await with_auth_recovery(_update_rule())
    errors = extract_payload_errors(result, "updateTransactionRuleV2")
    if errors:
        return json.dumps(
            {"error": errors[0].get("message", "Unknown error"), "errors": errors},
            indent=2,
            default=str,
        )
    return json.dumps(
        {"updated": True, "rule_id": rule_id, "input": payload}, indent=2, default=str
    )


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("deleting transaction rule")
async def delete_transaction_rule(rule_id: str) -> str:
    """Delete a transaction rule by ID.

    Use get_transaction_rules to look up rule IDs.

    Quirk: Monarch returns ``deleted: false`` even on a successful
    delete, so this tool treats the call as successful unless the
    ``errors`` payload is populated (an invalid id surfaces as an error
    string via the decorator).

    Args:
        rule_id: The ID of the rule to delete.
    """

    async def _delete_transaction_rule():
        client = await _get_monarch_client()
        return await client.gql_call(
            operation="Common_DeleteTransactionRule",
            graphql_query=gql(DELETE_RULE_MUTATION),
            variables={"id": rule_id},
        )

    result = await with_auth_recovery(_delete_transaction_rule())
    errors = extract_payload_errors(result, "deleteTransactionRule")
    if errors:
        return json.dumps(
            {"error": errors[0].get("message", "Unknown error"), "errors": errors},
            indent=2,
            default=str,
        )
    return json.dumps({"deleted": True, "rule_id": rule_id}, indent=2)


@mcp.tool()
@_handle_mcp_errors("getting transactions summary")
async def get_transactions_summary() -> str:
    """Get aggregate transaction summary (count, sum, avg, max, income, expenses)."""

    async def _get_transactions_summary():
        client = await _get_monarch_client()
        return await client.get_transactions_summary()

    summary = await with_auth_recovery(_get_transactions_summary())

    return json.dumps(summary, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting subscription details")
async def get_subscription_details() -> str:
    """Get Monarch Money subscription status and details."""

    async def _get_subscription_details():
        client = await _get_monarch_client()
        return await client.get_subscription_details()

    details = await with_auth_recovery(_get_subscription_details())

    return json.dumps(details, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting institutions")
async def get_institutions() -> str:
    """Get all connected financial institutions and their connection status."""

    async def _get_institutions():
        client = await _get_monarch_client()
        return await client.get_institutions()

    institutions = await with_auth_recovery(_get_institutions())

    return json.dumps(institutions, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting cashflow summary")
async def get_cashflow_summary(
    limit: int = 100,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> str:
    """
    Get cashflow summary (income, expenses, savings, savings rate).

    Args:
        limit: Number of records to retrieve (default: 100)
        start_date: Start date in YYYY-MM-DD format (requires end_date)
        end_date: End date in YYYY-MM-DD format (requires start_date)
    """
    if bool(start_date) != bool(end_date):
        return json.dumps(
            {"error": "Both start_date and end_date are required when filtering by date."},
            indent=2,
        )

    async def _get_cashflow_summary():
        client = await _get_monarch_client()
        filters = {}
        if start_date:
            filters["start_date"] = start_date
        if end_date:
            filters["end_date"] = end_date
        return await client.get_cashflow_summary(limit=limit, **filters)

    summary = await with_auth_recovery(_get_cashflow_summary())

    return json.dumps(summary, indent=2, default=str)


# ── Phase 3: Mutation tools ──────────────────────────────────────────


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("setting budget amount")
async def set_budget_amount(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    amount: float,
    category_id: Optional[str] = None,
    category_group_id: Optional[str] = None,
    timeframe: str = "month",
    start_date: Optional[str] = None,
    apply_to_future: bool = False,
) -> str:
    """
    Set or update a budget amount for a category or category group.

    Args:
        amount: The budget amount to set
        category_id: Category ID (mutually exclusive with category_group_id)
        category_group_id: Category group ID (mutually exclusive with category_id)
        timeframe: Budget timeframe - "month" or "week" (default: "month")
        start_date: Budget start date in YYYY-MM-DD format
        apply_to_future: Whether to apply this amount to future periods (default: False)
    """
    if (category_id is None) == (category_group_id is None):
        return json.dumps(
            {"error": "Provide exactly one of category_id or category_group_id."},
            indent=2,
        )

    async def _set_budget_amount():
        client = await _get_monarch_client()
        kwargs = {
            "amount": amount,
            "timeframe": timeframe,
            "apply_to_future": apply_to_future,
        }
        if category_id is not None:
            kwargs["category_id"] = category_id
        if category_group_id is not None:
            kwargs["category_group_id"] = category_group_id
        if start_date is not None:
            kwargs["start_date"] = start_date
        return await client.set_budget_amount(**kwargs)

    result = await with_auth_recovery(_set_budget_amount())

    return json.dumps(result, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting transaction splits")
async def get_transaction_splits(transaction_id: str) -> str:
    """
    Get split information for a transaction.

    Args:
        transaction_id: The ID of the transaction
    """

    async def _get_transaction_splits():
        client = await _get_monarch_client()
        return await client.get_transaction_splits(transaction_id)

    splits = await with_auth_recovery(_get_transaction_splits())

    return json.dumps(splits, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("updating transaction splits")
async def update_transaction_splits(
    transaction_id: str,
    split_data: List[Dict[str, Any]],
) -> str:
    """
    Create, modify, or delete splits for a transaction.

    Args:
        transaction_id: The ID of the transaction to split
        split_data: List of split objects, each with keys: merchantName, amount, categoryId.
            Sum of split amounts must equal the original transaction amount.
            Pass an empty list to remove all splits.
    """

    async def _update_transaction_splits():
        client = await _get_monarch_client()
        return await client.update_transaction_splits(transaction_id, split_data)

    result = await with_auth_recovery(_update_transaction_splits())

    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("creating transaction category")
async def create_transaction_category(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    group_id: str,
    name: str,
    icon: str = "\u2753",
    rollover_enabled: bool = False,
    rollover_type: str = "monthly",
    rollover_start_month: Optional[str] = None,
) -> str:
    """
    Create a new transaction category in Monarch Money.

    Args:
        group_id: The category group ID this category belongs to
        name: The category name
        icon: Category icon (default: question mark emoji)
        rollover_enabled: Whether budget rollover is enabled (default: False)
        rollover_type: Rollover type - "monthly" (default: "monthly")
        rollover_start_month: Rollover start in YYYY-MM-DD (default: 1st of month)
    """

    async def _create_transaction_category():
        client = await _get_monarch_client()
        kwargs = {
            "group_id": group_id,
            "transaction_category_name": name,
            "icon": icon,
            "rollover_enabled": rollover_enabled,
            "rollover_type": rollover_type,
        }
        if rollover_start_month is not None:
            kwargs["rollover_start_month"] = datetime.strptime(
                rollover_start_month, "%Y-%m-%d",
            )
        return await client.create_transaction_category(**kwargs)

    result = await with_auth_recovery(_create_transaction_category())

    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("deleting transaction category")
async def delete_transaction_category(category_id: str) -> str:
    """
    Delete a transaction category from Monarch Money.

    Args:
        category_id: The ID of the category to delete
    """

    async def _delete_transaction_category():
        client = await _get_monarch_client()
        return await client.delete_transaction_category(category_id)

    result = await with_auth_recovery(_delete_transaction_category())

    return json.dumps(
        {"deleted": True, "category_id": category_id, "result": result},
        indent=2,
        default=str,
    )


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("creating manual account")
async def create_manual_account(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    account_name: str,
    account_type: str,
    account_sub_type: str,
    is_in_net_worth: bool,
    account_balance: float = 0,
) -> str:
    """
    Create a new manual account in Monarch Money.

    Args:
        account_name: Name for the account
        account_type: Account type (use get_account_type_options to see valid types)
        account_sub_type: Account sub-type
        is_in_net_worth: Whether to include in net worth calculation
        account_balance: Starting balance (default: 0)
    """

    async def _create_manual_account():
        client = await _get_monarch_client()
        return await client.create_manual_account(
            account_type=account_type,
            account_sub_type=account_sub_type,
            is_in_net_worth=is_in_net_worth,
            account_name=account_name,
            account_balance=account_balance,
        )

    result = await with_auth_recovery(_create_manual_account())

    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("updating account")
async def update_account(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    account_id: str,
    account_name: Optional[str] = None,
    account_balance: Optional[float] = None,
    account_type: Optional[str] = None,
    account_sub_type: Optional[str] = None,
    include_in_net_worth: Optional[bool] = None,
    hide_from_summary_list: Optional[bool] = None,
    hide_transactions_from_reports: Optional[bool] = None,
) -> str:
    """
    Update an existing account in Monarch Money.

    Args:
        account_id: The ID of the account to update
        account_name: New account name
        account_balance: New account balance
        account_type: New account type
        account_sub_type: New account sub-type
        include_in_net_worth: Whether to include in net worth
        hide_from_summary_list: Whether to hide from summary list
        hide_transactions_from_reports: Whether to hide transactions from reports
    """

    async def _update_account():
        client = await _get_monarch_client()
        update_data = {"account_id": account_id}
        if account_name is not None:
            update_data["account_name"] = account_name
        if account_balance is not None:
            update_data["account_balance"] = account_balance
        if account_type is not None:
            update_data["account_type"] = account_type
        if account_sub_type is not None:
            update_data["account_sub_type"] = account_sub_type
        if include_in_net_worth is not None:
            update_data["include_in_net_worth"] = include_in_net_worth
        if hide_from_summary_list is not None:
            update_data["hide_from_summary_list"] = hide_from_summary_list
        if hide_transactions_from_reports is not None:
            update_data["hide_transactions_from_reports"] = hide_transactions_from_reports
        return await client.update_account(**update_data)

    result = await with_auth_recovery(_update_account())

    return json.dumps(result, indent=2, default=str)


# ── Phase 4: Analytics & history tools ────────────────────────────────


@mcp.tool()
@_handle_mcp_errors("getting account history")
async def get_account_history(account_id: str) -> str:
    """
    Get historical balance snapshots for an account.

    Args:
        account_id: The ID of the account
    """

    async def _get_account_history():
        client = await _get_monarch_client()
        return await client.get_account_history(account_id)

    history = await with_auth_recovery(_get_account_history())

    return json.dumps(history, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting recent account balances")
async def get_recent_account_balances(start_date: Optional[str] = None) -> str:
    """
    Get daily balance for all accounts from a start date.

    Args:
        start_date: Start date in YYYY-MM-DD format (optional)
    """

    async def _get_recent_account_balances():
        client = await _get_monarch_client()
        kwargs = {}
        if start_date is not None:
            kwargs["start_date"] = start_date
        return await client.get_recent_account_balances(**kwargs)

    balances = await with_auth_recovery(_get_recent_account_balances())

    return json.dumps(balances, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting account snapshots by type")
async def get_account_snapshots_by_type(start_date: str, timeframe: str) -> str:
    """
    Get net value snapshots grouped by account type.

    Args:
        start_date: Start date in YYYY-MM-DD format
        timeframe: Aggregation period - "month" or "year"
    """
    if timeframe not in ("month", "year"):
        return json.dumps(
            {"error": "timeframe must be 'month' or 'year'."},
            indent=2,
        )

    async def _get_account_snapshots_by_type():
        client = await _get_monarch_client()
        return await client.get_account_snapshots_by_type(start_date, timeframe)

    snapshots = await with_auth_recovery(_get_account_snapshots_by_type())

    return json.dumps(snapshots, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting aggregate snapshots")
async def get_aggregate_snapshots(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    account_type: Optional[str] = None,
) -> str:
    """
    Get daily aggregate net value of all accounts.

    Args:
        start_date: Start date in YYYY-MM-DD format
        end_date: End date in YYYY-MM-DD format
        account_type: Filter by account type (optional)
    """

    async def _get_aggregate_snapshots():
        client = await _get_monarch_client()
        kwargs = {}
        if start_date is not None:
            kwargs["start_date"] = start_date
        if end_date is not None:
            kwargs["end_date"] = end_date
        if account_type is not None:
            kwargs["account_type"] = account_type
        return await client.get_aggregate_snapshots(**kwargs)

    snapshots = await with_auth_recovery(_get_aggregate_snapshots())

    return json.dumps(snapshots, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting account type options")
async def get_account_type_options() -> str:
    """Get available account types and sub-types for creating manual accounts."""

    async def _get_account_type_options():
        client = await _get_monarch_client()
        return await client.get_account_type_options()

    options = await with_auth_recovery(_get_account_type_options())

    return json.dumps(options, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting credit history")
async def get_credit_history() -> str:
    """Get credit score history and related details."""

    async def _get_credit_history():
        client = await _get_monarch_client()
        return await client.get_credit_history()

    history = await with_auth_recovery(_get_credit_history())

    return json.dumps(history, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("deleting account")
async def delete_account(account_id: str) -> str:
    """
    Delete an account from Monarch Money. This action is irreversible.

    Args:
        account_id: The ID of the account to delete
    """

    async def _delete_account():
        client = await _get_monarch_client()
        return await client.delete_account(account_id)

    result = await with_auth_recovery(_delete_account())

    return json.dumps(
        {"deleted": True, "account_id": account_id, "result": result},
        indent=2,
        default=str,
    )


# ── Account data transfer (Monarch "Transfer data" tool) ──────────────

@mcp.tool()
@_handle_mcp_errors("getting account transfer eligibility")
async def get_account_transfer_eligibility(account_ids: List[str]) -> str:
    """
    Check whether Monarch allows transferring data between the given accounts.

    Args:
        account_ids: Account IDs to check (normally [old_account_id, new_account_id])
    """

    async def _eligibility():
        client = await _get_monarch_client()
        return await account_transfer.fetch_eligibility(client, account_ids)

    result = await with_auth_recovery(_eligibility())
    return json.dumps(result, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("previewing account data transfer")
async def preview_account_data_transfer(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    from_account_id: str,
    to_account_id: str,
    transfer_transactions: bool = True,
    transactions_start_date: Optional[str] = None,
    transactions_end_date: Optional[str] = None,
    transfer_balances: bool = True,
    balances_start_date: Optional[str] = None,
    balances_end_date: Optional[str] = None,
    include_window_transactions: bool = False,
    include_preview_snapshots: bool = False,
) -> str:
    """
    Preview moving transaction/balance history from an old account to a new one
    (Monarch's "Transfer data" tool). Read-only; nothing is changed.

    Unset dates default to Monarch's recommended dates. Transactions and
    balances on/before the end date are moved; the destination's own data in
    that range is deleted; data after the end date stays on the destination.

    The response's ``transfer_input`` and ``expected_counts`` are the exact
    arguments ``transfer_account_data`` requires.

    Args:
        from_account_id: Old account to move data from (it will be hidden)
        to_account_id: New account to move data to
        transfer_transactions: Whether to move transactions
        transactions_start_date: Earliest transaction date to move (YYYY-MM-DD)
        transactions_end_date: Transaction cutover date (YYYY-MM-DD)
        transfer_balances: Whether to move balance history
        balances_start_date: Earliest balance date to move (YYYY-MM-DD)
        balances_end_date: Balance cutover date (YYYY-MM-DD)
        include_window_transactions: Include transactions near the cutover
        include_preview_snapshots: Include the resulting balance series
    """

    async def _preview():
        client = await _get_monarch_client()
        return await account_transfer.build_transfer_preview(
            client,
            from_account_id=from_account_id,
            to_account_id=to_account_id,
            transfer_transactions=transfer_transactions,
            transactions_start_date=transactions_start_date,
            transactions_end_date=transactions_end_date,
            transfer_balances=transfer_balances,
            balances_start_date=balances_start_date,
            balances_end_date=balances_end_date,
            include_window_transactions=include_window_transactions,
            include_preview_snapshots=include_preview_snapshots,
        )

    preview = await with_auth_recovery(_preview())
    return json.dumps(preview, indent=2, default=str)


@mcp.tool()
@_handle_mcp_errors("getting account data transfer status")
async def get_account_data_transfer_status(
    from_account_id: Optional[str] = None,
    transfer_request_id: Optional[str] = None,
) -> str:
    """
    Check an account data transfer: whether one is running for an account
    and/or the final result of a transfer request.

    Args:
        from_account_id: Source account to check for an in-progress transfer
        transfer_request_id: ID returned by transfer_account_data
    """
    if not from_account_id and not transfer_request_id:
        raise RuntimeError("Provide from_account_id and/or transfer_request_id")

    async def _status():
        client = await _get_monarch_client()
        out: Dict[str, Any] = {}
        if from_account_id:
            out["status"] = await account_transfer.fetch_transfer_status(
                client, from_account_id
            )
        if transfer_request_id:
            out["result"] = await account_transfer.fetch_transfer_result(
                client, transfer_request_id
            )
        return out

    result = await with_auth_recovery(_status())
    return json.dumps(result, indent=2, default=str)


def _check_transfer_accounts(
    preview: Dict[str, Any], from_account_id: str, to_account_id: str
) -> Optional[Dict[str, Any]]:
    for key, account_id in (
        ("from_account", from_account_id),
        ("to_account", to_account_id),
    ):
        account = preview.get(key)
        if not isinstance(account, dict) or account.get("id") != account_id:
            return {"started": False, "reason": f"Could not verify {key}"}
    eligibility = preview.get("eligibility")
    if not isinstance(eligibility, dict) or eligibility.get("canTransfer") is not True:
        return {
            "started": False,
            "reason": "Monarch did not confirm the transfer is allowed",
            "eligibility": eligibility,
        }
    return None


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("transferring account data")
async def transfer_account_data(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    from_account_id: str,
    to_account_id: str,
    expected_from_transaction_count: int,
    expected_to_transaction_count: int,
    expected_balance_snapshot_count: int,
    expected_to_balance_snapshot_count: int,
    transfer_transactions: bool = True,
    transactions_start_date: Optional[str] = None,
    transactions_end_date: Optional[str] = None,
    transfer_balances: bool = True,
    balances_start_date: Optional[str] = None,
    balances_end_date: Optional[str] = None,
    cleanup_from_account: bool = True,
    wait_seconds: int = 120,
) -> str:
    """
    Move transaction/balance history from an old account to a new one using
    Monarch's "Transfer data" tool. IRREVERSIBLE: overlapping destination
    data on/before the cutover is deleted, and Monarch has no undo — take a
    backup first.

    Always call preview_account_data_transfer first and pass its
    ``transfer_input`` values and ``expected_counts`` here. The preview is
    re-run immediately before transferring and the call aborts if any count
    changed or Monarch reports the accounts as ineligible.

    Args:
        from_account_id: Old account to move data from
        to_account_id: New account to move data to
        expected_from_transaction_count: expected_counts.from_account_transaction_count
        expected_to_transaction_count: expected_counts.to_account_transaction_count
        expected_balance_snapshot_count: expected_counts.balance_snapshot_count
        expected_to_balance_snapshot_count: expected_counts.to_account_balance_snapshot_count
        transfer_transactions: Whether to move transactions
        transactions_start_date: transfer_input.transactions_start_date
        transactions_end_date: transfer_input.transactions_end_date
        transfer_balances: Whether to move balance history
        balances_start_date: transfer_input.balances_start_date
        balances_end_date: transfer_input.balances_end_date
        cleanup_from_account: Hide the old account afterwards (web app default)
        wait_seconds: How long to poll for completion (0 = return immediately)
    """
    if not transfer_transactions and not transfer_balances:
        raise RuntimeError("Nothing to transfer: enable transactions and/or balances")
    if not from_account_id or not to_account_id or from_account_id == to_account_id:
        raise RuntimeError("Source and destination must be different, non-empty account IDs")
    if transfer_transactions and not (transactions_start_date and transactions_end_date):
        raise RuntimeError("Provide both transaction dates from the reviewed preview")
    if transfer_balances and not (balances_start_date and balances_end_date):
        raise RuntimeError("Provide both balance dates from the reviewed preview")

    expected = {
        "from_account_transaction_count": expected_from_transaction_count,
        "to_account_transaction_count": expected_to_transaction_count,
        "balance_snapshot_count": expected_balance_snapshot_count,
        "to_account_balance_snapshot_count": expected_to_balance_snapshot_count,
    }
    if any(count < 0 for count in expected.values()):
        raise RuntimeError("Expected preview counts cannot be negative")

    async def _transfer():
        client = await _get_monarch_client()

        status = await account_transfer.fetch_transfer_status(client, from_account_id)
        if not isinstance(status, dict) or status.get("inProgress") is not False:
            return {
                "started": False,
                "reason": (
                    "A transfer from this account is already in progress"
                    if isinstance(status, dict) and status.get("inProgress") is True
                    else "Could not verify that no transfer is in progress"
                ),
            }

        preview = await account_transfer.build_transfer_preview(
            client,
            from_account_id=from_account_id,
            to_account_id=to_account_id,
            transfer_transactions=transfer_transactions,
            transactions_start_date=transactions_start_date,
            transactions_end_date=transactions_end_date,
            transfer_balances=transfer_balances,
            balances_start_date=balances_start_date,
            balances_end_date=balances_end_date,
        )
        account_error = _check_transfer_accounts(preview, from_account_id, to_account_id)
        if account_error:
            return account_error
        if preview["expected_counts"] != expected:
            return {
                "started": False,
                "reason": "Preview counts changed; re-run preview_account_data_transfer and review",
                "expected_counts": expected,
                "current_counts": preview["expected_counts"],
            }
        transfer_input = preview["transfer_input"]
        if (
            transfer_input["transfer_transactions"] != transfer_transactions
            or transfer_input["transfer_balances"] != transfer_balances
        ):
            return {
                "started": False,
                "reason": "Requested data type has nothing to transfer",
                "warnings": preview["warnings"],
            }

        mutation_input = account_transfer.build_mutation_input(
            transfer_input, expected, cleanup_from_account
        )
        try:
            started = await account_transfer.execute_transfer(client, mutation_input)
        except (TransportError, OSError, asyncio.TimeoutError) as exc:
            raise RuntimeError(
                "The transfer request may have been submitted, but its outcome is unknown. "
                "Check the account and transfer status before retrying."
            ) from exc
        if started.get("errors"):
            return {"started": False, "errors": started["errors"], "input": mutation_input}

        request_id = started.get("transferRequestId")
        if not isinstance(request_id, str) or not request_id:
            raise RuntimeError(
                "Monarch returned no transfer request ID; the outcome is unknown. "
                "Check the account and transfer status before retrying."
            )
        out: Dict[str, Any] = {
            "started": True,
            "transfer_request_id": request_id,
            "input": mutation_input,
        }
        deadline = asyncio.get_running_loop().time() + max(wait_seconds, 0)
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(3)
            try:
                result = await account_transfer.fetch_transfer_result(client, request_id)
            except (TransportError, OSError, asyncio.TimeoutError) as exc:
                logger.warning("Could not check transfer %s: %s", request_id, exc)
                out["result"] = None
                out["note"] = "Could not check the result; poll this request ID before retrying"
                out["poll_error"] = str(exc)
                break
            if result and result.get("success") is not None:
                out["result"] = result
                break
        else:
            out["result"] = None
            out["note"] = "Result not yet confirmed; poll get_account_data_transfer_status"
        return out

    result = await with_auth_recovery(_transfer())
    return json.dumps(result, indent=2, default=str)


@mcp.tool(enabled=_WRITE_ENABLED)
@_handle_mcp_errors("uploading account balance history")
async def upload_account_balance_history(
    account_id: str,
    balances: List[Dict[str, Any]],
    wait_seconds: int = 60,
) -> str:
    """
    Upload daily balance history for an account (Monarch's balance-history
    CSV import). Existing snapshots on the uploaded dates are overwritten.

    Args:
        account_id: Account to apply the balances to
        balances: List of {"date": "YYYY-MM-DD", "amount": float}
        wait_seconds: How long to wait for Monarch to finish parsing
    """
    if not balances:
        raise RuntimeError("balances cannot be empty")
    rows = []
    for item in balances:
        try:
            rows.append(
                BalanceHistoryRow(
                    date=datetime.strptime(str(item["date"]), "%Y-%m-%d"),
                    amount=float(item["amount"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"Invalid balance row {item!r}: {exc}") from exc

    async def _upload():
        client = await _get_monarch_client()
        return await client.upload_account_balance_history(
            account_id, rows, timeout=max(wait_seconds, 1)
        )

    completed = await with_auth_recovery(_upload())
    return json.dumps(
        {"account_id": account_id, "rows": len(rows), "completed": bool(completed)},
        indent=2,
    )


def main():
    """Main entry point for the server."""
    mode = "read-write" if _WRITE_ENABLED else "read-only"
    logger.info("Starting Monarch Money MCP Server (%s mode)...", mode)

    # Auto-trigger browser authentication if no credentials are available
    trigger_auth_flow()

    try:
        mcp.run()
    except Exception as e:  # pylint: disable=broad-exception-caught
        logger.error("Failed to run server: %s", e)
        raise


# Export for mcp run
app = mcp

if __name__ == "__main__":
    main()
