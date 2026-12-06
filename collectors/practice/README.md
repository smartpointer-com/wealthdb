# practice

Part of the **wealthdb** suite. See [the architecture overview](../../DESIGN.md)
for the bronze → silver → gold model and [collectors/README.md](../README.md)
for the shared collector conventions.

A practice bank, to try wealthdb without a real bank. It is a stand-in:
every step works as it does for a real bank, and all the data is
invented.

- The setup asks for a username and a password and saves them.
- The sign-in asks for a one-time code.
- The download writes statements, and the load reads them.
- The reports and the dashboards then have something to show.

The practice bank uses no network. Nothing leaves the computer, and no
account anywhere is read. Its names say that they are invented:
"Practice Bank", "Practice World Equity Fund".

## What it holds

| Account | Content |
| --- | --- |
| Practice Checking Account | A salary, rent, bills, groceries, restaurants, interest, and a monthly transfer to the investment account. |
| Practice Investment Account | Four funds, one purchase a month, a dividend a quarter, and some cash. |

The bank shows one year, up to yesterday. The figures of a day are the
same on every computer and on every run. A download on a later day adds
the days between, so `wealthdb refresh` has new rows to load.

The amounts are in the primary currency of the setup, which
`wealthdb config` asks for. With no setup yet, they are in USD. The
first download decides the currency, and later downloads keep it.

## Signing in

Any username works, and any password but one. Nobody has an account at
the practice bank, so make them up.

The bank refuses one password: `wrong-password`. Use it to practise a
refused sign-in. To sign in after that, change `PRACTICE_PASSWORD`
in `practice.env` in the secrets folder, then run the login again.

A real bank sends a one-time code to a phone. The practice bank shows
its code in the terminal and then asks for it. A wrong code is refused
and asked again, three times in all.

The session lasts 30 days. After that, `download` stops and names the
sign-in, as it does for a real bank.

## Usage

```sh
wealthdb collect practice login                   # asks for the username, the password and the code
wealthdb collect practice login --check           # is the session still alive?
wealthdb collect practice download --lookback all # the whole year
wealthdb collect practice download                # the last ~90 days (default)
wealthdb collect practice load
wealthdb collect practice prune --dry-run
```

From a new setup to the first report:

```sh
wealthdb config                                   # pick the practice bank, under "Testing"
wealthdb collect practice login
wealthdb collect practice download --lookback all
wealthdb collect practice load
wealthdb load -a
wealthdb holdings accounts                        # the first report
```

At a terminal, the first `login` asks for the username and the password
and saves them in `practice.env` in the secrets folder
([the setup declaration](../README.md#the-setup-declaration--setuptxt)).
Without a terminal it prints what to set up and stops.

`download` honours the shared
[`--lookback` window](../README.md#collector-cli-conventions), up to
the one year the bank shows. `download --dry-run` checks the session
and names what a run would write. It signs in nowhere and writes
nothing. The directory overrides follow the
[shared contract](../README.md#the-wrapper--the-wealthdb-collect-contract).

`--currency CODE` or `PRACTICE_CURRENCY` names the currency of a first
download. `--today YYYY-MM-DD` names the day the bank takes as today. A
test uses it to get the same statements every time, or the statements
of a later day.

## Tools

| Script | Purpose |
| --- | --- |
| [`bank.py`](bank.py) | The practice bank: its two accounts and every figure, computed from a fixed seed and the day. It reads no clock and no file. |
| [`login.py`](login.py) | Check the password, show the code and ask for it, save the session. `--check` reads the session and asks for nothing. |
| [`download.py`](download.py) | Write the bank's statements for the requested window into bronze. |
| [`load.py`](load.py) | Parse bronze into the silver tables. Rows upsert by their key. Already-loaded runs are skipped. |
| [`prune.py`](prune.py) | Reclaim bronze disk: delete non-complete run dirs. A complete dump's `load` inputs are never touched. |

The scripts need the Python standard library and the shared
`collectorkit`, and no other package.

[`tests/connect_path.py`](tests/connect_path.py) walks the whole path
at a pseudo-terminal, from `wealthdb config` to a holdings report.
`make test-wealthdb` runs it on the built engine.

## Files

Each `download` writes one UTC-timestamped bronze run dir under
`$XDG_DATA_HOME/wealthdb/practice/`:

| File | Content |
| --- | --- |
| `run.json` | The manifest: the days covered, the currency, the row counts and the run's status. |
| `accounts.csv` | The two accounts, with their currency. |
| `transactions.csv` | Every transaction of the window. |
| `balances.csv` | Each account's cash at the close of each day. |
| `positions.csv` | Each fund at the close of each day: units, price, value and cost. |

The manifest follows the
[shared `status` lifecycle](../README.md#debug-artefacts-run-status-and-pruning-bronze),
so `load` never reads a run that stopped half way. A run writes no
debug files. The silver DB is `practice.db`, beside the run dirs.

The session is `practice-state.json` in the secrets folder. Only its
owner can read it. It holds when the session ends, and no credential.

## In the reports

- Holdings, returns and yield read the investment account: the funds,
  their daily values, the purchases and the dividends.
- Spending and income read the checking account. Each row has the
  bank's category, and the engine knows every one. No AI model is
  needed.
- The monthly transfer leaves one account and reaches the other. The
  engine pairs the two rows, so the transfer is no spending and no
  income.

### In wealthdb.cfg

`wealthdb config banks` adds the `silver_sources` entry; by hand it is
the one below.

```jsonc
"silver_sources": [
  { "id": "practice", "kind": "practice", "path": "${WEALTHDB_DATA_ROOT}/practice/practice.db" }
]
```

## When a real bank is set up

The practice data counts in every report, beside the real data. Once a
real bank has loaded, `wealthdb config banks` offers to remove the
practice bank. The removal takes its entry out of the list and its data
out of the database. The downloaded files stay in the data folder.
