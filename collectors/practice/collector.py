"""The practice collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

# debug_subdirs is empty: a run writes no debug artifact. Every file in a
# complete run dir is a load input.
SPEC = Collector(
    name="practice",
    env_prefix="PRACTICE",
    session="state",
    unattended=True,
    window="bounded",
    debug_subdirs=(),
)
