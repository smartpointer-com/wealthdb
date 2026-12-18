"""
Unit tests for the cost-basis facts silver carries (migrations 0004, 0005).

Covers the exercise detail matched to the certificate it produced, the
capital-account statement's inception-to-date lines, the fund's accepted
date, the K-1 rows of each tax document (collectorkit.k1 reads the
face page; its tests cover the reader), the migrations' effect on rows loaded before them, and one bronze run loaded
end to end. Synthetic data only: invented ids, labels, dates and figures.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import zipfile
from pathlib import Path

import captable
import common
import exercises
import fund_documents
import load
from collectorkit import extract, pdftotext, silver
from conftest import MIGRATIONS_DIR, docs_dir, load_one


# ---- exercise detail -> certificate ----------------------------------------

def _xlsx(path: Path, *, label: str, date: str, shares, price, fmv) -> None:
    """A minimal exercise-detail xlsx: inline-string labels, numeric values
    trailing them, as Carta lays the sheet out."""
    def text(ref, s):
        return f'<c r="{ref}" t="inlineStr"><is><t>{s}</t></is></c>'

    def num(ref, v):
        return f'<c r="{ref}"><v>{v}</v></c>'

    rows = [
        text("A1", f"Exercise details for {label} (Example Holder)"),
        text("A4", f"Grant exercised on {date} - Cash exercise"),
        text("A5", "Shares exercised") + num("C5", shares),
        text("A6", "Exercise price") + num("C6", price),
        text("A8", "Fair market value on exercise date") + num("C8", fmv),
    ]
    sheet = ('<worksheet xmlns="http://schemas.openxmlformats.org/'
             'spreadsheetml/2006/main"><sheetData>'
             + "".join(f"<row>{r}</row>" for r in rows)
             + "</sheetData></worksheet>")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)


def _captable_edir(root: Path) -> Path:
    """One option grant (ES-1, id 11) exercised three times, and the four
    certificates on file: two of 1000 shares and one of 500 from ES-1, and
    one bought outright."""
    edir = root / "entities" / "corp_7"
    edir.mkdir(parents=True)
    (edir / "options.json").write_text(json.dumps({"rows": [
        {"id": 11, "label": "ES-1", "exercise_price": 0.5,
         "exercised": 2500, "quantity": 4000},
    ]}))
    (edir / "shares.json").write_text(json.dumps({"rows": [
        {"id": 21, "label": "CS-1", "exercise_from": "ES-1",
         "exercise_type": "ISO", "quantity": 1000, "cost": 500.0,
         "issue_date": "03/04/2098"},
        {"id": 22, "label": "CS-2", "exercise_from": "ES-1",
         "exercise_type": "NSO", "quantity": 1000, "cost": 500.0,
         "issue_date": "09/20/2098"},
        {"id": 23, "label": "CS-3", "exercise_from": "ES-1",
         "exercise_type": "NSO", "quantity": 500, "cost": 250.0,
         "issue_date": "06/02/2098"},
        {"id": 24, "label": "CS-4", "exercise_from": None,
         "exercise_type": None, "quantity": 10, "cost": 10.0,
         "issue_date": "01/01/2098"},
    ]}))
    xdir = edir / "exercises"
    _xlsx(xdir / "grant_11_er_31.xlsx", label="ES-1", date="03/01/2098",
          shares=1000, price=0.5, fmv=1.25)
    _xlsx(xdir / "grant_11_er_32.xlsx", label="ES-1", date="09/02/2098",
          shares=1000, price=0.5, fmv=2.5)
    _xlsx(xdir / "grant_11_er_33.xlsx", label="ES-1", date="06/01/2098",
          shares=500, price=0.5, fmv=2.0)
    return edir


def test_exercise_xlsx_reads_the_grant_from_its_title(tmp_path):
    p = tmp_path / "x.xlsx"
    _xlsx(p, label="ES-9", date="12/31/2098", shares=40, price=1, fmv=3.5)
    assert exercises._parse_exercise_xlsx(p) == {
        "grant_label": "ES-9", "date": "12/31/2098", "shares": "40",
        "exercise_price": "1", "fmv": "3.5"}


def test_each_certificate_takes_the_exercise_behind_it(tmp_path):
    edir = _captable_edir(tmp_path)
    matched = exercises._match_exercises(edir, exercises._read_exercises(edir))
    # Within a grant and a quantity, each certificate, oldest first, takes
    # the oldest exercise dated on or before its issue date.
    assert {cid: (ex["date"], ex["fmv"]) for cid, ex in matched.items()} == {
        21: ("03/01/2098", "1.25"),
        22: ("09/02/2098", "2.5"),
        23: ("06/01/2098", "2.0"),
    }


def test_a_certificate_issued_before_any_exercise_is_left_unmatched(tmp_path):
    edir = _captable_edir(tmp_path)
    shares = json.loads((edir / "shares.json").read_text())
    shares["rows"][0]["issue_date"] = "02/01/2098"   # before its exercise
    (edir / "shares.json").write_text(json.dumps(shares))
    matched = exercises._match_exercises(edir, exercises._read_exercises(edir))
    # CS-1 cannot take an exercise dated after it; CS-2 still takes the
    # older of the two 1000-share exercises.
    assert 21 not in matched
    assert matched[22]["date"] == "03/01/2098"


def test_the_xlsx_title_names_the_grant_when_no_grant_list_does(tmp_path):
    edir = _captable_edir(tmp_path)
    (edir / "options.json").write_text(json.dumps({"rows": []}))
    matched = exercises._match_exercises(edir, exercises._read_exercises(edir))
    assert sorted(matched) == [21, 22, 23]


def test_share_rows_carry_their_exercise_and_its_type(migrated, tmp_path):
    edir = _captable_edir(tmp_path)
    matched = exercises._match_exercises(edir, exercises._read_exercises(edir))
    captable.load_securities(migrated, 0, 7, edir, held=True, val_price=None,
                         exercises=matched)
    rows = migrated.execute(
        "SELECT security_type, security_external_id, exercise_type, "
        "exercise_date, exercise_fmv FROM securities "
        "ORDER BY security_type, security_external_id").fetchall()
    assert rows == [
        ("option", 11, None, None, None),
        ("share", 21, "ISO", "03/01/2098", 1.25),
        ("share", 22, "NSO", "09/02/2098", 2.5),
        ("share", 23, "NSO", "06/01/2098", 2.0),
        ("share", 24, None, None, None),
    ]


def test_last_exercise_fmv_is_the_latest_exercise(tmp_path):
    edir = _captable_edir(tmp_path)
    assert exercises._last_exercise_fmv(exercises._read_exercises(edir)) == 2.5
    assert exercises._last_exercise_fmv([]) is None


# ---- capital-account statement ---------------------------------------------

_STATEMENT = """\
Statement of changes in investor's capital
                                 Statement period   Year to date   Inception to date
Beginning of period          $          93,940   $      85,422   $             —
Capital contributions                   10,371         20,683            103,457
Capital distributions                        —        (1,623)            (1,623)
Management fees                         (1,047)        (2,091)            (6,139)
Net operating income (loss)                 113            227                731
Net realized gain (loss)                     —              —                  —
Net unrealized gain (loss)               4,219          5,173             12,846
Carried interest accrued                  (843)        (1,038)            (2,519)
Ending balance               $         106,753   $     106,753   $        106,753
"""


def test_statement_states_every_inception_to_date_line():
    assert fund_documents._statement_from_text(_STATEMENT) == {
        "net_asset_value": "106753",
        "capital_contributed": "103457.00",
        "management_fees": "-6139",
        "net_operating_income": "731",
        "realized_gain": "0",            # the nil dash is a stated zero
        "unrealized_gain": "12846",
        "carried_interest": "-2519",
    }


def test_a_statement_without_a_line_leaves_it_null():
    text = "\n".join(line for line in _STATEMENT.splitlines()
                     if not line.startswith("Carried interest"))
    assert fund_documents._statement_from_text(text)["carried_interest"] is None


def test_statement_flows_read_the_nil_dash_as_zero():
    text = "Capital distributions     —     —     —\n"
    assert fund_documents._statement_flows_from_text(text) == (None, 0.0)


def _partner_metrics(edir: Path, *, sharing: str, accepted: str | None) -> None:
    (edir / "fund-admin").mkdir(parents=True, exist_ok=True)
    (edir / "fund-admin" / "partner-metrics.json").write_text(json.dumps([{
        "partner": {"fund_id": "f-1", "fund_currency": "USD",
                    "accepted_date": accepted},
        "metrics": {"commitment": "247913.58", "net_asset_value": "104286.37",
                    "capital_contributed": "98765.43"},
        "sharing_date": sharing,
    }]))


def _two_funds(edir: Path, ids: tuple) -> None:
    """A partner-metrics answer that lists two funds, as each fund entity's
    dir of one login holds it."""
    (edir / "fund-admin").mkdir(parents=True, exist_ok=True)
    (edir / "fund-admin" / "partner-metrics.json").write_text(json.dumps([
        {"partner": {"fund_id": fund_id, "fund_currency": "USD"},
         "metrics": {"net_asset_value": nav}, "sharing_date": sharing}
        for fund_id, nav, sharing in zip(
            ids, ("104286.37", "58193.12"), ("12/31/2098", "09/30/2098"),
            strict=True)]))


def test_each_of_two_funds_reads_its_own_partner_metrics(migrated, tmp_path):
    for eid in (9, 12):
        edir = tmp_path / f"fund_{eid}"
        _two_funds(edir, (9, "12"))
        assert load.load_fund_metrics(migrated, eid, eid, edir) == 1
    assert load._fund_sharing_date(tmp_path / "fund_12", 12) == "09/30/2098"
    assert migrated.execute(
        "SELECT entity_external_id, net_asset_value, sharing_date "
        "FROM fund_metrics ORDER BY 1").fetchall() == [
            (9, "104286.37", "12/31/2098"), (12, "58193.12", "09/30/2098")]


def test_two_funds_of_which_none_names_the_entity_are_not_read(
        migrated, tmp_path, caplog):
    edir = tmp_path / "fund_9"
    _two_funds(edir, ("f-1", "f-2"))
    with caplog.at_level("WARNING", logger="carta.load"):
        assert load.load_fund_metrics(migrated, 0, 9, edir) == 0
    assert load._fund_sharing_date(edir, 9) is None
    assert "partner-metrics lists 2 funds and none names this one" in caplog.text
    assert migrated.execute("SELECT COUNT(*) FROM fund_metrics").fetchone() == (0,)


def test_a_rich_text_string_keeps_the_later_strings_in_place(tmp_path):
    # A shared string in rich text holds one <t> per run of formatting.
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    strings = (f'<sst xmlns="{ns}">'
               "<si><r><t>Exercise details for </t></r><r><t>ES-9</t></r>"
               "<r><t> (Example Holder)</t></r></si>"
               "<si><t>Grant exercised on 12/31/2098 - Cash exercise</t></si>"
               "<si><t>Shares exercised</t></si>"
               "<si><t>Fair market value on exercise date</t></si></sst>")
    cells = "".join(
        f'<row><c t="s"><v>{i}</v></c>{value}</row>'
        for i, value in enumerate(("", "", "<c><v>40</v></c>",
                                   "<c><v>3.5</v></c>")))
    p = tmp_path / "x.xlsx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("xl/sharedStrings.xml", strings)
        z.writestr("xl/worksheets/sheet1.xml",
                   f'<worksheet xmlns="{ns}"><sheetData>{cells}</sheetData>'
                   "</worksheet>")
    assert exercises._parse_exercise_xlsx(p) == {
        "grant_label": "ES-9", "date": "12/31/2098", "shares": "40",
        "exercise_price": None, "fmv": "3.5"}


def test_a_fund_row_carries_its_accepted_date(migrated, tmp_path):
    edir = tmp_path / "fund_9"
    _partner_metrics(edir, sharing="12/31/2098",
                     accepted="2097-05-06T00:00:00.000000")
    assert load.load_fund_metrics(migrated, 0, 9, edir) == 1
    assert migrated.execute(
        "SELECT accepted_date FROM fund_metrics").fetchone() == (
            "2097-05-06T00:00:00.000000",)


def test_a_statement_adds_its_lines_to_partner_metrics_of_the_same_day(
        migrated, tmp_path, monkeypatch):
    # partner-metrics shares its figures at the statement's own date: the
    # richer structured row keeps its NAV, book value and payload, and gains
    # the statement lines it lacks.
    edir = tmp_path / "fund_9"
    _partner_metrics(edir, sharing="12/31/2098", accepted=None)
    snap = common._date_ts("12/31/2098")
    load.load_fund_metrics(migrated, snap, 9, edir)
    docs = docs_dir(tmp_path, [{"id": 5, "document_type": "Capital account statements",
                             "document_date": "12/31/2098", "fund_id": 9}])
    monkeypatch.setattr(fund_documents, "_pdf_text", lambda pdf: _STATEMENT)
    assert fund_documents.load_statement_nav(migrated, docs, 9) == 1
    assert migrated.execute(
        "SELECT net_asset_value, capital_contributed, management_fees, "
        "carried_interest, json_extract(payload, '$.source') "
        "FROM fund_metrics").fetchall() == [
            ("104286.37", "98765.43", "-6139", "-2519", None)]


def _fund_run(root: Path, name: str, *, documents: bool) -> Path:
    # A fund-only bronze run sharing at the statement's own date; without
    # documents it is the shape a `download --no-documents` run leaves.
    run = root / name
    fdir = run / "entities" / "fund_9"
    fdir.mkdir(parents=True)
    (fdir / "meta.json").write_text(json.dumps(
        {"corporation_id": 9, "is_fund_investment": True}))
    _partner_metrics(fdir, sharing="12/31/2098", accepted=None)
    if documents:
        docs_dir(run, [{"id": 5, "document_type": "Capital account statements",
                     "document_date": "12/31/2098", "fund_id": 9}])
    (run / "run.json").write_text(json.dumps(
        {"status": "complete", "individual_id": "ind-1"}))
    return run


def test_a_run_without_documents_keeps_the_statement_lines(
        tmp_path, monkeypatch):
    # Partial on full: a later run with the same sharing date but no
    # statements rewrites the partner-metrics figures and leaves the
    # statement lines merged onto that row in place, and the fund's calls
    # and distributions as the run with documents built them.
    monkeypatch.setattr(fund_documents, "_pdf_text", lambda pdf: _STATEMENT)
    conn = silver.open_db(tmp_path / "carta.db")
    silver.apply_migrations(conn, MIGRATIONS_DIR)
    assert load_one(conn, _fund_run(tmp_path, "20990101T000000Z",
                                         documents=True))
    ledger = ("SELECT cash_flow_external_id, kind, flow_date, amount "
              "FROM cash_flows ORDER BY 1")
    full = [tuple(r) for r in conn.execute(ledger)]
    assert full == [("call:9:5", "capital_call", "12/31/2098", 103457.0),
                    ("dist:9:5", "distribution", "12/31/2098", 1623.0)]
    assert load_one(conn, _fund_run(tmp_path, "20990102T000000Z",
                                         documents=False))
    assert [tuple(r) for r in conn.execute(
        "SELECT net_asset_value, management_fees, net_operating_income, "
        "realized_gain, unrealized_gain, carried_interest "
        "FROM fund_metrics")] == [
            ("104286.37", "-6139", "731", "0", "12846", "-2519")]
    assert [tuple(r) for r in conn.execute(ledger)] == full
    conn.close()


# ---- Schedule K-1 face page ------------------------------------------------

def _w(x0: float, y0: float, text: str) -> str:
    x1 = x0 + 3.5 * len(text)
    return (f'<word xMin="{x0:.6f}" yMin="{y0:.6f}" xMax="{x1:.6f}" '
            f'yMax="{y0 + 8:.6f}">{text}</word>')


def _phrase(x0: float, y0: float, phrase: str) -> list[str]:
    out = []
    for word in phrase.split():
        out.append(_w(x0, y0, word))
        x0 += 3.5 * len(word) + 2
    return out


_K1_CAPTIONS = {"heading": "Partner's Capital Account Analysis",
                "net_income": "Current year net income (loss)",
                "withdrawals": "Withdrawals and distributions"}


def _k1_face(captions: dict[str, str] = _K1_CAPTIONS) -> list[str]:
    """A synthetic federal face page, laid out as the form prints it: item L
    on the left (x < 330), boxes 1-13 in the middle (from x 333), boxes
    14-21 on the right (from x 454). Amounts sit a few points off their
    caption line, as preparers print them. `captions` words item L."""
    p = []
    p += _phrase(36, 60, "Schedule K-1")
    p += _phrase(231, 84, "For calendar year 2098, or tax year")
    p += _phrase(337, 100, "1 Ordinary business income (loss)")
    p += _phrase(454, 100, "14 Self-employment earnings (loss)")
    p += [_w(431, 108, "389.")]
    p += _phrase(454, 304, "19 Distributions")
    p += [_w(454, 312, "A"), _w(525, 312, "1,529.")]
    p += [_w(454, 324, "C"), _w(525, 324, "2,089.")]
    p += _phrase(454, 340, "20 Other information")
    p += [_w(454, 348, "A"), _w(525, 348, "917.")]
    p += _phrase(337, 364, "8 Net short-term capital gain (loss)")
    p += [_w(405, 372, "(1,247.)")]
    p += _phrase(333, 388, "9a Net long-term capital gain (loss)")
    p += [_w(410, 396, "12,483.")]
    p += _phrase(333, 412, "9b Collectibles (28%) gain (loss)")
    p += _phrase(333, 436, "9c Unrecaptured section 1250 gain")
    p += [_w(115, 468, "9.3176000"), _w(180, 468, "%")]
    p += _phrase(112, 616, captions["heading"])
    p += _phrase(54, 628, "Beginning capital account ~~~ $")
    p += [_w(266, 624, "104,286.")]
    p += _phrase(54, 640, "Capital contributed during the year ~~ $")
    p += [_w(273, 636, "51,374.")]
    p += _phrase(54, 652, captions["net_income"] + " ~~ $")
    p += [_w(273, 648, "-3,127.")]
    p += _phrase(54, 664, "Other increase (decrease) (attach explanation) ~ $")
    p += _phrase(54, 676, captions["withdrawals"] + " ~~ $ (")
    p += [_w(280, 672, "3,618."), _w(321, 676, ")")]
    p += _phrase(54, 688, "Ending capital account ~~ $")
    p += [_w(266, 684, "148,915.")]
    p += _phrase(54, 736, "Beginning ~~~ $")
    p += [_w(266, 732, "7,731.")]
    return p


def _bbox(*pages: list[str]) -> str:
    body = "".join('<page width="612" height="792">' + "".join(ws) + "</page>"
                   for ws in pages)
    return f"<html><body><doc>{body}</doc></body></html>"


_COVER = _phrase(36, 100, "Attached is your Schedule K-1 package.")


def test_k1_rows_load_once_per_document(migrated, tmp_path, monkeypatch,
                                        caplog):
    docs = docs_dir(tmp_path, [
        {"id": 1, "document_type": "Tax - Schedule K-1", "fund_id": 9},
        {"id": 2, "document_type": "Tax", "fund_id": 9},          # a 1042-S
        {"id": 3, "document_type": "Capital account statements", "fund_id": 9},
    ])
    calls = []

    def fake_bbox(pdf, timeout=None):
        calls.append(pdf.name)
        return _bbox(_COVER, _k1_face()) if pdf.name == "doc_1.pdf" else _bbox(_COVER)

    monkeypatch.setattr(extract, "_bbox_xhtml", fake_bbox)
    assert fund_documents.load_k1_capital_accounts(migrated, docs) == 1
    assert calls == ["doc_1.pdf", "doc_2.pdf"]   # statements are not tax documents
    row = migrated.execute(
        "SELECT doc_id, entity_external_id, tax_year, beginning_capital, "
        "distributions, property_distributions, long_term_gain, "
        "json_extract(payload, '$.long_term_gain') "
        "FROM k1_capital_accounts").fetchone()
    assert row == (1, 9, 2098, "104286", "3618", "2089", "12483", "12,483.")
    assert caplog.messages == []   # the 1042-S is not typed as a K-1
    # The same bytes in a later run are not parsed again, the 1042-S with
    # no face page included.
    calls.clear()
    assert fund_documents.load_k1_capital_accounts(migrated, docs) == 0
    assert calls == []
    assert migrated.execute(
        "SELECT scope, generation, row_count FROM document_derivations "
        "ORDER BY row_count").fetchall() == [
            ("k1", fund_documents.K1_GENERATION, 0),
            ("k1", fund_documents.K1_GENERATION, 1)]


def test_a_new_k1_generation_derives_the_tax_documents_again(
        migrated, tmp_path, monkeypatch, caplog):
    docs = docs_dir(tmp_path, [
        {"id": 1, "document_type": "Tax - Schedule K-1", "fund_id": 9},
        {"id": 2, "document_type": "Tax", "fund_id": 9}])
    calls = []

    def fake_bbox(pdf, timeout=None):
        calls.append(pdf.name)
        return _bbox(_COVER, _k1_face()) if pdf.name == "doc_1.pdf" else _bbox(_COVER)

    monkeypatch.setattr(extract, "_bbox_xhtml", fake_bbox)
    fund_documents.load_k1_capital_accounts(migrated, docs)
    before = migrated.execute("SELECT * FROM k1_capital_accounts").fetchall()
    calls.clear()
    monkeypatch.setattr(fund_documents, "K1_GENERATION", "next")
    with caplog.at_level("INFO"):
        assert fund_documents.load_k1_capital_accounts(migrated, docs) == 1
    assert calls == []        # the words are cached; only the reader runs
    assert "k1: deriving 2 document(s) under parser generation next" in (
        caplog.messages)
    assert migrated.execute("SELECT * FROM k1_capital_accounts").fetchall() == before
    assert {g for (g,) in migrated.execute(
        "SELECT generation FROM document_derivations")} == {"next"}


def test_a_k1_without_its_year_takes_the_index_year(migrated, tmp_path,
                                                   monkeypatch):
    docs = docs_dir(tmp_path, [{"id": 1, "document_type": "Tax", "fund_id": 9,
                             "tax_year": "2097"}])
    face = [w for w in _k1_face() if 'yMin="84.' not in w]   # the year line
    monkeypatch.setattr(extract, "_bbox_xhtml", lambda pdf, timeout=None: _bbox(face))
    fund_documents.load_k1_capital_accounts(migrated, docs)
    assert migrated.execute(
        "SELECT tax_year FROM k1_capital_accounts").fetchone() == (2097,)


def test_a_k1_typed_document_without_a_face_page_warns(migrated, tmp_path,
                                                      monkeypatch, caplog):
    docs = docs_dir(tmp_path, [{"id": 1, "document_type": "Tax - Schedule K-1",
                             "fund_id": 9}])
    monkeypatch.setattr(extract, "_bbox_xhtml", lambda pdf, timeout=None: _bbox(_COVER))
    assert fund_documents.load_k1_capital_accounts(migrated, docs) == 0
    assert any("doc_1.pdf" in m and "no federal K-1 face page" in m
               for m in caplog.messages)


def test_a_reissued_k1_replaces_the_row_for_its_document(migrated, tmp_path,
                                                         monkeypatch):
    docs = docs_dir(tmp_path, [{"id": 1, "document_type": "Tax", "fund_id": 9}])
    monkeypatch.setattr(extract, "_bbox_xhtml",
                        lambda pdf, timeout=None: _bbox(_k1_face()))
    fund_documents.load_k1_capital_accounts(migrated, docs)
    first = (docs / "doc_1.pdf").read_bytes()
    (docs / "doc_1.pdf").write_bytes(b"%PDF- amended")
    fund_documents.load_k1_capital_accounts(migrated, docs)
    assert migrated.execute(
        "SELECT COUNT(*) FROM k1_capital_accounts").fetchone() == (1,)
    # The first bytes come back under the id: they are read again and
    # replace the amended row, as a first sighting would.
    (docs / "doc_1.pdf").write_bytes(first)
    assert fund_documents.load_k1_capital_accounts(migrated, docs) == 1
    assert migrated.execute(
        "SELECT COUNT(*) FROM document_derivations").fetchone() == (1,)


def test_a_tax_document_that_is_not_a_pdf_is_not_parsed(migrated, tmp_path,
                                                        monkeypatch, caplog):
    # The file holds document_url's JSON envelope, not the PDF it names.
    docs = docs_dir(tmp_path, [{"id": 1, "document_type": "Tax - Schedule K-1",
                             "fund_id": 9}])
    (docs / "doc_1.pdf").write_text('{"url": "https://cdn.example/doc_1"}')
    calls = []
    monkeypatch.setattr(extract, "_bbox_xhtml",
                        lambda pdf, timeout=None: calls.append(pdf.name))
    assert fund_documents.load_k1_capital_accounts(migrated, docs) == 0
    assert calls == []
    assert caplog.messages == []


def test_a_k1_that_cannot_be_extracted_is_read_at_the_next_load(
        migrated, tmp_path, monkeypatch, caplog):
    docs = docs_dir(tmp_path, [{"id": 1, "document_type": "Tax - Schedule K-1",
                             "fund_id": 9}])

    def broken(pdf, timeout=None):
        raise pdftotext.ExtractionError("pdftotext exited 1: damaged")

    monkeypatch.setattr(extract, "_bbox_xhtml", broken)
    with caplog.at_level("WARNING"):
        assert fund_documents.load_k1_capital_accounts(migrated, docs) == 0
    assert any("pdftotext -bbox failed on doc_1.pdf" in m
               for m in caplog.messages)
    for table in ("k1_capital_accounts", "document_derivations"):
        assert migrated.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
    monkeypatch.setattr(extract, "_bbox_xhtml",
                        lambda pdf, timeout=None: _bbox(_k1_face()))
    assert fund_documents.load_k1_capital_accounts(migrated, docs) == 1


def test_the_load_sweeps_extractions_no_extractor_reads(tmp_path, extract_dir):
    # An entry under a key neither extractor has (an older engine or code)
    # goes; the current keys' entries and other files stay.
    keep = {extract.extraction_key(e)
            for e in (fund_documents._LAYOUT, fund_documents._BBOX)}
    extract_dir.mkdir(parents=True)
    stale = extract_dir / f"{'a' * 64}.{'0' * 32}.json.gz"
    kept = [extract_dir / f"{'a' * 64}.{key}.json.gz" for key in keep]
    other = extract_dir / "notes.txt"
    for path in (stale, other, *kept):
        path.write_bytes(b"")
    bronze, db = tmp_path / "bronze", tmp_path / "carta.db"
    bronze.mkdir()
    assert load.main(["--bronze-dir", str(bronze), "--silver-db", str(db)]) == 0
    assert sorted(extract_dir.iterdir()) == sorted([other, *kept])


# ---- fiscal-year K-1 --------------------------------------------------------

def _heading_period(start: str | None = None, end: str | None = None) -> list[str]:
    """The heading's "tax year beginning ... ending ..." line, below the
    calendar year, its two fields filled the way a preparer fills them."""
    p = [_w(112, 102, "beginning"), _w(231, 102, "ending")]
    if start:
        p += [_w(160, 101, start)]
    if end:
        p += [_w(270, 101, end)]
    return p


def test_a_fiscal_year_k1_takes_the_tax_year_its_period_begins_in(
        migrated, tmp_path, monkeypatch):
    # The index files the form under the year the fiscal year ends in, and
    # the heading's calendar year is not printed; the form's own period
    # names the tax year.
    docs = docs_dir(tmp_path, [{"id": 1, "document_type": "Tax", "fund_id": 9,
                             "tax_year": "2099"}])
    face = [w for w in _k1_face() if 'yMin="84.' not in w]   # the year line
    face += _heading_period("07/01/2098", "06/30/2099")
    monkeypatch.setattr(extract, "_bbox_xhtml", lambda pdf, timeout=None: _bbox(face))
    fund_documents.load_k1_capital_accounts(migrated, docs)
    assert migrated.execute(
        "SELECT tax_year, period_start, period_end, "
        "json_extract(payload, '$.period_start') "
        "FROM k1_capital_accounts").fetchone() == (
            2098, "2098-07-01", "2099-06-30", "07/01/2098")


# ---- migration 0004 backfill ------------------------------------------------

# The schema version the whole chain ends at.
_LATEST = int(sorted(MIGRATIONS_DIR.glob("[0-9]*_*.sql"))[-1].name[:4])


def test_migration_backfills_rows_loaded_before_it(tmp_path):
    older = tmp_path / "migrations"
    older.mkdir()
    for f in MIGRATIONS_DIR.glob("000[1-3]_*.sql"):
        shutil.copy(f, older)
    c = sqlite3.connect(":memory:")
    silver.apply_migrations(c, older)
    c.execute(
        "INSERT INTO securities (snapshot_at, entity_external_id, "
        " security_type, security_external_id, payload) VALUES "
        "(0, 7, 'share', 21, ?), (0, 7, 'option', 11, ?)",
        (json.dumps({"exercise_type": "NSO"}), json.dumps({})))
    c.execute(
        "INSERT INTO fund_metrics (snapshot_at, entity_external_id, payload) "
        "VALUES (0, 9, ?), (1, 9, ?)",
        (json.dumps({"partner": {"accepted_date": "2097-05-06T00:00:00"}}),
         json.dumps({"source": "capital_account_statement"})))
    c.commit()
    assert silver.apply_migrations(c, MIGRATIONS_DIR) == _LATEST
    assert c.execute("SELECT security_external_id, exercise_type, "
                     "exercise_fmv FROM securities ORDER BY 1").fetchall() == [
        (11, None, None), (21, "NSO", None)]
    assert c.execute("SELECT snapshot_at, accepted_date, management_fees "
                     "FROM fund_metrics ORDER BY 1").fetchall() == [
        (0, "2097-05-06T00:00:00", None), (1, None, None)]


def test_migration_0005_leaves_the_period_of_existing_k1_rows_empty(tmp_path):
    older = tmp_path / "migrations"
    older.mkdir()
    for f in MIGRATIONS_DIR.glob("000[1-4]_*.sql"):
        shutil.copy(f, older)
    c = sqlite3.connect(":memory:")
    silver.apply_migrations(c, older)
    c.execute("INSERT INTO k1_capital_accounts (content_sha256, tax_year, "
              "payload) VALUES ('ab12', 2098, '{}')")
    c.commit()
    assert silver.apply_migrations(c, MIGRATIONS_DIR) == _LATEST
    assert c.execute("SELECT tax_year, period_start, period_end "
                     "FROM k1_capital_accounts").fetchall() == [(2098, None, None)]


# ---- one bronze run, end to end ---------------------------------------------

def test_a_run_loads_every_cost_basis_fact(tmp_path, monkeypatch):
    run = tmp_path / "20990101T000000Z"
    edir = _captable_edir(run)
    (edir / "meta.json").write_text(json.dumps(
        {"corporation_id": 7, "is_fund_investment": False}))
    (edir / "holdings-dashboard.json").write_text(json.dumps(
        {"held_since": "2098-01-01"}))
    fdir = run / "entities" / "fund_9"
    fdir.mkdir(parents=True)
    (fdir / "meta.json").write_text(json.dumps(
        {"corporation_id": 9, "is_fund_investment": True}))
    _partner_metrics(fdir, sharing="12/31/2098",
                     accepted="2097-05-06T00:00:00.000000")
    docs_dir(run, [
        {"id": 5, "document_type": "Capital account statements",
         "document_date": "09/30/2098", "fund_id": 9},
        {"id": 6, "document_type": "Tax - Schedule K-1", "fund_id": 9},
    ])
    (run / "run.json").write_text(json.dumps(
        {"status": "complete", "individual_id": "ind-1"}))
    monkeypatch.setattr(fund_documents, "_pdf_text", lambda pdf: _STATEMENT)
    monkeypatch.setattr(extract, "_bbox_xhtml",
                        lambda pdf, timeout=None: _bbox(_k1_face()))

    conn = silver.open_db(tmp_path / "carta.db")
    silver.apply_migrations(conn, MIGRATIONS_DIR)
    assert load_one(conn, run)

    def q(sql):
        return [tuple(r) for r in conn.execute(sql).fetchall()]

    assert q("SELECT security_external_id, exercise_date, exercise_fmv "
             "FROM securities WHERE exercise_fmv IS NOT NULL "
             "ORDER BY 1") == [(21, "03/01/2098", 1.25),
                               (22, "09/02/2098", 2.5),
                               (23, "06/01/2098", 2.0)]
    assert q("SELECT sharing_date, accepted_date, realized_gain, "
             "unrealized_gain FROM fund_metrics ORDER BY snapshot_at") == [
        ("09/30/2098", None, "0", "12846"),
        ("12/31/2098", "2097-05-06T00:00:00.000000", None, None)]
    assert q("SELECT entity_external_id, tax_year, ending_capital "
             "FROM k1_capital_accounts") == [(9, 2098, "148915")]
    conn.close()
