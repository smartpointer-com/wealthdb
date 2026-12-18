"""Unit tests for equityzen download.py's docdedup wiring (no browser).

Exercises the pieces the live document walk builds on — the per-document class
mapping, the disk-driven extract hook, and the (deal-slug, doc-slug) keying —
plus the end-to-end mode dispatch with an injected stub fetch (no network, no
Camoufox). Asserts each document class behaves per the class mapping:

  * executed-once legal / offering docs (SUB_AGT, TERMSHEET, …) → LINKED from a
    prior run, fetch avoided (safe: not parsed by load.py);
  * parsed / restatement-prone docs — capital-account statements, K-1s, reports
    — → ALWAYS fetched and content-compared (unchanged one hardlinked, a
    restated/corrected one KEPT — the re-issue case that link-mode would miss);
  * an unrecognized type → always fetched (fail-safe);
  * a document node with no downloadUrl → NO_BLOB (null-blob-by-design, not an
    error); a real fetch failure → an error;
  * --documents-force bypasses the index.

main() itself runs against a stub page: a dead session stops at the auth
gate, a walk ends its run dir with a complete run.json (a crash leaves it
in progress), and a dry run writes nothing. A walk that missed a stage's
list, an offering's detail or a document exits 4 (EXIT_SHORT) with its
run complete, and a PDF served as octet-stream is saved as a PDF.

Synthetic slugs / ids / bytes only — no real deal ids, company names, document
ids, or figures.
"""
from __future__ import annotations

import base64
import contextlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
from collectorkit import bronze, docdedup  # noqa: E402

# Synthetic identifiers — hashed by bronze.short_token, so any stable string works.
DID = "deal-node-synthetic-0001"
STMT_ID = "document-capital-account-0001"
K1_ID = "document-k1-0001"
LEGAL_ID = "document-sub-agt-0001"          # an executed-once legal doc (link)
OTHER_ID = "document-side-letter-0001"

DEAL_SLUG = bronze.short_token(DID)
STMT_SLUG = bronze.short_token(STMT_ID)
K1_SLUG = bronze.short_token(K1_ID)
LEGAL_SLUG = bronze.short_token(LEGAL_ID)
OTHER_SLUG = bronze.short_token(OTHER_ID)

BODY = b"%PDF-1.4 synthetic statement body " + b"x" * 200
BODY2 = b"%PDF-1.4 corrected synthetic body " + b"y" * 200

OLD_A = "20260101T010000Z"
CUR = "20260201T010000Z"


def _prior_run(root: Path, doc_slug: str, body: bytes,
               status: str = "complete") -> Path:
    """A synthetic COMPLETE prior equityzen run holding one document blob."""
    d = root / OLD_A
    blob = d / "documents" / DEAL_SLUG / f"{doc_slug}.pdf"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(body)
    (d / "run.json").write_text(json.dumps({"status": status}))
    return d


def _stub_fetch(target_dir: Path, doc_slug: str, body: bytes, calls: list):
    """Mimics download.fetch_blob: writes the blob under its content-typed name
    (.pdf here) and returns the path; records the call so a test can assert
    whether the fetch actually ran."""
    def _fetch():
        calls.append(doc_slug)
        path = target_dir / f"{doc_slug}.pdf"
        bronze.atomic_write_bytes(path, body)
        return path
    return _fetch


def _dispatch(run: Path, skip, doc_id: str, doc_class_type: str | None,
              body: bytes, calls: list, *, force: bool = False) -> str:
    """Replays download.py's per-document dispatch for one doc."""
    doc = {"id": doc_id, "documentType": doc_class_type}
    doc_slug = bronze.short_token(doc_id)
    target_dir = run / "documents" / DEAL_SLUG
    return docdedup.process(
        skip, key=(DEAL_SLUG, doc_slug), doc_class=download._document_class(doc),
        target_dir=target_dir, stem=doc_slug,
        fetch=_stub_fetch(target_dir, doc_slug, body, calls), force=force)


def _ino(p: Path) -> int:
    return p.stat().st_ino


# ============================================================
# Document-class mapping
# ============================================================

def test_document_class_mapping():
    # Parsed / restatement-prone → fetch-verify (K-1 is tax; statements + reports
    # are mutable — both resolve to MODE_FETCH_VERIFY).
    assert download._document_class({"documentType": "K1"}) == docdedup.CLASS_TAX
    for t in ("CAPITAL_ACCOUNT_STATEMENT", "QUARTERLY_REPORT",
              "ANNUAL_FINANCIAL_STATEMENTS"):
        assert download._document_class({"documentType": t}) == docdedup.CLASS_MUTABLE
    for t in ("K1", "CAPITAL_ACCOUNT_STATEMENT", "QUARTERLY_REPORT",
              "ANNUAL_FINANCIAL_STATEMENTS"):
        assert docdedup.mode_for_class(
            download._document_class({"documentType": t})) == docdedup.MODE_FETCH_VERIFY
    # Executed-once legal / offering docs → link (immutable, not parsed).
    for t in ("SUB_AGT", "COUNTERSIGN_SUB_AGT", "SERIES_SCHEDULE", "SUITABILITY",
              "SUMMARY_SHEET", "TERMSHEET", "OFFERING_DOC", "FUND_W_9", "W_8"):
        assert download._document_class({"documentType": t}) == docdedup.CLASS_IMMUTABLE
        assert docdedup.mode_for_class(
            download._document_class({"documentType": t})) == docdedup.MODE_LINK
    # Unknown / absent → unclassified → fetch-verify (the safe default).
    assert download._document_class({"documentType": "SUBSCRIPTION"}) is None
    assert download._document_class({"documentType": "SOMETHING_NEW"}) is None
    assert download._document_class({}) is None
    assert docdedup.mode_for_class(None) == docdedup.MODE_FETCH_VERIFY


# ============================================================
# extract_equityzen (disk-driven)
# ============================================================

def test_extract_equityzen_yields_docrefs(tmp_path):
    prior = _prior_run(tmp_path, STMT_SLUG, BODY)
    refs = list(download.extract_equityzen(prior, None))
    assert len(refs) == 1
    ref = refs[0]
    assert ref.key == (DEAL_SLUG, STMT_SLUG)
    assert ref.doc_date is None
    assert ref.relpath == f"documents/{DEAL_SLUG}/{STMT_SLUG}.pdf"


def test_extract_equityzen_skips_symlinks_and_stray_files(tmp_path):
    prior = _prior_run(tmp_path, STMT_SLUG, BODY)
    # A stray file directly under documents/ (not a deal dir) is ignored.
    (prior / "documents" / "loose.txt").write_text("x")
    # A symlinked deal dir is never descended into.
    external = tmp_path / "external"
    (external / "sub").mkdir(parents=True)
    (external / "sub" / f"{OTHER_SLUG}.pdf").write_bytes(BODY)
    (prior / "documents" / "linked-deal").symlink_to(
        external / "sub", target_is_directory=True)
    keys = {r.key for r in download.extract_equityzen(prior, None)}
    assert keys == {(DEAL_SLUG, STMT_SLUG)}


def test_extract_equityzen_no_documents_dir(tmp_path):
    d = tmp_path / OLD_A
    d.mkdir()
    assert list(download.extract_equityzen(d, None)) == []


# ============================================================
# End-to-end dispatch by class
# ============================================================

def test_executed_legal_doc_is_linked(tmp_path):
    # An executed-once legal / offering doc (SUB_AGT) identical to a prior run is
    # hardlinked in — the fetch-avoidance win, safe because it is not parsed.
    prior = _prior_run(tmp_path, LEGAL_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, LEGAL_ID, "SUB_AGT", BODY, calls)
    assert status == docdedup.LINKED
    assert calls == []                              # fetch avoided
    linked = run / "documents" / DEAL_SLUG / f"{LEGAL_SLUG}.pdf"
    assert _ino(linked) == _ino(prior / "documents" / DEAL_SLUG / f"{LEGAL_SLUG}.pdf")
    assert linked.read_bytes() == BODY


def test_a_linked_document_must_still_be_a_pdf(tmp_path):
    """Drives the REAL _process_document, so it proves the guard is wired and
    not merely available. link-mode is the one mode that never re-fetches, so
    a prior copy that is an error page or a url envelope would be hardlinked
    forward for ever."""
    _prior_run(tmp_path, LEGAL_SLUG, b'{"url": "https://cdn.example/x.pdf"}')
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    target_dir = run / "documents" / DEAL_SLUG
    status = download._process_document(
        skip, deal_slug=DEAL_SLUG,
        doc={"id": LEGAL_ID, "documentType": "SUB_AGT",
             "downloadUrl": "https://example.invalid/doc"},
        target_dir=target_dir,
        fetch_blob=lambda _url, path: (calls.append(path), path.parent.mkdir(parents=True, exist_ok=True),
                                       path.write_bytes(BODY), path)[-1])

    assert status == docdedup.FETCHED       # not LINKED
    assert len(calls) == 1


def test_statement_unchanged_is_verified(tmp_path):
    # A capital-account statement is now fetch-verify (parsed → restatement-
    # prone), NOT link: it is ALWAYS fetched, and a byte-identical prior is
    # hardlinked only to reclaim disk (never a fetch-skipping stale link).
    prior = _prior_run(tmp_path, STMT_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, STMT_ID, "CAPITAL_ACCOUNT_STATEMENT", BODY, calls)
    assert status == docdedup.VERIFIED
    assert calls == [STMT_SLUG]                      # statement ALWAYS fetched
    fetched = run / "documents" / DEAL_SLUG / f"{STMT_SLUG}.pdf"
    assert _ino(fetched) == _ino(prior / "documents" / DEAL_SLUG / f"{STMT_SLUG}.pdf")


def test_statement_restated_is_kept(tmp_path):
    # The correctness case the OLD link-mode mapping got wrong: a capital-account
    # statement whose bytes change between runs (a restatement under a stable
    # Relay doc.id) is fetched and its NEW bytes kept — never linked to a stale
    # prior that would feed a superseded NAV into the positions replay.
    prior = _prior_run(tmp_path, STMT_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, STMT_ID, "CAPITAL_ACCOUNT_STATEMENT", BODY2, calls)
    assert status == docdedup.CHANGED
    fetched = run / "documents" / DEAL_SLUG / f"{STMT_SLUG}.pdf"
    assert fetched.read_bytes() == BODY2            # restated content kept
    assert (prior / "documents" / DEAL_SLUG / f"{STMT_SLUG}.pdf").read_bytes() == BODY


def test_tax_k1_unchanged_is_verified(tmp_path):
    prior = _prior_run(tmp_path, K1_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, K1_ID, "K1", BODY, calls)
    assert status == docdedup.VERIFIED
    assert calls == [K1_SLUG]                        # tax docs ALWAYS fetched
    fetched = run / "documents" / DEAL_SLUG / f"{K1_SLUG}.pdf"
    assert _ino(fetched) == _ino(prior / "documents" / DEAL_SLUG / f"{K1_SLUG}.pdf")


def test_tax_k1_corrected_is_kept(tmp_path):
    # The load-bearing correctness case: a K-1 re-issued under a stable id
    # (same doc.id) is fetched and its NEW bytes kept — never link'd to stale.
    prior = _prior_run(tmp_path, K1_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, K1_ID, "K1", BODY2, calls)
    assert status == docdedup.CHANGED
    fetched = run / "documents" / DEAL_SLUG / f"{K1_SLUG}.pdf"
    assert fetched.read_bytes() == BODY2            # corrected content kept
    assert (prior / "documents" / DEAL_SLUG / f"{K1_SLUG}.pdf").read_bytes() == BODY


def test_unknown_type_is_fetch_verified(tmp_path):
    # An unclassified type is fetch-verified (the safe default): ALWAYS fetched
    # (never fetch-avoided by a link), but a byte-identical prior is still
    # deduped to a hardlink — same behavior as a statement / K-1.
    prior = _prior_run(tmp_path, OTHER_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, OTHER_ID, "SUBSCRIPTION", BODY, calls)
    assert status == docdedup.VERIFIED               # fetched, then deduped
    assert calls == [OTHER_SLUG]                      # the fetch DID run
    fetched = run / "documents" / DEAL_SLUG / f"{OTHER_SLUG}.pdf"
    assert _ino(fetched) == _ino(prior / "documents" / DEAL_SLUG / f"{OTHER_SLUG}.pdf")


def test_unknown_type_changed_keeps_fresh(tmp_path):
    # An unclassified type whose bytes differ from the prior keeps the fresh
    # bytes — never links to a stale copy.
    _prior_run(tmp_path, OTHER_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, OTHER_ID, "SUBSCRIPTION", BODY2, calls)
    assert status == docdedup.CHANGED
    fetched = run / "documents" / DEAL_SLUG / f"{OTHER_SLUG}.pdf"
    assert fetched.read_bytes() == BODY2


def test_documents_force_bypasses_index(tmp_path):
    prior = _prior_run(tmp_path, STMT_SLUG, BODY)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    calls: list = []
    status = _dispatch(run, skip, STMT_ID, "CAPITAL_ACCOUNT_STATEMENT", BODY,
                       calls, force=True)
    assert status == docdedup.FETCHED               # forced fetch, no hardlink
    assert calls == [STMT_SLUG]
    fetched = run / "documents" / DEAL_SLUG / f"{STMT_SLUG}.pdf"
    assert _ino(fetched) != _ino(prior / "documents" / DEAL_SLUG / f"{STMT_SLUG}.pdf")


def test_no_url_document_is_no_blob_not_error(tmp_path):
    # A document node with no downloadUrl yields NO_BLOB (null-blob-by-design)
    # without ever attempting a fetch, and is NOT counted as an error.
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)
    attempts: list = []

    def _fetch_blob(url, dest):                      # must never be called
        attempts.append(url)
        return None

    doc = {"id": STMT_ID, "documentType": "CAPITAL_ACCOUNT_STATEMENT"}  # no URL
    status = download._process_document(
        skip, deal_slug=DEAL_SLUG, doc=doc,
        target_dir=run / "documents" / DEAL_SLUG, fetch_blob=_fetch_blob)
    assert status == docdedup.NO_BLOB
    assert attempts == []                            # fetch path never entered
    counts = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    docdedup.tally(counts, status)
    assert counts["no_blob"] == 1 and counts["errors"] == 0


def test_real_fetch_failure_is_error(tmp_path):
    # A URL IS present but the GET fails (fetch_blob returns None) → a genuine
    # FETCH_FAILED, tallied as an error (reserved for real failures).
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    skip = docdedup.SkipSet.derive(tmp_path, download.extract_equityzen,
                                   exclude_run=run)

    def _failing_fetch(url, dest):
        return None                                  # URL present, GET failed

    doc = {"id": STMT_ID, "documentType": "CAPITAL_ACCOUNT_STATEMENT",
           "downloadUrl": "/documents/synthetic.pdf"}
    status = download._process_document(
        skip, deal_slug=DEAL_SLUG, doc=doc,
        target_dir=run / "documents" / DEAL_SLUG, fetch_blob=_failing_fetch)
    assert status == docdedup.FETCH_FAILED
    counts = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    docdedup.tally(counts, status)
    assert counts["errors"] == 1 and counts["no_blob"] == 0


def test_lookback_flag():
    # Accepted for fleet uniformity: equityzen always captures every
    # offering/position/cash-flow (no date surface), so --lookback only drives
    # a warning; the value is still validated against the shared
    # presets so a typo fails loudly.
    assert download.parse_args(["--lookback", "1y"]).lookback == "1y"
    assert download.parse_args([]).lookback is None
    with pytest.raises(SystemExit):
        download.parse_args(["--lookback", "1m"])  # not a preset


def test_debug_flag():
    # Gates the DOM + screenshot captures under <run>/screenshots/. Off by
    # default: a normal run writes none, and `prune` reclaims them from the
    # dumps that do.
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


# ---------------------------------------------------------------------------
# Response-body walking: the buyerDeals edges
# ---------------------------------------------------------------------------

def _deals_body(*edges):
    return {"data": {"buyer": {"buyerDeals": {"edges": list(edges)}}}}


def test_deal_ids_from_reads_every_edge():
    body = _deals_body({"node": {"deal": {"id": "D1"}}},
                       {"node": {"deal": {"id": "D2"}}},
                       {"node": {"deal": {}}})
    assert download._deal_ids_from(body) == ["D1", "D2"]


@pytest.mark.parametrize("body", [
    None, {}, {"data": None}, {"data": {"buyer": None}},
    {"data": {"buyer": {"buyerDeals": None}}},
    {"data": {"buyer": {"buyerDeals": {"edges": None}}}},
    _deals_body(None, {"node": None}, {"node": "x"}),
])
def test_a_null_level_yields_no_nodes(body):
    # GraphQL nulls a field it cannot resolve; the walk reads that as
    # "nothing here", never as an error.
    assert download._buyer_deal_nodes(body) == []
    assert download._deal_ids_from(body) == []


def test_offering_documents_keeps_the_documents_with_an_id():
    node = {"documents": [{"id": "A"}, {"id": None}, None, {"id": "B"}]}
    assert [d["id"] for d in download._offering_documents(node)] == ["A", "B"]
    assert download._offering_documents({"documents": None}) == []


# ---------------------------------------------------------------------------
# The auth gate: a dead session needs a person
# ---------------------------------------------------------------------------

class _SignedOutPage:
    """A page that loads and never shows the dashboard."""

    def __init__(self):
        self.visited = []

    def set_default_timeout(self, ms):
        pass

    def on(self, event, handler):
        pass

    def goto(self, url, **kw):
        self.visited.append(url)

    def wait_for_timeout(self, ms):
        pass


def _wire(monkeypatch, page, *, authenticated: bool, request=None) -> None:
    """Hand main() `page` in place of the browser's, behind an auth gate
    that answers `authenticated`; `request` is the context's request API,
    which fetches the documents."""

    @contextlib.contextmanager
    def headed_camoufox(profile_dir):
        yield types.SimpleNamespace(new_page=lambda: page, request=request)

    monkeypatch.setattr(download, "launch", types.SimpleNamespace(
        prepare_profile_dir=lambda profile_dir: None,
        headed_camoufox=headed_camoufox))
    monkeypatch.setattr(download, "_authenticated",
                        lambda page: authenticated)


def _download(tmp_path, *extra) -> tuple[int, Path]:
    """main()'s exit status, and the bronze dir it was handed."""
    bronze_dir = tmp_path / "bronze"
    bronze_dir.mkdir()
    rc = download.main(["--bronze-dir", str(bronze_dir),
                        "--profile-dir", str(tmp_path / "profile"), *extra])
    return rc, bronze_dir


def test_a_dead_session_needs_a_person(monkeypatch, tmp_path):
    page = _SignedOutPage()
    _wire(monkeypatch, page, authenticated=False)
    rc, bronze_dir = _download(tmp_path)
    assert rc == download.cli.EXIT_NEEDS_PERSON == 6
    # The gate stops the walk at the portfolio list, before any run dir.
    assert page.visited == [download.PORTFOLIO_URL]
    assert list(bronze_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# A signed-in walk: the run dir and its manifest
# ---------------------------------------------------------------------------

# A deal id the walk decodes to its portfolio page, /portfolio/1234/.
WALK_DID = base64.b64encode(b"DealNode:1234").decode()
WALK_SLUG = bronze.short_token(WALK_DID)
STAGE_OF_TAB = {"Ongoing": "ONGOING", "Closed": "CLOSED", "Exited": "EXITED"}


def _deals(*dids) -> dict:
    """A getBuyerInvestments or getMyInvestmentDetails body naming `dids`."""
    return {"data": {"buyer": {"buyerDeals": {"edges": [
        {"node": {"deal": {"id": did}}} for did in dids]}}}}


class _Answer:
    """The response to one GraphQL request."""

    def __init__(self, op: str, variables: dict, body: dict):
        self.url = f"{download.BASE}{download.GRAPHQL_PATH}/"
        self.request = types.SimpleNamespace(post_data=json.dumps(
            {"operationName": op, "variables": variables}))
        self._body = body

    def json(self):
        return self._body


class _SignedInPage(_SignedOutPage):
    """The portfolio list of one ONGOING investment. Each stage tab's click
    answers that stage's getBuyerInvestments, but for the stages in
    `silent`, and the offering's page its getMyInvestmentDetails (`detail`,
    or the bare node), unless `answers` is false, or an error when
    `broken`."""

    def __init__(self, *, broken: bool = False, silent=(),
                 detail: dict | None = None, answers: bool = True):
        super().__init__()
        self._handler = None
        self._broken = broken
        self._silent = silent
        self._detail = (detail or _deals(WALK_DID)) if answers else None

    def on(self, event, handler):
        self._handler = handler

    def goto(self, url, **kw):
        super().goto(url, **kw)
        if url == f"{download.BASE}/portfolio/1234/":
            if self._broken:
                raise RuntimeError("synthetic page crash")
            if self._detail is not None:
                self._handler(_Answer("getMyInvestmentDetails",
                                      {"dealId": WALK_DID}, self._detail))

    def locator(self, selector):
        stage = STAGE_OF_TAB[selector.split("'")[1]]
        body = _deals(WALK_DID) if stage == "ONGOING" else _deals()

        def click():
            if stage not in self._silent:
                self._handler(_Answer("getBuyerInvestments",
                                      {"stage": stage}, body))

        tab = types.SimpleNamespace(count=lambda: 1, is_visible=lambda: True,
                                    click=click)
        return types.SimpleNamespace(first=tab)


def test_a_walk_ends_with_a_complete_manifest(monkeypatch, tmp_path):
    page = _SignedInPage()
    _wire(monkeypatch, page, authenticated=True)
    rc, bronze_dir = _download(tmp_path, "--no-documents")
    assert rc == 0
    assert page.visited == [download.PORTFOLIO_URL,
                            f"{download.BASE}/portfolio/1234/"]
    (run_dir,) = bronze_dir.iterdir()
    manifest = json.loads((run_dir / "run.json").read_text())
    assert isinstance(manifest.pop("snapshot_at"), int)
    no_documents = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    assert manifest == {
        "status": "complete", "source": "equityzen",
        "scope": "offerings+positions+cash_flows",
        "stage_counts": {"ONGOING": 1, "CLOSED": 0, "EXITED": 0},
        "investments": 1,
        "offerings": [{"slug": WALK_SLUG, "detail": True,
                       "documents": no_documents}],
        "document_blobs": no_documents,
    }
    assert json.loads((run_dir / "investments.json").read_text()) == {
        "ONGOING": _deals(WALK_DID), "CLOSED": _deals(), "EXITED": _deals()}
    assert json.loads((run_dir / "offerings" / WALK_SLUG / "detail.json")
                      .read_text()) == _deals(WALK_DID)


def test_a_crash_mid_walk_leaves_the_run_in_progress(monkeypatch, tmp_path):
    _wire(monkeypatch, _SignedInPage(broken=True), authenticated=True)
    with pytest.raises(RuntimeError, match="synthetic page crash"):
        _download(tmp_path, "--no-documents")
    (run_dir,) = (tmp_path / "bronze").iterdir()
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "in-progress"}
    assert (run_dir / "investments.json").is_file()


def test_a_dry_run_reads_the_list_and_writes_nothing(monkeypatch, tmp_path):
    page = _SignedInPage()
    _wire(monkeypatch, page, authenticated=True)
    rc, bronze_dir = _download(tmp_path, "--dry-run")
    assert rc == 0
    # No offering page is visited, and no run dir is made.
    assert page.visited == [download.PORTFOLIO_URL]
    assert list(bronze_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# A walk that missed something comes back short
# ---------------------------------------------------------------------------

def _run_dir(bronze_dir: Path) -> Path:
    (run_dir,) = bronze_dir.iterdir()
    assert json.loads((run_dir / "run.json").read_text())["status"] == (
        "complete")
    return run_dir


@pytest.mark.parametrize("extra", [[], ["--dry-run"]])
def test_a_stage_whose_tab_gives_no_list_comes_back_short(
        monkeypatch, tmp_path, caplog, extra):
    _wire(monkeypatch, _SignedInPage(silent={"EXITED"}), authenticated=True)
    rc, bronze_dir = _download(tmp_path, "--no-documents", "--timeout", "1",
                               *extra)
    assert rc == download.cli.EXIT_SHORT == 4
    assert "the run came back short: the EXITED list" in caplog.messages
    if not extra:
        manifest = json.loads((_run_dir(bronze_dir) / "run.json").read_text())
        assert manifest["stage_counts"] == {"ONGOING": 1, "CLOSED": 0}


def test_an_offering_without_its_detail_comes_back_short(
        monkeypatch, tmp_path, caplog):
    _wire(monkeypatch, _SignedInPage(answers=False), authenticated=True)
    rc, bronze_dir = _download(tmp_path, "--no-documents", "--timeout", "1")
    assert rc == download.cli.EXIT_SHORT
    assert (f"the run came back short: offering {WALK_SLUG}"
            in caplog.messages)
    manifest = json.loads((_run_dir(bronze_dir) / "run.json").read_text())
    assert manifest["offerings"] == [{"slug": WALK_SLUG, "detail": False}]


class _Blob:
    """The request API's answer to one document fetch."""

    def __init__(self, status: int, content_type: str, body: bytes):
        self.ok, self.status = 200 <= status < 300, status
        self.headers = {"content-type": content_type}
        self._body = body

    def body(self):
        return self._body


def _detail_with(doc_type: str) -> dict:
    """The offering's detail node, with one document of `doc_type`."""
    body = _deals(WALK_DID)
    body["data"]["buyer"]["buyerDeals"]["edges"][0]["node"]["documents"] = [
        {"id": STMT_ID, "documentType": doc_type,
         "downloadUrl": "/documents/synthetic"}]
    return body


def test_a_document_that_fails_comes_back_short(monkeypatch, tmp_path,
                                                caplog):
    request = types.SimpleNamespace(
        get=lambda url, timeout: _Blob(500, "text/html", b"<html></html>"))
    _wire(monkeypatch, _SignedInPage(detail=_detail_with(
        "CAPITAL_ACCOUNT_STATEMENT")), authenticated=True, request=request)
    rc, bronze_dir = _download(tmp_path)
    assert rc == download.cli.EXIT_SHORT
    assert (f"the run came back short: 1 document(s) of offering {WALK_SLUG}"
            in caplog.messages)
    manifest = json.loads((_run_dir(bronze_dir) / "run.json").read_text())
    assert manifest["document_blobs"]["errors"] == 1


def test_a_pdf_served_as_octet_stream_is_saved_as_a_pdf(monkeypatch,
                                                         tmp_path):
    request = types.SimpleNamespace(
        get=lambda url, timeout: _Blob(200, "application/octet-stream", BODY))
    _wire(monkeypatch, _SignedInPage(detail=_detail_with(
        "CAPITAL_ACCOUNT_STATEMENT")), authenticated=True, request=request)
    rc, bronze_dir = _download(tmp_path)
    assert rc == download.cli.EXIT_OK
    blobs = list((_run_dir(bronze_dir) / "documents").rglob("*.*"))
    assert [b.name for b in blobs] == [STMT_SLUG + ".pdf"]


@pytest.mark.parametrize("content_type, body, suffix", [
    ("application/pdf", b"", ".pdf"),
    ("application/octet-stream", b"%PDF-1.7 synthetic", ".pdf"),
    ("application/zip", b"PK synthetic", ".zip"),
    ("application/octet-stream", b"synthetic", ".bin"),
    ("text/html", b"<html></html>", ".bin"),
])
def test_a_blob_is_saved_under_its_file_type(content_type, body, suffix):
    assert download._blob_suffix(content_type, body) == suffix
