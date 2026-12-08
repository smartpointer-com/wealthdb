"""The curves collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

# debug_subdirs keeps its default, screenshots/: the only debug artifact
# curves writes is `download --debug`'s HTTP trace, which debugcap lands
# there fleet-wide. Everything else in a complete run dir (run.json + each
# <portal>.csv) is a load input; naming either would delete one.
SPEC = Collector(
    name="curves",
    env_prefix="CURVES",
    session="none",
    unattended=True,
    window="bounded",
    # The ECB and the SNB publish a day's curve a few days late. A download
    # never fetches less than a week, so a nightly run with a shorter window
    # misses no day.
    min_lookback_days=7,
)
