"""The refdata collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

SPEC = Collector(
    name="refdata",
    env_prefix="REFDATA",
    session="key",
    unattended=True,
    window="full",
    # Its download asks gold for the wanted list.
    reads_gold=True,
)
