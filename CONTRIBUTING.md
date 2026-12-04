# Contributing

Issues and pull requests are welcome. Run the checks in the README before opening a PR; CI runs the
same ones on Python 3.12 and 3.13, plus a gitleaks secret scan.

## Job sources

wwft only uses sources whose terms allow this kind of access. No scraping of sites that forbid it
(LinkedIn, Indeed, Glassdoor and the like). A pull request that adds a source must include:

- **The terms.** A link to the source's API or usage terms (`terms_url`, https).
- **Legality.** One of `official_api`, `public_feed` or `permitted_by_terms` (`legality`; scraping is
  not a value), plus one or two sentences on why this use is allowed by those terms (`legal_basis`).
- **Attribution.** What the terms require (`attribution`). Every listing keeps the source's name and
  the original URL.
- **A rate limit.** The number the terms state, or a conservative one (`rate_limit_per_minute`);
  users can change it with the `rate_limits` setting.
- **Recorded fixtures.** Tests run offline against recorded HTTP responses, and pass
  `wwft.sources.conformance.check_adapter`.

A source is a subclass of `wwft.sources.SourceAdapter`, registered under the `wwft.sources`
entry-point group: built in (`wwft.sources`), contrib (`wwft.contrib`), or in its own package
(third-party, off until the user adds it to `enabled_sources`). It describes itself in `info`
(`wwft.sources.SourceInfo`): what it covers (`countries` with per-country params, `remote` for
remote-only listings, or `ats` for one company board per call), and the search filters it applies at
the source (`supported_filters`, overridable per country). A feed that returns everything at once
sets `feed_interval` and is cached and searched locally. `search` returns the raw records; `normalise`
maps one to a `Job` and leaves anything the record doesn't state empty. See `src/wwft/sources/` for
the built-in adapters.

```toml
[project.entry-points."wwft.sources"]
mysource = "mypackage.adapter:MySource"
```

## Market packs

A market pack bundles what one country needs: role-family synonyms, legal suffixes, staffing-agency
phrases and names, remote and hybrid wording, city and region names, the salary convention, and seed
company boards. Packs register under the `wwft.markets` entry-point group; the Italy pack (`it`) is
built in. A plugin that registers a pack under an existing id extends it: new role families are added,
synonyms and word lists are merged; nothing is removed.

## Personal data

Never commit a real resume, API key or database. Test resumes are synthetic Markdown files in
`tests/fixtures/resumes/`; PDF and DOCX versions are generated during the tests. Resume text must
never appear in logs or error messages.
