"""The fidelity-web collector's declaration (see collectorkit.spec)."""
from collectorkit.spec import Collector

SPEC = Collector(
    name="fidelity-web",
    env_prefix="FIDELITY_WEB",
    session="profile",
    # Every download signs in (see AGENTS.md), so none is unattended.
    unattended=False,
    # The device trust skips the challenge; with no terminal a lapsed
    # trust ends the download with exit 6.
    trusted_device=True,
    window="bounded",
    # Five years of activity, and every statement.
    first_run_minutes=30,
)
