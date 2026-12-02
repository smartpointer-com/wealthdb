"""`explore --dump-links` lists the in-app links of the settled page: a
link whose host is angellist.com or one of its subdomains, never an
off-site link that only names the site. Invented URLs only."""
from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import explore  # noqa: E402


def test_dump_links_keeps_only_angellist_hosts(monkeypatch, tmp_path):
    monkeypatch.setattr(explore.time, "sleep", lambda s: None)
    hrefs = [
        "https://venture.angellist.com/v/demo/i/demo/portfolio",
        "https://angellist.com/about",
        "https://example.com/share?u=https://angellist.com/x",
        "https://angellist.com.example.net/phish",
        "javascript:void(0)",
    ]
    page = types.SimpleNamespace(evaluate=lambda js: hrefs)
    explore._dump_links(page, tmp_path)
    assert (tmp_path / "links.txt").read_text().splitlines() == [
        "https://angellist.com/about",
        "https://venture.angellist.com/v/demo/i/demo/portfolio",
    ]
