# wwft — Will Work For Tokens

A local job-search MCP server. It reads your resume, keeps your preferences and (from Phase 1)
searches job sources whose terms allow API access, so Claude can find and rank jobs for you.
Everything stays on your machine; no LLM API key is needed.

Status: Phase 0. Setup, preferences and the source plugin interface work; no job sources yet.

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

Change any setting later; every change is logged with its date:

```sh
wwft set locations "Milan, Turin"
wwft set salary_floor "60000 EUR"
wwft set spoken_languages "it native, en C1"
wwft set remote unknown
```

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

Every other tool refuses to run until setup is done.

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
