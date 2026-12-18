"""Command line: `wwft init`, `set FIELD VALUE`, `undo ID`, `market`, `source`, and `serve` (the default)."""

import argparse
import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from wwft import __version__, embeddings, esco, lists, markets, plugins
from wwft.claims import Claim
from wwft.extract import extract_claims
from wwft.lists import ListChange
from wwft.messages import t
from wwft.onboarding import (
    RESUME_FIELDS,
    USER_ERRORS,
    check_claims,
    derive_markets,
    import_resume,
    work_rights_from_locations,
)
from wwft.packs import RoleFamily, all_families, installed_ids
from wwft.resume import ResumeError
from wwft.server import build_server
from wwft.settings import (
    ALIASES,
    SETTINGS,
    Change,
    SettingError,
    Source,
    Store,
    active_packs,
    current,
    groups,
    keys_configured,
    mark_setup_complete,
    open_store,
    parse_text,
    set_setting,
    taxonomy_packs,
    undo_change,
    unknown_fields,
)
from wwft.sources import packages


def _show(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(_show(item) for item in value)
    if isinstance(value, dict):
        return " ".join(str(item) for item in value.values())
    return str(value)


def _ask(prompt: str) -> str:
    return input(prompt).strip()


@dataclass(frozen=True)
class Proposal:
    """A value Enter accepts, where it came from, and the line that explains it."""

    value: Any
    source: Source
    evidence: list[str]
    why: str


def _from_resume(claim: Claim | None) -> Proposal | None:
    if claim is None:
        return None
    why = "the resume says " + "; ".join(f'"{quote}"' for quote in claim.quotes)
    return Proposal(claim.value, "resume", claim.quotes, why)


def _ask_setting(store: Store, name: str, proposal: Proposal | None) -> None:
    spec = SETTINGS[name]
    default = proposal.value if proposal else current(store.conn, name)
    if proposal:
        print(f"\n{name}: {proposal.why}")
    shown = f" [{_show(default)}] (Enter keeps it)" if default is not None else " [unknown]"
    while True:
        answer = _ask(f"{name} ({spec.help}){shown}: ")
        try:
            if answer:
                if name == "markets":
                    _offer_install(parse_text(name, answer))
                set_setting(store, name, parse_text(name, answer), "user")
            elif proposal:
                set_setting(store, name, proposal.value, proposal.source, proposal.evidence)
            return
        except SettingError as exc:
            print(f"  {exc}")


def _offer_install(chosen: list[str]) -> None:
    """Offer to install each chosen official pack that isn't installed; nothing installs without a yes."""
    for market in chosen:
        if market in installed_ids() or market not in markets.MARKETS.official:
            continue
        print(t("cli.market_missing", "The {market} market pack is not installed.", market=market))
        if _ask(f"Install it now (wwft market add {market})? [y/N]: ").lower() in ("y", "yes"):
            _add(markets.MARKETS, market)


def _ask_blacklist(store: Store) -> None:
    how = "write entries per kind and separate kinds with ;, e.g. company: Acme, Beta; keyword: gambling"
    while answer := _ask(f"Companies, platforms or keywords to set aside ({how}; Enter to skip): "):
        try:
            changes = [
                ListChange.model_validate(
                    {"which": "blacklist", "action": "add", "kind": kind, "value": value}
                )
                for kind, values in groups(how)(answer).items()
                for value in values
            ]
        except (SettingError, ValidationError):
            print(f"  {how}")
            continue
        for change in changes:
            try:
                lists.update_list(store, change)
            except SettingError as exc:
                print(f"  {exc}")
        return


def _ask_resume(store: Store) -> str:
    while True:
        source = _ask("Resume file (PDF, DOCX, Markdown) or URL: ")
        try:
            return import_resume(store, source).text
        except ResumeError as exc:
            print(f"  {exc}")


def _ask_key(store: Store, name: str) -> None:
    configured = keys_configured(store.paths)[name]
    answer = _ask(f"{SETTINGS[name].help}{' [configured]' if configured else ''} (Enter to skip): ")
    if answer:
        set_setting(store, name, answer, "user")


def build_packs(store: Store) -> None:
    for pack in active_packs(store.conn):
        print(f"\nBuilding the {pack.name} pack from ESCO (a few minutes, once)...")
        try:
            built = asyncio.run(esco.build_pack(pack))
        except esco.ESCO_ERRORS as exc:
            print(f"  ESCO is not reachable ({type(exc).__name__}): the pack has no occupation labels yet.")
            print("  Role matching uses wwft's own family names until `wwft pack build` works.")
            continue
        found, skipped = built["occupations"], built["skipped"]
        print(f"  {found} occupations ({skipped} skipped by ESCO errors). ESCO, © European Union.")


def _warm_up_model(store: Store) -> None:
    name = current(store.conn, "ranking.embedding_model")
    if name == embeddings.OFF:
        return
    print(f"\nLoading the ranking model {name} (downloads once)...")
    try:
        embeddings.encode(name, store.paths.cache_dir, ["warm up"])
    except embeddings.MODEL_ERRORS as exc:
        print(f"  could not load it ({type(exc).__name__}); searches will rank by skills and date")


def _resume_claims(store: Store, text: str) -> tuple[dict[str, Claim], list[RoleFamily]]:
    families = all_families(taxonomy_packs(store.conn))
    accepted, _ = check_claims(extract_claims(text, families), text)
    return {claim.field: claim for claim in accepted}, families


def init(store: Store) -> None:
    text = _ask_resume(store)
    claims, _ = _resume_claims(store, text)
    _ask_setting(store, "locations", _from_resume(claims.get("locations")))
    if derive_markets(store):
        print("\nYour locations suggest these markets; press Enter to confirm or change them.")
    _ask_setting(store, "markets", None)
    claims, families = _resume_claims(store, text)  # role families come from the markets just chosen
    print("\nRole families you can choose from: " + ", ".join(family.id for family in families))
    for name in RESUME_FIELDS:
        if name != "locations":
            _ask_setting(store, name, _from_resume(claims.get(name)))
    rights, places = work_rights_from_locations(store.conn)
    why = f"your locations ({', '.join(places)}) suggest it; press Enter only if it is right"
    _ask_setting(store, "work_rights", Proposal(rights, "user", places, why) if rights else None)
    _ask_blacklist(store)
    print("\nJob board keys (free; press Enter to skip a board):")
    print("- Adzuna: sign up at developer.adzuna.com and copy the app id and app key from your dashboard.")
    print("- Jooble: fill in the API form on it.jooble.org; the key comes by email (100 requests a day).")
    for name, spec in SETTINGS.items():
        if spec.secret:
            _ask_key(store, name)
    build_packs(store)
    _warm_up_model(store)
    mark_setup_complete(store.conn)
    unknown = unknown_fields(store.conn)
    print("\nSetup complete." + (f" Still unknown: {', '.join(unknown)}." if unknown else ""))
    print("Change anything later with `wwft set FIELD VALUE` or by asking Claude.")


def _print_change(change: Change) -> None:
    shown = "unknown" if change.value is None else _show(change.value)
    line = "{field} = {value}  (change {change_id}; `wwft undo {change_id}` reverts it)"
    print(t("cli.changed", line, field=change.field, value=shown, change_id=change.change_id))
    for mode, count in change.effect.get("retagged", {}).items():
        print(t("cli.retagged", "  {count} stored jobs now {mode}", count=count, mode=mode))


def _add(kind: plugins.Kind, target: str) -> int:
    """Install one package and say which ids it added."""
    code, added = plugins.add(kind, target)
    if code != 0:
        return code
    if not added:
        line = "installed, but it registers no new {group} entry: not a wwft {noun}, or not a newer one"
        print(t("cli.plugin_none", line, group=kind.group, noun=kind.noun))
        return code
    line = "{noun}s added: {ids}. {enable}; restart a running wwft server to see them."
    print(t("cli.plugin_added", line, noun=kind.noun, ids=", ".join(added), enable=kind.enable))
    return code


def _print_installed(found: dict[str, list[dict[str, Any]]], what: Callable[[dict[str, Any]], str]) -> None:
    for item in found["installed"]:
        state = ("  active" if item["active"] else "  installed") if "active" in item else ""
        print(f"{item['id']}  " + (f"broken: {item['broken']}" if "broken" in item else what(item)) + state)
    for item in found["available"]:
        print(f"{item['id']}  not installed: {item['install']}")


def market(store: Store, args: argparse.Namespace) -> int:
    if args.action == "list":
        found = markets.list_markets(store.conn)
        _print_installed(found, lambda pack: f"{pack['name']} ({pack['country']})")
        return 0
    if args.action == "add":
        return _add(markets.MARKETS, args.repository)
    return markets.remove(store.conn, args.id)


def source(args: argparse.Namespace) -> int:
    if args.action == "list":
        _print_installed(packages.list_installed(), lambda s: f"{s['name']}  {s['origin']} {s['version']}")
        return 0
    if args.action == "add":
        return _add(packages.SOURCES, args.repository)
    return packages.remove(args.id)


def version_line() -> str:
    """Odd minors (0.1, 0.3...) are experimental releases."""
    experimental = int(__version__.split(".")[1]) % 2
    return f"wwft {__version__}" + (" (experimental)" if experimental else "")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wwft", description="Will Work For Tokens: job-search MCP server.")
    parser.add_argument("--version", action="version", version=version_line())
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the MCP server over stdio (the default)")
    commands.add_parser("init", help="import your resume and set your preferences")
    set_cmd = commands.add_parser("set", help="change one setting; 'unknown' clears it")
    set_cmd.add_argument("field", choices=[*SETTINGS, *ALIASES])
    set_cmd.add_argument("value")
    undo_cmd = commands.add_parser("undo", help="undo one logged settings change")
    undo_cmd.add_argument("change_id", type=int)
    pack_cmd = commands.add_parser("pack", help="market packs")
    pack_cmd.add_argument("action", choices=["build"], help="fetch ESCO occupation labels for your markets")
    _plugin_commands(commands, markets.MARKETS, "installed packs, whether active, and official ones to add")
    _plugin_commands(commands, packages.SOURCES, "installed sources and official ones to add")
    return parser


def _plugin_commands(commands: Any, kind: plugins.Kind, listing: str) -> None:
    actions = commands.add_parser(kind.command, help=f"list, install or remove {kind.noun}s").add_subparsers(
        dest="action", required=True
    )
    actions.add_parser("list", help=listing)
    add = actions.add_parser("add", help=f"install a {kind.noun} by official id or git repository")
    add.add_argument(
        "repository",
        help="official id, or https://, git+https:// or git+ssh:// address, optionally @tag or @branch",
    )
    remove = actions.add_parser("remove", help=f"uninstall a {kind.noun} wwft does not depend on")
    remove.add_argument("id", help=f"{kind.noun} id")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command in (None, "serve"):
        build_server().run("stdio")
        return 0
    try:
        with open_store() as store:
            if args.command == "init":
                init(store)
            elif args.command == "pack":
                build_packs(store)
            elif args.command == "market":
                return market(store, args)
            elif args.command == "source":
                return source(args)
            elif args.command == "undo":
                _print_change(undo_change(store, args.change_id))
            else:
                _print_change(set_setting(store, args.field, parse_text(args.field, args.value), "user"))
    except USER_ERRORS as exc:
        print(f"wwft: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nwwft: cancelled", file=sys.stderr)
        return 1
    return 0
