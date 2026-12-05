# Notes for Claude / coding agents

Shared, repo-wide ground rules (authentication discipline, no PII in
source, git/commit conventions) live in the repo-root
[AGENTS.md](../../AGENTS.md). The trumpaccount-specific surface below
applies on top of those shared rules.

This collector targets **trumpaccount.com**, the web app of the Trump
accounts. A Trump account is a US savings account for a minor under IRC
§530A: a traditional IRA set up for a child. Robinhood builds and runs the
app for the US Treasury. Robinhood Securities is the trustee, Robinhood
Financial the broker-dealer, and BNY the Treasury's financial agent.
Scope is one account kind, **the 530A account, read-only**, as far as the
app serves it: balance, holdings, activity, statements and tax documents.
A login can hold the accounts of several children. Each one is in scope,
and nothing else the login reaches is.

The surface is mapped in DESIGN.md §A–§F. The app is a single-page app
on trumpaccount.com over Robinhood's API hosts. reCAPTCHA Enterprise
guards the sign-in, and every data call carries only a bearer token. The
allow list below is stated against the mapped calls, and still errs wide
on the forbid side where a surface is unmapped. Never widen it without
the user opting in in writing. Mapping a new endpoint does not widen
scope.

The runtime is a Camoufox sign-in, then reads by `fetch()` inside the
page with the app's own token (DESIGN.md §H). **`download` is the one
verb that signs in**, and `login` folds into it: the app signs itself out
after an idle spell, so the profile rarely keeps a session (DESIGN.md
§G). `download` reuses a live session or signs in with the SMS code typed
at the terminal. Without a terminal and without a session it exits 6 and
submits nothing. `vnc-login` is the same walk behind a hand-driven
sign-in.

## 0. Never run a real session unprompted

Root [AGENTS.md](../../AGENTS.md) §2 applies with extra force here.
Every sign-in fires an SMS challenge at a real phone (DESIGN.md §B, §G).
The token request also carries a Google reCAPTCHA Enterprise score that
no terminal can answer. Treat sign-ins as a small budget.

Allowed without asking:

- reading code, config and docs, and reading an existing capture under
  the debug dir;
- `make build-trumpaccount` / `make test-trumpaccount`, unit tests,
  `--help` on any verb, and a bare `login` (a no-op);
- `login --check`: it opens `/login` on the stored profile and reports
  whether the app is signed in. It fills and submits nothing, so no
  challenge fires;
- `prune` (host-side file walk; `--dry-run` first).

Not allowed unless explicitly asked: anything else that touches the live
site. That covers a real `explore`, `download` or `vnc-login`, and "just
checking the selectors" against the live sign-in page. `download
--dry-run` never signs in, but it reads and writes the account list on a
live session, so it is asked for too. Every live run is explicitly
requested with the user present. Never fire sign-ins in quick
succession.

## 1. Read-only access — never trigger writes

Root [AGENTS.md](../../AGENTS.md) §1 mandates read-only access. The app
is dangerous because funding the account is its main purpose: a
contribution, a recurring contribution and a bank link each sit a click
or two from the overview, and a contribution into a 530A account cannot
be taken back. Navigation stays allow-list-tight.

Allowed — only these surfaces may be driven (all read-only except the
sign-in itself):

- **The sign-in and its challenge**: the email and password form, the
  challenge with the app push or a one-time code by SMS or voice, and a
  "remember this device" step if the app offers one. A cookie notice may
  be closed if closing it grants no consent.
- **The 530A accounts**, read-only: the list of accounts the login can
  see, each account's overview (balance, holdings, performance), its
  history (contributions, dividends, orders, transfers as listed), and
  the gifts it received.
- **Statements and reports**: the monthly statement PDFs, the account
  activity reports (generating one is a read-only export trigger), and
  the trade confirmations.
- **Tax documents**: the tax centre's listing and its PDFs (Form 5498-TA,
  Form 1099-R).
- Logout (optional; not required between runs, but harmless).

The calls behind these surfaces (DESIGN.md §B–§F):

- the sign-in: `POST api.robinhood.com/oauth2/token/`,
  `PATCH identi.robinhood.com/idl/v1/workflow/<uuid>/` and
  `POST api.robinhood.com/challenge/<uuid>/respond/`;
- on `api.robinhood.com`: `GET /accounts/`, `/orders/`, `/dividends/`,
  `/instruments/`, `/documents/edocs_v2/custodial/` for one type and
  date and its `download/` with `redirect=false`, and `/positions/` of a
  530A account, the one call the app itself never makes (DESIGN.md §F);
- on `bonfire.robinhood.com`: `GET /paymenthub/unified_transfers/`,
  `/rad/windsor/transfer`, `/portfolio/performance/<account_number>`,
  the gift feeds `/psp/gifts/history/` and `/rad/gifting/gifts`,
  `/rad/statements` and `/edocs_orchestrator/<id>/`;
- the presigned S3 link a document download answers with.

The collector's own calls are these `GET`s and the sign-in. The app sends
telemetry to `crumbs.robinhood.com` and reads its feature flags from
`/hippo/ux-flags` on its own. The collector never calls either.

Forbidden — do not navigate to, click, or scrape:

- **Anything that moves money, in all its forms** — one-time and
  recurring contributions, gift contributions, employer contributions,
  withdrawals, rollovers, transfers to or from another trustee, and any
  "Contribute", "Add money", "Deposit", "Transfer", "Withdraw", "Roll
  over", "Confirm" or "Submit" control.
- **Bank links** — linking, verifying or removing a funding bank, the
  Plaid link flow included.
- **Elections and claims** — the Form 4547 election, the election of the
  federal pilot contribution, claiming or opening an account, and any
  account lifecycle step (closing, transferring, changing the
  responsible individual).
- **Investment choices** — choosing or changing the fund, and any
  dividend or reinvestment setting.
- **Invitations and sharing** — inviting a family member or friend to
  give, gift links, and any surface that shares account data with
  another person.
- **The employer portal** (`employer.trumpaccount.com`) and every
  employer surface.
- **Identity verification** — the selfie, the photo of an ID and bank
  verification. Never pick one of these to answer a challenge, in
  `explore` either: they upload identity documents through a third
  party, and a capture would record them. If the app offers no other
  factor, close the browser and stop.
- **Profile, security and devices** — contact details, email, password,
  passkeys, second-factor methods, trusted-device lists, the beneficiary
  and the child's details, notifications and statement-delivery
  settings.
- **Support and messages** — the support chat, uploads, and any form that
  sends something.
- **The inbox and notifications** — opening a message or a notification
  posts a read mark (`/inbox/threads/read/`, `/inbox/notifications/badge`).
- **The linked bank and the login's profile** — `cashier.robinhood.com`
  (`/ach/relationships/`) and `api.robinhood.com/user/`. Neither is read.
- **The other Robinhood feeds** the history screen asks: options, crypto,
  ACATS, sweeps, stock loans, rewards and advisory fees. Of its feeds
  only the gift feeds are read (DESIGN.md §D).
- Anything that performs a `POST` / `PUT` / `PATCH` / `DELETE` other than
  the sign-in and its challenge, a read-only search or export trigger,
  and a document download.

When in doubt during `explore`, treat a surface as forbidden until it
appears in the allow-list above.

## 2. Protect the session and any device trust

The session can fund the account through the flows above.

- `/secrets/trumpaccount-profile/` is the persistent Camoufox profile
  dir. Its localStorage holds the app's access and refresh tokens while
  a session lives, and any device trust. Keep it at 0700; treat the
  whole dir as a credential.
- The sign-in answers with an OAuth access token (one day) and a
  refresh token (DESIGN.md §A). A token is a credential. The collector
  reads it from the app's own requests and keeps it in memory. Never
  write one to a file outside the profile, a log or a capture.
- `--fresh` wipes the profile and with it any device trust. Never add a
  routine fresh-login pattern.
- Do not log out programmatically at the end of any verb.

## 3. Never weaken authentication

Root [AGENTS.md](../../AGENTS.md) §3 applies in full. On this source:

- credentials arrive via env only, from `~/.secrets/trumpaccount.env`:
  `TRUMPACCOUNT_USERNAME` (the email; `TRUMPACCOUNT_EMAIL` is accepted
  too) and `TRUMPACCOUNT_PASSWORD`;
- a one-time code is read from stdin, or typed by hand over VNC. It is
  never accepted on argv;
- the push is approved on the phone, and only for a sign-in the run
  itself started.

If the site challenges the browser, the answer is a better stealth
profile, never an auth bypass.

## 4. Private data

Root [AGENTS.md](../../AGENTS.md) §4 applies in full. On this source the
data is a child's, which makes it more sensitive, not less:

- the child's name, birth date and Social Security number, even a
  fragment or a mask;
- the names of the parents, of the responsible individual, and of anyone
  who contributed;
- account numbers, balances, contributions, dividends, orders and
  performance figures;
- statement PDFs, activity reports and tax forms;
- **the account roster itself**: how many children's accounts the login
  holds, whose they are, and whether a pilot contribution or an employer
  contribution is present.

Several fields carry the child's name: an account's `nickname`, a
transfer's `…_transfer_account_info` display names and its free-text
`description`, the statements screen's `accountName`, and the app's own
dashboard. Silver keeps them, since the local database is private. A
fixture replaces them with a synthetic name.

None of it enters tracked files (source, fixtures, comments, commit
messages). Use synthetic placeholders and round figures only. Describe
scope as the account *kind* handled ("530A accounts, read-only"), never
what this login was seen to contain. The fund the accounts invest in is
public (the Treasury's own releases name it) and is not PII.

The explore debug dir (`~/.cache/wealthdb/debug/trumpaccount/`) carries
full response bodies and downloaded documents. The harness masks the
credentials, the session cookies and the tokens a sign-in answers with
([collectors/README.md](../README.md#debug-artefacts-run-status-and-pruning-bronze)),
but everything else there is real account data. Treat the dir as
sensitive. Never commit anything derived from it without stripping
identifiers first.

**The opt-in `--trace` bundle is NOT scrubbed.** Its DOM snapshots store
every input's value. Treat a trace as holding the credential, and delete
it when the question it was captured for is answered.
