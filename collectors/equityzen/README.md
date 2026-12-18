# equityzen

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
EquityZen with your credentials and your multi-factor confirmations. Its
browser is a real one, set up so that the site cannot tell the difference.
The session it holds has **full rights**. It is the same login a person
uses to move money. EquityZen offers no login that can only read. Nothing
but the way this code is written keeps the session to reading. If
malicious code were ever introduced into this repository, its dependency
chain, or the container images it runs, it could act on your accounts with
your full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach EquityZen's terms of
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
affiliated with, endorsed by, or sponsored by EquityZen or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

This collector reads your own holdings on
[equityzen.com](https://equityzen.com). EquityZen is a marketplace
where investors buy shares of private companies before they go public
(pre-IPO). Each holding is an offering in one company. You hold it
through a **special-purpose vehicle (SPV)**: a small fund that owns the
company's shares for its investors. A fund of several companies shows
the same way. The collector only reads. For each offering it fetches:

- what you paid (the cost basis), the share count, the status, and the
  prices of closed deals that value the holding;
- the cash flows: what you paid in, and what was paid out to you;
- the offering's documents, such as capital-account statements and
  K-1s.

These holdings are private and hard to sell. They have no ticker and no
market price, and an SPV or a partnership holds them for you. The data
has the same shape as that of the [`angellist`](../angellist/)
collector, and is close to that of [`carta`](../carta/).

EquityZen offers individual investors no interface for programs. So the
collector signs in to the website in a hidden browser, with your
password and the 6-digit code. It saves the answers to the website's
own read requests. [DESIGN.md](DESIGN.md) records how that path was
found, what EquityZen answers, and how the data reaches the reports.

What you need:

- your EquityZen email and password;
- the authenticator app that gives your 6-digit EquityZen code.

[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how wealthdb
fits together.

## Examples

The easy way: pick EquityZen in `wealthdb config`, then run
`wealthdb refresh`. It asks for your email, your password and the code,
then downloads and loads everything. The steps below do the same by
hand.

```sh
# In a checkout only: build the image and the shared base-camoufox
# image under it, from the repo root. An installed copy needs no build.
make build-equityzen

# Credentials: ~/.secrets/equityzen.env, chmod 0600. At a terminal,
# login asks for them when there is no such file yet.
#   EQUITYZEN_USERNAME='buyer@example.com'   # alias: EQUITYZEN_EMAIL
#   EQUITYZEN_PASSWORD='...'

# Sign in. It asks once for the 6-digit code.
wealthdb collect equityzen login

# Download, documents included.
wealthdb collect equityzen download

# Load the download into the collector's own database.
wealthdb collect equityzen load
```

Checks that ask for no code and write no data:

```sh
wealthdb collect equityzen login --check          # exit 0 if the session is valid, 1 if not, 3 if it cannot tell
wealthdb collect equityzen download --dry-run     # read the list of offerings, write nothing
wealthdb collect equityzen prune --dry-run        # print the deletion plan
```

Other useful flags:

- `login --totp CODE` passes the code without a question.
- `download --no-documents` skips the documents.
- `download --documents-force` fetches every document again (see
  [Documents](#documents)).
- `load --force` rebuilds the database from every download.
- `explore --fresh` wipes the saved browser profile, so the next
  `login` asks for the code.

The values change only when a deal closes or a new statement arrives.
So a run each week or each month is enough.

## What it does

| Verb | What it does |
| --- | --- |
| `explore` | A tool for developers. It opens the site in a browser over VNC and records a network record with secrets masked, a network log and a click log. It fills in the sign-in form but never submits it. |
| `login` | Signs in with your email and password, then asks for the 6-digit code at the terminal. The saved browser profile keeps the session, so a later run with a live session asks for no code. |
| `download` | Clicks each tab of your portfolio (Ongoing, Closed, Exited) and saves the list of investments on each. It then opens each offering and saves its details. By default it fetches each offering's documents too. |
| `load` | Puts the downloads into the collector's own database: offerings, positions, cash flows, documents, and the figures read from capital-account statements and K-1s. An offering that a run holds no details for keeps the positions an earlier run worked out. A document that yields no figure keeps a stored row that has one. |
| `prune` | Frees disk space, with the rules that every collector shares. |

`download` always reads the full history. It accepts `--lookback` and
warns that the flag has no effect.

## When a run is short or fails

- `download` exits 6 when the session is not signed in. Run
  `wealthdb collect equityzen login`, then download again.
- It exits 4 when a tab gave no list, an offering gave no details or a
  document could not be fetched. The run is still complete, and `load`
  reads what it holds.

## Documents

`download` fetches each offering's documents, as PDF files and zip
bundles, with your signed-in session. A later run avoids fetches it does
not need:

- EquityZen can replace a statement, a K-1 or a financial report under
  the same id, and `load` reads figures from these. So they are always
  fetched and compared with the copy on disk. An unchanged copy is
  stored once, as a hard link to the earlier file. A changed one is
  kept.
- Signed legal and offering documents never change, and `load` reads no
  figures from them. When an earlier run holds the same document, it is
  linked in and the fetch is skipped.

[DESIGN.md §4](DESIGN.md#4-login-and-download) lists which documents
fall in each group.

## Output

Each download lands in `$XDG_DATA_HOME/wealthdb/equityzen/<UTC-ts>/`:

- `investments.json`: the list of investments on each tab
  (`getBuyerInvestments`);
- `offerings/<deal-slug>/detail.json`: the details of each offering
  (`getMyInvestmentDetails`);
- `documents/<deal-slug>/<doc-slug>.pdf`: the documents;
- `run.json`: what the run did, with short names and counts only.

A deal's short name (its slug) is a hash of the deal's id, so no company
name appears in a path. The collector's own database is
`$XDG_DATA_HOME/wealthdb/equityzen/equityzen.db`.
[DESIGN.md §5](DESIGN.md#5-silver-schema) describes its tables, and
[§6](DESIGN.md#6-gold-adapter) how they reach the reports. The reports
read it once the config lists it. `wealthdb config banks` adds it.

## Run status and pruning

`load` skips a download with no `run.json`, or one whose `status` is not
`complete`. A `run.json` without a `status` loads. `prune` deletes the
downloads that `load` skips. From finished downloads it removes
`screenshots/`, which `download --debug` writes. The rules that every
collector shares are in
[collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze).

## Read-only

See [AGENTS.md](AGENTS.md). EquityZen is a **live marketplace**. Its
site can place an order, sell through an Express Deal, reserve a place
in an offering, state an interest to buy (IOI), fund a purchase and sign
documents. All of
that is out of scope. The collector sends only requests that read, plus
the two requests that sign in. Company names, SPV and fund names, share
counts, cost basis and fair market values, and the contents of K-1s are
private and never enter the repo.
