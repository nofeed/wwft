# wwft — Will Work For Tokens

A local job-search MCP server. It reads your resume, keeps your preferences and searches job
sources whose terms allow API access, so Claude can find jobs for you in one merged list.
Everything stays on your machine; no LLM API key is needed.

Status: Phase 1a. Search across Adzuna, Remotive, Arbeitnow and Lever career pages works; saved
searches, job tracking and resume-based ranking come next.

## Install and set up

```sh
uvx wwft init
```

`wwft init` asks for your resume (a PDF, DOCX, Markdown or text file, or a URL; LinkedIn URLs are
refused, use LinkedIn's "Save to PDF" and import the file), then walks through your preferences:
role families, locations, remote, salary floor, spoken languages with CEFR levels and deal-breakers,
plus an optional [Adzuna](https://developer.adzuna.com/) key.

It prefills a value only when the resume states it outright, and shows the words it found. Everything
else stays `unknown` until you fill it in; the end of setup lists what is still unknown.

Your markets (the countries to search) come from your locations: a city or region from a market pack
sets that market, and setup shows it for you to confirm. If none matches, setup asks; wwft never
assumes a country. Italy (`it`) is the first pack: its place names are the 20 regions and the
provincial capitals from ISTAT's list of Italian municipalities (CC BY 4.0), plus English names such
as Milan and Turin.

Setup also builds the role pack for your market (`wwft pack build` reruns it). wwft's role families
(sales, admin and back office, logistics, healthcare, hospitality, drivers and transport, IT and
software with its subfamilies, and more) are mapped to ISCO-08 occupation groups; the build fetches
the matching [ESCO](https://esco.ec.europa.eu) occupation names in Italian and English from ESCO's
public API and keeps them on your machine, so job titles are recognised in many wordings. It takes a
few minutes once. If ESCO can't be reached, setup still finishes and wwft uses its own family names.
ESCO occupation data © European Union.

Change any setting later; every change is logged with its date:

```sh
wwft set locations "Milano, Torino"
wwft set salary_floor "60000 EUR"
wwft set spoken_languages "it native, en C1"
wwft set remote any                  # remote or any also searches remote-only boards
wwft set markets it
wwft set disabled_sources "arbeitnow, adzuna:it"  # a source off, or off for one country
wwft set enabled_sources mysource    # third-party sources are off until enabled
wwft set rate_limits "adzuna=30"     # calls per minute per source
wwft set work_mode_phrases "remote: full remote, da remoto; hybrid: ibrido"  # replaces the packs' lists
wwft set companies "lever:acme"      # add company career boards
wwft set remote unknown
```

## Sources

| Source | Covers | Key |
| --- | --- | --- |
| [Adzuna](https://developer.adzuna.com/) | Your market countries, live search | Free `app_id` and `app_key` |
| [Remotive](https://remotive.com) | Remote jobs; fetched at most every 6 hours and searched locally | None |
| [Arbeitnow](https://www.arbeitnow.com) | Remote jobs from its mostly German board; cached 6 hours | None |
| Lever career pages | The Italian companies seeded in the `it` pack, plus your `companies` | None |

Remote-only boards run when `remote` is `remote` or `any`. Their jobs are labelled by the hiring
region they state: eligible (worldwide, EU, Europe, Italy), set aside (another country or region
only), or shown with a "hiring region not stated" flag. Nothing is guessed and nothing is dropped
silently: every search reports how many jobs it set aside and why, which saved preferences it
applied, and the status of every source, with the filters a source couldn't apply itself (wwft
applies those locally; the response lists them as approximate).

Jobs are tagged on-site, hybrid or remote from the source's own field, or else from explicit wording
in the ad ("full remote", "da remoto", "smart working", "ibrido"...), kept with the matched phrase as
evidence; otherwise `unknown`. Salaries are only ever the ones the ad states: Adzuna's own salary
estimates are dropped.

## Use it from Claude

Add wwft to Claude Desktop's `claude_desktop_config.json` (or `claude mcp add wwft -- uvx wwft` in
Claude Code):

```json
{
  "mcpServers": {
    "wwft": { "command": "uvx", "args": ["wwft"] }
  }
}
```

`wwft` with no command, or `wwft serve`, runs the server over stdio. Tools:

| Tool | What it does |
| --- | --- |
| `setup` | Setup from the chat: imports the resume, then saves what Claude read from it (each value with its quote, checked against the resume) and what you told it |
| `update_preferences` | Changes one setting; logged |
| `status` | Whether setup is complete, which settings are unknown, which keys are configured |
| `search_jobs` | Searches every active source at once; omitted filters default to your preferences |
| `get_job` | Full description and every source link for one job |
| `list_sources` | Sources by country (plus remote and company boards): active, needs a key, or off and why; origin, version, legality, terms and attribution |

Every tool except `setup`, `update_preferences` and `status` refuses to run until setup is done.

## Where files live

| What | Linux | macOS | Windows |
| --- | --- | --- | --- |
| `config.toml` (API keys) | `~/.config/wwft` | `~/Library/Application Support/wwft` | `%LOCALAPPDATA%\wwft` |
| `wwft.db`, resume copies | `~/.local/share/wwft` | `~/Library/Application Support/wwft` | `%LOCALAPPDATA%\wwft` |
| Model downloads (later) | `~/.cache/wwft` | `~/Library/Caches/wwft` | `%LOCALAPPDATA%\wwft\Cache` |

`$XDG_*_HOME` is honoured on Linux. `WWFT_HOME` puts all three under one folder (`config/`, `data/`,
`cache/`), for testing; MCP clients pass only some environment variables to servers, so set it in
the server's `env` block if you need it there.

`config.toml` is made readable only by you (mode 600) on Linux and macOS. On Windows that step is
skipped and the file keeps your user profile's permissions. See `config.example.toml` for its shape;
`WWFT_ADZUNA_APP_ID` and `WWFT_ADZUNA_APP_KEY` override it.

Your resume and preferences stay in the local database and are never sent to job sources.

## Development

```sh
uv sync
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy src
uv run pytest
pre-commit install   # gitleaks secret scan on every commit
```

Job sources are plugins; see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
