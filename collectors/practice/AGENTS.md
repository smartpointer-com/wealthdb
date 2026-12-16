# Notes for Claude / coding agents

Shared, repo-wide ground rules (authentication discipline, no PII in
source, git/commit conventions) live in the repo-root
[AGENTS.md](../../AGENTS.md). The practice-specific surface below
applies on top of those shared rules.

`practice` is a stand-in bank. It holds **no account data of anyone**:
every figure is computed in [bank.py](bank.py) from a fixed seed and the
day. It uses no network and signs in nowhere.

## 1. Invented data only

- Every name says that it is invented: "Practice Bank", "Practice World
  Equity Fund", `practice-checking`. Keep it that way. Add no real
  institution, no real person, and no ticker of a real fund.
- No figure is copied or adapted from a real statement. A new figure is
  a made-up constant in `bank.py`.
- The collector imports the standard library and `collectorkit` only,
  and opens no connection. A test holds the imports to that.
- A day's figures do not change between runs. Silver keeps the rows of
  earlier downloads, so a change to the generator makes old and new
  rows disagree. `tests/test_bank.py` pins the figures with a digest.
  Change the generator only on purpose, and the digest with it.

## 2. Live runs

No verb reaches a real source or fires a challenge on a device. So
every verb may run in development without asking: `login`,
`login --check`, `download`, `download --dry-run`, `load`, `prune`.

- `login` needs a terminal for the code. The code is shown in the
  terminal that asks for it.
- `download --dry-run` walks with the session that exists. It signs in
  nowhere and writes nothing.
- Run them in a setup of its own, never in the real one:
  `wealthdb -c <file> collect practice <verb>`. A practice entry in a
  real setup puts invented money into real reports.

## 3. Credentials

The sign-in follows the shared rules, although nothing is at stake, so
that it behaves as a real bank's does.

- The username and the password come from `PRACTICE_USERNAME` and
  `PRACTICE_PASSWORD` in `practice.env`. There is no password flag.
- Any non-empty username and password are accepted. The one password
  `wrong-password` is refused, so the refusal can be shown and tested.
  It is a fixed, public value, not a secret.
- The session file, `practice-state.json`, has mode 0600. It holds no
  credential.
- The one-time code is random for each sign-in. No environment variable
  and no flag fixes it: a test hands it to `login.mint_session`.

## 4. The engine's side

The engine reads three things from this collector, and a test holds
each pair together:

- the silver schema (`migrations/`), which the adapter's test schema
  copies (`shared/collectorkit/tests/test_go_schema_copies.py`);
- the bank's words for a transaction and a fund, which the adapter maps
  (`wealthdb/internal/silver/practice/classmap.go`);
- the bank's categories, which the spending and income reports
  translate (`wealthdb/internal/spending/vocab_practice.go`).

`tests/test_engine_mirrors.py` checks the last two.

## 5. The connect path

[tests/connect_path.py](tests/connect_path.py) is no pytest file. It
walks the practice bank from `wealthdb config` to a first report, at a
pseudo-terminal, on a built engine: the setup, a first `wealthdb
refresh` that is stopped at the password, the next one with the code, a
later one with no terminal, and a holdings report.

- `make test-wealthdb` runs it, in a setup of its own that it removes.
- The native walk (`shared/native/e2e.sh`) runs it on an installed copy.
- It waits for the setup's prompts by short patterns. A change to the
  wording of `wealthdb config`, of `wealthdb refresh`, of the setup
  check or of the sign-in can need a change there.
