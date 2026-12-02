# Notes for Claude / coding agents

Shared, repo-wide ground rules (authentication discipline, no PII in
source, git/commit conventions) live in the repo-root
[AGENTS.md](../../AGENTS.md). The ecb-specific surface below applies on
top of those shared rules.

`ecb` holds **no account data and no credential**. It reads the ECB's
public euro foreign exchange reference rates. It never signs in
anywhere. Rates, dates and series keys are public and fine to commit, as
in the tests.

## 1. Public reads only

- GET requests to the API [README.md](README.md) names
  (collectorkit.ecbdata's `DATA_URL`): the ECB Data Portal's data API.
- No login, no account, no form, no POST.
- A run asks the portal once, for every currency it fetches. Keep it
  that way.

## 2. Live runs

A download needs no login and fires no challenge. So a live
`login --check`, `download` and `download --dry-run` may run in
development. Keep each run small (`--currency`, a short `--lookback`)
and a few requests a minute. A whole-history download is one answer of
about 15 MB: run it only when it is needed.

## 3. Terms

The portal's terms are quoted in the README, and only there. Stop and
ask before adding a source whose terms forbid automated access or the
redistribution of figures derived from it.
