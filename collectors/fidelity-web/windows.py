"""The activity backfill's windows: how a requested range is cut into
exports, clamped to what the page serves, how a refused window past the
retention floor is told apart from a gap, and whether an export's rows
fall inside the window it was asked for. The walk in `download.py`
drives the page.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from landmarks import (
    ACTIVITY_OUTSIDE_RETENTION, ACTIVITY_RANGE_REFUSED, ACTIVITY_RETAINED_DAYS,
    ACTIVITY_RETENTION_FLOOR_DAYS, MAX_ACTIVITY_WINDOW_DAYS,
)

# The walk's own logger: a record reads the same whichever module
# writes it.
log = logging.getLogger("fidelity-web.download")

# Fidelity dates its activity in New York.
FIDELITY_TIME_ZONE = ZoneInfo("America/New_York")


def fidelity_today(now=None):
    """The current date on Fidelity's calendar."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(FIDELITY_TIME_ZONE).date()


def make_activity_windows(since_date, until_date):
    """Bisect ``[since_date, until_date]`` into
    ``MAX_ACTIVITY_WINDOW_DAYS``-day windows (oldest first) so each
    fits under Fidelity's per-export cap on the Custom range tab.
    Returns a list of ``(start, end)`` date tuples."""
    if until_date < since_date:
        return []
    windows = []
    cursor = since_date
    while cursor <= until_date:
        end = min(
            cursor + timedelta(days=MAX_ACTIVITY_WINDOW_DAYS - 1),
            until_date,
        )
        windows.append((cursor, end))
        cursor = end + timedelta(days=1)
    return windows


def mark_outside_retention(results, today=None):
    """Tell the windows of an activity backfill that lie past Fidelity's
    retention apart from its gaps.

    The backfill starts at ``ACTIVITY_RETENTION_FLOOR_DAYS``, an assumed
    floor, so its first windows can lie before what Fidelity serves, and
    the page refuses their Custom range. A refused window that ends
    before the first window the page accepted, and more than
    ``ACTIVITY_RETAINED_DAYS`` before ``today`` (``fidelity_today``), is
    outside retention: no run can fetch it. It is recorded with the
    status ``ACTIVITY_OUTSIDE_RETENTION`` and no ``ok`` flag, which keeps
    it out of the phase's gaps. A newer refused window stays a gap: the
    page serves that far back, so it failed to take the range. So does a
    refused window after an accepted one, and every refused window of a
    run in which the page accepted none, because nothing then shows
    where retention starts."""
    accepted = [r["window"][0] for r in results
                if r.get("window") and r.get("error") != ACTIVITY_RANGE_REFUSED]
    if not accepted:
        return results
    first = min(accepted)
    retained = ((today or fidelity_today())
                - timedelta(days=ACTIVITY_RETAINED_DAYS)).isoformat()
    out = [
        {"window": r["window"], "status": ACTIVITY_OUTSIDE_RETENTION}
        if r.get("error") == ACTIVITY_RANGE_REFUSED and r.get("window")
        and r["window"][1] < min(first, retained) else r
        for r in results
    ]
    outside = sum(r.get("status") == ACTIVITY_OUTSIDE_RETENTION for r in out)
    if outside:
        log.info("activity backfill: %d window(s) before %s lie outside "
                 "Fidelity's retention; not counted as gaps", outside, first)
    return out


def clamp_activity_window(since_date, until_date, fmin, fmax, today):
    """The window a backfill will actually walk.

    ``fmin``/``fmax`` are whatever the Custom tab published in its
    date inputs' ``min``/``max`` attributes, either of which may be
    None. The current generation of the panel publishes NEITHER — it
    enforces retention through validation messages instead — so an
    absent ``fmin`` is the normal case rather than a broken probe, and
    ``ACTIVITY_RETENTION_FLOOR_DAYS`` stands in for it: generous
    enough to reach everything Fidelity has ever served here, short
    enough that ``--lookback all`` stays a walk rather than a siege of
    hundreds of identical empty exports.

    ``today`` is Fidelity's date (``fidelity_today``), and the window
    ends there at the latest. A day that has not begun in New York has
    no activity yet, and the export for it holds other days' rows.

    The returned range may be inverted, which is how a request that
    falls entirely outside the available window reports itself.
    """
    until_date = min(until_date, today)
    if fmin is None:
        floor = today - timedelta(days=ACTIVITY_RETENTION_FLOOR_DAYS)
        if since_date < floor:
            log.info(
                "activity backfill: the panel published no date "
                "bounds, so the requested since=%s is clamped to the "
                "assumed retention floor %s (%d days)",
                since_date.isoformat(), floor.isoformat(),
                ACTIVITY_RETENTION_FLOOR_DAYS,
            )
            since_date = floor
    elif since_date < fmin:
        log.info(
            "activity backfill: clamping requested since=%s up to "
            "Fidelity's earliest available %s",
            since_date.isoformat(), fmin.isoformat(),
        )
        since_date = fmin
    if fmax and until_date > fmax:
        log.info(
            "activity backfill: clamping requested until=%s down to "
            "Fidelity's latest available %s",
            until_date.isoformat(), fmax.isoformat(),
        )
        until_date = fmax
    return since_date, until_date


def activity_csv_coverage(path):
    """What an activity CSV actually covers: ``(rows, first, last)``
    over its ``Run Date`` column, or ``(0, None, None)`` when it holds
    no dated row.

    Recorded on every window's result so an export that came back
    short — or empty, which a header-only CSV looks exactly like from
    the outside — is visible in run.json instead of reading as a
    success with a file next to it. Never raises: a coverage figure is
    diagnostic, and failing to compute one must not cost the export
    that was already saved."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception as e:
        log.debug("activity coverage read failed: %s", e)
        return 0, None, None
    days = []
    for line in text.splitlines():
        m = re.match(r'\s*"?(\d{2})/(\d{2})/(\d{4})"?\s*,', line)
        if not m:
            continue
        try:
            days.append(date(int(m.group(3)), int(m.group(1)),
                            int(m.group(2))))
        except ValueError:
            continue
    if not days:
        return 0, None, None
    return len(days), min(days), max(days)


def activity_export_matches(rows, first, last, since_date, until_date,
                            today=None):
    """Whether an export's own rows fall inside the window it was
    asked for.

    An export with NO rows matches by default: there is nothing to
    place, and a genuinely quiet window is legitimate. The walk pulls
    such an export a second time first, since an empty table can be the
    previous window's. Anything else is judged on content, because
    content is the only thing on this page that cannot lie about which
    filter produced it.

    A window that ends on `today` (``fidelity_today``) has no upper
    bound. Fidelity books some entries ahead, such as a month-end
    posting dated the next business day, and no later window exists to
    hold them. A lagging table still fails the lower bound: it holds an
    earlier window's rows."""
    if not rows:
        return True
    if first < since_date:
        return False
    return last <= until_date or (today is not None and until_date >= today)
