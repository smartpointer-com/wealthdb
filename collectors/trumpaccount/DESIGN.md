# trumpaccount — design notes

Design notes for the Trump account collector:

- scope (§1);
- the discovery harness (§2) and what it walks (§3);
- the source's behavior (§A–§H), from the captures;
- the silver and the gold mapping (§4).

[README.md](README.md) covers usage. [AGENTS.md](AGENTS.md) holds the
allow and forbid surface.

## 1. Scope

- **The account.** A Trump account is a US savings account for a minor
  under IRC §530A: a traditional IRA set up for a child, which is the
  child's from the first contribution. Nothing is paid out before the
  year the child turns 18. Parents, relatives, employers, charities and
  governments can contribute, the federal pilot contribution included.
- **The app.** trumpaccount.com is the web app of the Trump accounts.
  Robinhood builds and runs it for the US Treasury, and it is the same
  app as the mobile one. The Treasury's information site
  (trumpaccounts.gov) sends account holders there to sign in. Robinhood
  Securities is the trustee, Robinhood Financial the broker-dealer, and
  BNY the Treasury's financial agent.
- **Scope is the 530A accounts, read-only**: the list of accounts the
  login can see, each account's balance, holdings and history, its
  statements and activity reports, and its tax forms. A login can hold
  the accounts of several children. Everything else the app offers is
  out of scope in code and docs; see [AGENTS.md](AGENTS.md).
- **No public API.** No holder-facing API, developer documentation or
  aggregator access is published. The partner API of a rollover Trump
  account at another broker is a different platform. The collector
  drives what the app itself calls.
- **Template.** The fleet's Camoufox collectors with a browser sign-in
  and a REST data path ([`amex`](../amex/),
  [`erstebank_at`](../erstebank_at/)) are the closest siblings. §H
  settles the runtime and the verb split, from §A and §G.

## 2. The discovery harness (`explore`)

`explore.py` declares the site as a `collectorkit.explore.Site`, and the
recording is `collectorkit.explore`'s. One run records, under
`/debug/<UTC-ts>/` (host: `~/.cache/wealthdb/debug/trumpaccount/`):

| Artifact | Purpose |
| --- | --- |
| `network.har` | Every request and response, rewritten through the redactor once the context closes. A run stopped with Ctrl-C writes it; a closed browser window does not. |
| `network.jsonl` | The crash-safe, line-flushed twin of the HAR, with text bodies inline. |
| `clicks.jsonl` | Clicks, lifecycle, login-form and one-time-code events, logged from the page itself. |
| `dom/<NNN>/` | The full DOM and a screenshot of every distinct trumpaccount.com screen. Selectors are pinned from it. |
| `downloads/` | Every file the session fetches (statements, reports, tax forms), a PDF opened in the browser's own viewer included. |
| `trace.zip` | Opt-in `--trace` only. Not scrubbed: it holds the credential. |

The harness:

- pre-fills the sign-in form only in trumpaccount.com frames, and only
  when the email and the password fields sit in one frame;
- takes DOM snapshots of trumpaccount.com frames only, so an identity
  check framed from withpersona.com is never serialized;
- masks the credentials, the session cookies, the bearer headers, the
  tokens a sign-in answers with, and the keys of a presigned download
  link in every capture.

Signing in and the challenge are always done by hand over VNC. The
harness never clicks a button.

## 3. What discovery walks

An `explore` session walks the sign-in, the account overview, the history
with an order's detail and a dividend, a trade confirmation, the
statements and the activity reports screen. §A–§F record what the
captures show, and §G what the downloads measure.

The surfaces still open are the request of an activity report and the
tax forms (§E).

## Source behavior (§A–§H)

The evidence comes from VNC-driven `explore` captures (§3) and from the
downloads (§G). Endpoints below are masked (`<account_number>`,
`<uuid>`). No account identifiers, balances or amounts are recorded
here. They live only in the debug dir.

The app is a single-page app on `trumpaccount.com`. It calls Robinhood's
API hosts directly, across origins:

| Host | Serves |
| --- | --- |
| `api.robinhood.com` | the sign-in and its challenge, accounts, orders, dividends, instruments, documents |
| `bonfire.robinhood.com` | transfers, a contribution's detail, the value series, statements, the app's own screens |
| `identi.robinhood.com` | the challenge workflow |
| `minerva`, `nummus`, `cashier` (`.robinhood.com`) | other Robinhood products and the linked bank, out of scope |

The history screen also asks every other Robinhood history feed:
options, crypto, ACATS, gifts, rewards, sweeps, stock loans and advisory
fees. The collector reads only the gift feeds (§D, AGENTS.md §1).
`crumbs.robinhood.com` is telemetry.

### §A — Bot defense: reCAPTCHA on the sign-in, a bearer token after

- Google reCAPTCHA Enterprise runs once, on the token request (`gr_key`,
  `gr_token`). Camoufox passed it with no visible check.
- No Akamai, PerimeterX, DataDome or Kasada script loads.
- Every data call carries the bearer token, and no cookie, sensor header
  or captcha token. Its other headers are constant: `x-hyper-ex`,
  `x-timezone-id`, and `x-robinhood-api-version` on `api`.
- The token answer carries an access token, a refresh token, the access
  token's lifetime (one day) and the login's user uuid.

So the defense guards the sign-in, not the data calls. Once the page
holds a token, the data is read with plain `GET`s.

### §B — Sign-in and the challenge: a password grant and an SMS code

The sign-in takes six steps:

1. `/login` renders an email field and a password field in the
   `trumpaccount.com` document. The harness pre-fill reaches them.
   Signed out, the site's root is the public landing page, and the form
   is reached from there.
2. `POST api.robinhood.com/oauth2/token/` sends `grant_type=password`,
   `scope=internal`, the credentials, a `device_token`, a `request_id`
   and the reCAPTCHA token. Without a passed challenge it answers 403
   with a `verification_workflow` id.
3. `PATCH identi.robinhood.com/idl/v1/workflow/<uuid>/` starts the
   workflow. Its answer names the next screen. The SMS screen carries a
   challenge: its id, type, status, remaining retries and attempts, and
   its expiry. The code lives five minutes.
4. `POST api.robinhood.com/challenge/<uuid>/respond/` sends
   `{"response": "<code>"}`. It answers with the challenge's new status.
5. A second workflow `PATCH` (`smsChallengeAction: proceed`) exits the
   workflow.
6. The token request is sent again with the same fields. It answers 200
   with the tokens.

No screen offers a "remember this device" step. The token request also
sends `create_read_only_secondary_token: false`. What `true` grants is
not known, and nothing relies on it.

Open:

- whether the app push is offered, and how the page learns of its
  approval;
- what a wrong code returns.

### §C — The account list

- `GET api.robinhood.com/accounts/` lists the accounts, with the SPA's
  `default_to_all_accounts` and `include_*` flags. A 530A account has
  `type: cash` and `brokerage_account_type: plan_530a_trump`. Its stable
  id is `account_number`.
- The list is a run's whole roster. A list that names a second page, or
  holds rows but no 530A account, fails the run.
- An account carries its cash balances and a `nickname`. The nickname
  holds the child's first name.
- `bonfire …/golden_eagle/dashboard/state` lists the app's tabs, one per
  child's account, with the child's first name. The collector does not
  read it.
- `api.robinhood.com/user/` holds the login's own profile. The collector
  does not read it.

### §D — History

- **Orders.** `GET api.robinhood.com/orders/?account_numbers=<account_number>&include_managed=…&page_size=…`
  pages by a `next` URL. An order has a stable uuid, the instrument's
  URL and id, its side, type and state, a dollar amount
  (`dollar_based_amount`), `cumulative_quantity` with eight decimals,
  `average_price`, its fees and its executions. Each execution has its
  own id, price, quantity, timestamp, trade date and settlement date.
  The automatic investment of a contribution is a filled market buy for
  a dollar amount, with `trigger: immediate`.
- **Contributions.** `GET bonfire …/paymenthub/unified_transfers/?page_size=…`
  lists the transfers. A transfer has a stable uuid, its type
  (`originated_ach`), amount, net amount, service fee, state and
  timestamps. Its `details` describe the ACH pull. The display names
  (`originating_transfer_account_info`,
  `receiving_transfer_account_info`) and the free-text `description` can
  hold the child's name.
- **A contribution's detail.** `GET bonfire …/rad/windsor/transfer?transferId=<uuid>&accountType=…`
  answers `direction: CONTRIBUTION`, the amount, the state, and the
  `taxYear` the contribution counts toward. A transfer without a detail
  answers 404. A detail that fails otherwise is left out, and the run is
  short.
- **A transfer's direction.** A contribution is an ACH pull that the
  530A account originates from the linked bank: `direction: pull`, the
  account on the originating side, and `details.direction: deposit`.
  The amounts are positive figures. The pull completes before the
  automatic buy is placed. A push from the account is read as money out.
- **The other side.** A transfer can name an account on its receiving
  side. There the other side pulled or pushed, so a pull is money out
  and a push money in. A transfer between two of the login's accounts is
  kept once for each account, signed from its side.
- **Gifts.** The SPA reads gifts from feeds of their own:
  `GET bonfire …/psp/gifts/history/?account_numbers=…` per account, and
  `GET bonfire …/rad/gifting/gifts?pageSize=…` for the login. Both page
  (`next`, `nextCursor`). The collector keeps the first page of each as
  served. A feed that names another page is not written, and the run is
  short. Gold reads no gift: the row is not mapped.
- **Dividends.** `GET api.robinhood.com/dividends/?account_numbers=…`
  lists them. A dividend is listed from its record date, `pending`, with
  no `paid_at` until its payable date. Its row names the account by its
  `account` resource URL, with no `account_number`. It also carries the
  ex-dividend date, a gross amount, a fee and `drip_enabled`. The help
  center states that dividends are reinvested.

Open:

- how far back the transfers reach, and whether they page like the
  orders;
- whether a gift also reaches the transfers;
- whether the unified transfers carry every source of a contribution, an
  employer's and the pilot contribution included.

### §E — Documents

- **Trade confirmations.** `GET api.robinhood.com/documents/edocs_v2/custodial/?account_id=…&date=…&edoc_type=…&file_type=pdf`
  lists documents. A document has an `edoc_id`, an `edoc_type`
  (`plan_530a_trump_trade_confirm`), an `edoc_category`
  (`trade_confirm`), a `file_type`, a `date` and a
  `download_request_url`. The list answers one type and one date: asked
  without a `date`, it answers 400. The SPA asks for the date of an
  order's trade.
- **Download.** `GET …/custodial/download/?…&redirect=false` answers
  `{"download_url": …}`. That is a presigned S3 link which lives 60
  seconds. The PDF fetch goes to S3 with no bearer. The
  `download_request_url` a row carries has no `redirect`: called as it
  is, the API redirects to S3, a cross-origin hop a page's `fetch()` is
  refused.
- **Statements.** `GET bonfire …/rad/statements?accountTypeSelector.plan530aTrump.documentCategory.statement.selected=true`
  lists the monthly statements under `statements`, with no paging. A
  statement has an `id`, its account (`accountId`, the account number),
  its `date` (the period's last day), its `docType`
  (`plan_530a_trump_statement`) and a `downloadRequestUrl`: the
  custodial download call above, for that type and date. The answer's
  `config` holds the screen's titles and the account's display name,
  which holds the child's name. The download keeps the statements only,
  split by `accountId`: a login with several accounts gets one listing
  for each. A row without an `accountId` belongs to none of them, so an
  answer that holds one is not written, and the run is short.
- **The statement PDF.** A statement covers one calendar month. Its first
  page prints the period, the account number masked to its last four
  digits, and three summary blocks: the account (net account balance,
  total securities and portfolio value, opening and closing), income and
  expenses, and contributions by kind (this period and the year to
  date). The next pages hold the holdings with the cash balance, the
  funds paid and received, and the trades and cash pending settlement.
  Each table's cells start at its header's column. The parser reads every
  table by those columns, the holdings like the others. Where the header
  prints again on a new page, its columns there count for that page. A
  first statement prints "N/A" for the opening balances.
- **Activity reports.** `GET bonfire …/edocs_orchestrator/<id>/` lists
  the generated reports, and says whether a new one may be requested.
- **Tax forms.** The web app shows no tax center.

Open:

- the activity report's request, format and columns;
- where the tax forms appear once the first are issued.

### §F — Holdings and the account's value

- **The value series.** `GET bonfire …/portfolio/performance/<account_number>?chart_type=historical_portfolio&chart_style=PERFORMANCE&display_span=all&…`
  answers one line of points. Each point has a timestamp, the account's
  value (`price_chart_data.dollar_value`), and the values its return is
  computed from. The spacing of the points follows the span and the
  account's age, from five minutes up. With `include_all_hours=false`, as
  the SPA asks, the points leave out the extended hours: each is a
  regular-session value. The one exception is the last point, the instant
  of the read.
- **No call the SPA makes returns a share count.** An order names its
  position resource
  (`api.robinhood.com/positions/<account_number>/<instrument_id>/`), but
  the SPA never asks for it. The bearer reads it all the same: the
  quantity held, the average price paid and the clearing cost basis. The
  collector reads only the account's own position resources. An order
  that names any other leaves the positions unread, and the run short.
- The dashboard's portfolio breakdown
  (`golden_eagle/dashboard/investing/portfolio_breakdown`) is the fund's
  own largest holdings. That is public data, not the account's.
- Every contribution is invested in one fund, SPYM, by an automatic
  market buy. The quantity held is the sum of the filled orders'
  `cumulative_quantity`, as long as no split or fee changes it.
- **The fund's value.** No call states a position's value. The value
  series' headline (`default_display`) is the account's whole value, and
  equals the series' last point. The last point is the instant of the
  read, within seconds. It is priced by the latest trade in any session,
  so outside the regular session it carries an extended-hours price.
  Each run also keeps the series' last point before the run opened, its
  last bar. The gold adapter values the fund at the account's value less
  its `portfolio_cash`. The value is:
  - the last bar, a regular-session value. Between sessions it is the
    last close, the price other sources mark a fund at;
  - the headline, where the account moved after the last bar and up to
    the read: a transfer completed, an order filled or a dividend was
    paid. The bar was worth other cash or other shares;
  - the headline, where no point precedes the run.

  A position held at zero is worth zero. A run's positions and its cash
  are emitted together or not at all. A run the adapter cannot value
  leaves both out, so gold carries the last valued run. That is a run
  that read no positions, no cash or no value series, holds more than
  one fund, or whose value is below its cash.

Open:

- whether the value series counts cash not yet invested, which a
  contribution holds between its landing and its buy;
- how the `all` span spaces its points as the account ages. Once they
  lie a day or more apart, the last bar can be older than the last
  close;
- what the other spans answer.

### §G — Session persistence and device trust

- The app keeps its tokens in the profile's localStorage
  (`web:auth_state`), beside the time it last used them
  (`web:auth_last_accessed_time`).
- A browser started again on the profile opens signed in for a while.
  After an idle spell the app signs itself out as it loads, and clears
  both entries. The token it held still reads the API for that run.
- A sign-in on a profile that signed in before fires the SMS challenge
  again. The `device_token` spares nothing.
- So a run on the profile usually finds no session, and every sign-in
  costs a code.

### §H — The runtime and the verb split

The runtime follows from §A:

- Camoufox drives the app's own sign-in, which carries the reCAPTCHA
  token. The SMS code is read at the terminal.
- The bearer is read from the app's own requests, its token answer and
  its localStorage. It stays in memory, and it never reaches a file
  outside the profile.
- The sign-in counts as done only when a token reads the account list.
  Each submit drops every token seen before it, so no read reaches the
  API while the challenge is open. A stored token the probe cannot check
  is probed again before the form is used. If it never gets a verdict,
  the run stops and sends nothing.
- When the app accepts the code but no working token follows, the run
  stops. Running it again is the recovery.
- The data is read by `fetch()` inside the page, with the same origin,
  headers and TLS as the app's own calls. The headers the app sends are
  copied from its own requests.
- A listing is read to its end or not written. A failed page, or a
  `next` off the API hosts, marks the run short.
- A document is fetched through the custodial download call only. Its
  presigned S3 link is fetched without the bearer.

The verb split follows from §G. The profile rarely keeps a session, so
`login` folds into `download`, as in [`erstebank_at`](../erstebank_at/):

- `download` reuses a live session, or signs in with the SMS code typed
  at the terminal. Without a terminal and without a session it exits 6,
  and nothing is submitted.
- `vnc-login` is the same run with the sign-in done by hand over VNC.
- `login --check` opens `/login` on the profile and reports whether the
  app is signed in. The sign-in form decides: an app that shows it is
  signed out, whatever its last token still reads. The check fills and
  submits nothing.
- `download --dry-run` walks a live session only, under `vnc-login`
  too. Without one it exits 6.
- `load` builds the silver from the bronze runs (§4).

Still open:

- **Access from abroad.** The help center states that long stays outside
  the US get additional reviews, and that sign-ins from some countries
  are blocked. Whether a sign-in from outside the US raises an extra
  check is open.

## 4. Silver and the gold mapping

The schema is [migrations/](migrations/). Each run loads into these
tables:

| Table | From | Key |
| --- | --- | --- |
| `accounts` | the account list, and whether the run read the positions | run, account number |
| `positions` | the positions the orders name (§F) | run, account number, instrument id |
| `account_values` | the value series' headline, and its last bar before the run | run, account number |
| `value_points` | every point of the value series, the read instants included | account number, timestamp |
| `orders` | the orders | order id |
| `executions` | each order's executions | execution id |
| `dividends` | the dividends | dividend id |
| `transfers` | the transfers, with their contribution detail and tax year | transfer id, account number |
| `instruments` | the instruments the orders name | instrument id |
| `document_listing` | the trade-confirmation and statement listings (§E) | document id |
| `documents` | the PDFs | content hash |
| `statements` | each statement's period and totals | account number, period end |
| `statement_summary` | each statement's summary blocks, by printed label | content hash, block, label |
| `statement_holdings` | each statement's holdings | content hash, line |
| `statement_activity` | each statement's funds paid and received, and what is pending settlement | content hash, table, line |
| `gift_feeds` | the gift feeds, as served | run, feed, account number |

The statement tables are derived from the PDFs by `statement_parser.py`,
once per parser generation (`document_derivations`). A statement with a
line that does not read is kept out with a warning. So is one whose own
arithmetic does not hold: its summary, its holdings with the cash, each
table against its total, and the closing net balance against the opening
one and the funds moved. A PDF that is gone from bronze keeps the rows an
earlier parser wrote for it. The adapter reads none of the tables yet.

Figures stay the decimal strings the API serves. A transfer's amounts
are signed from the account's side: money into the account is positive.
A newer run's reading of an event row replaces an older one, in
whatever order the runs load.

The adapter (`wealthdb/internal/silver/trumpaccount`) maps each 530A
account to:

- `account_kind` `brokerage`;
- `tax_wrapper` `530a` (wealthdb/internal/canonical/enums.go). Its
  cashflow side is `giving`, like a custodial account: the money is the
  child's from the first contribution;
- `management_style` `automated`: contributions are invested in the
  eligible fund without a trade by the holder.

Each run is a snapshot: the account, and its position and its cash as
§F describes. The book value is the clearing cost basis the position
states for the quantity held. Where it states none for that quantity,
the book value is the quantity at the average price paid. A completed
transfer is a deposit or a withdrawal, a flow for the returns. A
transfer between two of the login's accounts is a transaction on each.
An order that filled any quantity is a buy or a sell. A paid or
reinvested dividend is income.
