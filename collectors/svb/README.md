# svb — SVB historical sideload

svb reads an archive of SVB statements that you keep as PDF files. It
handles three kinds of statement:

- **Wealth Advisory brokerage** accounts, held in custody at NFS
  (numbers of the form `SV[MRT]-NNNNNN`);
- **Private Bank deposit** accounts;
- **mortgages**.

SVB wound down in 2023, so this is **historical data with no live
feed**. There is no `login` or `download`, only `load`. You put the PDFs
in a folder, and `load` reads them. `wealthdb refresh` runs this `load`
with every other collector, then `wealthdb load -a`. It never runs
`wealthdb reload`. So after a change to the archive, reload the three
sources by hand (see [Gold registration](#gold-registration)).

`load` writes one database for each kind of statement. Each one has the
same layout as the database of the `fidelity-web` collector, so wealthdb
reads it the way it reads Fidelity data. Each gets a source ID of its
own: `svb`, `svb-deposit` and `svb-mortgage`. [DESIGN.md](DESIGN.md)
explains:

- why the three kinds cannot share an ID;
- why they stay apart from `fidelity-web`;
- how a value carries forward over months with no statement, and how a
  zero a statement states is kept.

## Layout

```
$XDG_DATA_HOME/wealthdb/svb/        # the data dir (override: --data-dir)
├── bronze/                         # the statement archive, searched recursively
│   ├── <account>/<statement>.pdf   # the statement PDFs, in any folder layout (PII)
│   ├── derived-marks.xlsx          # optional performance workbook of
│   │                               # month-end account values, to fill the
│   │                               # brokerage months no statement covers
│   │                               # and record each month's stated flows
│   │                               # (PII; --derived-marks)
│   └── signature.txt               # page-1 guard substrings, one per line (PII)
├── svb.db                          # built silver, brokerage (override: --silver-db)
├── svb-deposit.db                  # built silver, deposit accounts (if any)
└── svb-mortgage.db                 # built silver, mortgage loans (if any)
```

Put the statement PDFs in `bronze/`, in any folders you like. `load`
searches it all. PII marks a file that holds personal data. Beside the
PDFs, `bronze/` can hold two optional files:

- `signature.txt` holds text from page 1 of the brokerage statements:
  one line for each name an account is held under. It keeps a brokerage
  statement filed by mistake from loading (see [Build & run](#build--run)).
- `derived-marks.xlsx` is a performance workbook. It gives the value of
  each brokerage account at each month end.

For each month of a brokerage account, the workbook states the
beginning and ending value, the accrual, net additions, net gain,
income and fees. `load` keeps every month in `svb.db` (table
`stated_periods`). Only the ending value fills a month that no statement
covers. The other numbers never become transactions.

`load` tells the kinds of statement apart by the text of each PDF, and
reads each kind in its own way. At the end it prints a count of
everything it saw, by kind.

- It writes a new database only for a kind that the archive holds.
- When all statements of a kind leave the archive, its existing
  database is still rebuilt. So it ends up empty rather than out of
  date.
- When every statement of a kind is refused, the load stops instead,
  and leaves that database as it was.

The brokerage statements carry text. The deposit and mortgage
statements carry none, only images of the pages. So `load` renders each
page as a picture and reads its text with OCR (text recognition). It
uses Apple's Vision framework on macOS, with nothing to install, and
RapidOCR everywhere
else, a Python package that brings its own models. `requirements.txt`
picks the right one for each platform. So a first full load is slower.
After that, the saved results of each reading make it fast.

## Build & run

```sh
make build-svb                      # create the host venv + the extraction stack
wealthdb collect svb load           # rebuild every svb*.db from the PDFs in the data dir
# …or invoke the wrapper directly:
collectors/svb/svb load
```

`make build-svb` is for a checkout. `load` always rebuilds everything,
from the PDFs alone. It keeps the result of reading each PDF in the
collector's cache folder (`${XDG_CACHE_HOME:-~/.cache}/wealthdb/svb/` by
default, see
[collectors/README.md](../README.md#conventions-shared-across-collectors)),
so a later rebuild is fast. Other flags go through to `load.py`, for
example:

```sh
wealthdb collect svb load --statement-signature "<page-1 substring>"
```

A statement carries, at its top, the name its account is held under (its
registration). One archive can hold accounts under several names. So
`--statement-signature` can be given more than once, and a brokerage
statement must match at least one. A `signature.txt` with one piece of
text per line does the same.

`login` and `download` do nothing, since there is nothing to fetch.
Neither does `prune` (see below).

## Reclaiming disk (prune)

`prune` is a **documented no-op** here: it does nothing, on purpose.
The `bronze/` folder holds the statement PDFs and the workbook beside
them. They are what `load` reads, and the only copy. There are no
download folders and no debug files, so `prune` prints why and exits 0.
**The statement PDFs are never deleted.** See
[DESIGN.md](DESIGN.md#bronze-layout-and-prune) for the details.

## Gold registration

`load` writes one database for each kind of statement, and wealthdb
reads each under its own source ID. `wealthdb config banks` adds the
first entry, and each other one once its file exists. Written by hand,
they are:

```jsonc
{ "id": "svb",          "kind": "fidelity", "path": "${WEALTHDB_DATA_ROOT}/svb/svb.db" }
{ "id": "svb-deposit",  "kind": "fidelity", "path": "${WEALTHDB_DATA_ROOT}/svb/svb-deposit.db" }
{ "id": "svb-mortgage", "kind": "fidelity", "path": "${WEALTHDB_DATA_ROOT}/svb/svb-mortgage.db" }
```

- `kind: "fidelity"` makes wealthdb read them as it reads Fidelity data.
- wealthdb carries a value forward over months with no statement. The
  three IDs keep each kind of statement on its own when it does (see
  [DESIGN.md](DESIGN.md)).
- `account_overrides[<id>]` sets the type of each account (`tax_wrapper`
  and `management_style`).
- After each `load`, reload all three into wealthdb together
  (`wealthdb reload svb`, `wealthdb reload svb-deposit` and
  `wealthdb reload svb-mortgage`).
- Some trades, and some income or withholding rows that name a security,
  cannot be tied to a holding from the statements alone. They reach
  wealthdb with an `instrument_hint`. A `transaction_instruments[<id>]`
  entry ties them to the right holding.

The IDs above name one archive. An archive held under a different
registration is a separate run of the same collector, with its own:

- `--data-dir`;
- `--silver-db`;
- `signature.txt`;
- source IDs.

Its accounts are held by a different holder, so their values must not
carry forward together with these. A run whose archive holds only some
of the three kinds writes only their databases. Register just those.

## Tests

```sh
make test-svb
```

All test files are made up, so no real statements are needed. The tests
replace the PDF reader with a stand-in.
