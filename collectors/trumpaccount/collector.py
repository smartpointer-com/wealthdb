"""The trumpaccount collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

SPEC = Collector(
    name="trumpaccount",
    env_prefix="TRUMPACCOUNT",
    session="profile",
    # A download without a live session signs in with an SMS code.
    unattended=False,
    # The endpoints take no dates, and the history is read whole.
    window="full",
    # trumpaccount writes no in-bronze debug capture.
    debug_subdirs=(),
)
