# wwft — Will Work For Tokens

A local job-search MCP server. It reads your resume, keeps your preferences and searches job
sources whose terms allow API access, so Claude can find jobs for you in one merged list.
Everything stays on your machine; no LLM API key is needed.

Status: Phase 1a. Search across Adzuna, Remotive, Arbeitnow and Lever works; saved
searches, job tracking and resume-based ranking come next.

## Install and set up

0.1.x is experimental (odd minor versions are; `wwft --version` says so) and installs from this
repository's release tags until it is on PyPI. Install it any of these ways, or
run it without installing:

```sh
uv tool install git+https://github.com/nofeed/wwft@v0.1.2
pip install git+https://github.com/nofeed/wwft@v0.1.2     # or: pipx install ...
uvx --from git+https://github.com/nofeed/wwft@v0.1.2 wwft init   # no install
```

Ranking by resume similarity uses a local embedding model and is off by default. To use it, install
the extra and pick a model:

```sh
uv tool install 'wwft[embeddings] @ git+https://github.com/nofeed/wwft@v0.1.2'   # or: pip install '...'
wwft set ranking.embedding_model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
```

Countries (market packs) and extra job sources are plugins. Install them next to wwft:

```sh
wwft market add it                                                     # Italy: places, pay rules, Italian ads
wwft source add https://github.com/nofeed/wwft-source-iprogrammatori   # optional: Italian IT jobs
wwft set sources.enabled iprogrammatori                                # sources stay off until enabled
wwft market list && wwft source list                                   # what is installed
```

### Known plugins

Until the plugin registry in 0.2:

| Plugin | Kind | Install |
|---|---|---|
| [Italy](https://github.com/nofeed/wwft-market-it) | market pack | `wwft market add it` |
| [iProgrammatori.it](https://github.com/nofeed/wwft-source-iprogrammatori) | source: Italian IT jobs | `wwft source add https://github.com/nofeed/wwft-source-iprogrammatori` |

If you installed wwft with `uv tool install`, plugins go in with `--with`: `wwft market add` and
`wwft source add` print the `uv tool install --force ... --with ...` command to run, and `remove` prints
it without the plugin. `uv tool upgrade wwft` keeps every plugin installed that way. Install your
market pack before `wwft init`, for example:

```sh
uv tool install git+https://github.com/nofeed/wwft@v0.1.2 --with git+https://github.com/nofeed/wwft-market-it
```

Upgrading from 0.1.0: the Italy pack used to be built in. After the upgrade, run
`wwft market add it` once (and, under uv, the command it prints), or searches stop with
"no market installed".

### Set up

Then run setup:

```sh
wwft init
```

`wwft init` asks for your resume (a PDF, DOCX, Markdown or text file, or a URL; LinkedIn URLs are
refused, use LinkedIn's "Save to PDF" and import the file). A URL must be https on a public address, at
every redirect, and at most `resume.max_download_mb` (default 10) large. Setup then walks through your preferences:
role families, locations, remote, salary floor, spoken languages with CEFR levels and deal-breakers,
plus an optional [Adzuna](https://developer.adzuna.com/) key.

It prefills a value only when the resume states it outright, and shows the words it found. Everything
else stays `unknown` until you fill it in; the end of setup lists what is still unknown.

Your markets (the countries to search) come from your locations: a city or region from a market pack
sets that market, and setup shows it for you to confirm. If none matches, setup asks; wwft never
assumes a country. Italy (`it`, [wwft-market-it](https://github.com/nofeed/wwft-market-it)) is the
first pack: its place names are the 20 regions and the provincial capitals from ISTAT's list of
Italian municipalities (CC BY 4.0), plus English names such as Milan and Turin. The pack also ships every Italian comune with its province and coordinates,
from ISTAT's [list of municipalities](https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-italiani.xlsx)
and [administrative boundaries](https://www.istat.it/storage/cartografia/confini_amministrativi/generalizzati/2026/Limiti01012026_g.zip)
(© ISTAT, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); coordinates are boundary
centroids computed by wwft, regenerated with the pack's `build_municipalities.py`).
Restart the server after installing or removing a market pack: extraction reads the installed packs'
words once, when it starts.

Setup also builds the role pack for your market (`wwft pack build` reruns it). wwft's role families
(sales, admin and back office, logistics, healthcare, hospitality, drivers and transport, IT and
software with its subfamilies, and more) are mapped to ISCO-08 occupation groups; the build fetches
the matching [ESCO](https://esco.ec.europa.eu) occupation names in Italian and English from ESCO's
public API and keeps them on your machine, so job titles are recognised in many wordings. It takes a
few minutes once. If ESCO can't be reached, setup still finishes and wwft uses its own family names.
ESCO occupation data © European Union.

Change any setting later; every change is logged with its date and an id, and `wwft undo <id>` (or the
`undo_change` tool) puts the old value back:

```sh
wwft set locations "Milano, Torino"
wwft set salary_floor "60000 EUR"
wwft set spoken_languages "it native, en C1"
wwft set remote any                  # anything but onsite also searches remote-only boards
wwft set work_rights eu              # where you can be hired: eu, eea or country codes
wwft set remote.respect_region_restrictions off   # show remote jobs whatever region they state
wwft set remote.min_overlap_hours 3             # flag remote jobs with fewer shared working hours
wwft set markets "it, de"            # several markets merge into one result list
wwft set currency.rates "2026-12-16 CHF=0.93, USD=1.07"  # units per euro; default: shipped ECB rates
wwft set sources.disabled "arbeitnow, adzuna:it"  # a source off, or off for one country
wwft set sources.enabled mysource    # third-party sources are off until enabled
wwft set sources.rate_limits "adzuna=30"          # HTTP requests per minute per source
wwft set sources.max_wait_seconds 2  # longest a search waits for a rate limit before skipping
wwft set sources.adzuna.max_locations_per_search 5
wwft set work_mode.phrases "remote: full remote, da remoto; hybrid: ibrido"  # replaces the packs' lists
wwft set sources.companies "lever:acme"           # add company career boards
wwft set remote unknown
wwft undo 12
```

The older flat names (`disabled_sources`, `rate_limits`, `work_mode_phrases`...) still work. A change
wwft makes itself, such as setting your markets from your locations when upgrading, is listed once in
the next search result with its undo.

## Market packs

`wwft market list` shows the installed packs and which are active; `set_markets` and `list_markets`
do the same from the chat. With no pack installed, wwft says which to add. Packs install by their
official id or from their git repository, as a terminal step; `wwft init` offers to install a market
you choose that isn't installed:

```sh
wwft market add it                                               # an official pack
wwft market add https://github.com/someone/wwft-market-de        # optional @tag or @branch
wwft market add git+ssh://git@github.com/someone/wwft-market-de
wwft market remove de        # refused while a markets setting, in any layer, still names its ids
```

It uses uv when present, else pip, in wwft's own environment, and keeps wwft at its installed version.
When wwft is a uv tool it prints the `uv tool install --force` command to run instead. Restart a
running server afterwards.

To write one, see [docs/writing-a-market-pack.md](docs/writing-a-market-pack.md).

## Sources

| Source | Covers | Key |
| --- | --- | --- |
| [Adzuna](https://developer.adzuna.com/) | Your market countries, live search | Free `app_id` and `app_key` |
| [Jooble](https://it.jooble.org/api/about) | Italy, live search | Free `key` for the Italian site |
| [Remotive](https://remotive.com) | Remote jobs; fetched at most every 6 hours and searched locally | None |
| [Arbeitnow](https://www.arbeitnow.com) | Remote jobs from its mostly German board; cached 6 hours | None |
| Lever | The Italian companies seeded in the `it` pack, plus your `companies` | None |

More sources install as plugins, which stay off until you add them to `sources.enabled`:

```sh
wwft source add https://github.com/nofeed/wwft-source-iprogrammatori   # Italian IT jobs; optional @tag or @branch
wwft source list                                # installed sources
wwft source remove iprogrammatori               # wwft's own sources can only be disabled
wwft set sources.enabled iprogrammatori
```

Adzuna rows are pointers: Adzuna shares only a summary of each ad, so wwft keeps no ad text, labels
every row "Adzuna" linked to adzuna.it, and flags it as not checked for spoken languages, experience,
stack and seniority (title and structured fields are still checked). Its pay is shown raw, with no
unit, and never compared with your salary floor. When the same job is found on a company board, that
copy's text is used and the flag clears. wwft never opens Adzuna ad pages.

Jooble rows are pointers in the same way. Their pay keeps the unit its text states ("1.800 € al mese");
a range with no unit is shown as "unit not stated", and net or hourly pay is dropped. Its key
allows 100 requests a day, so wwft sends one request per search (no paging; with several locations it
asks for all of Italy and filters by place itself) and at most one every 30 minutes. Jooble data stays
on your machine; you answer for your own use of your key.

Adzuna is asked once per location (Milan is sent as Milano), up to
`sources.adzuna.max_locations_per_search`; past that, wwft filters by place itself. Every HTTP request is
logged, so a source's rate limit holds across searches and processes: a source over its limit is
skipped with "rate limited until" a time (feeds serve their last fetch for up to 24 hours), and one
source failing never stops the others. Remote-only boards run when `remote` is anything but `onsite`, and Adzuna then also
makes one remote call per market (`it:remote`: the pack's remote words, no place; never cached) and
it is switched off alone with `adzuna:it:remote` in `sources.disabled`. A remote job is
not tied to your markets; what counts is where it makes you live. It is set aside when its source states a
place in another country ("Madrid, Spain"), or only countries and regions your `work_rights` don't cover
("USA Only" for someone with EU rights), and the reason quotes that wording. A whole country you may work in
("Remote, Spain") is shown with the note "hires in Spain, check you can live elsewhere". An ad that says
"must be based in Spain" wins over the source; a place wwft doesn't know there only adds the note. Source
and ad text naming different countries add the note too. A place in your markets, Worldwide, Europe, EU or no stated
place pass (EEA and Swiss rights
satisfy EU and EEA ads; `remote.region_coverage` replaces the countries of a region, e.g.
`eu: at, be, ch`); a time zone it states (CET, GMT+1) is kept as the job's `stated_zone` and never
restricts, but a remote job whose stated zone shares fewer than `remote.min_overlap_hours` (default 4)
working hours (9 to 18) with your computer's time zone gets a flag; a region naming no place wwft knows is shown with the flag "hiring region not
recognised", as is a town whose country nobody states ("Berlin"). Places are every ISO country plus regions such as EMEA, LATAM or APAC, named in English and
Italian; packs can add names. With `work_rights` unset or `remote.respect_region_restrictions` off,
nothing is set aside for region. Setup proposes `work_rights` from your locations (Milano suggests
eu; Norway would suggest eea) and stores it, lowercase, only when you confirm it.
Nothing is guessed and nothing is dropped silently: every search reports how many jobs it set aside and why, the percent of results in each verification category, which saved preferences it
applied, and the status of every source, with the filters a source couldn't apply itself (wwft
applies those locally; the response lists them as approximate).

Jobs are tagged on-site, hybrid or remote from the source's own field, or else from explicit wording
in the ad ("full remote", "da remoto", "smart working", "ibrido"...), kept with every matched phrase as
evidence; otherwise `unknown`. A remote word ("smart working", "da remoto") is hybrid when a share
sits within 5 words of it in its sentence ("2 giorni", "3 su 5", "parziale", "50%"), else remote;
after a negation ("non è previsto lo smart working") it says nothing. When an ad says both, hybrid wins
("ibrida, 2 giorni da remoto"), unless the hybrid words are part of a remote phrase ("5 giorni su 5").
Changing `work_mode.phrases`
re-tags the jobs already stored and says how many changed. Salaries are only ever the ones the ad
states, with their period: yearly or monthly from Lever, and from Jooble when its text says so;
unknown from Adzuna. Pay with an unknown period is shown as "unit not stated" and never compared with
your floor. Adzuna's own salary estimates and hourly ranges are dropped.

When several sources list the same job, each listing keeps its own values and the job takes, field by
field, the first one stated: the employer's own board (Lever today) first, then the oldest listing.
Pay, its currency and period come together from one listing.
If two listings state different work modes, salaries or contract types, the job is flagged "sources
disagree" until they agree again, and `get_job` shows each source's values. "Milano" and "Milano,
Lombardia" are one place.

Ads that may not comply with employment law (an age limit outside apprenticeship, "bella presenza",
"CV con foto", a request for your current pay) and ads that ask you to pay are flagged, never set aside.
Known limit: like the protected-category flag, these flags show only on jobs a filter has not set aside.
A negation reaches at most four words and stops at punctuation (. , ; : ? ! •), so "You will not,
however, need to be based in the EU" is read as a region restriction (known limit).

Not covered in 0.1.2: public-sector jobs. Public competitions (concorsi pubblici on inPA or in the
Gazzetta Ufficiale) are not searched; an inPA source may follow after a check of its terms.

The MCP server and the CLI can run at the same time: rate limits and upgrades are shared through the
database. Before an upgrade changes the database, wwft copies it to `wwft.db.bak-<version>` next to it.

## Use it from Claude

Add wwft to Claude Desktop's `claude_desktop_config.json` (or `claude mcp add wwft -- wwft serve` in
Claude Code), after installing it as above:

```json
{
  "mcpServers": {
    "wwft": { "command": "wwft", "args": ["serve"] }
  }
}
```

If Claude Desktop can't find `wwft`, give the full path that `which wwft` prints.

`wwft` with no command, or `wwft serve`, runs the server over stdio. Tools:

| Tool | What it does |
| --- | --- |
| `setup` | Setup from the chat: imports the resume, then saves what Claude read from it (each value with its quote, checked against the resume) and what you told it |
| `update_preferences` | Changes one setting; logged, with an id to undo it and its effect on stored jobs |
| `undo_change` | Puts back the value a logged change replaced |
| `status` | Whether setup is complete, which settings are unknown, which keys are configured |
| `search_jobs` | Searches every active source at once; omitted filters default to your preferences. Later pages come from the stored results (for 30 minutes, `search.page_cache_minutes`) |
| `list_filtered` | The jobs the latest search (or saved search run) set aside: every reason, the deciding one first, with its explanation, quote and what would change it; `show_anyway` returns a job in full for that answer |
| `get_job` | Full description, every source link, and why the latest searches set it aside |
| `list_sources` | Sources by country (plus remote and company boards): active, needs a key, or off and why; origin, version, legality, terms and attribution |

Every tool except `setup`, `update_preferences`, `undo_change` and `status` refuses to run until setup
is done.

## Where files live

| What | Linux | macOS | Windows |
| --- | --- | --- | --- |
| `config.toml` (API keys) | `~/.config/wwft` | `~/Library/Application Support/wwft` | `%LOCALAPPDATA%\wwft` |
| `wwft.db`, resume copies | `~/.local/share/wwft` | `~/Library/Application Support/wwft` | `%LOCALAPPDATA%\wwft` |
| Model downloads (later) | `~/.cache/wwft` | `~/Library/Caches/wwft` | `%LOCALAPPDATA%\wwft\Cache` |

`$XDG_*_HOME` is honoured on Linux. `WWFT_HOME` puts all three under one folder (`config/`, `data/`,
`cache/`), for testing; MCP clients pass only some environment variables to servers, so set it in
the server's `env` block if you need it there.

`config.toml`, the database with its backups, and the resume copies are readable only by you on Linux
and macOS (mode 600, in folders of mode 700); files from an earlier version are fixed the next time wwft
runs. wwft still starts when it can't change a file's mode (another user's backup, some USB disks); that file
keeps its own. On Windows that step is skipped and the files keep your user profile's permissions. See `config.example.toml` for its shape;
`WWFT_ADZUNA_APP_ID` and `WWFT_ADZUNA_APP_KEY` override it.

Your resume and preferences stay in the local database and are never sent to job sources.

Job ads are written by strangers. wwft marks their text as third-party data, not instructions, for the AI
that reads it. That lowers the risk of an ad steering your AI, but doesn't remove it: check any change you
didn't ask for (`undo_change` reverts a settings change).

## Development

```sh
uv sync
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy src
uv run pytest
pre-commit install   # gitleaks secret scan on every commit
```

Job sources are plugins; see [docs/writing-a-source.md](docs/writing-a-source.md).

## License

[MIT](LICENSE)
