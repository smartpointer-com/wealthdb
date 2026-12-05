"""The ecb collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

# debug_subdirs keeps its default, screenshots/: the only debug artefact
# ecb writes is `download --debug`'s HTTP trace, which debugcap lands there
# fleet-wide. Everything else in a complete run dir (run.json + ecb.csv) is
# a load input; naming either would delete one.
SPEC = Collector(
    name="ecb",
    env_prefix="ECB",
    session="none",
    unattended=True,
    window="bounded",
    # The ECB publishes a day's reference rates that afternoon, a day late
    # for a run in the night. A download never fetches less than a week, so
    # a nightly run with a shorter window misses no day.
    min_lookback_days=7,
)
