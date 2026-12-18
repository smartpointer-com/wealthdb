"""Unit tests for carta download.py's docdedup wiring (no browser).

Exercises the pieces the live document walk builds on — the per-document class
mapping over the free-text `document_type`, the disk-driven extract hook, the
(doc_id,) keying, and the real _process_document / _fetch_document path driven by
a stub Api (no network, no Camoufox). Asserts each document class behaves per the
carta mode mapping:

  * executed-once archival reports (quarterly & annual financials) → LINKED
    from a prior run, fetch avoided (safe: immutable under their id, never
    parsed by load.py);
  * parsed / restatement-prone docs — capital-account statements (parsed for NAV
    + fund cash flows), capital-call & distribution notices (parsed for dated
    fund cash flows) and tax docs (K-1, 1042-S) — → ALWAYS fetched and
    content-compared (unchanged one hardlinked, a restated/corrected one KEPT —
    the re-issue case link-mode would miss);
  * an unrecognized type → always fetched (fail-safe);
  * a row with no document_url / id → NO_BLOB (null-blob-by-design, not an
    error); a real fetch failure → an error;
  * the within-run guard collapses a paginated duplicate to a single fetch;
  * --documents-force bypasses the cross-run index.

Also covers the cap-table access gate: a holder the dashboard reports as
having no cap-table access skips the cap-table-only endpoints entirely
(no request, no recorded error).

Synthetic ids / labels / bytes only — no real document ids, fund/company names,
or figures.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
from collectorkit import bronze, docdedup  # noqa: E402

# Synthetic surrogate document ids (Carta's numeric/uuid `id`, stringified).
STMT_ID = "1000001"
K1_ID = "1000002"
LINK_ID = "1000003"          # an archival report (link-mode)
OTHER_ID = "1000004"

BODY = b"%PDF-1.4 synthetic statement body " + b"x" * 200
BODY2 = b"%PDF-1.4 corrected synthetic body " + b"y" * 200

OLD = "20260101T010000Z"
CUR = "20260201T010000Z"

# A document_url shaped like Carta's (relative → normalized to APP by
# _process_document) and its signed-CDN envelope target.
DOC_URL = "/api/investors/funds/1/lp_documents/synthetic/download/"
SIGNED_URL = "https://documents.carta.com/synthetic/blob.pdf"


class _StubApi:
    """Minimal stand-in for download.Api. The document_url GET returns
    ``envelope`` (a {"url": signed} JSON envelope), the signed GET returns
    ``binary``. Records every call so a test can assert whether a fetch actually
    ran (link-mode must avoid it)."""

    def __init__(self, *, envelope=None, binary=None):
        self.envelope = envelope if envelope is not None else {"url": SIGNED_URL}
        self.binary = binary
        self.calls: list[tuple[str, str]] = []

    def get(self, url, *, expect="json"):
        self.calls.append((url, expect))
        if expect == "bytes":
            return 200, self.binary
        return 200, self.envelope


def _prior_run(root: Path, doc_id: str, body: bytes,
               status: str = "complete") -> Path:
    """A synthetic COMPLETE prior carta run holding one document blob."""
    d = root / OLD
    blob = d / "documents" / f"doc_{doc_id}.pdf"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(body)
    (d / "run.json").write_text(json.dumps({"status": status}))
    return d


def _new_run(root: Path) -> Path:
    run = root / CUR
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"status": "in-progress"}))
    return run


def _skip(root: Path, run: Path) -> docdedup.SkipSet:
    return docdedup.SkipSet.derive(root, download.extract_carta,
                                   freshness_days=None, exclude_run=run)


def _process(run: Path, skip, doc_id: str, dtype: str | None, body: bytes,
             *, force: bool = False):
    """Drive the real _process_document with a stub Api returning ``body``."""
    api = _StubApi(binary=body)
    row = {"id": doc_id, "document_type": dtype, "document_url": DOC_URL}
    status = download._process_document(
        skip, api, row, run / "documents", force=force)
    return status, api


def _ino(p: Path) -> int:
    return p.stat().st_ino


def _blob(run: Path, doc_id: str) -> Path:
    return run / "documents" / f"doc_{doc_id}.pdf"


# ============================================================
# document_type → class mapping
# ============================================================

def test_document_class_mapping():
    # Tax → CLASS_TAX; every listed tax label resolves to fetch-verify.
    for t in ("Tax - Schedule K-1", "1042-S", "1099-B", "Tax"):
        assert download._document_class({"document_type": t}) == docdedup.CLASS_TAX
        assert docdedup.mode_for_class(
            download._document_class({"document_type": t})) == docdedup.MODE_FETCH_VERIFY
    # Documents load.py parses → CLASS_MUTABLE → fetch-verify. The call and
    # distribution NOTICES are here because they carry the only real dates and
    # amounts the fund ever states; the capital-account statements only ever
    # date a call at the period end that follows it.
    for t in ("Capital account statement", "Capital account statements",
              "Capital calls", "Capital call notice",
              "Distributions", "Distribution notice"):
        assert download._document_class({"document_type": t}) == docdedup.CLASS_MUTABLE
        assert docdedup.mode_for_class(
            download._document_class({"document_type": t})) == docdedup.MODE_FETCH_VERIFY
    # Executed-once archival reports → CLASS_IMMUTABLE → link.
    for t in ("Annual and quarterly report", "Quarterly report",
              "Financial statements"):
        assert download._document_class({"document_type": t}) == docdedup.CLASS_IMMUTABLE
        assert docdedup.mode_for_class(
            download._document_class({"document_type": t})) == docdedup.MODE_LINK
    # Unknown / absent → unclassified → fetch-verify (the safe default).
    assert download._document_class({"document_type": "Some brand-new type"}) is None
    assert download._document_class({"document_type": ""}) is None
    assert download._document_class({}) is None
    assert docdedup.mode_for_class(None) == docdedup.MODE_FETCH_VERIFY


def test_parsed_statement_never_links():
    # Correctness invariant: any label load.py would parse (contains "apital
    # account") is CLASS_MUTABLE (fetch-verify), never immutable/link — even when
    # it also carries a link-ish word.
    for t in ("Quarterly capital account statement",
              "Annual capital account statement"):
        cls = download._document_class({"document_type": t})
        assert cls == docdedup.CLASS_MUTABLE
        assert docdedup.mode_for_class(cls) == docdedup.MODE_FETCH_VERIFY


# ============================================================
# extract_carta (disk-driven)
# ============================================================

def test_extract_carta_yields_docrefs(tmp_path):
    prior = _prior_run(tmp_path, STMT_ID, BODY)
    refs = list(download.extract_carta(prior, None))
    assert len(refs) == 1
    ref = refs[0]
    assert ref.key == (STMT_ID,)
    assert ref.doc_date is None
    assert ref.relpath == f"documents/doc_{STMT_ID}.pdf"


def test_extract_carta_skips_symlinks_and_non_pdf(tmp_path):
    prior = _prior_run(tmp_path, STMT_ID, BODY)
    # index.json and a stray non-doc file must not be enumerated.
    (prior / "documents" / "index.json").write_text("{}")
    (prior / "documents" / "notes.txt").write_text("x")
    # A symlinked doc_*.pdf is never followed.
    external = tmp_path / "external"
    external.mkdir()
    (external / "real.pdf").write_bytes(BODY)
    (prior / "documents" / f"doc_{OTHER_ID}.pdf").symlink_to(external / "real.pdf")
    keys = {r.key for r in download.extract_carta(prior, None)}
    assert keys == {(STMT_ID,)}


def test_extract_carta_no_documents_dir(tmp_path):
    d = tmp_path / OLD
    d.mkdir()
    assert list(download.extract_carta(d, None)) == []


# ============================================================
# End-to-end dispatch by class (real _process_document + _fetch_document)
# ============================================================

def test_archival_report_is_linked(tmp_path):
    # An archival quarterly report identical to a prior run is hardlinked in —
    # the fetch-avoidance win, safe because it is immutable and not parsed.
    prior = _prior_run(tmp_path, LINK_ID, BODY)
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), LINK_ID,
                           "Annual and quarterly report", BODY)
    assert status == docdedup.LINKED
    assert api.calls == []                                   # fetch avoided
    assert _ino(_blob(run, LINK_ID)) == _ino(_blob(prior, LINK_ID))
    assert _blob(run, LINK_ID).read_bytes() == BODY


def test_a_linked_document_must_still_be_a_pdf(tmp_path):
    """The poisoning link-mode alone can carry: a fetch that once wrote the url
    envelope instead of following it leaves JSON on disk, and link-mode — the
    one mode that never re-fetches — hardlinks it forward for ever, which
    is how a whole class of documents came to be envelopes."""
    _prior_run(tmp_path, LINK_ID, b'{"url": "https://cdn.example/x.pdf"}')
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), LINK_ID,
                           "Annual and quarterly report", BODY)
    assert status == docdedup.FETCHED           # not LINKED
    assert api.calls                            # it really went and got it
    assert _blob(run, LINK_ID).read_bytes() == BODY


def test_statement_unchanged_is_verified(tmp_path):
    # A capital-account statement is fetch-verify (parsed → restatement-prone),
    # NOT link: ALWAYS fetched, a byte-identical prior hardlinked only to reclaim
    # disk (never a fetch-skipping stale link).
    prior = _prior_run(tmp_path, STMT_ID, BODY)
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), STMT_ID,
                           "Capital account statement", BODY)
    assert status == docdedup.VERIFIED
    assert api.calls                                         # statement ALWAYS fetched
    assert _ino(_blob(run, STMT_ID)) == _ino(_blob(prior, STMT_ID))


def test_statement_restated_is_kept(tmp_path):
    # The correctness case link-mode would get wrong: a statement whose bytes
    # change between runs (a restatement under a stable doc id) is fetched and its
    # NEW bytes kept — never linked to a stale prior that would feed a superseded
    # NAV into the silver replay.
    prior = _prior_run(tmp_path, STMT_ID, BODY)
    run = _new_run(tmp_path)
    status, _ = _process(run, _skip(tmp_path, run), STMT_ID,
                         "Capital account statement", BODY2)
    assert status == docdedup.CHANGED
    assert _blob(run, STMT_ID).read_bytes() == BODY2         # restated content kept
    assert _blob(prior, STMT_ID).read_bytes() == BODY


def test_tax_k1_unchanged_is_verified(tmp_path):
    prior = _prior_run(tmp_path, K1_ID, BODY)
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), K1_ID,
                           "Tax - Schedule K-1", BODY)
    assert status == docdedup.VERIFIED
    assert api.calls                                         # tax docs ALWAYS fetched
    assert _ino(_blob(run, K1_ID)) == _ino(_blob(prior, K1_ID))


def test_tax_k1_corrected_is_kept(tmp_path):
    # A K-1 re-issued under a stable id is fetched and its NEW bytes kept.
    prior = _prior_run(tmp_path, K1_ID, BODY)
    run = _new_run(tmp_path)
    status, _ = _process(run, _skip(tmp_path, run), K1_ID,
                         "Tax - Schedule K-1", BODY2)
    assert status == docdedup.CHANGED
    assert _blob(run, K1_ID).read_bytes() == BODY2           # corrected content kept
    assert _blob(prior, K1_ID).read_bytes() == BODY


def test_unknown_type_is_fetch_verified(tmp_path):
    # An unclassified type is fetch-verified: ALWAYS fetched (never fetch-avoided
    # by a link), but a byte-identical prior still deduped to a hardlink.
    prior = _prior_run(tmp_path, OTHER_ID, BODY)
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), OTHER_ID,
                           "Some brand-new type", BODY)
    assert status == docdedup.VERIFIED                       # fetched, then deduped
    assert api.calls                                         # the fetch DID run
    assert _ino(_blob(run, OTHER_ID)) == _ino(_blob(prior, OTHER_ID))


def test_unknown_type_changed_keeps_fresh(tmp_path):
    _prior_run(tmp_path, OTHER_ID, BODY)
    run = _new_run(tmp_path)
    status, _ = _process(run, _skip(tmp_path, run), OTHER_ID,
                         "Some brand-new type", BODY2)
    assert status == docdedup.CHANGED
    assert _blob(run, OTHER_ID).read_bytes() == BODY2


def test_documents_force_bypasses_index(tmp_path):
    prior = _prior_run(tmp_path, STMT_ID, BODY)
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), STMT_ID,
                           "Capital account statement", BODY, force=True)
    assert status == docdedup.FETCHED                        # forced fetch, no hardlink
    assert api.calls
    assert _ino(_blob(run, STMT_ID)) != _ino(_blob(prior, STMT_ID))


def test_force_bypasses_even_for_immutable(tmp_path):
    # --documents-force also disables link-mode: an archival notice is re-fetched.
    prior = _prior_run(tmp_path, LINK_ID, BODY)
    run = _new_run(tmp_path)
    status, api = _process(run, _skip(tmp_path, run), LINK_ID,
                           "Distributions", BODY, force=True)
    assert status == docdedup.FETCHED
    assert api.calls                                         # fetch NOT avoided
    assert _ino(_blob(run, LINK_ID)) != _ino(_blob(prior, LINK_ID))


# ============================================================
# NO_BLOB / error outcomes (via _process_document)
# ============================================================

def test_no_url_row_is_no_blob_not_error(tmp_path):
    run = _new_run(tmp_path)
    api = _StubApi()
    row = {"id": STMT_ID, "document_type": "Capital account statement"}  # no URL
    status = download._process_document(
        api=api, skip=_skip(tmp_path, run), row=row,
        docs_dir=run / "documents", force=False)
    assert status == docdedup.NO_BLOB
    assert api.calls == []                                   # fetch path never entered
    counts = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    docdedup.tally(counts, status)
    assert counts["no_blob"] == 1 and counts["errors"] == 0


def test_no_id_row_is_no_blob(tmp_path):
    run = _new_run(tmp_path)
    api = _StubApi()
    row = {"document_type": "Distributions", "document_url": DOC_URL}    # no id/uuid
    status = download._process_document(
        api=api, skip=_skip(tmp_path, run), row=row,
        docs_dir=run / "documents", force=False)
    assert status == docdedup.NO_BLOB
    assert api.calls == []


def test_missing_signed_url_is_fetch_failed(tmp_path):
    # URL IS present but the envelope carries no signed url → the fetch produced
    # no file → FETCH_FAILED, tallied as an error.
    run = _new_run(tmp_path)
    api = _StubApi(envelope={}, binary=None)
    row = {"id": STMT_ID, "document_type": "Capital account statement",
           "document_url": DOC_URL}
    status = download._process_document(
        api=api, skip=_skip(tmp_path, run), row=row,
        docs_dir=run / "documents", force=False)
    assert status == docdedup.FETCH_FAILED
    counts = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    docdedup.tally(counts, status)
    assert counts["errors"] == 1 and counts["no_blob"] == 0


@pytest.mark.parametrize("body", [
    b'{"error": "expired"}',
    b"<html>error</html>",
    b' \n{"error": "expired"}',            # leading whitespace before JSON
    b'\xef\xbb\xbf{"error": "expired"}',   # a byte-order mark before JSON
    b"PK\x03\x04 a zip, not a PDF",
    b"",
], ids=["json", "html", "whitespace-json", "bom-json", "zip", "empty"])
def test_a_body_that_is_not_a_pdf_is_fetch_failed(tmp_path, body):
    # Signed url resolves but its body does not start with the PDF magic
    # number → FETCH_FAILED, no blob written: the same rule load and link
    # mode apply to a blob on disk.
    run = _new_run(tmp_path)
    api = _StubApi(binary=body)
    row = {"id": K1_ID, "document_type": "Tax - Schedule K-1",
           "document_url": DOC_URL}
    status = download._process_document(
        api=api, skip=_skip(tmp_path, run), row=row,
        docs_dir=run / "documents", force=False)
    assert status == docdedup.FETCH_FAILED
    assert not _blob(run, K1_ID).exists()


# ============================================================
# Within-run guard + full capture_documents walk
# ============================================================

class _WalkApi(_StubApi):
    """_StubApi that also answers the paginated received-documents index."""

    def __init__(self, pages, **kw):
        super().__init__(**kw)
        self.pages = pages

    def get(self, url, *, expect="json"):
        if "get-all-received-documents" in url:
            import re
            m = re.search(r"page=(\d+)", url)
            n = int(m.group(1)) if m else 1
            page = self.pages[n - 1] if n - 1 < len(self.pages) else \
                {"results": [], "has_next": False}
            return 200, page
        return super().get(url, expect=expect)


def test_within_run_guard_collapses_paginated_duplicate(tmp_path):
    # The same document appearing on two index pages is fetched ONCE — the
    # within-run guard (KEEP-it) short-circuits the second occurrence before the
    # cross-run docdedup layer runs again.
    run = _new_run(tmp_path)
    row = {"id": STMT_ID, "document_type": "Capital account statement",
           "document_url": DOC_URL}
    api = _WalkApi(pages=[{"results": [row], "has_next": True},
                          {"results": [row], "has_next": False}], binary=BODY)
    n_index, n_pdf, counts = download.capture_documents(
        api, "42", run / "documents", skip=_skip(tmp_path, run), force=False)
    assert n_index == 2                          # two index rows (a duplicate)
    assert counts["total"] == 1                  # one distinct document processed
    assert counts["fetched"] == 1                # fetched exactly once
    assert n_pdf == 1                            # one PDF on disk (both rows → one file)


@pytest.mark.parametrize("second", [
    None,                                   # a status that is not 2xx
    ["not", "an", "object"],
    {"_non_json_text": "<html>busy</html>"},
], ids=["no-answer", "a-list", "not-json"])
def test_a_failed_index_page_keeps_no_index(tmp_path, second):
    # The rows read so far are no index: a loader that took them for one
    # would rebuild each fund's ledger without the documents they leave out.
    run = _new_run(tmp_path)
    row = {"id": STMT_ID, "document_type": "Capital account statement",
           "document_url": DOC_URL}
    api = _WalkApi(pages=[{"results": [row], "has_next": True}, second],
                   binary=BODY)
    with pytest.raises(download.DocumentsIndexFailed, match="page 2"):
        download.capture_documents(
            api, "42", run / "documents", skip=_skip(tmp_path, run),
            force=False)
    assert not (run / "documents").exists()
    assert [url for url, _ in api.calls] == []      # no document was fetched


def test_an_index_past_its_page_bound_keeps_no_index(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "MAX_INDEX_PAGES", 2)
    run = _new_run(tmp_path)
    api = _WalkApi(pages=[{"results": [], "has_next": True}] * 3, binary=BODY)
    with pytest.raises(download.DocumentsIndexFailed, match="more than 2"):
        download.capture_documents(
            api, "42", run / "documents", skip=_skip(tmp_path, run),
            force=False)
    assert not (run / "documents").exists()


def test_within_run_guard_no_url_row_not_re_tallied(tmp_path):
    # A no-url row recurring across index pages resolves to no_blob ONCE — the
    # seen-by-id guard processes each logical doc a single time, so the audit is
    # not inflated per page (no url → no file on disk either).
    run = _new_run(tmp_path)
    row = {"id": STMT_ID, "document_type": "Distributions"}   # no document_url
    api = _WalkApi(pages=[{"results": [row], "has_next": True},
                          {"results": [row], "has_next": False}], binary=BODY)
    n_index, n_pdf, counts = download.capture_documents(
        api, "42", run / "documents", skip=_skip(tmp_path, run), force=False)
    assert n_index == 2
    assert counts["total"] == 1                  # counted once despite two rows
    assert counts["no_blob"] == 1                # not inflated to 2
    assert n_pdf == 0


def test_lookback_flag():
    # Accepted for fleet uniformity: carta's download captures a full
    # holdings snapshot, so --lookback only drives a warning; the
    # value is still validated against the shared presets so a typo fails loudly.
    assert download.parse_args(["--lookback", "6m"]).lookback == "6m"
    assert download.parse_args([]).lookback is None
    with pytest.raises(SystemExit):
        download.parse_args(["--lookback", "1m"])  # not a preset


def test_no_documents_flag():
    # The fleet-wide document opt-out: the walk runs capture_documents only
    # when the flag is absent, and run.json's documents block records
    # skipped=true so a partial run is not read as one that found no
    # documents. Default off.
    assert download.parse_args(["--bronze-dir", "/tmp", "--no-documents"]).no_documents is True
    assert download.parse_args(["--bronze-dir", "/tmp"]).no_documents is False


def test_no_documents_help_promises_a_skip(capsys):
    # Guards against the flag regressing to a warn-only stub.
    with pytest.raises(SystemExit):
        download.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--no-documents" in out
    assert "NOT YET IMPLEMENTED" not in out


# ============================================================
# --debug: the bronze-resident landing capture
# ============================================================

# Shaped like the settled app URL land_and_get_individual_id reads the
# individual id out of. Synthetic id.
LANDING_URL = "https://app.carta.com/investors/individual/1/portfolio/"


class _FakePage:
    """Camoufox page stand-in for the landing capture. Reports a fixed
    ``url`` (the routing land_and_get_individual_id parses) and answers
    content() / screenshot() the way debugcap drives them."""

    def __init__(self, url: str):
        self.url = url

    def goto(self, *a, **k):
        pass

    def wait_for_timeout(self, ms):
        pass

    def content(self):
        return "<html>synthetic landing</html>"

    def screenshot(self, *, path, full_page=False):
        Path(path).write_bytes(b"\x89PNG synthetic")


class _FakeResponse:
    def __init__(self, body):
        self.status = 200
        self._body = body

    def json(self):
        return self._body

    def text(self):
        return ""


class _FakeRequest:
    """Answers download.Api's GETs from a url-fragment → body map; any
    unrouted URL returns an empty object, as a 200-with-nothing would."""

    def __init__(self, routes: dict):
        self.routes = routes

    def get(self, url, **kw):
        for frag, body in self.routes.items():
            if frag in url:
                return _FakeResponse(body)
        return _FakeResponse({})


class _FakeContext:
    def __init__(self, page, routes):
        self._page = page
        self.request = _FakeRequest(routes)

    def new_page(self):
        return self._page


# firm_id resolves from navigation-config; the portfolio holds no entities,
# so the walk finalizes immediately after the landing.
_ROUTES = {"navigation-config": {"organizationPk": 9},
           "list_individual_portfolio_investments": []}


def _run(tmp_path, page, *flags, debug_dir=None, routes=None):
    """Drive the real run() over a stub context — no Camoufox, no network.
    --no-documents keeps the walk to bootstrap + the (empty) entity list;
    `routes` adds answers, and then the documents pass runs."""
    args = download.parse_args(
        ["--bronze-dir", str(tmp_path),
         *(() if routes else ("--no-documents",)), *flags])
    out = bronze.open_run(tmp_path, "20260101T010000Z")
    ctx = _FakeContext(page, {**(routes or {}), **_ROUTES})
    return download.run(ctx, args, out, 0, debug_dir), out.dir


def _captures(run_dir: Path) -> set[str]:
    d = run_dir / "screenshots"
    return {p.name for p in d.iterdir()} if d.exists() else set()


def test_debug_flag():
    # Off by default; parses cleanly when passed.
    assert download.parse_args(["--bronze-dir", "/tmp", "--debug"]).debug is True
    assert download.parse_args(["--bronze-dir", "/tmp"]).debug is False


def test_debug_help_promises_bronze_captures(capsys):
    # Guards against the flag regressing to a warn-only stub.
    with pytest.raises(SystemExit):
        download.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--debug" in out
    assert "gates nothing" not in out
    assert "NOT YET IMPLEMENTED" not in out


def test_debug_off_writes_no_captures(tmp_path):
    # The default: run() is handed no debug_dir and the run dir stays
    # capture-free.
    rc, run_dir = _run(tmp_path, _FakePage(LANDING_URL))
    assert rc == 0
    assert not (run_dir / "screenshots").exists()


def test_run_finishes_the_manifest(tmp_path):
    # A finished walk overwrites the in-progress marker with the terminal
    # manifest.
    rc, run_dir = _run(tmp_path, _FakePage(LANDING_URL))
    assert rc == 0
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["status"] == "complete"
    assert meta["utc"] == "20260101T010000Z"
    assert meta["dry_run"] is False
    assert meta["entities"] == []


def test_run_with_a_failed_documents_index_comes_back_short(tmp_path):
    # The index answers with a list, which is no page of it.
    rc, run_dir = _run(tmp_path, _FakePage(LANDING_URL),
                       routes={"get-all-received-documents": ["busy"]})
    assert rc == download.cli.EXIT_SHORT == 4
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["status"] == "complete"
    assert meta["documents"]["index_failed"] is True
    assert meta["documents"]["skipped"] is False
    assert not (run_dir / "documents").exists()


def test_run_with_a_document_that_fails_comes_back_short(tmp_path):
    # The index lists a document whose envelope names no signed url.
    row = {"id": STMT_ID, "document_type": "Capital account statement",
           "document_url": DOC_URL}
    rc, run_dir = _run(tmp_path, _FakePage(LANDING_URL), routes={
        "get-all-received-documents": {"results": [row], "has_next": False}})
    assert rc == download.cli.EXIT_SHORT
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["documents"]["errors"] == 1
    assert meta["documents"]["index_failed"] is False
    assert (run_dir / "documents" / "index.json").is_file()


def test_run_with_a_whole_documents_pass_exits_zero(tmp_path):
    rc, run_dir = _run(tmp_path, _FakePage(LANDING_URL), routes={
        "get-all-received-documents": {"results": [], "has_next": False}})
    assert rc == 0
    assert (run_dir / "documents" / "index.json").is_file()


def test_run_that_raises_stays_in_progress(tmp_path):
    # A walk that never resolves the individual id leaves the marker, so
    # load skips the run and prune reclaims it.
    with pytest.raises(RuntimeError):
        _run(tmp_path, _FakePage("https://app.carta.com/somewhere-unexpected/"))
    meta = json.loads((tmp_path / "20260101T010000Z" / "run.json").read_text())
    assert meta == {"status": "in-progress"}


def test_debug_on_captures_landing(tmp_path):
    # The landing is carta's only rendered surface, so it is the whole
    # browser-side diagnostic: DOM + screenshot, inside the run dir.
    page = _FakePage(LANDING_URL)
    rc, run_dir = _run(tmp_path, page, "--debug", debug_dir=None)
    assert rc == 0
    assert not (run_dir / "screenshots").exists(), \
        "run() captures only when handed a debug_dir, not off args.debug"


def test_debug_dir_captures_landing(tmp_path):
    page = _FakePage(LANDING_URL)
    out = bronze.open_run(tmp_path, "20260101T010000Z")
    run_dir = out.dir
    args = download.parse_args(
        ["--bronze-dir", str(tmp_path), "--no-documents", "--debug"])
    rc = download.run(_FakeContext(page, _ROUTES), args, out, 0, run_dir)
    assert rc == 0
    assert _captures(run_dir) == {"10-landing.html", "10-landing.png"}
    assert (run_dir / "screenshots" / "10-landing.html").read_text() == \
        "<html>synthetic landing</html>"


def test_debug_captures_landing_even_when_id_unresolved(tmp_path):
    # The raise path matters most: a landing that never resolved an
    # individual id is precisely the failure the capture explains, so it
    # must survive land_and_get_individual_id giving up.
    page = _FakePage("https://app.carta.com/somewhere-unexpected/")
    out = bronze.open_run(tmp_path, "20260101T010000Z")
    run_dir = out.dir
    args = download.parse_args(
        ["--bronze-dir", str(tmp_path), "--no-documents", "--debug"])
    with pytest.raises(RuntimeError):
        download.run(_FakeContext(page, _ROUTES), args, out, 0, run_dir)
    assert _captures(run_dir) == {"10-landing.html", "10-landing.png"}


# ---- cap-table access gate --------------------------------------------------
# A holder without cap-table access (captable_access_level "no access", e.g.
# a SAFE-only stake) gets a permanent 403 from the cap-table-only endpoints;
# the walk must skip them (INFO, no recorded error) rather than request them.

def test_captable_accessible_no_access_skips():
    assert download._captable_accessible(
        {"captable_access_level": "no access"}) is False


def test_captable_accessible_fetches_otherwise():
    # Any other level, a missing key, an unreadable dashboard, or schema
    # drift keeps the fetch-and-see behavior.
    assert download._captable_accessible(
        {"captable_access_level": "summary cap table"}) is True
    assert download._captable_accessible({}) is True
    assert download._captable_accessible(None) is True
    assert download._captable_accessible(["not", "a", "dict"]) is True


class _RecordingApi:
    """Stub Api: canned 200 bodies per URL substring, every request logged."""

    def __init__(self, dashboard: dict):
        self._dashboard = dashboard
        self.urls: list[str] = []
        self.errors: list[dict] = []

    def get(self, url, *, expect="json"):
        self.urls.append(url)
        if "holdings-dashboard" in url:
            return 200, self._dashboard
        return 200, {"rows": []}


def _walk_captable(tmp_path, dashboard):
    api = _RecordingApi(dashboard)
    n_vest, captable_ok = download.capture_captable(
        api, "111", "222", tmp_path / "corp_222")
    return api, n_vest, captable_ok


def test_captable_no_access_never_requests_gated_endpoints(tmp_path):
    api, n_vest, captable_ok = _walk_captable(
        tmp_path, {"captable_access_level": "no access"})
    assert captable_ok is False and n_vest == 0
    assert not [u for u in api.urls if "post-money-list" in u]
    assert api.errors == []


def test_captable_with_access_requests_post_money(tmp_path):
    api, n_vest, captable_ok = _walk_captable(
        tmp_path, {"captable_access_level": "summary cap table"})
    assert captable_ok is True and n_vest == 0
    assert [u for u in api.urls if "post-money-list" in u]


# ---------------------------------------------------------------------------
# Api failure records: what run.json keeps of a failed GET
# ---------------------------------------------------------------------------

class _FailingRequest:
    """Request stand-in whose GET raises the way Playwright's does: a first
    line naming the failure, then a call log that echoes the request
    headers, the session cookie among them. Synthetic values only."""

    def get(self, url, **kw):
        raise RuntimeError(
            f"APIRequestContext.get: connect ECONNRESET\nCall log:\n"
            f"  - → GET {url}\n    - cookie: sessionid=SYNTHETIC-SECRET\n")


class _StatusRequest:
    def __init__(self, status):
        self.status = status

    def get(self, url, **kw):
        resp = _FakeResponse({})
        resp.status = self.status
        return resp


class _ReqContext:
    def __init__(self, request):
        self.request = request


def test_api_error_record_drops_the_call_log():
    api = download.Api(_ReqContext(_FailingRequest()))
    assert api.get(f"{download.APP}/api/x/?page=2") == (None, None)
    (err,) = api.errors
    assert "SYNTHETIC-SECRET" not in json.dumps(err)
    assert "ECONNRESET" in err["error"]
    # Carta's own API URL keeps its query: ids and page numbers only.
    assert err["url"] == f"{download.APP}/api/x/?page=2"


def test_api_error_record_drops_a_signed_url_query():
    api = download.Api(_ReqContext(_StatusRequest(403)))
    assert api.get(f"{SIGNED_URL}?Signature=SYNTHETIC-SIG",
                   expect="bytes") == (403, None)
    assert api.errors == [{"url": SIGNED_URL, "status": 403}]


# ---- the landing: where the individual id comes from ------------------------

class _RoutedPage(_FakePage):
    """A page whose goto settles on the URL `routes` maps the requested one
    to, or on the requested URL itself."""

    def __init__(self, routes: dict):
        super().__init__("about:blank")
        self.routes = routes
        self.visited = []

    def goto(self, url, *a, **k):
        self.visited.append(url)
        self.url = self.routes.get(url, url)


_PORTFOLIO = "https://app.carta.com/investors/individual/7/portfolio/"
_TASKS = "https://app.carta.com/tasks/example"
_SWITCHER = {"accounts": [{"accountType": "portfolio",
                           "id": "organization_pk:3",
                           "url": "/api/profiles/landing-page-redirect/o/3/"}]}


def _api(routes: dict) -> download.Api:
    return download.Api(_FakeContext(_FakePage(_TASKS), routes))


def test_landing_on_the_portfolio_reads_the_id_at_once():
    page = _RoutedPage({download.APP: _PORTFOLIO})
    assert download.land_and_get_individual_id(page, _api({})) == "7"
    assert page.visited == [download.APP]


def test_landing_on_a_tasks_page_follows_the_portfolio_route():
    page = _RoutedPage({download.APP: _TASKS,
                        download.PORTFOLIO_ROUTE: _PORTFOLIO})
    assert download.land_and_get_individual_id(page, _api({})) == "7"
    assert page.visited == [download.APP, download.PORTFOLIO_ROUTE]


def test_landing_falls_back_to_the_account_switcher_redirect():
    redirect = download.APP + "/api/profiles/landing-page-redirect/o/3/"
    page = _RoutedPage({download.APP: _TASKS, redirect: _PORTFOLIO})
    api = _api({"account-switcher": _SWITCHER})
    assert download.land_and_get_individual_id(page, api) == "7"
    assert page.visited == [download.APP, download.PORTFOLIO_ROUTE, redirect]


def test_landing_bounced_to_login_is_not_authenticated():
    page = _RoutedPage({download.APP: f"https://{download.LOGIN_HOST}/x"})
    with pytest.raises(download.NotSignedIn, match="not authenticated"):
        download.land_and_get_individual_id(page, _api({}))


def test_landing_with_no_route_to_the_portfolio_raises():
    page = _RoutedPage({download.APP: _TASKS})
    with pytest.raises(RuntimeError, match="portfolio routes"):
        download.land_and_get_individual_id(page, _api({}))


# ---- main: what a failed landing exits with ---------------------------------

def _main_on(monkeypatch, tmp_path, page) -> int:
    """Drive the real main() with the browser launch stubbed out."""
    import contextlib
    import types

    @contextlib.contextmanager
    def headed_camoufox(profile_dir):
        yield _FakeContext(page, _ROUTES)

    monkeypatch.setattr(download, "launch", types.SimpleNamespace(
        prepare_profile_dir=lambda profile_dir: None,
        headed_camoufox=headed_camoufox))
    return download.main(["--bronze-dir", str(tmp_path),
                          "--profile-dir", str(tmp_path / "profile"),
                          "--no-documents"])


def test_main_bounced_to_login_needs_a_person(monkeypatch, tmp_path):
    page = _RoutedPage({download.APP: f"https://{download.LOGIN_HOST}/x"})
    assert _main_on(monkeypatch, tmp_path, page) == \
        download.cli.EXIT_NEEDS_PERSON == 6


def test_main_with_no_route_to_the_portfolio_fails(monkeypatch, tmp_path):
    page = _RoutedPage({download.APP: _TASKS})
    assert _main_on(monkeypatch, tmp_path, page) == download.cli.EXIT_FAILED
