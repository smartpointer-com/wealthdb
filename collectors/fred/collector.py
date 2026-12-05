"""The fred collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

# debug_subdirs keeps its default, screenshots/: the only debug artefact
# fred writes is `download --debug`'s HTTP trace, which debugcap lands
# there fleet-wide. Everything else in a complete run dir (run.json + each
# <series_id>.json) is a load input; naming either would delete one.
SPEC = Collector(
    name="fred",
    env_prefix="FRED",
    session="key",
    unattended=True,
    window="bounded",
    # FRED publishes the H.10 exchange rates about a week late, and up to
    # twelve days late after a holiday. A download never fetches less than
    # three weeks, so a nightly run with a short window misses no day.
    min_lookback_days=21,
)
