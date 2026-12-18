# ubs-web

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to UBS
with your credentials and your multi-factor confirmations. Its browser is
a real one, set up so that the site cannot tell the difference. The
session it holds has **full rights**. It is the same login a person uses
to move money. UBS offers no login that can only read. Nothing but the way
this code is written keeps the session to reading. If malicious code were
ever introduced into this repository, its dependency chain, or the
container images it runs, it could act on your accounts with your full
authority and cause **irreversible financial damage, up to the total loss
of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach UBS's terms of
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
affiliated with, endorsed by, or sponsored by UBS or any other financial
institution; nothing in this repository is financial, legal, or tax
advice.

ubs-web collects your history from the e-banking website of UBS
Switzerland. It signs in as you, opens the pages a person would open,
and saves the files UBS offers for download. `load` then reads those
files into ubs-web's own database, which wealthdb reads.

It fetches:

- **Holdings:** one list for all your portfolios together, and one for
  each portfolio.
- **Cash account transactions:** the transactions of each cash account,
  as a CSV file and as a SWIFT MT940 file. `load` reads the CSV. The
  MT940 file is kept as a record of the balances.
- **Interest rates:** the credit and debit interest rates of each cash
  account. An account for which UBS states no rate shows no rate, not
  0%.
- **Portfolio trades:** the securities trades of each managed portfolio.
- **Documents:** the PDFs in the e-banking archive, such as account
  statements, statements of assets, tax statements, trade
  confirmations, fee notes and notices of corporate actions.
- **Credit cards:** each card account's transactions, its billing
  periods with their totals, and each period's statement PDF. UBS keeps
  about two years of these, and nothing older.

`load` also reads figures from the PDFs, back to the oldest one in the
archive:

- past holdings and what they cost;
- cash balances and movements;
- mortgage balances;
- payments;
- capital calls, and purchases made outside the exchange;
- the quarterly reports of private-market funds.

UBS has no interface through which a private customer's program can
read this history, so ubs-web reads the website
([why](DESIGN.md#why-this-design)).

UBS also delivers daily files over a second channel, PSN, which
[ubs-psn](../ubs-psn/) reads. PSN starts on the day UBS activates your
PSN agreement, and holds nothing older. With both collectors, wealthdb
combines them:

- For the dates before PSN starts, ubs-web is the only source.
- Where both carry the same event, wealthdb takes PSN's.
- Cards, mortgages and the portfolio trades come from ubs-web on every
  day, since PSN carries none of them. So do the interest rates of the
  cash accounts.
- ubs-web's current holdings add their details to PSN's holdings.

[DESIGN.md](DESIGN.md#relationship-to-ubs-psn) and
[the adapter doc](../../wealthdb/docs/adapters/ubs.md) say how the two
fit together.

ubs-web is one of wealthdb's collectors.
[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how the parts
of wealthdb fit together.

## What you need

- A UBS Switzerland e-banking login. ubs-web asks for your contract
  number.
- The UBS Access App on your phone. Each new sign-in shows a QR code in
  the terminal, and you scan it with the app.

Each new sign-in needs your phone, so `wealthdb refresh` runs ubs-web
only at a terminal, with you there. `wealthdb refresh --unattended`
skips it and names it at the end.

## Setup

1. Run `wealthdb config` and pick **UBS e-banking** among your banks.
2. In a checkout, build the image once with `make build-ubs-web`
   ([Build](#build)). An installed copy fetches it by itself at the
   first run.
3. Run `wealthdb refresh`. It asks for your contract number and saves
   it. Then it shows a QR code. Scan it with the UBS Access App. The
   first run then fetches everything UBS still offers.

Your contract number is kept in `~/.secrets/ubs-web.env`, as one line:
`UBS_CONTRACT_NUMBER=<contract-number>`. You can also write that file
yourself. When it does not exist, ubs-web reads the bank-wide
`~/.secrets/ubs.env` instead.

## Run

`wealthdb refresh` runs every step for you. Each step is also a command
of its own, for a run by hand:

```sh
wealthdb collect ubs-web login --check
wealthdb collect ubs-web login --qr-png /debug/qr.png
wealthdb collect ubs-web download --dry-run --screenshot-dir /debug/download
wealthdb collect ubs-web download --lookback 1y        # a wider window than the default 90 days
wealthdb collect ubs-web download --only cards         # one part only; the run is marked partial
wealthdb collect ubs-web load                          # read new downloads into the database
wealthdb collect ubs-web explore                       # record a session you drive over VNC
wealthdb collect ubs-web prune --dry-run               # show what prune would delete, delete nothing
wealthdb collect ubs-web prune                         # delete unfinished runs and old debug files
```

- `login` signs in and shows the QR code in the terminal. On a computer
  with no usable terminal, `--qr-png` also writes the QR code as a
  picture.
- `login --check` says whether the saved sign-in still works. It shows
  no QR code.
- `download` fetches the last 90 days. `--lookback` names another
  window, such as `1y`.
- `download --only` fetches one part only: `positions`, `transactions`,
  `rates`, `portfolio-transactions`, `documents` or `cards`. Its run is
  marked `partial`, and `load` reads it.
- `download --no-cards` skips the credit cards. `--no-card-statements`
  keeps the billing periods and their totals, and skips only the
  statement PDFs.
- `download --dry-run` checks the saved sign-in and the pages, and
  exports nothing. It never signs in.
- `load` reads the new downloads into ubs-web's database.

`login` is needed only when there is no live sign-in. `download` reuses
the saved one until UBS ends it, and UBS decides when that is. When
`download` says the session is dead, run `login` again.
[DESIGN.md](DESIGN.md#session-lifecycle) has the detail.

ubs-web runs in a container. Its credentials and data folders, and the
ways to move them, are the same as for every collector
([collectors/README.md](../README.md#conventions-shared-across-collectors)).
Two more folders are its own:

| Container path | Host path (default) | Purpose |
| --- | --- | --- |
| `/cache/collector` | `${XDG_CACHE_HOME:-~/.cache}/wealthdb/ubs-web` | what `load` has read from each PDF, kept so that later loads reuse it |
| `/debug` | `~/.cache/wealthdb/debug/ubs-web` (`UBS_WEB_DEBUG_DIR`) | screenshots, Playwright traces and QR pictures when a flag asks for them, and every `explore` recording |

Give each debug flag a path under `/debug`, such as `/debug/qr.png`.
That keeps debug files out of your data.

## Where the files go

ubs-web keeps its files in its own folder of the data root, normally
`~/.local/share/wealthdb/ubs-web/`:

- Each `download` saves its files in a new folder, named by its start
  time in UTC, such as `20260101T120000Z/`. The `run.json` in it lists
  what the run fetched and whether it finished.
- `ubs-web.db` is ubs-web's own database. `load` writes it, and
  wealthdb reads it.
- `supplied-documents/` is for PDFs that UBS made for you on request.
  They appear in no e-banking list, so `download` cannot fetch them.
  `load` reads every PDF in this folder, whatever its name. It tells
  what each one is from the text it prints, and skips one the archive
  already holds. `prune` never deletes this folder.

[DESIGN.md](DESIGN.md#bronze-layout) draws the whole folder, and
[DESIGN.md](DESIGN.md#silver-schema-and-gold-merge-contract) lists the
tables of the database.

## A run that comes back short

`download` exits with status 4 when a part of the run brought back less
than it asked for. The run is still saved, and `load` reads it. The
run's `run.json` says what is missing:

- A cash account's `csv_gaps` lists the date ranges whose export UBS
  did not deliver.
- `cards.errors` says what failed on the cards.
- The `missing` list names the rest:
  - `positions: <view>`: a holdings view that gave no file in two
    tries.
  - `positions: no portfolio links on the homepage`: the start page
    links no portfolio, but the default holdings view shows a security.
  - `transactions: <short>`: a cash account whose export failed with an
    error.
  - `portfolio-transactions: no portfolio`: the start page links no
    portfolio, and the default holdings view does not show a login
    with cash accounts only.
  - `portfolio-transactions: <n> of <m> views`: portfolios that could
    not be switched to or exported. The count also includes repeats:
    when the start page links more than one portfolio and every export
    names the same one.
  - `documents: <n>`: documents that could not be fetched.
  - `documents: <since>..<until>`: a date range whose documents the
    list could not show in full.

A saved file counts only when it holds what was asked for:

- A holdings file starts with the holdings header.
- Each portfolio's holdings file names a different set of portfolios
  from the file of every other portfolio.
- A transactions CSV has an `IBAN:` line.

After a holdings view gives no file, the page is loaded again. So an
export that is still under way cannot land in the next view.

## Driving an `explore` session

`explore` records a session that a person drives by hand. It is for
finding out how the website works, and it writes nothing to your data.
It is the one command that shows the browser window. The browser runs
on a virtual screen inside the container, which you see with a VNC
viewer. The wrapper picks a free port between 5900 and 6000 on your
computer. At the start, the container prints the address and a password
that works once:

```
explore: VNC ready on 127.0.0.1:5901
explore: password (single-use):  <generated per run>
```

Connect a VNC viewer to that address. On a Mac, `open
vnc://localhost:5901` does it. When ubs-web runs on another computer,
forward the port first with `ssh -L 5901:127.0.0.1:5901 <host>`. Then
sign in and move around. Nothing in the session is scripted: `explore`
only records what is done. The read-only rules of
[AGENTS.md](AGENTS.md) §1 apply to the person who drives it.

**Stop with Ctrl-C**, not by closing the browser window. Both end the
recording and write out its files. Only Ctrl-C also saves the sign-in,
so that `download` can reuse it without a new QR scan.

The recording lands in a new folder of the `/debug` mount, named by its
start time in UTC:

| File | What it holds |
| --- | --- |
| `network.jsonl` | every request and response, with headers and text bodies. It is written line by line, so a crash keeps what was seen. It shows what data lies behind each page. |
| `network.har` | the same traffic, for a HAR viewer. It is written only on a clean exit, and then rewritten without the credentials. |
| `clicks.jsonl` | one record per click, with what a script needs to find the same button, plus page changes, downloads, and the session's start and stop. |
| `dom/<NNN>/` | the HTML of each screen whose structure is new (one file per UBS frame), with a screenshot and the page addresses. |
| `downloads/` | every file downloaded in the session. A number in front of each name keeps a later file from overwriting an earlier one of the same name. |
| `trace.zip`, `trace-chunks/` | only with `--trace`. Nothing is removed from a trace: it holds every value typed into a form, so nothing can mask it afterwards. |

These files hold real account data, and identifiers that nothing
masks. A trace also holds the credential itself. A trace cannot be
changed afterwards, so nothing masks the credential in it
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
The files stay outside your data and outside the repository. Nothing
taken from them belongs in a file that git tracks (root
[AGENTS.md](../../AGENTS.md) §4). `prune` deletes them once they are
old enough, with the rest of the debug folder.

## Reclaiming disk

`prune` frees disk space. It follows the safety rules every collector
shares
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
For ubs-web it deletes:

- a whole run folder that `load` skips. That is a run that crashed
  (status `in-progress`, or no `run.json`), or a legacy `dry-run`
  folder. `--dry-run` itself writes no folder at all;
- the `screenshots/` folder of a run it keeps;
- old files in the `/debug` folder, `explore` recordings included.

A `partial` run from `--only` is read by `load`, so `prune` keeps it.

`download --debug` saves the page's HTML and a screenshot at these
points, in the run's `screenshots/` folder:

- `10-home`: the start page, where ubs-web finds the accounts and the
  portfolios. When it finds no accounts or no portfolios, it only warns,
  so this capture is the only record of why.
- `15-positions-<view>-no-csv`: the page of a holdings view that gave
  no file. Each view is tried twice, the second time with a longer
  wait.
- `15-positions-failed`: the page where the holdings step failed with
  an error.
- `20-txn-<short>-failed`: the page where an account's transaction
  export failed with an error.
- `20-txn-<short>-no-csv`: the page where a CSV export gave no file,
  before any dialog it opened is closed.
- `25-portfolio-txn-failed`: the page where the portfolio trades step
  failed with an error.
- `30-documents`: the document list, whose counts ubs-web reads to
  split a long date range into shorter ones.

They are off by default, and `--dry-run` writes none.

## Headless remote host

ubs-web also runs on a Linux computer with no screen, such as an
always-on home server or a small rented server (a VPS). The browser
runs without a window inside the container. The QR code shows in the
terminal, and you scan it with your phone as usual.

**A new device.** UBS recognizes the devices that sign in to its
e-banking. The first sign-in from a new IP address is likely to add a
step that confirms the device, on top of the QR code. A first `login`
with `--screenshot-dir` saves screenshots of what UBS asks for. The
other way is to sign in once by hand, before the first `login`. Use a
browser that goes out through the same IP address, for example over SSH
port forwarding.

## Container build

The browser and the PDF tools are large, so ubs-web runs in a Docker
container. Its image builds on the shared `wealthdb/base-playwright`
image, which pins
`mcr.microsoft.com/playwright/python:v1.66.0-noble` (Chromium and its
OS deps under `/ms-playwright/`). `requirements.txt` pins the
Playwright Python package to the same version. `make update` bumps
both, and the Chrome version the browser reports, in lockstep.

### Build

```sh
make build-ubs-web      # from the repo root; builds the base images first
```
