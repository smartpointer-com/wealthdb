#!/usr/bin/env python3
"""
Prune debug artifacts and non-complete dumps from the ubs-psn bronze
tree, with :mod:`collectorkit.prune` under ubs-psn's configuration.

It removes two things: a legacy ``screenshots/`` capture inside a dump
(``debug_subdirs``; never a ``load`` input), and a whole run dir that
holds no fetched file once it is quiescent, such as a crashed run or a
pull that found nothing queued.

A run dir that holds a zip is never removed: UBS deletes a queue file
once it is fetched. The same holds for a ``.part`` file, a transfer that
broke off or did not validate. See DESIGN.md §7.

An unreadable or corrupt ``run.json`` is UNKNOWN and never deleted. An
in-flight guard skips non-complete shells written within
``--min-age-hours`` (default 1), keyed on the newest mtime in the dir.
``--dry-run`` prints the plan without removing anything.
"""

from __future__ import annotations

import sys

from collectorkit import prune

from collector import SPEC

# The suffix `download.fetch_zip` gives a transfer until it validates.
PART_SUFFIX = ".part"


def _is_complete(run_dir, meta):
    # The check for a fetched file comes before `status_classification`:
    # that function calls a dump with a status such as "in-progress"
    # NON_COMPLETE, which would make a crashed run that holds fetched
    # files a deletion candidate. The globs are "*.zip" and "*.part", not
    # "Z*.zip", so a dir that holds only the admin zips (HAC, PTK), which
    # `load` never reads, or only a transfer that did not validate is
    # kept too.
    if any(run_dir.glob("*.zip")) or any(run_dir.glob("*" + PART_SUFFIX)):
        return prune.COMPLETE, "contains PSN zip(s) (consumed data; keep)"
    return prune.status_classification(meta, run_dir=run_dir)


CONFIG = prune.spec_config(SPEC, _is_complete)


def main(argv=None):
    return prune.main(CONFIG, argv, description=__doc__)


if __name__ == "__main__":
    sys.exit(main())
