"""Command line: `wwft init`, `wwft set FIELD VALUE`, `wwft undo ID`, and `wwft serve` (the default)."""

import argparse
import asyncio
import sys
from typing import Any

from wwft import __version__, embeddings, esco
from wwft.claims import Claim
from wwft.extract import extract_claims
from wwft.messages import t
from wwft.onboarding import RESUME_FIELDS, USER_ERRORS, check_claims, derive_markets, import_resume
from wwft.packs import all_families
from wwft.resume import ResumeError
from wwft.server import build_server
from wwft.settings import (
    ALIASES,
    SETTINGS,
    Change,
    SettingError,
    Store,
    active_packs,
    current,
    keys_configured,
    mark_setup_complete,
    open_store,
    parse_text,
    set_setting,
    taxonomy_packs,
    undo_change,
    unknown_fields,
)

# markets is asked after these, since locations suggest it; the rest are edited later with `wwft set`.
ASKED_AT_SETUP = (*RESUME_FIELDS, "deal_breakers")


def _show(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(_show(item) for item in value)
    if isinstance(value, dict):
        return " ".join(str(item) for item in value.values())
    return str(value)


def _ask(prompt: str) -> str:
    return input(prompt).strip()


def _ask_setting(store: Store, name: str, claim: Claim | None) -> None:
    spec = SETTINGS[name]
    default = claim.value if claim else current(store.conn, name)
    if claim:
        print(f"\n{name}: the resume says " + "; ".join(f'"{quote}"' for quote in claim.quotes))
    shown = f" [{_show(default)}]" if default is not None else " [unknown]"
    while True:
        answer = _ask(f"{name} ({spec.help}){shown}: ")
        try:
            if answer:
                set_setting(store, name, parse_text(name, answer), "user")
            elif claim:
                set_setting(store, name, claim.value, "resume", claim.quotes)
            return
        except SettingError as exc:
            print(f"  {exc}")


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


def init(store: Store) -> None:
    text = _ask_resume(store)
    families = all_families(taxonomy_packs(store.conn))
    accepted, _ = check_claims(extract_claims(text, families), text)
    claims = {claim.field: claim for claim in accepted}
    print("\nRole families: " + ", ".join(family.id for family in families))
    for name in ASKED_AT_SETUP:
        _ask_setting(store, name, claims.get(name))
    if derive_markets(store):
        print("\nYour locations suggest these markets; press Enter to confirm or change them.")
    _ask_setting(store, "markets", None)
    print()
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
    return parser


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
