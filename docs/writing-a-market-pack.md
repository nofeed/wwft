# Writing a market pack

A market pack bundles what one country needs: role-family synonyms, legal suffixes, staffing-agency
phrases and names, remote and hybrid wording, the country's own names, city and region names, the
salary convention, and seed company boards. It is a Python package that registers a function under the
`wwft.markets` entry point:

```toml
[project.entry-points."wwft.markets"]
de = "wwft_market_de:pack"
```

A pack also states the market API range it needs, which wwft reads before importing it (wwft 0.1.1 has
market API 1.1, which adds the top-level `renewal_words`, `home_words`, `office_words` and
`own_hiring_phrases`; 1.0 ignores them). A pack outside the range stays off and `wwft market list` says
whether to update wwft or the pack:

```toml
[project.entry-points."wwft.market_api"]
de = ">=1.0,<2"
```

`pack()` returns a dict that validates as `wwft.packs.MarketPack`: at least `id` (the entry point name),
`version`, `name`, `country`, `locales` and `role_families`; everything else (places, salary
convention, agency and pay words...) is optional. The Italy pack (`it`),
[wwft-market-it](https://github.com/nofeed/wwft-market-it), is the full example.

A pack registered under an id that is already installed extends it: new role families are added,
synonyms and word lists are merged; nothing is removed.
