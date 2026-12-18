# The native engine

A copy of wealthdb runs one of two kinds of engine:

- **The container engine.** The engine, the dashboards and the MCP
  server each run in a Docker container. This is what a checkout builds
  when nothing else is chosen.
- **The native engine.** The same three run as ordinary programs on the
  computer. Docker is then needed for one thing only: the collectors
  that run in a container.

The Homebrew and Debian installs run the native engine
([INSTALL.md](../../INSTALL.md)). Both kinds read the same config and
the same data folder, and give the same answers. This page is about
the native engine. [DESIGN.md](DESIGN.md) §12 describes the container
engine.

## What runs where

| Part | Container engine | Native engine |
|---|---|---|
| `wealthdb <report>`, `load`, `config`, `init` | container | program |
| MCP server (`wealthdb mcp`) | container | program, kept running |
| Dashboards (`wealthdb web`, Metabase) | container | Java program, kept running |
| Collectors with a Dockerfile | container | container |
| Their steps that run outside the container (`download`, `load`, `prune` and `recompress` of schwab-api; `load`, `prune` and `recompress` of fidelity-web) | program | program |
| Collectors on a Python venv | program | program |

## Choosing it

In a checkout, `./configure` at the root records the choice. `make all`
then builds what it names.

```sh
./configure --engine=native     # check the tools, write config.mk
make all                        # build the engine, download Metabase, build the collectors
make install                    # put wealthdb on PATH
```

- The native engine needs Go, at least the version of the `go` line in
  `wealthdb/go.mod`, a C compiler, and Python 3.10 or later.
- The dashboards also need Java 21 or later. Without it, `./configure`
  says so and goes on. Everything else works.
- `./configure` alone, or no `./configure` at all, means the container
  engine.
- `GO=`, `PYTHON=` and `JAVA=` name a tool that is not on `PATH`.

The choice is one line of `config.mk`, a file of `KEY=value` lines
that git ignores. The Makefile includes it, and every wrapper script
reads it (`shared/wrappers/engine-mode.sh`). Nothing else chooses the
kind, so two terminals in one checkout run the same kind of engine.

To change the kind, run `./configure` again. It writes `config.mk`
from scratch, so a later run names every option again. A server of the
other kind may still run after the change. `wealthdb mcp stop` and
`wealthdb web stop` end a server of either kind.

The native program is `wealthdb/wealthdb-engine`. `wealthdb build`
builds it with the Go that `./configure` recorded. The build downloads
no other Go, even when the `toolchain` line of `go.mod` names a newer
one. The launcher `wealthdb/wealthdb` runs the program directly.
Nothing is mounted, so a path means what it says.

## One kind of engine per database

The engine uses file locks so that two programs never write to the
database at the same time. On a Mac, Docker runs in a virtual machine.
A file lock taken on the Mac is not seen inside that machine, and one
taken inside is not seen on the Mac. A native engine and a container
engine on one database would therefore each believe they hold the
lock, and write at the same time.

So a database has one kind of engine:

- The first command that writes a database records its kind in a small
  file beside it, `<database>.wealthdb.engine`.
- A write command of the other kind refuses, and says how to move the
  database.
- A report does not refuse. It reads the database as it is, and never
  brings a database of the other kind up to date.

To move a database to the other kind of engine:

1. Stop the servers with `wealthdb mcp stop` and `wealthdb web stop`.
   Each ends a server of either kind.
2. Delete the `<database>.wealthdb.engine` file.
3. If the config names an AI model on this computer, set its address
   again with `wealthdb config model`: `localhost` for the native
   engine, `host.docker.internal` for the container engine.

The next write command records the new kind. The database itself needs
no change.

## The servers

`wealthdb mcp` and `wealthdb web` take the same subcommands with either
kind of engine. With the native engine, a server is a program, not a
container:

```sh
wealthdb mcp start      # run the MCP server in the background
wealthdb mcp status     # running or not, its address, its log
wealthdb mcp logs       # follow its log
wealthdb mcp stop       # stop it
wealthdb web start      # the same four for the dashboards
```

On a Mac, `start` hands the server to launchd, the Mac's service
manager, as a LaunchAgent of the signed-in account:

- It starts again at login, and again whenever it exits.
- Its file is `~/Library/LaunchAgents/com.smartpointer.wealthdb.mcp.plist`
  (`…wealthdb.metabase.plist` for the dashboards). The file holds the
  paths that `start` used, the server's data folder among them, and no
  secret. Each path in it is written in full, so the server does not
  depend on the folder `start` ran in.
- Its log is `~/Library/Logs/wealthdb/mcp.log` (`metabase.log`). A
  start moves a log of more than 20 MB aside as `mcp.log.1`.
- `stop` removes the file, so a stopped server stays stopped. A server
  that the config has turned off removes the file too, the next time
  launchd starts it.
- After an upgrade of wealthdb, or a build of the engine, the MCP
  server stops within a few minutes, and launchd starts it on the new
  engine (`mcp-serve --until-replaced`). `wealthdb mcp status` says when
  a running one is outdated, and `wealthdb refresh` restarts it.
- The dashboards keep the Metabase they started with until `wealthdb web
  restart`, or a `wealthdb refresh` that refreshes them.
- A setup of its own has a server of its own name, and with it a file
  and a log of that name: `…wealthdb.mcp-<name>.plist` and
  `mcp-<name>.log` ([DESIGN.md §4.2](DESIGN.md#a-setup-of-its-own)). A
  start refuses a name that the server of another setup holds.

On Linux, `start` hands the server to systemd as a user unit. That
needs systemd's user manager. It runs for an account that has a
session, on a system that boots with systemd:

- Its file is `~/.config/systemd/user/com.smartpointer.wealthdb.mcp.service`
  (`…wealthdb.metabase.service`). It is enabled so that it starts at
  login, and it is restarted half a minute after it exits, whatever
  the reason. It holds what the LaunchAgent holds, and no secret.
  The MCP server stops after an upgrade or a build there too, and
  starts on the new engine.
- Its log is the one in the server's data folder.
- `stop` disables the unit and removes the file. A server that the
  config has turned off does the same itself.
- A user's units stop at logout, unless the account is set to linger
  (`loginctl enable-linger`). The next section covers a computer where
  no one is signed in.

Elsewhere, such as in a container or with no user session, `start`
runs the server as a plain background process. Its pid file and its
log are in the server's data folder. It does not start at login and is
not restarted. `WEALTHDB_NO_LAUNCHD=1` asks for the same on a Mac, and
`WEALTHDB_NO_SYSTEMD=1` on Linux.

`start` returns once the server's process runs. It waits up to a
minute for that. A server that has not come up by then is stopped
again, and `start` shows the end of its log. The MCP server's `start`
then waits until the server answers on its port:

- A port that another program holds stops the start before the server
  runs.
- A server that ends before it answers fails the start, and `start`
  shows the end of its log.
- A server that runs and has not answered within ten seconds is left to
  come up, and `start` says so.

`stop` ends a server of either kind, when it serves the same data
folder:

- With the native engine, it also removes the server's container, if
  one is left and Docker answers.
- With the container engine, it also ends a native server whose pid
  file is in that folder.

A server of the other kind that serves another data folder is left
alone, even under the same name.

`start` refuses while a server of the other kind serves the same data
folder, and names `restart`, which stops that server first.
`wealthdb refresh` prints the same line, and goes on.

A native server runs with the rights of the account that starts it, so
it can read every file that account can. A container sees only the
folders mounted into it, and has a memory limit. The MCP container's
file system is read-only as well. With either kind, this protects the
data:

- both servers listen on the computer's loopback address only, so no
  other computer can reach them;
- the MCP server asks for its token, opens the database read-only for
  one call at a time, and has no tool that writes;
- Metabase asks for its login, and reads a snapshot, never the live
  database.

The dashboards are Metabase and its DuckDB driver:

- The first `wealthdb web start` downloads the two files into
  `~/.cache/wealthdb/metabase/`. `$XDG_CACHE_HOME` moves that folder,
  and `WEALTHDB_WEB_LIB_DIR` names another one.
- `wealthdb web build` downloads them ahead of time.
- The versions and checksums are the ones `web/Dockerfile` pins for the
  image. A download that does not match is refused.
- A later start downloads again only when a pin has moved.

Metabase runs in UTC, as its container does.

### A computer where no one is signed in

A LaunchAgent runs only while its account is signed in at the screen.
A systemd user unit runs only while its account has a session, unless
the account lingers. On such a computer, a service manager runs each
server instead. The service runs the server in the foreground, with
one of these commands:

```sh
wealthdb mcp serve
wealthdb web serve
```

A service definition needs three things:

- the account that owns the data folder, as the user it runs as;
- the same environment the command line has:
  - `HOME`;
  - a `PATH` with the system's folders (`/usr/bin:/bin`);
  - `WEALTHDB_CONFIG` for a config elsewhere, whose folder is then the
    data root;
  - `WEALTHDB_DATA_ROOT` for the default config's data elsewhere;
- a restart when the command exits.

On a Mac that is a LaunchDaemon in `/Library/LaunchDaemons`, with
`UserName`, `EnvironmentVariables`, `KeepAlive` and
`ProgramArguments` of `/path/to/wealthdb`, `mcp`, `serve`. On Linux it
is a systemd unit with `User=`, `Environment=`, `Restart=always` and
the same command as `ExecStart=`.

The MCP server run this way stops after an upgrade or a build, and the
service starts it on the new engine. The dashboards keep the Metabase
they started with, so restart the service after an upgrade. `wealthdb
refresh` names such a server when it is outdated, and leaves it to its
service.

`wealthdb web serve` runs Metabase only. The other steps stay commands
to run after each load, as with any other setup. `wealthdb web refresh`
takes the new snapshot and updates the dashboards.

## Installing a copy

`make install` links the checkout's `wealthdb` into `~/.local/bin`,
and `wealthdb-collect` beside it, which is `wealthdb collect` for the
default config. With a prefix it makes a copy that runs without the
checkout:

```sh
./configure --engine=native --prefix=/opt/wealthdb
make all
make install        # /opt/wealthdb/libexec/wealthdb, linked from /opt/wealthdb/bin
```

The copy has the checkout's layout and the built engine. It leaves out:

- Metabase, which the dashboards download at their first start;
- the tests;
- the Python environments;
- the engine's source code.

From a git checkout, the copy holds only the files git tracks, so
nothing git ignores is copied. A copy built from a release's source
archive states that release as its version. git writes it into
`wealthdb/.archive-version` when it makes the archive.

The copy runs the engine, both servers and every collector, and it
compiles nothing. A collector that runs in a container runs the
release's image of it, which holds its code, when the copy has a
release's `images.lock`. The Debian package and the Homebrew formula
install one. The first run fetches that image once, by the digest the
lock names. Without a lock, the copy uses the image built in the
checkout, under the same tag. A second install replaces the whole
copy.

A collector that runs on the computer has no `.venv` in the copy:

- One that needs no Python package runs on the Python that
  `./configure` recorded.
- One whose `requirements.txt` names packages runs in an environment of
  its own. These are refdata, svb, ubs-psn, and the steps of schwab-api
  and fidelity-web that run outside a container.
- Its first run makes that environment under
  `~/.cache/wealthdb/venv/<name>/`, and says how much it fetches.
  `$XDG_CACHE_HOME` moves that folder.
- The packages are the wheels that the collector's `requirements.lock`
  pins for the computer's platform and Python. Each is held to its
  SHA-256, and nothing is compiled.
- The lock covers macOS on Apple silicon and Ubuntu on x86-64, with the
  Python of each. On a computer or a Python it does not cover, the
  collector stops and says so.
- The environment is made again when the lock's packages for this
  computer change, or the Python does. A new lock that keeps them keeps
  the environment.
- `make update-wheels` writes the locks. `wealthdb collect status`
  lists which environments are made.

On a Mac the copy runs the collectors' containers in an engine of its
own, which it starts when a collector needs it and which stops when idle
([collectors/README.md](../../collectors/README.md#the-container-engine-of-an-installed-copy)).
On Linux it uses the system's Docker. The Debian package recommends
one and does not require it.

`make uninstall` removes the copy and both links. With the native
engine, it first stops both servers, when the command in the bin folder
belongs to this checkout.

## Collectors and the lock

A collector with a Dockerfile runs in a container, and writes its
database there. A native `wealthdb load` reads that database on the
computer. SQLite's own locks do not reach between the two, for the
reason given above.

So the two share a lock on the computer instead:

- The collector's wrapper holds a lock file beside the database for
  each verb that writes it (`load`). It runs the container through the
  engine's `hold-lock`, which keeps the lock for as long as `docker run`
  runs.
- `wealthdb load` holds the same lock, shared, while it reads the
  source.
- A load that finds a collector writing waits ten seconds, then skips
  that source, says so, and loads the others. Its exit status is not 0.
  A reload leaves the rows of a source it skips as they were.
- `wealthdb status` does not read a database that a collector writes at
  that moment: the source shows no "new data" note.
- A collector that finds a load reading waits for it.

Collectors on a Python venv need none of this: they run on the
computer, where SQLite's locks work. The container engine takes no lock
either: it is in the virtual machine with the collectors that run in
containers.

## Days are UTC days

The engine counts days in UTC. Left to itself, DuckDB reads a moment in
time as a day in the computer's time zone. A container is always in
UTC, and a program on a laptop is not. So every DuckDB session the
engine opens is set to UTC (`internal/duckconn`), and no other code
opens a DuckDB database. The same data gives the same figures in any
time zone.

## Building a release's packages

A package installs from a staged copy:

- `./configure --libexecdir=DIR` moves the copy to `DIR/wealthdb`. A
  Debian package names `/usr/lib`. `make install LIBEXECDIR=DIR` moves
  it for one install.
- `make install DESTDIR=DIR` puts every file under a folder of its own.
  The links still name the place the package puts them.

`shared/deb/package.sh` then makes the `.deb` of such a stage:

```sh
./configure --engine=native --prefix=/usr --libexecdir=/usr/lib \
    PYTHON=/usr/bin/python3 JAVA=/usr/bin/java
make build-wealthdb
make install DESTDIR=/tmp/stage
shared/deb/package.sh 1.2.3 /tmp/stage wealthdb_1.2.3.deb
```

`PYTHON` and `JAVA` name paths that every supported Ubuntu release
has, so the package runs on each.

The package's Maintainer is SmartPointer AG, at the address its site
publishes. Its description sends a problem to the repository's issues.

`shared/deb/build.sh VERSION FOLDER [REF [LOCK]]` does all of that for
a release:

- It builds from git's archive of REF (default `HEAD`), in an x86-64
  Ubuntu 22.04 container.
- It writes `wealthdb_VERSION_amd64.deb` into FOLDER. FOLDER lies
  under the home folder, which Docker's virtual machine shares.
- LOCK is a release's `images.lock`. The package installs it at the
  copy's root.
- On a Mac with Apple silicon, the container runs under emulation, all
  but its Go. The arm64 build of the pinned Go image runs natively and
  builds the x86-64 engine. Docker must run x86-64 programs, as Colima
  does by default with QEMU.
- Two builds of one commit write the same package, byte for byte. Go
  is pinned by digest, and the package's dates are the commit's. The C
  compiler and libraries are Ubuntu's own, from Ubuntu's archive of the
  day: the build image is made again each day (UTC).
  `make cleanall-native` removes the build image, and the next build
  makes it again.

`shared/deb/test-install.sh DEB` installs a package with apt on Ubuntu
22.04, 24.04 and 26.04, and checks that it runs. It installs from an apt
repository of the package, written and signed as a release's is, then
from the file. It needs an x86-64 machine. The release check
(`release-check.yml`) runs both scripts.

A release's package is built twice:

- `shared/deb/release-deb.sh VERSION FOLDER` builds it from the tag.
- The release check builds it again on GitHub's x86-64 runner, when it
  runs with the version the commit is to be tagged with.

The script writes the release's `images.lock` from GHCR. It reads three
sha256 sums of the second build from GitHub: of the package, of its
engine and of its lock. It refuses a lock or a package that differs.
Then it prints the lines for the release notes.

apt gets a release's package from the apt repository: the git
repository `smartpointer-com/apt`, which GitHub Pages serves at
`https://apt.smartpointer.com`. `shared/apt/apt.py` keeps it:

- `apt.py write` adds the package to the repository's index, which
  lists the newest three releases.
- The index is signed with the key of the repository's `wealthdb.asc`.
  The signature is checked against that key before the index is
  committed.
- The packages are not in git. The repository's Pages workflow
  downloads each one from its release. It refuses a package whose size
  or sha256 differs from the signed index (`apt.py site`).
- A release that the index lists must keep its package on GitHub. While
  one is missing, the workflow publishes nothing.
- `apt.py sources` prints `wealthdb.sources`, the file for
  `/etc/apt/sources.list.d`: the address and the key.
- Each computer holds the key in its own `wealthdb.sources`. A new key
  reaches a computer only when that file is downloaded again, so the key
  is not changed without need.
- The index carries no end date (`Valid-Until`). It is signed only at a
  release, and would lapse between two.

The last step of `shared/release/release.sh` does this for a release.
It signs the index with gpg, through the gpg-agent that holds the
secret key, and commits it signed. Then it checks that the site serves
the new index. With `--wait` it waits for that.

A release's Homebrew bottle is the built engine for a Mac, so that
`brew install` compiles nothing and needs no Go:

- `shared/brew/bottle.sh VERSION FORMULA LOCK FOLDER` builds it in a
  clean macOS guest, a Lima virtual machine that shares no folder with
  the computer. `shared/brew/bottle-guest.yaml` makes the guest, once.
- The bottle serves the guest's macOS and newer ones. An older macOS
  builds from the source archive, as the formula says.
- The bottle is taken only when:
  - its engine states the release;
  - its engine was built with the Go that the tag's `go.mod` names: its
    `toolchain` line, or else its `go` line;
  - Homebrew calls it relocatable, so it pours into any prefix;
  - no file in it names a home folder.
- The engine is built with `-trimpath`, so two builds of one commit
  give the same engine.
- The bottle is a file on the release, beside the package and the
  lock. The formula names it with its checksum.

## Testing it

`make test-native` tests the native engine without installing Go or
Java on the computer, and whatever kind of engine the checkout itself
runs:

- It builds an image that holds the tools
  (`shared/images/native-test.Dockerfile`), at the versions the
  engine's, the dashboards' and the Python collectors' Dockerfiles name.
- In a container it copies the tree, configures the copy with
  `--engine=native`, builds it and runs the suites of `make test` that
  need no Docker.
- It installs the copy to a prefix and walks it end to end
  (`shared/native/e2e.sh`): the demo household, the reports, both
  locks, the practice bank from the setup to a first report, the MCP
  server, and the dashboards with every card run. Then it uninstalls
  the copy.
- It also stages the copy for `/usr`, as a Debian package does,
  packages it (`shared/deb/package.sh`) and checks what the package
  holds.

The container runs in a time zone far from UTC, so a test fails when
code reads a moment in time as a day in the local time zone.
`shared/native/e2e.sh` also runs outside the container, against any tree
of the native engine.
