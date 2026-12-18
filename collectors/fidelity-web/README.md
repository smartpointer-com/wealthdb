# fidelity-web

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
Fidelity with your credentials and your multi-factor confirmations. Its
browser is a real one, set up so that the site cannot tell the difference.
The session it holds has **full rights**. It is the same login a person
uses to move money. Fidelity offers no login that can only read. Nothing
but the way this code is written keeps the session to reading. If
malicious code were ever introduced into this repository, its dependency
chain, or the container images it runs, it could act on your accounts with
your full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Fidelity's terms of
service; verifying that your use is permitted is likewise your
responsibility.

**No warranty; no liability.** This software is provided “AS IS”, without
warranty of any kind, express or implied, including but not limited to the
implied warranties of merchantability, fitness for a particular purpose,
title, and non-infringement. To the maximum extent permitted by applicable
law, **SmartPointer AG and the contributors accept no responsibility for,
and shall not be liable for, any claim, damages, or other liability** —
whether in an action of contract, tort, or otherwise — arising from, out
of, or in connection with this software or its use, including without
limitation unauthorized or erroneous transactions, loss of funds or other
assets, credential or data compromise, account suspension or termination,
and any direct, indirect, incidental, special, consequential, or punitive
damages. Your use is entirely at your own risk. See
[LICENSE](../../LICENSE) for the governing terms. This software is not
affiliated with, endorsed by, or sponsored by Fidelity or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

fidelity-web reads your Fidelity (USA) brokerage accounts from the
Fidelity website, `www.fidelity.com`. It signs in with Camoufox, a
Firefox build changed to pass for an everyday browser, and only reads.
It downloads:

- the holdings (positions) of each account, and the open and closed tax
  lots behind them (each lot is one purchase, with its date and cost);
- the transaction history;
- statement and tax-form PDFs;
- the balances and performance pages, as HTML;
- a Fidelity Charitable donor-advised fund (DAF), when the login has one.

`load` reads the downloads into the collector's own database. wealthdb's
Fidelity reader
([`wealthdb/internal/silver/fidelity/`](../../wealthdb/internal/silver/fidelity/))
takes it from there into wealthdb's main database.

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb. [DESIGN.md](DESIGN.md) covers the
design for Fidelity, and [AGENTS.md](AGENTS.md) every page and action
the collector may use, all of them read-only.

You need:

- your Fidelity username and password;
- access to the 6-digit codes Fidelity sends at sign-in;
- a screen-sharing (VNC) app for the very first sign-in on a computer,
  which you do by hand. On a Mac, Screen Sharing does it.

If you also use the [plaid](../plaid/README.md) collector, leave this
Fidelity login unlinked in Plaid. wealthdb cannot tell two copies of
one account apart.

## Why a web scraper

The Fidelity website is the one way for a person to fetch their
statements and tax forms:

- Fidelity's OFX Direct Connect server, the channel for desktop
  finance programs, cannot be reached: its name does not resolve.
- Fidelity Access (Akoya) serves businesses only.
- Plaid reads balances, holdings and transactions, but no statements
  or tax forms.

Fidelity guards its sign-in with Akamai Bot Manager. It blocks the
usual automated Chromium (Playwright's) when it submits the password.
Camoufox gets through. It shows itself as a Mac browser, uses a
language and region that match its network location, and moves the
pointer like a person. See
[DESIGN.md §1.1](DESIGN.md#11-why-a-web-scraper) and
[§6](DESIGN.md#6-anti-bot-configuration-camoufox--behavioral-mimicry).

## Credentials

The download reads two values from `~/.secrets/fidelity-web.env`:

- `FIDELITY_WEB_USERNAME` is your Fidelity username. Treat it as
  sensitive.
- `FIDELITY_WEB_PASSWORD` is your Fidelity password.

The names without `WEB_` (`FIDELITY_USERNAME` and `FIDELITY_PASSWORD`)
work too, when the others are not set. Inside the container the file is
`/secrets/fidelity-web.env`. The
[shared rules for env files](../README.md#conventions-shared-across-collectors)
apply.

In a checkout, build the collector first with `make build-fidelity-web`.
[DESIGN.md](DESIGN.md#build) has the build details.

## Sessions and MFA

- Fidelity ends a session when the browser that signed in exits. So
  `download` signs in, walks the site, logs out and exits, all in one
  run. `login` does nothing and says so. When a credential is missing,
  it says what to set up first.
- A new sign-in asks for a 6-digit code. `download` asks for it at the
  terminal.
- At the code prompt, the run ticks "Trust this browser". The browser
  profile (`~/.secrets/fidelity-web-profile/`) then skips the code for
  about 30 days.
- A new profile on a new IP address needs one sign-in by hand over VNC
  (`vnc-login`). Akamai wants to see one real click by a person. The
  cookie it then sets lets the automated sign-ins through. When that
  cookie expires, the next automated sign-in can be blocked. Another
  `vnc-login` sets it again.
- `download --check` reports whether the stored session is alive. It
  sends no credential. A closed browser ends the session, so it mostly
  reports DEAD.

## Run

```sh
wealthdb collect fidelity-web vnc-login --mode none -v    # first sign-in on a fresh profile, by hand
wealthdb collect fidelity-web download                     # every phase, last 90 days
wealthdb collect fidelity-web download --mode positions    # positions, lots and the DAF pool snapshot
wealthdb collect fidelity-web download --mode activity --lookback 2022-06-01   # activity since a date
wealthdb collect fidelity-web download --lookback all      # everything Fidelity still serves
wealthdb collect fidelity-web download --check             # is the stored session alive?
wealthdb collect fidelity-web load                         # read the downloads into the database
wealthdb collect fidelity-web prune --dry-run              # show what prune would delete
```

`wealthdb refresh` runs the download and the load with every other
collector. Its first run of fidelity-web starts with the sign-in by hand
(`vnc-login --mode none`).
`wealthdb collect fidelity-web help` lists the verbs, and
`download --help` lists the flags.

What the main flags do:

- `--mode` picks one part of the walk: `positions`, `activity`,
  `documents`, `balances` or `performance`. `all` (the default) runs
  every part. Every mode that reads holdings also reads the DAF, so
  there is no mode for the DAF alone
  ([DESIGN.md §12.3](DESIGN.md#123-silver--gold-model)).
- `--lookback` sets how far back the download reaches. The default is
  90 days. Activity comes as one CSV file per window of at most 30 days
  ([DESIGN.md §8.4](DESIGN.md#84-activity--orders)). Documents are
  picked by year, from the year the window starts.
- `--refresh-lots` fetches the lots of every holding, not only of new
  and changed ones. Each run fetches at most 200 lot tables. Later runs
  fetch the rest.
- `--exclude-accounts` skips the lots and the account details of the
  accounts it names. The holdings and activity exports cover every
  account, so they still include them.
- `--dry-run` still signs in and walks the site. It saves nothing with
  the downloads.
- `--debug` saves an HTML and a PNG capture at each known page, under
  `<run>/screenshots/`. `load` never reads them.

What a short or failed run means:

- `download` exits 4 when a part of the walk came back short. The
  download folder can still be loaded
  ([DESIGN.md §2.1](DESIGN.md#21-coverage-status-and-the-exit-code--three-different-questions)).
- Without a terminal, a 2FA challenge ends `download` at once, with
  exit 6. The trust in the browser has run out. A run at a terminal can
  answer the code.
- `load` exits 1 when a download folder or a document pass failed. The
  failed one is undone, and the other folders still load.

### VNC sign-in

`vnc-login` fills in the username and password. Then it waits for a
person to click "Log in" and type the code, over VNC. The wrapper picks a free
port between 5900 and 6000 and prints it, with a VNC password that
works once. It waits up to five minutes (`--mfa-timeout`). Without
`--mode none`, the walk runs once the sign-in is through.

`wealthdb collect fidelity-web explore` opens a real sign-in over VNC.
It then records the session a person drives by hand, to map parts of
the site the walk does not read.
[DESIGN.md](DESIGN.md#discovery-sessions) describes it.

### Mounts

The container sees `~/.secrets` as `/secrets`, and the data folder as
`/data` ([collectors/README.md](../README.md)). It also sees three more
folders:

| Container path | Host path (default) | Purpose |
| --- | --- | --- |
| `/cache/collector` | `${XDG_CACHE_HOME:-~/.cache}/wealthdb/fidelity-web` | saved results of reading the PDFs and pages, which a later load reuses |
| `/debug` | `~/.cache/wealthdb/debug/fidelity-web` | screenshots and traces, when asked for |
| `/app` | the collector folder | a change to the code takes effect at the next run, with no rebuild |

`FIDELITY_WEB_SECRETS_DIR`, `FIDELITY_WEB_DATA_DIR` and
`FIDELITY_WEB_DEBUG_DIR` move those folders elsewhere.

## Output

```
$XDG_DATA_HOME/wealthdb/fidelity-web/
├── 20260524T120000Z/       one dump per download run
│   ├── run.json            config, accounts, per-phase results, coverage
│   ├── positions/          Overview and DividendView CSVs, all accounts
│   ├── lots/               the lot step's responses and index
│   ├── activity/           one CSV per date window, all accounts
│   ├── documents/          statement and tax-form PDFs
│   ├── balances/           balances page HTML
│   ├── performance/        performance page HTML
│   ├── daf/                the DAF phase's JSON, CSV exports and PDFs
│   └── screenshots/        only with --debug or --explore
├── supplied-statements/    statement PDFs supplied out-of-band
├── manual/                 hand-dropped documents; not parsed
└── fidelity-web.db         silver SQLite
```

Each download makes a new folder named for its start time.
`fidelity-web.db` is the collector's own database. The HTML and CSV
exports and the lot files are compressed (zstd) as they arrive. PDFs,
`run.json` and the DAF JSON stay as they are.
[DESIGN.md §2](DESIGN.md#2-bronze-layout) lists every file, and
[§4](DESIGN.md#4-silver-schema) the tables of the database.

`load` runs outside the container, so it can run
while a `download` works. It reads every finished download that is not
in the database yet. It also reads the statement PDFs placed in
`supplied-statements/`
([DESIGN.md §4.5](DESIGN.md#45-historical-reconstruction--three-pdf-sources)).
Running it again gives the same result. `load --force` rebuilds the
database from every download.

An account's core sweep fund, where Fidelity keeps its cash, counts as
the account's cash in wealthdb. The SEC yield that the dividend view
shows for that fund becomes the interest rate of the cash. It holds from
the date the view gives for it
([YIELD.md §3](../../wealthdb/docs/YIELD.md#3-what-each-kind-reads)).
A core fund with no SEC yield gives its cash no rate.

## Reclaiming disk

```sh
wealthdb collect fidelity-web prune --dry-run        # print the plan, delete nothing
wealthdb collect fidelity-web prune
wealthdb collect fidelity-web recompress --dry-run   # plan the backlog sweep
wealthdb collect fidelity-web recompress
wealthdb collect fidelity-web load --force           # the database must come out unchanged
```

`prune` deletes:

- `screenshots/` from finished downloads;
- whole downloads that never finished;
- old files in the `/debug` folder.

It never touches a file that `load` reads. See
[collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze).

`recompress` compresses the plain HTML and CSV files that finished
downloads still hold. It rewrites files that `load` reads, so it runs
only by hand. Look at the plan first. Afterwards, check that
`load --force` leaves the database unchanged
([DESIGN.md §2](DESIGN.md#2-bronze-layout)).
