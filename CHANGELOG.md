# Changelog

All notable changes to wwft. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.1] - 2026-12-21

### Added

- `wwft market add|remove|list`: market packs install as plugins, by official id or git repository.
- `wwft source add|remove|list`: source plugins install from their git repository.
- Market packs declare a market API range; a pack outside it stays off and `wwft market list` says
  whether to update wwft or the pack.
- Remote: a flag for a stated time zone with little workday overlap (`remote.min_overlap_hours`, on
  by default).
- Each source credit shows next to its links.
- `wwft market list`, `wwft source list` and `wwft init` end with a link to the known plugins.
- `get_job` lists each latest search run that set the job aside, with every reason and what would
  change it.

### Changed

- The Italy pack moved to its own plugin, wwft-market-it: after upgrading, run `wwft market add it`.
- Installed with `uv tool install`, `wwft market|source add|remove` print the
  `uv tool install --force ... --with ...` command to run; `uv tool upgrade` keeps those plugins.
- `wwft init` asks locations and markets before role families, which come from the chosen markets,
  and says what Enter keeps.
- `wwft init` under uv stops after printing a market pack's install command: run it, then
  `wwft init` again.
- A feed source whose fetch fails or is rate limited still shows its stored jobs, with when they
  were fetched.
- `markets` can't be set empty.
- A Lever posting with a monthly pay range keeps it as monthly pay in its text, instead of dropping it.
- The guides to writing a source and a market pack moved to `docs/`.

### Fixed

- HTML resumes keep every section.
- Adzuna, Arbeitnow and Remotive report a 429 as rate limited, not failed.
- A bad layer in a settings answer key is refused, and setup still completes.
- `status`, `list_saved_searches`, `list_profiles` and `get_job` answer user errors as tool errors.
- `undo_change` checks and writes under one lock.

### Removed

- The trafilatura and urllib3 dependencies.
