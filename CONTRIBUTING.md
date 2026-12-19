# Contributing

Issues and pull requests are welcome. Run the checks in the README before opening a PR; CI runs the
same ones on Python 3.12 and 3.13, plus a gitleaks secret scan.

## Releases and pull requests

**Versions.** Odd minor lines are experimental (0.1.x, 0.3.x): anything may change between releases.
Even minor lines are stable (0.2.x, 0.4.x). Each release is a `vX.Y.Z` tag with a GitHub release;
a tag is never moved or reused.

**Where a PR goes.**

- **Until 0.2.0:** there is no stable release yet, so every PR (Dependabot's too) targets `main`, and
  releases are tagged on `main`.
- **From 0.2.0:** `main` is the latest stable release. Work for a release, Dependabot's included, goes to
  `release/X.Y.Z`; when that release is tagged, the branch is merged into `main`.
- Branch names: `feature/…`, `fix/…`, `docs/…`, `chore/…`.
- Merging: feature, fix and dependency PRs are squashed. A `release/X.Y.Z` branch is merged into `main`
  with a merge commit, never squashed, so its tag stays in `main`'s history. Don't stack a PR on another
  open PR: branch from `main` and wait for the first to merge.

**Who merges.** Only the maintainer (@ngw) merges. `main` and `release/*` take changes only through a
pull request, with the `ci` check green; nobody pushes to them directly. A PR is merged when the
maintainer decides so, not when CI passes.

## Job sources

wwft only uses sources whose terms allow this kind of access. No scraping of sites that forbid it
(LinkedIn, Indeed, Glassdoor and the like). A pull request that adds a source must include:

- **The terms.** A link to the source's API or usage terms (`terms_url`, https).
- **Legality.** One of `official_api`, `public_feed` or `permitted_by_terms` (`legality`; scraping is
  not a value), plus one or two sentences on why this use is allowed by those terms (`legal_basis`).
- **Attribution.** What the terms require (`attribution`). Every listing keeps the source's name and
  the original URL. If the terms require a line next to each ad, set it as `credit` (one line); it is
  shown next to that listing's link instead of the source's name.
- **A rate limit.** The number of HTTP requests per minute the terms state, or a conservative one
  (`rate_limit_per_minute`); users can change it with the `sources.rate_limits` setting.
- **Recorded fixtures.** Tests run offline against recorded HTTP responses, and pass
  `wwft.sources.conformance.check_adapter`.

A source is a subclass of `wwft.sources.SourceAdapter`, registered under the `wwft.sources`
entry-point group: built in (`wwft.sources`), contrib (`wwft.contrib`), or in its own package
(third-party, off until the user adds it to `sources.enabled`). It describes itself in `info`
(`wwft.sources.SourceInfo`): what it covers (`countries` with per-country params, `remote` for
remote-only listings, or `ats` for one company board per call), the search filters it applies at the
source (`supported_filters`, overridable per country), and `hiring_regions` if the whole feed hires
from known regions. A feed that returns everything at once sets `feed_interval` and is cached and
searched locally.

`search(query)` returns the raw records. It makes every request through `self.client`, never httpx
directly: the client logs each request and refuses one over the source's budget, and a paging adapter
checks `self.client.budget_left()` before each next page and returns what it has. A source that filters
by place gets `query.locations` (as the market pack spells them) and `query.max_locations`.
`normalise(raw, ctx)` maps one record to a `Job` and leaves anything the record doesn't state empty;
`ctx` (`NormaliseContext`) carries what the record lacks: the country, its currency, and the query (`ctx.query.company` is the company board).
See `src/wwft/sources/` for the built-in adapters.

```toml
[project.entry-points."wwft.sources"]
mysource = "mypackage.adapter:MySource"
```

## Market packs

A market pack bundles what one country needs: role-family synonyms, legal suffixes, staffing-agency
phrases and names, remote and hybrid wording, the country's own names, city and region names, the
salary convention, and seed company boards. Packs register under the `wwft.markets` entry-point group, each its own package; the Italy pack
(`it`) is [wwft-market-it](https://github.com/nofeed/wwft-market-it). A plugin that registers a pack under an existing id extends it: new role families are added,
synonyms and word lists are merged; nothing is removed.

## Personal data

Never commit a real resume, API key or database. Test resumes are synthetic Markdown files in
`tests/fixtures/resumes/`; PDF and DOCX versions are generated during the tests. Resume text must
never appear in logs or error messages.
