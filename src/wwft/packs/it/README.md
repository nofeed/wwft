# Italy market pack (`it`)

## Sources

- **Jooble:** the main route to Italian listings, agency and Indeed bulk included; Italy key from it.jooble.org.
- **Adzuna:** Italy search, one call per location, plus one remote call with the pack's remote words.
- **Greenhouse, Lever, Workable:** the Italian employer boards in the pack's company list, plus the user's own.
- **Arbeitnow, Remotive:** remote listings only.
- **Agency ads:** verified on the agency's single ad page where its terms allow; an agency XML feed (Randstad, Adecco, Manpower, Gi Group, Umana) becomes a source package once granted.
- **Public sector:** concorsi are a known gap for 0.1.0.

## Excluded sources

| Source | Reason | Checked |
| --- | --- | --- |
| LinkedIn | Terms: scraping breaches terms | 2026-12-17 |
| Indeed | Terms: scraping breaches terms | 2026-12-17 |
| Glassdoor | Terms: scraping breaches terms | 2026-12-17 |
| We Work Remotely | Terms: forbids storing data | 2026-12-17 |
| Subito Lavoro | Terms: forbid automated access | 2026-12-17 |
| InfoJobs Italia | Closed: end of 2025 | 2026-12-17 |
| Monster's European sites | Closed | 2026-12-17 |
| SIISL | Login wall: SPID login, no API | 2026-12-17 |
| EURES | No API: no public API | 2026-12-17 |
| inPA | No API: terms check pending | 2026-12-17 |
| Regional portals (Regione Lazio and others) | No API: HTML only; a contrib adapter only if a region publishes open data | 2026-12-17 |
| Bakeca | No API: no public API found; ask for partner feeds later | 2026-12-17 |
| Jobrapido | No API: no public API found; ask for partner feeds later | 2026-12-17 |
| Welcome to the Jungle | No API: no public API found; ask for partner feeds later | 2026-12-17 |
| InTheBoxJobs | No API: no public API found; ask for partner feeds later | 2026-12-17 |
| Codemotion | No API: no public API found; ask for partner feeds later | 2026-12-17 |
