# Notes for Claude / coding agents — web component

Shared, repo-wide ground rules (no PII in source, git/commit
conventions) live in the repo-root [AGENTS.md](../AGENTS.md). The
web-specific surface below applies on top of those.

## 1. Read-only against gold — always a snapshot

The Metabase server must only ever read a **read-only snapshot** of the
gold DB, never the live file. The snapshot is mounted `:ro`. Never:

- mount the live `gold_db` into the container (it would contend for
  DuckDB's single-writer lock, and a lock conflict makes `wealthdb
  load` fail at open rather than wait);
- open gold read-write from here, or add any write path to gold;
- weaken the `.wal` guard in `_snapshot` (it prevents copying a
  torn / mid-write database).

The one narrow carve-out: before snapshotting, `web refresh` (and the
initial snapshot in `web start`) invokes the **engine's** hidden
`web-materialize` subcommand. It rewrites the serving tables, the
`report_returns` (with `report_bridge`, `report_private_markets` and the
benchmark tables), `report_gains`, `report_exposure*` and
`report_yield_*` tables and
`report_cashflow_plan` in live gold (DESIGN.md §8). That is
an engine-owned write, not a web write path:

- it is the same class as `wealthdb load`, and mutually exclusive with
  it under the engine's write mutex (an advisory flock on a
  `<gold_db>.wealthdb.lock` sidecar, with DuckDB's own single-writer
  file lock behind it);
- a concurrent load makes it fail rather than wait, so refresh aborts
  *before* the snapshot is touched;
- the container and `provision.py` still only ever see the `:ro`
  snapshot.

Keep it that way: materialization happens in the engine, before
`_snapshot`, never from the container.

## 2. Loopback only

Publish on `127.0.0.1` and `[::1]` only. Never bind a public interface
(`0.0.0.0`, a LAN IP, a host name). The server is reached over an SSH
port-forward; auth is Metabase's own login.

## 3. No baked-in content; no secrets

- Do **not** bake canned content or source data into the image or the
  repo. Keeping the image content-free also keeps source data out of git.
- The **one allowed exception** is what `provision.py` creates at
  runtime over the API, in a dedicated `wealthdb (pre-defined)`
  collection. All of it is content-free *definitions* — SQL only,
  never source data — and what it builds is described in
  [DESIGN.md §6](DESIGN.md): the models, the dashboards, their privacy
  twins and how each twin normalises. Read that before changing a card;
  it is not repeated here.
- Provisioning leaves an unchanged pre-defined card or dashboard in
  place and updates one that differs in place. A differing dashboard
  has its tiles replaced wholesale, so a tile added by hand does not
  survive. Duplicate a pre-defined card into another collection
  before customizing it. User content elsewhere is never touched. Card
  and dashboard matching is scoped to the pre-defined collection.
- Metabase's own examples are no content of this service. A new
  Metabase starts without its Sample Database and example collections
  (`MB_LOAD_SAMPLE_CONTENT=false`), and provisioning removes them from
  one that holds them. They stay where a hand-built question or
  dashboard sits in an example collection or reads the Sample Database.
- A serving view needs no registry entry. The field-id resolution and
  the startup probe read the views and filter columns off the card and
  model definitions (`filter_field_columns`). The probe aborts the run
  when a view the cards need is missing, and a filter column without a
  field id stops it before any card is sent.
- The `web_*` views live in `wealthdb/internal/gold/derived/90_web.sql`,
  beside every other macro and view of gold. A view is added or changed
  there, never in a migration.
  [derived/README.md](../wealthdb/internal/gold/derived/README.md) says
  how.
- A card that starts reading a new view, macro or table raises
  `MIN_GOLD_SCHEMA` to the gold schema version that brings it: the
  derived version for a view or macro, the migration for a table. A
  test holds it there.
- The gold DuckDB connection is added at runtime by `provision.py`,
  never baked into the image.
- This component holds **no source credentials**. Its one secret is the
  Metabase admin password. `web/web` reads it on the host, from
  `WEALTHDB_WEB_ADMIN_PASSWORD` or `~/.secrets/wealthdb-web.env`
  (`wealthdb-web-<name>.env` for a setup of its own,
  [README.md](README.md#enable-it)), and hands it to `provision.py` in
  that variable. An unset password is generated and saved at 0600.
  Never mount `~/.secrets/` into the container and never pass a secret
  on a command line. Metabase keeps the admin account in its H2
  metadata DB (in the dashboards' data folder, outside the repo).

## 4. The driver is fragile — keep all three invariants

DuckDB silently will not work unless ALL of these hold (each one is a real
trap, see DESIGN.md §3):

- (a) the driver's bundled DuckDB engine **reads the storage format
  the engine pins** (`gold.StorageVersion`, 1.5.x);
- (b) the JAR is **world-readable** in `/plugins` (`ADD --chmod=0644` —
  root-only is silently skipped, no error);
- (c) the base image is **glibc**, not Alpine/musl (the JDBC native is
  glibc and hard-crashes the JVM on musl). The image builds Metabase
  from `metabase.jar` on `eclipse-temurin` for (c) — do **not**
  "simplify" back to `FROM metabase/metabase` (that image is Alpine).

When bumping pins, re-run the smoke test (provision + `SELECT count(*)
FROM positions` through the driver) and update the sha256. A driver
bump also moves `gold.StorageVersion`, the storage number in its Go
tests (`v15Header`) and `web/web`'s `SNAPSHOT_MAX_STORAGE` together.
The Go and web tests hold the three to one another.

A fourth invariant, same weight (DESIGN.md §7): **keep the memory
discipline**. DuckDB runs in-process in the Metabase JVM — do not remove
the container/JVM caps in `web/web`, the `memory_limit`/`threads`
connection details in `provision.py`, or the writable spill mount at
`/spill` and its `temp_directory` in the connection's additional
options; and never move DuckDB settings into `init_sql`
(it runs per pooled connection, and re-`SET`ting a used
`temp_directory` breaks every later query).

## 5. Provisioning is API-based and idempotent

`web/provision.py` skips the setup wizard by creating the admin, adding
the gold DB, and creating the pre-defined report models, questions
and dashboards over the OSS API. Keep it idempotent, so it is safe on
every start. It skips the admin and the DB, and §3 says what it does to
cards and dashboards. Do **not** switch to
Metabase's config-file provisioning — it is Pro/EE-only and a silent
no-op on OSS. Never hard-code a password; take it from env or generate
+ save chmod 600.
