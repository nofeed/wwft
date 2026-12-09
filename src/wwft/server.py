"""The wwft MCP server over stdio. Every tool except the setup ones refuses until setup is done."""

import logging
from dataclasses import asdict
from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from wwft import __version__, jobs
from wwft.claims import Claim
from wwft.contracts import SearchFilters
from wwft.onboarding import (
    USER_ERRORS,
    check_claims,
    derive_markets,
    import_resume,
    setup_guide,
    status,
    work_rights_from_locations,
)
from wwft.search import plan
from wwft.search import search_jobs as run_search
from wwft.settings import (
    SettingError,
    active_packs,
    mark_setup_complete,
    open_store,
    set_setting,
    setup_complete,
    undo_change,
)

ALWAYS_ALLOWED = frozenset({"setup", "update_preferences", "undo_change", "status"})
SETUP_REQUIRED = "wwft is not set up yet: run `wwft init` in a terminal, or call the `setup` tool."
CLAIM_INSTRUCTIONS = (
    "Read resume_text and call setup again with the same resume and `claims`: one per setting the resume "
    "states outright, each with `quotes` copied verbatim from the resume. Do not infer anything it does not "
    "say; claims whose quotes are not in the resume are rejected. Put what the user tells you in `answers`."
)


async def setup_gate(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
    tool = (ctx.params or {}).get("name")
    if ctx.method == "tools/call" and tool not in ALWAYS_ALLOWED:
        with open_store() as store:
            done = setup_complete(store.conn)
        if not done:
            return CallToolResult(is_error=True, content=[TextContent(type="text", text=SETUP_REQUIRED)])
    return await call_next(ctx)


def setup(
    resume: str, claims: list[Claim] | None = None, answers: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Import a resume (file path or URL; LinkedIn URLs are refused) and save preferences.

    Call it first with only `resume`: it returns the resume text and the settings to fill. Then call it
    again with `claims` for what the resume states and `answers` for what the user said. Settings left
    out stay "unknown"; the result lists them so you can ask the user.
    """
    try:
        with open_store() as store:
            text = import_resume(store, resume).text
            if claims is None:
                return {"resume_text": text, **setup_guide(store), "instructions": CLAIM_INSTRUCTIONS}
            accepted, rejected = check_claims(claims, text)
            for claim in accepted:
                try:
                    set_setting(store, claim.field, claim.value, "resume", claim.quotes)
                except SettingError:
                    rejected.append(claim.field)
            rejected_answers = {}
            for name, value in (answers or {}).items():
                try:
                    set_setting(store, name, value, "user")
                except SettingError as exc:
                    rejected_answers[name] = str(exc)
            derived = derive_markets(store)
            rights, places = work_rights_from_locations(store.conn)
            mark_setup_complete(store.conn)
            confirm = {
                "confirm_markets": f"Set from your locations: {', '.join(derived)}. Ask the user to confirm."
            }
            propose = {
                "propose_work_rights": (
                    f"Your locations ({', '.join(places)}) suggest work_rights {', '.join(rights)}. Ask the "
                    "user, then set it with update_preferences; it is never set without them."
                )
            }
            return {
                **status(store),
                "rejected_claims": rejected,
                "rejected_answers": rejected_answers,
                **(confirm if derived else {}),
                **(propose if rights else {}),
            }
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def update_preferences(field: str, value: Any) -> dict[str, Any]:
    """Change one setting (null marks it unknown). Every change is logged and can be undone with
    undo_change; the result says what the change did to stored jobs, if anything."""
    try:
        with open_store() as store:
            return asdict(set_setting(store, field, value, "user"))
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def undo_change_tool(change_id: int) -> dict[str, Any]:
    """Undo one logged settings change (its id comes from update_preferences or a search's `changes`),
    restoring the value it replaced. The undo is logged as a change too."""
    try:
        with open_store() as store:
            return asdict(undo_change(store, change_id))
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def setup_status() -> dict[str, Any]:
    """Whether setup is complete, which settings are still unknown, and which API keys are configured."""
    with open_store() as store:
        return status(store)


async def search_jobs(filters: SearchFilters | None = None) -> dict[str, Any]:
    """Search every active job source at once; omitted filters default to your saved preferences.

    Returns compact rows (use get_job for the full description), how many jobs were set aside and why,
    which preferences were applied, and the status of every source (fetched, cached or failed).
    """
    try:
        with open_store() as store:
            return await run_search(store, filters or SearchFilters())
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def get_job(job_id: int) -> dict[str, Any]:
    """Full detail for one job: description, salary, every source listing with its link and dates."""
    with open_store() as store:
        found = jobs.load_jobs(store.conn, {job_id})
    if not found:
        raise ToolError(f"no job with id {job_id}")
    return found[0]


def list_sources() -> dict[str, list[dict[str, Any]]]:
    """Every installed job source by country (plus remote and company boards): active, needs a key, or off
    and why, with its origin, version, legality, terms and attribution."""
    try:
        with open_store() as store:
            return plan(store, active_packs(store.conn))[1]
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def build_server() -> MCPServer:
    # httpx logs every request URL at INFO, and some sources take their API key in the URL.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    server = MCPServer("wwft", version=__version__, middleware=[setup_gate])
    server.add_tool(setup)
    server.add_tool(update_preferences)
    server.add_tool(undo_change_tool, name="undo_change")
    server.add_tool(setup_status, name="status")
    server.add_tool(search_jobs)
    server.add_tool(get_job)
    server.add_tool(list_sources)
    return server
