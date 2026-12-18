# ubs-psn

ubs-psn collects the daily files that UBS sends over PSN, its Private
Standard Network. It fetches them from UBS's SFTP server with an SSH
key, so there is no sign-in and no code to approve. `load` then reads
the files into ubs-psn's own database, which wealthdb reads.

The files hold:

- your holdings, and the securities trades that are still pending;
- the balances and movements of your cash accounts;
- trade confirmations, and the confirmations of corporate actions;
- exchange rates, and contracts such as forwards, options, money-market
  and over-the-counter contracts;
- the service charges and interest booked on your cash accounts;
- the monthly performance of each portfolio;
- the details of your accounts, your portfolios and the securities you
  hold.

UBS sends PSN files only from the day it activates your PSN agreement.
For the years before, [ubs-web](../ubs-web/) reads the e-banking
website.

ubs-psn is one of wealthdb's collectors. See [the architecture
overview](../../DESIGN.md) for how the parts of wealthdb fit together,
and [collectors/README.md](../README.md) for what every collector
shares. [DESIGN.md](DESIGN.md) says what ubs-psn's database holds and
how its scripts work.

## Prerequisites

- Python 3.11 or newer.
- An active UBS PSN agreement with the SFTP Pull channel selected. With
  that channel, UBS puts the files on its server and ubs-psn fetches
  them.
- An RSA SSH key pair of at least 2048 bits. Its public half goes to UBS
  by email, at `sh-psn@ubs.com`, and UBS activates it.

Make a key pair with:

```sh
ssh-keygen -t rsa -b 4096 -f ~/.secrets/ubs_psn_key -N ""
```

Then email `~/.secrets/ubs_psn_key.pub` to UBS, as the PSN SFTP
factsheet describes.

## Setup

1. Run `wealthdb config` and pick **UBS PSN (SFTP files)** among your
   banks.
2. In a checkout, build ubs-psn's Python environment once with
   `make build-ubs-psn`
   ([collectors/README.md](../README.md#build-scaffolding)).
3. Run `wealthdb refresh`. It asks for your SFTP login ID and saves it.
   It also checks that the key is in place.

Your SFTP login ID is kept in `~/.secrets/ubs-psn.env`, as
`UBS_PSN_CLIENT_ID`. `--client-id` on the command line overrides it.
The key is `ubs_psn_key`, in the same folder.

## Configuration

ubs-psn checks that it talks to UBS's real server. The server shows a
key, and `host_fingerprints.txt`, in the collector's folder, lists the
fingerprints of the keys it may show. A fingerprint is SHA-256 in
OpenSSH's base64 form. The `SHA256:` prefix and the padding are
optional. The file names where each
value comes from.

UBS may change its keys. If the fingerprint changes, confirm the new
value with UBS through another channel before you add it to the file.

## Usage

`wealthdb refresh` runs ubs-psn with everything else, and it needs no
one there. Each step is also a command of its own.

Check the key. This opens one SSH session and closes it again. It lists
nothing and takes no file off the server:

```sh
wealthdb collect ubs-psn login --check
```

Dry run. This connects, checks the server's key, signs in with yours,
and stops. It creates no run folder, lists nothing and fetches nothing:

```sh
wealthdb collect ubs-psn download --dry-run
```

Real download:

```sh
wealthdb collect ubs-psn download
```

All three read `UBS_PSN_CLIENT_ID` from `~/.secrets/ubs-psn.env`. Add
`--client-id CHxxxxxx` to use another login ID.

UBS keeps a dated copy of each delivery on its server for about two
months. `--recover` fetches those copies instead of the new files, for
example after a missed or broken delivery:

```sh
wealthdb collect ubs-psn download --recover                    # the whole ~2-month archive
wealthdb collect ubs-psn download --recover --lookback 4w      # only the last four weeks
```

After a missed delivery, recover the whole archive, without
`--lookback`. The details of accounts and portfolios keep one row per
change. A recovered delivery can lie between two deliveries that are
the same. It then counts as the latest state until the later delivery
is loaded again, and a full recovery brings that one too.

On a normal download, `--lookback` has nothing to narrow, so ubs-psn
logs it and ignores it. `--debug` is accepted and does nothing, since
every run already records `listing.json`.

Read new runs into the database:

```sh
wealthdb collect ubs-psn load                      # defaults under $XDG_DATA_HOME/wealthdb/ubs-psn
wealthdb collect ubs-psn load --force              # rebuild the database from every run; it replaces the old one only when it succeeds
```

`load` reads each run folder it has not read before.
`--relationship-id` names the banking relationship the runs belong to,
by its UBS Server ID. The default is `SFTPCH01`.

## Output

Each run saves its files in a new folder in ubs-psn's data folder,
normally `~/.local/share/wealthdb/ubs-psn/`. The folder is named by the
run's start time in UTC, such as `20260101T120000Z/`. It holds one zip
for each kind of file UBS sent, such as `Z40.zip`. UBS calls a kind of
file an order type. A recovery run saves one zip per archive copy,
named `<ORDERTYPE>_<YYYYMMDD>.zip`.

Each run folder also holds two records:

- `listing.json` lists what the server offered, folder by folder, before
  anything was fetched. It also records the server key that was
  accepted, and when the list was taken. Every run writes it before its
  first fetch.
- `run.json` records whether the run finished, the same way as for
  every collector
  ([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
  It also records `mode`, which is `"download"` or `"recover"`. And it
  records `failed`: the order types whose listing failed or that hold a
  file ubs-psn refused. A run that downloaded nothing ends with
  `{"status": "empty"}`. Its folder stays, so that its listing can be
  read. `prune` deletes it once nothing writes to it any more.

ubs-psn's database is `ubs-psn.db`, in the same data folder.
[DESIGN.md §7](DESIGN.md#7-bronze-layout-and-pruning) draws the whole
folder.

## A short or failed run

- A missing order type is normal: the agreement does not include it. So
  is an order type with nothing new. `listing.json` records both, and
  the run goes on.
- When a listing fails, or ubs-psn refuses a file, that data stays on
  the server. `run.json` names those order types under `failed`, and
  `download` exits with status 4.
- When UBS does not answer a request within five minutes, the run ends
  with status 1.
- A fetched file that is not a valid zip stops the run with an error.
  The file keeps its `.part` name, and nothing removes it.
- `load` skips a zip that does not read whole, with a warning, and loads
  the rest of the run. A run whose `run.json` says `in-progress` may
  still be filling. When it was written to in the last hour, it waits
  for a later load.

## Caveats

- **A new file can be fetched only once. The archive is the safety
  net.** UBS deletes a new file from its server once it is downloaded,
  so that fetch cannot be repeated. A dated copy stays on the server for
  about two months, and `--recover` can fetch it again any number of
  times. After that, the data cannot be fetched again. To test the
  connection, use `login --check` or `download --dry-run`.
- **ubs-psn asks for every order type UBS documents.** An agreement may
  not include each one. ubs-psn lists each, and records the missing ones
  in `listing.json` as `"absent"`.
- **No retry, resume or scheduler of its own.**

## Reclaiming disk

```sh
wealthdb collect ubs-psn prune --dry-run   # print the deletion plan, delete nothing
wealthdb collect ubs-psn prune             # delete it
```

`prune` follows the rules every collector shares
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)),
and does less here than elsewhere. It never deletes a run folder that
holds a fetched file. It deletes only the folders that hold none: those
of runs that crashed, and of runs that found nothing new. From a run
it keeps, it deletes only a `screenshots/` debug capture, which holds
nothing `load` reads.
[DESIGN.md §7](DESIGN.md#7-bronze-layout-and-pruning) gives the rule.
