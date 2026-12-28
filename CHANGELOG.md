# Changelog

All notable changes to wwft. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.2] - 2026-12-28

### Changed

- A remote job that hires in a country outside your markets is set aside as "hires in <country>",
  whatever your `work_rights`: its location, its source or its ad's text says so ("must be based in
  Spain"). `remote.named_country: ignore` brings back the old reading of the stated region alone.
- A wider region (EU, EMEA, Worldwide) must cover one of your markets as well as your `work_rights`.
- An ad's "Location:" line, lists of places and more wordings of where you must live are read.
- Remote Lever jobs show all their locations, and a Greenhouse location that says remote sets the
  work mode.

### Fixed

- Arbeitnow jobs have the country their ad names, no longer always Germany.

## [0.1.1] - 2026-12-24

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
- Market API 1.1: a pack may list `renewal_words`, `home_words`, `office_words` and
  `own_hiring_phrases`; packs for 1.0 still load.
- Structured pay stores its period (year, month or unknown); search rows state it when known. Lever
  monthly pay and Jooble pay are now kept; Jooble pay keeps the unit its text states.

### Changed

- The Italy pack moved to its own plugin, wwft-market-it: after upgrading, run `wwft market add it`.
- Installed with `uv tool install`, `wwft market|source add|remove` print the
  `uv tool install --force ... --with ...` command to run; `uv tool upgrade` keeps those plugins.
- `wwft init` asks locations and markets before role families, which come from the chosen markets,
  and says what Enter keeps.
- `wwft init` under uv stops after printing a market pack's install command: run it, then
  `wwft init` again.
- A feed source whose fetch fails or is rate limited still shows the jobs of its last fetch, with when
  they were fetched, if that was within 24 hours.
- `markets` can't be set empty.
- The guides to writing a source and a market pack moved to `docs/`.
- The contract filter acts on permanent, and the work mode filter on hybrid read from the ad's
  wording: the labelled set now measures both.

### Fixed

- HTML resumes keep every section.
- Adzuna, Arbeitnow and Remotive report a 429 as rate limited, not failed.
- A bad layer in a settings answer key is refused, and setup still completes.
- `status`, `list_saved_searches`, `list_profiles` and `get_job` answer user errors as tool errors.
- `undo_change` checks and writes under one lock.
- A renewal is a conversion prospect only when permanent wording follows it in its clause and it
  is not negated; the contract renewed stays the one offered.
- A sentence offering home, office or hybrid work as alternatives reads as remote.
- An agency post that hires for the agency itself, with no client cue, names the agency as the
  employer.
- Stored jobs pick up the new work-mode and contract readings when their source is fetched again.
- Pay with no stated unit (Adzuna, Jooble) is never compared with the salary floor, also once an
  ATS copy of the job merges in; a job's pay, currency and period come from one listing.

### Removed

- The trafilatura and urllib3 dependencies.
