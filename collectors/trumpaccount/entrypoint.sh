#!/bin/bash
# Container entrypoint. Dispatches a single positional subcommand to the
# corresponding Python under /app/.
#
# The app signs itself out after an idle spell (DESIGN.md §G), so `login`
# folds into `download` (except `login --check`, a read-only session
# probe). `download` is a one-shot in one Camoufox lifetime: it reuses a
# live session, or signs in with the SMS code typed at the terminal, then
# runs the REST fetch. `vnc-login` is the by-hand fallback. `load` builds
# the silver; `prune` is a pure file walk.

set -euo pipefail

# The verb engine, baked into the base image (shared/images/entrypoint-lib.sh).
# shellcheck source=/dev/null
source /opt/entrypoint-lib.sh

verb="${1:-help}"
[[ $# -gt 0 ]] && shift

case "$verb" in
    explore)   run vnc:explore explore.py -- "$@" ;;
    # One-shot: the stored session reused, or the form filled and the SMS
    # code read at the terminal, then the REST fetch. Headed Camoufox under
    # Xvfb, no VNC.
    download)  run xvfb login.py --cli-mfa --bronze-dir /data -- "$@" ;;
    # Fallback: the whole sign-in by hand over VNC, then the same fetch.
    vnc-login) run vnc:vnc-login login.py --no-cli-mfa --bronze-dir /data -- "$@" ;;
    login)
        # `login --check` is a read-only session probe under Xvfb (no
        # challenge). A bare `login` prints the notice and exits 0, so an
        # orchestrator's login → download → load never trips on it.
        login_folds xvfb login.py -- "$@"
        cat >&2 <<'EOF'
trumpaccount: 'login' folds into 'download', which signs in only when no session is alive (DESIGN.md §G).
  Run 'download' (sign-in when needed + fetch), or 'login --check' to probe the session.
EOF
        ;;
    load)      run plain load.py --bronze-dir /data -- "$@" ;;
    prune|sh|bash) entrypoint_common "$verb" "$@" ;;
    help|--help|-h)
        cat <<'EOF'
trumpaccount container

Usage:
  <wrapper> <subcommand> [args...]

Subcommands:
  explore     Discovery harness: Camoufox over VNC + HAR/network log/click
              log/DOM snapshots/response bodies under /debug. See
              DESIGN.md §2-§3.
  download    Reuse the stored session, or sign in with the SMS code typed
              at the terminal, then fetch the 530A accounts (orders,
              positions, dividends, transfers, the value series and the
              document PDFs) into a UTC-stamped bronze run dir under /data.
              Without a terminal and without a session it exits 6, and
              nothing is submitted. --no-documents skips the PDFs;
              --dry-run reads the account list only and never signs in.
  vnc-login   Fallback for download: expose VNC and do the sign-in by
              hand, then fetch.
  login       Folds into download, which signs in only without a live
              session. 'login --check' probes the session read-only
              (exit 0 alive / 1 none / 3 no verdict; no challenge).
  load        Ingest bronze into the SQLite silver (accounts, positions,
              the value series, orders, dividends, transfers, documents,
              and the figures of each monthly statement). --force
              rebuilds from all bronze.
  prune       Delete non-complete dumps from the bronze tree. --dry-run
              prints the plan. Usually run host-side via the wrapper.
  sh|bash     Open an interactive shell.
  help        Show this message.

Run "<wrapper> <subcommand> --help" for subcommand flags.
EOF
        ;;
    *) exec "$verb" "$@" ;;
esac
