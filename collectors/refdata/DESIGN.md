# refdata — design notes

These notes describe how `refdata` decides what to ask for, how each
provider reads its source, how fast it asks and how it stores what it
reads; [README.md](README.md) says how to set it up and run it, and
quotes the terms of each source.

## Provider order

- `providers` are asked in this order. For a fund:
  - A fund is offered for its composition only while it wants one, and
    for a fact only to the providers that answer it.
  - The first provider that claims it serves it. The inbox serves
    beside it.
  - The next provider claims it only when the fetch of the one before
    fails.
  - A provider standing by also reads the identifiers the first one
    found. So N-PORT finds a fund named by its ISIN by the ticker
    iShares lists for it.

  For a security:
  - Every security provider is asked for every security held directly
    that it can claim.
  - A security held through funds is asked only of a provider that can
    fill what it lacks.

## Facts beyond a fund's holdings

A held fund also wants facts beyond its composition: its risk metrics,
its characteristics, its money-market figures and its dividend calendar
([adapters/refdata.md §5](../../wealthdb/docs/adapters/refdata.md#5-the-wanted-list)).
The providers that answer a fact are offered it in `providers` order,
even where another provider serves the composition. The first that
knows the fund is asked; the next ones stand by. A provider asked for
facts alone keeps only those facts in silver, never the composition its
document also states. A fact counts as current while gold's newest day
for it is younger than `max_age_days`. A fact an earlier run fetched
counts as current for `max_age_days` after that run. `--backfill` also
asks for each past date while the fund was held, and the last one
before the holding began, from a provider that states the fact for past
days, such as a filing. A date that gold holds the fact for, or that an
earlier run fetched, is skipped.

An issuer's fund page answers a fund's characteristics. A page that does
not come leaves them due for the next run, and a warning names it. So
does a page that comes in no layout its provider knows. A fund page that
states no figure, such as an accumulating equity fund's, still answers
them for `max_age_days`. iShares checks no layout: its page answers them
only where it states a figure. Each provider section says what its fund
page is.

## The dividend calendar

The dividend calendar lists each distribution: its ex, record and pay
days, its amount and its currency. Gold reads a payment's record day
from it.

- Every held fund wants it. The fund providers that answer it are asked
  as for any fact.
- Each share held directly wants it too: a stock, a depositary receipt
  or a REIT. Every security provider that answers it and knows the
  share is asked. A bulk provider may answer many shares with one
  request.
- A calendar counts as current while gold's newest day for it is
  younger than `max_age_days`, or while an earlier run fetched it within
  that age.
- A source that lists no distribution, such as an accumulating share
  class, still counts as fetched.
- A provider keeps every distribution its source lists, the oldest too.
- Rows a source lists under one id are one distribution, such as a
  regular and a special payout on the same days. Their amounts are
  summed.
- Some sources list every distribution of a fund or share: iShares,
  SPDR, Xtrackers, Invesco's US funds, Amundi and SIX's share list.
  Vanguard lists every distribution of about the last 18 months, and
  counts as such a source.
- Loading such an answer drops the rows silver holds from that provider
  that the answer no longer lists, from the oldest day it lists on. So a
  day the source corrects leaves no stale distribution in silver. An
  answer that lists none drops nothing.
- This holds while runs load in the order they ran, as `load` loads
  them. An earlier run loaded after a later one, such as a run copied
  from another machine, can bring back a row the later answer dropped.
  `load --force` rebuilds silver in order.
- The other sources add to what silver holds: FINRA, Invesco's UCITS
  funds, SIX's notices, JPX and `sec-edgar`.

## Bulk requests

A bulk provider answers many securities with one request, such as a
table of every company's figure for one quarter. It plans its requests
after the security lookups. It decides itself which requests of earlier
runs to make again.

## Providers

### sec-nport

US registered funds and ETFs, from their N-PORT filings on SEC EDGAR.

- The fund is found by its ticker in the SEC's ticker file.
- A fund named by a US ISIN alone is found by the ticker of its US
  listing. OpenFIGI names that ticker, once a run for each ISIN. This
  lookup runs only in a run that asks `openfigi`. So `providers` must
  enable it, and `--provider`, where given, must name it.
- A fund with an ISIN of another country files no N-PORT. It is not
  claimed.
- Each filing lists every holding: ISIN, CUSIP, ticker, value, weight,
  currency, asset category and the issuer's country. A currency forward
  states both legs; a derivative names its counterparty.
- `--backfill` reads every quarterly filing inside the days the fund
  was held, and the last one before them: the composition in force when
  the holding began.

A filing states each share class's total return for the three months
that end at its report date. The collector keeps the class the fund's
ticker maps to, in `fund_returns`
([refdata.md §2](../../wealthdb/docs/adapters/refdata.md#2-coverage-matrix)).
Another class has other fees, so it is another fund. `sec-nport` is
asked for these figures for a fund whose
wanted-list entry wants `monthly_returns`: a fund a benchmark names.
`--backfill` reads them for every filing from the start of the
monthly_returns want on, whatever days the fund was held. A composition
fetched earlier does not count as having them, so no `load --force` is
needed:

```sh
wealthdb collect refdata download --backfill --no-securities --ref symbol:ACWI --ref symbol:BND --ref symbol:IVV
wealthdb collect refdata load
wealthdb load refdata
```

A debt holding also states its coupon kind, and whether it is in
default, its interest payments in arrears or its coupon paid in kind. A
holding in another currency states the exchange rate it was valued at,
in units of its currency per US dollar.
A fund with a quarter or more of its net assets in debt states its rate
sensitivities: what its value moves by for a move in rates of one and
of one hundred basis points, per currency and tenor, and for a one
basis point move of investment-grade and of non-investment-grade credit
spreads. `sec-nport` is asked for these figures for a fund whose
wanted-list entry wants `risk_metrics`
([adapters/refdata.md §5](../../wealthdb/docs/adapters/refdata.md#5-the-wanted-list)),
even where another provider serves its composition.

N-PORT carries no sector. Public filings are quarterly and two to five
months old, so a composition is often flagged `aged` in the report.

### sec-nmfp

US money-market funds, from their N-MFP filings on SEC EDGAR.

- A fund is asked for only when its wanted-list entry wants
  `money_market`.
- The fund is found as for `sec-nport`, by its ticker or its US ISIN.
  A series that files no N-MFP is not claimed.
- Each monthly filing states the series' weighted average maturity and
  weighted average life, in days, and its 7-day gross yield. It states
  each share class's 7-day net yield; the held class's is read. A class
  the filing does not list has no net yield. The portfolio's securities
  are not read.
- An N-MFP3 filing states the yields for each business day of the
  month. An N-MFP2 filing, the form before it, states them once, for the
  report date. Each figure is dated the day it describes.
- A filing states a yield as a fraction (0.0425). It is kept in percent
  (4.25).
- `--backfill` reads every monthly filing inside the days the fund was
  held.

A fund files within five business days of the month's end, so its
figures are at most about five weeks old.

### spdr

State Street's SPDR ETFs, US and UCITS, from the daily holdings file
each fund page links and the figures the page states.

- The fund is found by its ISIN or CUSIP in State Street's fund finder,
  or by its ticker among the US funds.
- The file lists every holding with its ISIN (UCITS) or CUSIP (US),
  weight, shares, currency and sector; a UCITS file adds the trading
  country and the industry. A cash line states no weight and counts in
  the fund's remainder.
- The file is today's holdings; there is no history.

The fund page states figures for the fund as a whole:

- a bond fund's duration, its yields to maturity and to worst, its
  average coupon, its average maturity in years, its option-adjusted
  spread and its convexity;
- the 30-day SEC yield (US funds) and the distribution yield;
- a bond fund's credit-quality breakdown and maturity ladder.

An equity fund's page states its P/E only as a forecast for the next
fiscal year, so the P/E is not read. The figures of the fund's index are
not read either. A UCITS page writes decimal commas. The page names its
own number format, and its figures are read through it.

For a request that asks for characteristics, a fetch makes one more
request, for this page. Each figure carries the day its table states,
else the day of the holdings file. A page without a table of the fund's
figures is no fund page.

The dividend calendar comes from one workbook per region. Each lists
every distribution of the region's funds:

- The US workbook states each distribution's ex, record and payable
  days. It names the dividend and the short- and long-term capital
  gains it pays, in US dollars. The dividend is one event; the two gains
  together are one capital gain. Its days are written month first.
- The EMEA workbook lists open and closed funds. It states each
  distribution's announcement, ex, record and payment days and its
  amount with its currency. Each row is a dividend. Its days are
  written day first.

A run asks for each workbook once, whatever number of funds want their
calendar. So the calendar costs one request per region a run. Where
only the calendar is due, the fetch asks for the holdings file too. A
fund's rows are found by its CUSIP or ticker (US) or by its ISIN
(EMEA). A fund without a row has paid nothing, and its calendar counts
as fetched. Each distribution is dated by the day of the holdings
file.

### swisscanto and swissfunddata

A fund no daily file describes, from its newest annual and semi-annual
reports.

- `swisscanto` finds a Swisscanto fund by its ISIN in Swisscanto's
  product API, which links its umbrella's reports.
- `swissfunddata` finds a fund distributed in Switzerland by its ISIN
  in the public API of swissfunddata.ch, which lists its documents. It
  reads a share class that is open to every investor, and its reports
  in English or German.
- Each report is a PDF with an inventory per sub-fund. The held fund's
  is the one whose title its name names. Both reports are read, so a
  fund has two compositions a year.
- A report is months old the day it appears, so its composition reads
  as aged. It is fetched again once max_age_days has passed since the
  last fetch.
- Swisscanto's inventory lists each position's ISIN. Other reports list
  names only, under industry or country headings. Gold finds each
  name's share among the shares the other funds' files list.
- swissfunddata's site asks a visitor for an investor category and
  shows a disclaimer. Its API answers the three reads the provider
  makes without either: the suggestions for an ISIN, a share class's
  details, a report. No account, no login, no cookie.

### ishares

BlackRock's iShares funds, from the holdings each fund page serves and
the figures the page states.

- **US funds** are found by ISIN, CUSIP or ticker in the US site's
  product list. The holdings file is a CSV dated in its preamble. Equity
  lines carry tickers, bond lines CUSIPs and ISINs. The site serves the
  current holdings only.
- **UCITS and Swiss funds** are found by ISIN in the Swiss site's
  product list. The holdings carry ISINs. The fund page names the
  columns and the days the site serves: the latest, the last month end
  and the last year end. `--backfill` fetches those.

A local ticker of a non-US listing goes to the payload, not the ticker
column: it would read as a different US symbol. Bond lines add their
duration, yields, exchange rate and accrual date. So a composition
brings the durations of a bond fund's lines.

The fund page states figures for the fund as a whole:

- its effective duration;
- its yields: average yield to maturity, yield to worst, distribution
  yield, 30-day SEC yield and 12-month trailing yield;
- its weighted average maturity and coupon, option-adjusted spread and
  convexity;
- an equity fund's P/E ratio;
- on a US page, the credit-quality and maturity breakdowns.

The weighted average maturity is kept in years. A page that states it
in days is converted at 365.25 days a year.

For a request that asks for characteristics, a US fetch makes one more
request, for this page. It keeps the fund's entry in the product list,
which fills a figure the page lacks. A Swiss fetch keeps the page it
already reads. Each figure carries the day the page or the entry states
for it, else the day of the site's newest holdings.

The dividend calendar lists each distribution with its record, ex and
payable days:

- A US page states it with the figures. It names the income, the short-
  and long-term capital gains and the return of capital each
  distribution pays, in US dollars. Each part with an amount is one
  event. Income is a dividend; the two gains together are one capital
  gain. A distribution that names no part is one event of kind `other`.
- The Swiss site serves it apart, in an answer the fund page names. It
  states the amount with its currency, and each row is a dividend. An
  accumulating class answers with no distribution.

On a US page the calendar costs no request more than the
characteristics: it comes with the same page. Where only the calendar
is due, the fetch asks for the holdings file and the page. On the Swiss
site it costs one request per fund, made with the current holdings.
Each distribution is dated by the day of the site's newest holdings.

### xtrackers

DWS's Xtrackers ETFs, from the constituent export each fund page links
and the figures the page states.

- A fund is claimed by its ISIN when its name names the issuer, as
  brokers write it.
- The workbook lists every constituent with its ISIN, country,
  currency, exchange, type and weight. Its "Industry Classification" is
  the sector. Weights are fractions and read as percent.
- The workbook states no day; the day of the fetch dates it. A
  swap-replicated fund exports its substitute basket, not the index:
  name a proxy with `always` for such a fund.

The fund page states a bond fund's effective duration, yield to worst
and average coupon. It states no figure of an equity fund's own: the
P/E and the dividend yield it shows are its index's. It shows no
credit-quality or maturity breakdown.

The page is a script app. For a request that asks for characteristics, a
fetch makes one more request, for the data the page reads. Each figure
carries the day the page states, else the day of the fetch. Data
without the fund's key facts is no fund page's.

The dividend calendar comes from the same data. Its dividends table
lists each distribution with its record, ex and pay days and its
dividend per share:

- The amount is in the share class currency that the key facts state.
- A row whose record day comes before its ex day is kept as written.
- An accumulating class has no table. Its calendar counts as fetched.
- A distributing class whose data has no table leaves the calendar due,
  and a warning names it.

Where the characteristics are due too, the calendar costs no request
more. Where only the calendar is due, the fetch asks for the export and
the page data. Each distribution carries the day of the fetch.

### invesco

Invesco's ETFs, from the data API its fund pages read.

- A fund is claimed when its name names the issuer. A UCITS fund is
  asked for by ISIN, a US fund by CUSIP.
- UCITS: the fund's holdings, its index's constituents and its swap
  counterparties. A fetch fails where the swaps request fails in any
  way but a 404, which says the fund has none. A fund with swap
  counterparties holds a substitute basket: its holdings count as
  `collateral`, the look-through reads the
  index lines, and each counterparty is a row of role `swap`.
- US: the holdings with ticker, CUSIP, units and security type.
- The API serves the current holdings only.

A fund page reads its figures from the same API:

- a bond fund's effective duration, yield to maturity, average coupon
  and maturity in years; a US bond fund's yield to worst too;
- a US equity fund's P/E;
- the distribution yield; a US fund's 30-day SEC yield and 12-month
  distribution rate, read as its trailing yield;
- a bond fund's credit-quality and maturity breakdowns.

The forward P/E is a forecast, so it is not read. A UCITS fund's
answers name a breakdown's parts by a key, such as `aA` or
`5to10Years`. They are kept as named.

For a request that asks for characteristics, a fetch makes two more
requests: the fund's characteristics and its yields. For a bond fund it
makes two more, for the breakdowns. A view of the fund page makes more requests
than these. Each figure carries the day its answer states, else the day
of the holdings. Answers of which none is an object are no fund page's.
The answers name no asset class: a fund whose characteristics state a
bond figure reads no P/E.

For a request that asks for its dividend calendar, a fetch makes one more
request, for the fund's distributions:

- A US fund's answer lists every distribution with its ex, record and
  pay days and its amount. It names the ordinary income, the short-
  and long-term capital gains, the return of capital and any
  liquidation each pays. Each part with an amount is one event; the two
  gains together are one capital gain.
- A UCITS fund's answer states only the latest distribution: its
  announcement, ex, record and payment days, its amount per share and
  its currency. Silver keeps every distribution a run reads, so the
  history grows from run to run. A fund that pays twice within
  `max_age_days` can miss a distribution between two runs.

Where only the calendar is due, the fetch asks for the holdings too.
Each distribution is dated by the day of the holdings.

### amundi

Amundi's ETFs, from the product API behind the fund pages of Amundi's
Swiss site.

- A fund is claimed when its name names Amundi or Lyxor and an ETF, as
  brokers write it.
- The API answers a read-only POST, since it has no GET form, for
  private investors in Switzerland. It serves the current holdings,
  each with its ISIN, weight, sector and country of risk.
- A fund that replicates its index through a swap holds a substitute
  basket. Its holdings count as `collateral`. The API lists only an
  index's top ten, so no index lines are read: name a proxy for such a
  fund in `exposure.proxies`.

For a fund that wants its dividend calendar, the same POST asks for
the fund's dividend history too, whatever its request asks for. So the
calendar costs no request more.

- The history states each dividend's amount and currency by one date,
  the ex day. It states no record or pay day. Gold derives the record
  day from the ex day by the market's settlement cycle.
- The API writes the day as an epoch millisecond. It reads as the day
  of the nearest UTC midnight, so a day written as midnight in a
  European time zone keeps its date.
- An answer without a history leaves the calendar due, and a warning
  names it.

Each dividend is dated by the day of the holdings.

### vanguard

The distributions of Vanguard's US ETFs, from each fund's profile page
on Vanguard's US investor site. It answers the dividend calendar alone:
no holdings and no figures.

- A fund is claimed when it has a US ticker and its name names Vanguard
  and an ETF, as brokers write it. Vanguard's mutual funds are not read.
- The page lists each distribution of about the last 18 months: its
  type, amount per share, record day, reinvest day and payable day. For
  an ETF the reinvest day is the ex day. Amounts are in US dollars.
- A dividend, a capital gain and a return of capital are each an event
  of their own kind. The short- and long-term gains of one day are one
  capital gain.
- The calendar costs one request per fund. Each distribution carries
  the day of the fetch.
- A page without the list of distributions is refused, and the
  calendar stays due. A fund whose list is empty has paid nothing, and
  its calendar counts as fetched.

Vanguard's UCITS ETFs are not read. The UK professional site's fund
pages state their distributions, but no known source names the page of
an ISIN.

### sec-edgar

What the SEC knows of a US-listed company, found by its ticker in the
SEC's company ticker file:

- its SIC code, which gold reads as a coarse sector;
- its state or country of incorporation and of its business address,
  as EDGAR codes, which gold reads through EDGAR's own code list;
- its latest reported shares outstanding;
- its reported figures, each for the period it covers: diluted earnings
  and dividends per share, net income, revenue, operating income,
  interest expense, long-term debt, cash, operating cash flow and
  capital expenditure;
- for a share held directly, the dividends its filings tag: its
  dividend calendar.

The figures come from the SEC's XBRL API in two ways:

- By concept, for a security held directly that lacks a family of
  figures. One request per concept and company returns every period the
  company reported. Where several filings state a period, the last one
  filed counts. Some figures have a second concept, such as a newer one;
  the first concept that states a period counts. A company that
  reports none of the US GAAP concepts is asked for their IFRS twins,
  as a 20-F filer reports. A figure keeps the unit its filing states,
  so an IFRS filer's may be in its own currency. A concept a company
  does not report leaves that figure unknown.
- By frame, for the securities held through funds. One request per
  concept and calendar period answers for every company at once. A run
  asks for each quarter from the one the least current of these
  securities last reported, at most eight back, up to the last quarter
  that ended 45 days ago or earlier. For a figure summed over a period,
  it also asks for the calendar years of those quarters. A balance, such
  as debt or cash, is asked for at each quarter's end. A frame fetched
  before is not asked for again, unless it was fetched within 120 days
  of its period's end and is older than `max_age_days`, since late
  filers arrive. A frame holds US GAAP figures in US dollars only.

A figure by concept counts only from 10-K, 10-Q, 20-F, 40-F and 6-K
filings and their amendments. A frame states no form.

The dividend calendar comes from the company's 10-Q and 10-K filings,
not from the XBRL API, which serves no dates:

- A filing's inline XBRL can tag each dividend's record day, pay day,
  declared day and amount per share. About one dividend payer in ten
  tags them. US GAAP has no ex day, so the ex day stays empty.
- The first request reads the filings of the last fifteen months: the
  last 10-K and the 10-Qs since, about five. Each comes as its XBRL
  archive (0.2 to 3 MB), or as its main document where there is no
  archive.
- Of an archive, only the inline XBRL documents are read: the main
  document, and any other that declares inline XBRL at its start. The
  exhibits are plain HTML and are skipped. The run's log counts the
  archives read, the documents parsed and the members skipped. A
  download counts the members it leaves out of an archive as skipped.
- An archive keeps in bronze only the documents it reads: the main
  document and the other inline ones. Its images, exhibits, schemas and
  XBRL instance are left out. A parser that needs another member must
  fetch the filing again. An archive that does not read as a zip of its
  members is kept whole.
- A later request reads only the filings that no earlier run read. The
  company's submissions file names them, and the lookup reads it
  anyway. So a company that tags costs about one filing a quarter.
- A company whose filings of the last year tag no dividend day is
  asked again a year after its last check. Until then a dry run lists
  its calendar as `no provider claims it`.
- A depositary receipt is not asked: its registrant files no 10-Q.

The tagged facts form one dividend per member of the filing's dividend
axis, else one per context period. The amount is often tagged for the
quarter, apart from the days. It joins the one dividend of that
quarter. A dividend of preferred stock is left out. A partnership's
distributions to its limited partners count as dividends. A dividend
that several filings state takes each value from the latest filing
that states it, and is dated by that filing's day. Every dividend is
final.

A ticker abroad may be another company's in New York. So a security
quoted abroad is asked for only where its name and the SEC's agree on
the first word. One the wanted list gives no name is asked for by its
ticker alone. Quoted abroad means an ISIN from outside the US, or no
ISIN and a price in another currency than US dollars. A depositary
receipt's registrant (SIC 8880, or a name ending in `/ADR`) files from
its depositary's address, so its business address states nothing.

### finra

The dividend calendar of the depositary receipts traded over the
counter, from FINRA's OTC Daily List API. For each distribution it
states the ex, record, pay and declaration days and the gross rate per
receipt in US dollars.

What it asks for:

- the receipts held directly that want their calendar and have a
  ticker, by ticker, 100 tickers to a request;
- for a receipt new to it, the history since 2015-01-01;
- for the others, the days from the last one an earlier answer covered.
  That day is asked again, since its list may have grown after that
  run. Where gold's newest calendar day for the receipt is later, the
  days from that one.

A page holds up to 2,500 rows, and a full page asks for the next one.
So a run costs one token and a few requests. Each is a POST: the
token's, and the daily list's, whose filter has no GET form. A receipt
listed on an exchange is not on the OTC list and gets no event. Its
answer still counts as fetched for `max_age_days`.

Each distribution is one event, by FINRA's id (`dividendMasterID`):

- FINRA states an estimate first and revises it to the final rate under
  the same id. The latest entry wins. Its status is `estimated` or
  `final`. The pay day comes with the final entry.
- FINRA's comment gives the status in several forms. `FNL`, `(Final)`
  and `FINAL` read as final. `APX` and `(Approximate)` read as an
  estimate.
- The amount is the gross rate (`ADRGrossRate`) in US dollars. The net
  rate, the depositary's fee and the tax relief go to the payload.
- The kind comes from FINRA's dividend type code. `CD` is a cash
  dividend. `CSD` is the cash paid beside a stock dividend. Both are of
  kind `dividend`.
- Any other code is kept as kind `other`, with the code in the payload:
  a stock dividend, a split or a spin-off. The engine does not read
  kind `other` as a distribution.
- FINRA writes 9999-09-09 for a day it does not know. It reads as no
  day.
- An event is dated by the day of the list that states it.

### six

The dividend calendar of Swiss and Liechtenstein shares, from SIX
Swiss Exchange's share pages and its ex-dividend notices.

- A share held directly whose ISIN starts with CH or LI is claimed. A
  depositary receipt is not.
- The share page lists each dividend with its ex day, amount and
  currency, back to the oldest SIX has. It costs one request per share.
  The request names the share's ISIN and its currency, CHF where the
  share names none.
- The list is asked for again once the calendar is older than
  `max_age_days`. The collector asks for a share's list once a month at
  most, whatever `max_age_days` says. A request that failed also waits
  the month. Once SIX refuses a request for its rate, the run sends it
  no more, and the shares it did not ask for are due on the next run.
- `six-asked.json` in the data dir keeps the day of each share's last
  request, mode 0600. It is written as each request ends, so a run that
  stops early still counts what it asked. A file that does not read
  stops every request for a share's list.
- A share SIX does not list counts as answered, with no dividend.
- SIX's ex-dividend notices state the pay day. A run makes one search
  for them, over the days since the last one it finished. The first
  search reaches back a year. A second run on the same day searches
  nothing.
- The search answers SIX's notices of every type, 1,000 a page, and
  states how many it holds in all. The collector asks for each page
  until it has them all. Pages that stop short of that count fail the
  search, and so does a full page that states no count.
- A search goes through its days in spans of 31 days, the oldest first,
  and asks for at most 40 pages a run. A daily search takes one page;
  the first one takes a few dozen.
- A span that fails or reaches the cap ends the search. The answer's
  `meta.json` keeps the last day of the last span that finished
  (`through`), and the next run goes on from that day. Where no span
  finished, the search fails and the next run asks for the same days.
- Only the ex-dividend notices count. A notice names its share's ISIN,
  or several, or none.
- Each notice of a claimed share costs one more request, for its
  details. A notice that names no ISIN costs it only where its title's
  ex day is one a claimed share's list states; its details then name
  the share. A notice joins the dividend of its share and ex day. The
  share's next list keeps the pay days of earlier notices.
- A notice counts only for the shares held when a search finds it. So
  a share held later has no pay days from before.
- A notice names the issuer's contact, and its details the contact
  person and phone number. Only the ex day, pay day, gross amount,
  currency and ISIN are read and kept. Nothing else of a notice is
  stored or logged.
- SIX states no record day. Gold derives it from the ex day.

### jpx

The ex-dividend days of the shares listed in Tokyo, from the Japan
Exchange Group's daily ex-rights list.

- JPX is asked only while a Japanese share (ISIN JP) is held directly.
- The list's index page links one `.xls` workbook per business day, for
  the last five days. A run reads the page, then each file that no
  earlier run fetched. So a run makes one request for the page and at
  most five for files. A dry run reads the page too.
- A file lists every TSE stock, ETF and REIT whose record day falls in
  the next two weeks. Each row whose remarks name a dividend or a
  distribution is kept, held or not, under `jpx:<code>`. It states the
  record day and the ex day.
- The list states no pay day and no amount.
- A file leaves the page after five business days, and the list covers
  coming days only. A run at least once a week misses no file.
- Gold joins a row to a share by the share's TSE code. A
  five-character code whose last character is 0, the check digit a list
  may add, reads as its first four.
- The client asks JPX at most once every five seconds.

## Pace

Every request goes through one small client:

- https only;
- one request a second per host; under a source's stated limit, with a
  margin: eight a second for the SEC (limit ten), 24 a minute for
  OpenFIGI (25), 50 a minute for GLEIF (60), one every five seconds for
  JPX;
- a User-Agent that names the tool, with the `contact` for the SEC's
  hosts only;
- a redirect counts as a request to the host it leads to, with that
  host's pace and User-Agent;
- GET; a read-only POST for OpenFIGI's mapping and Amundi's product
  API, which have no GET form;
- for `finra`, a POST of the client credential to FINRA's token
  endpoint, which answers a token for the run;
- for `finra`, a read-only POST of the daily list's filter, which has
  no GET form, with that token;
- no cookies;
- a source that refuses a request for its rate is not asked again in
  the run.

## Storage

Each `download` writes one UTC-timestamped run dir under
`$XDG_DATA_HOME/wealthdb/refdata/`:

```
<run>/run.json                                  the manifest: every request and its outcome
<run>/funds/<provider>/<fund>/<YYYY-MM-DD | current>/   the provider's raw files
<run>/securities/<provider>/<key>/
<run>/bulk/<provider>/<ref>/                    a bulk request's answer
```

A folder is named after the fund's reference or the security's key,
`isin_XX…` as in the inbox. One failed request does not fail the run.
The manifest follows the
[shared status lifecycle](../README.md#debug-artifacts-run-status-and-pruning-bronze),
so `load` never reads a crashed run. A provider's text files (JSON,
HTML, CSV and XML) are stored zstd-compressed, as `<name>.zst`. A
workbook, a PDF, `meta.json` and the inbox's copies stay as they came.
A filing's XBRL archive keeps only the documents it reads, compressed as
`<accession>-xbrl.zip.zst` ([sec-edgar](#sec-edgar)).

The silver DB is `refdata.db`, beside the run dirs. It keeps what the
providers state, labels in their own words: each fund's compositions
and their lines, its attributes, counterparties and rate sensitivities,
the figures it states for itself, each security's identifiers and
facts, each company's figures by period, and the distributions of each
fund and security (`dividend_events`). A fund and day served again
replaces what silver held for them. An index file dated on another day
than its fund's holdings replaces only the index of that day. A
provider's figure for a fund and day replaces that provider's same
figure. Distributions replace and drop
rows as the notes of [the dividend calendar](#the-dividend-calendar) say.
[adapters/refdata.md](../../wealthdb/docs/adapters/refdata.md)
describes the tables and how gold reads them.
