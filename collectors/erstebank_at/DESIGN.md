# erstebank_at — design notes

Design notes for the Erste Bank und Sparkassen (George, Austria) retail
collector. Sections: scope (§1), the discovery harness (§2), the
discovery walk (§3), the source's behaviour (§3-Surface, with lettered
parts §A–§H), the runtime (§4), the silver (§5) and the gold
adapter (§6). The layout follows
[raiffeisen_at](../raiffeisen_at/DESIGN.md). Everything below is the
source's behaviour as mapped; §H lists what is still open.

## 1. Scope

- **The relationship.** A retail banking relationship at Erste Bank or
  an Austrian Sparkasse, served through **George** (entry
  `https://george.sparkasse.at/`). **Scope is two account kinds**:
  checking accounts (Girokonto) and credit cards. George serves both
  itself (§G). Savings, securities, loans, insurance and any other
  product the same login may expose are out of scope (see
  [AGENTS.md](AGENTS.md)). The name is namespaced to Austria because
  Erste runs a distinct George system in each country.
- **The model is raiffeisen_at for the checking half and amex for the
  card half.** raiffeisen_at is the same country and the same archetype:
  a Camoufox sign-in with a push approval, then REST. amex carries the
  card semantics: statement cycles, and balances signed as liabilities.
- **2FA is a George app push** (§B). The browser shows a 4-character
  comparison code. Completion is a plain JSON poll.
- **The data is REST/JSON on `api.sparkasse.at`** (§C), authenticated by
  an OAuth implicit-grant bearer plus session cookies. The transaction
  rows carry stable ids, booking and value dates, and a running balance.
  No DOM scraping is needed.
- **The UI is German.** Selectors never key on display text where an id,
  test-id or ARIA role exists. Load-bearing German labels are recorded
  here. Repo prose stays English.
- **Bot defense is a client sensor on the page, not on the data API**
  (§A). Camoufox clears the sign-in unchallenged. The collector runs on
  `shared/images/base-camoufox.Dockerfile` with a persistent profile.

## 2. The discovery harness (`explore`)

`explore.py` runs the shared harness
([`collectorkit.explore`](../../shared/collectorkit/collectorkit/explore.py)),
which documents its artefacts and redaction. This collector adds the
entry URL, a host gate and the detector's field selectors.

- **Host gate.** `sparkasse.at` and its subdomains. The gate decides which
  frames get DOM snapshots and the in-page detector. Every host George
  uses is under it (§A). The HAR and the network log record every host
  regardless.
- **No pre-fill.** The shared pre-fill fills a username and a password
  together, in one frame, and the George form has no password field
  (§A). The user name is typed by hand over VNC. The harness still reads
  `ERSTEBANK_AT_USERNAME`: it builds the redactor, so no capture holds the
  user name in clear.
- **The token in the redirect.** The implicit grant hands the bearer over
  in a URL fragment (§A). The shared redactor masks secret parameters in
  a fragment and in URL-valued response headers (`Location` and kin), so
  the captures hold `#access_token=<redacted>`.
- **The HAR** is written only when the run stops by one Ctrl-C or
  SIGTERM; further Ctrl-C presses are ignored while the browser closes and
  writes it. Closing the browser window leaves `network.jsonl` as the
  record, with headers and response bodies.
- **Captures run the image's collectorkit**, not the checkout's. A fix to
  the shared redactors reaches `explore` only after `make base-images`
  and a rebuild.
- **Screenshots** of the snapshots render blank on this site. The
  `frame0.html` beside each one is the record.
- `--trace` stays off by default: a trace stores every input's value
  and cannot be redacted afterwards.

## 3. The discovery walk

An `explore` session walks four flows over VNC. Each is one continuous
segment.

1. **Sign-in + push.** The user-name form, the push wait screen,
   the comparison code, and its completion. A second short run on the
   same profile (without `--fresh`) shows what the profile remembers
   (§F).
2. **Checking accounts.** Each account's transaction list: its paging,
   its date filters, and how far back it reaches (§C). One transaction's
   detail. Each export format once (§D).
3. **Statements.** The statement archive: its listing, one PDF download,
   and its reach (§E).
4. **Credit cards.** Each card's overview, transactions and statements
   (§G).

## 3-Surface — the source's behaviour

Endpoints are masked: `<accountId>`, `<cardId>`, `<shadowAccountId>`,
`<statementId>` and `<billId>` stand for elided values. Account numbers,
user names, balances and the roster live only in the debug dir, never
here.

### §A — Login: OAuth implicit grant on `login.sparkasse.at`

Entry `https://george.sparkasse.at/` loads
`/config/at_sparkasse_george.json` and redirects to
`https://login.sparkasse.at/sts/oauth/authorize?response_type=token&client_id=georgeclient&state=…`.
The login app is server-rendered HTML with Bootstrap 5. There is no
shadow DOM.

1. `GET /sts/oauth/authorize` serves a capability probe. The page posts
   `javaScript=jsOK&publicKeyCredentialSupport=…&isUserVerifyingPlatformAuthenticatorAvailable=…&isConditionalMediationAvailable=…`
   back to the same URL, which answers with the login form.
2. **The form asks for a user name only.** There is no password field.
   `POST /sts/oauth/authorize?client_id=georgeclient&response_type=token`
   with `j_username=<user>&iwht=` (a document navigation; `iwht` is a
   hidden field that stays empty) answers with the push wait screen
   (§B).
3. After approval, `GET /sts/oauth/authorize?client_id=georgeclient&response_type=token`
   answers `302` to
   `https://george.sparkasse.at/index.html#access_token=…&token_type=…&scope=…&expires_in=3599`.
   The SPA reads the bearer from the fragment. **It lives one hour.**

Pinned selectors (all stable ids):

- Form: `form#credentials`.
- User name: `input#user` (`name="j_username"`, `maxlength="80"`).
- Submit: `input#submitButton` (`type="submit"`).
- Error: `#errorContainer` / `#error` (`role="alert"`).
- Hidden: `input#iwhtInput` (`name="iwht"`).
- Cookie banner: `#cookiealert`, dismissed by `button#cookiebutton`.

Load-bearing German labels (orientation only, never selector keys): the
user field's `aria-label` "Verfügernummer/Benutzername".

**Bot defense.** A first-party-proxied client sensor. The vendor is not
identified: no known vendor's cookie or script name appears.

- The login page loads a script from `tools.sparkasse.at/<random>/<random>.js`
  and posts opaque base64-like `text/plain` payloads to a random-looking
  path on `login.sparkasse.at/sts/<random>`, all through the sign-in.
- George loads a second script from `tools.sparkasse.at` and posts the
  same kind of payload to `tools.sparkasse.at/<random>?sid=…&tc9g=…`.
- **No data call carries a sensor header.** Requests to
  `api.sparkasse.at` carry only `authorization`, the cookies, and the
  standard browser headers. That licenses browser-for-login + REST.
- George also posts error reports to a UUID path on `george.sparkasse.at`
  (`sentry-trace` / `baggage` headers) and telemetry to
  `tools.sparkasse.at/proxy/lux-collector-internet/…`. Neither is bot
  defense.

### §B — The push challenge (George app / George ID)

- Submitting the user name fires the push at once. It is approved in the
  **George app** on a phone, or in **George ID** on a computer; the info
  box names both. The wait screen shows the user name read-only
  (`input#user`), a **4-character comparison code in
  `b#verificationCode`**, a loader (`#loader`, `role="status"`), the info
  box (`#infoContainer` / `#infoMsgContainer`) and a cancel link
  (`a#cancelLink`). `a#cancelIcon` ("Benutzer wechseln") switches the
  user. The code is read from the DOM, never from a network event.
- The wait screen shows no deadline. George ends an unapproved push
  after about three minutes, on its own. The page then shows the error
  `Es kam zu einer Zeitüberschreitung. Ein Login kann leider nicht
  durchgeführt werden. Bitte versuchen Sie es erneut.` The collector
  shows it verbatim and exits. Its own wait is the fleet's five minutes
  (root AGENTS.md §9), so George's end comes first.
- A new sign-in after an unapproved one meets the user-name form and
  fires a new push with a new comparison code. The old push leaves
  nothing behind.
- A run that sent a push and stops before its approval clicks the wait
  screen's cancel link once. That covers a comparison code that never
  appears, the run's own timeout, and an interrupt. Such a push is never
  approved: the run shows no code to compare it with, or no longer waits
  for it. A run whose click fails exits with "A push may have been sent",
  and its push lapses, as above. A re-run fires a new push with its own
  code.
- **Completion is a JSON poll.** The page calls
  `POST /sts/secapp/secondfactor?client_id=georgeclient` (no body,
  `X-Requested-With: XMLHttpRequest`) every `pollingIntervalMs` (3000).
  It answers `{"secondFactorStatus": "PENDING", "pollingIntervalMs": 3000}`
  until approval, then `{"secondFactorStatus": "DONE"}`. The page then
  navigates the authorize URL, which redirects with the token (§A).
- The poll lives on the login host. It touches no authenticated data
  surface, so a collector can read it without disturbing the challenge.
- Open: the poll's answer for a declined push, and the error text the
  page shows then. Open: whether the cancel link also withdraws the push
  in the George app, or only ends the wait screen. Open: whether a
  fallback factor exists; the wait screen offers none.

### §C — The data API and transaction history

Data rides `api.sparkasse.at` (plus `cards-api.sparkasse.at` for card
add-ons). Every call carries `Authorization: Bearer <token>` **and** the
session cookies, preceded by a CORS preflight. Two API families serve it:
`/rest/netbanking/my/…` (the older netbanking API; vendor media types
`application/vnd.at.spardat.*`) and `/proxy/g/api/my/…` (JSON). Money is
`{value, precision, currency}`: an integer in minor units with its
scale.

- **Roster (checking):** `GET /rest/netbanking/my/accounts` → paged
  (`pageNumber`, `pageCount`, `pageSize`, `pageTotalSize`) `accounts[]`.
  Each row has `id` (opaque hex, the key in every other endpoint and in
  the SPA route `#/currentAccount/<accountId>`), `accountno.{iban,bic}`,
  `currency`, `description`, `product` / `type` (with `*I18N` labels),
  `balance`, `disposable`, `overdraftData.approvedLimit`, `owners[]`,
  `statementCreation.periodicity` and `flags[]`.
  `GET /rest/netbanking/my/accounts/<accountId>` returns one such row.
  `GET /proxy/g/api/my/accounts` is a second roster the dashboard reads.
  It is open whether it covers products the first omits.
- **Checking rows only.** The roster read keeps rows of `type: CURRENT`,
  or without a `type`. A row of another type is out of scope. It stays
  in the raw roster body in bronze, and nothing fetches or loads it.
- **History:** `GET /proxy/g/api/my/transactions?id=<accountId>&page=<n>&pageSize=<n>`
  (the SPA adds `sum`, `count`, `balance=false` and similar display
  flags). The answer is `{collection[], totalElements, pageSize,
  currentPage, totalPages, metadata}`. Page-number pagination, newest
  first; `totalElements` covers the whole history the server holds.
- **Each row is loader-grade:**
  - a stable `id`;
  - `amount` (signed) and `amountSender`;
  - **`bookingDate` and `valuationDate`** plus `transactionDateTime` and
    `insertTimestamp`, all epoch milliseconds;
  - **a running `balance` on every row**;
  - `txType` (e.g. `POSPAYMENT`, `ATM`, `STANDINGORDER`, `CREDITCARD`,
    `BANKFEE`) and `txDirection` (`INCOMING` / `OUTGOING`);
  - counterparty fields (`partnerName`, `partner.{iban,bic}`,
    `sender*` / `receiver*`), `reference`, SEPA fields (`mandateId`,
    `sepaE2eReference`, `creditorId`), `bookingType`;
  - card fields where a card paid (`cardId`, `maskedCardNumber`,
    `merchantName`, `mcc`, exchange-rate and fee fields), and
    `categories`.
- **History floor:** the server returns history back to 1 January of the
  third calendar year before the current one. The floor moves forward
  each January. Bronze keeps every run, so it loses only what lies before
  the first download. Older rows are only in the statements (§E).
- `GET /proxy/g/api/my/transactions/<id>/similar` is the detail view's
  "similar transactions" read.

### §D — Exports: per statement, poorer than the JSON

- George has no free-range transaction export. The export is the
  statement download (§E) in another format. The dialog's format
  drop-down offers `PDF (A4)`, `Text (A4)`, `Text (A4/3)`, `Text (A6)` and
  `OFX`. The wire codes are `PDF_A4`, `TXT_A4` and `OFX`. The codes of
  the other two text layouts are unmapped.
- **OFX** is OFX 1.02 SGML (`CHARSET:1252`). It carries one
  `BANKTRANLIST` over the statement's period, a closing `LEDGERBAL`, and
  per row only `TRNTYPE` (always `XFER`), `DTPOSTED`, `TRNAMT`, `FITID`,
  `NAME` and `MEMO`. There is no value date and no running balance.
- **Text** is the printed statement laid out as plain text.
- **The JSON is the ledger source** (§C): it carries everything the OFX
  does, plus value dates, a running balance, types and counterparties,
  over the whole history rather than one statement period. The exports
  are not used.

### §E — Statements (Kontoauszüge)

- **Listing:** `GET /rest/netbanking/my/accounts/<accountId>/statements?page=0&size=60&sort=statementDate&order=DESC`
  → `statements[]` with `id` (a long numeric string), `number`,
  `minBookingDate` / `maxBookingDate`, `statementDate`,
  `previousBalance`, `numberOfVouchers` and `flags` (`isAsynchronous`).
  The listing is paged by `page` and `size`, and takes no date window.
  The answer states its `pageNumber` and `pageCount`. It can reach before
  the history floor (§C).
- **Download:** `POST /rest/netbanking/my/accounts/<accountId>/statements/download?format=<fmt>&statementIds=<statementId>&includeVoucher=<bool>`
  with the bearer as a form field (`access_token=…`) → the file
  (`application/octet-stream`). The SPA turns it into a `blob:` URL. The
  dialog's toggles are `includeVoucher` and `bankSigned`. This is a
  read-only export trigger.
- **Statements render on demand** (the `isAsynchronous` flag). The first
  download of a statement in a format can answer
  `422 {"errors": [{"scope": "ASYNCHRON", "error": "FIELD_INVALID"}]}`
  while the server renders it. The same call a few seconds later returns
  the file. Once rendered, a format answers at once. A statement never
  downloaded before can take longer than the first attempts span.
- **The open period:** `GET …/statements/current` returns the period not
  yet printed: `previousBalance`, `newBalance`, `totalCredits`,
  `totalDebits` and its `transactions[]`.
- `GET …/statements/<statementId>/at/fees?includeVoucher=…&format=…` lists
  the fees a statement charges.

### §F — Session persistence and device trust

This is the one place that states how long a sign-in lasts. Other files
point here.

- **The sign-in session outlives the browser, for a while.** It lives in
  the profile's cookies on `login.sparkasse.at`. Within it, George opens
  on a fresh browser already signed in: the authorize step returns a new
  token without the form or a push. How long it lasts is open (§H). It
  lapses within a day.
- **After it lapses, nothing is remembered.** The run opens on an empty
  login form, the user name included, and the push fires again. There is
  no device trust that skips the push.
- The bearer lives in the page, handed over in the redirect fragment
  (§A), for one hour. One run fits inside one token.
- `login` folds into `download` (§4). A sign-in only serves a fetch, and
  how long its session lasts is open (§H). A run reuses a live session,
  or signs in with one push when there is none.

### §G — Credit cards: served by George itself

- **Roster:** `GET /rest/netbanking/my/cards?platformKey=IOS-640&featureSet=ALL`
  (the SPA's own query) → `cards[]` covering debit and credit cards
  (`type` tells them apart). Each card has `id`, `number` (masked),
  `product`, `expiryDate`, `limit`, `state`, `brand`, `mainAccount` (the
  checking account it is tied to) and settings blocks. A credit card's
  row has `type: CREDIT`. It also carries `balance` and the id of the
  card's account, `creditCardShadowAccountId`.
- **One page.** The card roster is read as one page. A body that
  declares more pages, or more cards than it holds, fails the run. So
  does a body without its `cards` list. Gold reads each roster as the
  whole one.
- The card detail, `GET /rest/netbanking/my/cards/<cardId>`, holds
  `balance` and `directDebitAccount`. The collector does not read it.
- **The card account.** The SPA routes a credit card as
  `#/creditcard/<shadowAccountId>-<cardId>`. The pair keys its
  transactions and invoices.
- **Transactions** come from the same history endpoint as checking
  (§C), keyed by the card account, with `txType: CREDITCARD`.
- **Statements (Abrechnungen):**
  `GET /proxy/g/api/my/accounts/<shadowAccountId>-<cardId>/invoices?numberOfMonths=36`
  → `[{id, accountId, billId, from, to, amount, previousAmount,
  chargeAmount, chargeDate, billingDate, …}]` (dates in epoch
  milliseconds). The PDF:
  `POST /rest/netbanking/my/cards/<cardId>/invoices/<billId>/pdf` with
  the bearer as a form field → `application/pdf`.
- **Signs.** A card amount is signed like a checking one: outgoing
  (a purchase) negative, incoming (a refund or repayment) positive. Each
  row's running balance is negative while money is owed, and so is the
  `balance` of the card's detail. The code assumes the same sign for the
  roster row's `balance`, which is open (§H). Silver stores the balance
  as the positive amount owed, the fleet's card convention as in amex
  (§5). Gold negates it again into liability cash (§6).
- Open: whether the server returns more than `numberOfMonths=36` reaches.
- A debit card (`type: BANK_CARD`) is read only as a roster row. Only a
  `CREDIT` card has an account of its own.

### §H — Still open

- The push's declined answer (§B). The first run that meets one records
  it; the collector shows the page's own error text.
- What the cancel link does in the George app (§B).
- The shape of the account-closing entry: a row for each part (fee,
  interest, tax), or one row that lists them. The kind rule (§6) reads
  either.
- The card history's floor and the invoice listing's cap (§G).
- Two facts of the card roster (§G): whether George ever pages it, and
  whether a `CREDIT` row's `balance` is negative while money is owed, as
  the load assumes.
- How long the sign-in session lasts (§F).
- Whether the history holds pending rows, and whether a row keeps its id
  from pending to booked. A history row's `flags` come from this set:
  `IS_VISIBLE`, `IS_BAL_RELEVANT`, `IS_CLAIMABLE`,
  `IS_PFM_RELEVANT_INCLUDED`, `IS_PFM_RELEVANT_EXCLUDED`,
  `ALLOWS_REPLY`, `ALLOWS_TRANSFER_REDO`. None marks a row as pending.

## 4. Runtime

- **Verbs.** A sign-in only serves a fetch, and how long its session
  lasts is open (§F, §H), so `login` folds into `download`. A run is one
  Camoufox lifetime. It reuses a live session or signs in with one push.
  A bare `login` is a no-op. `login --check` opens George and never
  fills or submits the sign-in form, so it fires no push. It exits 0
  when a session is alive, 1 when the form shows, and 3 when it could
  not tell. `vnc-login` is the by-hand fallback.
- **Tier.** Bot defense rides the pages, not the data API (§A), so the
  browser signs in and the data is read as REST through the context's
  `request` API, which shares the browser's cookie jar, with the bearer
  added to each call (`login.Api`).
- **Sign-in from the terminal** (`login.py`):
  - The user name from the env file is filled into `input#user`, read
    back, and submitted.
  - The comparison code is read from `b#verificationCode` and printed.
    A run that cannot read it withdraws its push with the cancel link
    (§B).
  - The wait is five minutes. It ends on a working bearer, on the page's
    own error text (`#errorContainer`, `#error`), shown verbatim, or on
    the timeout.
- **The bearer** has two sources: the George URL fragment (polled, and
  seen in frame navigations and the redirect's `Location`) and the
  `Authorization` header of the SPA's own data calls. Either is only a
  candidate. The sign-in is done when the candidate reads the account
  roster. No candidate exists before the approval, so no data call runs
  while the push is pending.
- **The fetch** (`download.py`):
  - the account roster and the card roster;
  - each history, newest first, paged until it reaches before
    `--lookback`;
  - each statement listing, and the PDFs inside the window. A statement
    still rendering (§E) is asked for up to six times, three seconds
    apart. One still rendering then gets a second round of six at the
    end of the run, after a 30-second wait. A PDF that still fails is
    counted in `documents_failed`. A later run asks for it again while
    it lies inside that run's `--lookback`.
  - A credit card is keyed `<shadowAccountId>-<cardId>`. A debit card is
    not fetched: its payments are in its account's history.
- **Bronze** follows the fleet layout: `run.json` (in-progress, then
  complete or dry-run), `accounts.json`, `cards.json`,
  `history/<product>.json` (with a `complete` flag), and
  `statements/<account>/` and `invoices/<product>/`, each with a
  `listing.json` beside its PDFs. `raw/` holds the roster bodies as
  served. The load reads the card roster there.

## 5. Silver

`load.py` reads every complete bronze run, oldest first, into the schema
in `migrations/`. Its header comment states the sign convention and the
keys; this section says why they are what they are.

- **Keys.** A checking account is keyed by its IBAN, so it joins across
  sources as in raiffeisen_at. A credit card is keyed by its shadow
  account id, which keys its history and statements (§G). George's own
  ids stay in `accounts.source_id`. A transaction is keyed by George's
  row `id`.
- **Dates.** George sends dates as Vienna midnights in epoch
  milliseconds, so 22:00 or 23:00 UTC the day before (§C). They are read
  in `Europe/Vienna`, then stored as the UTC midnight of that day.
- **Signs.** Amounts are stored as George states them: money out is
  negative. A card's balance is negated into the positive amount owed,
  the fleet's card convention (§G).
- **Information rows.** `BANKINFO` rows book no amount and lack George's
  `IS_BAL_RELEVANT` flag. They are kept with `balance_relevant = 0`.
- **Daily closing balances** come from each row's running balance (§C),
  rebuilt from the whole ledger on every load that ingests a run. The
  rows of one day can come back out of order, so a day's close is the
  one balance no other row of that day starts from. A day without a
  single answer takes its close from its neighbour and the day's
  amounts. Days whose closes do not chain are counted in a warning, never
  patched.
- **Statements** are listed in `statements` whether or not their PDF was
  downloaded; the PDFs are in `documents`, deduped by content.
- **No statement backfill.** Bronze keeps every run, so the history floor
  (§C) only hides what lies before the first download. The statement
  PDFs are kept in bronze, so a backfill can be added if that span
  matters.

## 6. Gold adapter

`wealthdb/internal/silver/erstebank_at/` (package `erstebankat`, kind
`erstebank_at`) declares the source to the shared bank adapter
(`internal/silver/bank`), which amex, chase, firstcitizens and
raiffeisen_at also use.

- **Accounts.** A checking account becomes a `cash` account, a credit card
  a `card` account. The display name is George's product name with the
  mask.
- **Balances.** A current balance comes from the roster at each run that
  listed the account (`run_accounts`). A closing balance comes from each
  day in `daily_balances`, stamped at the day's last second. The engine
  negates a card's positive amount owed into negative cash.
- **Transactions.** Both ledgers, keyed by George's row id. Rows without
  `IS_BAL_RELEVANT` book no amount and are left out.
- **Kinds on checking.** `BANKFEE` is the account-closing entry. Its text
  sets the kind:
  - A row that names one part takes its kind. `KESt` is tax, `Zins` is
    interest, anything else is a fee. The `Zinsen` of "KESt auf Zinsen"
    is what the tax is levied on, not a part.
  - A row that names more than one part (fee words are `Kontoführung`,
    `Entgelt`, `Spesen`, `Gebühr`) books their sum. It is interest when
    it credits the account, a fee when it charges it.

  The other known types are a deposit or a withdrawal by sign.
- **Kinds on a card.** George books every card row as `CREDITCARD`. A
  charge is a purchase. A credit that carries a merchant category code
  (`mcc`) is a refund. A credit without one is the card's repayment.
- **Unknown types** take the kind of their sign, so the row stays in cash
  flow and spending: a withdrawal or deposit on checking, a purchase or
  card payment on a card. The raw type stays in the payload as
  `source_kind`.
- **Text.** The title goes to the description, the free-text lines to the
  memo, and the partner or merchant to the counterparty. George's
  sub-category goes to the provider category. George lets the account
  holder re-file a category, so it never sets a kind. The spending tier
  has no translation for it yet.

The adapter registers through its import in `internal/silver/all` and
names the collector in its `Collectors`. Its policy is the plain bank
one: the engine hides every cash account's return rows by kind and drops
card accounts from returns.
