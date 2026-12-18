# schwab-web

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
Charles Schwab with your credentials and your multi-factor confirmations.
Its browser is a real one, set up so that the site cannot tell the
difference. The session it holds has **full rights**. It is the same login
a person uses to move money. Charles Schwab offers no login that can only
read. Nothing but the way this code is written keeps the session to
reading. If malicious code were ever introduced into this repository, its
dependency chain, or the container images it runs, it could act on your
accounts with your full authority and cause **irreversible financial
damage, up to the total loss of the assets reachable from those
credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Charles Schwab's
terms of service; verifying that your use is permitted is likewise your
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
affiliated with, endorsed by, or sponsored by Charles Schwab or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

schwab-web reads the Charles Schwab records that the Trader API does not
give. It signs in to the Schwab client website (`client.schwab.com`) in
Camoufox, a Firefox build changed to pass for an everyday browser. It
downloads:

- monthly and quarterly account statements (PDF);
- tax forms, plus the XML and CSV copies Schwab offers of the 1099
  Composite;
- letters, and reports & plans;
- Transaction History exports (CSV, JSON and XML), with the "More"
  detail of each row.

It skips trade confirmations. It only reads. [AGENTS.md](AGENTS.md)
lists every page and action it may use on the site.

`load` reads the downloads into the collector's own database. wealthdb
reads that database together with the one of
[schwab-api](../schwab-api/), which gives the current state through
Schwab's API. It can also read this one alone. [DESIGN.md](DESIGN.md)
says how the two fit together, and [INTEROP.md](INTEROP.md) gives the
short form. [DESIGN.md](DESIGN.md#why-a-web-scraper) explains why this
collector reads the website.

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb.

You need:

- your Schwab Login ID and password;
- your phone, or whatever Schwab uses for your second sign-in step;
- to be at the terminal for every download. Each one signs in afresh
  and asks for a code there.

If you also use the [plaid](../plaid/README.md) collector, leave this
Schwab login unlinked in Plaid. wealthdb cannot tell two copies of one
account apart.

## Credentials

The sign-in reads two values from `~/.secrets/schwab-web.env`:

- `SCHWAB_LOGIN_ID` is your Schwab Login ID. It identifies you as a
  customer, so treat it as sensitive.
- `SCHWAB_PASSWORD` is your Schwab password.

```sh
# ~/.secrets/schwab-web.env
SCHWAB_LOGIN_ID='your-login-id'
SCHWAB_PASSWORD='your-password-with-$pecial-chars'
```

The [shared rules for env files](../README.md#conventions-shared-across-collectors)
apply. Inside the container, the sign-in reads the file as
`/secrets/schwab-web.env`. A value in the file wins over one already
set in the environment. The names differ from schwab-api's
`SCHWAB_CLIENT_ID` and `SCHWAB_CLIENT_SECRET`, so the two sets never
clash in one shell.

When either value is missing, `download` asks for it at a terminal
and adds it to the env file, unless that file was written by hand
([the setup check](../README.md#the-setup-declaration--setuptxt)). Otherwise it
stops and says what to set up. `vnc-login` asks for nothing: it leaves
the form empty, and you press Log In by hand.

In a checkout, build the collector first with `make build-schwab-web`.
[DESIGN.md](DESIGN.md#build) has the build details.

## Run

```sh
wealthdb collect schwab-web download                         # statements + transactions, last 3 months
wealthdb collect schwab-web download --lookback all          # full backfill, capped at ~10 years
wealthdb collect schwab-web download --lookback 2016-01-01   # from a date
wealthdb collect schwab-web download --mode statements       # documents only
wealthdb collect schwab-web vnc-login                        # sign in by hand over VNC, then download
wealthdb collect schwab-web load                             # read the downloads into the database
wealthdb collect schwab-web prune --dry-run                  # show what prune would delete
```

`wealthdb refresh` runs the download and the load with every other
collector. It runs this one only at a terminal, because each download
needs a code. `wealthdb collect schwab-web help` lists the verbs, and
`download --help` lists the flags.

What the main flags do:

- `--mode` picks `statements`, `transactions` or `all` (the default).
- `--lookback` sets how far back the download reaches. The default is
  90 days. A named range (`1w` … `5y`, `all`) becomes one of Schwab's
  own ranges: 3 months, 6 months, 5 years or 10 years. The Transaction
  History page has fewer ranges, so it takes the next wider one. A date
  (YYYY-MM-DD) goes into Schwab's custom date range on both pages. If
  that fails, the download uses the named range that covers the date.
  Schwab's widest range is ten years, so a longer window is cut to ten
  years, with a warning.
- By default, the Transaction History pass also opens the "More" detail
  of each row. That costs about one click per transaction.
  `--no-more-detail` skips it ([DESIGN.md §7](DESIGN.md#7-known-gaps)).
- `--dry-run` signs in and walks the account and result pages. It
  downloads no statement document. Its Transaction History exports go
  to a temporary folder, and nothing is saved with the downloads.

What the exit status means:

- `1`: the walk found no accounts.
- `4`: the walk missed the statements or transactions of an account, or
  some of its documents. The rest is saved and loads.
- `7`: the sign-in did not reach the site within `--mfa-timeout`.
- `8` and `9`: see [Sign-in and 2FA](#sign-in-and-2fa).
- `130`: an interrupt (Ctrl-C).

Captures for finding faults:

- `--debug` saves the HTML of the Transaction History landing page
  under `<run>/screenshots/`. `load` never reads it.
- `--screenshot-dir /debug/<name>` saves captures of the sign-in and of
  known pages, plus a `run.log` at DEBUG level, outside the downloads.
  `--trace` and `--capture-bodies` need it and write there too.
- The HTML hides the credentials and the session. The bodies hide the
  credentials. No capture hides the account data, and screenshots and
  traces hide nothing. Never commit these files.
- The pinned Playwright tracer crashes the pinned Camoufox build, so
  `--trace` ends the login.

### VNC sign-in

`vnc-login` is the fallback when Schwab changes its 2FA page, or when a
challenge needs more than a code. The sign-in and the 2FA are done by
hand, over VNC. The script then takes over the same page and downloads.
The wrapper picks a free port between 5900 and 6000 and prints it:

```sh
wealthdb collect schwab-web vnc-login --screenshot-dir /debug/login-$(date +%Y%m%dT%H%M%SZ) -v
#   vnc-login: VNC ready on 127.0.0.1:5900
#   vnc-login: password (single-use):  <16 hex chars>
ssh -L 5900:127.0.0.1:5900 <host>    # from another machine
open vnc://localhost:5900            # macOS Screen Sharing
```

It waits up to five minutes for the sign-in by hand (`--mfa-timeout`).

### Mounts

The container sees these folders of the computer
([collectors/README.md](../README.md#conventions-shared-across-collectors)):

- `~/.secrets` as `/secrets`;
- `$XDG_DATA_HOME/wealthdb/schwab-web` as `/data`;
- `~/.cache/wealthdb/debug/schwab-web` as `/debug`, for captures when
  asked for.

`SCHWAB_WEB_SECRETS_DIR`, `SCHWAB_WEB_DATA_DIR` and
`SCHWAB_WEB_DEBUG_DIR` move those folders elsewhere.

## Sign-in and 2FA

Schwab turns away most automated browsers at the sign-in. It answers
"Invalid login ID or password" even when the login is right. The
collector uses a browser that Schwab lets through.
[DESIGN.md](DESIGN.md#sign-in-and-the-session) names the browsers that
fail and says why this one works.

Every new session meets a second step: a code by text message, a voice
call, a push, or a security question, depending on the account's
settings. `download` asks for a code at the terminal, so it cannot run
unattended. These rules keep the account safe:

- A run submits **at most one code**. When Schwab rejects the code, the
  run shows Schwab's error word for word and exits 8. A new run gets a
  new challenge. A code Schwab neither takes nor refuses within a
  minute also exits 8. Sending codes again and again is the kind of
  fault that can lock an account
  (see [schwab-api's DESIGN.md §3.1](../schwab-api/DESIGN.md#31-loginpy--authentication-lifecycle)).
- A challenge left waiting is fatal for that sign-in attempt. Schwab
  puts up an identity-verification banner and rejects every later code.
  The lock covers the attempt, not the account. A new run recovers.
- A Schwab notice page (`#/information/<code>`), such as a locked
  account, stops the run at once. The run shows the page's own message
  and exits 9. Only Schwab can clear a locked account. Nothing here
  tries again into it.

## Session lifecycle

Schwab ends the session as soon as the browser that signed in closes.
Opening the saved browser profile again does not bring it back
([DESIGN.md](DESIGN.md#sign-in-and-the-session)).

So the sign-in and the download share one unbroken browser session.
`download` signs in, walks Statements & Tax Forms and Transaction
History, and exits. Each `download` meets one 2FA challenge. `login`
does nothing and says so. When a credential is missing, it says what to
set up first. `download --check` reports whether the stored profile is
alive. Once the browser has closed, it reports DEAD.

The first time from a new IP address, Schwab may also ask whether to
trust the device, on top of 2FA. The profile folder under
`/secrets/schwab-web-profile/` then keeps enough for later sign-ins.

## Output

```
$XDG_DATA_HOME/wealthdb/schwab-web/
├── 20260520T120000Z/          one dump per download run
│   ├── run.json               manifest: the document inventory and the run status
│   ├── statements/<suffix>/   statements, tax forms, letters, reports
│   ├── transactions/<suffix>/ tx-history CSV / JSON / XML, more-details.json
│   └── screenshots/           only with --debug
└── schwab-web.db              silver SQLite
```

Each download makes a new folder named for its start time.
`schwab-web.db` is the collector's own database. `<suffix>` is the end
of the account number, as Schwab shows it beside the account name.
[DESIGN.md §6](DESIGN.md#6-bronze-artifact-layout-for-reference) lists
every file and what `load` reads from it. To see what `load` reads
from a statement, open a shell in the container
(`wealthdb collect schwab-web sh`) and run
`python3 pdf_parsers.py <pdf>...`. It prints the result as JSON.

## Reclaiming disk (`prune`)

```sh
wealthdb collect schwab-web prune --dry-run     # preview; deletes nothing
wealthdb collect schwab-web prune
```

`prune` keeps to the rules every collector's `prune` shares
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
It deletes:

- `<run>/screenshots/` from finished downloads;
- whole downloads that never finished;
- old files in the `/debug` folder;
- `transactions/*/page-*.html`, the landing-page HTML that some
  download folders hold beside the Transaction History exports.

`load` never reads those HTML files, and the pattern matches no file
`load` reads. A download whose `run.json` has no status counts as
finished, since `load` reads it. `prune` runs outside the container,
so it works while a `download` runs.

## Reclaiming disk (`collapse-statements`)

Schwab makes a statement PDF anew at **every** download. The same
statement comes back with different bytes each time, so the
`statements/` folder grows by a full copy per download
([DESIGN.md §4.4](DESIGN.md#44-schwab-regenerates-pdfs-per-download--sha256-dedup-is-byte-level-only)).
The shared `wealthdb collect dedup` sweep cannot merge these copies,
because their bytes differ.

`collapse-statements` reads each statement PDF exactly as `load` does.
Where copies of one statement read the same, it turns each newer copy
into a hard link to the oldest one. The bytes of the newer copies are
gone. The database loses nothing, though. `load` knows each document by
the sha256 in `run.json`, and reads whatever the file holds. `run.json` is
never touched, so `load --force` rebuilds the same database. Copies
that do not read alike are reported as **DIVERGENT** and left alone.

```sh
wealthdb collect schwab-web collapse-statements --dry-run   # evidence report; collapses nothing
wealthdb collect schwab-web collapse-statements
```

It needs the PDF reader, so it runs in the container, like `load`. Run
it by hand, once a backlog of downloaded-again statements has built up.
`--min-age-hours` (1 by default) skips a download that is still being
written. `--sample-text-diff K` shows, for K groups of copies, that
their text differs only in details of how the PDF was made.
