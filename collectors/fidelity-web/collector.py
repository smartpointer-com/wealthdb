"""The fidelity-web collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

SPEC = Collector(
    name="fidelity-web",
    env_prefix="FIDELITY_WEB",
    session="profile",
    # Every download signs in (see AGENTS.md), so none is unattended.
    unattended=False,
    window="bounded",
)
