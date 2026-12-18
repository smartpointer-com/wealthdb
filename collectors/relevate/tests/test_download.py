"""Tests for relevate's download.py: the dry-run contract + the docdedup
download-avoidance wiring.

Part 1 — dry-run contract. Root AGENTS.md §2: `download --dry-run` walks the
read-only export surfaces (verify the session, enumerate the overview +
document index) but must persist NOTHING under the bronze root
(`--bronze-dir`). A dry-run that left a run dir — even a run.json-only shell —
could be picked up by `load` and land as a dry-run snapshot in silver. These
tests mock the session (no real Relevate calls, no state file) and assert the
invariant. It also pins the run.json status lifecycle `Manifest` writes.

Part 2 — the document download-avoidance walk (`collectorkit.docdedup`), with
no network. Exercises the per-document class mapping, the disk-driven extract
hook, the (doc_id,) keying, and `fetch_documents` end to end over a fake
session, its manifest audit included. Asserts each document kind behaves per
the mode mapping:

  * executed-once immutable kinds not parsed by load (fee statements, pension
    agreements/plans, investor profiles, account-opening docs) → LINKED from a
    prior run, fetch avoided;
  * parsed / tax-adjacent kinds (quarterly reports, credit notes, leaving
    statements) → ALWAYS fetched and content-compared (unchanged one
    hardlinked, a re-issue KEPT — the case link-mode would miss);
  * an unrecognized kind → always fetched (fail-safe);
  * a fetch that yields no PDF → an error; --documents-force bypasses the index;
  * a link-kind doc issued inside the freshness window is re-fetched, not
    linked.

Part 3 — the `--debug` HTTP trace. Asserts the flag defaults off, that the
request choke point records successes, unexpected statuses and transport
failures alike, that a credential in a URL never reaches the file, and that
a dry-run (which walks into a throwaway dir) captures nothing.

Synthetic ids / fileNames / bytes only — no real document ids, names, or
figures.
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
sys.path.insert(0, str(COLLECTOR))

import download  # noqa: E402
from collectorkit import bronze, debugcap, docdedup  # noqa: E402
from collectorkit import session as ck_session  # noqa: E402


class _FakeResp:
    """Minimal stand-in for a requests.Response, enough for
    get_and_save_json's 200 path (status_code / content / json())."""

    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body
        self.content = json.dumps(body).encode("utf-8")
        self.headers: dict[str, str] = {"content-type": "application/json"}

    def json(self) -> dict:
        return self._body


class _FakeSession:
    """Routes the two master-listing GETs the dry-run walk makes, and
    records every URL so the test can prove the read-only walk ran."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def get(self, url, timeout=None, allow_redirects=None):  # noqa: ANN001
        self.urls.append(url)
        if url.endswith(download.EP_INVESTMENT_OVERVIEW):
            return _FakeResp(200, {"portfolios": [
                {"externalId": "ACC1", "id": 100}]})
        if url.endswith(download.EP_DOCUMENTS_INDEX):
            return _FakeResp(200, {"documents": [
                {"id": 1, "createDate": "2026-01-01T00:00:00"}]})
        raise AssertionError(f"unexpected dry-run GET: {url}")


def _patch_session(monkeypatch) -> _FakeSession:
    sess = _FakeSession()
    monkeypatch.setattr(
        download, "new_session_from_state", lambda state_path: (sess, None))
    monkeypatch.setattr(download, "step_probe", lambda session: True)
    return sess


def test_dry_run_persists_nothing_to_bronze(tmp_path, monkeypatch):
    sess = _patch_session(monkeypatch)
    bronze = tmp_path / "bronze"
    bronze.mkdir()

    rc = download.main([
        "--dry-run",
        "--bronze-dir", str(bronze),
        "--state-path", str(tmp_path / "state.json"),
    ])

    # The walk succeeded (session verified, both listings enumerated)...
    assert rc == 0
    assert any(u.endswith(download.EP_INVESTMENT_OVERVIEW) for u in sess.urls)
    assert any(u.endswith(download.EP_DOCUMENTS_INDEX) for u in sess.urls)

    # ...but NOTHING was written under the bronze root: no run dir, no
    # run.json shell, no endpoint dumps. This is the invariant.
    assert list(bronze.rglob("*")) == []


def test_dry_run_does_not_create_bronze_dir(tmp_path, monkeypatch):
    # Even the bronze root itself must not be materialized by a dry-run:
    # a real run's run_dir.mkdir(parents=True) would create it, a dry-run
    # must not touch --bronze-dir at all.
    _patch_session(monkeypatch)
    bronze = tmp_path / "bronze_absent"

    rc = download.main([
        "--dry-run",
        "--bronze-dir", str(bronze),
        "--state-path", str(tmp_path / "state.json"),
    ])

    assert rc == 0
    assert not bronze.exists()


@pytest.mark.parametrize("fails, status", [(False, 0), (True, 4)])
def test_an_endpoint_that_failed_makes_the_run_short(
        tmp_path, monkeypatch, fails, status):
    _patch_session(monkeypatch)

    def _accounts(session, run_dir, manifest, **kw):
        if fails:
            manifest.add_error(endpoint="/synthetic", status=500,
                               message="synthetic")
        return {"portfolios": []}
    monkeypatch.setattr(download, "fetch_accounts_phase", _accounts)
    bronze_dir = tmp_path / "bronze"
    rc = download.main([
        "--mode", "accounts",
        "--bronze-dir", str(bronze_dir),
        "--state-path", str(tmp_path / "state.json"),
    ])
    assert rc == status
    [run] = bronze_dir.glob("*/run.json")
    assert json.loads(run.read_text())["status"] == "complete"


class _TextResp:
    """A 200 whose body is not JSON, as a gateway's error page is."""
    status_code = 200
    content = b"<html>Service unavailable</html>"
    headers = {"content-type": "text/html"}

    def json(self):
        raise ValueError("not JSON")


def test_an_answer_that_is_not_json_is_an_error_and_is_not_saved(
        tmp_path, monkeypatch):
    # The loader reads every saved file as JSON.
    sess = _patch_session(monkeypatch)
    answer = sess.get

    def get(url, **kw):
        if url.endswith(download.EP_SSO_CLAIMS):
            return _TextResp()
        if url.endswith(download.EP_INVESTMENT_OVERVIEW):
            return answer(url, **kw)
        return _FakeResp(200, {})
    sess.get = get
    bronze_dir = tmp_path / "bronze"
    rc = download.main(["--mode", "all", "--no-documents",
                        "--limit-portfolios", "0",
                        "--bronze-dir", str(bronze_dir),
                        "--state-path", str(tmp_path / "state.json")])
    assert rc == download.cli.EXIT_SHORT
    [run] = bronze_dir.glob("*/run.json")
    manifest = json.loads(run.read_text())
    assert manifest["status"] == "complete"
    assert manifest["errors"] == [{"endpoint": download.EP_SSO_CLAIMS,
                                   "status": 200,
                                   "message": "body is not JSON"}]
    assert not (run.parent / "accounts" / "sso-claims.json").exists()
    assert (run.parent / "accounts" / "contact-messages.json").is_file()
    import load
    assert load.main(["--silver-db", str(tmp_path / "relevate.db"),
                      "--bronze-dir", str(bronze_dir)]) == 0


def test_a_portfolio_without_an_id_makes_the_run_short(tmp_path, caplog):
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    manifest = download.Manifest(run, mode="all", dry_run=False)
    download.fetch_portfolio(None, {"externalId": "ACC-SYNTHETIC-77"}, run,
                             manifest, year_from=2024, year_to=2024)
    assert [e["message"] for e in manifest.data["errors"]] == [
        "a portfolio states no id or no externalId"]
    assert "id missing, externalId …C-77" in caplog.text
    assert "ACC-SYNTHETIC-77" not in caplog.text


def test_the_log_masks_the_ids_in_an_endpoint():
    assert download._masked(download.ep_deposits(1234567) + "?year=2024") == (
        "/middlelayer/v2/Portfolio/…4567/deposits?year=2024")
    assert download._masked(download.ep_document(7654321)) == (
        "/middlelayer/v2/document/…4321")
    assert download._masked(
        "Max retries exceeded with url: /middlelayer/v2/Portfolio/proposal/"
        "1234567/modelportfolio (Caused by timeout)") == (
        "Max retries exceeded with url: /middlelayer/v2/Portfolio/proposal/"
        "…4567/modelportfolio (Caused by timeout)")


def test_a_failed_request_is_logged_without_the_portfolio_id(tmp_path, caplog):
    class _Down:
        def get(self, url, **kw):
            raise download.RequestException(f"no route to {url}")
    manifest = _FakeManifest()
    assert download.get_and_save_json(
        _Down(), download.ep_fees(1234567), tmp_path / "fees.json", manifest,
        relative_to=tmp_path) is None
    assert "1234567" not in caplog.text
    assert "…4567/fees" in caplog.text
    # The manifest, which stays in bronze, names the endpoint whole.
    assert manifest.errors[0]["endpoint"] == download.ep_fees(1234567)


def test_a_probe_that_cannot_tell_downloads_nothing(tmp_path, monkeypatch):
    # No answer is no dead session: no one is asked to sign in.
    _patch_session(monkeypatch)
    monkeypatch.setattr(download, "step_probe", lambda session: None)
    bronze = tmp_path / "bronze"
    rc = download.main([
        "--bronze-dir", str(bronze),
        "--state-path", str(tmp_path / "state.json"),
    ])
    assert rc == download.cli.EXIT_NO_VERDICT
    assert not bronze.exists()


def test_no_state_file_needs_a_login(tmp_path):
    rc = download.main([
        "--dry-run",
        "--bronze-dir", str(tmp_path / "bronze"),
        "--state-path", str(tmp_path / "absent.json"),
    ])
    assert rc == download.cli.EXIT_NEEDS_PERSON


def test_a_dead_session_needs_a_login(tmp_path, monkeypatch):
    _patch_session(monkeypatch)
    monkeypatch.setattr(download, "step_probe", lambda session: False)
    bronze = tmp_path / "bronze"
    rc = download.main([
        "--bronze-dir", str(bronze),
        "--state-path", str(tmp_path / "state.json"),
    ])
    assert rc == download.cli.EXIT_NEEDS_PERSON
    assert not bronze.exists()


def test_session_from_state_carries_the_dashboard_headers(tmp_path):
    # The download session is login's session with the SPA's dashboard
    # Referer and its literal-undefined Authorization, plus the stored
    # cookies.
    state = tmp_path / "state.json"
    ck_session.save_state(state, {
        "minted_at": "2099-01-01T00:00:00+00:00",
        "cookies": [{"name": "AL_SESS-S", "value": "synthetic",
                     "domain": "portal.pens-expert.ch", "path": "/"}]})
    sess, minted_at = download.new_session_from_state(state)
    assert minted_at == "2099-01-01T00:00:00+00:00"
    assert sess.headers["Authorization"] == "bearer undefined"
    assert sess.headers["Referer"] == download.DASHBOARD_REFERER
    assert sess.headers["Sec-Fetch-Site"] == "same-origin"
    assert sess.cookies.get("AL_SESS-S") == "synthetic"


def _manifest_on_disk(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text())


def test_manifest_is_in_progress_from_construction(tmp_path):
    run_dir = tmp_path / "20260101T000000Z"
    manifest = download.Manifest(run_dir, mode="all", dry_run=False)
    on_disk = _manifest_on_disk(run_dir)
    assert on_disk["status"] == "in-progress"
    assert on_disk["mode"] == "all" and on_disk["dry_run"] is False
    assert on_disk["ended_at"] is None
    manifest.add_file("accounts/overview.json")
    manifest.add_error(endpoint="/x", status=500, message="synthetic")
    on_disk = _manifest_on_disk(run_dir)
    assert on_disk["status"] == "in-progress"
    assert on_disk["files"] == ["accounts/overview.json"]
    assert on_disk["errors"] == [
        {"endpoint": "/x", "status": 500, "message": "synthetic"}]
    assert not bronze.run_is_loadable(run_dir)


def test_manifest_finishes_with_its_terminal_status(tmp_path):
    for status in ("complete", "incomplete"):
        run_dir = tmp_path / status
        manifest = download.Manifest(run_dir, mode="all", dry_run=False)
        manifest.finish(status=status)
        on_disk = _manifest_on_disk(run_dir)
        assert on_disk["status"] == status
        assert on_disk["ended_at"] is not None
        assert bronze.run_is_loadable(run_dir) is (status == "complete")


def test_a_dry_run_manifest_ends_dry_run(tmp_path):
    run_dir = tmp_path / "20260101T000000Z"
    download.Manifest(run_dir, mode="all", dry_run=True).finish(
        status="dry-run")
    on_disk = _manifest_on_disk(run_dir)
    assert on_disk["status"] == "dry-run" and on_disk["dry_run"] is True


# ============================================================
# Part 2 — docdedup download-avoidance wiring (no network)
# ============================================================

# Synthetic ids / fileNames / bytes only.
DOC_ID_FEE = 1001        # link kind      (quarterly_fee — unparsed, immutable)
DOC_ID_REPORT = 2002     # fetch-verify   (quarterly_report — parsed)
DOC_ID_CREDIT = 3003     # fetch-verify   (credit_note — parsed)
DOC_ID_OTHER = 4004      # unknown kind   → fetch-verify (fail-safe)

FEE_NAME = "Gebührenabrechnung"        # → quarterly_fee
REPORT_NAME = "Quartalsbericht"        # → quarterly_report
CREDIT_NAME = "Gutschriftsanzeige"     # → credit_note
OTHER_NAME = "Some Unlabeled Notice"  # → other

BODY = b"%PDF-1.4 synthetic body " + b"x" * 200
BODY2 = b"%PDF-1.4 corrected synthetic body " + b"y" * 200

OLD_TS = "20200101T010000Z"
CUR = "20260201T010000Z"
# A createDate well outside the default 35-day freshness window, so a prior doc
# is indexed (and thus link-eligible) regardless of when the suite runs.
OLD_CREATE = "2020-01-01T00:00:00"


def _prior_run(root: Path, doc_id: int, body: bytes, file_name: str, *,
               create_date: str = OLD_CREATE, status: str = "complete") -> Path:
    """A synthetic COMPLETE prior relevate run holding one document PDF plus the
    documents/index.json entry the extract hook reads its createDate from."""
    d = root / OLD_TS
    docs = d / "documents"
    docs.mkdir(parents=True)
    (docs / f"{doc_id}.pdf").write_bytes(body)
    (docs / "index.json").write_text(json.dumps(
        {"documents": [{"id": doc_id, "fileName": file_name,
                        "createDate": create_date}]}))
    (d / "run.json").write_text(json.dumps({"status": status}))
    return d


class _BinResp:
    """A requests.Response stand-in for a document GET."""

    def __init__(self, body: bytes, ctype: str) -> None:
        self.status_code = 200
        self.content = body
        self.headers = {"content-type": ctype}


class _DocSession:
    """Serves the documents index and one body per document id, and
    records every document GET so a test can tell whether a fetch ran."""

    def __init__(self, entries: list, bodies: dict, ctype: str) -> None:
        self.entries, self.bodies, self.ctype = entries, bodies, ctype
        self.calls: list[int] = []

    def get(self, url, timeout=None, allow_redirects=None):  # noqa: ANN001
        if url.endswith(download.EP_DOCUMENTS_INDEX):
            return _FakeResp(200, {"documents": self.entries})
        for doc_id, body in self.bodies.items():
            if url.endswith(download.ep_document(doc_id)):
                self.calls.append(doc_id)
                return _BinResp(body, self.ctype)
        raise AssertionError(f"unexpected GET: {url}")


def _fetch(run: Path, doc_id: int, file_name: str, body: bytes, *,
           force: bool = False, ctype: str = "application/pdf"):
    """Run download.fetch_documents over a one-document index, against
    the prior runs beside `run`. Returns (the manifest's documents audit,
    the document ids actually fetched)."""
    sess = _DocSession([{"id": doc_id, "fileName": file_name,
                         "createDate": OLD_CREATE}], {doc_id: body}, ctype)
    manifest = download.Manifest(run, mode="full", dry_run=False)
    download.fetch_documents(
        sess, run, manifest, limit=None, since=date(2000, 1, 1),
        until=date(2100, 1, 1), force=force)
    counts = manifest.documents()
    counts["run_errors"] = manifest.data["errors"]
    assert counts["total"] == 1
    # The audit is flushed to the run's manifest, not only held in memory.
    on_disk = json.loads((run / "run.json").read_text())["documents"]
    assert on_disk == {k: v for k, v in counts.items() if k != "run_errors"}
    return counts, sess.calls


def _ino(p: Path) -> int:
    return p.stat().st_ino


# ------------------------------------------------------------
# Document-class mapping
# ------------------------------------------------------------

def test_document_class_mapping():
    # Parsed / tax-adjacent kinds → fetch-verify (reports + credit notes are
    # mutable; a leaving statement is tax-adjacent — all resolve to fetch-verify).
    assert download._document_class(
        {"fileName": REPORT_NAME}) == docdedup.CLASS_MUTABLE
    assert download._document_class(
        {"fileName": CREDIT_NAME}) == docdedup.CLASS_MUTABLE
    assert download._document_class(
        {"fileName": "Leaving statement"}) == docdedup.CLASS_TAX
    for name in (REPORT_NAME, CREDIT_NAME, "Leaving statement"):
        assert docdedup.mode_for_class(
            download._document_class({"fileName": name})) \
            == docdedup.MODE_FETCH_VERIFY
    # Executed-once immutable, unparsed kinds → link.
    for name in ("Gebührenabrechnung", "Fee statement", "Vorsorgevereinbarung",
                 "Pension Agreement", "Pension Plan", "Anlegerprofil",
                 "Investor profile", "Eröffnung / Eintritt"):
        assert download._document_class(
            {"fileName": name}) == docdedup.CLASS_IMMUTABLE
        assert docdedup.mode_for_class(
            download._document_class({"fileName": name})) == docdedup.MODE_LINK
    # Unknown / absent fileName → unclassified → fetch-verify (the safe default).
    assert download._document_class({"fileName": "Random unlabeled file"}) is None
    assert download._document_class({"fileName": None}) is None
    assert download._document_class({}) is None
    assert docdedup.mode_for_class(None) == docdedup.MODE_FETCH_VERIFY


# ------------------------------------------------------------
# extract_relevate (disk-driven)
# ------------------------------------------------------------

def test_extract_relevate_yields_docrefs(tmp_path):
    prior = _prior_run(tmp_path, DOC_ID_REPORT, BODY, REPORT_NAME)
    refs = list(download.extract_relevate(prior, None))
    assert len(refs) == 1
    ref = refs[0]
    assert ref.key == (DOC_ID_REPORT,)
    assert ref.doc_date == date(2020, 1, 1)
    assert ref.relpath == f"documents/{DOC_ID_REPORT}.pdf"


def test_extract_relevate_skips_noise(tmp_path):
    prior = _prior_run(tmp_path, DOC_ID_REPORT, BODY, REPORT_NAME)
    docs = prior / "documents"
    # A non-PDF shell left for an unexpected content type is ignored.
    (docs / f"{DOC_ID_OTHER}.unexpected.json").write_text("{}")
    # A non-numeric stem is ignored.
    (docs / "notanumber.pdf").write_bytes(BODY)
    # A symlinked PDF is never followed.
    external = tmp_path / "external.pdf"
    external.write_bytes(BODY)
    (docs / "9999.pdf").symlink_to(external)
    keys = {r.key for r in download.extract_relevate(prior, None)}
    assert keys == {(DOC_ID_REPORT,)}


def test_extract_relevate_no_documents_dir(tmp_path):
    d = tmp_path / OLD_TS
    d.mkdir()
    assert list(download.extract_relevate(d, None)) == []


def test_extract_relevate_missing_index_leaves_date_none(tmp_path):
    # No index.json → the PDF is still indexed by (doc_id,), but with no
    # pre-fetch date, so the freshness window never applies to it.
    d = tmp_path / OLD_TS
    docs = d / "documents"
    docs.mkdir(parents=True)
    (docs / f"{DOC_ID_FEE}.pdf").write_bytes(BODY)
    refs = list(download.extract_relevate(d, None))
    assert len(refs) == 1
    assert refs[0].key == (DOC_ID_FEE,)
    assert refs[0].doc_date is None


# ------------------------------------------------------------
# End-to-end dispatch by class
# ------------------------------------------------------------

def test_immutable_doc_is_linked(tmp_path):
    # An executed-once immutable, unparsed kind (fee statement) identical to a
    # prior run is hardlinked in — the fetch-avoidance win, safe because load
    # never parses it.
    prior = _prior_run(tmp_path, DOC_ID_FEE, BODY, FEE_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_FEE, FEE_NAME, BODY)
    assert counts["linked"] == 1
    assert calls == []                               # fetch avoided
    linked = run / "documents" / f"{DOC_ID_FEE}.pdf"
    assert _ino(linked) == _ino(prior / "documents" / f"{DOC_ID_FEE}.pdf")
    assert linked.read_bytes() == BODY


def test_parsed_report_unchanged_is_verified(tmp_path):
    # A quarterly report is fetch-verify (parsed → restatement-prone), NOT link:
    # it is ALWAYS fetched, and a byte-identical prior is hardlinked only to
    # reclaim disk (never a fetch-skipping stale link).
    prior = _prior_run(tmp_path, DOC_ID_REPORT, BODY, REPORT_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_REPORT, REPORT_NAME, BODY)
    assert counts["verified"] == 1
    assert calls == [DOC_ID_REPORT]                  # report ALWAYS fetched
    fetched = run / "documents" / f"{DOC_ID_REPORT}.pdf"
    assert _ino(fetched) == _ino(prior / "documents" / f"{DOC_ID_REPORT}.pdf")


def test_parsed_report_restated_is_kept(tmp_path):
    # The correctness case link-mode would get wrong: a quarterly report whose
    # bytes change between runs (a restatement under a stable Relevate id) is
    # fetched and its NEW bytes kept — never linked to a stale prior that would
    # feed a superseded position/cash figure into historical_position_snapshots.
    prior = _prior_run(tmp_path, DOC_ID_REPORT, BODY, REPORT_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, _ = _fetch(run, DOC_ID_REPORT, REPORT_NAME, BODY2)
    assert counts["changed"] == 1
    fetched = run / "documents" / f"{DOC_ID_REPORT}.pdf"
    assert fetched.read_bytes() == BODY2             # restated content kept
    assert (prior / "documents" / f"{DOC_ID_REPORT}.pdf").read_bytes() == BODY


def test_credit_note_corrected_is_kept(tmp_path):
    # A credit note is parsed into transactions; a re-issue under a stable id is
    # fetched and its NEW bytes kept, never linked to stale.
    _prior_run(tmp_path, DOC_ID_CREDIT, BODY, CREDIT_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, _ = _fetch(run, DOC_ID_CREDIT, CREDIT_NAME, BODY2)
    assert counts["changed"] == 1
    fetched = run / "documents" / f"{DOC_ID_CREDIT}.pdf"
    assert fetched.read_bytes() == BODY2


def test_unknown_kind_is_fetch_verified(tmp_path):
    # An unclassified kind is fetch-verified (the safe default): ALWAYS fetched,
    # but a byte-identical prior is still deduped to a hardlink.
    prior = _prior_run(tmp_path, DOC_ID_OTHER, BODY, OTHER_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_OTHER, OTHER_NAME, BODY)
    assert counts["verified"] == 1                   # fetched, then deduped
    assert calls == [DOC_ID_OTHER]                   # the fetch DID run
    fetched = run / "documents" / f"{DOC_ID_OTHER}.pdf"
    assert _ino(fetched) == _ino(prior / "documents" / f"{DOC_ID_OTHER}.pdf")


def test_a_linked_document_must_still_be_a_pdf(tmp_path):
    """link-mode never re-fetches, so a prior copy that is an error page or a
    url envelope would be hardlinked forward for ever. Relevate's own fetch
    already refuses a non-PDF content type, so this is belt-and-braces here —
    but the guard costs five bytes and the failure it prevents is permanent."""
    _prior_run(tmp_path, DOC_ID_FEE, b'{"url": "https://cdn.example/x.pdf"}', FEE_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_FEE, FEE_NAME, BODY)
    assert counts["fetched"] == 1           # not linked
    assert len(calls) == 1
    assert (run / "documents" / f"{DOC_ID_FEE}.pdf").read_bytes() == BODY


def test_link_kind_within_freshness_window_is_refetched(tmp_path):
    # A link-kind doc issued inside the default 35-day freshness window is left
    # out of the index and re-fetched rather than linked — the safety margin
    # against a just-issued doc still being corrected under its id.
    recent = (date.today() - timedelta(days=5)).isoformat() + "T00:00:00"
    prior = _prior_run(tmp_path, DOC_ID_FEE, BODY, FEE_NAME, create_date=recent)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_FEE, FEE_NAME, BODY)
    assert counts["fetched"] == 1                    # re-fetched, not linked
    assert calls == [DOC_ID_FEE]
    fetched = run / "documents" / f"{DOC_ID_FEE}.pdf"
    assert _ino(fetched) != _ino(prior / "documents" / f"{DOC_ID_FEE}.pdf")


def test_documents_force_bypasses_index(tmp_path):
    prior = _prior_run(tmp_path, DOC_ID_REPORT, BODY, REPORT_NAME)
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_REPORT, REPORT_NAME, BODY, force=True)
    assert counts["fetched"] == 1                    # forced fetch, no hardlink
    assert calls == [DOC_ID_REPORT]
    fetched = run / "documents" / f"{DOC_ID_REPORT}.pdf"
    assert _ino(fetched) != _ino(prior / "documents" / f"{DOC_ID_REPORT}.pdf")


# ------------------------------------------------------------
# Audit tally
# ------------------------------------------------------------

def test_fetch_failure_is_error(tmp_path):
    # A body that is not a PDF yields no PDF: it is saved beside the target
    # as <id>.unexpected.<ext>, its content type is noted in the audit, and
    # the document is tallied under errors.
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, calls = _fetch(run, DOC_ID_REPORT, REPORT_NAME, b"<html/>",
                           ctype="text/html")
    assert calls == [DOC_ID_REPORT]
    assert counts["errors"] == 1
    assert counts["unexpected_content_type"] == [
        {"id": DOC_ID_REPORT, "content_type": "text/html"}]
    docs = run / "documents"
    assert not (docs / f"{DOC_ID_REPORT}.pdf").exists()
    assert (docs / f"{DOC_ID_REPORT}.unexpected.html").read_bytes() == b"<html/>"
    # A page in place of the document makes the run short.
    assert counts["run_errors"] == [{
        "endpoint": download.ep_document(DOC_ID_REPORT), "status": 200,
        "message": "text/html in place of the document"}]


def test_a_document_of_another_file_type_is_no_error_of_the_run(tmp_path):
    # Relevate holds the document in this form, in every run: the run has
    # it, so it is not short.
    run = bronze.run_dir(tmp_path, CUR)
    run.mkdir()
    counts, _ = _fetch(run, DOC_ID_REPORT, REPORT_NAME, b"PK synthetic",
                       ctype="application/zip")
    assert counts["errors"] == 1
    assert counts["run_errors"] == []
    assert (run / "documents" / f"{DOC_ID_REPORT}.unexpected.bin").is_file()


# ============================================================
# Part 3 — the --debug HTTP trace (no network)
# ============================================================

class _FakeManifest:
    """The slice of Manifest get_and_save_json touches."""

    def __init__(self) -> None:
        self.errors: list[dict] = []
        self.files: list[str] = []

    def add_error(self, **kw) -> None:
        self.errors.append(kw)

    def add_file(self, rel: str) -> None:
        self.files.append(rel)


def _trace(tmp_path):
    return debugcap.HttpTrace(tmp_path, log=download.logger, enabled=True)


def _lines(tmp_path):
    p = tmp_path / debugcap.SCREENSHOTS_DIR / debugcap.HttpTrace.FILENAME
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _get_json(tmp_path, session, *, trace):
    return download.get_and_save_json(
        session, download.EP_INVESTMENT_OVERVIEW,
        tmp_path / "accounts" / "investment-overview.json",
        _FakeManifest(), relative_to=tmp_path, trace=trace)


def test_debug_parses_and_defaults_off():
    base = ["--bronze-dir", "/x"]
    assert download.parse_args(base).debug is False
    assert download.parse_args([*base, "--debug"]).debug is True


def test_untraced_request_writes_nothing(tmp_path):
    # The default trace is disabled, so a request records nothing.
    download.get_and_save_json(
        _FakeSession(), download.EP_INVESTMENT_OVERVIEW,
        tmp_path / "accounts" / "investment-overview.json",
        _FakeManifest(), relative_to=tmp_path)
    assert not (tmp_path / debugcap.SCREENSHOTS_DIR).exists()


def test_trace_records_a_request(tmp_path):
    _get_json(tmp_path, _FakeSession(), trace=_trace(tmp_path))
    entry = _lines(tmp_path)[0]
    assert (entry["method"], entry["status"]) == ("GET", 200)
    assert entry["url"].endswith(download.EP_INVESTMENT_OVERVIEW)
    assert entry["headers"]["content-type"] == "application/json"


def test_trace_records_a_transport_failure(tmp_path):
    # The walk records the error in its manifest and carries on; the trace
    # is what says how long it hung and what it was reaching for.
    class _Dead:
        def get(self, url, timeout=None, allow_redirects=None):
            raise download.RequestException("connection reset")

    assert _get_json(tmp_path, _Dead(), trace=_trace(tmp_path)) is None
    entry = _lines(tmp_path)[0]
    assert "status" not in entry          # nothing came back to carry one
    assert "connection reset" in entry["error"]


def test_trace_records_an_unexpected_status(tmp_path):
    # A session that has quietly died answers 302 to the login page, not an
    # error — exactly the case bronze alone cannot explain.
    class _Redirect:
        def get(self, url, timeout=None, allow_redirects=None):
            return _FakeResp(302, {})

    assert _get_json(tmp_path, _Redirect(), trace=_trace(tmp_path)) is None
    assert _lines(tmp_path)[0]["status"] == 302


def test_trace_redacts_a_credential_query_param(tmp_path):
    class _WithToken:
        def get(self, url, timeout=None, allow_redirects=None):
            return _FakeResp(200, {"portfolios": []})

    download.get_and_save_json(
        _WithToken(), download.EP_INVESTMENT_OVERVIEW + "?token=SYNTHETIC_TOKEN",
        tmp_path / "x.json", _FakeManifest(), relative_to=tmp_path,
        trace=_trace(tmp_path))
    assert "SYNTHETIC_TOKEN" not in json.dumps(_lines(tmp_path))


def test_dry_run_with_debug_persists_nothing_to_bronze(tmp_path, monkeypatch):
    # A dry-run walks into a throwaway temp dir, so --debug captures
    # nothing and the bronze root stays untouched.
    _patch_session(monkeypatch)
    bronze_dir = tmp_path / "bronze"
    bronze_dir.mkdir()

    rc = download.main([
        "--dry-run", "--debug",
        "--bronze-dir", str(bronze_dir),
        "--state-path", str(tmp_path / "state.json"),
    ])

    assert rc == 0
    assert list(bronze_dir.rglob("*")) == []
