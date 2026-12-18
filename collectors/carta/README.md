# carta

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
Carta with your credentials and your multi-factor confirmations. Its
browser is a real one, set up so that the site cannot tell the difference.
The session it holds has **full rights**. It is the same login a person
uses to move money. Carta offers no login that can only read. Nothing but
the way this code is written keeps the session to reading. If malicious
code were ever introduced into this repository, its dependency chain, or
the container images it runs, it could act on your accounts with your full
authority and cause **irreversible financial damage, up to the total loss
of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Carta's terms of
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
affiliated with, endorsed by, or sponsored by Carta or any other financial
institution; nothing in this repository is financial, legal, or tax
advice.

This collector reads your own holdings on [carta.com](https://carta.com).
Private companies and funds keep their records of who owns what on
Carta, and a holder sees their own part there. The collector only reads.
It fetches:

- your stakes in private companies: share certificates, stock options
  (with their strike price and vesting), RSUs and RSAs, warrants, SAFEs
  and convertible notes;
- for each option exercise: the date, the shares, the strike price, and
  the share's fair market value at exercise as the company's 409A
  valuation set it;
- your stakes in funds as a limited partner: the capital account, and
  the capital calls (requests to pay in part of what you committed);
- the documents: K-1s, capital-account statements, capital-call and
  distribution notices, and financial statements.

These holdings have no ticker and no market price. Carta's interface for
programs is by invitation only, and not open to individual holders. So
the collector signs in to the website in a hidden browser, and asks for
the same data that the website's own pages ask for.
[DESIGN.md](DESIGN.md) §1 says how that path was chosen.

What you need:

- your Carta email and password;
- the code Carta asks for at sign-in. You type it in the terminal.

[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how wealthdb
fits together.

## Quick start

The easy way: pick Carta in `wealthdb config`, then run
`wealthdb refresh`. It asks for your email, your password and the code,
then downloads and loads everything. The steps below do the same by
hand.

```sh
# 1. In a checkout only: build the image and the shared base-camoufox
#    image under it, from the repo root. An installed copy needs no build.
make build-carta

# 2. Put the credentials in ~/.secrets/carta.env (chmod 0600). At a
#    terminal, login asks for them when there is no such file yet.
#      CARTA_USERNAME=login-email
#      CARTA_PASSWORD=password

# 3. Sign in. It asks once for the code, at the terminal.
wealthdb collect carta login

# 4. Download, then load the download into the collector's own database.
wealthdb collect carta download
wealthdb collect carta load
```

Cheaper runs:

```sh
wealthdb collect carta login --check          # exit 0 if the session is valid, 1 if not, 3 if it cannot tell
wealthdb collect carta download --dry-run     # list the companies and funds held; write nothing
wealthdb collect carta download --no-documents
wealthdb collect carta load --force           # rebuild the database from every download
wealthdb collect carta prune --dry-run        # print what prune would delete
```

`download --dry-run` uses the stored session and never signs in.
`explore --fresh` wipes the saved browser profile first, so the next
`login` asks for the code again.

Carta refreshes most data once a day, around noon US Eastern time. A
second run on the same day adds nothing.

## Verbs

| Verb | What it does |
| --- | --- |
| `login` | Fills in Carta's sign-in form, email first and then password, and asks for the code at the terminal. It types your details and the code only into a page on Carta's own sign-in site. The session is kept in a saved browser profile. `--check` asks whether the session still works, without sending a code. |
| `download` | With the stored session, reads the data that Carta's own pages read, and only reads. It saves the company stakes, the fund stakes and the documents into one folder per run. |
| `load` | Puts the downloads into the collector's own database. It dates each change by the event behind it, such as an exercise or a fund statement, not by the day of the download ([DESIGN.md §5.1](DESIGN.md#51-event-driven-change-deltas-migration-0002)). A second run over the same downloads changes nothing. |
| `prune` | Frees disk space: `screenshots/` in finished downloads, whole downloads that did not finish, and what `explore` recorded. |
| `explore` | A tool for developers. It opens a browser over VNC and records a session driven by hand: a network record, a network log and a click log. Run it again when Carta changes its site. |

A download reuses a document it already holds from an earlier run, where
that is safe ([DESIGN.md §3](DESIGN.md#3-discovery-via-explore)).
`--documents-force` turns that off. `--no-documents` skips the
documents, which take most of a run's time, and `run.json` records
`skipped=true`.

## When a run is short or fails

- `download` exits 6 when it finds no signed-in session. Run
  `wealthdb collect carta login`, then download again.
- It exits 4 when the documents came back short: their list could not
  be read, or a document could not be fetched.
- It exits 1 when it cannot read the ids the rest of the run is built
  from: your own id as a holder, or the id of the organization that Carta
  files your portfolio under. Carta may have changed its site, and the
  log suggests running `explore` again.
- Other reads that Carta refuses, such as the optional pages of a
  company or a fund, are noted in `run.json` under `errors`. They do not
  change the exit status, because some of those pages may refuse on any
  run.

## Output

Each download lands in `$XDG_DATA_HOME/wealthdb/carta/<UTC-ts>/`. Its
layout is in [DESIGN.md §4](DESIGN.md#download--per-surface-bronze-capture).
The collector's own database is `carta.db` beside it.
[DESIGN.md §5](DESIGN.md#5-silver-schema) describes each of its tables.
[`docs/adapters/carta.md`](../../wealthdb/docs/adapters/carta.md) says
how they reach the reports.

For each company, two optional CSV files of your own can stand in for
what Carta no longer shows: the share value over time, and the payments
of a sale. They go in `$XDG_DATA_HOME/wealthdb/carta/`, and
[DESIGN.md §5.1 and §5.2](DESIGN.md#51-event-driven-change-deltas-migration-0002)
give their format.

`prune` follows the
[rules that every collector shares](../README.md#debug-artifacts-run-status-and-pruning-bronze).
From a finished download it removes only `screenshots/`: the landing
page and its screenshot, which `download --debug` saves.

## Read-only

On Carta, a holder can exercise options, sell or transfer shares, and
move money. A login can also reach the pages where companies and fund
managers run their own records. All of that is out of scope.
[AGENTS.md](AGENTS.md) lists the allowed and forbidden pages. Company
names, share counts, strike prices, fair market values, vesting
schedules and tax documents are private and never enter the repo.
