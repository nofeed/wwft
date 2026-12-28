# Writing a source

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
`normalise(raw, ctx)` maps one record to a `Job` and leaves anything the record doesn't state empty (a
remote job is set aside when its `location` or `country` is outside the user's markets, so never assume one;
`country` is a two-letter ISO code);
`ctx` (`NormaliseContext`) carries what the record lacks: the country, its currency, and the query (`ctx.query.company` is the company board).
See `src/wwft/sources/` for the built-in adapters.

```toml
[project.entry-points."wwft.sources"]
mysource = "mypackage.adapter:MySource"
```
