# refdata

`refdata` fetches public facts about the funds and securities held:

- what each fund holds;
- what each fund states about itself, such as a bond fund's duration,
  yields and rate sensitivities, or a money-market fund's yields;
- what each security is, such as its issuer, country and sector;
- each company's earnings, dividends and other reported figures, by
  period;
- the dividend calendar of each fund and share held: the days and the
  amount of each payout.

The exposure report ([EXPOSURE.md](../../wealthdb/docs/EXPOSURE.md))
reads these facts to look through every fund to the securities
underneath. The yield report reads a payment's record day from the
dividend calendar.

`refdata` fetches only what wealthdb asks for. wealthdb prints a
**wanted list** of:

- the funds held;
- the funds the config names: proxies, reference funds and size funds;
- the funds that a held fund holds;
- the securities held, directly or through funds.

Each comes with the facts wealthdb still lacks for it. `refdata`
fetches what is missing or old from public sources, and loads it into
its own database. `wealthdb load` brings it into wealthdb's main
database.

The collector signs in to no account. Every provider but `finra` needs
nothing: no account and no key. `finra` needs a free FINRA API client:
a client id and a secret. They come from FINRA's API Console, after
creating a free API user account there. The collector reads them from
the environment and trades them for a token ([finra](#finra)).

What the sources see:

- A request names the fund or security it asks about, by its ISIN,
  CUSIP or ticker. Some sources take their own page or number for it
  instead. So each source sees which funds and securities are asked
  about.
- No amount, account or bank is sent.
- Each request names the tool. A request to the SEC also carries the
  `contact` address of [Settings](#settings), as the SEC requires. No
  request carries a cookie.

`refdata` is one of wealthdb's collectors.
[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how data moves
from a collector into the reports. [DESIGN.md](DESIGN.md) describes how
`refdata` decides what to fetch, how each provider reads its source,
and how the files and the database are laid out.

## Settings

To start, create `~/.config/refdata.cfg` with an e-mail address for the
SEC:

```json
{ "contact": "name@example.org" }
```

With no `providers` setting, `refdata` asks the providers of public
data: `inbox`, `sec-nport`, `sec-nmfp`, `sec-edgar`, `gleif` and
`openfigi`. The three SEC providers wait until a `contact` is set. Once
the source is in `wealthdb.cfg` ([Where the data goes](#where-the-data-goes)),
`wealthdb refresh` fetches what the wanted list names.

The settings live in `$XDG_CONFIG_HOME/refdata.cfg`, by default
`~/.config/refdata.cfg`. The file is JSON. A file with every setting
looks like this:

```json
{
  "providers": ["inbox", "ishares", "invesco", "spdr", "sec-nport", "sec-nmfp", "sec-edgar", "gleif", "openfigi"],
  "contact": "name@example.org",
  "max_age_days": 30,
  "engine": "/path/to/wealthdb",
  "constituents": true,
  "constituent_floor_pct": 0.0001,
  "fidelity_529_plans": {"XX": "https://www.example.com/xx-annual-report.pdf"}
}
```

- `providers` picks the sources to ask, and their order. Without it,
  the six providers of public data above run. For each fund, the first
  provider in the list that has the fund supplies its holdings. The
  next one is tried only when that download fails. A file in the
  [inbox](#inbox) is read as well. Each security held directly is
  looked up with every provider that has it.
  [DESIGN.md](DESIGN.md#provider-order) gives the exact rules.
- `max_age_days` (1 to 3650, default 30) is how old a fund's holdings,
  a fund's fact or a lookup may get before it is fetched again.
- `constituents` (default off) also looks up the securities in a held
  fund that no source describes yet, the biggest share of net worth
  first. An N-PORT filing, for example, states no sector. It is off by
  default, since a broad fund holds thousands of securities and OpenFIGI
  takes 25 requests a minute. Securities held directly are always looked
  up. With it on, `sec-edgar` also reads the reported figures of the
  companies a held fund holds, from tables of every company at once.
- `constituent_floor_pct` skips a security held through funds whose
  share of net worth, in percent, is below it. The default, 0.0001, is
  one millionth of net worth.
- `contact` is an e-mail address. Each request to the SEC names it,
  beside the tool's name (in its User-Agent). No request to another
  site does. The SEC requires it. The providers that ask the SEC
  (`sec-nport`, `sec-nmfp`, `sec-edgar` and `fidelity-529`) do not run
  without it. It stays in this file only: never in a download, the
  database or a log.
- `engine` is the wealthdb command that prints the wanted list.
  `REFDATA_WEALTHDB` overrides it. Without either, the collector uses
  `wealthdb/wealthdb` in its own checkout, which runs that checkout's
  engine image. Outside a checkout, it uses `wealthdb` on PATH.
- `fidelity_529_plans` names the 529 plans that `fidelity-529` reads.
  Each entry maps one word to the https URL of the plan's annual
  report. The word is the prefix a broker writes before the plan's
  portfolios. Without it, that provider does not run.

A setting or a provider name that the collector does not know is an
error. So a typo never passes for a setting that is off.

The other providers run only once `providers` names them:

- an issuer's provider: `ishares`, `xtrackers`, `invesco`, `amundi`,
  `spdr`, `sprott`, `vanguard`;
- a provider of reports: `swisscanto`, `swissfunddata`, `fidelity-529`;
- the dividend calendar of an exchange or a regulator: `six`, `jpx`,
  `finra`.

Turning one on accepts its source's terms, quoted under
[Providers](#providers). `finra` also needs its credential (see its
section). An issuer's daily file is fresher than a report or a
quarterly N-PORT filing. So list the issuers first, then the providers
of reports, then `sec-nport` and `sec-nmfp`.

**The dividend calendar.** It lists each payout of a fund or share:
its ex day (the first day on which a buyer does not get the payout), its
record day and its pay day, its amount and its currency. The yield
report reads a payment's record day from it where it states one
([YIELD.md](../../wealthdb/docs/YIELD.md) §4). The `record_day` lines
of `wealthdb yield coverage` show where each record day comes from.

- `sec-edgar` reads the days that a US company's filings tag. It is on
  by default, and waits for `contact`.
- The issuers' providers state a fund's calendar. `sprott` states
  none.
- `finra`, `six` and `jpx` state the calendars of depositary receipts
  and shares.

Each runs once `providers` names it, for example:

```json
"providers": ["inbox", "ishares", "spdr", "vanguard", "sec-nport", "sec-nmfp", "sec-edgar", "finra", "six", "jpx", "gleif", "openfigi"]
```

`finra` also needs its credential ([finra](#finra)).
`wealthdb collect refdata login --check` shows that it works. Then
download and load as in [Use](#use). The first download reads what each
source keeps of the past, so it takes longer than later runs.

## Use

```sh
wealthdb collect refdata download --dry-run       # plan a run and print what it would fetch
wealthdb collect refdata download                 # fetch what the wanted list lacks
wealthdb collect refdata download --backfill      # also fetch past dates while each fund was held
wealthdb collect refdata load                     # read the downloads into refdata's own database
wealthdb collect refdata load --force             # rebuild that database from every kept download, as after a parser fix
wealthdb load refdata              # bring it into wealthdb's main database (the source's id in wealthdb.cfg)
wealthdb exposure coverage         # see what is described, and what is not
```

`wealthdb refresh` downloads and loads `refdata` after every other
source, since the wanted list comes from their data. The commands above
run one step by hand.

`download` asks wealthdb for the wanted list
(`wealthdb -r refdata-wanted`). `--wanted FILE` reads a saved list
instead. A dry run still makes the lookups that find each fund, such as
reading a product list. A run can be narrowed:

- `--provider NAME` asks only that provider. It may be given more than
  once. A name that `refdata.cfg` does not turn on stops the run.
- `--ref REF` fetches only that fund, security or bulk request. It may
  be given more than once. A bulk request is one request that answers
  for many securities, such as a table of every company's figure for one
  quarter. It is named by its own ref. A run that names only funds or
  securities makes no bulk request.
- `--limit N` makes at most N fetch attempts. A bulk request counts as
  one. The lookups that find a fund do not count. A request left
  without an attempt is recorded as deferred.
- `--no-securities` skips the security lookups and the bulk requests.

### Checking the setup

`login` does nothing, since there is no sign-in. `login --check` asks
each enabled provider for its cheapest answer, such as a product list
or one lookup. It shows what each one answered. A provider with nothing
cheap to ask says so: the inbox, xtrackers, invesco and vanguard. The
check exits:

- `1` when FINRA's credential is not set, or FINRA refuses it;
- `3` when FINRA does not answer, or its answer says neither, and when
  none of the providers asked answers. That is no verdict.
- `0` otherwise. A public source that fails is named, and a download
  asks the others. The download's log names each request that failed.

### When a fact is fetched again

A fund's holdings count as current while the newest are younger than
`max_age_days`. Past that age, the collector first asks the provider
how recent its newest holdings are, where the provider can tell. If
wealthdb already has holdings of that date, nothing is fetched. Holdings
that an earlier download fetched count as on hand, even before they
reach wealthdb's main database.

A security looked up within `max_age_days` is not looked up again. A
stock that lacks a company's figures is asked for them, unless a run
within `max_age_days` asked for them. So a second `download` on the
same day fetches nothing.

A held fund also wants facts beyond its holdings
([adapters/refdata.md §5](../../wealthdb/docs/adapters/refdata.md#5-the-wanted-list)):

- its risk metrics: the rate sensitivities its N-PORT filing states;
- its characteristics: the figures its issuer's page states, such as
  duration, yields and credit quality;
- its money-market figures: its 7-day yields and its weighted average
  maturity and life;
- its dividend calendar.

The first provider, in `providers` order, that knows the fund and gives
the fact is asked, even where another provider serves its holdings. A
fact counts as current while its newest day in wealthdb is younger than
`max_age_days`, or for `max_age_days` after an earlier download fetched
it. `--backfill` also asks for each past date while the fund was held,
and the last one before the holding began. It asks a provider that
states the fact for past days, such as a filing. A date already on hand
is skipped. [DESIGN.md](DESIGN.md#facts-beyond-a-funds-holdings) gives
the full rules, and those of
[the dividend calendar](DESIGN.md#the-dividend-calendar).

### What a dry run shows

A dry run prints a `facts` section after its requests. It has one line
of counts for each fact wanted. Then it has one line for each fund or
security that stays without the fact:

```
facts
characteristics	3 wanted, 1 planned, 1 had
characteristics	symbol:EXMB	no provider claims it
earnings	2 wanted, 1 planned, 0 had
earnings	isin:XX0000000002	no provider claims it
```

- `planned` counts those that a request of this run asks for.
- `had` counts those on hand within `max_age_days`, in wealthdb's main
  database or from an earlier download. For a company's figures, an
  earlier download counts only where it asked for them, or where a bulk
  answer stated one.

The reason a fund or security is left without the fact is one of
these:

- `no enabled provider answers it`: no provider of the collector gives
  the fact.
- `provider off: NAMES`: only providers that the run does not ask give
  it.
- `no provider claims it`: the providers that give it do not know the
  fund or security.
- `NAME waits N days after a request`: the provider is asked about a
  security once in N days at most. An earlier run sent it a request
  within them, a failed one too.
- `deferred by --limit`: its request waits for the next run.
- `the lookup failed`: a provider that gives the fact could not be asked
  about the fund. A timeout does this.

### A short run

A download logs the same counts, one line per fact. It ends with one
`lost:` line for each fund, security or bulk request that lost a fact
to a failure in this run. That is a request that failed with no other
answer, a failed lookup of the fund or of its dates, or, for
`monthly_returns`, any one date that failed:

```text
lost: symbol:ACWI: this run failed on monthly_returns; rerun with --backfill --ref symbol:ACWI
```

The line names what a rerun should ask for: the fund, the security, or
the bulk request that failed.

- A fund is named by the facts it lost. Its holdings are named only
  where it lost nothing else, since the rerun asks for them too.
- The rerun gets back what was lost, and asks only for the dates still
  missing.
- A line names `--backfill` only where the run had it.
- Where the provider waits some days after a request, a rerun would ask
  nothing. So the line names the day from which a run asks again:

```text
lost: isin:CH0000000001: this run failed on dividend_calendar; six is asked again from 2026-08-15
```

A `lost:` line does not change the exit status, so one timeout does not
fail a nightly run. A provider can answer that it has nothing for a
fund. That loses nothing, and no line names the fund.

`download --debug` writes `screenshots/http-trace.jsonl` into the
download's folder. It has one line for each request, the plan's lookups
included: its URL, status, timing and size. It holds no copy of the
answers. `prune` deletes it.

## Providers

Each provider below says what it gives and what it needs. Its
**Terms** quote its source's rules. Turning on a provider that is off
by default accepts them. [DESIGN.md, Pace](DESIGN.md#pace) says how
fast the collector asks each source.

### inbox

Holdings that come some other way: a document a fund sent, or the
basket from a note's term sheet. The file goes into a folder named
after the fund and the day it describes:

```
<data-dir>/inbox/isin_XX0000000001/2026-06-30/holdings.csv
```

The folder name is the fund's reference, with `_` in place of `:`.
`wealthdb -r refdata-wanted` prints the reference of every fund the
collector reads, structured products among them. A folder holds one
file of holdings:

- a holdings table, CSV or XLSX: an issuer's own download, or a file
  made by hand. Its header row names at least each holding (`name`) and
  its `weight` (percent of net assets). It may also name `isin`,
  `cusip`, `ticker`, `country`, `currency`, `sector`, `industry`,
  `asset_type`, `quantity` and `market_value`, in an issuer's own
  wording too. Lines above the header, and notes below the table, are
  skipped. A row with a name alone ends the table, so a file with
  holdings after such a row is refused;
- or an N-PORT `primary_doc.xml`.

A download copies each folder once, beside whatever provider serves the
fund. The inbox itself is never changed.

The basket of a structured product comes only this way. No provider
reads one. Exchange reference data lists no constituents, and issuers'
product pages do not allow automated download.

A factsheet that states a split rather than a list of holdings (40%
Europe, 35% North America, 25% the rest) has no lines to look through.
Neither has a private fund's offering document. Such a split goes into
a declaration instead
([EXPOSURE.md, The declarations ledger](../../wealthdb/docs/EXPOSURE.md#the-declarations-ledger)).
No provider reads factsheets.

### sec-nport

US registered funds and ETFs, from their N-PORT filings on SEC EDGAR:
the list of holdings each fund files every quarter. On by default. It
needs `contact`.

- Each filing lists every holding: ISIN, CUSIP, ticker, value, weight,
  currency, asset category and the issuer's country. It states no
  sector.
- A fund with a quarter or more of its net assets in debt states its
  rate sensitivities: how much its value moves when interest rates or
  credit spreads move.
- A filing states each share class's total return for the three months
  to its report date. The collector keeps the return of the class that
  the fund's ticker names, for a fund that a benchmark names.
- A fund with an ISIN from outside the US files no N-PORT.
- Filings are quarterly and two to five months old, so the report often
  flags their holdings as `aged`.
- `--backfill` reads every filing from the days the fund was held, and
  the last one before them.

For a fund that a benchmark names, `--backfill` reads these returns
from every filing since the start the wanted list names, held or not.
Holdings fetched earlier do not count as having the returns, so no
`load --force` is needed:

```sh
wealthdb collect refdata download --backfill --no-securities --ref symbol:ACWI --ref symbol:BND --ref symbol:IVV
wealthdb collect refdata load
wealthdb load refdata
```

[DESIGN.md](DESIGN.md#sec-nport) says how it reads its source.

**Terms.** "Information presented on sec.gov is considered public
information and may be copied or further distributed by users of the web
site without the SEC's permission." The SEC's fair-access rules allow at
most ten requests a second. They require a User-Agent that names the
tool and a contact address. The collector sends
`wealthdb-refdata/1 <contact>` and keeps to the limit.

### sec-nmfp

US money-market funds, from their N-MFP filings on SEC EDGAR: the
report each fund files every month. On by default. It needs `contact`.

- A fund is asked about only when the wanted list wants its
  money-market figures (`money_market`).
- Each filing states the fund's weighted average maturity and weighted
  average life, in days, and its 7-day gross yield. It also states the
  7-day net yield of each share class; the held class's is read. The
  fund's securities are not read.
- A fund files within five business days of the month's end, so its
  figures are at most about five weeks old.
- `--backfill` reads every monthly filing from the days the fund was
  held.

[DESIGN.md](DESIGN.md#sec-nmfp) says how it reads its source.

**Terms.** As `sec-nport`.

### spdr

State Street's SPDR ETFs, US and UCITS, from the daily holdings file
each fund page links, and the figures the page states. Off until
`providers` names it.

- The holdings file lists every holding with its ISIN (UCITS) or CUSIP
  (US), weight, shares, currency and sector. It is today's holdings,
  with no history.
- The fund page states a bond fund's duration, its yields to maturity
  and to worst, its average coupon and maturity, its option-adjusted
  spread and its convexity. It states the 30-day SEC yield (US funds),
  the distribution yield, and a bond fund's credit-quality and maturity
  breakdowns. An equity fund's P/E is not read: the page states it only
  as a forecast.
- The dividend calendar comes from one workbook for the US and one for
  EMEA. Each lists every distribution of the region's funds. The
  calendar costs one request per region a run.

[DESIGN.md](DESIGN.md#spdr) says how it reads its source.

**Terms.** State Street's site terms allow "producing print-outs for
your own personal use", and forbid publishing or redistributing the
content "for other than use for or on behalf of yourself". Its
robots.txt leaves the fund finder, the fund pages and the holdings
files open. Each file's footer adds: "The whole or any part of this
work may not be reproduced, copied or transmitted or any of its
contents disclosed to third parties without State Street Investment
Management's express written consent." The distributions workbooks come
from the same host, and no such clause shows in their footers.

### sprott

Sprott's US ETFs, from the holdings table each fund page embeds. Off
until `providers` names it.

- The fund is found by its ticker among the fund pages that the site's
  home page links.
- The table lists every holding with its name, weight, shares, market
  value and ticker. A ticker followed by an exchange code names a
  listing abroad. It is kept aside, not read as a US symbol. The SEDOL
  column is not read.
- The table is today's holdings, with no history.

**Terms.** The site links no terms of use (checked 2026-10-14). Its
privacy policy covers personal data only. The holdings are the fund's
own publication, read once a run.

### swisscanto and swissfunddata

A fund that no daily file describes, from its newest annual and
semi-annual reports. Off until `providers` names them.

- `swisscanto` reads Swisscanto's funds, found through Swisscanto's
  product API.
- `swissfunddata` reads a fund sold in Switzerland, found through the
  public API of swissfunddata.ch. It reads a share class open to every
  investor, and reports in English or German. It needs no account, no
  login and no cookie.
- Both reports are read, so a fund has two sets of holdings a year.
- A report is months old the day it appears, so its holdings read as
  aged. It is fetched again once `max_age_days` has passed since the
  last fetch.
- Swisscanto's reports list each position's ISIN. Other reports list
  names only. wealthdb finds each name among the shares that the other
  funds' files list.

[DESIGN.md](DESIGN.md#swisscanto-and-swissfunddata) says how they read
their sources.

**Terms.** Swisscanto's legal notice prohibits accessing the site's
contents systematically "to compile a collection, a database or a
directory". swissfunddata's disclaimer bars professional market data
distributors from using, systematically extracting, scraping or
commercially exploiting its data. It requires consent for any public or
commercial use. The reports are the funds' own publications, read for
the funds held, at most once in `max_age_days`.

### fidelity-529

The portfolios of a state 529 plan that Fidelity runs, from the plan's
annual report. Off until `providers` names it. The report's URL and the
broker's name prefix are set in `fidelity_529_plans`
([Settings](#settings)).

- A portfolio is recognized by its name, as brokers write it: the
  prefix, then "… PORT …". That costs no request.
- The report lists each portfolio's Fidelity funds with their shares
  and value, as of the plan's year end. A fund's weight is its value's
  share of the portfolio's net assets.
- The SEC's list of fund series and classes names each fund's ticker.
  So the provider needs the SEC `contact`.
- Once a portfolio's holdings are in wealthdb, the wanted list names its
  funds too. The next download reads their filings with `sec-nport`.
  The look-through then reaches the stocks and bonds they hold.

**Terms.** The report states: "This report and the financial
statements contained herein are submitted for the general information
of the holders of units of the Portfolios." fidelity.com answers the
tool's User-Agent with 403 for its other pages, its terms too. It
serves the report. The SEC's content may be copied and redistributed.
The report is read for the portfolios held, at most once in
`max_age_days`.

### ishares

BlackRock's iShares funds, from the holdings each fund page serves, and
the figures the page states. Off until `providers` names it.

- US funds: today's holdings only. Stocks come with tickers, bonds with
  CUSIPs and ISINs.
- UCITS and Swiss funds: the site serves the latest holdings, those of
  the last month end and those of the last year end. `--backfill`
  fetches those days.
- A bond's line brings its duration and yields. So the holdings of a
  bond fund bring the durations of its bonds.
- The fund page states the fund's effective duration and its yields: to
  maturity, to worst, distribution, 30-day SEC and 12-month trailing.
  It states the weighted average maturity and coupon, the
  option-adjusted spread, the convexity and an equity fund's P/E. A US
  page adds the credit-quality and maturity breakdowns.
- The dividend calendar lists each distribution with its record, ex and
  pay days.

[DESIGN.md](DESIGN.md#ishares) says how it reads its source.

**Terms.** BlackRock's terms forbid using "any robot, spider,
intelligent agent, other automatic device, or manual process to search,
monitor or copy this Website ... without BlackRock's permission". They
allow downloading "material displayed on this Website for your personal
use".

### xtrackers

DWS's Xtrackers ETFs, from the holdings export each fund page links,
and the figures the page states. Off until `providers` names it.

- The export lists every holding with its ISIN, country, currency,
  exchange, type, sector and weight. It states no day, so it is dated
  by the day of the download.
- A fund that tracks its index through a swap exports its substitute
  basket, not the index. Name a proxy with `always` for such a fund.
- The fund page states a bond fund's effective duration, yield to worst
  and average coupon. It states no figure of an equity fund's own.
- The dividend calendar lists each distribution with its record, ex and
  pay days and its dividend per share.

[DESIGN.md](DESIGN.md#xtrackers) says how it reads its source.

**Terms.** DWS's robots.txt disallows `/etfdata/*` and `/export/*`, the
export's path. It leaves the page data (`/api/`) open. DWS's legal
notice states no rule on automated access. The export's first row
reads: "Although information in this document has been obtained from
sources believed to be reliable, DWS does not guarantee its accuracy,
completeness or fairness".

### invesco

Invesco's ETFs, from the data that its fund pages read. Off until
`providers` names it.

- UCITS funds: the holdings, the index's constituents and the swap
  counterparties. A fund with swap counterparties holds a substitute
  basket. The look-through then reads the index lines instead.
- US funds: the holdings, with ticker, CUSIP, units and security type.
- Today's holdings only.
- The fund's figures: a bond fund's effective duration, yield to
  maturity, average coupon and maturity, and a US bond fund's yield to
  worst. A US equity fund's P/E. The distribution yield, and a US fund's
  30-day SEC yield and 12-month distribution rate. A bond fund's
  credit-quality and maturity breakdowns.
- The dividend calendar: a US fund's lists every distribution. A UCITS
  fund's states only the latest, so its history grows from run to run.
  A fund that pays twice within `max_age_days` can miss a distribution
  between two runs.

[DESIGN.md](DESIGN.md#invesco) says how it reads its source.

**Terms.** Invesco's terms grant "a limited, non-exclusive and
revocable license to access and make personal use of the Website". They
forbid "devices (including software) that are designed to provide
repeated automated access to the Website" and "any data mining, robots,
or similar data gathering and extraction tools".

### amundi

Amundi's ETFs, from the product data behind the fund pages of Amundi's
Swiss site. Off until `providers` names it.

- Today's holdings, each with its ISIN, weight, sector and country of
  risk.
- A fund that tracks its index through a swap holds a substitute
  basket. The data lists only the index's top ten, so no index lines
  are read. Name a proxy for such a fund in `exposure.proxies`.
- The dividend history states each dividend's amount, currency and ex
  day. It states no record or pay day. wealthdb derives the record day
  from the ex day, by the market's settlement cycle.

[DESIGN.md](DESIGN.md#amundi) says how it reads its source.

**Terms.** Amundi's legal notice for its Swiss site lets a visitor
download pages or parts of the site "ausschließlich für Ihren
persönlichen Gebrauch" (for personal use only). It forbids reproducing
the site or using it for public or commercial purposes without
Amundi's written consent.

### vanguard

The distributions of Vanguard's US ETFs, from each fund's profile page
on Vanguard's US investor site. It gives the dividend calendar alone:
no holdings and no figures. Off until `providers` names it.

- The page lists each distribution of about the last 18 months: its
  type, amount per share and days. Amounts are in US dollars.
- The calendar costs one request per fund.
- Vanguard's mutual funds and its UCITS ETFs are not read.

[DESIGN.md](DESIGN.md#vanguard) says how it reads its source.

**Terms.** Vanguard's US terms grant "a limited, revocable,
nonexclusive, nontransferable license to view, store, bookmark,
download, and print the pages within this Site solely for your
personal, informational, and noncommercial use or as expressly
authorized by Vanguard in writing". They forbid overburdening the site
by "using devices or software that provide repeated automated access to
this Site, other than those made generally available by Vanguard". The
UK professional site's terms have the same clause. Vanguard's
robots.txt disallows only `/images/`, `/static/` and `/404`. These terms
are of the same class as Invesco's.

### sec-edgar

What the SEC knows of a US-listed company, found by its ticker. On by
default. It needs `contact`. It gives:

- its SIC code, an industry code that wealthdb reads as a coarse
  sector;
- its state or country of incorporation and of its business address;
- its latest reported shares outstanding;
- its reported figures, each for the period it covers: diluted earnings
  and dividends per share, net income, revenue, operating income,
  interest expense, long-term debt, cash, operating cash flow and
  capital expenditure;
- for a share held directly, the dividends its filings tag: its
  dividend calendar.

A security held directly gets every period its company reported. With
`constituents` on, the securities held through funds get the figures of
recent quarters, from tables of every company at once. A company that
tags its dividends in its filings gives each one's record day, pay
day, declared day and amount; about one dividend payer in ten does. US
filings state no ex day. A depositary receipt is not asked about, since
its registrant files no 10-Q.

[DESIGN.md](DESIGN.md#sec-edgar) says how it reads its source.

**Terms.** As `sec-nport`.

### gleif

Who issued a security, from the Global LEI Foundation's API, by the
security's ISIN. On by default. It gives the issuer's LEI (its global
legal entity identifier), name, legal country and headquarters country.
The name is the legal name where that is in Latin script. Else it is
the first of the record's names in Latin script, in this order:

- the legal name in English;
- the preferred ASCII transliteration;
- the automatic transliteration;
- the legal name in another language.

Else it is the legal name as it is. Where the name is not the legal
name, the database also keeps the legal name, as `legal_name`.

A US share ISIN that GLEIF maps to a company abroad belongs to a
depositary receipt. For it, the issuer's other ISINs come too, so
wealthdb can find the share the receipt stands for. A security held
through funds is asked about when it lacks a country, or a sector under
a US ISIN, which may be a receipt's.

**Terms.** "The data available through the Access Service are provided
under the CC0 license" (GLEIF's terms of use for LEI data, §II.3).

### openfigi

A security's FIGI, name, ticker, exchange and type, from OpenFIGI's
mapping API. On by default. A FIGI is an open identifier for a
security, and it ties the security's other identifiers together.

- It asks by ISIN, else CUSIP, else US ticker. Five securities go into
  one request.
- A ticker is kept from a US listing only.
- A bond's type names its market, and wealthdb reads the bond's sector
  from it.
- `sec-nport` and `sec-nmfp` also ask it for the US ticker of a fund
  named by a US ISIN alone, one ISIN to a request.

**Terms.** Bloomberg "hereby dedicates FIGI Identifiers to the public
domain", including "redistribution of the FIGI Identifiers to your
customers for their use" (OpenFIGI's terms of service, §1). The API
takes 25 requests a minute without a key.

### finra

The dividend calendar of the depositary receipts traded over the
counter (OTC), from FINRA's OTC Daily List API. Off until `providers`
names it, and it needs a free FINRA credential.

- For each distribution it states the ex, record, pay and declaration
  days, and the gross rate per receipt in US dollars.
- FINRA states an estimate first, and the final rate later.
- It asks about the receipts held directly that want their calendar, by
  ticker.
- A receipt listed on an exchange is not on the OTC list, and gets no
  event.

[DESIGN.md](DESIGN.md#finra) says what it asks for, and how it reads
each distribution.

**Credential.** The API takes a free FINRA "Public" credential: a
client id and a secret. FINRA's API Console issues it, after creating a
free API user account there. Put both in `finra.env` in the secrets folder
(`~/.secrets` by default), readable by you alone (mode 0600):

```sh
FINRA_CLIENT_ID='<client-id>'
FINRA_CLIENT_SECRET='<client-secret>'
```

- `FINRA_ENV_FILE` names another file. `wealthdb collect refdata`
  reads the file only for `download` and `login`, the commands that ask
  FINRA.
- `--client-id VALUE` gives the id on the command line. The secret
  comes from `FINRA_CLIENT_SECRET` only: on the command line it would
  leak into `ps` and the shell history.
- Without both values, the provider asks FINRA nothing, and says which
  one is not set.
- With them, it takes an OAuth token from FINRA. Every request to
  `api.finra.org` carries the token. A token serves 30 minutes, then a
  new one is taken.
- The provider keeps the secret and the token in memory only. They
  never reach a download, the database, a log or the `--debug` trace.

**Budget.** A Public credential may receive 10 GB a month:

- A request asks only for the fields the provider reads, the tickers
  held and the days not yet fetched.
- `finra-usage.json` in the data folder keeps the bytes that FINRA's
  answers brought in each calendar month (UTC), a failed answer's too.
- Each data folder keeps its own tally. A second data folder, such as a
  rehearsal copy, spends against the same 10 GB without seeing the
  first one's tally.
- Before it is sent, each request counts as 3 MB, the most one answer
  may bring. A request that could pass 8 GB is not sent. The download
  stops with a message, and the calendar stays due.

**Check.** `wealthdb collect refdata login --check` takes a token and
asks for no data. It prints the month's tally against the 8 GB.

**Terms.**

- "The Equity Data may only be accessed and used by Developers with
  valid Access Credentials for the Query API of the following types:
  Public, Firm or Organization." (FINRA's Equity Data terms, §1.2)
- "Developer and its Authorized Users may access and use the Equity
  Data only for Developer's non-commercial personal or professional
  use." (§2.2)
- FINRA's API Terms of Service require access "solely using access
  credentials provided to Developer by FINRA" (§3.4).

FINRA takes 1,200 requests a minute; the client sends one a second.

### six

The dividend calendar of Swiss and Liechtenstein shares, from SIX Swiss
Exchange's share pages and its ex-dividend notices. Off until
`providers` names it.

- It asks about each share held directly whose ISIN starts with CH or
  LI. A depositary receipt is not asked about.
- The share page lists each dividend with its ex day, amount and
  currency, back to the oldest that SIX has. It costs one request per
  share.
- A share's list is asked for once a month at most, whatever
  `max_age_days` says. A request that failed also waits the month.
  `six-asked.json` in the data folder keeps the day of each share's last
  request.
- SIX's ex-dividend notices state the pay day. A run makes one search
  for them, over the days since the last search it finished. The first
  search reaches back a year.
- A notice counts only for the shares held when a search finds it. So a
  share first held later has no pay days from before.
- SIX states no record day. wealthdb derives it from the ex day.
- A notice names the issuer's contact, and its details the contact
  person and phone number. Only the ex day, pay day, gross amount,
  currency and ISIN are read and kept. Nothing else of a notice is
  stored or logged.

[DESIGN.md](DESIGN.md#six) says how it reads its source.

**Terms.** SIX's terms of use state that its information is "provided
by SIX exclusively for personal use as well as information purposes",
and that content "may not be reproduced or reused in any way or used
for commercial purposes". Its market data disclaimer forbids public or
commercial use without consent and adds: "Further distribution and use
by third parties prohibited." Its robots.txt leaves `/sheldon`, the
path of the share pages and the notices, open.

### jpx

The ex-dividend days of the shares listed in Tokyo, from the Japan
Exchange Group's daily list of ex-rights. Off until `providers` names
it.

- JPX is asked only while a Japanese share (ISIN JP) is held directly.
- The list states each dividend's record day and ex day. It states no
  pay day and no amount.
- A run makes one request for the list's page, and at most five for its
  files. The client asks JPX at most once every five seconds.
- Each daily file stays on the page for five business days, and covers
  only coming days. A run at least once a week misses no file.

[DESIGN.md](DESIGN.md#jpx) says how it reads its source.

**Terms.** JPX's terms of use state: "The collection of data or
secondary use of information from this website for commercial purposes
is strictly prohibited", and "Please refrain from automatic information
retrieval and other operations which may lead to high-load and/or high
frequency access." Its robots.txt leaves the list open. The collector
reads one page and at most five files a run.

## Where the data goes

Each `download` writes one folder, named by its UTC time, under
`$XDG_DATA_HOME/wealthdb/refdata/`. It holds the raw files of each
source, and a `run.json` file that lists every request and how it went.
One failed request does not fail the download. A download that crashed
is marked so, and `load` never reads it
([shared run status](../README.md#debug-artifacts-run-status-and-pruning-bronze)).

`load` reads the downloads into `refdata.db`, the collector's own
database, beside those folders. It keeps what the providers state, with
their labels in their own words:

- each fund's holdings, its attributes, counterparties and rate
  sensitivities, and the figures it states about itself;
- each security's identifiers and facts;
- each company's reported figures, by period;
- the distributions of each fund and security.

A fund and day fetched again replace what the database held for them.
[DESIGN.md](DESIGN.md#storage) says how the folders and the database
are laid out, and
[adapters/refdata.md](../../wealthdb/docs/adapters/refdata.md) how
wealthdb reads the database.

The same data folder keeps the [inbox](#inbox), and two files of state
that providers keep between runs: `finra-usage.json` and
`six-asked.json`.

wealthdb reads the database as a source of kind `refdata` in
`wealthdb.cfg`. `wealthdb config banks` adds this entry. By hand, it
is:

```json
{ "id": "refdata", "kind": "refdata", "path": "${WEALTHDB_DATA_ROOT}/refdata/refdata.db" }
```

## Reclaiming disk

```sh
wealthdb collect refdata prune --dry-run   # print the plan, delete nothing
wealthdb collect refdata prune             # delete it
```

`prune` deletes the downloads that did not complete, and the `--debug`
traces. A complete download's raw files are something `load` reads, so
they stay. So do the inbox, the two state files and the database.

```sh
wealthdb collect refdata compact --dry-run               # print the plan and its bytes, write nothing
wealthdb collect refdata compact                         # rewrite the complete runs
wealthdb collect dedup --source refdata   # share identical files across runs
```

`compact` stores the files of the complete downloads in the form that
`download` stores new ones in. It removes nothing that `load` reads:

- It trims each filing archive to the documents that `load` reads, and
  compresses it. It first checks that the trimmed archive gives the
  same documents, byte for byte. An archive that does not trim is
  compressed whole.
- It compresses the plain text files that a provider stored.

`load` reads either form of a file, so a `load --force` rebuild gives
the same database. The parts of an archive that `compact` leaves out
exist only on EDGAR, and in a backup taken before.

- A file is replaced only once its new form reads back the same. So a
  sweep that was stopped is safe to run again.
- Like `prune`, it leaves alone a download that is not complete, or
  that changed within `--min-age-hours` (default 1). A download that
  `compact` just rewrote counts as changed, so a second sweep right
  after skips it.
- It prints the files of each step, and their bytes before and after.
  `-v` names each file.
- It rewrites what `load` reads, so it runs by hand only and is never
  scheduled. It must not run while a download or a load does.

`wealthdb collect dedup --source refdata` is the step after `compact`.
It makes the identical files of the complete downloads share one copy:
a report PDF fetched again, or the compressed answers that repeat. A
file that dedup shared stays shared among the downloads that `compact`
rewrites: its paths share one compressed copy. A download that is not
compacted yet keeps the old bytes. Run dedup again after `compact`: it
shares the compressed files again.
