"""The wwft MCP server over stdio. Every tool except the setup ones refuses until setup is done."""

from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from wwft import __version__
from wwft.claims import Claim
from wwft.onboarding import USER_ERRORS, check_claims, import_resume, setup_guide, status
from wwft.settings import SettingError, mark_setup_complete, open_store, set_setting, setup_complete

ALWAYS_ALLOWED = frozenset({"setup", "update_preferences", "status"})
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
            for name, value in (answers or {}).items():
                set_setting(store, name, value, "user")
            mark_setup_complete(store.conn)
            return {**status(store), "rejected_claims": rejected}
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def update_preferences(field: str, value: Any) -> dict[str, Any]:
    """Change one setting (null marks it unknown). Every change is logged with its date."""
    try:
        with open_store() as store:
            return {"field": field, "value": set_setting(store, field, value, "user")}
    except USER_ERRORS as exc:
        raise ToolError(str(exc)) from exc


def setup_status() -> dict[str, Any]:
    """Whether setup is complete, which settings are still unknown, and which API keys are configured."""
    with open_store() as store:
        return status(store)


def build_server() -> MCPServer:
    server = MCPServer("wwft", version=__version__, middleware=[setup_gate])
    server.add_tool(setup)
    server.add_tool(update_preferences)
    server.add_tool(setup_status, name="status")
    return server
