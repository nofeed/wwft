# Contributing

Issues and pull requests are welcome. Run the checks in the README before opening a PR; CI runs the
same ones on Python 3.12 and 3.13, plus a gitleaks secret scan.

## Job sources

wwft only uses sources whose terms allow this kind of access. No scraping of sites that forbid it
(LinkedIn, Indeed, Glassdoor and the like). A pull request that adds a source must include:

- **The terms.** A link to the source's API or usage terms (`terms_url`, https).
- **A legality statement.** One or two sentences on why using the source this way is allowed by those
  terms (`legal_basis`), for example "Public API; personal job search is a permitted use; listings
  must link back and name the source."
- **Attribution.** Every listing keeps the source's name and the original URL.
- **Recorded fixtures.** Tests run offline against recorded HTTP responses, and pass
  `wwft.sources.conformance.check_adapter`.

A source is a subclass of `wwft.sources.SourceAdapter`, registered under the `wwft.sources`
entry-point group, in this repo or in its own package. It declares what it covers: `countries`
(code to currency), `remote` for remote-only listings, or `ats` for one company board per call; a
feed that returns everything at once sets `feed_interval` and is cached and searched locally. See
`src/wwft/sources/` for the built-in adapters.

```toml
[project.entry-points."wwft.sources"]
mysource = "mypackage.adapter:MySource"
```

## Market packs

Role taxonomies ship as market packs under the `wwft.packs` entry-point group. The Italy pack (`it`)
is built in and the default. A plugin that registers a pack under an existing id extends it: new role
families are added and synonyms are merged by family id; nothing is removed.

## Personal data

Never commit a real resume, API key or database. Test resumes are synthetic Markdown files in
`tests/fixtures/resumes/`; PDF and DOCX versions are generated during the tests. Resume text must
never appear in logs or error messages.
