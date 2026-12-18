# Installing wealthdb

This guide takes you from nothing to your first report. It covers the
three ways to install wealthdb, what each one needs, the first run,
where your data ends up, and how to upgrade or remove it later.

Every way gives you the same command, `wealthdb`. It is the engine
with its reports and servers, and `wealthdb collect` runs the
collectors that fetch your data from each bank. If you install with
Homebrew or the Debian package, the engine, the dashboards and the MCP
server run as ordinary programs on your computer, and you do not need
Docker for them. A checkout builds them in containers instead.

Most collectors that sign in to a bank run in a container of their
own. On a Mac, wealthdb starts a small container engine for them when
one is needed, so there is nothing for you to set up. On Linux, they
use the Docker that is already on the machine. A few collectors need
Python packages. Each fetches them once, ready to run, at its first
run, and tells you how much it downloads.

## Which way is right for you?

- You have a Mac with Apple silicon: use Homebrew.
- You run Ubuntu on an x86-64 machine: use apt.
- You want to read or change the code, or run the newest commit: use
  a checkout. It is also the way to go if you want to trust nothing
  but code you have read yourself; see
  [What is verified](#what-is-verified).

## On a Mac

You need a Mac with Apple silicon and [Homebrew](https://brew.sh).
Then one command does it:

```sh
brew install smartpointer-com/tap/wealthdb
```

Homebrew installs Python 3.13 and Java 21 alongside wealthdb, so the
first install takes a few minutes. On macOS 26 and newer, Homebrew
installs an engine that is already built. On an older macOS it builds
the engine from source, and it installs the Go it needs for that by
itself.

The collectors that run in a container get a small virtual machine of
their own, a Colima profile named `wealthdb`. You never have to start
it: the first collector that needs it starts it and says so in one
line. The first start takes about a minute, later ones a few seconds.
It stops by itself after ten idle minutes, and it can see only your
home folder. If Colima or Docker is not installed yet, that first
collector shows the command, `brew install colima docker`, asks you,
and runs it.
[collectors/README.md](collectors/README.md#the-container-engine-of-an-installed-copy)
describes the engine in more detail.

## On Ubuntu

You need Ubuntu 22.04, 24.04 or 26.04 on an x86-64 machine. Add
wealthdb's apt repository, then install wealthdb with apt:

```sh
sudo wget -qO /etc/apt/sources.list.d/wealthdb.sources \
    https://apt.smartpointer.com/wealthdb.sources
sudo apt update
sudo apt install wealthdb
```

The first command saves one small file, `wealthdb.sources`. It names
the repository and holds the key that signs the repository's index, the
list of its packages. apt reads the index only when that key signs it,
and installs only a package whose checksum the index names. apt also
installs what the package depends on: Python 3 with `venv`, Java 21 and
curl. From then on, `sudo apt upgrade` brings each new release of
wealthdb with the rest of the system.

You can also install the package without the repository. Download
`wealthdb_<version>_amd64.deb` from the
[latest release](https://github.com/smartpointer-com/wealthdb/releases/latest),
open a terminal in the folder it landed in, and install it with apt:

```sh
sudo apt install ./wealthdb_*_amd64.deb
```

The `./` matters: it tells apt to install the file in front of it,
rather than to look for a package by that name. If you prefer `dpkg`,
`sudo dpkg -i wealthdb_*_amd64.deb` installs the package too; run
`sudo apt install -f` afterwards to add what it depends on. A package
installed from a file gets no new release by itself.

The collectors that run in a container need Docker. apt installs
Ubuntu's `docker.io` together with wealthdb, unless a Docker package
is there already. To leave it out, install with
`sudo apt install --no-install-recommends wealthdb`, and run
`sudo apt install docker.io` when you are ready for your first such
collector. To run one, your account has to be in the `docker` group:

```sh
sudo usermod -aG docker "$USER"
```

Sign out and in again, so that your account's new group membership
takes effect. A member of this group can act as root on the computer.

## From a checkout

This is the way to develop wealthdb, or to run the newest code before
it is released. You need `git`, `make`, Docker and Python 3.10 or
newer, on macOS or Linux. You do not need a Go toolchain: the engine
builds inside its own container. Clone into a folder whose path holds
no space: `make` cannot work in one.

```sh
git clone https://github.com/smartpointer-com/wealthdb.git && cd wealthdb
make all                          # build the engine, the dashboards and every collector
make install                      # link wealthdb into ~/.local/bin
```

`make all` builds every image, so the first build takes a while and
downloads the base images it starts from. `make install` puts the
command on your PATH and turns on the checkout's git hooks, which check
each commit. The checkout stays where it is, and the command runs from
it.

If you would rather run the engine, the dashboards and the MCP server
as programs on the computer, as the Homebrew and Debian installs do,
[wealthdb/docs/NATIVE.md](wealthdb/docs/NATIVE.md) explains how to
configure the checkout for that, and how an install with a prefix
makes a copy that runs without the checkout. If you plan to send a
pull request, [CONTRIBUTING.md](CONTRIBUTING.md) lists what it needs:
the hooks, the tests, and a sign-off on every commit.

## What is verified

Whichever way you install, you can check what you are running.

From v0.10.0 on, every release tag and every commit is signed, and
GitHub marks each one as verified. Each file an install downloads is
held to a checksum or a digest, and a file that does not match is
refused:

- With Homebrew, the source archive of the tag, the bottle and the
  `images.lock` are each held to the sha256 that the formula names.
  The tap's commits are signed too.
- The Debian package is built twice from the signed tag, once on
  GitHub's own runner and once by the release process, and it is
  published only when both builds produce the same file. GitHub shows
  the sha256 of each release file.
- With apt, the repository's index is signed with the key that
  `wealthdb.sources` holds. apt checks that signature, and holds each
  package to the sha256 that the index names. The repository's commits
  are signed too.
- The collectors' images: `images.lock` names each by its sha256
  digest, and Docker fetches only the image that matches.
- The Python packages a collector needs: each wheel is held to the
  sha256 its `requirements.lock` pins.
- Metabase and its DuckDB driver, which the dashboards download when
  they are first built or started, are held to the checksums pinned
  beside their versions.
- The Camoufox browser that most collectors run in is held to the
  checksum pinned in the tree.

Two things carry no signature of their own: a Debian package that you
download by hand, and the images. Their checksums are what holds them.

If you want to trust nothing but code you have read yourself, install
from a checkout. Clone the repository, check the tag's signature, read
the code, and run `make all`. The engine and every collector are then
built from exactly that code. The build still downloads what it is
built with. The Go image, the Go modules, Metabase, its driver and the
Camoufox browser are each held to a checksum in the tree. The rest is
not:

- The other base images are named by version.
- Most Python packages of the collectors are named by a version range.
- The system packages of an image are the ones its distribution serves
  that day.
- The browser's location database and its content blocker are fetched
  with no checksum.

So two builds on two days can differ there. The images of a release do
not change: `images.lock` names each by its digest.

## The first run

Whichever way you installed, the first run is the same two commands:

```sh
wealthdb config     # pick your currency and your banks
wealthdb refresh    # collect them
```

`wealthdb config` is a guided setup. It asks a few questions, one at a
time: which currency to report in, which banks you use, and so on.
Each answer is saved the moment you give it, so you can stop with
Ctrl+C whenever you like, and the next run continues from your saved
answers. If one of your banks works in another currency than your
reports, the setup adds the ECB's exchange rates for you, which need
no key. If a bank or your reports are in euros or Swiss francs, it
adds the government yield curves in the same way. The setup ends with
the list of what it will collect. With Homebrew or the Debian package
it offers to start right away, and Enter is all it takes. Where the
engine runs in a container, as in a checkout, it names the command
instead.

`wealthdb refresh` is the one command to remember. It works out what
is left to do, so you never have to keep track of it yourself:

- The banks that need you come first, one at a time. You type what is
  missing, such as a username and a password, then answer the bank's
  sign-in. Press `s` to leave a bank for another time.
- The rest runs on its own. Each bank's data is fetched and loaded, and
  the run shows you your accounts.
- It ends with what is still missing, if anything. Run it again at any
  time, even after you stopped it halfway: it goes on from there.

The first run fetches everything each bank still offers, so it takes
longer than later ones. Most banks take a few minutes. Fidelity can
take half an hour and Schwab an hour, so they come last. From then on, a
refresh fetches only what is new.

If you turned on the dashboards or the MCP server in the setup, the
first refresh starts them too. Then have a look around:

```sh
wealthdb holdings accounts    # each account and what it is worth
wealthdb help                 # every other report
```

You can try all of this before you connect a real bank. The setup's
list ends with a group named Testing, which holds the
[practice bank](collectors/practice/). It is a stand-in bank with
invented data. It uses no network, and you need no account: any
username works, and any password but `wrong-password`. That one is
refused, so that you can see what a refused sign-in looks like. The
reports and the dashboards then show the invented accounts. When your
own bank has loaded, the setup offers to remove the practice bank.

Later on, the same `wealthdb refresh` fetches what is new from every
bank, loads it, and refreshes the dashboards. `wealthdb refresh
--unattended` never waits for you, which makes it right for a nightly
job; at the end, it tells you which banks need you to sign in again
([collectors/README.md](collectors/README.md#every-collector-at-once-wealthdb-refresh)).

To change something, run `wealthdb config` again. Once every step has
an answer, it is a menu that changes one part of the setup at a time,
the AI model included. If you edit the config file by hand, `wealthdb
config validate` checks it for you.

Each step that `wealthdb refresh` runs is also a command of its own,
such as `wealthdb collect viac login`. You need none of them for a
normal run. [collectors/README.md](collectors/README.md) lists them.

## Where things go

An install puts files in two kinds of places: the program itself, and
the files that are yours. This section names each folder and tells
you how to choose another.

### The program

| Installed with | The program's files | The command |
| --- | --- | --- |
| Homebrew | `$(brew --prefix wealthdb)/libexec/wealthdb` | `$(brew --prefix)/bin/wealthdb`, normally `/opt/homebrew/bin/wealthdb` |
| The Debian package | `/usr/lib/wealthdb` | `/usr/bin/wealthdb` |
| A checkout | the checkout itself | a link in `~/.local/bin` |

The program's folder holds the same things in each case: the engine,
the scripts that start the dashboards and the MCP server, and every
collector with the scripts they share. Beside the `wealthdb` command
sits a second link, `wealthdb-collect`, which is `wealthdb collect`
under another name.

Homebrew and apt choose their own folders, so there is nothing to set
for those two. With a checkout you choose:

- `make install BINDIR=/usr/local/bin` links the command into another
  folder.
- `./configure --engine=native --prefix=/opt/wealthdb`, then
  `make all` and `make install`, copies the program to
  `/opt/wealthdb/libexec/wealthdb` and links the command from
  `/opt/wealthdb/bin`. That copy runs without the checkout
  ([NATIVE.md](wealthdb/docs/NATIVE.md#installing-a-copy)).

Homebrew and the Debian package put nothing of yours inside the
program's folder, so an upgrade or an uninstall never touches your
data.

### Your files

| What | Where | How to move it |
| --- | --- | --- |
| Your config | `~/.config/wealthdb.cfg` | `$XDG_CONFIG_HOME`, or name a file with `wealthdb -c <file>` |
| Your credentials and sign-ins | `~/.secrets`: `<source>.env` for a bank's credentials, and its saved session beside it | `$WEALTHDB_SECRETS_DIR` |
| Your data | `~/.local/share/wealthdb`, the data root | `$WEALTHDB_DATA_ROOT`, or `$XDG_DATA_HOME` |
| Caches | `~/.cache/wealthdb` | `$XDG_CACHE_HOME` |

The files in `~/.secrets` are not encrypted. wealthdb writes them so
that only your account can read them. Whoever has them can use your
sign-ins, so keep the folder out of a shared or synced place. An env
file you write for the dashboards or the MCP server goes there too.

The data root holds every database:

- `wealthdb.db` is wealthdb's main database (gold), the one the
  reports read. The `gold_db` line of your config names it.
- Each collector has a folder of its own, named after the source. It
  holds the raw files the collector downloaded (bronze) and that
  source's own database, normally `<source>.db` (silver).
- The dashboards and the MCP server keep their files in `web/` and
  `mcp/`.

The cache folder holds what can be fetched or built again: the
dashboards' program (Metabase), the collectors' Python environments,
and debug captures.

You do not have to create any of these folders. `wealthdb config`
writes the config. `wealthdb refresh` asks you for the credentials a
bank needs, and saves them in that bank's credentials file.

You can also move a single collector, with its `--data-dir`,
`--silver-db` and `--secrets-dir` flags or the matching variables.
The table in
[collectors/README.md](collectors/README.md#the-wrapper--the-wealthdb-collect-contract)
lists them in their order of precedence. The two servers have
variables of their own, which [web/README.md](web/README.md) and
[mcp/README.md](mcp/README.md) list. If you move a collector's
database, edit that source's path in your config as well
([wealthdb/README.md](wealthdb/README.md#where-the-data-goes)).

If you want a second, separate setup, say for another household, use
another config file. `wealthdb -c <file> …` keeps that setup's data in
the config's folder, and runs servers of its own
([wealthdb/docs/DESIGN.md §4.2](wealthdb/docs/DESIGN.md#a-setup-of-its-own)).

For everything else, [collectors/README.md](collectors/README.md) has
the flags all collectors share, and
[wealthdb/README.md](wealthdb/README.md) the engine's subcommands.

## Upgrading

- With Homebrew: `brew upgrade wealthdb`. If Homebrew warns that the
  tap `smartpointer-com/tap` is not trusted, run
  `brew trust smartpointer-com/tap` once. If `brew update` says
  `mismatched algorithms` for the tap, delete Homebrew's copy of the
  tap and add the tap again. wealthdb stays installed:
  `rm -rf "$(brew --repo smartpointer-com/tap)" && brew tap smartpointer-com/tap`
- On Ubuntu: `sudo apt update && sudo apt upgrade`. If you installed
  the package from a file, download the new release's package and
  install it the same way as the first one.
- From a checkout: `git pull && make all`.

After an upgrade, wealthdb catches up by itself:

- An MCP server that launchd or systemd runs restarts on the new
  program within a few minutes.
- The next `wealthdb refresh` restarts an MCP server that still runs
  the old program. When it refreshes the dashboards, it restarts them
  too if they run an old program.
- The next load reads a source again from the start when the new
  version needs that. It says so in one line.

To catch up at once instead, run `wealthdb web restart` and
`wealthdb mcp restart` for the servers you use. The release notes tell
you if a release needs anything more than that.

## Uninstalling

Stop the servers first, if they run: `wealthdb web stop` and
`wealthdb mcp stop`. Then:

- With Homebrew: `brew uninstall wealthdb`. To remove the container
  engine and the images it fetched as well, run
  `colima delete --profile wealthdb`.
- On Ubuntu: `sudo apt remove wealthdb`. To remove the repository
  too, delete `/etc/apt/sources.list.d/wealthdb.sources`.
- From a checkout: `make uninstall` removes the links it made and the
  git hooks, or a copy made with a prefix. Then delete the checkout
  folder.

None of these touch your config, your credentials, your saved
sign-ins, your data or the caches. They stay in the folders listed
above, so a later install finds them again. Delete them yourself if you
want them gone. A saved sign-in in `~/.secrets` stays usable until the
bank ends it.
