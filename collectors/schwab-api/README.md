# schwab-api

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector uses a write-capable brokerage API and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector holds the keys to Charles Schwab's official Trader API, and
**those keys can also make changes**. They are not limited to reading.
They also reach the parts of the API that place orders and change the
account. Nothing but the way this code is written keeps it to reading. If
malicious code were ever introduced into this repository, its dependency
chain, or the environment it runs in, it could trade or otherwise act on
your accounts with your full authority and cause **irreversible financial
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

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb.

schwab-api reads your Charles Schwab brokerage accounts through the
Trader API, Schwab's official API. It fetches:

- each account, with its details and balances;
- the holdings (positions) of each account;
- the transactions;
- the open orders;
- your Schwab user preferences;
- a description of each security that appears in the holdings or the
  transactions.

It uses only the read-only part of the API. It saves Schwab's answers
as they arrive. `load` then reads them into the collector's own
database, where wealthdb finds them.

You need:

- your Schwab login ID and password, the ones you use on the Schwab
  website;
- an app registered on the Schwab developer portal, with its Client ID
  and Client Secret;
- the device where Schwab sends its sign-in codes;
- a new sign-in every 7 days. Schwab's access lasts 7 days at most,
  and only a sign-in in a browser renews it.

`login` runs that sign-in in a browser (Camoufox) inside a container.
`download`, `load`, `prune` and `recompress` run as Python programs on
your computer.

## Setup

1. On the Schwab developer portal, register an app under the
   **Trader API – Individual** product. Give it the callback URL
   `https://127.0.0.1:8182`. If you register a different URL, pass it
   with `login --callback-url`. Setting the app's order rate limit to
   `0` adds a read-only safeguard.
2. Put the app's **Client ID** and **Client Secret** in
   `~/.secrets/schwab-api.env`, as `SCHWAB_CLIENT_ID` and
   `SCHWAB_CLIENT_SECRET`. The collector reads this file at every run.
   `--client-id` overrides the ID. The secret has no flag.
3. `login` signs in to the Schwab website for you. It reads
   `SCHWAB_LOGIN_ID` and `SCHWAB_PASSWORD` from
   `~/.secrets/schwab-web.env`, the same file the
   [`schwab-web`](../schwab-web/) collector uses. Without them, `login`
   stops before it opens the browser. With `vnc-login`, you sign in by
   hand instead.
4. In a checkout, build both parts with `make build-schwab-api`. That
   builds the Python environment and the login container.
5. Sign in for the first time with `wealthdb collect schwab-api login`.

From then on, `wealthdb refresh` runs this collector along with all the
others. Every 7 days, sign in again with `login`.

## Verbs

| Verb | What it does |
| --- | --- |
| `login` | Signs in to Schwab in a browser, approves access and saves the token file. Needed once, then once every 7 days. |
| `vnc-login` | The same sign-in, done by hand over a remote screen (VNC). A fallback for when Schwab's pages change. |
| `download` | Fetches the accounts, preferences, holdings, transactions, open orders and security descriptions. Saves Schwab's answers in a new folder. Only reads. |
| `load` | Reads each new download folder into the collector's own database. Each folder loads completely or not at all. A folder already loaded is skipped. |
| `prune` | Frees disk space: it deletes `download --debug` traces, unfinished downloads and old login captures. |
| `recompress` | A manual sweep. It compresses downloads saved as plain JSON into the `.json.zst` form that `download` writes. |

`wealthdb collect schwab-api help` sums up the verbs.
`wealthdb collect schwab-api <verb> --help` lists every flag of a verb.
[DESIGN.md](DESIGN.md) explains why the collector works the way it
does. It covers the database, how the data records time, and the
safety rules of the sign-in.

## Token lifecycle

Schwab gives the collector two tokens, the digital keys that give it
access to the accounts:

- The **access token** lasts 30 minutes. The `schwab-py` library renews
  it whenever a request needs one.
- The **refresh token** lasts **7 days, hard cap**. Only a new sign-in
  in a browser renews it. `login` does that sign-in.

When the refresh token has expired, `download` stops. It quotes
Schwab's error and asks for a new `login`. An `invalid_client` error
means something else: the client ID or secret is wrong, not the token.

The token file has mode `0600`. Each write replaces the whole file. A
run killed during a renewal leaves the old file whole. A file that
holds no token stops `download`, with the advice to run `login`.

## login

`login` gets a new token from Schwab with the standard OAuth 2.0 sign-in
(the authorization-code grant on `api.schwabapi.com`). It opens Schwab's
page in a visible Camoufox browser, the same browser schwab-web uses.
The browser draws on a virtual screen (Xvfb) inside the container. Then
`login`:

1. fills in the Schwab login and submits it;
2. asks for the 2FA code at the terminal (it must run at a terminal);
3. goes through the pages that approve access, and ticks **every**
   box on the page that picks the accounts, so a newly opened account
   is linked too;
4. catches Schwab's answer (the `?code=…` redirect) and trades it for
   the tokens, saved with mode `0600`.

These rules keep the sign-in safe:

- It submits the login once, and at most one 2FA code, per run.
- It never submits a form it could not fill.
- When Schwab refuses the sign-in with an error text, the run ends with
  that text.
- It clicks only on pages it has recognized as the approval pages.
- A Schwab notice page (`#/information/<code>`), such as a locked
  account, ends the run with the page's own message. Such a notice
  exits with code 7. Any other failure that ends the sign-in exits with
  code 8.

To recover, run `login` again. A locked account is unlocked by Schwab
itself. [DESIGN.md](DESIGN.md) §3.1 explains these rules.

```sh
wealthdb collect schwab-api login          # automated: type the 2FA code at the terminal
wealthdb collect schwab-api vnc-login      # sign in, answer 2FA and approve by hand over VNC
wealthdb collect schwab-api login --check  # show the token's age, then prove it works
```

`vnc-login` prints how to reach the remote screen (the VNC tunnel) and
a one-time password. It still ticks the account boxes. It waits up to
five minutes for the approval to finish (`--mfa-timeout`).

`login --check` shows the token's age and when it should expire. It
then proves that the token works, the way `download` uses it: it renews
the access token and lists the accounts. It prints `ALIVE` and exits 0.
It exits 1 when there is no token to use, and `login` must get a new
one. That happens when:

- Schwab refuses the token. The check prints Schwab's error.
- No token file is there.
- The file holds no token.

It exits 3 when it cannot tell, for example with no network or during
an outage. It opens no browser and fires no 2FA.

`login --manual` works without a browser. It prints the address of
Schwab's approval page. Then it reads back the address the browser
lands on after the approval.

Browser captures are off unless asked for. Pass `--screenshot-dir
/debug` to `login`. They land in the debug folder
(`~/.cache/wealthdb/debug/schwab-api`, or `$SCHWAB_API_DEBUG_DIR`),
apart from the downloads. `prune` reclaims them. `--trace` adds a
Playwright trace. The pinned Playwright tracer crashes the pinned
Camoufox build, though, so `--trace` ends the login.

## download

`download` loads the token file and renews the access token when
needed. It then fetches, in this order:

1. the list of account numbers, each with the code (hash) Schwab uses
   for it in other requests (`/accounts/accountNumbers`);
2. the user preferences (`/userPreference`);
3. the accounts with their holdings and balances
   (`/accounts?fields=positions`);
4. the transactions of each account, in windows of at most one year;
5. the open orders of all accounts;
6. a description of every security in the holdings and transactions
   (`/marketdata/v1/instruments`).

It saves Schwab's answers as they come, with two exceptions:

- It leaves out closed orders.
- It writes a security's symbol in the dot form the other files use
  (`BRK.B`).

The code calls nothing that can change an account: it uses no write
endpoint. [AGENTS.md](AGENTS.md) §1 lists everything it may call.

```sh
wealthdb collect schwab-api download --dry-run            # renew the token, list accounts, write nothing
wealthdb collect schwab-api download                      # transactions of the last 90 days
wealthdb collect schwab-api download --lookback 1y        # a wider window, by preset
wealthdb collect schwab-api download --lookback 2024-01-01  # or from a date
```

`--lookback` takes the same values as in every collector
([collectors/README.md](../README.md#collector-cli-conventions)). It
limits only the transactions. Holdings, balances and orders always show
the state of today. A window longer than a year goes out as several
one-year requests, because Schwab answers at most one year per request.
Years before the first one Schwab accepts are left out, with a warning.

A dry run uses the stored token. It signs in to nothing, fires no 2FA,
and creates no run folder.

Each run saves its files in a new folder named for its start time,
under `$XDG_DATA_HOME/wealthdb/schwab-api/`. The collector's own
database, `schwab-api.db`, sits in the same place.
[DESIGN.md](DESIGN.md#bronze-layout) lists the files of a run.

### Caveats

- **No read-only OAuth scope exists.** The token could place orders.
  Only this code's discipline keeps it to reads.
- **All amounts are in USD.** The API gives no currency for holdings or
  transactions.
- **Short network faults are retried.** A read or connect timeout, or a
  dropped connection, is tried again a few times, with a longer pause
  each time. The read timeout is 60 s, above the 30 s of `schwab-py`,
  because `/transactions` and `/instruments` are often slow.
  `--read-timeout` changes it. HTTP status errors (rate limits, 5xx)
  are not retried.
- **No resume.** A failed run leaves an unfinished folder behind. The
  next run starts a new one.

## load

`load` reads every download folder that it has not loaded yet.
Before it reads anything, it brings the database's layout up to the
latest version. Each folder loads completely or not at all. A failure
undoes the whole folder, and the next run tries it again.

```sh
wealthdb collect schwab-api load           # load new downloads
wealthdb collect schwab-api load --force   # rebuild the database from every download
```

[DESIGN.md](DESIGN.md#silver-tables) lists the tables of the database
and how a reload updates them. §4 there gives the reasons, the meaning
of the cost columns and the rules for changing the layout.
[How wealthdb reads Schwab data](../../wealthdb/docs/adapters/schwab.md)
covers the rest.

## prune

`prune` frees disk space. It keeps to the safety rules every collector's
`prune` shares
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
For schwab-api it deletes:

- the HTTP trace that `download --debug` writes, in the `screenshots/`
  folder of a finished download;
- whole downloads that never finished, such as one that crashed;
- login captures in the debug folder that have not changed for
  `--min-age-hours` (1 by default).

A download folder with no status in its `run.json` counts as finished
when it holds `open_orders.json` or `open_orders.json.zst`. A finished
run always writes that file last. `load` uses the same rule, so pruning
a download never changes the database.

```sh
wealthdb collect schwab-api prune --dry-run   # print what would be deleted
wealthdb collect schwab-api prune             # delete it
```

## recompress

`recompress` compresses the plain JSON files of finished downloads into
`.json.zst`. It keeps each original until it has unpacked the
compressed copy and checked it against the original's sha256. It never
touches `run.json`. A sweep that was cut short is safe to run again. It
decides which downloads are finished the same way `prune` does.

It rewrites the files that `load` reads, so it runs only by hand, never
on a schedule. Look at the plan first. Afterwards, check that a rebuild
gives the same database:

```sh
wealthdb collect schwab-api recompress --dry-run   # print the plan
wealthdb collect schwab-api recompress             # compress finished downloads
wealthdb collect schwab-api load --force           # the database must come out unchanged
```
