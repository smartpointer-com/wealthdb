# Building a collector with a coding agent

[collectors/README.md](collectors/README.md) defines **what** a
collector is — the anatomy, verbs, CLI conventions, and shared
libraries. This file defines **how one gets built**. Almost every
collector in this repo was written by an AI coding agent working from a
kickoff prompt, with the user driving the live banking sessions. The
phased playbook below takes a new source from an empty directory to a
validated gold adapter in one or two days.

The file has five parts: how to run a build, a copy-paste **kickoff
prompt template**, the **user protocol** (what the human does), the
**review checklist** (the questions a fresh reviewer answers before
sign-off), and the **fleet lessons** — the recurring traps every
earlier build paid for. The template references the other sections; an
agent given the template should read this whole file plus the docs it
names.

> [!WARNING]
> A collector build ends with real, fully privileged banking sessions.
> Read the security & liability disclaimer in the
> [repo README](README.md) first. The process below exists to keep the
> agent away from credentials and live sessions — do not relax that
> separation for convenience.

## How to run a build

1. **Prerequisites.** A working checkout (`make` runs, Docker works,
   `make base-images` has been run for browser collectors, and
   `make hooks` has installed the git hooks, so every commit runs the
   privacy check and the lint) and a VNC
   viewer for explore sessions (macOS Screen Sharing works; any VNC
   client on Linux). Commands below invoke the wrapper directly
   (`collectors/<name>/<name> <verb>`); after `make install`,
   `wealthdb collect <name> <verb>` is equivalent. Credentials live
   in a file the user creates by hand — `~/.secrets/<name>.env`,
   chmod `0600` — when the agent states the exact variable names at
   the end of scaffolding (explore occasionally adds one later, such
   as a region or contract code). The agent never sees credential
   values, only the file's variable *names*.
2. **Have an agent draft the kickoff — do not hand-fill the
   template.** Start a throwaway *authoring* session in the repo root
   and say, roughly:

   > Draft a kickoff prompt for a new `<bank>` collector from the
   > template in NEW-COLLECTOR-PROMPT.md. Interview me for the scope
   > and the "What is already known" section, do the repo recon
   > yourself (archetype, template siblings, whether anything needed
   > already exists), and give me the finished prompt to copy.

   The agent fills the mechanical placeholders from the repo and
   turns the knowns section into a short interview — answering
   questions beats writing prose, and repo recon has caught features
   that already existed. This is how the fleet's own kickoffs were
   written.
3. **Review the draft before dispatch.** The scope and the forbid
   list deserve the user's eyes; iterate in the authoring session until
   the prompt reads right (see
   [Writing the knowns](#writing-the-knowns-section)).
4. **Paste the finished prompt into a fresh session** in the repo
   root and build there — never in the authoring session. One
   collector per session: the build gets a clean context with the
   brief as its very first message, which also survives context
   compaction intact, unlike interview chatter. (A lighter one-session
   variant — point the build agent at this file plus a short brief
   and let it interview then build — works, but forfeits the review
   checkpoint and buries the brief mid-conversation.)
5. **Expect** the agent to work offline most of the time and to stop
   at explicit gates: it scaffolds, then asks for an explore session;
   builds, then asks for live validation. After that validation a
   fresh reviewer goes through
   [the review checklist](#the-review-checklist), and the agent fixes
   what the review finds. The user's hands-on time
   is a handful of short live sessions — each explicitly requested,
   each with the 2FA device at hand. A build needs roughly half a
   dozen short logins end to end.
6. **Phases are user-triggered.** The agent finishes a phase, commits,
   and lists what it needs next; the user says go. Nothing touches
   the live bank unprompted, ever.

### Choosing a template collector

Every build copies the newest validated sibling of its archetype and
diverges only where a capture proves the new source differs — including
the site half of its explore harness (an `explore.Site`: entry URL, host
gate, detector script, login-form selectors); the recording half is
`collectorkit.explore`, shared by every harness.

Two measurements make the archetype. They are independent: answer each
on its own.

| Does a challenge fire on every sign-in? | Verbs |
| --- | --- |
| Yes | `login` folds into `download`: one browser lifetime per run |
| No: a trusted device signs in without one | a separate `login` verb; `download` signs in on the trusted device |

| Where does the bot defense sit? | Runtime |
| --- | --- |
| On the sign-in only | browser for the sign-in, then REST through `page.request` |
| On the data API too: it tells another client from the browser | browser for the sign-in, then `fetch` inside the page |
| In the requests themselves: the app signs them | browser everywhere; drive the UI and read the app's own responses |
| Nowhere: an API key, OAuth or SFTP | no browser at all; `login --check` is the cheapest authenticated read |

A load-only sideload answers neither question. It has no source to
fetch: hand-dropped files and a documented no-op `prune`.

Find the siblings in the Auth and Runtime columns of the roster table
in [collectors/README.md](collectors/README.md), newest first (date
candidates with `git log --diff-filter=A -- collectors/<name>`). Copy
the newest sibling that matches both answers. Where none does, copy
the sign-in from a sibling that matches the first answer and the reads
from one that matches the second.

Neither answer can be known up front — the explore phase measures
both. Scaffold on the closest guess (a Camoufox browser scraper is the
safe default for an unknown bank) and let the captures decide;
de-escalating to plain REST after discovery is cheap.

## The kickoff prompt template

The block below is what the authoring agent instantiates: every
`<...>` placeholder replaced (by repo recon for the mechanical slots,
by user interview for the knowledge slots), inapplicable parts
deleted. Keep the structure: knowns → scope → phases → rules →
stop-gate. The hard rules restate repo AGENTS.md deliberately — a
kickoff that binds the agent explicitly outperforms one that assumes
the rules will be discovered.

```markdown
Build a new wealthdb collector for <BANK / PLATFORM> (entry point
<URL>) — <account kinds in scope, e.g. "retail deposit accounts
(checking + savings)">, read-only. Repo: <path to the wealthdb
checkout>. Collector name: `<name>` (kebab-case per
collectors/README.md; add a country suffix when the brand operates
distinct banking systems per country). Env prefix: `<NAME>_`.

Read before writing anything, in this order: repo-root AGENTS.md
(non-negotiable ground rules), DESIGN.md (bronze → silver → gold),
collectors/README.md (the collector contract: anatomy, verbs, CLI
conventions, collectorkit), NEW-COLLECTOR-PROMPT.md (the build
playbook — its "Fleet lessons" bind this build, and its review
checklist is asked of the finished collector), and the docs + source
of the template collectors: <newest validated sibling(s) of the same
archetype — read their AGENTS.md and DESIGN.md source-behavior sections>.
Copy the newest sibling's shape, including the site half of its explore
harness (the recording is collectorkit.explore's), and diverge only
where a capture proves this source differs.

## What is already known (user-provided — do not re-derive, do verify)

Treat every item as a hypothesis to confirm during explore; record
confirmations and refutations in the DESIGN.md source-behavior
sections. Wrong entries are cheap when framed this way — correct them
and move on.

- 2FA: <push approval in the bank's app / SMS or email OTP / TOTP /
  QR scan / unknown — observe>.
- Session & device trust: <e.g. "no trusted-browser bypass observed;
  still measure whether any trust survives browser restarts — this
  decides the verb split">.
- Exports: <formats seen in the UI, or unknown>.
- Statements: <monthly archive / generated on demand / unknown;
  how far back, if known>.
- Anti-bot: <known wall, or unknown — assume hostile until measured>.
- UI language: <if not English: never key selectors on display text;
  prefer ids/test-ids/ARIA; record load-bearing labels in DESIGN.md.
  Repo prose stays English.>
- API: <known public/partner API status, or unknown — do not assume a
  clean JSON API; capture all XHR traffic and decide scrape-vs-REST
  from what it shows>.
- Platform: <the firm whose backend serves the app, where the app is a
  front end over another firm's API; or unknown — the hosts in the
  first capture tell>. Public knowledge of that API helps to read its
  fields. It widens no scope.

## Scope

- <Account kinds> only: overview, transaction history, exports,
  statement/document downloads. Everything else is forbidden — money
  movement in every form (transfers / payments / standing orders /
  bill pay), cards <unless in scope>, account lifecycle, product
  offers, profile/settings/2FA-method mutations, the message center,
  and any other product surface the same login may expose. Triggering
  a read-only export (generating a statement) is allowed.
- Write collectors/<name>/AGENTS.md (the allow/forbid surface) before
  any live session, erring wide on forbid, and a DESIGN.md skeleton
  listing the open questions the first explore must answer.
- The allow list holds the calls the app itself makes on the allowed
  surfaces. A call the app never makes stands out from the app's own
  traffic. It is forbidden, even a read the session could make, until
  the user opts in in writing. Record the opt-in in AGENTS.md beside
  the call.
- A feed whose rows cannot be seen yet (nothing has happened that it
  would list) is kept as served in bronze and silver. Gold reads none
  of it: a mapping of rows nobody has seen is a guess. DESIGN.md lists
  the feed as open, with the event that must happen before it is
  mapped. Its pages still follow the short-listing rule of phase 3.

## Phases

1. **Scaffold** — adapt the template sibling's files. A collector.py
   declares the collector (`collectorkit.spec.Collector`); the
   collectorkit suite fails a collector without one. An explore.py
   declares the site as a `collectorkit.explore.Site` (host gate,
   detector script, login-form selectors) and runs `explore.main`.
   The session already captures a
   DOM snapshot per distinct screen AND response bodies (network +
   click logs alone pin no selectors and leave every JSON shape a
   guess), routes every capture through the harness's
   `debugcap.secret_redactor(username, password)` and every DOM through
   `debugcap.scrub_dom`, and cleans the recorded HAR after the context
   close. A `login.py` or `download.py` capture goes through
   `debugcap.landmark_capturer` (sign-in landmarks) or
   `debugcap.page_capturer` (a walk that holds a session), which mask
   and scrub; the collectorkit suite enforces `scrub_dom` on any module
   that serializes a page. A
   Playwright trace cannot be rewritten at all and holds the credential
   verbatim. Dockerfile on the matching
   shared base image (Camoufox for unknown or hostile bot defense — it
   costs nothing if the site turns out lenient); wrapper via
   shared/wrappers/wrapper-lib.sh; collectorkit for CLI, bronze, and
   silver plumbing. Credentials from ~/.secrets/<name>.env
   (<NAME>_USERNAME / <NAME>_PASSWORD — map onto whatever the login
   form actually asks for once explore shows it); env only, never
   argv; ask the user to create the file, stating the exact variable
   names. A setup.txt beside the wrapper declares those variables, the
   provider steps, how the sign-in runs and the commands of a first run
   (format: collectors/README.md, "The setup declaration"). Then a
   bare `login` with a credential missing asks for it at a terminal,
   or prints what to set up.
   test_setup_check.sh in make test-wrappers fails a collector without
   one, and holds it to ENV_VARS and to the credential names in the
   code. Verify make build-<name> and make test-<name> resolve via
   the root Makefile's auto-discovery. A wrapper's and an entrypoint's
   command lines are pinned in shared/wrappers/tests/golden/, so a new
   collector fails make test-wrappers until its files exist.
   make test-wrappers UPDATE_GOLDEN=1 writes them; review the diff
   before committing it.
2. **Explore** (live, user-triggered) — verify the knowns and answer
   the open questions, recorded in DESIGN.md sections that state the
   source's behavior as fact (no dates, no session counts): bot-defense
   stack, and which endpoints carry the sensor headers (that one fact
   decides browser-for-login-only vs browser-everywhere); web
   technology; login form shape; the 2FA
   challenge's network/DOM shape and its completion signal; session
   persistence and device trust across browser restarts (script a
   second short run without --fresh, the flag that starts from an
   empty profile and so forces the first-device path — whether 2FA
   fires again is the single measurement that decides the verb
   architecture); transaction history depth, pagination, and
   export formats with their columns (stable ids? running balance?
   booking vs value dates?); statement listing reach. Prefer two or
   three short scripted sessions — plus targeted one-document
   micro-captures for wire-format questions — over one long tour.
3. **login / download** — build offline, from the captures. Each
   bullet below is one rule. A rule that names a test gets that test.

   Propose first:
   - Propose the verb split and the runtime tier to the user, from the
     captures. Build after the user agrees.
   - The verb split: 2FA fires on every login → login folds into
     download; durable device trust → a separate login verb.
   - The runtime tier: browser everywhere / browser-for-login + REST
     via page.request / no browser.

   Sign-in:
   - Authentication is proven only by possession of a working
     credential: a cheap read-only authenticated probe that returns
     success. NEVER by URL or SPA route. Pre- and post-auth pages
     share URLs, and this false positive is common.
   - Submit a sign-in form or a code once
     (collectorkit.loginform.submit_once). Never make a second gesture
     after one that raised.
   - Give every browser-event dependency a poll-based twin, and pump
     the event loop in every wait.

   The challenge:
   - 2FA is driven from the terminal: announce the challenge, print
     any comparison code, auto-detect approval by polling. Read the
     code from the DOM, never from a network event.
   - CLI 2FA is an acceptance criterion, not a preference. A vnc-login
     fallback verb may exist beside it. Even a QR factor can be
     terminal-driven: an ANSI-rendered QR scans fine from banking apps
     (the QR-based sibling's precedent).
   - Between a submit and the end of the challenge, the run sends no
     authenticated request. Such a request can invalidate the
     challenge server-side. A probe of a token is such a request.
     Before each submit (the form, each code), drop every token seen
     so far, the stored one included. Test: with an old token in the
     profile, no probe goes out after the form is submitted until a
     new token arrives.
   - The wait for a session returns the token whose probe succeeded,
     and the run uses that token. Test: a second token that arrives
     after the probe passed is not the one returned.
   - A probe with no verdict (a network error, a 5xx) is tried again.
     With no verdict before the timeout, the run stops and submits
     nothing. A `login --check` then exits 3. Test: a probe that
     always fails with a 5xx ends the run, and no form is submitted.

   Reads:
   - Bronze runs follow the fleet layout: the run.json status
     lifecycle, written by `bronze.open_run`; the accounts roster;
     per-account exports, JSON and statements; diagnostics only behind
     --debug.
   - A 401 or 403 on a data call is the end of the credential, never
     an empty answer.
   - A roster that came back short of the count it declares fails the
     run. So does a roster that names a second page, and a roster with
     rows of which the scope filter matches none. Test: each of the
     three.
   - A listing is read whole, or the run is short (exit 4). Three
     cases make a listing short: a page that failed, an answer without
     its result list, and a next page that is not followed. A short
     listing leaves no file. Test: each of the three, for every
     listing.
   - A URL taken from a response is checked before a credential goes
     to it: https, the exact host, the expected path, and the account
     being read in that path. A link that fails a check sends nothing
     and makes the listing short. A file link (a presigned download)
     is fetched without the credential, and only from the storage host
     the source uses. Test: a link to another host, an http link and a
     link that names another account each send nothing.

   Flags and exit statuses:
   - Wire the standard flags via collectorkit.cli (add_standard_args /
     resolve_standard). The conventions table in collectors/README.md
     is binding. A standard flag the source cannot honor parses
     cleanly and warns loudly. It never silently no-ops.
   - Exit statuses are collectorkit.cli's. A usage error exits 2. A
     probe that could not run exits 3, never 1 ("dead"). A download
     that came back short exits 4. A run that a person has to sign in
     for first exits 6: there is no session, or it is dead.
   - `login --check` answers one question: does the next download
     need a person? Where the app shows its sign-in form, the session
     is dead, whatever a stored token still reads. Test: a profile
     whose token reads the API and whose app shows the form checks as
     dead.
   - `download --dry-run` walks a session that exists and exports
     nothing. It never signs in, in any verb or mode, a vnc-login run
     included. With no live session it exits 6. `--fresh` wipes the
     profile, so `--fresh` with `--check` or `--dry-run` is a usage
     error (exit 2). Test: a dry run in each mode with no session
     submits no form.
   - Where no session outlives the browser, that dry run has nothing
     to walk. A dry run that signs in is a real session (root
     AGENTS.md §2). Build one only when the user asks for it, and
     state it in the collector's AGENTS.md.

   Unattended runs:
   - collector.py says `unattended=True` only when a download signs in
     nowhere and fires no challenge. For such a collector, `wealthdb
     refresh` reads a `login --check` of 0 as leave to download with
     no one there.
   - collector.py says `trusted_device=True` when a download signs in on
     a trusted device and, with no terminal, exits 6 at a challenge
     instead of waiting. `wealthdb refresh --unattended` then runs it.
   - `wealthdb refresh` asks a source with no data yet for its whole
     history (`download --lookback all`, 30 years). Years the source no
     longer serves must not fail that run. Test it with a source that
     refuses them.
   - collector.py says `first_run_minutes` when that first download can
     take a quarter of an hour or longer.
   - A `then` line of setup.txt names a command that has to run between
     the first sign-in and the first download. Most collectors have
     none.

   Errors and logs:
   - A Playwright error repeats the request headers.
     cli.configure_logging guards what the process prints. An error
     written anywhere else (a manifest, a capture) goes through
     debugcap.safe_error.
4. **load** — bronze → SQLite silver (JSON1 payloads), migrations,
   through the kit's load frame (collectorkit.loader; collectors/README.md,
   "load.py — silver"): re-load is a clean no-op, and --force rebuilds
   from all bronze beside the old silver. Add the standing test
   collectorkit.incremental.check. Unit tests on synthetic fixtures
   only (synthesize values from scratch — never transform real ones;
   placeholder patterns per root AGENTS.md §4). A Docker collector's
   tests also run inside its release image, with nothing mounted and
   no network (collectors/README.md, "Release images"), so they read
   only the files git tracks in the collector's folder. The ledger
   source is whatever the capture proves richest — the SPA's own JSON
   usually supersedes CSV/HTML exports; check before writing a parser.
   Key rows on the source's most stable identifier (immutable id, legal
   name — display labels churn); synthesize deterministic ids where the
   source offers none; snapshot timestamps carry the source's as-of
   time, never fetch time; amounts are signed per the fleet convention
   from day one. Every cost-basis figure the source prints gets a
   column, and lots go into the shared lot tables
   (collectors/README.md, "load.py — silver").

   Rules of the load, each with its test:
   - Runs load in any order. A row is replaced only by a run as new as
     the one that wrote it, or newer. Test: call
     collectorkit.incremental.check a second time, with the runs
     newest first.
   - No figure passes through a float. Read bronze JSON with
     parse_float=Decimal. Test: a JSON number with more digits than a
     float holds reaches silver with every digit.
   - A per-account file holds that account's rows only. The load
     checks the account each row names, and stops at a row of another
     account. Test: a file with one such row stops the load.
   - Silver tells "not read" from "none". A run that could not read a
     listing says so in a flag on the account's row: 1 for read, 0 for
     not read. Test: such a run loads, and the flag is 0.
   - An event between two accounts in scope is a row for each, keyed
     with the account and signed from that account's side. Test: a
     transfer between two accounts loads as two rows of opposite
     sign.
   - A run loads whole or not at all. In a run the load takes
     (collectors/README.md, "run.json status lifecycle"), a file that
     is missing, unreadable or of the wrong shape stops the load, with
     a message that names the run. Test: each damage stops the load,
     and silver stays as it was.
   - Until the collector's first commit is pushed, a schema change
     edits 0001_initial.sql in place. The phase report then tells the
     user to rebuild the real silver with load --force. After that
     push, every schema change is a new numbered migration.
5. **Statement backfill** (conditional — build only if the measured
   history floors say the transaction export is date-capped while
   statements reach further back). If built: parse the text
   collectorkit.extract extracts (`extract.cached(extract.pdftotext_layout,
   …)`); the parser imports collectorkit.words, never extract. Gate
   every import on beginning + Σ == ending reconciliation with
   collectorkit.statement's checks (skip and log what does not
   reconcile — never import a mis-parse); import only rows strictly
   older than the export seam (the oldest row the transaction export
   reaches, collectorkit.channels; the chase collector's DESIGN.md
   documents the reference implementation); attribute multi-product statements per
   segment by balance chaining, stopping on ambiguity, never guessing.
   Where neither reaches far enough, a document the bank prints on
   request can: raiffeisen_at stitches such listings from `supplied/`
   beside the live history (its DESIGN.md §I).
6. **Gold adapter** — wealthdb/internal/silver/<name>/ modeled on the
   newest comparable adapter (contract: wealthdb/docs/DESIGN.md §6):
   the Connection interface, one silver.Source registered from
   adapter.go's init with its ReturnsPolicy and the kind's other facts
   (DESIGN.md §6.3), the import in wealthdb/internal/silver/all (a new
   kind needs no gold migration: a load accepts any registered kind; a
   gold guard test fails when a registered kind has no policy).
   The Source also states its collector in `Collectors`, a
   `silver.Collector`. It gives the name, display name, group, what
   it covers and the silver files, and `Start` when the verb that
   starts collecting is not `login`. `wealthdb config` offers that
   list. `wealthdb refresh` builds the command that starts a collector
   from `Start`. `Asks` is what the first run asks of a person, in a few
   words, when that is more than a sign-in. `Public` says the download
   needs no account and no key. make test-wealthdb fails while a
   collector with a wrapper is in no adapter's list. That check is
   red from the scaffold until this phase, and a pull request waits
   for it.
   A deposit or card source declares a `bank.Source`
   (wealthdb/internal/silver/bank) instead of an adapter of its own.
   The change number and window are a `silver.Clock` (`silver.LoadClock`
   for a silver that records its dumps). Tables and columns a later
   silver schema adds are `silver.Optional`. Add fixture tests and a
   canonical golden file (`silvertest.Golden`; `-update-canonical`
   rewrites it).
   Map accounts and transactions into the canonical
   enums; unrecognized values fall through to `other` with the raw
   value in payload. Never fail the load. wealthdb/docs/DESIGN.md
   §6.8 states the rule and its departures.

   Rules of the adapter, each with its test:
   - An account's positions and cash from one run are emitted together
     or not at all. A run that did not read the positions, or cannot
     value them, emits neither, and gold carries the last holdings
     (wealthdb/docs/DESIGN.md §10.7). Test: a run with cash and no
     positions read emits no cash balance.
   - Each market value has a known instant and a known price: a close,
     a live quote or an extended-hours trade. A comment in the adapter
     states both. Where the instant is older than the snapshot, set
     ValuedAt. For a close, use the last regular-session point of the
     source's own series. Put no market calendar in code. Test: a
     value marked at the close carries that point's instant in
     ValuedAt.
   - A stated figure is used only for what it is stated for. A cost
     basis stated for another quantity than the one held is not the
     position's basis. Derive the basis from figures the source states
     for the quantity held (that quantity times the average cost), and
     stamp it derived (canonical.BasisDerived). Test: such a position
     comes out stamped derived.
   - The clock's ledger ranges and Transactions read rows through one
     shared filter, kept in one constant. Test: a pending row moves
     neither end of the range.
   - Every instrument id a position or a transaction names has an
     instrument record, a minimal one where the listing gave none.
     Test: the golden file holds a record for every id it names.
   - Add the collector to every tracked file that lists collectors.
     Run git grep -il for the sibling's name, and again for its
     display name, outside the sibling's own folders. Each file found
     gets the new collector, or the phase report says why not.

   Validation gate, run by the user:
   1. rebuild the engine (make build-wealthdb);
   2. add the new source with `wealthdb config`, which offers the
      collector once the adapter states it, or by hand in the private
      wealthdb.cfg (per-deployment config, never committed; schema in
      wealthdb/docs/DESIGN.md §5);
   3. run the gold load plus a holdings/transactions report against
      the real silver, and paste the output.
   The gate passes when that output reconciles against the source's
   own UI and shows no unexpected `other` fallthroughs. For each
   market value in that output, say which instant and which price it
   carries, and compare it with the UI figure of the same kind.
   Returns need valuations on two days. A gate on the first day checks
   holdings, cost and transactions. The returns check follows the next
   download.
7. **Review** — after the validation gate and before sign-off. A fresh
   session or sub-agent reviews the collector. It gets the code, this
   file, the collector's docs and the output of the validation gate.
   It does not get the build session's summary. It reads and reports.
   It edits nothing and starts no live session. One pass per area:
   - sign-in and fetch;
   - load;
   - gold adapter;
   - docs.

   Each pass answers the questions of its area in "The review
   checklist" (NEW-COLLECTOR-PROMPT.md). For each question it names
   the code and the test that settle it, or it reports a finding.
   Then, in the build session:
   - fix each finding, with a test that fails without the fix;
   - look for each finding in the template sibling, and fix it there
     in the same commit;
   - run make test, make lint and the privacy review;
   - fold the fixes into the collector's commit while it is unpushed;
   - list for the user each fix that changes what a sign-in or a
     download sends, with the live command that checks it.

   The build is done when every finding is fixed, or the user has
   ruled on it.

## Working rules (non-negotiable)

- NEVER start a live session unprompted. Logins fire real 2FA at the
  user's device, and repeated attempts trip fraud lockouts (repeated
  rapid logins at one provider can trigger a soft block).
  Every live run is explicitly requested with the user present.
  Treat each failed login as a burned experiment: diagnose from
  captures, respect multi-hour cooldowns, never fire logins in quick
  succession. Use long timeouts (1h+) whenever waiting on the user.
- Structure every live handoff as: the exact command for the user's
  own terminal + what to have ready (phone) + what success looks like
  + "paste the output". Escalate cheap-to-expensive: login --check
  and download --dry-run before a real run, the full backfill last,
  and a --fresh run to validate the untrusted-device path before
  sign-off.
- Interactive prompts read stdin and need a real TTY — the docker
  wrapper passes stdin only when stdin and stdout are both TTYs.
  Verify early, or hand the command to the user. (A pure
  push-approval flow may need no stdin at all — confirm it.)
- Iterate cheap: when the user lends a session, hold it
  (session-holder pattern — watch a trigger file, importlib.reload
  bind-mounted code against the live page) instead of paying a 2FA
  per probe. The holder must exercise the production code paths, not
  re-implementations.
- When a control will not click or a wait hangs, capture ground truth
  (frame DOM + shadow-skeleton dumps) before the second guess.
- No PII in tracked files — including the account roster/composition
  prose trap (root AGENTS.md §4): scope is stated as account kinds,
  never as what the login was observed to hold. Synthetic fixtures
  and placeholders only, format-valid and obviously fake. Sweep
  source, fixtures, docstrings, docs AND the drafted commit message
  before git add — and mind grep's exit codes in && chains. The hooks
  run the mechanical check (shared/pii) on every commit; never bypass
  one. It cannot read prose, so the privacy review below still runs.
- Once the collector's silver exists, compare each commit with it
  before git add. A script reads the ids, names and figures the silver
  holds, and searches the added lines and the drafted commit message
  for each one. It prints the file and line of a match, never the
  value. No value may match. A short or round figure can match by
  chance: read that line and decide. The hook and the watchlist hold
  ids and names, so a real balance or quantity typed as an example
  value passes both.
- A command that prints real data for the agent to read masks the
  identifiers inside the query (SQL substr, a slice in Python). A
  filter after the command (| sed) prints the raw value whenever the
  filter fails.
- Tests green (make test-<name>) and make lint clean before every
  commit; a refactor pass
  (dead code, stale comments, comments encoding disproven theories)
  before milestone commits; squash to milestone commits with tight
  WHAT-level messages carrying no user data; never git push.
- A commit bound for a pull request carries its author's sign-off
  (git commit -s; CONTRIBUTING.md). The sign-off is the user's own
  certification, so the agent adds it only when the user says so.
- Keep DESIGN.md and AGENTS.md current in the same commit as each
  change: record each live-run root cause as a fleet lesson, and
  correct the allow/forbid surface when discovery reclassifies a
  surface.
- End every phase with: commit + the privacy review over the phase's
  commits (.claude/skills/wealthdb-pii-review/SKILL.md) + docs
  updated + a numbered list of exactly what is needed from the user
  next. Leave genuine judgment calls to the user, stated with a
  default.
- The phase report lists the phase's rules from this prompt, one per
  line, each with the test or the command that proves it. A rule with
  no test is reported as open, not as done.

Start with phase 1 (scaffold + AGENTS.md + DESIGN.md skeleton), then
stop and ask for the first explore session to be run.
```

## Writing the "knowns" section

The single highest-leverage part of the template. Spend thirty minutes
in the bank's UI before the authoring interview and note what the
login asks for, which 2FA factor fires, what export buttons exist, how
far back statements go, and anything idiosyncratic about the login
screen — the answers land here whether typed directly or elicited by
the authoring agent's questions. Frame every item as *verify, do not re-derive*: the agent
treats each as a hypothesis, and explore confirms or refutes it. Both
outcomes are wins — a confirmed known skips discovery; a refuted one
gets corrected for free, and can drop a whole phase whose premise
was false. What no prompt can know (an unusual login control, an
undocumented endpoint) surfaces during explore; the user's eyes on
the live UI can catch what captures miss. Narrating observations
back in prose — and wandering off-script — can surface load-bearing
endpoints that no scripted walk would visit.

## The user protocol

The division of labor is strict: the agent writes and tests code
offline; the user runs everything that touches the live bank. Live
sessions are the scarce resource the whole process is shaped around.

**Explore sessions.** `explore` is a wrapper verb on the collectors
that ship a discovery harness (`collectors/<name>/<name> explore`);
the wrapper forwards a VNC port (5900–6000, announced at start).
Either side may start the container — it carries no credentials until
the user types them — and the agent hands over the VNC address plus
a scripted walk (which screens to visit, which controls never to
click). The user signs in and drives —
credentials and 2FA are always submitted by the human; the harness
only pre-fills and records. Closing the browser ends the capture. Run
the short second pass without `--fresh` when asked: whether 2FA fires
again is the single measurement that decides the collector's verb
architecture.

**Live validation.** Run the exact command the agent hands over, in a
real terminal, with the 2FA device at hand, and paste the full output
— tracebacks included — back into the chat. Pasted terminal output is
the primary debugging channel; `--debug` captures (DOM snapshots,
screenshots) land under the collector's debug directory (default
`~/.cache/wealthdb/debug/<name>`) for the agent to read afterwards —
those captures carry real response bodies, so the directory is
sensitive and nothing derived from it lands in a tracked file
unstripped. Approve pushes when the script announces them;
relay OTP codes promptly (they expire in minutes). After a rate-limit
stall, the user waits a few hours and times the single confirming
retry. The agent verifies success from artifacts rather than burning
another login.

**The review.** After the validation gate, a fresh reviewer reads the
collector: another session or a sub-agent that has the code, this
file, the collector's docs and the gate's output, and no summary from
the build. It answers [the review checklist](#the-review-checklist)
and reports its findings. It runs nothing live. The agent fixes each
finding with a test and folds the fixes into the unpushed commits. A
fix that changes what a sign-in or a download sends comes back to the
user as one more live command to run.

**Decisions the user keeps.** Scope (which account kinds), a call the
app itself never makes, the verb split and runtime tier the agent
proposes from explore evidence, a dry run that signs in, the
backfill go/no-go, anything with destructive semantics, and every
change to the private `wealthdb.cfg` or the real gold store. The agent
proposes with a stated default and waits. Conversely, the agent may,
without asking, read code and captures and run `login --check` and unit
tests. A `download --dry-run` is allowed only where it walks an existing
session and cannot sign in (root [AGENTS.md](AGENTS.md) §2).

**The watchlist and the push.** A build writes code with real captures
in view, and that is how private data reaches a repository. Three steps
keep it out:

- After the first explore session, the user adds the new login's
  account numbers and the names it shows to
  `~/.config/wealthdb-pii/curated.txt`, by hand. From then on, every
  commit the agent makes is checked against them. Once the source loads
  into gold, `python3 shared/pii/watchlist.py` adds what the data holds.
- The watchlist holds identifiers and names. It holds no balance and no
  quantity. So once the collector's silver exists, the agent compares
  each commit with that silver before it stages anything.
- The user pushes, never the agent. Before a push, the agent runs the
  privacy review
  ([.claude/skills/wealthdb-pii-review/SKILL.md](.claude/skills/wealthdb-pii-review/SKILL.md))
  over the unpushed commits and reports its findings.

**Lending a session.** The user may explicitly lend an authenticated
session to the agent for bounded iteration ("iterate on download
until the exports work"). The lend is a per-task grant, not a
default — absent it, the no-unprompted-live-sessions rule stands. The
session-holder pattern makes lending cheap: one login, then the agent
hot-reloads code against the held page. Anything needing fresh
authentication queues for the user's return.

**Concurrent builds.** One collector per agent session. When several
collector sessions run at once, the user is the lock manager for the
shared gold-layer code: explicit freeze/unfreeze messages, each agent
staging only its own collector's files.

## The review checklist

The review phase of the template asks these questions. The reviewer
answers each one with the code and the test that settle it, or with a
finding. Each question says what a pass looks like.

**Sign-in and fetch**

1. Can any path send an authenticated request between a submit and
   the end of the challenge? Count token probes. Pass: none can.
2. Is the token a run uses the one whose probe succeeded? Pass: the
   wait returns it.
3. What happens when a probe cannot tell (a network error, a 5xx)?
   Pass: the run tries again, then stops and submits nothing.
4. Can `login --check` or `download --dry-run` sign in or fire a
   challenge, in any verb or mode, a `vnc-login` run included? Pass:
   neither can. The one exception is a sign-in that the collector's
   AGENTS.md states (root [AGENTS.md](AGENTS.md) §2).
5. For every listing: what happens on a failed page, on an answer
   without its result list, and on a next page that is not followed?
   Pass: the run is short, and no file is written for that listing.
6. For every URL taken from a response: are the scheme, the host, the
   path and the account checked before a credential goes out? Pass:
   all four.
7. What happens when the roster has rows and the scope filter matches
   none, or when the roster names a second page? Pass: the run fails.
8. Does every call the collector makes appear in the allow list of its
   AGENTS.md? Pass: every one.

**Load**

9. Load two runs newest first. Is the silver the same as oldest first?
   Pass: the same.
10. Does any figure pass through a float? Pass: none. JSON is read
    with `parse_float=Decimal`.
11. Does each per-account file hold only that account's rows, and what
    happens if not? Pass: the load checks, and stops.
12. Can one event belong to two accounts in scope? Pass: a row for
    each, keyed with the account and signed from its side.
13. What happens with a `run.json` that cannot be read, or with a file
    of a complete run that is missing or unreadable? Pass: the load
    stops with a message that names the run. Half a run never loads.
14. Does silver tell "not read" from "none"? Pass: a flag or a missing
    row says which.

**Gold adapter**

15. A run read an account's cash and not its positions. What does the
    adapter emit? Pass: neither positions nor cash.
16. At which instant and price is each market value? Pass: a comment
    in the adapter states both, and `ValuedAt` is set where the
    instant is older than the snapshot.
17. Is each stated figure used only for what it is stated for? Pass: a
    basis stated for another quantity is not the position's basis.
18. Do the clock's ledger ranges and `Transactions` use one filter?
    Pass: one shared constant.
19. Does every instrument id a position or a transaction names get an
    instrument record? Pass: every one.
20. Does the output of the validation gate show an unexpected `other`?
    Pass: none.

**Docs**

21. Does the README claim only what the collector reads today? Pass:
    nothing planned is stated as read.
22. Does DESIGN.md match the code for every rule above? Pass: no
    sentence describes an earlier design.
23. Does any sentence state what a real login holds, or how many?
    Pass: none.
24. Is the collector in every file that lists collectors? Pass: every
    one, or a reason.

**Every finding**

25. Does the template sibling have the same weakness? Pass: checked,
    and fixed there in the same commit.

## Fleet lessons

The distilled scar tissue of the existing fleet. The kickoff template
compresses these into rules; this section records them with their
reasons, grouped by theme. Several were hit repeatedly *after* being
written down as prose warnings — which is why the template states them
as hard rules rather than advice.

### Authentication and sessions

- **Authenticate on proof of a working credential, never on the URL.**
  SPAs serve the same URL logged-out and logged-in, so a check on the
  URL declares victory on a pre-login shell and scrapes nothing.
  The only trustworthy signal is a cheap read-only authenticated
  request succeeding. Harvest tokens from two independent places
  (request headers and the token response body) so one dropped browser
  event cannot lose them.
- **Never touch an authenticated-only endpoint mid-challenge.** A login
  loop that probes an authenticated-only endpoint for progress can
  invalidate the challenge server-side during the login→2FA
  transition: the SMS is sent and the UI freezes. Gate such a probe
  onto post-login routes only.
- **A token probe is an authenticated request.** The two lessons above
  meet at the probe. A profile can still hold the last session's token
  when a sign-in starts. A probe of that token while the challenge is
  open is the forbidden request. Three rules follow:
  - Before each submit (the form, each code), drop every token seen so
    far, the stored one included. Only a token the app mints after the
    submit is probed.
  - A wait returns the token whose probe succeeded. A wait that ends
    on "a probe passed" and then reads "the current token" can return
    another one: a new candidate can arrive in between.
  - A probe with no verdict (a network error, a 5xx) is tried again.
    If no verdict comes before the timeout, the run stops and submits
    nothing. A run that falls through to the sign-in form spends a
    challenge on an outage.
- **Session persistence and device trust are independent axes.**
  Measure both (close the browser, rerun without `--fresh`). Trust
  that persists while the session cookie dies means a separate `login`
  verb; 2FA-on-every-login means login folds into `download` with one
  browser lifetime per run. A profile directory on disk is not a live
  session — several banks invalidate server-side the moment the
  browser exits, so `login --check` can honestly report dead right
  after a successful run.
- **First logins on a fresh profile may offer different 2FA factors**
  than later ones (unrecognized-device paths). Validate the untrusted
  path deliberately with `--fresh`, not by waiting for natural expiry.
  `--fresh` wipes the profile. That is the fleet convention for every
  verb that offers it.
- **No cleverness in auth flows.** Submit exactly what the human
  entered, surface the provider's own error text verbatim, fail fast.
  Guessed provider policy (code lifetimes, reuse, prefixes) is
  unverifiable and every "clever" retry design has been rejected.
- **A sign-in form is submitted once.** A click can raise after it
  went out, when the page navigates under it. A fallback that then
  presses Enter submits a second time: a second push or code, and one
  step closer to a lockout. `collectorkit.loginform.submit_once` chooses
  the control before acting and makes one gesture. When that gesture
  raises, look for the challenge before calling it a failure.
- **An error can carry the credential.** An error from Playwright's
  request API prints a call log that repeats the request headers: the
  bearer, the API key, the whole cookie jar. One uncaught error in a
  data call puts them on the terminal and in every log a scheduler
  keeps. `cli.configure_logging` guards what the process prints (an
  error that ends it, one a log line carries); an error written to a
  manifest or a capture goes through `debugcap.safe_error`.
- **A URL in a response is input.** Rows carry links: a next page, a
  resource of the account, a document's download call, a presigned
  file link. Before a credential goes to one, check four things:
  https, the exact host, the expected path, and that the path names
  the account being read. Refuse a URL with a user part, a backslash,
  a space or a control character: two URL parsers can disagree about
  its host. A file link is fetched without the credential, and only
  from the storage host the source uses. A link that fails a check
  makes the listing short.
- **A probe has three answers.** `login --check` says alive, dead, or
  that it could not tell (exit 3): no network, a site outage, a browser
  that did not start. An outage reported as a dead session sends a
  person to sign in for nothing. A probe signs in nowhere, unless nothing short of a sign-in tells
  whether the credentials work. Then it may submit the sign-in form on a
  trusted device, as long as it sends no code and fires no challenge
  (root AGENTS.md §2).
- **The check answers one question: does the next download need a
  person?** An app can sign itself out while its last token still
  reads the API. A check that probes that token says alive, and the
  next download fires a challenge. Where the app's own state decides
  what the next run does, the check reads that state first: where the
  sign-in form shows, the session is dead.
- **A rule about signing in holds in every mode.** A dry run that
  never signs in needs its guard on every path that reaches the
  sign-in code. The terminal 2FA path and the `vnc-login` path are two
  paths, and a guard on one leaves the other open. Test each mode with
  no session: no form is submitted.

### Browser mechanics

- **The pinned browser stack drops Playwright events across login
  navigations.** A watcher built on `.on(...)` callbacks alone will
  silently hang out the full MFA timeout. Every event dependency needs
  a poll-based twin (route markers, DOM reads), and every wait must
  pump the event loop (`page.wait_for_timeout`, never a bare
  `time.sleep` — sync-Playwright callbacks only fire inside Playwright
  calls). Anything *displayed* to the user — a 2FA comparison code —
  is read from the DOM, never from a network event.
- **A response watcher must match the METHOD, not just the URL.** Any
  endpoint an SPA calls cross-origin is preceded by a CORS **preflight** to
  the same URL, and that `OPTIONS` answers `200` with an EMPTY BODY about a
  second before the real response. A watcher keyed on the URL alone reads
  the preflight as the outcome, and what that costs depends only on where
  it sits: it can report a sign-in refusal the provider never made,
  declare a *successful* login, or sit on a document download, where the
  empty body decodes to no file and fails every row. This is the
  response-side twin of "authenticate on a read, never on a URL" — an
  OPTIONS response is never an outcome.
- **Web components need the real inner control.** Zero-box hosts with
  open shadow roots ignore native `.click()`, dispatched events,
  keyboard, and coordinate clicks; the working click is a real
  Playwright role locator on the rendered inner element (Playwright
  pierces open shadow). When a click mysteriously no-ops, dump the
  frame DOM and shadow skeleton *first* — one ground-truth dump has
  repeatedly settled what ten blind live attempts could not.
- **Login forms hide in iframes, next to decoys** (password-manager
  autofill dictionaries, hidden template duplicates). Fill helpers
  must be frame-aware and origin-gated so credentials never touch a
  third-party frame; pick the candidate that actually renders.
- **Disable the browser password manager before pre-filling** (the
  shared launch helpers in `collectorkit.launch` do this) — a saved
  credential autofills on top of the programmatic fill and doubles the
  field. Fill once, read back to verify; clear OTP fields before any
  retry, or the new code appends to the rejected one.
- **Selectors: stable ids, test-ids, ARIA roles, or class-name
  *prefixes* — never display text (mandatory for non-English UIs) and
  never a full CSS-modules hash** (build hashes rotate on redeploy;
  match the stable prefix). Centralize selectors and routes in one
  module and date observed rot in DESIGN.md.

### Bot defense

- **Escalate a known ladder, and record each rung's result empirically
  — even when the answer is "none".** Vanilla Chromium → Camoufox →
  Camoufox + humanize/geoip + one VNC-seeded human login to plant the
  vendor trust cookie → BYO cookie (the human signs into a stock,
  un-instrumented browser and the tool lifts the session). Akamai-class
  defenses block vanilla Chromium outright at credential submit;
  score-based invisible challenges can flag an automation fingerprint
  with no puzzle to solve, making BYO cookie the only escape.
- **Check which endpoints carry the sensor headers.** Bot defense
  often rides only the login endpoints; data calls need just
  cookie/CSRF — which licenses the browser-for-login + REST
  architecture and much simpler downloads. A bot manager that also
  watches the data API can tell Playwright's request API from the
  browser (another client, another TLS fingerprint) and answer by
  blocking sign-in. There, reads run as `fetch` inside the page,
  through the browser's own network stack.
- **Pace bulk reads like a person.** Many small reads (one table per
  position, say) go a few seconds apart, with a cap per run; an index
  of what is fetched carries the rest to the next run. fidelity-web's
  lot step is the reference (its DESIGN.md §8.3.1).
- **Logins are budgeted.** Banks rate-limit: a handful of rapid
  attempts can trigger multi-hour fraud holds (pushes silently stop
  arriving; logins stall before the challenge), and a handful of
  sign-ins in a short window can provoke a captcha. Recognize the tell,
  stop unprompted, and let the user time the single retry. Captcha
  reputation typically accrues per account, not per session —
  parallelism does not scale past the gate, and it decays only with
  idle time. **Count the sign-ins a routine run costs**: a `login` →
  `download` pair is two. `wealthdb refresh` runs the start verb and
  then the download of every collector whose download signs in. Where
  both sign in, the budget goes twice as fast as it looks.
- **A step-up is not one thing.** A logon response saying "more is
  required" may mean an OTP, a push — or a captcha, which no terminal
  can answer. A CLI 2FA drive must recognize the ones it cannot drive
  and stop with the verb that can, instead of timing out against UI
  that will never render. The same holds when no challenge screen
  appears at all: say so and stop. A push announced without its
  screen, or without its comparison code, asks a person to approve
  something they cannot check.

### Bronze, silver, and data contracts

- **Prefer the SPA's own JSON/GraphQL over CSV/HTML exports** — the
  export is often a lossy client-side rendering of the JSON. When
  several export formats exist, compare them before choosing; formats
  split the useful fields (one carries the stable row id, another the
  running balance — capture both and join in silver). Where the SPA
  signs its requests, drive the real UI and read the SPA's own
  responses instead of replaying endpoints.
- **A tiled overview is not an enumeration.** Where a source offers both
  a rendered overview and a roster endpoint, take the roster: an
  overview tiles what its layout chose to show, which can be a strict
  subset of what the login holds, and a collector keyed on those anchors
  under-collects **silently** — no error, no gap, just fewer accounts
  than exist. A hand-driven capture that records the roster response
  beside the page that listed a fraction of it shows the gap.
- **A short answer is not an empty one.** A token lapses in the middle
  of a long backfill; a roster page comes back wrong; a listing call
  fails. Each ends the run or marks it short (exit 4). None is written
  down as "nothing there":
  - a 401 or 403 on a data call is the end of the credential;
  - a listing that failed leaves no file, never an empty one;
  - an answer without its result list is a failed page, not an empty
    listing;
  - a next-page link the collector does not follow (another host,
    http, a relative link) makes the listing short. It is not the end
    of the listing;
  - a feed kept as served, with no paging code, is short when its
    answer names another page (a `next` link, a cursor);
  - a per-row detail call that fails makes the run short. The source's
    own "none" answer, such as a 404, does not;
  - a roster that names a second page fails the run. So does a roster
    with rows of which the scope filter matched none: the label the
    filter reads may have changed.

  A roster that fell short of the count it declares is the costly
  case. A bank source's listing reads in gold as the whole roster, so
  every account it leaves out is ended (wealthdb/docs/DESIGN.md §6.4).
- **An account's holdings go to gold together or not at all.** Gold
  carries an account's last holdings forward. A later snapshot that
  states the account's cash and none of its positions reads as a sale
  of every one (wealthdb/docs/DESIGN.md §10.7). So a run that emits an
  account's cash without its positions ends those positions. Silver
  records, per run and account, whether the positions were read: "not
  read" is never stored as "none held". The adapter emits positions
  and cash only for a run that read both and can value them.
  Otherwise it emits neither.
- **Cap captured response bodies generously.** A body truncated at a
  round number loses its tail, and the tail of a ledger response is
  exactly what says how far the history reaches — the one measurement
  that decides whether a backfill phase exists.
- **Key on the most stable identifier the source offers** (immutable
  id, legal name) — display names churn over a multi-year horizon and
  mutable-label keys have caused double-counts. Never derive ids from
  bytes the source regenerates per download (re-rendered PDFs defeat
  byte-level dedup; dedupe on logical identity). Synthesize
  deterministic ids where the source has none, from a row's content,
  never its position: rows that share a timestamp can come back in
  another order.
- **Sign amounts from the account's side.** An API's direction word
  (pull or push, debit or credit) is relative to the party that
  started the transfer. Decide in or out from the side of the transfer
  the account is on. A transfer between two accounts in scope is a row
  for each, keyed with the account. Gold keys a transaction by source
  and id, so the adapter gives the two rows distinct ids.
- **A file can hold another account's rows.** A listing asked for one
  account can answer with rows of another: a shared feed, a filter the
  API ignores. In gold those rows count twice. The download keeps the
  account's own rows. The load checks the account each row names, and
  stops at a row of another account.
- **No figure passes through a float.** `json.load` reads a JSON
  number as a float, and writing it back changes its digits. Read
  bronze JSON with `parse_float=Decimal`. A figure the API serves as a
  string keeps its digits as served, however many.
- **Temporal semantics: snapshot timestamps carry the source's as-of
  time, never fetch time.** Never let a sparse event stream (monthly
  documents, mortgages) mint its own snapshot instants in a
  latest-snapshot-wins world — anchor to existing snapshot dates. A
  source that dates a report by the business day it covers delivers
  rows dated before the previous dump, so the gold adapter's change
  window must reach back to them.
- **A market value has an instant and a price.** A headline value can
  carry the latest trade of any session. After the close it is then an
  extended-hours price, while other sources mark the same holding at
  the close. Find out which one a figure is, and set the valuation
  instant (`ValuedAt`) where it is older than the snapshot. For a
  close, take the last regular-session point of the source's own
  series. Fall back to the live figure where the account moved after
  that point (a transfer, a fill, a dividend). Put no market calendar
  in code: time zones, holidays and early closes make it wrong. A
  match with the source's UI proves the figure, not its kind: at the
  validation gate, name the instant and the price of each value.
- **A stated figure counts for what it is stated for.** A cost basis
  comes with the quantity it covers. Where that quantity is not the
  quantity held, the figure is not the position's basis. Derive the
  basis from figures the source states for the quantity held, and
  stamp it derived.
- **The clock and the transactions share one filter.** The adapter's
  ledger range and its `Transactions` must count the same rows. A
  range over every row lets a pending dividend or an unfilled order
  move the end of the ledger past the last real transaction. Keep the
  filter in one constant that both read.
- **Reconciliation is the import gate** for statement parsing:
  beginning + Σ == ending, per segment for multi-product statements,
  with balance-chained attribution that stops on ambiguity. A
  statement's holdings plus its cash should equal the account value it
  prints; a load that warns on a miss shows a parser gap before it
  reaches the returns. Parse every page of every PDF — never sample.
  Validate extraction with non-NULL counts; re-derive every regex
  after changing text normalization.
- **Measure each channel's reach early** (export floor vs statement
  archive floor) — the comparison decides whether a backfill phase
  exists at all, in either direction.
- **Idempotency and self-healing:** re-load is a clean no-op; derived
  rows carry their document and are re-derived per parser generation
  (collectorkit.derivations), so a parser change re-derives its own
  scope and a routine load derives nothing. Runs loaded one at a time
  must build the silver of one `load --force`
  (collectorkit.incremental). A run can also load after a newer one: a
  late copy, a restored backup. A row is replaced only by a run as new
  as the one that wrote it, or newer. Test it with the same check, the
  runs newest first. Destructive loaders validate their input
  before touching existing output, and a windowed replace deletes only
  the span the input covers, not the span that was asked for. Mark
  each parsed document, not just its rows
  (`derivations.record_derivation`, with a row count of 0 for one that
  yields nothing): such a document is otherwise parsed again on every
  load.
- **Private-market portals differ from banks:** no transaction feed
  (synthesize a balanced double-entry ledger on the custody account —
  each event nets to zero, and the deposit/withdrawal boundary legs are
  the flows the returns policy counts; a separate sentinel account is
  invisible to the value spine), sparse event-dated valuations
  (changes-only, at-most-daily;
  forward-fill in gold; never extrapolate a valuation backward), and
  documents that vanish (portals purge after exits — archive early,
  content-addressed). Expect permanent per-holding authorization
  boundaries; gate on the portal's own access field rather than
  warning on every 403.

### Process hygiene

- **PII discipline is mechanical, not aspirational.** Synthetic values
  from the first draft in every tracked artifact — source, fixtures,
  docstrings, docs, and commit messages; sweep before `git add`, and
  remember `grep` exits 0 on a *match* in `&&` chains. Fixtures are
  synthesized from scratch (transforming real numbers leaks and
  corrupts), format-valid, and obviously fake. Scope prose states
  account *kinds*, never what a login was observed to hold. Tests
  never read real data directories. The agent never pushes. The
  hooks' check (shared/pii) and the watchlist catch identifiers and
  names. A real balance or quantity typed as an example value passes
  both, so each commit is also compared with the collector's own
  silver. Only a read catches the prose, so the privacy review
  ([.claude/skills/wealthdb-pii-review/SKILL.md](.claude/skills/wealthdb-pii-review/SKILL.md))
  ends every phase and comes before every push. A command that shows
  real data masks it inside the query: a filter after the command
  prints the raw value when the filter fails.
- **The CLI conventions table is binding** (collectors/README.md).
  Independently built collectors drift: four names for one timeout,
  three meanings of `--force`, flags that parse and do nothing.
  Unifying them afterwards costs a sweep across the whole fleet. Wire
  `collectorkit.cli.add_standard_args`/`resolve_standard`, take every
  spelling from the table, and wire every advertised flag or warn
  loudly. Help never starts a container or touches the network; zero
  arguments prints help, never runs the action.
- **Give every stage an exit-early path** (`login --check`,
  `--dry-run`, narrow `--lookback` windows) so iterating on one stage
  never re-pays the stages before it — and make `--dry-run` cover
  every scripted surface, or it cannot reproduce real failures.
- **Wrappers must be re-invocation-safe**: never evict a running
  container that may be hosting a live authenticated session.
- **Commit at milestones and squash.** Work messy, commit clean: one
  or two commits per collector milestone, tests green first, a
  refactor pass before each (dead code, stale comments — especially
  comments that still describe a disproven hypothesis), tight
  WHAT-level messages with no user data. Names are expensive to change
  after the first commit — settle the collector name, env prefix, and
  flag spellings before it.
- **Plan for site drift.** Expect a breaking portal change within
  weeks or months of the build (login form redesigns, minimum-browser
  gates, selector rot). The explore harness is the standing repair
  tool — keep it working forever, and make login failure paths
  self-diagnosing (print the page URL, title, and visible controls) so
  the next drift debugs itself from a pasted log. Print that
  UNCONDITIONALLY, not behind `--debug`: the run that hits the drift is
  rarely the one that thought to ask for a capture. Identifiers only,
  never element text — a challenge screen's labels carry the masked
  destination and the log gets pasted around.
- **Lists of collectors are kept by hand.** Many files name every
  collector: the root README, the roster table, the adapter imports,
  the wrapper goldens, the login-trap test, the lots policy table and
  the site's source cards. A test holds some of these lists and not
  others. `git grep -il` for the sibling's name and for its display
  name finds them: the site names a collector by its display name
  only.
- **A review finds what tests pass.** A collector can pass every test
  and the validation gate and still break rules of this file: the
  tests cover what the build thought of. A fresh reviewer with the
  code and a fixed list of questions finds the rest. Each finding gets
  a test, and a look in the template sibling.
- **A sibling is a template, not a proof.** A copied shape brings its
  weaknesses along. When a review finds one in the new collector, look
  for it in the sibling it came from, and fix it there too, in the
  same commit.
