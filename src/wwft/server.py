"""The wwft MCP server over stdio. Every tool except the setup ones refuses until setup is done."""

import logging
from dataclasses import asdict
from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from wwft import __version__, employers, jobs, saved, verify
from wwft.claims import Claim
from wwft.contracts import SearchFilters
from wwft.employers import Corrected, Resolver
from wwft.layers import GLOBAL, field_key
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
    refuse_sensitive,
    set_setting,
    setup_complete,
    undo_change,
)
from wwft.sources import installed_infos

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
                    refuse_sensitive(name)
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


def update_preferences(field: str, value: Any, layer: str = GLOBAL) -> dict[str, Any]:
    """Change one setting (null marks it unknown). `layer` is global, profile:<name> or search:<name>: a
    profile or saved search overrides the global value only while it is in use (null removes the override).
    Every change is logged and can be undone with undo_change; the result says what the change did to
    stored jobs, if anything."""
    try:
        refuse_sensitive(field)
        with open_store() as store:
            return asdict(set_setting(store, field_key(layer, field), value, "user"))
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


def save_search(name: str, filters: SearchFilters | None = None) -> dict[str, Any]:
    """Store a named search (the same filters as search_jobs; `profile` names the profile it runs under).
    Saving an existing name replaces its filters and keeps its run history."""
    try:
        with open_store() as store:
            return saved.save_search(store, name, filters or SearchFilters())
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def list_saved_searches() -> dict[str, Any]:
    """Every saved search with its stored filters."""
    with open_store() as store:
        return saved.list_saved_searches(store.conn)


def delete_saved_search(name: str) -> dict[str, Any]:
    """Delete a saved search, its run history and its settings overrides."""
    try:
        with open_store() as store:
            return saved.delete_saved_search(store, name)
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


async def run_saved_search(name: str, only_new: bool = False) -> dict[str, Any]:
    """Run a saved search under its search and profile settings. With only_new, jobs that any earlier run
    of it showed are left out (`already_seen` counts them). Only the jobs on the page returned count as shown:
    jobs on later pages (next_cursor) are not marked, so a later run may show them again."""
    try:
        with open_store() as store:
            return await saved.run_saved_search(store, name, only_new)
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def create_profile(name: str) -> dict[str, Any]:
    """Create a named profile, empty until update_preferences sets overrides with layer=profile:<name>."""
    try:
        with open_store() as store:
            return saved.create_profile(store, name)
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def list_profiles() -> dict[str, Any]:
    """Every profile and which one is active."""
    with open_store() as store:
        return saved.list_profiles(store.conn)


def set_active_profile(name: str) -> dict[str, Any]:
    """Make a profile the one every search without its own `profile` runs under."""
    try:
        with open_store() as store:
            return saved.set_active_profile(store, name)
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def get_config(profile: str | None = None, search: str | None = None) -> dict[str, Any]:
    """Every setting's effective value and the layer it comes from (default, global, profile:<name> or
    search:<name>), for the active profile or the one named, and optionally under a saved search."""
    try:
        with open_store() as store:
            return saved.get_config(store.conn, profile, search)
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def get_job(job_id: int) -> dict[str, Any]:
    """Full detail for one job: description, salary, every source listing with its link, every date
    labelled for what it is, who the employer is and how sure, and its latest verification."""
    infos = installed_infos()
    with open_store() as store:
        found = jobs.load_jobs(store.conn, {job_id})
        if not found:
            raise ToolError(f"no job with id {job_id}")
        job = found[0]
        employer = Resolver.load(store.conn, active_packs(store.conn), infos).resolve(job)
        checked = verify.stored(store.conn, {job_id}, since=None).get(job_id)
    detail = {
        "dates": [message.render() for message in jobs.dates(job, infos)],
        "employer": employer.company(),
        "employer_confidence": employer.label().render(),
        "employer_evidence": employer.how.render(),
    }
    if checked:
        detail |= {
            "verification_category": checked.label(),
            "verification_method": checked.method_text(),
            "verification_explanation": checked.explanation(),
        }
    return job | detail


def set_company(
    job_id: int, company: str, confidence: Corrected = "confirmed", reason: str = "set by the user"
) -> dict[str, Any]:
    """Record or correct the employer behind a job (from what the user says, or what the ad shows). For a
    job not posted by an agency, every job posted under the same name gets this employer too."""
    try:
        with open_store() as store:
            return employers.set_company(store, job_id, company, confidence, reason)
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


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
    server.add_tool(set_company)
    for tool in (save_search, list_saved_searches, delete_saved_search, run_saved_search):
        server.add_tool(tool)
    for tool in (create_profile, list_profiles, set_active_profile, get_config):
        server.add_tool(tool)
    server.add_tool(list_sources)
    return server
