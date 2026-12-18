# swissquote

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
Swissquote with your credentials and your multi-factor confirmations. Its
browser is a real one, set up so that the site cannot tell the difference.
The session it holds has **full rights**. It is the same login a person
uses to move money. Swissquote offers no login that can only read. Nothing
but the way this code is written keeps the session to reading. If
malicious code were ever introduced into this repository, its dependency
chain, or the container images it runs, it could act on your accounts with
your full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Swissquote's terms
of service; verifying that your use is permitted is likewise your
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
affiliated with, endorsed by, or sponsored by Swissquote or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

swissquote collects your data from the private-client e-banking of
Swissquote Bank. It signs in as you, in a browser that runs in the
background, and saves what the e-banking offers for download:

- your positions, with each security's full name and ISIN;
- your cash in each currency, with exchange rates against the Swiss
  franc;
- your transactions over the period you ask for;
- the PDF documents in the e-banking archive, such as trade
  confirmations, statements and fee notes;
- the list of your accounts.

`load` reads these files into swissquote's own database, which wealthdb
reads. From the year-end Portfolio Performance statements, it also reads
your positions at the end of each past year.

Swissquote offers private clients no interface through which a program
can read their portfolio, so swissquote reads the e-banking website
([why](DESIGN.md#why-the-web-ui)).

swissquote is one of wealthdb's collectors. See [the architecture
overview](../../DESIGN.md) for how the parts of wealthdb fit together,
and [collectors/README.md](../README.md) for what every collector
shares. [DESIGN.md](DESIGN.md) says how swissquote reads the e-banking
and what its database holds, and [the adapter
doc](../../wealthdb/docs/adapters/swissquote.md) how wealthdb reads that
database.

## What you need

- A Swissquote e-banking login: your username and password.
- Your phone, set up for Swissquote's **Mobile Level 3** sign-in. Each
  new sign-in sends a request to it, which you approve.

A saved sign-in lets swissquote download with no one there. Once
Swissquote ends that sign-in, `wealthdb refresh --unattended` names
swissquote at the end. A new sign-in then needs you at the terminal.

## Setup

1. Run `wealthdb config` and pick **Swissquote** among your banks.
2. In a checkout, build the image once with `make build-swissquote`.
   An installed copy fetches it by itself at the first run.
3. Run `wealthdb refresh`. It asks for your username and your password.
   Press Enter at the password to leave it out: `login` then asks for
   it at each sign-in. Then `login` shows an operation number. Check
   that your phone shows the same number, then approve the request
   there.

Your credentials are kept in `~/.secrets/swissquote.env`, as
`SWISSQUOTE_USERNAME` and `SWISSQUOTE_PASSWORD`. `login --username NAME`
overrides the username. Without `SWISSQUOTE_PASSWORD`, `login` asks for
the password and does not show it as you type.

## Examples

`wealthdb refresh` runs every step for you. Each step is also a command
of its own:

```sh
make build-swissquote                                   # from the repo root: the image and the shared base-playwright image

wealthdb collect swissquote login                       # sign in; approve the Mobile Level 3 push
wealthdb collect swissquote login --check               # is the stored session alive? no push
wealthdb collect swissquote download --dry-run          # check the session and the pages, export nothing
wealthdb collect swissquote download                    # last ~90 days (every collector's default)
wealthdb collect swissquote download --lookback 2y      # a longer window
wealthdb collect swissquote load                        # read new runs into the database
wealthdb collect swissquote load --force                # rebuild the database from every run; it replaces the old one once complete
wealthdb collect swissquote prune --dry-run             # show what prune would delete
```

Each command's `--help` lists every flag.

## Session and MFA

- **Sign-in.** `login` opens the e-banking start page
  (`/sqc-web-client-portal/`). Swissquote's sign-in gateway (F5 BIG-IP)
  sends it on to the sign-in form at `/my.policy`. `login` fills in the
  form and waits for the **Mobile Level 3** page.
- **Operation number.** `login` prints the operation number as soon as
  the page shows it. Compare it with the number on your phone before
  you approve.
- **Approval.** `login` waits for the approval for up to
  `--mfa-timeout` seconds (default 300). Every 60 seconds it opens the
  start page again, as a backstop. If the request is not approved yet,
  Swissquote then sends a new one to the phone, and `login` prints its
  new number.
- **Refused sign-in.** When the sign-in form shows again after it was
  sent, `login` stops at once. It prints Swissquote's own error text
  when the page shows one. The credentials may be wrong, or the sign-in
  expired. With `--screenshot-dir`, the screenshot and the page's
  HTML, with secrets removed, are saved there.
- **Skipped approval.** Swissquote sometimes skips the request for a
  device it saw recently. `login` then finishes at once.
- **Saved session.** The browser's cookies and local storage are saved
  to `~/.secrets/swissquote-state.json`, which only you can read (mode
  `0600`).
- **Lifetime.** Swissquote decides how long a sign-in lasts. Expect to
  sign in again at least once per working session. `download` does not
  renew the session. When Swissquote sends it back to `/my.policy`, it
  stops and asks for a new `login`.
- **New device.** Swissquote recognizes the devices that sign in. The
  first sign-in from a new IP address may add a "verify this device"
  step, such as an email link or an SMS code. `login --screenshot-dir
  DIR` saves a screenshot at each step, which shows what the page asks
  for.

Each new sign-in needs a tap on the phone, so a person starts it.
`login --check` and `download --dry-run` reuse the saved session and
never sign in.

## Output

The files land in swissquote's data folder,
`$XDG_DATA_HOME/wealthdb/swissquote/`, normally
`~/.local/share/wealthdb/swissquote/`:

```
20260101T120000Z/                one dump per run (UTC timestamp)
├── transactions_000.csv         one CSV for the whole --lookback window
├── positions.xls                Positions export (securities only)
├── position_details.json        long name + ISIN per position
├── list_of_assets.xls           cash per currency + FX rates
├── account_overview.pdf         portfolio-summary PDF (not parsed)
├── accounts.json                {account_product, account_external_id} per account
├── documents/<docid>.pdf        eDocuments
└── run.json                     manifest + status
manual/                          documents obtained outside the walk
swissquote.db                    silver SQLite
```

Each `download` saves its files in a new folder, named by its start time
in UTC. A document that an earlier complete run already holds is not
fetched again. `swissquote.db` is swissquote's own database.

`manual/` is for documents you get from Swissquote some other way, such
as the yearly e-tax statement PDF, which costs extra. On each run,
`load` records every new file in it.

## Run status and pruning

Every collector follows the same rules for runs and for `prune`
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
For swissquote:

- `load` skips a run folder with no `run.json`, or one whose `status`
  is not `complete`. A `run.json` without a `status` loads.
- `load` also skips, with a warning, a run folder whose `run.json`
  cannot be read. The other run folders still load, and `prune` keeps
  that one.
- A failed `download` deletes its own unfinished run folder. With
  `--debug` it keeps the folder, so that the captures survive the
  failure they explain.
- A document that cannot be fetched as a PDF does not fail the
  `download`. The run counts as complete without it, and names it under
  `failed_documents` in `run.json`. `download` then exits with status 4,
  which means it came back short. The next `download` fetches the
  document.
- A `download` that finds no customer number fails, since `load` cannot
  read a run without one. It looks for the number in the positions
  file's name, in the document links, and in an account list that holds
  one account.
- `download --debug` saves the page's HTML and a screenshot in the run's
  `screenshots/` folder. It does so at three points: the portfolio
  overview, the transactions page, and the document list once its
  period is widened.
- `prune` deletes the run folders that `load` skips, such as one left by
  a hard kill or one that `--debug` kept. From a complete run it deletes
  only `screenshots/`. It never touches `manual/`.
- `--screenshot-dir` and `--trace` write outside your data, to the
  `/debug` folder. `--trace` needs `--screenshot-dir`.

## Caveats

- **Website changes.** After Swissquote redesigns a page, swissquote
  may not find what it looks for there. The run then fails with an
  error that names the page element it missed. It never writes an empty
  CSV. A `--trace` bundle helps with a bug report.
- **The transactions period.** `download` sets the period, reads it back
  and clicks "Apply". When one of these does not work, it logs a warning
  and exports what the page lists, which can be another period. `load`
  takes the days covered from the rows themselves.
- **Guide pop-ups.** The e-banking's in-app guides (Pendo) can cover the
  export buttons. `download` removes them from the page first (see
  [AGENTS.md](AGENTS.md) §1).
- **Renamed CSV columns.** Swissquote sometimes renames a CSV column
  while the page stays the same. `load` then fails on the unknown
  column name rather than skip it.
- **A blank last cell in the XLS header.** The XLS export sometimes ends
  its header row with a blank cell, and sometimes not. The checks ignore
  blank cells at the end, but still fail on any change to a named
  column.
- **Several accounts per login.** swissquote handles them, but no test
  covers more than one account.

## Read-only

See [AGENTS.md](AGENTS.md) for the pages the collector may open and the
ones it must never touch.
