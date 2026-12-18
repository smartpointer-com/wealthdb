# angellist

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
AngelList with your credentials and your multi-factor confirmations. Its
browser is a real one, set up so that the site cannot tell the difference.
The session it holds has **full rights**. It is the same login a person
uses to move money. AngelList offers no login that can only read. Nothing
but the way this code is written keeps the session to reading. If
malicious code were ever introduced into this repository, its dependency
chain, or the container images it runs, it could act on your accounts with
your full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach AngelList's terms of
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
affiliated with, endorsed by, or sponsored by AngelList or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

This collector reads your investments on [AngelList](https://angellist.com)
as a **limited partner** (LP): an investor who puts money into a venture
fund or an SPV and leaves the investing to its managers. An SPV
(special-purpose vehicle) is a small fund set up for one deal. The
collector only reads. It fetches:

- for each fund or SPV: your commitment (the amount you promised), the
  capital called (paid in so far), the amount invested, the
  distributions (paid back to you) and the fair value (what your stake
  is estimated to be worth today);
- portfolio totals and the unfunded commitments, the part of a promise
  not called yet. The totals are IRR (the yearly return, which counts
  when each payment was made), TVPI and DPI. TVPI is the total value as
  a multiple of the money paid in, and DPI the distributions alone;
- the dated cash ledger of the funding account, the AngelList account
  your investment money goes through: deposits, withdrawals,
  investments, payouts from deals and refunds;
- the tax documents: K-1s (as CSV and PDF) and fund financial
  statements.

What you need:

- an AngelList investor login, with its second step;
- a way to see a Firefox window over Screen Sharing (VNC), about once a
  month.

AngelList's interface for programs serves fund managers, not
investors. Its sign-in page has an invisible robot check, and it turns
away an automated browser. So you sign in by hand, in a normal Firefox
window that the collector shows you. The collector then keeps that
session and reuses it for about 27 days. There is no sign-in without a
person. [DESIGN.md](DESIGN.md) says how this works inside.

[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how wealthdb
fits together.

## Quick start

The easy way: pick AngelList in `wealthdb config`, then run
`wealthdb refresh`. When the session has lapsed, it opens the sign-in
for you at the terminal, then downloads and loads. The steps below do
the same by hand.

```sh
# 1. In a checkout only: build the image and its base images, from the
#    repo root (stock Firefox + Camoufox base; ~1-2 min on warm cache).
#    An installed copy needs no build.
make build-angellist

# 2. Get a session. A saved session that still works is reused at once.
#    Otherwise Firefox opens over VNC: connect, sign in (with your second
#    step), check that the portfolio loads, then CLOSE Firefox. The
#    session is saved when Firefox closes. Repeat about monthly.
wealthdb collect angellist login
#   (already valid) login: existing AngelList session still valid — cookie lifted to
#   (fresh login)   login: VNC ready on 127.0.0.1:<port>
#                   login: password (single-use):  <password>

# 3. Download (in a hidden browser; ~15s; reads only).
wealthdb collect angellist download

# 4. Load the download into the collector's own database.
wealthdb collect angellist load
```

Without a new sign-in:

```sh
wealthdb collect angellist download --dry-run    # walk the pages with the saved session, save nothing
wealthdb collect angellist load --force          # rebuild the database from every download
```

`download --dry-run` uses the saved session and never signs in. It lists
the tax documents but downloads none.

`login`, `download` and `load` need no password on file: you sign in by
hand. Only `explore` reads `ANGELLIST_USERNAME` and `ANGELLIST_PASSWORD`
from `~/.secrets/angellist.env`. It uses them to fill in the sign-in
form and never submits it (`--no-prefill` turns that off).

The folders can be moved like those of every other collector
([shared directory overrides](../README.md#the-wrapper--the-wealthdb-collect-contract)).
`ANGELLIST_DEBUG_DIR` moves the debug folder.

### Where the files go

Everything lands under `$XDG_DATA_HOME/wealthdb/angellist/`:

- `<UTC-ts>/`: one folder per `download` (`captures.jsonl`,
  `viewer.json`, `run.json`);
- `angellist-documents/`: the tax documents, shared by every run;
- `angellist.db`: the collector's own database.

The reports read the database once the config lists it.
`wealthdb config banks` adds it. [DESIGN.md](DESIGN.md#silver) lists its
tables, and [DESIGN.md](DESIGN.md#gold-mapping) says how they reach the
reports.

### Reclaiming disk

```sh
wealthdb collect angellist prune --dry-run   # print the deletion plan, delete nothing
wealthdb collect angellist prune             # delete it
```

`prune` follows the
[run rules that every collector shares](../README.md#debug-artifacts-run-status-and-pruning-bronze):

- It deletes each whole download that did not finish. A `download` that
  crashed leaves `status: "in-progress"` in `run.json`, or no `run.json`
  at all. `load` skips both already.
- From a finished download it removes only `screenshots/`. That folder
  holds the page captures and screenshots that `download --debug` takes
  of each page. `load` never reads them.

`load` takes a download whose `run.json` status is `complete` or
absent. It skips a download with no `run.json`, and one with any other
status. What `explore` records lands in the debug folder, apart from the
downloads. `angellist-documents/` and `angellist.db` are not downloads,
so `prune` never touches them.

## Verbs

| Verb | What it does |
| --- | --- |
| `login` | Gets a session. It reuses a saved session that still works, or opens Firefox for you to sign in by hand. [Signing in](#signing-in) has the details. |
| `download` | Opens AngelList's investor pages in a hidden browser with your session, and saves the data they load: positions, the portfolio summary, commitments, the funding account's ledger and the list of documents. It then downloads the tax documents. `--no-documents` skips them; they take most of a run's time. |
| `load` | Puts the downloads, and the K-1 CSV files and fund statements in `angellist-documents/`, into the collector's own database. |
| `explore` | A tool for developers, kept for the day AngelList changes its site. It records a session driven by hand: a network record with secrets masked, and network and click logs, under the debug folder. Flags: `--trace`, `--cookies`, `--dump-links`. |
| `prune` | Frees disk space (see [Reclaiming disk](#reclaiming-disk)). |

### Signing in

- `login` first looks in the saved Firefox profile. When it holds a
  session that has not expired, a hidden browser asks AngelList whether
  it still works. A live session is copied to
  `~/.secrets/angellist-cookies.json`, and `login` ends without opening
  a window.
- Otherwise it opens a stock Mozilla Firefox over VNC, for you to sign
  in by hand, with your second step. When Firefox closes cleanly, the
  session is copied.
- A Firefox closed before the sign-in finished keeps the saved session,
  and `login` fails.
- The session lasts about 27 days. There is no sign-in without a
  person.
- `--check` only asks whether the session works. `--fresh` skips that
  question and always opens Firefox.
- A K-1 or financial document that you download by hand in that Firefox
  is saved to `angellist-documents/` in the data folder.

## When a run is short or fails

- `download` exits 6 when it has no session, or AngelList turns the
  saved one away. Run `wealthdb collect angellist login`, then download
  again.
- It exits 4 when it misses a position, a part that `load` reads, or a
  document. The run still saves what it got, and `load` reads it.
- It exits 3 when AngelList answers none of its requests: no network, a
  robot check, or the site is down.

## Read-only & PII

See [AGENTS.md](AGENTS.md). The collector only opens the pages that show
an LP's investments, and saves the data those pages load. It never
clicks an invest, commit, fund, e-sign or settings control, and it stays
off any page for deal leads or fund admins. The data is highly
sensitive: it includes K-1 details and, on the commitments page, bank
and wire instructions. It lives only under
`$XDG_DATA_HOME/wealthdb/angellist/` and `~/.secrets/`, never in the
repo. Names and IDs of funds and deals are read at run time, never
written into the code.
