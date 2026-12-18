# collectors

A **collector** fetches data from one source: a bank, a broker, a
pension fund, or a public source of rates and fund facts. It keeps what
it fetches on your computer, in two forms:

- the files it downloaded, exactly as the source sent them;
- a database of its own, which it fills from those files.

wealthdb then reads every collector's database into its main database,
the one the reports read. [../DESIGN.md](../DESIGN.md) describes the
whole path.

One command does all of it: `wealthdb refresh`. It runs every collector
your config names, sets up a new one with you, and loads the data
([Every collector at once](#every-collector-at-once-wealthdb-refresh)).

This page covers what all collectors share. Each collector's own README
covers its source: how it signs in, what it fetches, and its quirks. The
first part of this page is for running collectors.
[For developers](#for-developers) describes how a collector is built.

> [!WARNING]
> Collectors hold **fully privileged financial-account
> credentials**, and the browser-driven ones **impersonate a human
> user**. Before configuring any credential, read the security &
> liability disclaimer in the [repo README](../README.md) and in
> the README of each collector you intend to use. Use requires a
> prior independent security audit and is entirely at your own
> risk; SmartPointer AG accepts no liability.

## The collectors

The table names each collector, what it reads, how it signs in, and
where it runs. Each name links to the collector's README, which has its
setup.

| Collector | What it reads | How it signs in | Runs in |
| --- | --- | --- | --- |
| [`schwab-api`](schwab-api/) | Schwab, through the Schwab Trader API | Schwab app keys (OAuth). A browser sign-in renews access every 7 days. | Python, with the sign-in in a container |
| [`schwab-web`](schwab-web/) | Schwab's client website | A browser sign-in and a code (2FA) | a container, with Camoufox |
| [`ubs-psn`](ubs-psn/) | The UBS PSN feed | An SSH key for UBS's file server (SFTP) | Python |
| [`ubs-web`](ubs-web/) | UBS netbanking | A browser sign-in and a QR code to scan | a container |
| [`swissquote`](swissquote/) | Swissquote eBanking | A browser sign-in and a push to approve | a container |
| [`fidelity-web`](fidelity-web/) | Fidelity's website | A browser sign-in and a code (2FA) | a container, with Camoufox; Python for the steps that only read files |
| [`chase`](chase/) | Chase retail banking: checking and savings | A browser sign-in and a code (2FA) | a container, with Camoufox |
| [`firstcitizens`](firstcitizens/) | First Citizens retail banking: checking and savings | A browser sign-in and a code typed in the terminal. The computer then stays a trusted device. Then direct requests. | a container, with Camoufox for the sign-in |
| [`raiffeisen_at`](raiffeisen_at/) | Raiffeisen in Austria, Mein ELBA: checking and savings. Listings the bank supplies, put in `supplied/`, fill in the years further back. | A browser sign-in and a pushTAN, then direct requests | a container, with Camoufox for the sign-in |
| [`erstebank_at`](erstebank_at/) | Erste Bank und Sparkassen in Austria, George: checking and credit cards | A browser sign-in and a push, as part of the download. A download that finds a live session needs neither. Then direct requests. | a container, with Camoufox for the sign-in |
| [`amex`](amex/) | The American Express card portal: credit and charge cards | A browser sign-in, as part of each download. A one-time passcode only when the portal asks for one: a computer it trusts needs none. Then direct requests. | a container, with Camoufox for the sign-in |
| [`trumpaccount`](trumpaccount/) | Trump accounts at trumpaccount.com: 530A accounts for minors | A browser sign-in and an SMS code, as part of the download. A download that finds a live session needs neither. Then direct requests. | a container, with Camoufox for the sign-in |
| [`relevate`](relevate/) | Relevate / Pensexpert (Pillar 2) | Direct requests and an SMS code (mTAN) | a container |
| [`viac`](viac/) | VIAC (Pillar 3a) | Direct requests and an SMS code (mTAN) | a container |
| [`cointracking`](cointracking/) | CoinTracking, a crypto aggregator | A browser sign-in and a code (2FA) | a container, with Camoufox |
| [`angellist`](angellist/) | The AngelList LP portal: SPVs (companies set up to hold one deal) and fund deals | A browser sign-in | a container, with Camoufox |
| [`carta`](carta/) | Carta: private holdings and cap tables | A browser sign-in | a container, with Camoufox |
| [`equityzen`](equityzen/) | EquityZen: pre-IPO shares, bought second-hand through SPVs | A browser sign-in | a container, with Camoufox |
| [`svb`](svb/) | SVB brokerage, deposit and mortgage statements of the past, which you add as files | None: it only loads | Python |
| [`manual`](manual/) | Private holdings with no portal, from CSV files you write | None: you enter them by hand | Python |
| [`ecb`](ecb/) | The ECB Data Portal: the euro reference rates, about thirty currencies, every business day | None: public data | Python |
| [`fred`](fred/) | FRED, the US Fed's H.10 and H.15 releases: past exchange rates and Treasury yields | An API key | Python |
| [`curves`](curves/) | The ECB and SNB data portals: the euro and franc government yield curves | None: public data | Python |
| [`refdata`](refdata/) | Public facts about funds and securities. What each fund holds and states about itself: issuers' holdings files and fund pages, SEC N-PORT and N-MFP filings, fund reports, a local inbox. What each security is, with each company's reported figures: SEC EDGAR, GLEIF, OpenFIGI. The distributions of each fund and share: issuers' fund pages, SEC EDGAR, SIX, JPX, FINRA. | Public data, except its `finra` provider, which is off by default: a FINRA API client id and secret (`finra.env`) | Python |
| [`plaid`](plaid/) | Banks, brokers and card issuers, through the Plaid aggregator | Plaid app keys, and one access token per linked institution. You sign in on Plaid's own page. | Python |
| [`practice`](practice/) | The practice bank: a stand-in bank with invented data, to try wealthdb without a real bank. It has a checking and an investment account. | Any username and password, and a one-time code shown in the terminal. It uses no network. | Python |

What the table's words mean:

- **A browser sign-in**: the collector opens the source's website in a
  browser of its own and reads it the way a person would. Camoufox,
  where the table names it, is a browser built on Firefox.
- **Part of the download**: there is no separate sign-in step. The
  download signs in when it needs to. A code or a push comes only when
  the source asks for one.
- **Direct requests**: the collector asks the source's web service (its
  REST API) for the data, instead of reading its pages. After a browser
  sign-in, these requests go through that browser. relevate and viac use
  no browser at all.
- **A code**, **a push**, **a pushTAN**, **an mTAN**: the second step of
  a sign-in (2FA or MFA), usually on your phone.
- **Runs in**: a container, or Python on the computer
  ([Two runtimes](#two-runtimes)).

One kind of source has no collector: `synthetic`. A generator writes its
database instead of a download.
[`demo/generate.py`](../demo/generate.py) writes the demo household in
it, and tests build their test data with it
([`synthetic.md`](../wealthdb/docs/adapters/synthetic.md)).

## Setting up a collector

Most collectors need a credential: a username and a password, an API
key, or a key file. Some also need a step at the provider before the
first sign-in. Each collector's README says what it needs.

Before a command that signs in, the collector checks that what it needs
is in place:

- At a terminal, it asks for each missing value and saves it in
  `~/.secrets/<name>.env`. Only your account can read that file. A
  password does not show as you type it. Ctrl+C before the last answer
  saves nothing.
- Where it cannot ask, it prints what to set up, step by step, and
  stops with exit status `78`. That happens, for example, without a
  terminal, when a key file is missing, or when the env file is one you
  wrote yourself. The check never changes such a file.
- When everything is in place, it prints nothing, and the command runs.

When a first sign-in at a terminal ends well, one line names the next
command, normally `wealthdb refresh`, which does the rest. The env file
is a bash script, so bash's quoting rules apply to it
([Conventions shared across collectors](#conventions-shared-across-collectors)).
[The setup declaration](#the-setup-declaration--setuptxt) has every rule
of the check.

## The lifecycle

Every collector works in the same four steps. `wealthdb refresh` runs
the first three for you, so you need none of them for a normal run.
Nothing runs `prune` but the command itself. Each step is also a command
of its own. Here they are for the practice bank:

```sh
wealthdb collect practice login      # sign in
wealthdb collect practice download   # fetch the last 90 days
wealthdb collect practice load       # read the new downloads into its database
wealthdb collect practice prune      # delete what no later step needs
```

| Step | What it does | Where the result goes |
| --- | --- | --- |
| `login` | Signs in, usually with a second step on your phone, such as a code or a push (MFA). Where `download` signs in by itself, `login` does nothing and says so. When a credential is missing, `login` asks for it at a terminal, or says what to set up ([Setting up a collector](#setting-up-a-collector)). | a saved session in `~/.secrets/` |
| `download` | Fetches the raw files (JSON, CSV, XLS, PDF, zip), exactly as the source returns them. | a new folder for the run, `$XDG_DATA_HOME/wealthdb/<source>/<UTC-ts>/` |
| `load` | Reads the downloads into the collector's own database, a SQLite file shaped like the source's data. A download that is loaded already is skipped, so a second `load` changes nothing. | `$XDG_DATA_HOME/wealthdb/<source>/<source>.db` |
| `prune` | Frees disk. It deletes the debug files of complete downloads, every download that did not complete, and old entries of the debug cache on the computer. It never deletes a file that `load` reads ([Debug artifacts, run status, and pruning bronze](#debug-artifacts-run-status-and-pruning-bronze)). | disk space |

A download is never changed once it is written. The collector's database
is what wealthdb reads, one database per source. `login --check` tells
whether the saved session still works, and sends no code or push.
`$XDG_DATA_HOME` is `~/.local/share` unless it is set. `wealthdb collect
list` names every
collector, and `wealthdb collect <name> --help` prints a collector's own
flags.

### Every collector at once: `wealthdb refresh`

`wealthdb refresh` signs in, downloads and loads every collector whose
data the config reads. Then it runs `wealthdb load -a`, which loads the new
data of every source into the main database, and refreshes the
dashboards. A source with no data yet is collected for the first time,
so this is the one command a person has to know:

```sh
wealthdb refresh                # every collector; sign-ins first, then the rest
wealthdb refresh --unattended   # nothing waits for a person, for a nightly job
wealthdb refresh plaid fred     # some collectors only
```

`wealthdb refresh -h` prints the flags.

It takes the collectors in the order of the config. Before a download,
it may check a collector: it asks `login --check` whether the saved
sign-in still works. How each collector signs in decides whether it is
checked and what happens to it. Each collector states that in its
[declaration](#the-declaration--collectorpy):

- A collector with no download (svb, manual) is only loaded.
- A collector whose download signs in on a trusted device (amex,
  firstcitizens, fidelity-web) is never checked. At a terminal, it runs
  with the person, like the next kind. Without a terminal, it runs with
  the rest. While the trust holds, it fires no challenge (a code or a
  push to approve). A lapsed trust ends its download at once.
- A collector whose download signs in any other way needs a person
  every time. It is never checked.
- A public source (ecb, curves) takes no key and no sign-in, so it is
  never checked. Its download says whether it answers.
- Every other collector is asked `login --check`, which signs in nowhere
  for these. A `0` means ready to download. A `1` or `6` means its
  sign-in needs a person. A `3`, or no answer within three minutes, is
  no verdict. Any other status means the check failed.
- A collector of several logins, such as Plaid, is checked per login.
  Its healthy logins are downloaded. A login that needs renewing is
  named with its `link --item` command.
- A source with no data yet takes the [first run](#a-first-run) below.

At a terminal, the collectors that need a person run first, one at a
time. Each is announced (Enter to go on, `s` to skip). It runs its
sign-in (`login`, or Plaid's `link`), then its download, and every
challenge is answered at the terminal. Without a terminal, with
`--unattended` or with `--dry-run`, such a collector is skipped. The
summary names it with `wealthdb refresh <name>`, to run at a terminal.
A dry run also leaves out the collectors on a trusted device, since
their dry run signs in. A collector whose check gives no verdict, or
that is not set up, is skipped and named too.

After the sign-ins, the rest needs no one. Their downloads get no
terminal, so nothing can ask for a code. Then come every collector's
load and `wealthdb load -a`. A collector whose download was skipped or
failed is loaded too: a load signs in nowhere, and a run downloaded by
hand does not wait for the next sign-in. Only a collector that is not
set up is not loaded.

These steps follow, in order:

- The collectors whose download reads the main database download and
  load. refdata does: it asks the main database which funds and
  securities to look up. Then `wealthdb load -a` runs again.
- `wealthdb collect dedup` saves disk. The identical files of each
  collector that downloaded and loaded share one copy.
- The dashboards refresh, when they are on and something loaded.
- Last, outside a dry run, an MCP server that still runs an older
  engine, after an upgrade or a build, is restarted
  (`wealthdb mcp restart --if-outdated`).

One collector's failure stops none of the others, and the summary says
what happened to each.

A last list names each collector whose sign-in needs a person again,
with the command to run at a terminal:

- a session whose check said it lapsed, with no one there;
- a download that exits `6`: it found no session or a dead one, or a
  trusted device whose trust has lapsed;
- a Plaid login that needs renewing.

So `wealthdb refresh --unattended` never waits for a person and fires
no challenge that needs one. It signs in only on a trusted device.

#### A first run

A source has no data yet while its own database file does not exist.
At a terminal, a list names each such source and what it needs of a
person. The same list, of what is left, closes the run. It names the
one command that goes on: `wealthdb refresh`.

- A source that needs a person runs first. The setup check asks for a
  missing key or password, then the sign-in runs. Enter at a first
  question leaves the source for the next run.
- It runs any further setup commands the collector names (its
  [`then` lines](#the-setup-declaration--setuptxt)), then its download.
  Its data is loaded at once. A Plaid login runs `setup --item NAME`,
  which does all of it.
- The download asks for the whole history, as far back as the source
  serves it (`--lookback all`). `--lookback` on the command line names
  another window. From then on, each download reads its default window,
  the last 90 days. `wealthdb refresh <name> --lookback all` asks for
  the whole history again.
- A download that was stopped leaves the source without data, so the
  next run asks for the whole history again. So does one that failed
  before its run was complete. One that came back short is loaded, and
  the summary names the command that asks for all of it once more.
- A source whose first download is long declares how long it can take
  (`first_run_minutes`). Its prompt says so, and it signs in after the
  other new sources.
- A public source (ecb, curves) needs no one. Nor does refdata, whose
  one key is optional.
- A source whose files a person brings (svb, manual) says which folder
  they go in, and makes it. It is loaded once they are there.
- The main database is made before the first load into it. The accounts
  show after each new bank when another sign-in follows, and at the end.
- A sign-in and the download of a bank show their log. Each step that
  needs no one prints one line: the loads, a public source's download,
  dedup and the dashboards' refresh. Its warnings show too, and all it
  said when it fails. A run in which every source has data shows the log
  of every step.
- Once something loaded, the dashboards and the MCP server start when
  they are on and never ran. The MCP server starts this way only with
  token authentication. A server that was stopped stays stopped, and a
  line names the command that starts it. `--start web` and `--start mcp`
  start that server in any case.

With `--unattended`, only a public source and one that is signed in
already get a first run. Any other is skipped and named. The main
database is not made: a missing one fails the load, as it may be in a
folder that is not mounted.

#### Exit status

- `0`: everything asked ran. A collector skipped at its prompt does not
  change this, nor does one with data that runs only at a terminal;
- `1`: a step failed;
- `2`: a usage error;
- `4`: a check gave no verdict, a source waits for a person (a key, a
  sign-in or its files), or a download came back short;
- `130`: stopped with Ctrl-C. The summary still prints.

## A collector's exit status

A `download` and a `login --check` end with one of these statuses.
`wealthdb refresh` reads them to decide what comes next.

- `0`: done. For `login --check`: the credential or the session is
  alive, or there is nothing to sign in to.
- `1`: failed. For `login --check`: the session is dead. The source
  shows its sign-in, or refuses the credential.
- `2`: a usage error, such as a flag the command does not take.
- `3`: no verdict. The check, or a download, could not tell whether the
  session is alive: no network, an outage, or a browser that did not
  start.
- `4`: the download came back short. An account is missing, or has
  fewer rows than the source states. Or a listing, a document, a series,
  a balance or an account's details that it asked for did not come.
- `5`: fred, curves and ecb only. The download fetched nothing usable.
- `6`: a person has to sign in first. There is no session, or a dead
  one, or a trusted device whose trust has lapsed.
  `wealthdb refresh <name>` at a terminal runs the sign-in with you.
- `78`: the setup check stopped the command before it ran. Something
  it needs is not set up yet
  ([Setting up a collector](#setting-up-a-collector)).

A full `login`, the one that signs in, may give codes of its own.

## Conventions shared across collectors

Every collector keeps its credentials, its sessions and its data in the
same places. [INSTALL.md](../INSTALL.md#your-files) says how to move
them.

**Credentials** live in `~/.secrets/<source>.env` (chmod `0600`,
never committed). The file is a bash script. The wrappers and the
collectors both read it through bash, so bash's quoting rules apply:

- Single quotes keep every character as written. Use them around a
  password.
- A single quote inside a value is written `'\''`.
- Inside double quotes, `$`, backticks and `\` are special.
- An unquoted space ends the value, and an unquoted ` #` starts a
  comment.

Credentials reach a collector only through environment variables, never
a `--password` flag. Each collector's README names its variables. The
full authentication policy is in the repo-root [AGENTS.md](../AGENTS.md)
§3.

**Session state** (cookie jars, token bundles, browser profiles) also
lives under `~/.secrets/` (`<source>-state.json`, `<source>-token.json`,
or `<source>-profile/`), chmod `0600`. A browser profile keeps only
what a session needs: cookies, keys, certificates and settings. Firefox
keeps one cache that no setting turns off, `startupCache/`. wealthdb
moves it out of the profile, into a folder for that profile under
`${XDG_CACHE_HOME:-~/.cache}/wealthdb/startupcache`
(`WEALTHDB_STARTUPCACHE_DIR` names another). So no cached bytes sit
next to the session cookie.

**Data layout** is the same for every collector. Each source has one
folder:

```
$XDG_DATA_HOME/wealthdb/<source>/
├── 20260101T120000Z/      one download per run, named for its UTC time (bronze)
│   └── …                  the raw files
└── <source>.db            the collector's own database, SQLite (silver)
```

**Caches.** A load keeps its caches in
`${XDG_CACHE_HOME:-~/.cache}/wealthdb/<source>`. The folder holds text
read from statements and the rows parsed from them, so only its owner
can open it (mode `0700`). Everything in it can be made again: deleting
it costs one slower load.

## The container engine of an installed copy

A person who installed wealthdb with Homebrew may have no Docker. So
an installed copy on a Mac runs its containers in an engine of its
own: a Colima profile named `wealthdb`, a small virtual machine with
2 CPUs, 4 GB of memory and a disk of up to 60 GB. It holds the
collectors' images and nothing else.
[`shared/wrappers/engine-lib.sh`](../shared/wrappers/engine-lib.sh)
does this. It runs the images the copy's `images.lock` pins. A copy
with no lock runs the images of its checkout, in the Docker that
answers.

- **It starts by itself.** Before a verb that needs a container, the
  wrapper starts the engine when it does not run, and says so in one
  line. The first start takes about a minute, a later one seconds.
- **It leaves other Docker work alone.** The wrapper's Docker calls go
  to the engine's own socket. The active Docker context and the ssh
  config stay as they are. `wealthdb collect status` says whether it
  runs and which images it holds; `docker --context colima-wealthdb ps`
  shows its containers.
- **It stops by itself.** A timer inside the machine powers it off
  when no container has run, and no verb has begun, for 10 minutes.
- **It sees only the home folder.** A verb that mounts a folder
  outside it stops with status 2 before anything starts. The message
  names each such folder: the secrets, the data, the caches, the debug
  folder or the folder of a `--silver-db`. Move them under the home
  folder, or set the engine to `existing` (below).
- **It installs what it needs after asking.** When Colima or Docker is
  missing, the wrapper shows the command (`brew install colima
  docker`), asks, and runs it. Without a terminal it names the command
  and stops. `WEALTHDB_SETUP_ASK` decides as for the setup check: `1`
  asks without a terminal, `0` never.
- **It can be removed.** `colima delete --profile wealthdb` removes
  the engine and the images it fetched. No data lives in it, and the
  next run makes it anew.

The `containers` block of `wealthdb.cfg` changes this:

```json
"containers": { "engine": "existing", "idle_minutes": 30 }
```

- `engine` is `own`, the default, or `existing`. With `existing` the
  wrapper uses the Docker that answers, and starts and stops nothing.
- `idle_minutes` is the time the own engine stays up with nothing to
  run. `0` never stops it. A change takes effect at the engine's next
  start.
- `WEALTHDB_CONTAINER_ENGINE` and `WEALTHDB_ENGINE_IDLE_MINUTES` set
  either for one run, ahead of the config. `WEALTHDB_ENGINE_PROFILE`
  names another Colima profile than `wealthdb`.
- A config that is not written or not finished yet leaves the
  defaults. So does a config the engine refuses: the wrapper then says
  so in one line, names `wealthdb config validate`, and goes on.

A checkout uses the Docker that answers, since `make` builds its
images there. So does an installed copy on Linux, where Docker needs
no virtual machine.

## For developers

The rest of this page is the contract every collector follows, for
someone who writes or changes one. It uses the names of
[../DESIGN.md](../DESIGN.md) for the three stages of the data:

- **bronze**: the raw downloads, exactly as the source returned them.
  Nothing changes them once they are written.
- **silver**: the collector's own database, parsed from bronze and
  queryable, one per source. It is the input contract to gold.
- **gold**: the main database. The gold engine under
  [`../wealthdb/`](../wealthdb/) reads every collector's silver and
  merges them into one canonical store.

Each collector owns the bronze and silver layers of its source. Agent
ground rules shared by every collector are in the repo-root
[AGENTS.md](../AGENTS.md); each subdirectory's `AGENTS.md` adds only
source-specific rules.

### Two runtimes

A collector runs either in a container or in Python on the computer.
Whether it ships a Dockerfile decides which (the
[Runs in column](#the-collectors) above names each one's):

| Runtime | Marker | Invocation |
| --- | --- | --- |
| **Host venv** | a `requirements.txt`, no Dockerfile — no browser and no container | A wrapper runs the collector's `.py` under its `.venv`. |
| **Docker** | a Dockerfile + `entrypoint.sh`. The browser-based scrapers run headed inside the container | The wrapper drives `docker run`: `wealthdb collect <name> {build,login,download,load}`. `prune` runs on the host. |

Two collectors are **hybrid**, and a `.host-venv` marker tells the
Makefile to build both halves and to test on the host venv.
`schwab-api`'s weekly OAuth `login` runs in a Camoufox/VNC container
(Schwab's 7-day refresh token needs an interactive browser grant) while
`download`/`load` run on the host venv. `fidelity-web` splits the same
way for a different reason: its session lives only as long as the
browser, so the container is where a run happens and `vnc-login` seeds
the profile dir, while the file-only verbs run on the host.

An installed copy (a Homebrew or Debian install) has no `.venv`. A
host-venv collector that needs only the standard library runs on the
computer's Python. One that needs packages makes an environment of its
own at its first run, from the wheels its `requirements.lock` pins
([NATIVE.md](../wealthdb/docs/NATIVE.md#installing-a-copy)).

### Mounts, caches and sessions

This section adds what a collector's code needs to know about the
folders and sessions of
[Conventions shared across collectors](#conventions-shared-across-collectors).

**Docker mounts.** For a collector that runs in a container, the wrapper
mounts these folders of the computer into it:

- `~/.secrets` at `/secrets`, so the credentials are at
  `/secrets/<source>.env`;
- `$XDG_DATA_HOME/wealthdb/<source>` at `/data`, which holds the
  downloads and the collector's database (bronze and silver);
- the browser's startup cache folder at `/cache/startupcache`.

**Caches.** A load keeps its caches in
`${XDG_CACHE_HOME:-~/.cache}/wealthdb/<source>`, on the host as in the
container:

- the wrapper mounts that dir at `/cache/collector` and points
  `WEALTHDB_CACHE_DIR` at it;
- a load that runs on the host finds the same dir through
  `collectorkit.extract.cache_root`;
- `WEALTHDB_CACHE_DIR` names one collector's cache root, never a dir
  that several collectors share: a load sweeps the entries it does not
  use.

**Session discipline:** `login --check` tests the saved session without
sending a new code or push (MFA). Where a session is kept between runs,
`download --dry-run` walks the source with it but exports nothing. The
one-shot collectors keep no session between runs, so their `download`
signs in itself: schwab-web, chase, raiffeisen_at, amex, fidelity-web
and firstcitizens. There a dry run signs in too. erstebank_at reuses a
live session. Once it has lapsed, its `download` signs in, dry run
included. trumpaccount reuses a live session too, and its dry run never
signs in. practice reaches no bank at all, so each of its verbs runs
without asking. Which dry runs an agent may start without asking is set
by root [AGENTS.md](../AGENTS.md) §2 and each collector's own
`AGENTS.md`; amex is the case that matters (see
[the exceptions](#collector-cli-conventions)).

### Gold consumes silver — not the other way round

Silver is what gold reads, its contract with a collector. A collector
never knows or decides what gold does with it. The gold-side mapping (how a
source's silver columns become canonical `account_kind` /
`tax_wrapper` / `management_style`, instrument joins, sign
conventions) is owned by the per-source adapter in
[`../wealthdb/internal/silver/<source>/`](../wealthdb/internal/silver/)
and documented under
[`../wealthdb/docs/adapters/`](../wealthdb/docs/adapters/) where a
design doc exists. A collector's docs describe its **silver
columns** (what they contain, where scraped from); they point to
the adapter for the gold interpretation rather than restating it.

### Anatomy of a collector

A collector lives in `collectors/<name>/`. The one file it must have is
an **executable `collectors/<name>/<name>`**, the wrapper that
`wealthdb collect` runs. Everything else (Python scripts, migrations,
Dockerfile, tests) is convention. The closest existing
collector is usually the best starting point — pick it via the
archetype tables in
[../NEW-COLLECTOR-PROMPT.md](../NEW-COLLECTOR-PROMPT.md), which also
carries the build playbook and the kickoff-prompt template for
building a collector with a coding agent.

Each collector is identified by a kebab-case `<name>` (e.g. `acme-bank`)
and an upper-snake `ENV_PREFIX` (e.g. `ACME_BANK`); both thread through
the wrapper, the env file, and the image name.

```
collectors/<name>/
├── <name>                 the wrapper — what wealthdb collect dispatches to (executable)
├── setup.txt              what the first run needs: credentials, steps, commands, files
├── collector.py           the declaration: SPEC, a collectorkit.spec.Collector
├── login.py               mints/refreshes the session  (may be a no-op or absent)
├── download.py            fetches bronze
├── load.py                parses bronze → silver
├── migrations/            0001_initial.sql, 0002_*.sql … (silver schema)
├── requirements.txt       Python deps (host venv) OR pip layer (Docker)
├── requirements.lock      host venv and hybrid: the wheels an installed copy fetches
├── Dockerfile             Docker collectors only
├── entrypoint.sh          Docker collectors only — maps subcommand → script
├── tests/                 pytest / unittest (bronze→silver at minimum)
├── README.md              what this source fetches, and how to set it up and run it
├── DESIGN.md              how it works inside: its silver columns, reverse-engineering notes
└── AGENTS.md              source-specific agent rules (allowed UI surface, etc.)
```

#### The declaration — `collector.py`

Each collector declares itself once, as `SPEC` in its `collector.py`.
`SPEC` is a `collectorkit.spec.Collector`. It names:

- the collector's name and env prefix, as its wrapper sets them;
- what a download signs in with, and whether it may run with no person
  present (`unattended`);
- whether a download signs in on a trusted device (`trusted_device`):
  with the trust it fires no challenge, and with no terminal a lapsed
  trust ends it with exit `6`;
- whether a download honors `--lookback` or always fetches the whole
  history, and the shortest window it fetches (`min_lookback_days`)
  when its source publishes days late;
- whether a download reads gold (`reads_gold`), so that it runs after
  the gold merge;
- the debug subdirs and globs that `prune` reclaims from a complete run.

The file imports only the standard library and collectorkit, so a tool
reads it without the collector's own dependencies. This prints one JSON
object per collector, as `wealthdb refresh` reads them. It also holds
the commands of a first run (`first_run`) and the files a person brings
(`files`), from [`setup.txt`](#the-setup-declaration--setuptxt):

```sh
wealthdb collect describe fred amex
```

The collectorkit suite checks each declaration against its wrapper's
`NAME` and `ENV_PREFIX` and against its download's window. It also
checks that the default paths in its scripts are the ones `spec.paths()`
derives from the name. A collector without a `collector.py` fails that
suite.

#### The wrapper — the `wealthdb collect` contract

`wealthdb collect <name> <verb> [flags]` finds the repo and runs
`collectors/<name>/<name> <verb> [flags]` with the arguments unchanged.
A source appears in `wealthdb collect list` when
`collectors/<name>/<name>` is executable.
`wealthdb-collect` is the same command for the default config.
The wrapper therefore:

- accepts the verbs **`login`**, **`download`**, **`load`**, **`prune`**
  (plus `help`; a Docker wrapper and schwab-api also take `build`, and
  the Docker wrappers other than schwab-api `sh`). `login` may be a
  no-op ([`ubs-psn`](ubs-psn/), key-based) or fold into `download`
  (one-shot scrapers), but the verb is still accepted so an
  orchestrator's `login → download → load` never trips.
  `prune` runs host-side (a file walk needs no container), so it can
  reclaim disk while a `download` is mid-flight.
- honors the **uniform directory-override flags**: `--secrets-dir`
  and `--data-dir` on every verb, and `--silver-db` on a verb that
  reads silver. Their precedence (highest first):

  | | flag | per-collector env | fleet env | default |
  | --- | --- | --- | --- | --- |
  | secrets | `--secrets-dir` | `${PREFIX}_SECRETS_DIR` | `WEALTHDB_SECRETS_DIR` | `~/.secrets` |
  | data (bronze) | `--data-dir` | `${PREFIX}_DATA_DIR` | `WEALTHDB_DATA_ROOT/<name>` | `$XDG_DATA_HOME/wealthdb/<name>` |
  | silver DB | `--silver-db` | `${PREFIX}_SILVER_DB` | — | `<data-dir>/<name>.db` |

  (`$XDG_DATA_HOME` defaults to `~/.local/share` per the XDG Base
  Directory spec, so the default data root is `~/.local/share/wealthdb`.)

  The two data columns on the right are the default config's. For a
  setup of its own, `wealthdb -c <file> collect <name> <verb>`, the
  default is `<name>` in the config's folder, and `WEALTHDB_DATA_ROOT`
  is not read
  ([DESIGN.md §4.2](../wealthdb/docs/DESIGN.md#a-setup-of-its-own)).

- forwards `--lookback` to every `download` — the one window flag, accepted
  everywhere; see the date contract under
  [Collector CLI conventions](#collector-cli-conventions). A full-history
  source accepts it for uniformity but warns it cannot narrow its fetch,
  rather than silently ignoring or rejecting it.

That precedence is not hand-written. It lives once, in
[`shared/wrappers/paths-lib.sh`](../shared/wrappers/paths-lib.sh), which
both wrapper libraries source. A wrapper sources the matching library
and sets a small config block.

A **Docker** wrapper sources
[`shared/wrappers/wrapper-lib.sh`](../shared/wrappers/wrapper-lib.sh)
and sets `NAME` and `ENV_VARS` (env vars forwarded into the container
with `-e`). `ENV_PREFIX` is `NAME` in upper snake case unless the
wrapper sets it. It may opt into these knobs:

- `HAS_DEBUG`: a `/debug` mount for `--screenshot-dir` and `--trace`.
- `HAS_SAFETY`: refuse to clobber a live container mid-MFA.
- `VNC_SUBCOMMANDS`: the verbs that get a forwarded VNC port.
- `HAS_ENV_FILE`: source the credentials env file on the host, so the
  `ENV_VARS` it sets are forwarded.
- `SILVER_SUBCOMMANDS`: the verbs that read `--silver-db`, in place of
  `load`.

A wrapper with a config file calls `wrapper_source_cfg` first. The
wrapper then calls `wrapper_init`, prints its help when
`wrapper_wants_help`, and ends with `wrapper_main "$@"`. A wrapper whose
`login` folds into `download` calls `wrapper_login_folds` before that.
A bare `login` then prints a notice and starts no container.
`wrapper_main` and `wrapper_login_folds` run the setup check first.
`wrapper_main` runs `build`, and runs `prune` on the host through
`wrapper_host_prune`; fidelity-web and schwab-api route `prune`
themselves. The library bind-mounts the dirs listed under
[Docker mounts and Caches](#mounts-caches-and-sessions), plus the
collector's code over `/app` (and `/silver` and `/debug` when
applicable), and runs as `--user $(id -u):$(id -g)`. A release's image
holds its code, so nothing is mounted over `/app` for
it.

The library runs an image built on this computer, or, in an installed
copy, the release's image (Release images, below). It checks the image
first, before any folder is made or a credential is asked for:

- In a checkout, a missing image stops the run and names
  `make build-<name>`, which builds the base images first.
- A Docker that does not answer stops the run with `Docker does not
  answer. Start it, then run this again. With Colima: colima start`
  and Docker's own first line. On Linux the message names
  `sudo systemctl start docker`, or the command that adds this account
  to the `docker` group. No such command is run.
- An installed copy on a Mac starts a container engine of its own
  first, for an image its `images.lock` pins ([The container engine of
  an installed copy](#the-container-engine-of-an-installed-copy)).
- An installed copy builds no image. It runs the image its
  `images.lock` names for the collector, pinned by digest. A missing
  one is fetched once, by that digest, after a line that says so; Docker
  shows the progress. A collector the lock does not name, and `build`,
  end with `this collector runs in a container, and an installed copy
  has no image for it yet. Run it from a checkout of wealthdb.`

Every run passes `--pull=never`, so no registry is asked for an image
of that name. The one fetch of an installed copy names a digest, so
only the image the release locked can come back.
`wealthdb collect <name> build` refuses when a `wealthdb/` base image
is not local, so no registry is asked for one either.

In a tree of the native engine, a verb that writes silver runs its
container with a lock on the database held
([NATIVE.md, "Collectors and the lock"](../wealthdb/docs/NATIVE.md#collectors-and-the-lock)).

A **host-venv** wrapper (for tools that need no browser) sets `NAME`,
sources [`shared/wrappers/host-lib.sh`](../shared/wrappers/host-lib.sh)
and calls these:

- `host_begin VERB... -- "$@"` prints the banner as help and rejects an
  unknown verb. It then sets `VERB`, resolves `SECRETS_DIR`,
  `DATA_DIR`, `SILVER_DB` and `FORWARD_ARGS`, and runs the setup check.
- `host_source_env_file [FILE]` sources `<secrets>/<name>.env`. Given
  FILE, it sources another source's `<secrets>/<FILE>.env`, overridden
  by `<FILE>_ENV_FILE` in upper snake case.
- `host_run SCRIPT [ARGS...]` execs the `.py` on the collector's `.venv`
  with ARGS, then `FORWARD_ARGS`.
- `host_login_probe SCRIPT [ARGS...]` is the probe in the `login` of a
  source with no session. `--check` runs SCRIPT. Otherwise it returns,
  and the wrapper prints its notice.

#### The setup declaration — `setup.txt`

Each collector states what its first sign-in needs in `setup.txt`,
beside its wrapper. It names the env file, each variable to put in it,
what to do at the provider first, how the sign-in runs, and the
commands of a first run after `login`. Before a verb that signs in, the
wrapper reads it and checks that the credentials are in place.

The file is plain text, one fact per line. A line is a keyword, one
space and a value. Blank lines and lines that start with `#` are
skipped. Bash 3.2 reads it with no other tool. It is data, never
sourced.

| Keyword | Value | Meaning |
| --- | --- | --- |
| `envfile` | `FILE.env [FALLBACK.env...]` | A file the sign-in reads from the secrets folder. The first name that exists is read. Several lines: several files. With none, `<name>.env`. |
| `var` | `NAME need kind shape label` | A variable. `need` is `required` or `optional`. `kind` is `secret` or `plain`: a secret does not show as it is typed when the check asks for it. `shape` is the placeholder of the template, with no space. `label` is the rest of the line. |
| `alias` | `NAME OTHER` | `OTHER` is accepted in place of `NAME`. |
| `flag` | `NAME --flag` | `--flag VALUE` on the command line gives `NAME`. |
| `keyfile` | `FILE label` | A file that must be in the secrets folder, such as an SSH key. |
| `session` | `PATH` | A stored session in the secrets folder. When it exists, a sign-in may need no credential, so the check never stops the verb. |
| `checks` | `VERB...` | The verbs the check runs before. |
| `skip` | `FLAG...` | Flags that turn the check off for that run. |
| `provider` | text | A step at the provider before the first sign-in. One line each. |
| `docs` | `SECTION` | The section of the collector's README.md with more. |
| `signin` | text | How the sign-in runs, in plain words. |
| `first` | text | The first step of a collector with nothing to sign in to. |
| `then` | verb and flags | A command of a first run between the start verb and the download, in order: the verb with its flags, such as `vnc-login --mode none`. `wealthdb refresh` runs it. Most collectors have none. |
| `files` | `PATH` | A file, or a folder with files in it, that a person puts in the data folder. A source with no download is loaded once every one is there. Several lines: several files. |

An example, for a collector that signs in with an email and a password:

```
var ACME_BANK_USERNAME required plain <email> The email you sign in with
var ACME_BANK_PASSWORD required secret <password> Your password
checks login
signin Acme Bank sends a code by SMS. Type it in the terminal.
```

The check ([`shared/wrappers/setup-lib.sh`](../shared/wrappers/setup-lib.sh))
runs before each verb of `checks`, in both wrapper families:

- It resolves the secrets folder and the env file as the wrapper does:
  `--secrets-dir`, `${PREFIX}_SECRETS_DIR`, `WEALTHDB_SECRETS_DIR`,
  `~/.secrets`. `${FILE}_ENV_FILE` (`VIAC_ENV_FILE` for `viac.env`)
  names the file where the wrapper reads it on the host: a host-venv
  wrapper, or a Docker wrapper with `HAS_ENV_FILE`.
- A variable is there when it is set and not empty in the environment
  or in an env file, under its name or an alias, or when its flag is
  given.
- A value that is still exactly its `shape`, the placeholder of the
  template, does not count. It stops the verb even for an optional
  variable, since the provider would receive it. The instructions list
  its line as one that still holds the placeholder. The value is
  compared where the file is sourced and never printed.
- It reads an env file the way root [AGENTS.md](../AGENTS.md) §3 sets:
  `bash -n`, then `source` in a subshell. Only the names of the
  variables leave the subshell. No value is ever printed.
- At a terminal, the check asks for the variables that are missing and
  saves them in the env file, which only its owner can read, in a
  secrets folder only its owner can open. A secret does not show as it
  is typed, and Enter skips an optional variable. The file is written
  after the last answer. So Ctrl+C before that saves nothing, and the
  check says so above the first question. Then the verb goes on. It
  asks only where every gap is a value to type (no key file missing,
  no placeholder), for a collector of one env file. That file
  must be in the secrets folder. It must also be either not there yet,
  with no fallback file there either, or one the setup wrote: its
  first line is `# Written by the wealthdb setup.` A file a person
  wrote is never changed, and a `${FILE}_ENV_FILE` that names a file
  elsewhere gets the instructions instead. `WEALTHDB_SETUP_ASK=1` asks
  without a terminal, `0` never.
- Otherwise a required variable or a key file that is missing, or a
  missing secrets folder of a Docker collector, prints the
  instructions and stops the verb with exit status **78**. No
  collector uses 78 for anything else. The instructions give the
  provider steps, the commands that make the folder (`chmod 700`) and
  the file (`chmod 600`), a template of the lines to add, how the
  sign-in runs, and `Then run: wealthdb collect <name> <verb>`.
- An env file that `bash -n` rejects is reported as not valid, with
  the fix and without its lines, and the verb stops with 78.
- An env file that is missing while every variable is optional prints
  a short note on what it would hold, and the verb goes on.
- A complete setup prints nothing before the verb runs.
- A `login` that ends well, or the `link` or `setup` of a collector
  that links one login at a time, closes with one line:
  `Next: wealthdb refresh`, which does the rest. While the config does
  not name the source yet, the line names `wealthdb config banks`, and
  `wealthdb config` where there is no config. A source that has data
  gets no line. It is printed for a person only, when stderr is a
  terminal, and a scheduled run's output stays as it is.
  `WEALTHDB_SETUP_NEXT=1` prints the line without a terminal.
  A help flag and a session probe (`--check`) do not get it.
- `WEALTHDB_SETUP_NEXT=0` says that the verb is one step of a run of
  several, as `wealthdb refresh` runs it. It then names no next command.
  Enter at the first question leaves the source for another time, with
  exit status 78.
- `WEALTHDB_SETUP_PROBE=1` has `login --check` answer 78 at once, with
  one line, when a credential is missing. In an installed copy, it
  answers so too for a collector whose container image is not there
  yet. `wealthdb refresh` sets it for a source with no data.
- On a terminal, that line and the setup's instructions are colored
  as `wealthdb config` colors: titles bold, commands to run cyan,
  what each does dimmed. `NO_COLOR` or `TERM=dumb` turns the colors
  off; `WEALTHDB_SETUP_COLOR=1` or `0` decides them.

A message or a help text names a collector's command as
`wealthdb collect <name> <verb>`, never as `./<name>`: the reader's
working directory is not known. A declaration writes its commands for
the default setup. For a setup of its own they are printed with the
config: `wealthdb -c <file> collect <name> <verb>`
([DESIGN.md §4.2](../wealthdb/docs/DESIGN.md#a-setup-of-its-own)).

The check is skipped for `--help`, `-h`, `--check` (a session probe),
`--env-file` (a file named on the command line), the flags of `skip`,
and every verb that `checks` does not name. A dry run of a download
that signs in is checked. A dry run of a download that does not sign
in is never in `checks`.

`shared/wrappers/tests/test_setup_check.sh` holds each declaration to
its collector. Every variable must be one the wrapper forwards
(`ENV_VARS`) or sources on the host, and every credential name in the
collector's code must be declared.

#### Collector CLI conventions

Every collector spells the same idea with the same flag, default and
env var, so none of them surprises. A new collector copies them. The
**default no-optional-flags path always pulls everything**:
`wealthdb collect <source> download` (then `load`) fetches all
documents and all detail with nothing to remember; the `--no-*` flags below
are the escape, not opt-ins. The canonical spelling per concept:

| Concept | Canonical spelling | Default |
| --- | --- | --- |
| bronze root (every verb that touches it) | `--bronze-dir` | resolved data dir |
| documents / heavy detail | fetched by default; opt out with `--no-documents` (and the same `--no-<detail>` pattern for other heavy passes) | **on** |
| force reload (on `load`) | `--force` — rebuild silver from all bronze; on the load frame the old silver stays in place until the new one is complete; on the load frame and the loaders that call `rebuild.runs_without_bronze`, a warning first names each loaded run whose bronze is gone | off |
| session probe | `login --check`: exit `0` = the credential or session is alive, or there is nothing to sign in to; `1` = dead; `3` = no verdict; `6` = a person has to sign in. See [login.py — the session](#loginpy--the-session) for what it reads and for the collectors that differ. | — |
| exit status (`download`, `login --check`) | `collectorkit.cli`: `0` done, `1` failed, `2` usage error, `3` no verdict (a probe, or a download, that could not tell whether the session is alive), `4` a download that came back short (an account of it is missing or has fewer rows than the source states, or a listing, a document, a series, a balance or an account's details that it asked for did not come), `6` a person has to sign in first. fred, curves and ecb give `5` to a download that fetched nothing usable. A full `login` may give its own codes. `78`: the setup check stopped the verb (see [The setup declaration](#the-setup-declaration--setuptxt)). | — |
| human-MFA wait | `--mfa-timeout SECONDS` | per source; see the list below |
| MFA-page-appear wait | `--mfa-page-timeout SECONDS` | per source |
| login-diagnostics dir | `--screenshot-dir` (login); `--debug-dir` on an `explore` harness, and on `prune`, which reclaims that dir | None |
| `--mode` "everything" token | `all` | `all` |
| login identity env | `${PREFIX}_USERNAME` | — |
| other credentials env | under `${PREFIX}_*`, unless a share is deliberate and documented | — |
| env file | `/secrets/<source>.env` (container) / `~/.secrets/<source>.env` (host) | — |
| env-file override | `--env-file` flag; a host-venv wrapper also honors a `${PREFIX}_ENV_FILE` env var | — |
| credential precedence | the env file wins over an inherited shell env value | — |
| session-state file | `<source>-state.json` / `<source>-token.json` / `<source>-profile/` | — |
| load-only bronze layout | `<data-dir>/bronze/` (the svb shape) | — |
| credential value on argv | never — env-var fallback only, never a `--password VALUE` flag | — |

(The directory-override flags `--secrets-dir` / `--data-dir` /
`--silver-db` and their `${PREFIX}_*` / fleet-env forms are in the wrapper
contract table above. `--secrets-dir` / `--data-dir` hold on every verb;
`--silver-db` is read only by `load` — plus cointracking's `fetch-prices` —
and is **rejected** on any other verb rather than silently dropped. The
`${PREFIX}_SILVER_DB` env var is not symmetric with the flag: it is ambient
config naming where silver lives, so a verb with no use for it ignores it
rather than failing.)

The `--mfa-timeout` defaults, in seconds:

- 300 (five minutes): schwab-api, schwab-web, fidelity-web, chase,
  amex, firstcitizens, erstebank_at, trumpaccount, swissquote, ubs-web.
  That includes a sign-in done by hand over VNC.
- raiffeisen_at: the pushTAN timeout the server declares.
- 3600: plaid's `link` verb. That wait is the lifetime of the hosted
  Link page, not of an MFA code.

The other collectors read a code from stdin and set no wall clock.

**Unknown or inapplicable flags fail; they are never ignored.** The one
exception is uniformity: a flag the fleet orchestrator forwards to every
source must PARSE everywhere, so `--lookback` is accepted by every
`download` and a collector that cannot narrow its fetch warns rather than
rejecting. A wrapper declares its silver-consuming verbs with
`SILVER_SUBCOMMANDS` (default `(load)`).

**There is exactly one window flag: `--lookback`.** Every `download`
accepts it, so a fleet orchestrator can hand the same flag to every source. It
takes either a named preset (`1w`, `4w`, `3m`, `6m`, `1y`, `2y`, `5y`,
`all`) or an ISO date (`2020-01-01`), and it names a **starting point**:
the window always runs from there to today, and everything the source
offers inside it — transactions, documents, snapshots — is fetched. The
default is ≈ 90 days; `all` reaches back 30 years.

There is deliberately **no upper-bound flag and no per-facet window**. A
second window knob is what lets a preset or a bare year silently override
the resolved window, and a per-facet window multiplies the ways a run can
under-fetch without saying so. One flag, one window, one answer to "what
did this run cover".

- **Bounded collectors** honor the window. One whose source publishes
  days late declares the shortest window it fetches
  (`min_lookback_days`), and widens a shorter one to it, so a short
  daily window misses no day: fred, curves, ecb.
- **Full-history collectors** (a passive SPA capture, a full export whose
  downstream replay needs every row, an SFTP drop) accept the *same* flag
  for uniformity but structurally cannot narrow the fetch. They **warn
  loudly** that it has no effect and pull their complete history — a
  superset of any window — rather than either silently ignoring it or
  rejecting it at parse time.
- A collector whose source cannot express the window exactly maps it to
  the narrowest thing that covers it. relevate's year-granularity
  endpoint widens the window to whole years without a warning; a
  collector that has to cap the window **warns when it caps**.

Both tiers wire the one shared group,
[`collectorkit.cli`](../shared/collectorkit/collectorkit/cli.py)
`add_standard_args(parser, verb=…)` + `resolve_standard(args, …)`, so a
standard optional flag always parses cleanly — it never argparse-rejects.
Every standard flag is honored everywhere it can be. Where a source
structurally cannot narrow a fetch, the collector says so at runtime
(`warn_lookback_ignored`) rather than ignoring the flag in silence.

**Deliberate exceptions** (recorded so they read as intentional, not drift):

- **cointracking** silver is a `.duckdb` file (window-function balance
  replay, `DECIMAL(38,18)` amounts) — a recorded one-off; its `--silver-db`
  default is that file, not `<data-dir>/<name>.db`.
- **schwab-web** and **schwab-api** deliberately share
  `SCHWAB_LOGIN_ID` / `SCHWAB_PASSWORD` (one consent login for two
  silvers whose identifier spaces are disjoint). schwab-api's OAuth app
  keys are `SCHWAB_CLIENT_ID` / `SCHWAB_CLIENT_SECRET`.
- **relevate** and **viac** name the login id `RELEVATE_LOGIN` /
  `VIAC_LOGIN`, and **cointracking** reads its Binance key as
  `BINANCE_API_KEY`. Renaming them would break existing env files.
- **ubs-web** reads the bank-level `ubs.env` (the contract number)
  when its own `ubs-web.env` does not exist.
- **refdata** reads FINRA's API client from `finra.env`, beside
  `refdata.env`. Its variables are `FINRA_CLIENT_ID` and
  `FINRA_CLIENT_SECRET`, and `FINRA_ENV_FILE` overrides the path. Only
  `login` and `download` source it. The download keeps it from the
  engine it asks for the wanted list.
- **viac** `--no-transaction-documents` opts out of only the per-event
  receipt PDFs — a narrower concept than `--no-documents`; viac's document
  center always downloads on its date window.
- **plaid** keeps one token file per linked login (a Plaid Item),
  `plaid-token-<item>.json`, instead of a single `<source>-token.json`.
  One collector serves many Items, and an access token Plaid shows only
  once is never rewritten by a later link. Its data dir holds one tree
  per Item, `<data-dir>/<item>/<UTC-ts>/`, rather than run dirs at the
  top, so the `dedup` sweep (below) does not reach its runs. Its silver
  is one database per Item too, `<data-dir>/<item>/<item>.db`, so
  `load --silver-db` needs the one `--item` it is for. A sign-in has a
  verb of its own, `link --item NAME`: it makes a new Item, billed by
  Plaid, or renews one. So only a person runs it, directly or through
  `setup`. `setup --item NAME` collects a new bank in one run: the link,
  when the Item is new, then the whole history and its load. A run that
  stops goes on from there. `wealthdb refresh` runs it at a terminal for
  a login with no data yet. Its `login` opens no page. It settles the
  sign-ins a stopped `link` left open, and with none it does nothing, so
  `login → download → load` runs it safely.
  Its `link`, `setup`, `login` and `download` also take `--sandbox`,
  which switches a run to Plaid's test institutions and the Items made
  there. Its `download --refresh` asks Plaid to fetch investments from
  the institution first. Plaid bills that per call on a paid plan, so a
  Production run makes it only with the opt-in in the collector's own
  `$XDG_CONFIG_HOME/plaid.cfg`.
- **amex** spends its whole verb surface out of one small sign-in budget.
  A handful of sign-ins draws a captcha. So two fleet defaults are
  withdrawn. `login --check` reads the device-trust cookie instead of
  calling the source (see [login.py](#loginpy--the-session)). And
  `download --dry-run` still signs in: it skips the exports, not the
  sign-in. That takes the dry run out of the run-without-asking set of
  root [AGENTS.md](../AGENTS.md) §2 ([amex/AGENTS.md](amex/AGENTS.md) §0).

#### login.py — the session

`login.py` signs in and saves the session at chmod `0600`: cookies and
CSRF data in `<secrets>/<name>-state.json`, or an OAuth token in
`<name>-token.json`. It saves them through
[`collectorkit.session`](../shared/collectorkit/collectorkit/session.py)
(`save_state`, `secure_file`, `load_state`). Secrets come **only** from env
vars (sourced from `<secrets>/<name>.env`), never a `--password` flag, and
an **OTP / 2FA code is read from stdin, never accepted on argv** (equityzen's
`--totp` is a documented non-interactive escape hatch — a precedent to weigh,
not the pattern to copy).

Which **identity** surface to copy for a new collector:

- a **browser / session** collector takes **no identity flag** — the login
  id lives in the env file (`${PREFIX}_USERNAME`), same as the password;
- an **API / key** collector may expose a *non-secret* identity flag
  (`--client-id`, `--contract-number`) with an env-var fallback — the
  value-with-env-fallback pattern via
  [`collectorkit.envfile`](../shared/collectorkit/collectorkit/envfile.py)
  `resolve_credential`, never the `--x-env NAME` indirection.

A `--check` mode probes the stored session without a new MFA push. It never
merely asserts that the credential is *present*. A key that exists but is
rejected is exactly what it exists to catch. So it makes the cheapest
authenticated call the source allows and maps the answer onto its exit code:
`0` alive, `1` dead (the sign-in shows, or the source refuses the
credential), `3` when the probe could not tell (no network, an outage, a
browser that did not start).
Where a static credential is the session (fred's API key, ubs-psn's RSA
key), that call is the cheapest authenticated read. schwab-api reports
its token file's age. It then refreshes the access token from that file
the way `download` does and calls `/accounts/accountNumbers`. It opens
no browser and fires no MFA. These collectors differ:

- **fidelity-web** has no session to probe. Its session lasts as long as
  the browser, so its `login` is a no-op that keeps an orchestrator's
  `login → download → load` from failing. Its `--check` exits 6: every
  download signs in, so a person has to be there.
- **schwab-web** has no session to probe either. `download` signs in and
  keeps nothing for a later run, so its `login` is the same no-op, and
  its `--check` the same 6.
- **firstcitizens** has nothing short of a sign-in that tells whether its
  device trust holds. Its `--check` submits the sign-in form on the
  trusted device: a real session that sends no code and fires no MFA,
  which root [AGENTS.md](../AGENTS.md) §2 allows for such a collector.
- **amex** spends a sign-in on its cheapest authenticated call, and
  sign-ins are its scarce resource. Its `--check` reads the device-trust
  cookie from the profile's Firefox jar on disk instead. It opens no
  browser and touches no network. Exit `0` means *this device is
  registered*, not *the credential is alive*. It cannot see a rotated
  password or a trust revocation made server-side; only a `download`
  sign-in can.
- **curves** and **ecb** hold no credential. **refdata** holds one:
  FINRA's API client, for its `finra` provider. Its wrapper sources it
  from `<secrets>/finra.env`. Their `--check` asks each source for its
  cheapest answer and maps it onto the exit code. For `finra` that
  answer is a token, and no data is asked.
- **relevate** prints ALIVE, DEAD or MISSING. DEAD and MISSING exit
  `6`: a person has to sign in.
- **practice** is a stand-in bank and signs in nowhere. Its `--check`
  reads the state file and reaches no network: exit `0` while the
  session lasts, `1` once it has ended or when there is none.

A [declaration](#the-declaration--collectorpy) says `unattended=True`
only when a download signs in nowhere and fires no challenge. For such
a collector, `wealthdb refresh` reads a `0` as leave to download with
no one there. A collector whose download signs in says
`unattended=False`, and `wealthdb refresh` does not ask its check at
all. It also says `trusted_device=True` when its download signs in on a
trusted device and, with no terminal, exits `6` at a challenge instead
of waiting for an answer.

A sign-in form or a code that goes through
[`collectorkit.loginform`](../shared/collectorkit/collectorkit/loginform.py)
`submit_once` is submitted with one gesture. `submit_once` acts on the
first of its controls that the page shows, and tries none after it, even
when that gesture raised. A click can raise after it went out, and a
second submit fires a second push or code.

An error can carry the credential. A Playwright request error prints a
call log with every request header. `collectorkit.cli.configure_logging`
sets a guard, `guard_errors`, over two kinds of output:

- an error that ends the process;
- every log line.

Each prints with its call log cut off and its URL secrets masked. A
collector that sets up logging on its own calls `cli.guard_errors()`
first. The collectorkit suite fails one that does not.

The full authentication policy is in root [AGENTS.md](../AGENTS.md) §3.

##### Browser launches

A collector that drives a browser keeps its session in a persistent profile
dir (`<secrets>/<name>-profile`, Camoufox/Firefox) or an ephemeral context
plus a `storage_state` JSON file (Chromium). Either way the launch options
come from
[`collectorkit.launch`](../shared/collectorkit/collectorkit/launch.py) —
never a hand-rolled pref dict or arg list:

- **Camoufox / Playwright Firefox** — `firefox_user_prefs=launch.firefox_prefs()`
- **Playwright Chromium** — `args=launch.chromium_args(<collector's own flags>)`
- **A stock browser binary started from an `entrypoint.sh`** takes neither.
  It reads `<profile>/user.js`, so the profile is seeded from
  `launch.firefox_user_js(**overrides)` by a small Python seeder the
  entrypoint calls (angellist's `fxprofile.py` is the reference) — prefs
  never belong in the shell script.

The shared set disables the disk cache, history, favicons, telemetry
persistence, and the password manager, keeping the profile down to session
state (cookies, keys, certs, prefs) rather than an unbounded cache of
authenticated responses. The one regenerable cache no pref switches off,
Firefox's build-scoped `startupCache/`, is not disabled (that would slow
every launch) but relocated: `launch.prepare_profile_dir(<profile>)` — the
one call every persistent-profile prep site makes — symlinks it out to a
per-profile dir under the cache root, so the profile under `~/.secrets`
holds no cache bytes. The docker wrappers mount that cache root at
`/cache/startupcache`, so the relocated bytes land on the host; the
in-profile symlink there reads as dangling on macOS (host and container
paths differ) — a pointer, not data. A profile signed into by hand
(angellist's) overrides the password manager back on, so Firefox autofills
the saved login. The in-memory cache stays on, and IndexedDB (`storage/`)
is deliberately untouched — SPAs keep real session state there. None of it
is observable to web content, so it is safe on the stealth paths. Debugging
uses `--trace`, which is a richer artifact than a cache blob store.
A launch site that skips the helper — including an entrypoint that
hand-writes prefs — fails `make test-collectorkit`.

#### download.py — bronze

`download.py` writes the raw files, exactly as the source returns them,
into a new run dir named for the UTC time, under `--bronze-dir` (the
resolved data dir),
via [`collectorkit.bronze`](../shared/collectorkit/collectorkit/bronze.py)
(`ts_slug` / `run_dir` for the directory; `atomic_write_bytes` /
`atomic_write_json` so an interrupted run leaves no half-written file).
The shared window flag comes from
[`collectorkit.cli`](../shared/collectorkit/collectorkit/cli.py)
(`add_standard_args(verb="download")` + `resolve_lookback`). A `--dry-run` mode walks the
source but exports nothing; where the collector keeps no session between
runs, that walk signs in first.

#### load.py — silver

`load.py` reads each bronze run into tables shaped like the source's
data. Silver is the **input contract to gold**: its columns follow the
source's shape, not gold's, and are documented in the collector's
DESIGN.md.

A loader states what is its own in a
[`collectorkit.loader`](../shared/collectorkit/collectorkit/loader.py)
`LoaderSpec`: its flags, its migrations, how one run becomes rows, and
the passes around the runs. `loader.main` does the rest:

- It opens silver and applies the migrations. A migration is an
  `NNNN_*.sql` file. Each one ends by inserting its own version into
  `schema_meta`.
- It loads each run that silver has not loaded. Each run is one
  transaction, and its `dump_runs` row is written last. A run that fails
  leaves no rows behind, and the next load reads it again.
- A load that finds no new run changes nothing.
- `--force` builds a fresh silver beside the old one from every run. It
  puts the new one in place only when the load succeeds
  ([`collectorkit.rebuild`](../shared/collectorkit/collectorkit/rebuild.py)).
- `--force` reads only the bronze that exists. The rows of a loaded run
  whose run dir is gone, a pruned one say, are not in the new silver. So
  a warning names each such run before the rebuild starts
  (`rebuild.runs_without_bronze`).

A loader that is not on the frame uses the same parts of
[`collectorkit.silver`](../shared/collectorkit/collectorkit/silver.py)
itself: `open_db`, `apply_migrations`, one `transaction` per run, and
`reset` for `--force`.

An error inside a run ends the load. A load also stops on purpose
(`rebuild.stop`) for a silver newer than the code, or for an invariant
the loader checks. Silver stays as it was. A new column that only bronze
can fill for old rows does not stop a load. It adds an entry to the
loader's `REBUILD_ADVICE` (`rebuild.rebuild_advice`), which asks for one
`load --force`. The advice also counts the loaded runs whose bronze is
gone, whose rows that rebuild drops.

Rows parsed from a document carry their document. Each scope records the
parser generation that derived each document
([`collectorkit.derivations`](../shared/collectorkit/collectorkit/derivations.py)).
So a load parses only new documents, and a parser change re-derives its
own scope. Each parse is cached by the document's hash and the parser's
fingerprint
([`collectorkit.parsecache`](../shared/collectorkit/collectorkit/parsecache.py)),
so `load --force` reads a parsed document from the cache.

**Cost basis** is stated as printed, in columns rather than only in the
payload, so a reader needs no JSON. That covers a holding's cost basis,
average cost, unrealized gain and acquisition date, and a trade's
quantity, price and fees. Lots have two tables:

- `open_lots` holds the lots of a holding at a snapshot;
- `closed_lots` holds realized lots, one row per lot a tax form, a
  statement or a closed-positions page prints, tagged with its
  `document_kind`.

Both use schwab-web's column names and values for the figures they share
([schwab-web/DESIGN.md §9](schwab-web/DESIGN.md#9-cost-basis-and-tax-lots)).
A lot that two documents print stays in silver twice, once per document.

A loader extracts a document once per engine with
[`collectorkit.extract`](../shared/collectorkit/collectorkit/extract.py)
(`pdfium`, `pdfplumber`, `pdftotext_layout`, `pdftotext_bbox`,
`pypdf`).
`extract.cached` keys the result on the document and the engine. The
parser reads the pages and words as a
[`collectorkit.words`](../shared/collectorkit/collectorkit/words.py)
`Extracted`, and never imports `extract`. So the two change apart:

- a parser change parses the cached text again and extracts nothing;
- an engine change moves the extraction key, so each document is
  extracted and parsed again;
- the parser's fingerprint covers its own code only (`python=False`),
  and its generation adds the extraction key.

Some parsers extract for themselves, through the whole-document readers
[`collectorkit.pdf`](../shared/collectorkit/collectorkit/pdf.py)
(pypdfium, pdfplumber, OCR) and
[`collectorkit.pdftotext`](../shared/collectorkit/collectorkit/pdftotext.py)
(poppler's `pdftotext -layout`).

Other pieces that more than one source shares:

- [`collectorkit.money`](../shared/collectorkit/collectorkit/money.py):
  an amount in its display form (`$1,234.56`, `(12.50)`);
- [`collectorkit.statement_period`](../shared/collectorkit/collectorkit/statement_period.py):
  a period printed as two month-name dates;
- [`collectorkit.statement`](../shared/collectorkit/collectorkit/statement.py):
  a card statement's summary amounts, its row dates, and the checks
  that its figures add up;
- [`collectorkit.channels`](../shared/collectorkit/collectorkit/channels.py):
  where an export's rows end and a statement's begin, and the one-to-one
  match of rows two channels both carry;
- [`collectorkit.k1`](../shared/collectorkit/collectorkit/k1.py): the
  face page of a Schedule K-1;
- [`collectorkit.series`](../shared/collectorkit/collectorkit/series.py):
  the loader of a collector of dated series;
- [`collectorkit.parser_cli`](../shared/collectorkit/collectorkit/parser_cli.py):
  the command line a statement parser offers on its own
  (`python pdf_parsers.py FILE.pdf [--json-out PATH]`, one JSON array of
  what each file yields).

A source that prints money or dates another way keeps its own reader
beside its parser.

A parser's fingerprint (`collectorkit.srcfp`) covers every collectorkit
module it imports and the package `__init__`, so a code change to one of
them re-parses the documents of every collector whose parser imports it.
A shared helper therefore gets a module of its own and is never
re-exported from `__init__`.

Two tools prove that a change keeps what silver holds. Both print names,
counts and file hashes, never a value; `--help` shows their flags.

- [`parse_diff.py`](../shared/collectorkit/tools/parse_diff.py) runs a
  parser function from two checkouts over every stored document and
  names the documents whose result changes. Run it before a change
  inside a parser closure.
- [`silver_diff.py`](../shared/collectorkit/tools/silver_diff.py)
  compares two silvers by table, row and column counts. Run it after a
  loader change, over silvers built from the same bronze.

```sh
python3 -I shared/collectorkit/tools/parse_diff.py \
    --old ../wealthdb-base/collectors/svb --new collectors/svb \
    --bronze "$BRONZE" --python collectors/svb/.venv/bin/python \
    pdf_parsers_svbdep:parse_svbdep_statement_pdf
python3 -I shared/collectorkit/tools/silver_diff.py old/svb.db new/svb.db
```

Two more prove that a restructuring kept the code and the calls:

- [`move_check.py`](../shared/collectorkit/tools/move_check.py)
  `OLD NEW...` checks that a module split moved every function and
  class unchanged.
- [`collectorkit.testing`](../shared/collectorkit/collectorkit/testing.py)
  records the calls a browser walk makes. A trace stored as a fixture
  pins their order. `COLLECTORKIT_RECORD_TRACES=1` writes the fixtures
  anew after an intended change to a walk.

#### Debug artifacts, run status, and pruning bronze

A bronze run dir holds **only what `load` reads**, plus the run's
manifest: `run.json`, and any always-on provenance sidecar the
collector's own docs name (ubs-psn's `listing.json`, the SFTP listing
taken before the pull). A run may also write files for
troubleshooting: screenshots, HTML/DOM dumps, Playwright traces,
failure captures. These are not `load` inputs, and one rule governs
them on every collector:

- **`--debug` (default off).** No debug artifact lands in a bronze run
  dir unless `download` (or `login`) is passed `--debug`. Left on for
  every nightly run, per-landmark captures dwarf the structured data and
  become the bulk of the tree; off by default, a routine dump writes only
  what `load` reads. A collector's `--explore` (where it has one) implies
  `--debug`. External diagnostics that already write **outside** bronze
  (`--screenshot-dir`, `--trace` into a `/debug` mount) keep their own
  flags — the invariant is only that nothing debug-related lands in a
  bronze run dir uninvited. `prune` reclaims that external dir too (see
  below), so opting into a trace still costs nothing permanently.

- **Captures carry credentials, and one class of them cannot be
  cleaned.** Everything a harness writes itself goes through
  [`collectorkit.debugcap`](../shared/collectorkit/collectorkit/debugcap.py):
  `secret_redactor(username, password)` masks every wire spelling of a
  credential the harness knows — raw, percent-encoded (either hex case),
  JSON-escaped, and the HTML-entity spellings a serialized DOM carries.
  A base64 or other opaque re-encoding is the spelling it cannot
  recognize, and it does not pretend to. `scrub_dom()` blanks password
  inputs out of a serialized DOM before it is written, because a sign-in
  form carries the typed password in a `value` attribute.
  `redact_headers()` / `redact_url()` / `redact_body()` mask a session
  cookie, a query-string token or a sign-in form's password field by
  NAME — the only way to reach a value no caller could know — and every
  harness routes its `network.jsonl` headers, URLs and POST bodies
  through them. A name matches in any case and with or without `-` or
  `_` (`accessToken`, `access_token`, `Access-Token`). A run holding no
  password, only a lifted session, builds
  its mask from the jar instead (`session_redactor()`, or `SessionMask`
  where the jar belongs to a persistent browser profile): that session is
  what such a run could leak, and an SPA prints it into the markup a
  capture serializes. The collectorkit suite pins each of these on the
  BEHAVIOR rather than on a file name — a module that serializes a page
  fails `make test-collectorkit` without `scrub_dom()`, a call to
  `capture_page()` fails without a `redact=`, and a harness that records
  a HAR fails without `redact_har()`, with no per-collector exemptions.
  Playwright writes `network.har` for itself, and writes it whole: the
  sign-in POST as text *and* as parsed params, every header, the cookie
  jar. Nothing passed at record time narrows that, so the file is
  rewritten once the context close has flushed it — every harness calls
  `debugcap.redact_har()`, registered on the exit path so a walk that
  raised is cleaned too. A base64 response body is the one part dropped
  rather than masked there, because no value-based pass can see inside
  it and leaving it would put a whole body in a file that reads as
  redacted. A trace is the one artifact nothing rewrites:
  `trace.zip` / `trace-chunks/` are opt-in everywhere and a zip of
  driver-written blobs, and a trace cannot be redacted after the fact —
  its DOM snapshots store every input's value. A path that types a
  credential therefore records its sign-in with snapshots off, and a
  trace is handled as holding a cleartext credential either way.

- **`run.json` `status` lifecycle.** A `download` writes
  `{"status": "in-progress"}` when it creates the run dir, then
  atomically overwrites `run.json` with the terminal manifest carrying
  `"status": "complete"` (or `"dry-run"`) at the end. A run of fred,
  curves or ecb whose fetch read nothing ends `"failed"`.
  `collectorkit.bronze.open_run` writes both manifests; plaid writes
  the `run.json` of each Item's run itself. So a run dir is a
  **complete** dump (`status == "complete"`) or a **non-complete** one
  (an `in-progress` marker from a crashed walk, a `dry-run` shell, a
  `failed` run, or no `run.json` at all). A manifest with no `status` field is classified
  by each collector from its own terminal signal: the manifest itself,
  or a terminal artifact where the collector writes no `run.json`. `load`
  takes a run whose status is `complete` or absent and skips every other
  status (`collectorkit.bronze.classify_run`; `prune` applies the same
  function). `prune` reclaims the runs `load` skips. Two collectors
  depart from this rule on purpose:
  - **ubs-psn** loads every zip in a run dir, whatever the run's
    status, once no download has written to it for an hour. Its
    `prune` never deletes a run dir that holds a zip or a `.part`
    transfer. UBS deletes a queue file the moment it is fetched, so the
    zips of a crashed download are the only copy.
  - **ubs-web** has a second loadable status, `partial`. A `download
    --only PASS` run covers one pass and finalizes as `partial`. `load`
    reads it, and `prune` keeps it.

- **`prune`** deletes, across every timestamped run dir under the bronze
  root: the collector's nominated **debug-artifact subdirs from complete
  dumps**, and **whole non-complete dumps**. It runs host-side (like
  `load`), previews with `--dry-run`, and guards in-flight downloads with
  `--min-age-hours` (default 1) keyed on the newest write in the dir, so a
  multi-hour backfill whose slug is old but whose files are fresh is
  protected.

- **`prune --debug-dir`** extends the same reclaim to the **host-side
  debug cache**: the `/debug` mount source (`~/.cache/wealthdb/debug/<source>`, or
  `${PREFIX}_DEBUG_DIR`) that `--screenshot-dir` / `--trace` write to.
  That dir lives outside bronze, holds no `load` input, and nothing else
  reclaims it — left alone it grows for the life of the checkout. Each
  entry directly under it (a loose screenshot, a whole Playwright trace
  bundle) is removed once quiet for `--min-age-hours`, so the captures of
  a login happening right now survive. The wrappers pass the flag for the
  collectors that have a debug dir (`HAS_DEBUG=1`); a dir that was never
  written is a no-op, since debug output is opt-in and a routine run
  leaves none. A `--debug-dir` overlapping the bronze tree is refused —
  the cache is reclaimed with no completeness check, which is right for a
  cache and would be fatal for a run dir.

The safety envelope is **identical everywhere** because it lives in one
place — [`collectorkit.prune`](../shared/collectorkit/collectorkit/prune.py),
a reviewed, unit-tested engine. Each collector with run dirs ships a
**thin `prune.py`** whose config is `prune.spec_config(SPEC)`. That
config holds:

- the debug subdirs and globs that `collector.py` names (none for a
  collector that writes no debug artifact);
- an `is_complete(run_dir, meta)` predicate. It is the lenient rule
  (`prune.lenient_classification`) unless the collector passes its own,
  as `prune.spec_config(SPEC, is_complete)`. Its own predicate builds
  on `prune.status_classification`, which encodes the `status`
  lifecycle plus a per-collector legacy fallback.

The engine guarantees, for every collector:

- a **`load` input is never deleted** — inside bronze the only paths
  removed are the configured debug subdirs of *complete* dumps and whole
  *non-complete* run dirs; a complete dump's data is out of scope by
  construction, and the debug cache holds no `load` input at all;
- an **unreadable or corrupt manifest is UNKNOWN and never deleted** — an
  I/O error or corrupt bytes is an environmental failure, not proof of
  incompleteness, so it is skipped before the collector predicate runs;
- **symlinks are never followed or deleted**, and nothing at the bronze
  root that is not a timestamped run dir (a silver `.db`, a shared
  `manual/` tree, supplied inputs such as raiffeisen_at's `supplied/`) is
  ever touched;
- a whole-dir deletion **rechecks completeness + quiescence immediately
  before `rmtree`**, closing the window between planning and deletion.

**`wealthdb collect dedup`** (no source) reclaims disk another way. It
makes byte-identical files share one copy, across the complete, quiescent
dumps of every collector or of one `--source`, and previews with
`--dry-run`. No content changes, but a sweep runs after `load`, never
between `download` and `load`: a containerized load can read a stale
file-share cache of a swept file. `wealthdb collect help` describes it.

Load-only collectors have no `<UTC-ts>/` run-dir layout, and the two ship
**different on-disk shapes** (both user-visible, do not move the data):
[`manual`](manual/) keeps its CSVs flat in the data dir, while [`svb`](svb/)
takes its statement PDFs in a `<data-dir>/bronze/` subdir. Each documents a
`prune` that is a justified no-op (nothing to reclaim; the inputs are the
only copy).

#### Build scaffolding

The [Makefile](../Makefile) finds the collectors by itself: each folder
directly under `collectors/` is one. **Whether it has a Dockerfile
decides the runtime.**

- A **Docker** collector has a `Dockerfile` + `entrypoint.sh`. The
  Dockerfile `FROM`s a shared base
  ([`shared/images/`](../shared/images/)). Each base ships
  `collectorkit` and the shared entrypoint engine at
  `/opt/entrypoint-lib.sh`. `wealthdb/base-python` is for REST and
  no-browser collectors. `wealthdb/base-playwright` adds Chromium and
  Xvfb/x11vnc, so a browser can run headed and be driven over VNC.
  `wealthdb/base-camoufox` is Ubuntu with the system libraries and
  fonts Playwright installs for its browsers, Xvfb/x11vnc and a
  stealth-patched Firefox, without Playwright's own browsers.
  `requirements.txt` is copied and `pip install`ed, and nothing more:
  the wrapper mounts the collector's folder over `/app`, so a run uses
  the checkout's code. A collectorkit test (`test_collector_images.py`)
  checks the rule. A release's image adds the code (Release images,
  below). `entrypoint.sh` maps the subcommand to the right
  script. Each verb is one line,
  `run plain|xvfb|vnc:LABEL SCRIPT [FIXED...] -- "$@"`, from
  [`shared/images/entrypoint-lib.sh`](../shared/images/entrypoint-lib.sh).
  A `login` that folds into `download` calls `login_folds` for its
  session probe, then prints its notice.
  `make build-<name>` runs `<wrapper> build`, and the bases come from
  `make base-images`. A build is skipped when the image's
  `wealthdb.inputs` label matches a hash of its inputs and its base
  image's id. The inputs are the Dockerfile and `requirements.txt`. An
  extra argument to `build` always builds. A host without `python3`
  always builds.
- A **host-venv** collector has only `requirements.txt` (no Dockerfile).
  `make build-<name>` creates `.venv` and installs `requirements.txt`
  plus `-e shared/collectorkit`. When the `requirements.txt` of a
  host-venv or hybrid collector names a package beyond pytest,
  `make update-wheels` writes `requirements.lock` from it for an
  installed copy. The lock records the SHA-256 of that
  `requirements.txt`, and the wrapper tests fail when the two differ.

`make build-collectors` / `make all` builds everything.

#### The Camoufox browser

`wealthdb/base-camoufox` carries one pinned build of the Camoufox
browser. `CAMOUFOX_BUILD` in
[`base-camoufox.Dockerfile`](../shared/images/base-camoufox.Dockerfile)
names it.

- The build takes the browser from a local archive when there is one:
  `${XDG_CACHE_HOME:-$HOME/.cache}/wealthdb/camoufox/camoufox-cache-<build>-lin.<arch>.tgz`.
  `<arch>` is `arm64` or `amd64`.
- The build checks the archive against a SHA-256 checksum. The
  Dockerfile pins one per architecture, next to `CAMOUFOX_BUILD`. The
  checksum covers what the archive holds: each entry's path, the mode
  of each file and directory, each file's content and each link's
  target. Any other checksum stops the build.
- An architecture with no pinned checksum takes no archive. An archive
  of it stops the build. `make camoufox-archive` prints the checksum to
  pin.
- Without the archive, the build downloads the browser from the
  Camoufox releases on GitHub. It checks the zip against its SHA-256,
  as GitHub lists it beside the release's assets, before it unpacks
  it. The Dockerfile pins one per architecture
  (`CAMOUFOX_ZIP_SUM_<ARCH>`). Any other stops the build, and so does
  an architecture with none pinned.
- `make camoufox-archive` writes the archive again. It reads the browser
  from the image `wealthdb/base-camoufox:keep-<build>`. That is a
  base-camoufox built with the browser (by `make all`), kept under a
  tag of its own
  (`docker tag wealthdb/base-camoufox:latest wealthdb/base-camoufox:keep-<build>`).
  An image without the browser writes nothing. The target checks the
  new archive against the pinned checksum.
  `CAMOUFOX_KEEP=<image>` reads another image.
- The archive also holds the uBlock Origin add-on. Without the archive,
  the build downloads it with the browser. The build always downloads
  the GeoLite2 location database.
- `make all`, `make build-<name>` and `make update` build the image
  with the browser.
- `make test-<name>` and CI build base-camoufox without the browser
  (`CAMOUFOX_BROWSER=none`). The unit tests run on fixtures and never
  start a browser. A sign-in in such an image stops at once with a
  message.
- A test build never replaces a base-camoufox that carries the browser:
  it rebuilds that one with the browser.

#### Release images

An installed copy (a Homebrew or Debian install) has no checkout to
mount, so it runs a release's image of each Docker collector, which
holds the collector's folder at `/app`.

- `make release-images` builds `wealthdb/<name>:<tag>-release` for each
  Docker collector: its image with the files git tracks in its folder
  copied in, as the working tree has them
  ([`shared/release/release.Dockerfile`](../shared/release/release.Dockerfile)).
  Each one's tests then run inside it, with nothing mounted and no
  network. A hybrid tests on its host venv, so its release image is
  built and not tested there.
- The release check (`.github/workflows/release-check.yml`, run with a
  version) builds them on x86-64 and arm64 and pushes
  `ghcr.io/<owner>/wealthdb-<name>:<version>`, one index of both. It
  refuses a version that is tagged already, so the images of a release
  never change.
- [`shared/release/lock.py`](../shared/release/lock.py) writes the
  release's `images.lock`: one line per collector, its image pinned by
  digest. The Debian package holds it. The Homebrew formula installs it
  from the release.
- A lock line names the full reference, registry and owner included. A
  collector kept outside this repository can therefore name an image of
  its own.
- A release's image holds the files git tracks in the collector's
  folder, and nothing else of the tree, as a run in a checkout mounts
  nothing else either. A session, an env file or a download in that
  folder stays out.

#### Unit tests

Tests live in `tests/` (or `test_*.py`). `make test-<name>` builds the
collector when its inputs changed and runs **pytest**: in the container
for a Docker collector, in the `.venv` for a host-venv one. At minimum
they cover **bronze → silver**: a *synthetic* bronze dump (no real
IDs/balances — see root [AGENTS.md](../AGENTS.md) §4) and assertions
that `load.py`
projects the expected silver rows; pure-stdlib `unittest` works too.
The tests of a Docker collector, a hybrid aside, also run inside its
release image, with nothing mounted and no network
([Release images](#release-images)). That image holds only the files
git tracks in the collector's folder. So a test reads only those files
and reaches no network.
A test that needs a PDF draws its own with
[`collectorkit.testpdf`](../shared/collectorkit/collectorkit/testpdf.py),
which only tests import.
Each loader also runs `collectorkit.incremental.check` over its fixture
runs: the runs loaded one load at a time must build the silver that one
`load --force` builds.
`make test` / `make test-collectors` runs the whole suite, and tests
must pass before any commit. `make lint` runs ruff over every collector
with the rules in the root `ruff.toml`; it has to be clean too. The
pre-commit hook (`make hooks`) refuses a commit whose staged tree fails
the lint or the privacy check (root [AGENTS.md](../AGENTS.md) §4).
A wrapper's help text and an entrypoint's command lines are pinned in
`shared/wrappers/tests/golden/`. After a deliberate change, `make
test-wrappers UPDATE_GOLDEN=1` rewrites them; review the diff before
committing it.
Fixtures are where real data most often slips in, and no pattern
catches all of it: run the privacy review
([../.claude/skills/wealthdb-pii-review/SKILL.md](../.claude/skills/wealthdb-pii-review/SKILL.md))
over a branch before it is pushed.

#### The gold adapter

A collector stops at silver. Gold reads each source through a Go
**adapter** under
[`../wealthdb/internal/silver/`](../wealthdb/internal/silver/). The
adapter reads the silver DB and emits canonical snapshot/transaction
batches, mapping into the canonical enums (`account_kind`, `tax_wrapper`,
`management_style`, `asset_class` and the transaction kind, `TxKind`)
and the transaction sign convention. The adapter registers its `silver.Source` from
`init()` via `silver.Register`, and `internal/silver/all` imports it;
several adapters also carry a design doc under
[`../wealthdb/docs/adapters/`](../wealthdb/docs/adapters/). The
interface, canonical vocabulary, and fixture-test pattern live on the
gold side — see [`../wealthdb/docs/DESIGN.md`](../wealthdb/docs/DESIGN.md)
and an existing adapter doc (e.g.
[`schwab.md`](../wealthdb/docs/adapters/schwab.md)) — rather than being
restated here.
