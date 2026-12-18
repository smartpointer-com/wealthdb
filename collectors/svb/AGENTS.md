# Notes for Claude / coding agents

Shared, repo-wide ground rules (authentication discipline, no PII in
source, git/commit conventions) live in the repo-root
[AGENTS.md](../../AGENTS.md). The svb-specific surface below applies on top of
those shared rules.

## What makes this collector different

`svb` is a **one-shot historical sideload**, not a recurring collector. It has
**no source to fetch from**: SVB wound down in 2023, so its statements are a
fixed archive. The collector reads its brokerage, deposit and mortgage
statement PDFs. There
is **no `login`, no `download`, no auth, no MFA, no Docker, no browser** — only
`load`, which parses the statement PDFs in the data dir into the silver
SQLites. Most of root [AGENTS.md](../../AGENTS.md) §1–§3 (read-only sessions,
never weaken auth, protect the cookie jar) does not apply here: there is no
session and no credential.

It deliberately **reuses the fidelity-web silver schema and gold adapter**.
`load.py` builds one silver DB per statement family in the fidelity silver
shape — `svb.db`, `svb-deposit.db`, `svb-mortgage.db` — each registered in gold
under its own id (`{ "id": "svb" | "svb-deposit" | "svb-mortgage", "kind":
"fidelity" }`), so the existing Fidelity adapter projects all three. The ids are
separate from `fidelity-web`'s and from each other, which is load-bearing for
the per-source carry-forward (see [DESIGN.md](DESIGN.md)). The
`migrations/*.sql` here are copies of the fidelity-web silver schema
migrations, and MUST stay schema-compatible with that gold adapter: a
fidelity-web migration that changes a shape svb writes or the adapter reads has
to be copied here, while one that touches neither needs no copy (DESIGN.md
§Migrations lists the current exceptions). Keep those in lockstep, do not let
them drift.

## Two extraction stacks, one of them OCR

The brokerage statements have a text layer; the deposit and mortgage statements
have none at all, and are rastered and read by OCR — Apple's Vision framework on
macOS, RapidOCR elsewhere. **Neither is privileged: this suite is not macOS-only,
and a change here must keep both working.** The two do not read a page
identically, so nothing may depend on the exact characters one of them returns.

What makes that safe is that **every OCRed deposit section is gated on the
statement's own arithmetic**, and a section that does not close contributes
nothing. Never relax a gate to recover coverage: a plausible wrong balance is
worse than a missing one. A mortgage statement states no sum to check its
principal against, so that figure is taken as read once the loan number, the
date and the principal come through. The gates are also what allow the
patterns to tolerate the characters OCR loses, and what drives the retry at a
finer raster — the one engine-specific difference, handled once rather than
per pattern.

## 1. The statement PDFs are pure PII — never copy them into the repo

Root [AGENTS.md](../../AGENTS.md) §4 (no private information in source) applies
in **full force** and is the single most important rule for this collector.
The real statement PDFs name a real holder, account ids — the brokerage
`SV[MRT]-NNNNNN`, a 10-digit deposit account number, a 10-digit loan number
(printed under both `Account Number:` and `MORTGAGE LOAN NO.`) — holdings,
counterparty names in the deposit ledger rows, and exact balances. The deposit
account number is also re-stamped *inside* ledger rows as an `ID: NNNNNNNNNN`
continuation line, so even a single pasted transaction row carries it
mid-description. The `signature.txt` page-1 guard contains a real
registration string. A performance workbook of month-end account values is
PII on the same footing, and is easy to overlook because it is a spreadsheet
rather than a statement: one sheet per account, named by that account's own
serial, every row a real month-end value. None of that may ever reach a tracked file — not source, not
comments, not commit messages, not test fixtures. All three inputs live
**only** under `$XDG_DATA_HOME/wealthdb/svb/` (outside the repo); the PDFs, the
workbook and the derived `*.db` files are git-ignored as a backstop, but the
primary rule is **do not author repo content from real statements**.

**Synthetic placeholders only**, exactly as in the tests: all-zero account
serials — the `SV[MRT]-NNNNNN` shape for brokerage, all-zero 10-digit serials
for the deposit accounts and the loan, distinguished only by the last digit —
example tickers (`AAAA` / `BBBB` / `VOO`), synthetic 9-char CUSIPs and OCC
option codes, round example amounts, and a fabricated registration signature.
The pre-commit grep of root [AGENTS.md](../../AGENTS.md) §4 applies: any
real account id, holder name or amount, before the first `git add`.

## 2. `load` is a full, reproducible-from-bronze rebuild

`load.py` rebuilds the silver DBs from the PDFs on every run —
`svb.db` plus the `-deposit` and `-mortgage` DBs that `silver_paths()` derives
beside `--silver-db` — so it is idempotent and reproducible from the bronze
archive alone. Each is built beside the old one, which it replaces once every
family is committed. A family the archive does not hold gets no DB, so a
single-family archive leaves none empty beside its own; one already built is
still rebuilt after its family leaves the archive, so it empties rather than
going stale; one whose statements are all refused stops the load instead,
as does one at a schema version newer than the code's migrations.
Every input sits under `--bronze-dir`: the statement PDFs, the
`signature.txt` page-1 guard, and the optional `derived-marks.xlsx` workbook.
It writes those SQLite DBs and a parse cache in `parse-cache/` under
`--parse-cache-dir`; there is no network call and no credential, and it never
writes back into the input PDFs.

## 3. Modeling invariants — do not silently change

The three-way split into one silver DB and one gold source id per statement
family (a single id makes the families close each other — see
[DESIGN.md](DESIGN.md)), the rules that bound a derived mark to an interior gap
inside an account's own coverage, the carry-forward (a statement with neither a
holdings table nor a stated total is skipped so the account carries its last
real value forward), the real-zero rule (a `$0` month comes only from a stated
`$0`, and a zero is never treated as a closure), the option-leg PK
disambiguation, the loan row dated the morning after its statement (gold's
interest/principal split reads it that way), and the Activity sign conventions
are all load-bearing — see [DESIGN.md](DESIGN.md). Changing any of them shifts
the gold history; do it deliberately, with the tests updated.

So is the instrument-link proof. A row that moves a quantity is linked to a
holding only when the statements' quantities force it; a name only proposes
the candidates. Never relax that to a name match to recover coverage: a
plausible wrong trade link moves money between asset classes in every report,
and an unlinked row is at least visibly untracked. The name pass for
dividends, withholding and interest is the one place a name decides, and only
because such a link moves no amount, section or class. Its guards — one
answer only, the sibling veto, the proven trades' veto, the half-year horizon
([DESIGN.md](DESIGN.md)) — must not loosen to "the closest name" or a longer
horizon, and the pass must never reach a row that moves a quantity. Nor may a
link change what a row already is — its activity id, description and amount
are what gold's pins and categorization key on.

The canceled-booking pairing is as strict: a cancellation takes a booking out
of silver with it only for exactly the opposite quantity and amount, under the
same name in the same account. A looser match silently drops a real trade from
the cash flow.

The signs deserve their own warning. Gold reads a wire's direction off the
amount's sign alone. It reads a transfer's direction off the quantity's sign
when shares moved, else off the amount's. A transfer row whose two signs
disagree becomes a journal with no direction. An inverted parse therefore
reverses a large transfer instead of failing. Two verb families print against
intuition: a withholding reversal is a credit and a dividend clawback a debit.
The corporate-actions section's transaction-value convention flips between the
archive's two statement templates. A sign fixture covers each of these, the
wires, and the `TRANSFERRED` / `RECEIVED FROM YOU` rows. For the four
`INTER BROKER` verbs a fixture covers only the load, which keeps the parsed
signs. No fixture shows how a statement prints such a row, so change their
parse with care.

## Authentication & private data

See the repo-root [AGENTS.md](../../AGENTS.md) §3 (authentication — N/A here,
there is no credential) and §4 (no private information in source — binding,
see §1 above).
