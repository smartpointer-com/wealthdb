# web — Metabase BI server (optional)

The dashboards: charts and tables of the data in wealthdb, in a web
browser. They run in [Metabase](https://www.metabase.com/), an
open-source dashboard program, on the same computer as wealthdb. They
are optional.

There are eleven dashboards:

| Dashboard | What it shows |
| --- | --- |
| Wealth Overview | net worth and its asset classes over time, and key figures from the other dashboards |
| Allocation | where the value sits on a chosen day, by asset class, currency, tax wrapper, position and issuer |
| Returns | time-weighted and money-weighted returns, by period and by source |
| Gains | realized and unrealized gains, by month, source, class and position |
| Spending | where the money goes, by month, category, merchant and account, and each portfolio's fees |
| Income | every income line received, wages included, and the income expected |
| Cash Flow | where the cash came from and went, and why net worth moved |
| Exposure | what is really owned, with every fund looked through to what it holds |
| Yield | what the holdings earn, and how their value moves with interest rates |
| Data Freshness | how long ago each source was last read |
| Private Markets | what each private holding took, gave back and is valued at, on a chosen day |

A time-weighted return measures the investments alone: money put in or
taken out does not change it. A money-weighted return measures the
money itself, so the timing of each deposit and withdrawal counts.

Every dashboard but Gains has a privacy twin, for a screen that others
see. The twin shows shares (%) instead of amounts. Where the figures
are ratios already, as in Returns and the Private Markets table, it
hides the money columns instead.

The dashboards only read the data. They answer on this computer only.
From another computer, they are reached through an SSH tunnel, and
always through Metabase's own login.

Where the engine runs in a container, Metabase runs in one too, so
neither Java nor Metabase needs to be installed. Where the engine is a
program on the computer, Metabase is a Java program beside it
([NATIVE.md](../wealthdb/docs/NATIVE.md)).

The dashboards are part of the **wealthdb** suite: see [the
architecture overview](../DESIGN.md). The main command runs them, and
`wealthdb web help` says what each of its commands does:

```sh
wealthdb web start | stop | status | restart | refresh | logs | serve
```

## Enable it

Turn the dashboards on in the setup:

```sh
wealthdb config dashboards
```

This writes the `web` block of `wealthdb.cfg`, the only setting the
dashboards need: `"web": { "enabled": true, "port": 3000 }`. `port` is
the port they answer on, 3000 by default.

The dashboards open in the config's `default_currency` when it is USD,
CHF, EUR or GBP. Otherwise they open in USD. The Currency picker on
each dashboard switches between the four.

The data may hold amounts in a currency that has no exchange rate to
the config's currency. The dashboards then show nothing of those
amounts. `wealthdb web start` and `wealthdb web refresh` say so in one
line. It names the currencies, and the command that adds a source of
exchange rates
([DESIGN.md §10.6](../wealthdb/docs/DESIGN.md#106-currency-conversion-with-historic-fx-rates)).

The settings for running the server are environment variables, not
config. They set the image, the container's name, the data folder,
whether it listens on IPv4, IPv6 or both, and the admin login.
`wealthdb web help` lists them.

A config that is not the default file is a setup of its own
([DESIGN.md §4.2](../wealthdb/docs/DESIGN.md#a-setup-of-its-own)):

- Its server is named `wealthdb-metabase-<name>`. `<name>` comes from
  the config's folder.
- Its files are in `web/` in that folder. The generated admin password
  is one of them.
- Its env file is `wealthdb-web-<name>.env` in the secrets folder.
- `WEALTHDB_WEB_CONTAINER`, `WEALTHDB_WEB_DATA_DIR` and
  `WEALTHDB_WEB_ENV_FILE` still win over each of these.

A start never takes over a server of that name that belongs to another
setup. It refuses, says so, and removes nothing.

## Quick start

```sh
# 1. Build the dashboards' image. Where the engine is a program on this
#    computer, this downloads Metabase instead.
wealthdb web build         # or: make build-web

# 2. Turn the dashboards on (see above), then start them. This copies
#    the database, runs Metabase and sets it up: it creates the admin
#    account, adds the database, and adds the report models (tables
#    that match the command line's reports) and the dashboards.
#    Metabase's first-run questions never show.
wealthdb web start
#    -> prints the admin login. The password comes from
#       WEALTHDB_WEB_ADMIN_PASSWORD, or is generated once and saved to
#       $XDG_DATA_HOME/wealthdb/web/admin-password.txt (chmod 600).

# 3. From a laptop, forward the port over SSH and open it. 127.0.0.1 is
#    the IPv4 loopback, a computer's address for itself:
ssh -L 3000:127.0.0.1:3000 <this-host>
open http://127.0.0.1:3000/        # log in as admin@wealthdb.local

# 4. The dashboards are in the "wealthdb (pre-defined)" collection. The
#    database named "gold", wealthdb's main database, is there for your
#    own questions. After each data load, refresh the copy. Refresh
#    ends with the same login line:
wealthdb load -a && wealthdb web refresh
```

On the computer that runs wealthdb, skip the SSH step and open
`http://127.0.0.1:3000/` directly.

`wealthdb refresh` loads the data and refreshes the copy by itself. At
a terminal, once something loaded, it also starts the dashboards when
they are on and have never run (`wealthdb web start --if-new`).
Dashboards that were stopped stay stopped, and refresh prints the
command that starts them.

After an upgrade or a rebuild, a running server keeps the old Metabase
until it starts again. `wealthdb web status` says so, and the next
`wealthdb web refresh` starts it anew. A server that a system service
or a terminal runs is named, and left to it.

## Why a snapshot

Metabase never reads the live database. It reads a read-only copy, the
snapshot. The database (DuckDB) allows one writer or many readers,
never both at once, and Metabase keeps its reader open all the time.
On the live file, it would make every `wealthdb load` fail at its
start. A load does not wait for its turn.

`wealthdb web start` makes the copy. `wealthdb web refresh` makes a new
one when the data changed. So a load never meets the dashboards, and
the dashboards show the data as of the last refresh.
[DESIGN.md §2](DESIGN.md#2-read-only-snapshot-not-the-live-gold-file)
says how the copy works.

## Security

- It answers on this computer only: `127.0.0.1:PORT`, and as a
  container also `[::1]:PORT`. It never listens on an address that
  other computers reach.
  From another computer, reach it through an SSH port forward.
- The login is Metabase's own. `wealthdb web start` creates the admin
  account at the first start. So Metabase's first-run setup, which asks
  for no login, is never open to anyone. Set
  `WEALTHDB_WEB_ADMIN_PASSWORD` (for example in
  `~/.secrets/wealthdb-web.env`), or use the generated password in
  `admin-password.txt` (chmod 600). It can be changed in Metabase at
  any time.
- Metabase opens the snapshot **read-only**. A container also sees the
  snapshot read-only.

## Layout

The dashboards keep their files here:

```
$XDG_DATA_HOME/wealthdb/web/
├── metabase/                  # Metabase's own H2 database (dashboards, users)
├── snapshot/wealthdb.db       # the read-only copy of the database that Metabase reads
├── snapshot/wealthdb-<n>.db   # the same file, under the name Metabase reads it by
├── spill/                     # disk space for queries that outgrow their memory limit
├── source-colors.json         # each source's chart color, kept across refreshes
├── admin-password.txt         # generated admin password (chmod 600), unless set via env
├── plugins/                   # the folder Metabase loads its drivers from (native server)
├── web.pid                    # the server's process (native server)
├── web.how                    # what runs it: its agent, start, a service or a terminal (native server)
├── serving                    # the pins of the Metabase and driver it runs (native server)
└── web.log                    # its log, where launchd does not keep it (native server)
```

[DESIGN.md](DESIGN.md#layout) lists the source files in this folder.

## Privacy

The repository is meant to be published. The files above live under
`$XDG_DATA_HOME`, outside the repository, and several hold private
data:

- Metabase's own H2 database can hold the SQL of saved questions. It
  holds no raw data from a source.
- The snapshot is a copy of wealthdb's main database.
- `admin-password.txt` holds the admin password.

None of them is ever committed. Real queries and dashboards are never built
into the image. [AGENTS.md](AGENTS.md) has the rules.
