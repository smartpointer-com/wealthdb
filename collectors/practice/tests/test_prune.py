"""
Unit tests for the practice collector's prune.py.

A practice run writes no debug artefact: every file in a complete run dir
is a load input. The shared engine's own suite
(shared/collectorkit/tests/test_prune.py) covers the age guard, symlinks,
corrupt manifests and --dry-run. These tests cover what the practice
PruneConfig decides, over run dirs that download.py wrote.
"""

from __future__ import annotations

import json
import os
import time

import prune
from conftest import RUN

STALE_S = 3 * 3600                    # comfortably past the 1h default


def _age(run_dir) -> None:
    t = time.time() - STALE_S
    for p in [*run_dir.rglob("*"), run_dir]:
        os.utime(p, (t, t), follow_symlinks=False)


def _unfinish(run_dir) -> None:
    manifest = json.loads((run_dir / "run.json").read_text())
    manifest["status"] = "in-progress"
    (run_dir / "run.json").write_text(json.dumps(manifest))


def test_a_complete_run_is_kept_whole(fetch):
    assert fetch(RUN) == 0
    before = sorted(p.name for p in (fetch.bronze / RUN).iterdir())
    _age(fetch.bronze / RUN)
    assert prune.main(["--bronze-dir", str(fetch.bronze)]) == 0
    assert sorted(p.name for p in (fetch.bronze / RUN).iterdir()) == before


def test_an_unfinished_run_is_removed_once_it_is_old(fetch):
    assert fetch(RUN) == 0
    assert fetch("20260311T090000Z") == 0
    assert fetch("20260312T090000Z") == 0
    stale, fresh = fetch.bronze / "20260311T090000Z", fetch.bronze / "20260312T090000Z"
    _unfinish(stale)
    _unfinish(fresh)
    _age(stale)
    assert prune.main(["--bronze-dir", str(fetch.bronze), "--dry-run"]) == 0
    assert stale.exists()
    assert prune.main(["--bronze-dir", str(fetch.bronze)]) == 0
    assert not stale.exists()
    assert fresh.exists() and (fetch.bronze / RUN).exists()
