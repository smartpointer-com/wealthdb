#!/usr/bin/env python3
"""
Prune non-complete dumps from the practice bronze tree.

Thin wrapper over :mod:`collectorkit.prune` (the shared, unit-tested
prune engine) with the practice collector's configuration. One category
is removed, across every timestamped run dir under ``--bronze-dir``:

* whole run dirs that are not complete dumps: ``run.json`` is missing
  (the download stopped before writing any manifest), or its ``status``
  is anything other than ``"complete"`` (an ``"in-progress"`` marker from
  a download that stopped or still runs). ``load`` skips such dirs, so
  removing one never changes silver.

Every file in a complete run dir is a ``load`` input (the ``run.json``
manifest and the bank's four CSV statements) and is never touched. A
download writes no debug artefact.

Completeness signal: the ``run.json`` ``status`` field
(``"in-progress"`` at run-dir creation, atomically overwritten with
``"complete"`` at the end). A readable manifest with no ``status`` key is
COMPLETE and kept. An unreadable or corrupt ``run.json`` is UNKNOWN and
never deleted.

An in-flight guard skips non-complete dumps written within
``--min-age-hours`` (default 1), keyed on the newest mtime in the dir.
``--dry-run`` prints the plan without removing anything. The only paths
ever deleted are whole non-complete run dirs; load inputs of complete
dumps, the silver ``practice.db`` and any other non-run entries at the
bronze root are never touched.

Usage:
    prune.py [--bronze-dir /data] [--dry-run] [--min-age-hours N]
"""

from __future__ import annotations

import sys

from collectorkit import prune

from collector import SPEC

CONFIG = prune.spec_config(SPEC)


def main(argv=None):
    return prune.main(CONFIG, argv, description=__doc__)


if __name__ == "__main__":
    sys.exit(main())
