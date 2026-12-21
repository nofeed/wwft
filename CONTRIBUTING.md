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

To write one, see [docs/writing-a-source.md](docs/writing-a-source.md).

## Market packs

To write one, see [docs/writing-a-market-pack.md](docs/writing-a-market-pack.md).

## Personal data

Never commit a real resume, API key or database. Test resumes are synthetic Markdown files in
`tests/fixtures/resumes/`; PDF and DOCX versions are generated during the tests. Resume text must
never appear in logs or error messages.
