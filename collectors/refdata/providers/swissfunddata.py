"""
swissfunddata: funds distributed in Switzerland, UBS's among them, from
the annual and semi-annual reports swissfunddata.ch publishes.

- Claim: a fund with a Swiss, Irish or Luxembourg ISIN that the site's
  search suggestions name as one share class of that ISIN, open to
  every investor, with its newest annual and semi-annual reports in a
  language the reports are read in.
  Each is a GET of the site's public API: the suggestions for the ISIN,
  the share class's details, a report. No account, no login, no cookie.
- Dates: none. The reports are the newest two.
- Fetch and parse: providers/reports.py. A report names its positions,
  with no identifier: gold finds each one's security by its name.

Terms: README.md, swisscanto and swissfunddata.
"""

from __future__ import annotations

import re

from .base import ProviderError, ident
from .reports import ReportProvider

API = "https://www.swissfunddata.ch/sfdpub/api"
KINDS = {"AR": "annual", "SAR": "semiannual"}
# The languages providers/reports.py reads. Of two reports of one day,
# the first language here is taken.
LANGUAGES = ("EN", "DE")
# What an answer may name as an id or a document: the client asks for
# nothing else an answer states.
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ID = re.compile(UUID)
DOCUMENT = re.compile(rf"/documents/{UUID}")


def share_class(found, isin: str) -> str | None:
    """The id of the share class the suggestions name for `isin`. They
    match names too, so only a share class of that very ISIN counts, and
    only when it is the one: none, or several, names none."""
    groups = found.get("groups") if isinstance(found, dict) else None
    classes = groups.get("shareClasses") if isinstance(groups, dict) else None
    hits = [s.get("id") for s in classes or [] if isinstance(s, dict) and s.get("shareClassIsin") == isin]
    if len(hits) != 1 or not isinstance(hits[0], str) or not ID.fullmatch(hits[0]):
        return None
    return hits[0]


def newest_reports(details: dict) -> tuple:
    """The share class's name as the site states it, and its newest
    annual and semi-annual reports as (kind, URL), each in a language
    that is read. A part of another shape names nothing."""
    static = details.get("staticData")
    static = static if isinstance(static, dict) else {}
    names = (static.get("fullShareClassName"), static.get("legalFundNameOnly"))
    name = next((n for n in names if isinstance(n, str) and n), None)
    data = details.get("documentData")
    documents = data.get("documents") if isinstance(data, dict) else None
    newest = {}
    for doc in documents if isinstance(documents, list) else []:
        if not isinstance(doc, dict):
            continue
        kind, language, url = KINDS.get(doc.get("type")), doc.get("language"), doc.get("url")
        if not kind or language not in LANGUAGES or not isinstance(url, str) or not DOCUMENT.fullmatch(url):
            continue
        rank = (str(doc.get("date") or ""), -LANGUAGES.index(language))
        if kind not in newest or rank > newest[kind][0]:
            newest[kind] = (rank, API + url)
    return name, sorted((kind, url) for kind, (_, url) in newest.items())


class SwissFundData(ReportProvider):
    name = "swissfunddata"

    def claim(self, fund, ctx):
        isin = ident(fund, "isin")
        if isin[:2] not in ("CH", "IE", "LU"):
            return None
        found = ctx.client.get(f"{API}/funds/suggestions", params={"q": isin}).json()
        share = share_class(found, isin)
        if not share:
            return None
        details = ctx.client.get(f"{API}/funds/{share}/details").json()
        # A share class for qualified investors alone is not read.
        if not isinstance(details, dict) or details.get("isAccessRestricted"):
            return None
        name, found_reports = newest_reports(details)
        if not name or not found_reports:
            return None
        return {"ref": fund.ref, "isin": isin, "name": name, "reports": found_reports}

    def probe(self, ctx) -> str:
        found = ctx.client.get(f"{API}/funds/suggestions", params={"q": "SMI"}).json()
        if not isinstance(found, dict) or not isinstance(found.get("groups"), dict):
            raise ProviderError("swissfunddata's suggestions have another shape")
        return "swissfunddata's API answered"
