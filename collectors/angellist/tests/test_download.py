"""Unit tests for download.py pure helpers.

Covers the document fetch loop over a stubbed opener (which copies are
replaced, which fetches count as failed, where the session cookie goes),
the redirect handler that keeps the cookie on AngelList, the log's masked
URLs, and relative→absolute URL resolution. The browser paths are
exercised live and in test_check.py. Synthetic urls, names and bytes
only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
from collectorkit.testing import UrlopenResponse  # noqa: E402


def test_check_exits_3_when_browser_cannot_launch(tmp_path, monkeypatch):
    # A --check probe whose browser cannot even start must exit 3 — distinct
    # from 1 ("stale") — so the entrypoint surfaces the environment failure
    # instead of forcing a needless by-hand 2FA re-login.
    import json
    import types

    jar = tmp_path / "cookies.json"
    jar.write_text(json.dumps([{
        "name": "_angellist_v2", "value": "s", "domain": ".angellist.com",
        "path": "/", "expires": 4102444800, "httpOnly": True,
        "secure": True, "sameSite": "Lax"}]))

    class BoomFox:
        def __init__(self, **kwargs):
            raise PermissionError(13, "Permission denied", "GeoLite2-City.mmdb")

    stub = types.ModuleType("camoufox.sync_api")
    stub.Camoufox = BoomFox
    monkeypatch.setitem(sys.modules, "camoufox", types.ModuleType("camoufox"))
    monkeypatch.setitem(sys.modules, "camoufox.sync_api", stub)

    assert download.main(["--cookies", str(jar), "--check"]) == 3


def test_documents_dir_derives_from_bronze_dir():
    # parse_args leaves the default None; main() resolves it through
    # _resolve_documents_dir as <bronze-dir>/angellist-documents — the
    # bronze-root sibling `load` parses (its side is pinned end-to-end by
    # test_load.test_default_paths_derive_from_bronze_dir against the same
    # literal) — so scoping --bronze-dir scopes the document drop too.
    assert download.parse_args([]).documents_dir is None
    assert download._resolve_documents_dir(None, Path("/b")) == \
        Path("/b/angellist-documents")
    # an explicit flag wins over the derivation
    assert download.parse_args(["--documents-dir", "/x"]).documents_dir == Path("/x")
    assert download._resolve_documents_dir(Path("/x"), Path("/b")) == Path("/x")


def test_abs_url():
    assert download._abs_url("/k1_packets/1/csv") == \
        "https://venture.angellist.com/k1_packets/1/csv"
    assert download._abs_url("https://cdn.example/x.pdf") == "https://cdn.example/x.pdf"
    assert download._abs_url(None) is None
    assert download._abs_url("") == ""


def test_a_logged_url_masks_its_slugs_and_drops_its_query():
    assert download._logged_url(
        "https://venture.angellist.com/v/demo-user/i/demo-acct/portfolio?x=1") \
        == "https://venture.angellist.com/v/<slug>/i/<slug>/portfolio"
    assert download._logged_url("https://venture.angellist.com/v/login") == \
        "https://venture.angellist.com/v/login"
    assert download._logged_url("about:blank") == "about:blank"


def test_the_cookie_goes_to_angellist_over_https_only():
    assert download._gets_cookie("https://venture.angellist.com/k1_packets/1/csv")
    assert download._gets_cookie("https://angellist.com/x")
    assert not download._gets_cookie("http://venture.angellist.com/x")
    assert not download._gets_cookie("https://files.example/x.pdf")
    assert not download._gets_cookie("https://angellist.com.example/x")
    assert not download._gets_cookie("https://notangellist.com/x")


@pytest.mark.parametrize("newurl, kept", [
    ("https://venture.angellist.com/files/1.pdf", True),
    ("https://files.example/1.pdf?sig=synthetic", False),
    ("http://venture.angellist.com/files/1.pdf", False),
])
def test_a_redirect_keeps_the_cookie_on_angellist_only(newurl, kept):
    import email.message
    import io
    import urllib.request
    req = urllib.request.Request(f"{_VENTURE}/k1_packets/1/download",
                                 headers={"cookie": "_angellist_v2=synthetic",
                                          "accept": "*/*"})
    new = download._Redirects().redirect_request(
        req, io.BytesIO(b""), 302, "Found", email.message.Message(), newurl)
    assert new.full_url == newurl
    assert new.has_header("Cookie") is kept
    assert new.has_header("Accept")


def test_check_flag():
    # `login` uses `download --check` as the authoritative server
    # probe (a cookie can be unexpired yet server-rejected).
    assert download.parse_args(["--check"]).check is True
    assert download.parse_args([]).check is False


def test_debug_flag():
    # Gates the per-route DOM + screenshot captures under
    # <run>/screenshots/. Off by default: a normal run writes none, and
    # `prune` reclaims them from the dumps that do.
    assert download.parse_args(["--debug"]).debug is True
    assert download.parse_args([]).debug is False


def test_debug_help_promises_bronze_captures(capsys):
    # Guards against the flag regressing to a warn-only stub.
    with pytest.raises(SystemExit):
        download.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--debug" in out
    assert "gates nothing" not in out
    assert "NOT YET IMPLEMENTED" not in out


def test_lookback_flag():
    # Accepted for fleet uniformity: angellist always captures the
    # full portfolio snapshot (no server-side date filter), so --lookback only
    # drives a warning; the value is still validated against the
    # shared presets so a typo fails loudly.
    assert download.parse_args(["--lookback", "4w"]).lookback == "4w"
    assert download.parse_args([]).lookback is None
    with pytest.raises(SystemExit):
        download.parse_args(["--lookback", "1m"])  # not a preset


def test_no_documents_flag():
    # The fleet-wide document opt-out, a real skip: main() calls
    # download_documents only when it is absent. Default off, so a bare
    # run still fetches.
    assert download.parse_args(["--no-documents"]).no_documents is True
    assert download.parse_args([]).no_documents is False


def test_no_documents_help_promises_a_skip(capsys):
    # Guards against the flag regressing to a warn-only stub: the help must
    # still declare it and must not advertise it as unimplemented.
    with pytest.raises(SystemExit):
        download.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--no-documents" in out
    assert "NOT YET IMPLEMENTED" not in out


def test_op_name_drops_the_portals_optional_suffix():
    from graphql_ops import PORTFOLIO_OPS, op_name
    assert op_name("PositionsTableQuery") == "PositionsTable"
    assert op_name("PositionsTable") == "PositionsTable"
    assert op_name(None) == ""
    # The op sets are spelled without the suffix, so a wait on them matches
    # a capture under either spelling.
    assert "PositionsTable" in PORTFOLIO_OPS and not any(o.endswith("Query") for o in PORTFOLIO_OPS)


def test_exchanges_single_request():
    body = {"operationName": "ViewerQuery", "variables": {"a": 1}}
    payload = {"data": {"currentUser": {"slug": "u"}}, "errors": None}
    assert download._exchanges(body, payload) == [{
        "op": "ViewerQuery", "variables": {"a": 1},
        "data": {"currentUser": {"slug": "u"}}, "errors": None}]


def test_exchanges_batched_request_pairs_each_operation_with_its_result():
    # A batched POST is answered with one result per operation, in order;
    # an item without an operation name is skipped, and a missing or
    # non-object result captures no data.
    body = [{"operationName": "Activity"}, {"query": "{x}"},
            {"operationName": "OpenInvestments", "variables": {"v": 2}}]
    payload = [{"data": {"n": 1}}, {"data": {"n": 2}},
               {"errors": [{"message": "denied"}]}]
    assert download._exchanges(body, payload) == [
        {"op": "Activity", "variables": {}, "data": {"n": 1}, "errors": None},
        {"op": "OpenInvestments", "variables": {"v": 2}, "data": None,
         "errors": [{"message": "denied"}]},
    ]
    assert download._exchanges({"operationName": "Viewer"}, None) == [
        {"op": "Viewer", "variables": {}, "data": None, "errors": None}]


# ============================================================
# download_documents over a stubbed urlopen
# ============================================================

def _file(name: str, body: bytes, ctype: str = "text/csv") -> UrlopenResponse:
    return UrlopenResponse(body, headers={
        "content-type": ctype,
        "content-disposition": f'attachment; filename="{name}"'})


def _stub_urlopen(monkeypatch, answers: dict, cookies: dict | None = None
                  ) -> list[str]:
    """Answer each GET from `answers` (absolute url -> response, or an
    exception to raise) and return the list of urls requested, in order.
    `cookies` gets each url's Cookie header, None where it has none."""
    calls: list[str] = []

    def urlopen(req, timeout=None):
        calls.append(req.full_url)
        if cookies is not None:
            cookies[req.full_url] = req.get_header("Cookie")
        answer = answers[req.full_url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(download, "_open", urlopen)
    return calls


def _documents_capture(tax: list[dict], financial: list[dict] = ()) -> list:
    return [{"op": "AccountDocumentsQuery", "data": {"invest": {
        "accountDocuments": {"taxDocuments": tax,
                             "financialDocuments": list(financial)}}}}]


_VENTURE = "https://venture.angellist.com"
_COOKIES = [{"name": "_angellist_v2", "value": "synthetic"}]


def test_documents_replace_a_copy_whose_file_changed(tmp_path, monkeypatch,
                                                    caplog):
    # Every listed file is fetched, since only the response names it. A
    # copy on disk is replaced where the file fetched differs, so a year's
    # final copy replaces its estimate once the year is complete.
    docs = tmp_path / "angellist-documents"
    docs.mkdir()
    (docs / "2097 K-1 Package.csv").write_bytes(b"final\n")
    (docs / "2098 K-1 Package.csv").write_bytes(b"estimate\n")
    sent: dict = {}
    calls = _stub_urlopen(monkeypatch, {
        f"{_VENTURE}/k1_packets/1/csv": _file("2097 K-1 Package.csv",
                                              b"final\n"),
        f"{_VENTURE}/k1_packets/2/csv": _file("2098 K-1 Package.csv",
                                              b"final, issued\n"),
        f"{_VENTURE}/financial_reports/3/download": _file(
            "Fund Report.pdf", b"%PDF-1.7 synthetic", "application/pdf"),
    }, sent)
    captures = _documents_capture(
        [{"documentType": "complete", "csvUrl": "/k1_packets/1/csv"},
         {"documentType": "complete", "csvUrl": "/k1_packets/2/csv"}],
        [{"pdfUrl": "/financial_reports/3/download"}])

    with caplog.at_level("INFO"):
        assert download.download_documents(_COOKIES, captures, docs,
                                           dry_run=False) == 0

    assert len(calls) == 3
    assert (docs / "2097 K-1 Package.csv").read_bytes() == b"final\n"
    assert (docs / "2098 K-1 Package.csv").read_bytes() == b"final, issued\n"
    assert (docs / "Fund Report.pdf").read_bytes() == b"%PDF-1.7 synthetic"
    assert sorted(p.name for p in docs.iterdir()) == [
        "2097 K-1 Package.csv", "2098 K-1 Package.csv", "Fund Report.pdf"]
    assert any("2 written, 1 unchanged, 0 not fetched" in m
               for m in caplog.messages)
    assert set(sent.values()) == {"_angellist_v2=synthetic"}


def test_documents_that_fail_are_counted(tmp_path, monkeypatch, caplog):
    import urllib.error
    docs = tmp_path / "angellist-documents"
    sent: dict = {}
    _stub_urlopen(monkeypatch, {
        f"{_VENTURE}/k1_packets/1/csv": urllib.error.HTTPError(
            f"{_VENTURE}/k1_packets/1/csv", 503, "Unavailable", {}, None),
        f"{_VENTURE}/k1_packets/1/download": TimeoutError("timed out"),
        "https://files.example/2.pdf": _file("2098 K-1 Package.pdf",
                                             b"%PDF-1.7 synthetic",
                                             "application/pdf"),
    }, sent)
    captures = _documents_capture(
        [{"documentType": "complete", "csvUrl": "/k1_packets/1/csv",
          "pdfUrl": "/k1_packets/1/download"},
         {"documentType": "complete", "pdfUrl": "https://files.example/2.pdf"}])
    with caplog.at_level("WARNING"):
        assert download.download_documents(_COOKIES, captures, docs,
                                           dry_run=False) == 2
    assert [p.name for p in docs.iterdir()] == ["2098 K-1 Package.pdf"]
    # A file host elsewhere gets no cookie.
    assert sent["https://files.example/2.pdf"] is None
    assert sent[f"{_VENTURE}/k1_packets/1/csv"] == "_angellist_v2=synthetic"
    assert any("HTTP 503" in m for m in caplog.messages)


def test_documents_stop_at_the_login_wall(tmp_path, monkeypatch, caplog):
    # A stale cookie gets the login page in place of a file: the loop stops
    # there, writes nothing for it or after it, and the run goes on.
    docs = tmp_path / "angellist-documents"
    calls = _stub_urlopen(monkeypatch, {
        f"{_VENTURE}/k1_packets/1/csv": _file("2097 K-1 Package.csv", b"k1\n"),
        f"{_VENTURE}/k1_packets/1/download": UrlopenResponse(
            b"<html>sign in</html>", headers={"content-type": "text/html"}),
        f"{_VENTURE}/k1_packets/2/csv": _file("2098 K-1 Package.csv", b"k1\n"),
    })
    captures = _documents_capture(
        [{"documentType": "complete", "csvUrl": "/k1_packets/1/csv",
          "pdfUrl": "/k1_packets/1/download"},
         {"documentType": "complete", "csvUrl": "/k1_packets/2/csv"}])

    with caplog.at_level("WARNING"):
        # The file the wall answered for and the one after it.
        assert download.download_documents(_COOKIES, captures, docs,
                                           dry_run=False) == 2

    assert calls == [f"{_VENTURE}/k1_packets/1/csv",
                     f"{_VENTURE}/k1_packets/1/download"]
    assert [p.name for p in docs.iterdir()] == ["2097 K-1 Package.csv"]
    assert any("login wall" in m and "(1 written before this.)" in m
               for m in caplog.messages)


def test_documents_dry_run_fetches_nothing(tmp_path, monkeypatch):
    calls = _stub_urlopen(monkeypatch, {})
    captures = _documents_capture(
        [{"documentType": "complete", "csvUrl": "/k1_packets/1/csv"}])
    assert download.download_documents(_COOKIES, captures, tmp_path / "docs",
                                       dry_run=True) == 0
    assert calls == []
    assert not (tmp_path / "docs").exists()
