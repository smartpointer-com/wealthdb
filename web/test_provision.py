#!/usr/bin/env python3
"""Unit tests for provisioning (web/provision.py and its sibling
modules), the Metabase client and the tile timings tool. No Metabase,
no Docker. Run via `make test-web` (web/test_web.sh invokes this), or
directly. The SQL of the projection cards and of the Exposure debt and
cycle cards also runs on an invented book under DuckDB, which needs the
duckdb Python module: `make test-web` runs this in web/.venv, which
holds it, and without it those sections fail.

Everything provisioning builds before it talks to the API is a pure
function of its declarations, so the card, filter and dashboard
definitions can be asserted statically: names resolve, parameter ids stay
unique, the privacy twin redacts what it promises to, and metadata that
does not describe a fully migrated gold aborts the run. Where a constant
here is one half of a contract gold's SQL states in the other, gold's
SQL files are read off disk and the two halves compared — no engine, no
Docker. What cannot be checked here is whether Metabase accepts a
payload — that needs a live instance.

Prints the same "  ok / FAIL" lines web/test_web.sh does and exits 1 when
a check failed.
"""
import concurrent.futures
import contextlib
import datetime as dt
import http.client
import importlib.util
import io
import json
import math
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import provision as p                                   # noqa: E402
import colors                                            # noqa: E402
import dashboards as dashboards_index                     # noqa: E402
import layout                                            # noqa: E402
import pickers                                           # noqa: E402
import sqlkit                                            # noqa: E402
import tile_timings as tt                                # noqa: E402
from dashboards import (cashflow, exposure, income, returns, spending, yields)  # noqa: E402

FAILS = 0


@contextlib.contextmanager
def quiet():
    """Swallow the progress and abort messages provisioning prints, so
    they don't read as test output."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        yield


def section(title):
    print(f"== {title} ==")


def ok(desc):
    print(f"  ok   {desc}")


def bad(desc, detail=""):
    global FAILS
    FAILS += 1
    print(f"  FAIL {desc}")
    if detail:
        print(f"       {detail}")


def check(desc, cond, detail=""):
    ok(desc) if cond else bad(desc, detail)


class FakeClient(p.metabase.Client):
    """A stand-in for the Metabase client: a subclass answers each call
    in `call`, so no request leaves the test."""
    base, session, api_key, timeout = "http://mb", "sid", None, 30

    def __init__(self):
        pass


class Answering(FakeClient):
    """A fake client that answers each call with answer(path, method,
    data)."""

    def __init__(self, answer):
        self.answer = answer

    def call(self, path, method="GET", data=None, timeout=None):
        return self.answer(path, method, data)


def resolve_field_ids():
    """Stand in for a synced Metabase: every column the cards' filters
    bind (filter_field_columns) gets a distinct field id, the way main()
    resolves them post-sync."""
    return {(t, c): 1000 + i * 10 + j
            for i, (t, cols) in enumerate(p.filter_field_columns().items())
            for j, c in enumerate(cols)}


def model_ids():
    return {name: i for i, name in enumerate(p.report_models(), start=1)}


def cards_of(defs):
    """name -> (display, description, dataset_query) of each Card in
    `defs` (card_defs)."""
    return {name: (c.display, c.desc, c.query) for name, c in defs.items()}


def all_cards():
    """Every card provisioning defines (cards_of), built afresh."""
    return cards_of(p.card_defs())


# The reporting currencies as the value columns' suffixes.
_CCY_LOWER = tuple(c.lower() for c in sqlkit.REPORTING_CURRENCIES)


def sql_of(query):
    """The native SQL of a card query."""
    return query["native"]["query"]


# ---- the filter columns ----------------------------------------------

section("the spending views' filter columns")
REGISTRY = p.filter_field_columns()
# The category field is the LABEL column: the Category picker's dropdown
# lists the model's labels, so the cards must filter on the label too.
check("web_spending columns: timestamp, source, account label, primary category",
      set(REGISTRY.get("web_spending", ())) ==
      {"occurred_at", "silver_source_id", "account_label", "spend_primary_label"},
      str(REGISTRY.get("web_spending")))
check("web_card_balances_history columns: day, source, account label",
      set(REGISTRY.get("web_card_balances_history", ())) ==
      {"as_of_day", "silver_source_id", "account_label"},
      str(REGISTRY.get("web_card_balances_history")))
check("the account filter binds account_label, never the external id",
      not any("account_external_id" in cols
              for cols in REGISTRY.values()))

# ---- the wait for Metabase --------------------------------------------

section("the wait for Metabase")
_answers = iter([(503, {}), (0, {}), (200, {})])
_err = io.StringIO()
os.environ["WEALTHDB_WEB_TIMINGS"] = "1"
try:
    with contextlib.redirect_stderr(_err):
        _up = p.wait_health(Answering(lambda *_a: next(_answers)), limit=5, delay=0)
finally:
    del os.environ["WEALTHDB_WEB_TIMINGS"]
check("the wait polls until Metabase answers and says how long it took",
      _up is True and re.search(r"provision: timing: wait for Metabase [0-9.]+s", _err.getvalue()), _err.getvalue())
_err = io.StringIO()
with contextlib.redirect_stderr(_err):
    _up = p.wait_health(Answering(lambda *_a: (200, {})), limit=5, delay=0)
check("...and, unasked for, prints no timing line", _up is True and "timing" not in _err.getvalue(), _err.getvalue())
_up = p.wait_health(Answering(lambda *_a: (503, {})), limit=0.05, delay=0.01)
check("...and gives up after its limit", _up is False)

# ---- parameter ids ----------------------------------------------------

section("dashboard parameter ids")
PARAM_IDS = {n: v for n, v in vars(pickers).items() if n.endswith("_PARAM_ID")}
check("every *_PARAM_ID constant is distinct",
      len(set(PARAM_IDS.values())) == len(PARAM_IDS),
      json.dumps(PARAM_IDS))
_ID_SLUGS = {}
for _x in pickers.PICKERS:
    _ID_SLUGS.setdefault(_x.id, set()).add(_x.slug)
check("...and each is the id of a picker", set(PARAM_IDS.values()) == set(_ID_SLUGS),
      sorted(set(PARAM_IDS.values()) ^ set(_ID_SLUGS)))
check("pickers share an id only where they share a slug",
      all(len(slugs) == 1 for slugs in _ID_SLUGS.values()),
      {i: sorted(s) for i, s in _ID_SLUGS.items() if len(s) > 1})

# ---- the models -------------------------------------------------------

# A timestamp column is rendered with epoch_ms, never to_timestamp. The two
# differ by type, and so by what a reader sees: to_timestamp yields
# TIMESTAMPTZ, which Metabase renders in the reading session's zone, so a
# day-grain figure lands on the wrong day for anyone east or west of UTC.
# epoch_ms yields a zone-free TIMESTAMP. A regression here is silent —
# every chart still renders, just shifted — so it is asserted rather than
# left to the eye.
_MODEL_SQL = "\n".join(sql for sql, _desc in p.report_models().values())
check("no model renders a timestamp with to_timestamp",
      "to_timestamp" not in _MODEL_SQL,
      "to_timestamp is TIMESTAMPTZ and renders in the session zone")
check("timestamp columns are rendered with epoch_ms",
      "epoch_ms(" in _MODEL_SQL)


FIELD_IDS = resolve_field_ids()
MID = model_ids()
MODELS = p.report_models()

section("spending models")
check("report_spending defined", "report_spending" in MODELS)
SPEND_SQL = MODELS["report_spending"][0]
check("the model reads the web_spending serving view",
      "FROM web_spending s" in SPEND_SQL)
check("one row per reporting currency (a currency picker filters rows)",
      sqlkit._ccy_values() in SPEND_SQL and
      "AS value" in SPEND_SQL)
check("the spending model keeps the merchant column",
      "merchant_name" in SPEND_SQL)
check("the model labels an account with its source and kind, not its "
      "bare name",
      "s.account_label AS display_name" in SPEND_SQL)

# ---- the cards --------------------------------------------------------

# Built once. A test that changes DEFAULT_CURRENCY rebuilds what it
# reads.
CARD_DEFS = p.card_defs()
_BASE_CARDS = {n: c for n, c in CARD_DEFS.items() if not n.endswith(p.PRIVACY_SUFFIX)}
CARDS = cards_of(CARD_DEFS)
VIZ = {n: c.viz for n, c in CARD_DEFS.items()}


def tooltip_names(viz):
    """The column names a card's tooltip columns key: Metabase keys a
    column as JSON.stringify(["name", column]); a key of another shape
    reads as None, which no check accepts."""
    out = []
    for key in viz.get("graph.tooltip_columns") or []:
        try:
            k = json.loads(key)
        except (TypeError, ValueError):
            k = None
        out.append(k[1] if isinstance(k, list) and len(k) == 2 and k[0] == "name"
                   and json.dumps(k, separators=(",", ":")) == key else None)
    return out
EXEMPT = {n for n, c in CARD_DEFS.items() if c.exempt}
# The card a twin's tile shows in place of its base's, by base
# dashboard, where it is not the base card's privacy variant.
TWIN_SHOWN = {"Income": {"Income in the window": "Holdings' income yield"}}


def params_of(name):
    """The pickers of dashboard `name`, bound to the test model ids."""
    return p.bind(p.dashboard_parameters(name), None, {}, MID)
# Each Wealth Overview tile's home, by base card.
HOMES = {n: c.home for n, c in _BASE_CARDS.items() if c.home}
DEFS = p.dashboard_defs(CARD_DEFS)

section("retired models")
check("no retired model is still defined",
      not set(p.RETIRED_MODEL_NAMES) & set(MODELS),
      sorted(set(p.RETIRED_MODEL_NAMES) & set(MODELS)))
check("the retired names are distinct",
      len(set(p.RETIRED_MODEL_NAMES)) == len(p.RETIRED_MODEL_NAMES))
# Every card is native SQL over gold: no card reads a model, so none
# opens one's rows.
check("every card is native SQL", not [n for n, c in CARDS.items() if c[2]["type"] != "native"],
      [n for n, c in CARDS.items() if c[2]["type"] != "native"])

section("spending cards")
SPEND_TILES = [t[0] for t in DEFS["Spending"][3]]
for want in ("Spend — monthly trend", "Net spend", "Uncategorized share",
             "Spending by month", "Spending by category",
             "Spending by subcategory", "Top 50 merchants",
             "Spend by account", "Card balances over time",
             "Largest transactions"):
    check(f"tile '{want}' is defined and pinned",
          want in CARDS and want in SPEND_TILES)
check("the uncategorized-share card counts the '(uncategorized)' label",
      sqlkit.UNCATEGORIZED in json.dumps(CARDS["Uncategorized share"][2]))
check("card balances come off web_card_balances_history",
      "FROM web_card_balances_history"
      in sql_of(CARDS["Card balances over time"][2]))
check("the money cards render merchant labels",
      all("merchant_name" in json.dumps(CARDS[c][2])
          for c in ("Top 50 merchants", "Largest transactions")))
check("the money cards render account labels",
      all("account_label" in json.dumps(CARDS[c][2])
          for c in ("Spend by account", "Largest transactions")))

# The two breakdowns are rings, on both dashboards. Every slice is drawn
# on the primary ring — Metabase's own small-slice bucket is called
# "Other", and so is a real category here — and neither ring carries a
# LIMIT: a limited ring renormalizes onto what it drew, so its printed
# shares would disagree with its own values.
_RINGS = {n: (CARD_DEFS[n].display, CARD_DEFS[n].viz)
          for n in ("Spending by category", "Spending by subcategory",
                    "Spending by category (privacy)", "Spending by subcategory (privacy)")}
for _name, (_display, _viz) in _RINGS.items():
    check(f"'{_name}' is a ring", _display == "pie", _display)
    check(f"'{_name}' shows its shares in the legend",
          _viz.get("pie.percent_visibility") == "legend")
    check(f"'{_name}' draws no LIMIT'd ring",
          "limit" not in json.dumps(CARDS[_name][2])
          and "LIMIT" not in sql_of(CARDS[_name][2]))
check("the primary ring folds nothing into an 'Other' wedge (a real "
      "category is called that)",
      all(_RINGS[n][1].get("pie.slice_threshold") == 0
          for n in ("Spending by category", "Spending by category (privacy)")))
check("the detailed rings do fold their tail (nearly a hundred values)",
      all(_RINGS[n][1].get("pie.slice_threshold", 0) > 0
          for n in ("Spending by subcategory",
                    "Spending by subcategory (privacy)")))
# The figure in the hole sums the slices Metabase DREW, and a ring
# cannot draw a negative one — so where a bucket can go net-negative
# (refunds beating purchases) the hole runs over by what it left out.
# The money rings keep it: it is the figure they are read for, and
# their descriptions say which categories it leaves out. The share rings
# drop it, since there it would carry that error while restating a
# figure their own description gives as 100.
check("the share rings carry no figure in the hole",
      all(_RINGS[n][1].get("pie.show_total") is False
          for n in ("Spending by category (privacy)",
                    "Spending by subcategory (privacy)")))
check("the money rings keep their total in the hole",
      all(_RINGS[n][1].get("pie.show_total") is True
          for n in ("Spending by category", "Spending by subcategory")))
check("a ring promising a total in the hole says whose total it is",
      all("drawn categories" in CARDS[n][1] or "in the total" in CARDS[n][1]
          for n in ("Spending by category", "Spending by subcategory")),
      [CARDS[n][1] for n in ("Spending by category", "Spending by subcategory")])

# Card balances read the way an issuer states them: owed, positive. The
# flip is in the projection only — gold stores the liability negative.
for _name in ("Card balances over time", "Card balances over time (privacy)"):
    _sql = sql_of(CARDS[_name][2])
    check(f"'{_name}' states what is owed as a positive figure",
          all(f"-balance_{c}" in _sql for c in _CCY_LOWER), _sql)
check("the money card-balances chart is split by the account label",
      "account_label" in sql_of(CARDS["Card balances over time"][2]))

# A card called "by month" charts months. Metabase infers the x-axis
# from cardinality, and there are more categories than months in any
# window worth charting, so both monthly cards pin their dimensions —
# over their own SQL aliases, both reading the view natively. Without
# the pin the card draws its own transpose.
check("the monthly cards put the month on the x-axis, categories in the "
      "stack",
      all(CARD_DEFS[n].viz["graph.dimensions"] == ["month", "category"]
          for n in ("Spending by month", "Spending by month (privacy)")))
check("...as stacked bands over a continuous axis",
      all(CARD_DEFS[n].display == "area" and CARD_DEFS[n].viz.get("stackable.stack_type") == "stacked"
          for n in ("Spending by month", "Spending by month (privacy)")))

# The merchant rankings rank merchants. A line resolved to a delta — a
# gift, a card bill, cash out of an ATM — is not a merchant
# transaction, and a card bill carries the issuer it was paid to as its
# merchant, so a blank merchant does not stand for
# "not a delta". Both rankings exclude the delta CATEGORIES — a
# delta is primary-level, so the two category columns are equal on one
# — and still require a name to rank by. Only the rankings filter: a
# transaction list shows every line.
MERCHANT_RANKINGS = {"Top 50 merchants", "Top 50 merchants (privacy)"}


def filters_on_merchant(query):
    """Whether a card keeps only lines with a merchant: a WHERE
    predicate on the column."""
    return "merchant_name IS NOT NULL" in sql_of(query)


check("the money merchant ranking keeps only named, non-delta lines",
      "AND merchant_name IS NOT NULL\n   AND spend_primary_label <> spend_label"
      in sql_of(CARDS["Top 50 merchants"][2]), sql_of(CARDS["Top 50 merchants"][2]))
# Split on the CTE boundary with partition, which returns empties rather
# than raising when the shape moved: a regression must read as one FAIL
# line, not as a traceback that takes the rest of the file with it.
RANK_SQL = sql_of(CARDS["Top 50 merchants (privacy)"][2])
R_BODY, CTE_BOUNDARY, REST = RANK_SQL.partition("),\nt AS (\n")
T_BODY = REST.partition("\nSELECT row_number")[0]
check("the privacy merchant ranking is r (ranked rows) then t (the total)",
      bool(CTE_BOUNDARY) and "FROM web_spending" in T_BODY)
check("the privacy merchant ranking keeps only named, non-delta lines",
      "AND merchant_name IS NOT NULL" in R_BODY and
      "AND spend_primary_label <> spend_label" in R_BODY and
      "GROUP BY merchant_name" in R_BODY)
check("...and its shares stay of the window's whole net spend: the total "
      "is summed apart from the ranked rows, without either filter",
      RANK_SQL.count("FROM web_spending") == 2 and
      "merchant_name" not in T_BODY and
      "spend_primary_label <> spend_label" not in T_BODY)
check("both rankings say delta lines are outside them",
      all("outside the ranking" in CARDS[c][1] and
          "issuer" in CARDS[c][1] for c in MERCHANT_RANKINGS))
check("exactly the two rankings filter on the merchant column",
      {c for d in ("Spending", "Spending (privacy)")
       for c, *_ in DEFS[d][3] if filters_on_merchant(CARDS[c][2])}
      == MERCHANT_RANKINGS)
check("every tile of every dashboard resolves to a defined card",
      not [(d, c) for d, (_, _, _, tiles, *_) in DEFS.items()
           for c, *_ in tiles if c not in CARDS],
      str([(d, c) for d, (_, _, _, tiles, *_) in DEFS.items()
           for c, *_ in tiles if c not in CARDS]))

# ---- the dashboard and its twin ---------------------------------------

section("Spending dashboard + privacy twin")
sibling, tiles = DEFS["Spending"][2:4]
check("sibling is the privacy twin", sibling == "Spending (privacy)")
check("the twin is derived tile for tile",
      [t[0] for t in DEFS["Spending (privacy)"][3]] ==
      [c if c in EXEMPT else p.privacy_name(c)
       for c, *_ in tiles])
check("the twin's blurb names its own denominators, not the holdings one",
      "biggest month" in DEFS["Spending (privacy)"][0] and
      "redacted" in DEFS["Spending (privacy)"][0])
check("the twin keeps the layout", [t[1:] for t in DEFS["Spending (privacy)"][3]]
      == [t[1:] for t in tiles])

PARAMS = {x["name"]: x for x in params_of("Spending")}
check("the range pair is still there",
      {"Time range", "Source"} <= set(PARAMS))
check("currency picker is required and defaults to USD",
      PARAMS["Currency"]["required"] is True and
      PARAMS["Currency"]["default"] == ["USD"] and
      PARAMS["Currency"]["id"] == pickers.SPEND_CURRENCY_PARAM_ID)
check("currency offers every reporting currency",
      PARAMS["Currency"]["values_source_config"]["values"] == list(sqlkit.REPORTING_CURRENCIES))
check("the account picker draws display_name values",
      PARAMS["Account"]["values_source_config"]["value_field"][1] == "display_name")
# The spending model renders the taxonomy in words and keeps the values
# beside them. A dashboard picker's dropdown IS the list of labels it
# filters by, so the label is what a reader sees and selects; the value
# is there for a filter that must survive a rewording. The issuer's own
# classification travels too, and no tile may aggregate it.
# The Category picker's dropdown comes from the report_spending model's
# `spend_primary`, and every spending card field-filters web_spending
# through filter_field_columns. If those two named different
# vocabularies, the picker would offer labels and the cards would match
# them against vendored values: every tile silently empty, with no error
# anywhere.
check("both sides of the shared Category filter speak one vocabulary",
      spending.SPEND_FILTERS["category"][0] in REGISTRY["web_spending"] and
      spending.SPEND_FILTERS["category"][0].endswith("_label"))
_PRIV_SQL = "\n".join(sql_of(c[2]) for n, c in CARDS.items()
                      if n.endswith(p.PRIVACY_SUFFIX))
check("...and the privacy cards project the same labels they filter on",
      "spend_primary_label" in _PRIV_SQL and "spend_primary," not in _PRIV_SQL)

check("the spending model renders labels as the category columns",
      "spend_primary_label AS spend_primary" in SPEND_SQL and
      "spend_label         AS spend_detailed" in SPEND_SQL)
check("...and keeps the vendored values beside them",
      "AS spend_primary_id" in SPEND_SQL and
      "AS spend_detailed_id" in SPEND_SQL)
check("...and carries the issuer's own view",
      "AS provider_category" in SPEND_SQL)

check("the category picker is a multi-select on spend_primary",
      PARAMS["Category"]["isMultiSelect"] is True and
      PARAMS["Category"]["values_source_config"]["value_field"][1] == "spend_primary")
TWIN_PARAMS = params_of("Spending (privacy)")
check("the twin carries every picker but the account one — a picker's "
      "dropdown IS the list of account labels it would filter by",
      [x["id"] for x in TWIN_PARAMS] ==
      [pickers.SPEND_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
       pickers.CATEGORY_PARAM_ID])
check("no picker on the twin is bound to an account column",
      not [x for x in TWIN_PARAMS
           if "display_name" in json.dumps(x.get("values_source_config", {}))
           or "account_external_id" in json.dumps(x.get("values_source_config", {}))],
      json.dumps(TWIN_PARAMS))
for _d in ("Wealth Overview", "Wealth Overview (privacy)"):
    check(f"'{_d}' carries the currency picker, the range pair, the tax wrapper and the asset class",
          [x["id"] for x in params_of(_d)]
          == [pickers.WEALTH_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
              pickers.WEALTH_TAX_WRAPPER_PARAM_ID, pickers.ASSET_PARAM_ID])
for _d in ("Allocation", "Allocation (privacy)"):
    check(f"'{_d}' carries the currency picker, the as-of pickers, the tax wrapper and the asset class",
          [x["id"] for x in params_of(_d)]
          == [pickers.WEALTH_CURRENCY_PARAM_ID, pickers.ASOF_PARAM_ID, pickers.SOURCE_PARAM_ID,
              pickers.WEALTH_TAX_WRAPPER_PARAM_ID, pickers.ASSET_PARAM_ID, pickers.VEHICLE_PARAM_ID, p.BENCHMARK_PARAM_ID])
# The class picker lists the asset class history's classes, cash among
# them: a cash balance is the class `cash` in every holdings view.
for _d in ("Wealth Overview", "Allocation", "Exposure"):
    _ac = [x for x in params_of(_d) if x["slug"] == "asset_class"][0]
    check(f"'{_d}' lists its asset classes off the asset class history",
          _ac["values_source_config"]["card_id"] == MID["report_asset_classes_history"], _ac)
# The As of day defaults to today. A card reads the last history day on
# or before it, so the default is the same whatever the snapshot.
_asof = [x for x in params_of("Allocation") if x["slug"] == "as_of_day"][0]
check("Allocation's As of day is required and defaults to today",
      _asof["required"] is True and _asof["default"] == "thisday", _asof)
_wccy = params_of("Wealth Overview")[0]
check("that currency picker is required, defaults to USD and offers every "
      "reporting currency",
      _wccy["required"] is True and _wccy["default"] == ["USD"]
      and _wccy["values_source_config"]["values"] == list(sqlkit.REPORTING_CURRENCIES),
      _wccy)

# ---- the twin never renders a counterparty ----------------------------

section("privacy twin: redaction")
REDACTED = ("account_label", "display_name", "account_external_id")
for card, *_ in DEFS["Spending (privacy)"][3]:
    sql = sql_of(CARDS[card][2])
    leaks = [c for c in REDACTED if c in sql]
    check(f"'{card}' renders no account label", not leaks, ", ".join(leaks))
    # merchant_name may decide the ROWS (the merchant list groups by it,
    # and ranks only lines that carry one) but must never reach a
    # projection: strip the two sanctioned forms and nothing may remain,
    # wherever the line breaks happen to fall. A new use has to widen the
    # allowlist deliberately.
    rest = re.sub(r"GROUP BY merchant_name\b|merchant_name IS NOT NULL", "", sql)
    i = rest.find("merchant_name")
    check(f"'{card}' renders no merchant name", i < 0,
          rest[max(0, i - 60):i + 60].strip() if i >= 0 else "")

check("the twin's denominators are computed in-query",
      all(kw in sql_of(CARDS[c][2])
          for c, kw in (("Spending by category (privacy)", "SELECT CASE WHEN sum(v)"),
                        ("Spending by month (privacy)", "peak"),
                        ("Spend — monthly trend (privacy)", "peak"))))
_ns_twin = CARDS["Net spend (privacy)"][2]
check("the twin's scalar is the window's net spend over itself, a share and no figure else, with no account filter",
      sql_of(_ns_twin).endswith("SELECT v / nullif(v, 0) * 100 AS spend_pct FROM m")
      and "account" not in _ns_twin["native"]["template-tags"]
      and set(_ns_twin["native"]["template-tags"]) == {"currency", "time_range", "source", "category"},
      sql_of(_ns_twin))

# ---- native picker wiring ---------------------------------------------

section("native card picker wiring")


def picks(card, dash):
    """parameter id -> target of each picker of dashboard `dash` that
    reaches native card `card` (tile_mappings)."""
    params = params_of(dash)
    return {m["parameter_id"]: m["target"] for m in p.tile_mappings(CARDS[card][2], 1, params)}


_t50 = picks("Top 50 merchants (privacy)", "Spending (privacy)")
check("the currency picker reaches a native card as a VARIABLE "
      "(a template variable names a value, never a column)",
      _t50.get(pickers.SPEND_CURRENCY_PARAM_ID) == ["variable", ["template-tag", "currency"]], _t50)
check("the field filters reach it as dimensions",
      all(_t50.get(pid) == ["dimension", ["template-tag", tag]]
          for pid, tag in ((pickers.TIME_PARAM_ID, "time_range"),
                           (pickers.SOURCE_PARAM_ID, "source"),
                           (pickers.CATEGORY_PARAM_ID, "category"))), _t50)
_acc_twins = [n for n, (_d, _desc, q) in CARDS.items()
              if n.endswith(p.PRIVACY_SUFFIX) and "account" in (q.get("native") or {}).get("template-tags", {})]
check("no privacy card declares an account field filter (its widget "
      "would list the labels the projections drop)", not _acc_twins, _acc_twins)
check("the money card-balances card keeps its account filter",
      pickers.ACCOUNT_PARAM_ID in picks("Card balances over time", "Spending"))
check("the card-balances tiles take no category picker (no such dimension)",
      all(pickers.CATEGORY_PARAM_ID not in picks(c, d)
          for c, d in (("Card balances over time", "Spending"),
                       ("Card balances over time (privacy)", "Spending (privacy)"))))
check("a privacy chart maps its field filters as dimensions and the "
      "currency as a variable, in the dashboard's order",
      list(picks("Net worth over time (privacy)", "Wealth Overview (privacy)").items()) == [
          (pickers.WEALTH_CURRENCY_PARAM_ID, ["variable", ["template-tag", "currency"]]),
          (pickers.TIME_PARAM_ID, ["dimension", ["template-tag", "time_range"]]),
          (pickers.SOURCE_PARAM_ID, ["dimension", ["template-tag", "source"]]),
          (pickers.WEALTH_TAX_WRAPPER_PARAM_ID, ["dimension", ["template-tag", "tax_wrapper"]]),
          (pickers.ASSET_PARAM_ID, ["dimension", ["template-tag", "asset_class"]])],
      picks("Net worth over time (privacy)", "Wealth Overview (privacy)"))
_rt = picks("Monthly returns (TWR)", "Returns")
check("the returns cards' Source field filter answers the Source picker",
      _rt.get(pickers.SOURCE_PARAM_ID) == ["dimension", ["template-tag", "source_ff"]], _rt)
check("a card declines a picker by declaring no tag of its slug",
      p.tile_mappings({"native": {"template-tags": {"currency": sqlkit.currency_tag()}}}, 1,
                      [{"id": "a", "slug": "time_range"}, {"id": "b", "slug": "currency"}])
      == [{"parameter_id": "b", "card_id": 1, "target": ["variable", ["template-tag", "currency"]]}])
# A picker answers one tag of a card. Two tags of one slug, a tag and its
# alias, would leave tile_mappings one of them, silently.
_slug_twice = {n: tags for n, c in CARDS.items() if c[2]["type"] == "native"
               for tags in [[p.TAG_SLUGS.get(t, t) for t in c[2]["native"]["template-tags"]]]
               if len(tags) != len(set(tags))}
check("no card declares two template tags of one picker slug", not _slug_twice, _slug_twice)

# ---- one card declaration ----------------------------------------------

section("card declarations")
_fam = sqlkit.Family(False, {}, tags={})
_fam.card("A", "scalar", "d.", "SELECT 1", {})
try:
    _fam.card("A", "scalar", "d.", "SELECT 2", {})
    _twice = None
except ValueError as e:
    _twice = str(e)
check("a card defined twice is an error where it is defined", _twice == "provision: card 'A' is defined twice",
      _twice)
_twin = sqlkit.Family(True, {}, tags={}, tail=" t.")
_twin.card("A", "scalar", "d.", "SELECT 1", {}, exempt=True)
_twin.card("B", "scalar", "d.", "SELECT 1", {}, home="Spending")
check("a twin defines no exempt card, and the others under their privacy names, its tail after",
      list(_twin.cards) == ["B (privacy)"] and _twin.cards["B (privacy)"].desc == "d. t."
      and _twin.cards["B (privacy)"].home == "Spending", _twin.cards)
check("no exempt card has a privacy card",
      not [n for n, c in _BASE_CARDS.items() if c.exempt and p.privacy_name(n) in CARD_DEFS])

# ---- ids bound late ---------------------------------------------------

section("a card's references bind to one Metabase's ids")
_unbound = p.card_payload(7, "Top 50 merchants (privacy)", "question", *CARDS["Top 50 merchants (privacy)"], {})
_bound = p.bind(_unbound, 3, FIELD_IDS, MID)
_cat = _bound["dataset_query"]["native"]["template-tags"]["category"]
check("a definition names its field, and the payload carries that field's id",
      CARDS["Top 50 merchants (privacy)"][2]["native"]["template-tags"]["category"]["dimension"]
      == ("field", "web_spending", "spend_primary_label")
      and _cat["dimension"] == ["field", FIELD_IDS[("web_spending", "spend_primary_label")], None], _cat)
check("...and the database, which the definition leaves out",
      "database" not in _unbound["dataset_query"] and _bound["dataset_query"]["database"] == 3
      and list(_bound["dataset_query"])[:2] == ["type", "database"], _bound["dataset_query"])
check("a picker's model becomes that model's card id",
      p.bind({"values_source_config": {"card_id": ("model_id", "report_spending")}}, 3, FIELD_IDS, MID)
      == {"values_source_config": {"card_id": MID["report_spending"]}})
_no_category = {k: v for k, v in FIELD_IDS.items() if k != ("web_spending", "spend_primary_label")}
for _what, _payload, _ids, _mids in (("field", _unbound, _no_category, MID),
                                     ("model", {"card_id": ("model_id", "report_spending")}, FIELD_IDS, {})):
    try:
        p.bind(_payload, 3, _ids, _mids)
        _raised = ""
    except ValueError as e:
        _raised = str(e)
    check(f"a {_what} with no id is an error, not a card without it",
          _raised.startswith(f"provision: no {_what} id"), _raised)

# ---- a snapshot that predates migration 0043 --------------------------

section("missing serving views abort the run")


class FakeAPI(FakeClient):
    """A fake client: answers the metadata and view
    probes, and records every call so the test can assert what did NOT
    happen (a sync must not be attempted for a stale snapshot)."""

    def __init__(self, views, tables, version=None, served="/gold/wealthdb.db"):
        self.views, self.tables, self.calls = views, tables, []
        self.version = p.MIN_GOLD_SCHEMA if version is None else version
        self.served = served

    def call(self, path, method="GET", data=None, timeout=None):
        self.calls.append((method, path))
        if path.endswith("/metadata"):
            return 200, {"tables": self.tables}
        if path == "/api/dataset":
            if self.views is None:                      # probe unanswerable
                return 500, {}
            if data["native"]["query"] == p.SERVED_PATH_PROBE:
                return 202, {"data": {"rows": [[self.served]]}}
            if "schema_meta" in data["native"]["query"]:
                return 202, {"data": {"rows": [[self.version]]}}
            return 202, {"data": {"rows": [[v] for v in self.views]}}
        return 200, {}


class FlakyMetadataAPI(FakeAPI):
    '''FakeAPI whose metadata answers once and then goes unreadable —
    the transient failure ensure_synced must not read as "gold has no
    columns".'''

    def call(self, path, method="GET", data=None, timeout=None):
        if path.endswith("/metadata"):
            self.calls.append((method, path))
            if self.tables is None:
                return 500, {}
            answered, self.tables = self.tables, None
            return 200, {"tables": answered}
        return super().call(path, method, data, timeout)


class FakeMetabase(FakeAPI):
    """FakeAPI that also answers the steps main() takes before the schema
    check: health, an admin already set up, its login and the gold
    database."""

    def call(self, path, method="GET", data=None, timeout=None):
        if path == "/api/session/properties":
            self.calls.append((method, path))
            return 200, {"has-user-setup": True}
        if path == "/api/session":
            self.calls.append((method, path))
            return 200, {"id": "sid"}
        if path == "/api/database" and method == "GET":
            self.calls.append((method, path))
            return 200, {"data": [{"id": 1, "name": "gold", "engine": "duckdb",
                                   "details": {}}]}
        return super().call(path, method, data, timeout)


def run_main(client, err=None):
    """main()'s exit status against fake client `client`, with the
    arguments web/web passes, its stderr in `err` where given; the
    globals main() sets are restored."""
    saved = (sys.argv, os.environ.get("WEALTHDB_WEB_ADMIN_PASSWORD"),
             sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS)
    sys.argv = ["provision.py", "--base", "http://127.0.0.1:3000",
                "--email", "admin@wealthdb.local", "--gold-path", "/gold/wealthdb.db"]
    os.environ["WEALTHDB_WEB_ADMIN_PASSWORD"] = "Synthetic-pw-1!"
    try:
        with quiet(), contextlib.redirect_stderr(err or io.StringIO()):
            return p.main(client)
    finally:
        sys.argv, pw, sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS = saved
        if pw is None:
            os.environ.pop("WEALTHDB_WEB_ADMIN_PASSWORD", None)
        else:
            os.environ["WEALTHDB_WEB_ADMIN_PASSWORD"] = pw


def tables_for(views):
    """Synced metadata carrying every registry column of `views`."""
    return [{"name": t, "fields": [{"name": c, "id": 900 + i}
                                   for i, c in enumerate(cols)]}
            for t, cols in REGISTRY.items() if t in views]


ALL_VIEWS = p.web_views_wanted()
PRE_0043 = [v for v in ALL_VIEWS if v not in
            ("web_spending", "web_card_balances_history")]
api = FakeAPI(PRE_0043, tables_for(PRE_0043 + ["report_returns"]))
check("a pre-0043 snapshot reports both spending views missing",
      p.missing_web_views(api, 1) ==
      ["web_card_balances_history", "web_spending"])
api = FakeAPI(PRE_0043, tables_for(PRE_0043 + ["report_returns"]))
with quiet():
    aborted = p.ensure_synced(api, 1, tries=1, delay=0) is None
check("ensure_synced aborts rather than half-provisioning", aborted)
check("...without triggering a schema sync it cannot be fixed by",
      not [c for c in api.calls if "sync_schema" in c[1]],
      str(api.calls))

api = FakeAPI(None, tables_for(PRE_0043 + ["report_returns"]))
check("an unanswerable probe is read as 'missing everything'",
      p.missing_web_views(api, 1) == ALL_VIEWS)

api = FakeAPI(ALL_VIEWS + ["web_something_else"],
              tables_for(ALL_VIEWS + ["report_returns"]))
check("a fully migrated snapshot reports nothing missing",
      p.missing_web_views(api, 1) == [])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    proceeds = p.ensure_synced(api, 1, tries=1, delay=0) is not None
check("...and provisioning proceeds", proceeds)
check("...without a schema sync, which it says it skipped",
      not [c for c in api.calls if "sync_schema" in c[1]]
      and "provision: schema sync skipped" in buf.getvalue(), str(api.calls))

# The probe must name the views, not count them: extra web_* views
# in gold cannot stand in for a missing one.
api = FakeAPI(PRE_0043 + ["web_extra_one", "web_extra_two"],
              tables_for(PRE_0043 + ["report_returns"]))
check("unrelated web_* views cannot pad the count",
      p.missing_web_views(api, 1) ==
      ["web_card_balances_history", "web_spending"])

# A sync that has not landed when the budget runs out leaves columns
# missing, and no card can be bound without their field ids. Same
# outcome as the two guards above, so it ends the same way: abort.
# Distinguished from the stale-snapshot abort by having actually
# attempted the sync.
api = FlakyMetadataAPI(ALL_VIEWS,
                       tables_for(PRE_0043 + ["report_returns"]))
real_sleep, p.time.sleep = p.time.sleep, lambda *_: None
try:
    with quiet():
        exhausted = p.ensure_synced(api, 1, tries=1, delay=0)
finally:
    p.time.sleep = real_sleep
check("a sync still incomplete at the end of the budget aborts rather "
      "than provisioning cards with no filters", exhausted is None)
check("...having actually tried the sync, unlike the stale-snapshot abort",
      bool([c for c in api.calls if "sync_schema" in c[1]]),
      str(api.calls))

# A snapshot older than the cards' columns carries every view by name,
# so the view probe passes it; only the schema version tells it apart.
# Provisioning onto it would rewrite every money card to read columns
# the snapshot lacks.
api = FakeAPI(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]),
              version=p.MIN_GOLD_SCHEMA - 1)
with quiet():
    old_schema = p.check_gold_schema(api, 1)
check("a snapshot older than the cards' schema fails with a status of its own",
      old_schema == p.EXIT_STALE_SNAPSHOT, old_schema)
check("...which no other failure (1) or a usage error (2) exits with",
      p.EXIT_STALE_SNAPSHOT not in (0, 1, 2), p.EXIT_STALE_SNAPSHOT)
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")) as _f:
    _web = _f.read()
for _shell, _status in (("PROV_STALE_SNAPSHOT", p.EXIT_STALE_SNAPSHOT), ("PROV_UNVERIFIED", p.EXIT_UNVERIFIED)):
    check(f"web/web reads exit status {_status} as {_shell}",
          re.search(rf"^{_shell}={_status}$", _web, re.M) is not None, _shell)
check("...found before reading the metadata or attempting a sync",
      [c for c in api.calls if c[1] == "/api/dataset"] == api.calls, str(api.calls))
api = FakeAPI(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]))
check("a snapshot at the cards' schema passes", p.check_gold_schema(api, 1) == 0)
api.version = "unreadable"
with quiet():
    unknown = p.check_gold_schema(api, 1)
check("a schema version the probe cannot read is an ordinary failure",
      unknown == 1, unknown)

# The invariant that abort protects: a metadata read that fails says
# nothing about the schema, and must never be coerced to an empty table
# list — that would resolve no field ids at all.
api = FakeAPI(ALL_VIEWS, None)
check("a failed metadata read is never coerced to an empty table list",
      p.gold_metadata(api, 1) is None)

# web/web reads main()'s exit status: the stale one names `wealthdb
# web refresh`, any other the browser wizard.
api = FakeMetabase(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]),
                   version=p.MIN_GOLD_SCHEMA - 1)
check("provisioning onto an older snapshot exits with the stale status",
      run_main(api) == p.EXIT_STALE_SNAPSHOT)
check("...having synced and written nothing",
      not [c for c in api.calls
           if "sync_schema" in c[1] or "/metadata" in c[1] or c[1].startswith("/api/card")
           or c[1].startswith("/api/collection")], str(api.calls))
api = FakeMetabase(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]))
api.version = "unreadable"
check("...and onto one whose version cannot be read with 1, at the probe",
      run_main(api) == 1 and ("POST", "/api/dataset") in api.calls, str(api.calls))

section("the server reads the file --gold-path names")

# web/web takes a 0 or a 3 for a server that reads the new snapshot, and
# serves on without recreating the container. Any other status recreates it.
api = FakeMetabase(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]),
                   version=p.MIN_GOLD_SCHEMA - 1, served="/gold/wealthdb-1.db")
check("a server that still reads another file fails the run with 1",
      run_main(api) == 1, str(api.calls))
check("...before the schema check",
      not [c for c in api.calls if c[1] == "/api/dataset"][1:], str(api.calls))
api = FakeMetabase(None, tables_for(ALL_VIEWS + ["report_returns"]))
check("...as does a probe that does not answer", run_main(api) == 1, str(api.calls))


class FailedLoginAPI(FakeMetabase):
    """FakeMetabase set up before, whose admin login `answer` fails."""

    def __init__(self, answer):
        super().__init__(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]))
        self.answer = answer

    def call(self, path, method="GET", data=None, timeout=None):
        if path == "/api/session":
            self.calls.append((method, path))
            return self.answer
        return super().call(path, method, data, timeout)


for _st in p.LOGIN_REFUSED:
    api = FailedLoginAPI((_st, {"message": "Password did not match"}))
    check(f"an admin login refused ({_st}) after setup exits with a status of its own",
          run_main(api) == p.EXIT_UNVERIFIED, str(api.calls))
    check("...changing nothing",
          [c for c in api.calls if c[0] != "GET"] == [("POST", "/api/session")], str(api.calls))
for _st, _body in ((0, {}), (500, {"message": "down"})):
    api, _err = FailedLoginAPI((_st, _body)), io.StringIO()
    check(f"...one that fails another way ({_st}) exits 1 and names the status, not the password",
          run_main(api, _err) == 1 and f"login failed ({_st})" in _err.getvalue()
          and "password" not in _err.getvalue(), _err.getvalue())


section("Metabase's examples")


class ExamplesAPI(FakeClient):
    """A fake client holding what a Metabase started with its examples
    lists: the Sample Database beside gold, an example collection with
    another in the trash inside it, the hand-built `collections`, and
    `cards` and `dashboards`. An item marked archived is listed only
    with the trash. It records every call that writes, and answers a
    path in `failing` with a 500."""

    def __init__(self, cards=(), dashboards=(), samples=True, failing=(), collections=()):
        self.cards, self.dashboards, self.samples = list(cards), list(dashboards), samples
        self.collections, self.failing, self.writes = list(collections), failing, []

    def listed(self, items, archived):
        return [i for i in items if bool(i.get("archived")) == archived]

    def call(self, path, method="GET", data=None, timeout=None):
        if path in self.failing:
            return 500, {}
        if method != "GET":
            self.writes.append((method, path, data))
            return (204 if path.startswith("/api/database") else 200), {}
        if path == "/api/database":
            return 200, {"data": [{"id": 1, "name": "Sample Database", "engine": "h2", "is_sample": True}] * self.samples
                         + [{"id": 2, "name": "gold", "engine": "duckdb", "is_sample": False}]}
        if path == "/api/collection":
            return 200, [{"id": "root", "name": "Our analytics"},
                         {"id": 9, "name": "wealthdb (pre-defined)", "is_sample": False, "location": "/"}] \
                + [{"id": 4, "name": "Examples", "is_sample": True, "archived": False, "location": "/"}] * self.samples \
                + self.listed(self.collections, False)
        if path == "/api/collection?archived=true":
            return 200, [{"id": 3, "name": "Trash", "type": "trash", "is_sample": False, "location": "/"}] \
                + [{"id": 5, "name": "E-commerce", "is_sample": True, "archived": True, "location": "/4/"}] * self.samples \
                + self.listed(self.collections, True)
        kind, _, query = path.partition("?")
        items = {"/api/card": self.cards, "/api/dashboard": self.dashboards}[kind]
        return 200, self.listed(items, query == "f=archived")


_SHIPPED = [{"id": 1, "collection_id": 4, "database_id": 1, "creator_id": p.METABASE_USER},
            {"id": 2, "collection_id": 9, "database_id": 2, "creator_id": 1}]
_SHIPPED_DASH = [{"id": 1, "collection_id": 4, "creator_id": p.METABASE_USER},
                 {"id": 2, "collection_id": 9, "creator_id": 1}]
_REMOVED = [("DELETE", "/api/collection/5", None), ("PUT", "/api/collection/4", {"archived": True}),
            ("DELETE", "/api/collection/4", None), ("DELETE", "/api/database/1", None)]
api = ExamplesAPI(_SHIPPED, _SHIPPED_DASH)
with quiet():
    p.remove_examples(api)
check("the example collections go, the inner one first, each from the trash; then the Sample Database",
      api.writes == _REMOVED, str(api.writes))
api = FakeMetabase(ALL_VIEWS, tables_for(ALL_VIEWS + ["report_returns"]))
run_main(api)
check("a provision looks for them once the snapshot has passed its checks",
      ("GET", "/api/collection?archived=true") in api.calls, str(api.calls))
api = ExamplesAPI(_SHIPPED, _SHIPPED_DASH, samples=False)
with quiet():
    p.remove_examples(api)
check("a Metabase without examples is left as it is", api.writes == [], str(api.writes))
for _what, _cards, _dash in (
        ("a hand-built question in an example collection",
         _SHIPPED + [{"id": 3, "collection_id": 4, "database_id": 2, "creator_id": 1}], _SHIPPED_DASH),
        ("a hand-built question on the Sample Database",
         _SHIPPED + [{"id": 3, "collection_id": 7, "database_id": 1, "creator_id": 1}], _SHIPPED_DASH),
        ("a hand-built dashboard in an example collection",
         _SHIPPED, _SHIPPED_DASH + [{"id": 3, "collection_id": 4, "creator_id": 1}]),
        ("a hand-built question in the trash, out of an example collection",
         _SHIPPED + [{"id": 3, "collection_id": 5, "database_id": 2, "creator_id": 1, "archived": True}],
         _SHIPPED_DASH),
        ("a hand-built dashboard in the trash, out of an example collection",
         _SHIPPED, _SHIPPED_DASH + [{"id": 3, "collection_id": 4, "creator_id": 1, "archived": True}])):
    api = ExamplesAPI(_cards, _dash)
    with quiet():
        p.remove_examples(api)
    check(f"{_what} keeps the examples", api.writes == [], str(api.writes))
for _what, _colls in (
        ("a hand-built collection inside an example collection",
         [{"id": 6, "name": "Mine", "is_sample": False, "location": "/4/"}]),
        ("one in the trash, deeper down",
         [{"id": 6, "name": "Mine", "is_sample": False, "archived": True, "location": "/4/5/"}])):
    api = ExamplesAPI(_SHIPPED, _SHIPPED_DASH, collections=_colls)
    with quiet():
        p.remove_examples(api)
    check(f"{_what} keeps the examples", api.writes == [], str(api.writes))
api = ExamplesAPI(_SHIPPED, _SHIPPED_DASH, collections=[{"id": 6, "name": "Mine", "is_sample": False, "location": "/9/"},
                                                         {"id": 7, "name": "Old", "is_sample": False, "archived": True,
                                                          "location": "/"}])
with quiet():
    p.remove_examples(api)
check("hand-built collections elsewhere leave the examples to go, and stay",
      api.writes == _REMOVED, str(api.writes))
api = ExamplesAPI(_SHIPPED, _SHIPPED_DASH, failing=("/api/dashboard",))
with quiet():
    p.remove_examples(api)
check("a listing that fails keeps them too", api.writes == [], str(api.writes))
api = ExamplesAPI(_SHIPPED, _SHIPPED_DASH, failing=("/api/collection/4",))
with quiet():
    p.remove_examples(api)
check("a removal that fails does not stop the others",
      [w[:2] for w in api.writes] == [("DELETE", "/api/collection/5"), ("DELETE", "/api/database/1")], str(api.writes))


class SwitchAPI(FakeClient):
    """A fake client holding one gold database that reads `path`; a PUT
    records the details it sends."""

    def __init__(self, details):
        self.details, self.puts = details, []

    def call(self, path, method="GET", data=None, timeout=None):
        if method == "PUT":
            self.puts.append(data["details"])
            return 200, {}
        return 200, {"data": [{"id": 4, "name": "gold", "engine": "duckdb", "details": self.details}]}


_base = {"database_file": "/gold/wealthdb-1.db", "read_only": True, "memory_limit": "4GB",
         "threads": "8", "init_sql": "", "additional-options": "temp_directory=/spill/wealthdb-1.db.tmp"}
api = SwitchAPI(dict(_base))
with quiet():
    _id = p.ensure_database(api, "gold", "/gold/wealthdb-2.db", "/spill")
check("a new gold path is sent as the database's settings", _id == 4 and len(api.puts) == 1, api.puts)
check("...reading the new file, spilling in a directory of its own",
      api.puts and (api.puts[0]["database_file"], api.puts[0]["additional-options"])
      == ("/gold/wealthdb-2.db", "temp_directory=/spill/wealthdb-2.db.tmp"), api.puts)
api = SwitchAPI(dict(_base))
with quiet():
    p.ensure_database(api, "gold", "/gold/wealthdb-1.db", "/spill/")
check("the path the database reads already is not sent again", api.puts == [], api.puts)
api = SwitchAPI({k: v for k, v in _base.items() if k != "additional-options"})
with quiet():
    p.ensure_database(api, "gold", "/gold/wealthdb-1.db")
check("without a spill directory the driver's own spill path stands", api.puts == [], api.puts)

api = FakeAPI([], [], served="/gold/wealthdb-2.db")
with quiet():
    _got = (p.reads_gold_path(api, 4, "/gold/wealthdb-2.db"), p.reads_gold_path(api, 4, "/gold/wealthdb-3.db"))
check("the served path probe tells the file the server reads", _got == (True, False), _got)

# ---- the (uncategorized) label is a cross-repo contract -----------------

section("gold's spending label and the provisioner's constant")

# The provisioner does not merely DISPLAY this label, it FILTERS on it
# (the "Uncategorized share" card). Re-spelling either side would make
# that card return zero and read as "nothing is uncategorized" — the most
# reassuring possible way to be wrong. Scanning every derived file rather
# than one view keeps this correct when another view renders the label;
# set equality fails from either direction, and from a third spelling
# appearing.
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD_MIGRATIONS = os.path.join(_REPO, "wealthdb", "internal", "gold", "migrations")
# Every macro and view lives in gold's derived files, each object once;
# the LOCK lists the derived versions.
GOLD_DERIVED = os.path.join(_REPO, "wealthdb", "internal", "gold", "derived")
DERIVED_SQL = "\n".join(
    open(os.path.join(GOLD_DERIVED, f), encoding="utf-8").read()
    for f in sorted(os.listdir(GOLD_DERIVED)) if f.endswith(".sql"))
DERIVED_VERSIONS = [int(line.split()[0]) for line in
                    open(os.path.join(GOLD_DERIVED, "LOCK"), encoding="utf-8").read().split("\n") if line.strip()]
COALESCED = set(re.findall(
    r"COALESCE\(\s*(?:CASE\b[^()]*?END|spend_(?:primary|detailed))\s*,\s*"
    r"'([^']*)'\s*\)", DERIVED_SQL, re.S))
check("the derived views really do render a label for an unresolved category",
      bool(COALESCED), "the COALESCE shape moved; this check went vacuous")
check("gold's spending views render exactly the label the "
      "uncategorized-share card filters on",
      COALESCED == {sqlkit.UNCATEGORIZED},
      f"{COALESCED} != {{{sqlkit.UNCATEGORIZED!r}}}")

_CANONICAL = os.path.join(_REPO, "wealthdb", "internal", "canonical")


def _go_consts(file, type_name):
    """The values of the `Name Type = "value"` constants in a canonical
    Go file (goref.go_consts)."""
    text = open(os.path.join(_CANONICAL, file), encoding="utf-8").read()
    return set(goref.go_consts(text, type_name).values())


def _go_package(pkg):
    """The source of Go package `pkg` under wealthdb/internal, its tests
    left out, so a declaration is found in whichever file holds it."""
    d = os.path.join(_REPO, "wealthdb", "internal", pkg)
    return "\n".join(open(os.path.join(d, f), encoding="utf-8").read()
                     for f in sorted(os.listdir(d)) if f.endswith(".go") and not f.endswith("_test.go"))


# The demo's reader of the engine's Go source, which parses a slice and
# its constants.
_goref_spec = importlib.util.spec_from_file_location("goref", os.path.join(_REPO, "demo", "tests", "goref.py"))
goref = importlib.util.module_from_spec(_goref_spec)
_goref_spec.loader.exec_module(goref)


def _go_list(text, var, type_name=None):
    """The values of Go slice `var` in `text` (goref.go_slice), its names
    read through the `type_name` constants; None where `text` declares
    no such slice."""
    try:
        return goref.go_slice(text, var, type_name and goref.go_consts(text, type_name))
    except (AttributeError, KeyError):
        return None


# The guard's version is a migration that exists or a derived version,
# and no older than the newest one that (re)defines an object the cards
# read: a web_* view in the registry or a serving_* table a model names.
# A snapshot older than that can carry every view by name; only the
# version tells it apart.
_MIG_FILES = sorted(f for f in os.listdir(GOLD_MIGRATIONS) if f.endswith(".sql"))
check("the cards' minimum gold schema is a migration on disk or a derived version",
      any(f.startswith(f"{p.MIN_GOLD_SCHEMA:04d}_") for f in _MIG_FILES)
      or p.MIN_GOLD_SCHEMA in DERIVED_VERSIONS,
      p.MIN_GOLD_SCHEMA)
_MIG_TEXT = {int(f[:4]): open(os.path.join(GOLD_MIGRATIONS, f), encoding="utf-8").read()
             for f in _MIG_FILES}
_SERVED = sorted(set(re.findall(r"\bserving_\w+", "\n".join(
    sql for sql, _d in MODELS.values()))))


def _latest_definition(name):
    """The derived statement that defines view or macro `name`, as a
    CREATE OR REPLACE, so it runs over a stand-in of the same name. It
    ends, as gold splits the files, at the first line that ends with `;`
    and is no comment."""
    found = re.search(rf"^CREATE ((?:VIEW|MACRO) {name}\b.*)", DERIVED_SQL, re.S | re.M)
    if not found:
        return ""
    lines = []
    for line in found.group(1).splitlines(keepends=True):
        lines.append(line)
        if line.rstrip().endswith(";") and not line.lstrip().startswith("--"):
            break
    return "CREATE OR REPLACE " + "".join(lines)


def _defined_in(obj):
    """The migrations that create or redefine view, table or macro `obj`."""
    pat = rf"CREATE (?:OR REPLACE )?(?:VIEW|TABLE|MACRO) (?:IF NOT EXISTS )?{obj}\b"
    return [n for n, text in _MIG_TEXT.items() if re.search(pat, text)]


def _statement_code(text):
    """The code of the statement `text` starts with: comments left out,
    white space collapsed, up to its first `;` outside a quote."""
    out, i, quote = [], 0, None
    while i < len(text):
        c = text[i]
        if quote:
            quote = None if c == quote else quote
        elif text.startswith("--", i):
            i = text.find("\n", i)
            i = len(text) if i < 0 else i
            continue
        elif c in "'\"":
            quote = c
        elif c == ";":
            break
        out.append(c)
        i += 1
    return " ".join("".join(out).split())


def _last_migration_code(obj):
    """The code of the last migration statement that defines `obj`, its
    head left out."""
    text = "\n".join(_MIG_TEXT.values())
    heads = list(re.finditer(rf"CREATE OR REPLACE (?:VIEW|MACRO) {obj}\b", text))
    return _statement_code(text[heads[-1].end():]) if heads else None


def _newest(obj):
    """The newest version that (re)defines `obj`. A derived object whose
    code is its last migration's dates from that migration; one whose
    code moved past it from the newest derived version, as the LOCK does
    not say which version changed which object."""
    derived = re.search(rf"^CREATE (?:VIEW|MACRO) {obj}\b", DERIVED_SQL, re.M)
    if derived and _statement_code(DERIVED_SQL[derived.end():]) != _last_migration_code(obj):
        return DERIVED_VERSIONS[-1]
    return max(_defined_in(obj), default=None)


_READ_SQL = [sql_of(q) for _d, _desc, q in CARDS.values()] + [sql for sql, _d in MODELS.values()]
# The gold macros a card or a model calls.
_MACROS = sorted({m for q in _READ_SQL for m in re.findall(r"\b(\w+)\(", q)
                  if re.search(rf"^CREATE MACRO {m}\b", DERIVED_SQL, re.M)})
_NEWEST = {o: _newest(o) for o in p.web_views_wanted() + _SERVED + _MACROS}
check("the cards' minimum gold schema is no older than any view, macro or table they read",
      bool(_SERVED) and bool(_MACROS) and all(n is not None and n <= p.MIN_GOLD_SCHEMA for n in _NEWEST.values()),
      {o: n for o, n in _NEWEST.items() if n is None or n > p.MIN_GOLD_SCHEMA})
# The startup probe and that check read the views the SQL reads after
# FROM or JOIN, so a view a card names any other way would go unprobed.
_NAMED_VIEWS = {v for q in _READ_SQL for v in re.findall(r"\bweb_\w+", q)}
check("the probe wants every web_* view a card or a model names",
      _NAMED_VIEWS == set(p.web_views_wanted()), sorted(_NAMED_VIEWS ^ set(p.web_views_wanted())))
check("...and every table a card's field filter binds, with its columns",
      {(v, c) for _d, _desc, q in CARDS.values() for t in (q.get("native") or {}).get("template-tags", {}).values()
       if t.get("type") == "dimension" for _f, v, c in [t["dimension"]]}
      == {(t, c) for t, cs in REGISTRY.items() for c in cs})


def _migration_objects(*ns):
    """The tables of migrations ns, as they create or alter them, then the
    derived definitions of the views and macros they define, in the
    derived files' order: what a test database needs to stand in for that
    part of gold."""
    tables, names = [], set()
    for n in ns:
        tables += re.findall(r"^(?:CREATE TABLE|ALTER TABLE)\b.*?;\n", _MIG_TEXT[n], re.S | re.M)
        names |= set(re.findall(r"^CREATE OR REPLACE (?:VIEW|MACRO) (\w+)", _MIG_TEXT[n], re.M))
    ordered = sorted(names, key=lambda o: re.search(rf"^CREATE (?:VIEW|MACRO) {o}\b", DERIVED_SQL, re.M).start())
    return "".join(tables + [_latest_definition(o) for o in ordered])


def _view_body(view):
    """The derived CREATE statement for `view`, up to its `;`."""
    m = re.search(rf"VIEW {view} AS(.*);", _latest_definition(view), re.S)
    return m.group(1) if m else ""


# The gains and exposure views read a missing tax wrapper as
# taxable_personal, as the holdings views do, so a card reads the column
# as it stands and the Tax wrapper picker offers one value for it.
_FILLED = ("web_gains", "web_exposure")
check("the gains and exposure views fill a missing tax wrapper in",
      all(re.search(r"account_wrapper\(\w+\.tax_wrapper\) AS tax_wrapper", _view_body(v))
          for v in _FILLED),
      [v for v in _FILLED if "account_wrapper(" not in _view_body(v)])
_over_filled = {n: sql_of(q) for n, (_d, _desc, q) in CARDS.items()
                if sql_of(q) and any(f"FROM {v}" in sql_of(q) for v in _FILLED)}
check("...so no card over them fills it in again",
      bool(_over_filled) and not [n for n, q in _over_filled.items()
                                  if re.search(r"coalesce\(\s*tax_wrapper", q, re.I)],
      [n for n, q in _over_filled.items() if re.search(r"coalesce\(\s*tax_wrapper", q, re.I)])

# ---- the dashboard PUT payloads ---------------------------------------

section("dashboard layout payload")


class FakeDashboardAPI(FakeClient):
    def __init__(self):
        self.puts, self.next_id = [], 100

    def call(self, path, method="GET", data=None, timeout=None):
        if method == "GET":
            return 200, {"data": []}
        if method == "POST" and path == "/api/dashboard":
            self.next_id += 1
            return 200, {"id": self.next_id}
        if method == "PUT":
            self.puts.append((path, data))
        return 200, {}


card_ids = {name: 500 + i for i, name in enumerate(sorted(CARDS))}
laid = FakeDashboardAPI()
with quiet():
    rc = p.ensure_dashboards(laid, 7, card_ids, MID, None, {n: c[1] for n, c in CARDS.items()})
check("ensure_dashboards lays out every dashboard", rc == 0)

section("each provisioning pass prints its counts on one line")


class FakeSaveAPI(FakeClient):
    def __init__(self):
        self.next_id = 0

    def call(self, path, method="GET", data=None, timeout=None):
        if method == "POST" and path in ("/api/card", "/api/dashboard"):
            self.next_id += 1
            return 200, {"id": self.next_id}
        return 200, {}


buf = io.StringIO()
api = FakeSaveAPI()
with contextlib.redirect_stdout(buf):
    model_ids = p.ensure_models(api, 1, 7, {})
    check("models save", model_ids is not None)
    saved = p.ensure_cards(api, 1, 7, {}, FIELD_IDS, model_ids)
    check("cards save", saved is not None)
    rc = p.ensure_dashboards(api, 7, saved[0], model_ids, None, saved[1])
    check("dashboards save", rc == 0)
printed = buf.getvalue()
n_cards = len(p.card_defs())
for want in (f"provision: report models ({p._ccy_slash()}) — {len(p.report_models())} created, "
             f"0 updated, 0 unchanged, 0 retired",
             f"provision: questions — {n_cards} created, 0 updated, 0 unchanged, 0 retired",
             f"provision: dashboards — {len(DEFS)} created, 0 updated, "
             "0 unchanged, 0 retired"):
    check(f"prints '{want.split(' — ')[0]}' with its counts", want in printed, printed)
check("...and one line per pass", printed.count("provision: ") == 3, printed)

section("a card already on the server is not sent again")
TAG_REF = ["field", 41, None]
payload = {"name": "n", "type": "question", "description": "d",
           "collection_id": 7, "display": "bar",
           "visualization_settings": {"graph.dimensions": ["a"], "graph.show_values": True},
           "dataset_query": {"type": "native", "database": 1,
                             "native": {"query": "SELECT 1 [[AND {{source}}]]",
                                        "template-tags": {"source": {
                                            "id": "s", "name": "source", "type": "dimension",
                                            "dimension": TAG_REF, "default": None}}}}}


def server_card(body, card_id=9):
    """The card as Metabase v0.59 returns it in the legacy form: the
    template tag's field reference typed, an empty tag map left out."""
    full = json.loads(json.dumps(body))
    full["id"] = card_id
    native = full["dataset_query"].get("native") or {}
    for tag in (native.get("template-tags") or {}).values():
        if tag.get("dimension"):
            tag["dimension"][2] = {"base-type": "type/Text"}
    if native.get("template-tags") == {}:
        del native["template-tags"]
    return full


stored = server_card(payload)
check("an equal card matches", p.card_same(stored, payload))
changed = dict(stored, description="other")
check("a changed card does not match", not p.card_same(changed, payload))
check("a card without its query does not match", not p.card_same({"id": 9, "name": "n"}, payload))
dropped = json.loads(json.dumps(payload))
del dropped["visualization_settings"]["graph.show_values"]
check("a payload that drops a visualization setting does not match",
      not p.card_same(stored, dropped))
untagged = json.loads(json.dumps(payload))
untagged["dataset_query"]["native"]["template-tags"] = {}
check("a payload that drops a template tag does not match", not p.card_same(stored, untagged))
check("an empty tag map the server left out matches",
      p.card_same(server_card(untagged), untagged))
retyped = server_card(payload)
retyped["dataset_query"]["native"]["template-tags"]["source"]["dimension"] = ["field", 42, None]
check("a tag on another field does not match", not p.card_same(retyped, payload))
joined = server_card(payload)
joined["dataset_query"]["native"]["template-tags"]["source"]["dimension"] = [
    "field", 41, {"base-type": "type/Text", "join-alias": "j"}]
check("a typed tag that carries more than its base type does not match",
      not p.card_same(joined, payload))
tile = {"card_id": 1, "row": 0, "col": 0, "size_x": 1, "size_y": 1,
        "series": [], "parameter_mappings": [], "inline_parameters": None,
        "visualization_settings": {"card.title": "t"}}
check("equal tiles match", p._dashcards_same([dict(tile, id=9)], [tile]))
server_tile = dict(tile, id=9, entity_id="server-only", series=None, inline_parameters=[])
check("a server-shaped tile matches", p._dashcards_same([server_tile], [tile]))
moved = dict(tile, row=1)
check("a moved tile does not match", not p._dashcards_same([tile], [moved]))
# Metabase gives the order of a tile's mappings no meaning, so a tile
# stored with them in another order is not sent again.
_two = [{"parameter_id": "a", "card_id": 1, "target": ["variable", ["template-tag", "x"]]},
        {"parameter_id": "b", "card_id": 1, "target": ["dimension", ["template-tag", "y"]]}]
check("a tile whose mappings differ only in their order matches",
      p._dashcards_same([dict(tile, id=9, parameter_mappings=_two[::-1])], [dict(tile, parameter_mappings=_two)]))
check("...and one that lacks a mapping does not",
      not p._dashcards_same([dict(tile, id=9, parameter_mappings=_two[:1])], [dict(tile, parameter_mappings=_two)]))
check("...nor one that maps another picker",
      not p._dashcards_same([dict(tile, id=9, parameter_mappings=[_two[0], dict(_two[1], parameter_id="c")])],
                            [dict(tile, parameter_mappings=_two)]))
beside = dict(tile, col=6, card_id=2)
check("tiles listed in another order match",
      p._dashcards_same([dict(beside, id=10), dict(tile, id=9)], [tile, beside]))
retitled = dict(tile, visualization_settings={})
check("a tile that drops a setting does not match", not p._dashcards_same([tile], [retitled]))


class FetchCard(FakeClient):
    """A card list in MBQL 5, and the legacy form only when asked for."""

    def __init__(self, body):
        self.body = body
        self.puts = 0

    def call(self, path, method="GET", data=None, timeout=None):
        if method == "GET" and path == "/api/card/9?legacy-mbql=true":
            return 200, server_card(self.body)
        if method == "GET" and path == "/api/card/9":
            return 200, dict(self.body, id=9, dataset_query={"lib/type": "mbql/query", "stages": []})
        if method == "PUT":
            self.puts += 1
            return 200, {"id": 9}
        return 200, {}


listed = {"n": {"id": 9, "name": "n", "dataset_query": {"lib/type": "mbql/query"}}}
fetch = FetchCard(dict(payload))
with quiet():
    saved = p.upsert_cards(fetch, listed, {"n": payload}, "card")
check("a stored card read in the legacy form is not sent",
      saved == ({"n": 9}, 0, 0, 1) and fetch.puts == 0, saved)
fetch.body["description"] = "other"
with quiet():
    saved = p.upsert_cards(fetch, listed, {"n": payload}, "card")
check("a changed card is sent", saved == ({"n": 9}, 0, 1, 0) and fetch.puts == 1, saved)
fetch.body["description"] = payload["description"]
for label, fail in (("an error status", lambda: (500, {"message": "down"})),
                    ("a read cut short", lambda: (_ for _ in ()).throw(http.client.IncompleteRead(b"")))):
    fetch.puts = 0

    def failing(path, method="GET", data=None, fail=fail):
        if method == "GET" and "legacy-mbql" in path:
            return fail()
        return fetch.call(path, method, data)

    with quiet():
        saved = p.upsert_cards(Answering(failing), listed, {"n": payload}, "card")
    check(f"a card read that fails with {label} is sent",
          saved == ({"n": 9}, 0, 1, 0) and fetch.puts == 1, saved)

section("an unchanged dashboard is not sent again")


def server_dashboard(data):
    """What a GET returns after a PUT: tile ids and keys of the
    server's own, and an empty list where the payload sent null."""
    if not isinstance(data, dict) or "dashcards" not in data:
        return data
    out = dict(data)
    out["dashcards"] = [dict(dc, id=1000 + i, entity_id="server-only",
                             inline_parameters=dc.get("inline_parameters") or [])
                        for i, dc in enumerate(data.get("dashcards") or [])]
    return out


class RememberDashboards(FakeClient):
    """Keeps what each PUT laid out and answers a GET with it. A
    dashboard id in `failing` answers its GET with a 500, and one in
    `refused` its PUT. `puts` counts the PUTs and `put_ids` holds the
    ids they went to."""

    def __init__(self):
        self.next_id = 100
        self.names = {}
        self.layouts = {}
        self.puts = 0
        self.put_ids = set()
        self.failing = set()
        self.refused = set()

    def call(self, path, method="GET", data=None, timeout=None):
        if method == "GET" and path.startswith("/api/collection/"):
            return 200, {"data": [{"name": n, "id": i} for n, i in self.names.items()]}
        if method == "GET" and path.startswith("/api/dashboard/"):
            i = int(path.rsplit("/", 1)[-1])
            if i in self.failing:
                return 500, {"message": "down"}
            return 200, server_dashboard(self.layouts.get(i, {}))
        if method == "POST" and path == "/api/dashboard":
            self.next_id += 1
            self.names[data["name"]] = self.next_id
            return 200, {"id": self.next_id}
        if method == "PUT" and path.startswith("/api/dashboard/"):
            self.puts += 1
            i = int(path.rsplit("/", 1)[-1])
            self.put_ids.add(i)
            if i in self.refused:
                return 500, {"message": "refused"}
            if data.get("dashcards") is not None:
                self.layouts[i] = dict(data)
            elif i in self.layouts and "parameters" in data:
                self.layouts[i]["parameters"] = data["parameters"]
            return 200, {}
        return 200, {}


n_dash = len(DEFS)
remembered = RememberDashboards()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    first = p.ensure_dashboards(remembered, 7, card_ids, MID)
check("first dashboard pass lays them out", first == 0 and remembered.puts > 0)
check("...counting each dashboard it made as created, not updated",
      f"— {n_dash} created, 0 updated, 0 unchanged," in buf.getvalue(), buf.getvalue())
remembered.puts = 0
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    second = p.ensure_dashboards(remembered, 7, card_ids, MID)
check("an unchanged dashboard is not sent", second == 0 and remembered.puts == 0)
check("...and the second run counts every dashboard unchanged",
      f"— 0 created, 0 updated, {n_dash} unchanged," in buf.getvalue(), buf.getvalue())
one = next(iter(remembered.layouts))
remembered.layouts[one]["description"] = "edited"
remembered.puts = 0
with quiet():
    third = p.ensure_dashboards(remembered, 7, card_ids, MID)
check("a changed dashboard is sent", third == 0 and remembered.puts > 0)
remembered.failing, remembered.put_ids = {one}, set()
with quiet():
    fourth = p.ensure_dashboards(remembered, 7, card_ids, MID)
check("a dashboard whose read fails is sent, and only that one",
      fourth == 0 and remembered.put_ids == {one}, remembered.put_ids)
# A new picker default, here the As of day's, changes the pickers alone
# of the dashboards that carry it: they go in one PUT of the parameters,
# and the tiles stay.
remembered.failing, remembered.put_ids, remembered.puts = set(), set(), 0
_alloc = remembered.names["Allocation"]
_tiles = remembered.layouts[_alloc]["dashcards"]
_asof_default = sqlkit.ASOF_DEFAULT
try:
    sqlkit.ASOF_DEFAULT = "2026-10-25"
    with quiet():
        fifth = p.ensure_dashboards(remembered, 7, card_ids, MID)
finally:
    sqlkit.ASOF_DEFAULT = _asof_default
check("a new As of day default is sent as the pickers alone, to the Allocation and Private Markets dashboards",
      fifth == 0 and remembered.puts == 4
      and remembered.put_ids == {remembered.names[n] for n in ("Allocation", "Allocation (privacy)",
                                                               "Private Markets", "Private Markets (privacy)")}
      and remembered.layouts[_alloc]["dashcards"] is _tiles, (remembered.puts, remembered.put_ids))
# A refused pickers-only PUT stops the run.
remembered.refused = {_alloc}
_err = io.StringIO()
try:
    sqlkit.ASOF_DEFAULT = "2026-10-24"
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(_err):
        sixth = p.ensure_dashboards(remembered, 7, card_ids, MID)
finally:
    sqlkit.ASOF_DEFAULT = _asof_default
check("...and a refused one fails the run, naming the dashboard",
      sixth == 1 and "failed to update the filters of 'Allocation' (500): refused" in _err.getvalue(),
      (sixth, _err.getvalue()))

layouts = [d for _path, d in laid.puts if d.get("dashcards")]
api_puts_layout = [(path, d) for path, d in laid.puts if d.get("dashcards")]

# Where the snapshot holds no withholding table, the Withholding tiles
# read the tax booked alone, and their titles say so; a probe that does
# not answer keeps the cards' names.


class FakeProbeAPI(FakeClient):
    def __init__(self, status, rows=None):
        self.status, self.rows, self.queries = status, rows, []

    def call(self, path, method="GET", data=None, timeout=None):
        self.queries.append(data["native"]["query"])
        return self.status, {"data": {"rows": self.rows}}


_probed = {}
for _label, _status, _rows in (("a rate", 202, [[True]]), ("no rate", 202, [[False]]),
                               ("no answer", 500, None)):
    api = FakeProbeAPI(_status, _rows)
    _probed[_label] = p.withholding_table(api, 1)
check("the withholding probe reads whether the withholding table holds any rate",
      _probed == {"a rate": True, "no rate": False, "no answer": None}
      and api.queries == ["SELECT (SELECT count(*) FROM yield_withholding)"
                          " + (SELECT count(*) FROM yield_withholding_accounts) > 0"], _probed)
_titles = p.tile_titles(False)
check("...and without a table the Withholding tiles' titles say they read what was received",
      _titles == {"Withholding": "Received withholding — no withholding table",
                  "Income after withholding": "Income after received withholding",
                  "Withholding (privacy)": "Received withholding — no withholding table (privacy)",
                  "Income after withholding (privacy)": "Income after received withholding (privacy)"}
      and p.tile_titles(True) == {} and p.tile_titles(None) == {}, _titles)
api = FakeDashboardAPI()
with quiet():
    p.ensure_dashboards(api, 7, card_ids, MID, _titles)
_titled = {dc["card_id"]: dc["visualization_settings"].get("card.title")
           for _path, d in api.puts if d.get("name") in ("Income", "Income (privacy)")
           for dc in d.get("dashcards", []) if dc["visualization_settings"].get("card.title")}
# Called without descriptions, no tile carries a description of its
# own; every other dashboard is laid out as before.
_changed = {d.get("name") for k, d in enumerate(x for _path, x in api.puts if x.get("dashcards"))
            if d != layouts[k]}
_noted = {d.get("name") for d in layouts
          if any("card.description" in dc["visualization_settings"] for dc in d["dashcards"])}
check("...which the tiles show in place of the cards' names, and no other tile changes",
      _titled == {card_ids[c]: t for c, t in _titles.items()}
      and _changed == {"Income", "Income (privacy)"} | _noted, (_titled, _changed))

spend_layouts = [d for d in layouts if d.get("name") == "Spending"]
check("the Spending dashboard was laid out", len(spend_layouts) == 1)
if spend_layouts:
    body = spend_layouts[0]
    # A share of rows reads the same in every currency, so the Currency
    # picker does not reach it.
    ROW_SHARE_IDS = {card_ids["Uncategorized share"]}
    check("its five pickers are attached",
          [x["id"] for x in body["parameters"]] ==
          [pickers.SPEND_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
           pickers.ACCOUNT_PARAM_ID, pickers.CATEGORY_PARAM_ID])
    tiles = [dc for dc in body["dashcards"] if dc["card_id"] is not None]
    check("every tile plus the switch link is present",
          len(tiles) == 14 and len(body["dashcards"]) == 15)
    FEE_IDS = {card_ids[c] for c in ("Fees by portfolio", "Fee rate by portfolio")}
    VS_YEAR_IDS = {card_ids[c] for c in ("Spending against last year", "Categories against last year")}
    check("every picker lands on every tile",
          all({m["parameter_id"] for m in dc["parameter_mappings"]} ==
              {pickers.SPEND_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
               pickers.ACCOUNT_PARAM_ID, pickers.CATEGORY_PARAM_ID}
              for dc in tiles
              if dc["card_id"] != card_ids["Card balances over time"]
              and dc["card_id"] not in FEE_IDS | ROW_SHARE_IDS | VS_YEAR_IDS),
          json.dumps([[m["parameter_id"] for m in dc["parameter_mappings"]]
                      for dc in tiles]))
    for dc in (dc for dc in tiles if dc["card_id"] in FEE_IDS):
        check("a fee tile takes Currency, Time range, Source and Account, and declines Category",
              {m["parameter_id"] for m in dc["parameter_mappings"]} ==
              {pickers.SPEND_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID, pickers.ACCOUNT_PARAM_ID})
    for dc in (dc for dc in tiles if dc["card_id"] in VS_YEAR_IDS):
        check("a tile against last year takes Currency, Time range and Category, and declines Source and Account",
              {m["parameter_id"] for m in dc["parameter_mappings"]} ==
              {pickers.SPEND_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.CATEGORY_PARAM_ID})
    balances = [dc for dc in tiles
                if dc["card_id"] == card_ids["Card balances over time"]][0]
    check("the card-balances tile takes every picker but the category one",
          {m["parameter_id"] for m in balances["parameter_mappings"]} ==
          {pickers.SPEND_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
           pickers.ACCOUNT_PARAM_ID})

twin = [d for d in layouts if d.get("name") == "Spending (privacy)"]
check("the Spending twin was laid out", len(twin) == 1)
if twin:
    body = twin[0]
    check("the twin's filter bar carries no account picker",
          pickers.ACCOUNT_PARAM_ID not in [x["id"] for x in body["parameters"]])
    check("...and no tile maps one, the privacy-exempt tile included",
          not [dc for dc in body["dashcards"]
               if any(m["parameter_id"] == pickers.ACCOUNT_PARAM_ID
                      for m in dc["parameter_mappings"])])
    check("every mapping on the twin names a picker it actually carries",
          all(m["parameter_id"] in {x["id"] for x in body["parameters"]}
              for dc in body["dashcards"] for m in dc["parameter_mappings"]))

# Every Wealth Overview, Allocation and Exposure tile, on the base and on
# the twin, answers every picker its dashboard carries — the currency one
# above all, since a tile it misses silently keeps showing USD. The
# Overview's tiles borrowed from the other dashboards take the pickers
# their cards have (the Wealth Overview section below); the
# Top-positions tiles take the vehicle as well.
_TOP = {card_ids[c] for c in ("Top 100 positions", "Top 100 positions (privacy)")}
_BORROWED = {card_ids[c] for t in ("Wealth Overview", "Wealth Overview" + p.PRIVACY_SUFFIX)
             for c, *_ in DEFS[t][3] if c.removesuffix(p.PRIVACY_SUFFIX) in HOMES
             and c.removesuffix(p.PRIVACY_SUFFIX) != "Asset class mix over time"}
_SELECTION = {pickers.WEALTH_TAX_WRAPPER_PARAM_ID, pickers.ASSET_PARAM_ID}
# The tiles that read the picked benchmark take its picker too.
_BENCHMARKED = {card_ids[n] for n, c in CARDS.items() if "{{benchmark}}" in sql_of(c[2])}
# The debt view carries no asset class, the issuers view neither a source
# nor a tax wrapper: those tiles take what their views can narrow by.
_DEBT = {card_ids[c + s] for c in ("Debt by credit rating, share of debt and cash", "Debt by maturity",
                                   "Debt by coupon kind", "Public equity by cycle")
         for s in ("", p.PRIVACY_SUFFIX)}
_ISSUERS = {card_ids["Top 100 issuers" + s] for s in ("", p.PRIVACY_SUFFIX)}
# The overview's three headline figures read the latest snapshot
# whatever the time range.
_LATEST = {card_ids[c + s] for c in ("Net worth", "Positions value", "Cash balance")
           for s in ("", p.PRIVACY_SUFFIX)}
for _d, _want in (("Wealth Overview", {pickers.WEALTH_CURRENCY_PARAM_ID,
                                       pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID} | _SELECTION),
                  ("Allocation", {pickers.WEALTH_CURRENCY_PARAM_ID,
                                  pickers.ASOF_PARAM_ID, pickers.SOURCE_PARAM_ID} | _SELECTION),
                  ("Exposure", {pickers.EXPOSURE_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
                                pickers.EXPOSURE_TAX_WRAPPER_PARAM_ID, pickers.EXPOSURE_ASSET_CLASS_PARAM_ID})):
    for _name in (_d, _d + p.PRIVACY_SUFFIX):
        _body = [d for d in layouts if d.get("name") == _name][0]
        _tiles = [dc for dc in _body["dashcards"] if dc["card_id"] is not None and dc["card_id"] not in _BORROWED]

        def _expected(cid, want=_want):
            if cid in _BENCHMARKED:
                want = want | {p.BENCHMARK_PARAM_ID}
            if cid in _TOP:
                return want | {pickers.VEHICLE_PARAM_ID}
            if cid in _DEBT:
                return want - {pickers.EXPOSURE_ASSET_CLASS_PARAM_ID}
            if cid in _ISSUERS:
                return {pickers.WEALTH_CURRENCY_PARAM_ID, pickers.ASOF_PARAM_ID, p.BENCHMARK_PARAM_ID}
            if cid in _LATEST:
                return want - {pickers.TIME_PARAM_ID}
            return want
        _off = [dc["card_id"] for dc in _tiles
                if {m["parameter_id"] for m in dc["parameter_mappings"]} != _expected(dc["card_id"])]
        check(f"every '{_name}' tile answers the pickers its views can narrow by",
              bool(_tiles) and not _off, _off)
        check(f"on '{_name}', only the Top-positions tile carries a filter of its own, the vehicle",
              all(dc.get("inline_parameters") == ([pickers.VEHICLE_PARAM_ID] if dc["card_id"] in _TOP else [])
                  for dc in _tiles),
              [(dc["card_id"], dc.get("inline_parameters")) for dc in _tiles if dc.get("inline_parameters")])

# Each tile's SQL holds the clauses its pickers land on: a picker
# mapped onto a tag the SQL never references filters nothing.
_WA = {n for d in ("Wealth Overview", "Allocation") for s in ("", p.PRIVACY_SUFFIX)
       for n, *_ in DEFS[d + s][3] if card_ids[n] not in _BORROWED}
# The issuers card covers the whole book: its view carries no source,
# tax wrapper or asset class (above).
_wa_sql = {n: sql_of(CARDS[n][2]) for n in _WA if not n.startswith("Top 100 issuers")}
check("every Wealth Overview and Allocation holdings tile narrows to the tax wrapper and the asset class",
      all("[[AND {{tax_wrapper}}]]" in q and "[[AND {{asset_class}}]]" in q for q in _wa_sql.values()),
      [n for n, q in _wa_sql.items() if "{{tax_wrapper}}" not in q or "{{asset_class}}" not in q])

# The history and latest models read the tables `web refresh` fills, not
# the macros: a macro computes every day of history on each read.
_MODELS_SQL = {n: sql for n, (sql, _d) in p.report_models().items()}
check("no report model reads a history macro",
      not any("_history_multi()" in q for q in _MODELS_SQL.values()),
      [n for n, q in _MODELS_SQL.items() if "_history_multi()" in q])
check("the accounts, positions and sources latest models and the transactions ones read their tables"
      " or the view of their source table",
      all(f"FROM {t}" in _MODELS_SQL[m] for m, t in (
          ("report_accounts_latest", "serving_accounts_latest"),
          ("report_positions_latest", "serving_positions_latest"),
          ("report_sources_latest", "web_sources_observed"),
          ("report_global_latest", "serving_global_latest"),
          ("report_portfolios_latest", "serving_portfolios_latest"),
          ("report_transactions", "serving_transactions"))))
# The tables are a cross-language contract: the models name them here,
# and web-materialize rewrites the ones serving_materialize.go lists. A
# table renamed on one side would break every model that reads it at
# runtime only.
_sm = open(os.path.join(_REPO, "wealthdb", "internal", "gold", "serving_materialize.go"),
           encoding="utf-8").read()
_sm_list = re.search(r"var servingTables = .*?\n\}", _sm, re.S)
_GO_SERVING = set(re.findall(r'\{"(serving_\w+)",', _sm_list.group(0))) if _sm_list else set()
check("every serving table a model reads is one web-materialize rewrites",
      bool(_SERVED) and set(_SERVED) <= _GO_SERVING,
      sorted(set(_SERVED) - _GO_SERVING) if _GO_SERVING else "servingTables not found")
# gold creates each listed table from its macro's columns, so the macro
# is a derived one.
_GO_SERVING_MACROS = dict(re.findall(r'\{"(serving_\w+)", "(\w+)\(', _sm_list.group(0))) if _sm_list else {}
check("...and one gold creates from a derived macro",
      bool(_SERVED) and all(_latest_definition(_GO_SERVING_MACROS.get(t, "-")) for t in _SERVED),
      [t for t in _SERVED if not _latest_definition(_GO_SERVING_MACROS.get(t, "-"))])


# ---- Income dashboards ----------------------------------------------
section("Income dashboards")

INCOME_CARD_NAMES = ["Income — monthly trend", "Net income",
                     "Uncategorized income share", "Income by type",
                     "Top 50 payers", "Largest receipts"]

check("every Income tile is defined",
      all(n in CARDS for n in INCOME_CARD_NAMES),
      [n for n in INCOME_CARD_NAMES if n not in CARDS])

# Every income tile reads the serving view and takes the currency
# variable: a tile that summed every reporting currency would be
# silently and plausibly wrong.
_income_sql = {n: sql_of(CARDS[n][2]) for n in INCOME_CARD_NAMES if n in CARDS}
check("every Income tile is native over web_income",
      all("web_income" in q for q in _income_sql.values()),
      [n for n, q in _income_sql.items() if "web_income" not in q])
# Every MONEY tile reads the currency variable; the uncategorized
# share is a share of rows and is the same in every currency, so it
# declares no such variable rather than a required one it ignores.
check("every Income money tile reads the currency variable",
      all("{{currency}}" in q for n, q in _income_sql.items()
          if n != "Uncategorized income share"),
      [n for n, q in _income_sql.items()
       if n != "Uncategorized income share" and "{{currency}}" not in q])
check("the uncategorized-share tile declares no currency variable",
      "{{currency}}" not in _income_sql["Uncategorized income share"])
# ...and none of them negates: gold stores a receipt positive, and the
# negation is the spending family's alone.
_negating = [n for n, q in _income_sql.items()
             if any(f"-value_{c}" in q for c in _CCY_LOWER)]
check("no Income tile negates the value", not _negating, _negating)

# The payer ranking excludes the lines that have no payer rather than
# grouping them under a blank.
check("Top 50 payers excludes lines with no payer",
      "payer_name IS NOT NULL" in _income_sql.get("Top 50 payers", ""))

# The rings: the money one keeps its total in the hole, the share one
# has none to keep.
check("the Income ring shows its total",
      CARD_DEFS["Income by type"].viz.get("pie.show_total") is True,
      CARD_DEFS["Income by type"].viz)
check("the Income share ring shows no total",
      CARD_DEFS["Income by type (privacy)"].viz.get("pie.show_total") is False,
      CARD_DEFS["Income by type (privacy)"].viz)

# The twin redacts by dropping, not disguising.
#
# Every twin card, not just the income ones: a twin's SQL is where a
# column is dropped, and the check is the same question on every
# dashboard.
_twin_sql = {n: sql_of(CARDS[n][2]) for n in CARDS if n.endswith(p.PRIVACY_SUFFIX)}
# Redaction is about the OUTPUT: a name may be a GROUP BY key inside a
# CTE — that is how the ranking keeps its shape — but no projection the
# card renders may carry one.
#
# Four things this reader has to get right:
#   - COMMENTS are stripped first, so `-- SELECT payer_name` neither
#     hides a projection nor invents one.
#   - SUBQUERIES are stripped, so a scan cannot land inside
#     `(SELECT total FROM t)` and read the projection as empty.
#   - EVERY top-level SELECT arm is read, not just the last: a UNION's
#     other arm renders too.
#   - `*` is REFUSED outright. `SELECT * FROM m` over a CTE grouped by
#     payer_name projects the name while naming no column, so no
#     column-name test can see it.


def _strip_sql_comments(q):
    """`q` with `--` line comments and `/* */` blocks removed."""
    q = re.sub(r"/\*.*?\*/", " ", q, flags=re.S)
    return "\n".join(line.split("--")[0] for line in q.splitlines())


def _strip_parens(q):
    """`q` with every parenthesized group removed, so a scan for a
    top-level SELECT cannot land inside a subquery."""
    out, depth = [], 0
    for ch in q:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _strip_subqueries(q):
    """`q` with only the parenthesized groups that CONTAIN a SELECT
    removed.

    _strip_parens is too blunt for reading a projection: it also deletes
    `upper(payer_name)` down to `upper`, and a column-name test over
    that sees nothing. A redacting twin that wrapped a name in any
    function would have passed. Ordinary calls are therefore kept and
    only real subqueries dropped."""
    out, buf, depth = [], [], 0
    for ch in q:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            buf.append(ch)
            depth -= 1
            if depth == 0:
                group = "".join(buf)
                # A subquery is dropped; any other call is kept whole.
                out.append(" " if re.search(r"\bSELECT\b", group, re.I) else group)
                buf = []
        elif depth > 0:
            buf.append(ch)
        else:
            out.append(ch)
    return "".join(out) + "".join(buf)


def _projections(q):
    """Every top-level SELECT's projection list — the text between each
    SELECT and the FROM/ORDER/GROUP that ends it, outside parentheses:
    a window's `OVER (ORDER BY ...)` ends nothing.

    Subqueries are dropped first so a scan cannot land inside one, and
    ordinary function calls are kept so a name wrapped in one is still
    visible. A query with no top-level SELECT left yields nothing, which
    is a shape no card here has and which the vacuity guard below
    catches."""
    flat = _strip_subqueries(_strip_sql_comments(q))
    out = []
    for m in re.finditer(r"\bSELECT\b", flat, re.I):
        tail = flat[m.end():]
        end, depth = len(tail), 0
        for k in re.finditer(r"[()]|\b(?:FROM|ORDER\s+BY|GROUP\s+BY|LIMIT|UNION)\b", tail, re.I):
            depth += {"(": 1, ")": -1}.get(k.group(0), 0)
            if depth == 0 and k.group(0) not in "()":
                end = k.start()
                break
        out.append(tail[:end])
    return out


def _ctes(q):
    """The top-level CTEs of `q`, name to body: `WITH a AS (...), b AS
    (...)` before the query that reads them."""
    flat = _strip_sql_comments(q)
    m = re.match(r"\s*WITH\b", flat, re.I)
    out, i = {}, m.end() if m else None
    while i is not None:
        head = re.compile(r"\s*([A-Za-z_]\w*)\s+AS\s*\(", re.I).match(flat, i)
        if not head:
            break
        depth, j = 1, head.end()
        while depth and j < len(flat):
            depth += {"(": 1, ")": -1}.get(flat[j], 0)
            j += 1
        out[head.group(1)] = flat[head.end():j - 1]
        comma = re.compile(r"\s*,").match(flat, j)
        i = comma.end() if comma else None
    return out


_CTE_STAR = re.compile(r"\s*([A-Za-z_]\w*)\s*\.\s*\*\s*")


def _output_projections(q):
    """The projections whose columns reach a query's rows: its top-level
    ones, with a `cte.*` item read through to that CTE's own, so a
    wrapper that only orders a card's rows hides nothing."""
    ctes, out = _ctes(q), []
    for pr in _projections(q):
        out.append(pr)
        for item in pr.split(","):
            m = _CTE_STAR.fullmatch(item)
            if m and m.group(1) in ctes:
                out += _output_projections(ctes[m.group(1)])
    return out


def _blind_star(q):
    """True when a query's rows take columns it never names: a `*`, or
    an `alias.*` that is not one of its own CTEs read through."""
    ctes = _ctes(q)
    for pr in _projections(q):
        for item in pr.split(","):
            m = _CTE_STAR.fullmatch(item)
            if m and m.group(1) in ctes:
                if _blind_star(ctes[m.group(1)]):
                    return True
            elif _star_projection(item):
                return True
    return False


_REDACTED = ("payer_name", "account_label", "display_name", "account_external_id",
             "merchant_name", "merchant_signature", "payer_signature", "counterparty")


def _star_projection(proj):
    """True when a projection item is a bare `*` or `alias.*`.

    Read per ITEM, because `*` is also multiplication and every
    percentage card here divides by a total and multiplies by 100. A
    leading DISTINCT / ALL is stripped first: `SELECT DISTINCT *` over a
    CTE grouped by a name projects the name while naming no column,
    which is the whole reason `*` is refused."""
    for item in proj.split(","):
        bare = re.sub(r"^\s*(DISTINCT|ALL)\b", "", item, flags=re.I).strip()
        if bare == "*" or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\s*\.\s*\*", bare):
            return True
    return False


_leaks = {}
for _n, _q in _twin_sql.items():
    _projs = _output_projections(_q)
    _bad = [c for c in _REDACTED
            if any(re.search(rf"\b{c}\b", pr) for pr in _projs)]
    if _blind_star(_q):
        _bad.append("* (projects whatever the source carries)")
    if _bad:
        _leaks[_n] = _bad
check("no privacy twin card projects an identifying column", not _leaks, _leaks)

# The reader must actually be reading something. A projection extractor
# that silently returned [] would pass the check above on every card.
check("the redaction reader found a projection in every twin card",
      all(_projections(q) for q in _twin_sql.values()),
      [n for n, q in _twin_sql.items() if not _projections(q)])
check("...and it reads more than one arm where there is more than one",
      len(_projections("SELECT a FROM t UNION ALL SELECT b FROM u")) == 2,
      _projections("SELECT a FROM t UNION ALL SELECT b FROM u"))
check("...and reads past a window's own ORDER BY",
      any("v_pct" in pr for pr in _projections(
          "SELECT row_number() OVER (ORDER BY v DESC) AS rank, v AS v_pct FROM m")))
check("...and it does not read a commented-out one",
      _projections("-- SELECT payer_name\nSELECT rank FROM m") == [" rank "],
      _projections("-- SELECT payer_name\nSELECT rank FROM m"))
# A name wrapped in a function call is still a name. Dropping every
# parenthesized group would delete the argument along with the parens
# and see an empty projection.
check("...and it reads through a CTE whose rows the query takes with `cte.*`",
      any("payer_name" in pr for pr in _output_projections(
          "WITH q AS (SELECT payer_name, v FROM t), r AS (SELECT 1 AS k)\nSELECT q.* FROM q")),
      _output_projections("WITH q AS (SELECT payer_name, v FROM t), r AS (SELECT 1 AS k)\nSELECT q.* FROM q"))
check("...but not into a CTE it only joins or groups",
      not any("payer_name" in pr for pr in _output_projections(
          "WITH g AS (SELECT payer_name, sum(v) AS v FROM t GROUP BY 1)\nSELECT rank FROM g")))
check("...and a star over anything but its own CTE is blind",
      _blind_star("SELECT x.* FROM t x") and _blind_star("SELECT * FROM t")
      and not _blind_star("WITH q AS (SELECT a FROM t)\nSELECT q.* FROM q")
      and _blind_star("WITH q AS (SELECT * FROM t)\nSELECT q.* FROM q"))
check("...and it sees a column wrapped in a function call",
      any("payer_name" in pr for pr in _projections("SELECT upper(payer_name) AS p FROM m")),
      _projections("SELECT upper(payer_name) AS p FROM m"))
check("...and a scalar subquery is still dropped",
      not any("payer_name" in pr
              for pr in _projections("SELECT (SELECT max(payer_name) FROM m) AS x FROM m")),
      _projections("SELECT (SELECT max(payer_name) FROM m) AS x FROM m"))
for _star in ("SELECT * FROM m", "SELECT DISTINCT * FROM m", "SELECT m.* FROM m"):
    check(f"...and {_star!r} counts as a star projection",
          any(_star_projection(pr) for pr in _projections(_star)), _projections(_star))
check("...and arithmetic is not mistaken for one",
      not any(_star_projection(pr) for pr in _projections("SELECT v / t * 100 AS pct FROM m")),
      _projections("SELECT v / t * 100 AS pct FROM m"))
check("the Income twin has a card for every base tile",
      all(p.privacy_name(n) in CARDS for n in INCOME_CARD_NAMES
          if n not in EXEMPT),
      [n for n in INCOME_CARD_NAMES
       if n not in EXEMPT and p.privacy_name(n) not in CARDS])

# The dashboards and their pickers.
check("the Income dashboard and its twin are laid out",
      "Income" in DEFS and "Income (privacy)" in DEFS)
_income_pickers = [q["slug"] for q in params_of("Income")]
# One past control and one future control: the Time range sets every
# received figure, the Horizon every expected one.
check("the Income dashboard carries the currency, the time range and the horizon, then its "
      "selection and the projection's assumptions",
      _income_pickers == ["currency", "time_range", "horizon", "source", "account", "type",
                          "tax_wrapper", "position", "rates", "maturing", "shift"],
      _income_pickers)
# The type picker binds to the DETAILED label: the income taxonomy has
# one vendored primary, and a primary-level dropdown would offer four
# values.
#
# A picker's dropdown is the values its value_field takes ON THE MODEL,
# so the binding has to name a column the model's SELECT actually
# projects. A substring test over the parameter dict would pass on any
# plausible-looking name — including one the model does not have, which
# leaves the dropdown silently empty — so the model's aliases are parsed
# and the binding checked against them.


def _model_columns(model):
    """Every column name model `model`'s native SELECT exposes: the
    trailing identifier of each projected expression, which for an
    aliased one is the alias."""
    head = _strip_parens(MODELS[model][0])
    head = head[head.index("SELECT") + len("SELECT"):]
    for kw in ("\n  FROM", "\nFROM", " FROM "):
        if kw in head:
            head = head[:head.index(kw)]
            break
    cols = []
    for part in head.split(","):
        toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", part)
        if toks:
            cols.append(toks[-1])
    return cols


for _model, _slug, _dash_name in (("report_income", "type", "Income"),
                                  ("report_spending", "category", "Spending")):
    _picker = [q for q in params_of(_dash_name)
               if q["slug"] == _slug][0]
    _field = _picker["values_source_config"]["value_field"][1]
    check(f"the {_dash_name} {_slug} picker binds to a column {_model} projects",
          _field in _model_columns(_model),
          (_field, _model_columns(_model)))

check("the Income type picker binds to the detailed label",
      [q for q in params_of("Income")
       if q["slug"] == "type"][0]["values_source_config"]["value_field"][1]
      == "income_detailed")

# Provisioning matches cards by name, and the models share the
# collection's name map, so a card named like a model would overwrite
# it. A card defined twice stops at its definition (Family.card).
_clashes = sorted(set(CARD_DEFS) & set(MODELS))
check("no card name is shared with a model", not _clashes, _clashes)

# No twin card may carry an account field filter. A native card's
# template tags render as widgets wherever it is opened, so a tag is a
# dropdown of its column's values — and the account labels are what the
# twin exists not to show. The picker mapping being filtered out at the
# dashboard is not enough: the card carries the tag either way.
# The population is the privacy dashboards' OWN TILE LISTS, not every
# card whose name ends in " (privacy)". The two differ: a
# PRIVACY-EXEMPT card keeps its base name and is placed on the twin
# unchanged (dashboard_defs maps a tile through privacy_name only when
# the name is not exempt), so a suffix-selected population would not
# contain it, and a native exempt card carrying an `account` field
# filter would reach a twin unseen.
_privacy_tiles = {}
for _dname, (_desc, _pickers, _sib, _tiles, *_) in DEFS.items():
    if not _dname.endswith(p.PRIVACY_SUFFIX):
        continue
    for _c, *_ in _tiles:
        _privacy_tiles.setdefault(_c, set()).add(_dname)
_with_account = sorted(
    f"{c} (on {', '.join(sorted(_privacy_tiles[c]))})"
    for c in _privacy_tiles if c in CARDS
    and "account" in ((CARDS[c][2].get("native") or {}).get("template-tags") or {}))
check("no card on a privacy dashboard declares an account template tag",
      not _with_account, _with_account)
# ...and the population really does include the exempt cards, or the
# check above is back to reading only the suffixed ones.
check("the privacy tile population includes the exempt cards",
      any(c in EXEMPT for c in _privacy_tiles),
      sorted(_privacy_tiles))

section("the merchant ranking reads the picked currency")
_merch = sql_of(CARDS["Top 50 merchants"][2])
check("it ranks fifty merchants by net spend in the picked currency, as the payer ranking does",
      "{{currency}}" in _merch and _merch.startswith("SELECT merchant_name,\n       sum(") and " AS net_spend\n" in _merch
      and _merch.endswith("GROUP BY 1\n ORDER BY 2 DESC, 1\n LIMIT 50")
      and "currency" in CARDS["Top 50 merchants"][2]["native"]["template-tags"], _merch)

section("every spending tile reads one currency")
# The serving view carries each reporting currency as a column: every
# money tile names its currency through the {{currency}} variable the
# picker substitutes (and which defaults to the configured currency), so
# a tile opened on its own reads one currency too. A share of rows is
# the same in every currency.
for _c, *_ in DEFS["Spending"][3]:
    _sql = sql_of(CARDS[_c][2])
    check(f"'{_c}' names its currency through the variable, or is a share of rows",
          "{{currency}}" in _sql or _sql.startswith("SELECT count(*) FILTER"), _sql[:160])

# ---- the Cash Flow dashboard ------------------------------------------

section("the Cash Flow dashboard")

CASHFLOW_CARD_NAMES = ["Operating in", "Operating out", "Net cash flow", "Savings rate",
                       "Yield share", "Cash flow",
                       "Cash flow statement by month",
                       "Inflows by class by month", "Outflows by class by month",
                       "Investing by month", "Financing and vehicles by month",
                       "Largest flows"]
check("every Cash Flow tile is defined",
      all(n in CARDS for n in CASHFLOW_CARD_NAMES),
      [n for n in CASHFLOW_CARD_NAMES if n not in CARDS])

_cf_sql = {n: sql_of(CARDS[n][2]) for n in CASHFLOW_CARD_NAMES if n in CARDS}
check("every Cash Flow tile is native over web_cashflow",
      all("web_cashflow" in q for q in _cf_sql.values()),
      [n for n, q in _cf_sql.items() if "web_cashflow" not in q])
check("...and names its currency through the variable",
      all("{{currency}}" in q for q in _cf_sql.values()),
      [n for n, q in _cf_sql.items() if "{{currency}}" not in q])
# The Investing grain is a VARIABLE, not a field filter: it changes how
# the investing section is GROUPED, and a field filter can only narrow a
# population. The tiles that draw investing must read it.
for _n in ("Cash flow", "Investing by month"):
    check(f"'{_n}' honors the Investing picker",
          "{{investing}}" in _cf_sql.get(_n, ""), _cf_sql.get(_n, "")[:200])

# The diagram is what the dashboard is for, and a Sankey visualization
# reads three named columns.
_sankey_viz = CARD_DEFS["Cash flow"].viz
check("the diagram is wired as a Sankey over source/target/value",
      _sankey_viz.get("sankey.source") == "source"
      and _sankey_viz.get("sankey.target") == "target"
      and _sankey_viz.get("sankey.value") == "value", _sankey_viz)
check("...and it computes the hub where the pickers apply",
      "hub AS" in _cf_sql["Cash flow"] and "Household" in _cf_sql["Cash flow"])
# Metabase lays a node out at the depth its INCOMING edge puts it at, so
# a class with no leaves would sit on the middle level as a dead end
# beside the classes that have them, and read as though it were one.
_twin_sankey_viz = CARD_DEFS[p.privacy_name("Cash flow")].viz
for _n, _viz in (("Cash flow", _sankey_viz),
                 ("Cash flow (privacy)", _twin_sankey_viz)):
    check(f"'{_n}' draws every ending on the last level",
          _viz.get("sankey.node_align") == "justify", _viz)

# No account picker, and no tile that groups by one. The household
# boundary is what separates the household's cash flow from its
# vehicles', and a picker that moved accounts in and out of the pool
# would turn every crossing it split into an unexplained disappearance.
_cf_pickers = [q["slug"] for q in params_of("Cash Flow")]
check("the Cash Flow dashboard carries its five pickers, the projection's four and no account one",
      _cf_pickers == ["currency", "investing", "time_range", "source", "section",
                      "horizon", "rates", "maturing", "shift"],
      _cf_pickers)
check("the Cash Flow twin carries the same nine",
      [q["slug"] for q in params_of("Cash Flow (privacy)")]
      == _cf_pickers)
_cf_picker = [q for q in params_of("Cash Flow")
              if q["slug"] == "section"][0]
check("the Section picker binds to a column report_cashflow projects",
      _cf_picker["values_source_config"]["value_field"][1] in _model_columns("report_cashflow"),
      _model_columns("report_cashflow"))
check("the Cash Flow dashboard and its twin are laid out",
      "Cash Flow" in DEFS and "Cash Flow (privacy)" in DEFS)
check("the Cash Flow twin has a card for every base tile",
      all(p.privacy_name(n) in CARDS for n in CASHFLOW_CARD_NAMES),
      [n for n in CASHFLOW_CARD_NAMES if p.privacy_name(n) not in CARDS])

# THE TWIN PROJECTS NO LABEL AT ANY GRAIN. The diagram's nodes are
# vocabulary — no node is ever a merchant, a payer, an account or an
# instrument — so the twin needs normalization rather than redaction;
# the one card that DID name an account and a counterparty drops both
# columns and ranks instead. This is the assertion that keeps it true.
_cf_twin_sql = {p.privacy_name(n): sql_of(CARDS[p.privacy_name(n)][2])
                for n in CASHFLOW_CARD_NAMES if p.privacy_name(n) in CARDS}
for _col in ("account_label", "display_name", "account_external_id", "name"):
    _leaking = [n for n, q in _cf_twin_sql.items()
                if _blind_star(q) or any(re.search(rf"\b{_col}\b", pr)
                                         for pr in _output_projections(q))]
    check(f"no Cash Flow twin card projects {_col}", not _leaking, _leaking)
check("the twin's largest-flows card ranks instead of naming",
      "row_number() OVER" in _cf_twin_sql["Largest flows (privacy)"],
      _cf_twin_sql["Largest flows (privacy)"][:200])
# Every twin figure is a share of the hub or of the peak month, and the
# hub moves with the Investing picker exactly as the diagram does.
check("the twin's scalars divide by the hub",
      all("hub" in _cf_twin_sql[p.privacy_name(n)]
          for n in ("Operating in", "Operating out", "Net cash flow")),
      [n for n in ("Operating in", "Operating out", "Net cash flow")
       if "hub" not in _cf_twin_sql[p.privacy_name(n)]])

# The rate tiles' arithmetic, pinned. web_cashflow's values are already
# SIGNED — an outflow is negative — so operating cash flow is the plain
# sum over the two halves. Multiplying the outflow half by -1 and summing
# computes income PLUS spending, which is the inverse of what the card's
# own description promises and of what the summary macro returns, and no
# shape test would catch it.
for _n in ("Savings rate", "Savings rate (privacy)"):
    _q = _cf_sql.get(_n) or _cf_twin_sql.get(_n, "")
    check(f"'{_n}' sums the two operating halves signed",
          "THEN 1 ELSE -1 END" not in _q, _q[:240])
    check("...and divides by what came in",
          "section = 'operating_in'" in _q and "nullif" in _q, _q[:240])
# The twin's scalars must read the same way round as the base tiles they
# stand in for: gold stores an outflow negative and the base
# "Operating out" prints a positive magnitude, so its share has to be
# one too.
check("'Operating out (privacy)' reports a positive magnitude, as its base tile does",
      all(f"-value_{c}" in _cf_twin_sql["Operating out (privacy)"] for c in _CCY_LOWER),
      _cf_twin_sql["Operating out (privacy)"][:240])
check("'Operating in (privacy)' does not negate",
      not any(f"-value_{c}" in _cf_twin_sql["Operating in (privacy)"] for c in _CCY_LOWER),
      _cf_twin_sql["Operating in (privacy)"][:240])
# One hub. It is the sum of the positive nets AT THE LEVEL DRAWN, so a
# class-level sum is a different number from the diagram's whenever a
# leaf nets against its class — and a reader comparing a scalar against
# the diagram beside it would find they did not agree.
for _n in ("Operating in (privacy)", "Operating out (privacy)",
           "Net cash flow (privacy)", "Largest flows (privacy)",
           "Cash flow (privacy)"):
    check(f"'{_n}' divides by the diagram's own hub",
          "atoms AS" in _cf_twin_sql[_n] and "hub AS" in _cf_twin_sql[_n],
          _cf_twin_sql[_n][:200])

# A Sankey cannot render an edge whose two ends are the same node, and
# several classes ARE their own leaf — the backlog, and every vehicle
# class. The card keeps them out of the leaf stage and attaches them to
# the hub directly.
#
# The rule is asserted as the rule, not as a list of section and class
# names, which would have to be kept in step with the taxonomy by hand.
# Financing takes a leaf stage, since a mortgage installment splits into
# interest and amortization.
for _n, _q in (("Cash flow", _cf_sql["Cash flow"]),
               ("Cash flow (privacy)", _cf_twin_sql["Cash flow (privacy)"])):
    check(f"'{_n}' keeps a class that is its own leaf out of the leaf stage",
          "AND class <> grp" in _q, _q[:400])
    check("...and attaches such a class to the hub instead",
          "NOT EXISTS" in _q, _q[:400])
    check("...and gives financing a leaf stage, mortgage having two",
          "'operating_in', 'operating_out', 'financing'" in _q, _q[:400])

# A picker whose values are known must OFFER them. Metabase derives the
# widget from `values_query_type`, and a parameter that declares a value
# source but not that key renders as a free-text box: the reader has to
# know how the currencies are spelled and that the investing
# grains are `whole`/`class`, and a typo silently filters everything away.
_LISTED = {"Currency", "Investing"}
_seen_listed = 0
for _dash, _def in DEFS.items():
    for _param in params_of(_dash):
        if _param.get("name") in _LISTED:
            _seen_listed += 1
            check(f"'{_dash}' offers its {_param['name']} values as a list",
                  _param.get("values_query_type") == "list", _param)
check("...and that check read every dashboard that has one",
      _seen_listed >= 8, _seen_listed)

# The Section picker is not a picker the design asked for, so its scope
# is pinned rather than left to whichever card was written last. It
# reaches the by-month charts and the line list; the headline figures
# and the diagram decline it, on the base and on the twin alike. A card
# that does not declare the {{section}} tag cannot be bound to the
# picker, so the tag IS the scope.
_CF_TAKES_SECTION = {"Cash flow statement by month", "Inflows by class by month",
                     "Outflows by class by month", "Investing by month",
                     "Financing and vehicles by month", "Largest flows"}
for _n in CASHFLOW_CARD_NAMES:
    for _name, _q in ((_n, _cf_sql.get(_n, "")),
                      (p.privacy_name(_n), _cf_twin_sql.get(p.privacy_name(_n), ""))):
        if not _q:
            continue
        _want = _n in _CF_TAKES_SECTION
        check(f"'{_name}' {'takes' if _want else 'declines'} the Section picker",
              ("{{section}}" in _q) == _want, _q[:240])

# A predicate keyed on a DISPLAY LABEL turns its tile to zero the day
# the label is reworded, with every shape test above still passing. The
# serving view carries the id beside every label for exactly this
# reason, so no card may filter on one of the four label columns.
for _name, _q in list(_cf_sql.items()) + list(_cf_twin_sql.items()):
    _bad = [c for c in ("class_label", "class_node", "group_label", "group_node")
            if f"{c} =" in _q or f"{c} IN" in _q]
    check(f"'{_name}' keys its predicates on ids, not labels", not _bad, _bad)

section("the Gains dashboard")

_gains_tiles = [t[0] for t in DEFS["Gains"][3]]
check("every Gains tile is placed once", len(set(_gains_tiles)) == len(_gains_tiles))
_gn_sql = {n: sql_of(CARDS[n][2]) for n in _gains_tiles if n in CARDS}
check("every Gains tile is native over web_gains",
      all("FROM web_gains" in q for q in _gn_sql.values()),
      [n for n, q in _gn_sql.items() if "FROM web_gains" not in q])
# The view carries a row set per currency, so a tile that skipped the
# row filter would sum every currency at once.
check("...and every read of it is held to the picked currency",
      all(q.count("FROM web_gains") == q.count("AND currency = {{currency}}")
          for q in _gn_sql.values()),
      [n for n, q in _gn_sql.items()
       if q.count("FROM web_gains") != q.count("AND currency = {{currency}}")])
check("...and to the picked reading of a missing cost basis",
      all(q.count("FROM web_gains") == q.count("AND missing_basis = {{missing_basis}}")
          for q in _gn_sql.values()),
      [n for n, q in _gn_sql.items()
       if q.count("FROM web_gains") != q.count("AND missing_basis = {{missing_basis}}")])
check("every Gains tile takes the six pickers, the asset class among them",
      all(picks(n, "Gains").keys() ==
          {pickers.GAINS_CURRENCY_PARAM_ID, pickers.TIME_PARAM_ID, pickers.SOURCE_PARAM_ID,
           pickers.GAINS_TAX_WRAPPER_PARAM_ID, pickers.GAINS_ASSET_CLASS_PARAM_ID, pickers.GAINS_MISSING_PARAM_ID}
          for n in _gains_tiles)
      and all("[[AND {{asset_class}}]]" in _gn_sql[n] for n in _gains_tiles),
      {n: list(picks(n, "Gains")) for n in _gains_tiles})
# The '(all sources)' line is the whole the Source picker narrows away
# from, so its arm of the union carries every filter but that one.
_over_time = _gn_sql["Unrealized gain over time"]
_arms = _over_time.split("UNION ALL")
check("the over-time chart's whole-portfolio line ignores the Source picker",
      len(_arms) == 2 and "{{source}}" in _arms[0]
      and "{{source}}" not in _arms[1] and "{{tax_wrapper}}" in _arms[1],
      _over_time)
check("the winners and losers tables show ten rows each",
      all(_gn_sql[n].rstrip().endswith("LIMIT 10")
          for n in _gains_tiles if n.startswith(("Largest", "Best", "Worst"))))

check("the Gains dashboard has no privacy twin",
      "Gains" in DEFS and DEFS["Gains"][2] is None
      and "Gains" + p.PRIVACY_SUFFIX not in DEFS)
check("...and no card has a privacy variant but the two the Wealth Overview's twin shows",
      {n for n in _gains_tiles if p.privacy_name(n) in CARDS} == {"Realized gain", "Unrealized gain"})
_gn_pickers = [q["slug"] for q in params_of("Gains")]
check("the Gains dashboard carries six pickers",
      _gn_pickers == ["currency", "time_range", "source", "tax_wrapper", "asset_class", "missing_basis"],
      _gn_pickers)
# The Asset class picker lists the classes the gains rows carry, so it
# offers `unknown` where a snapshot holds a position nothing classes;
# the asset class history the other dashboards list may never hold it.
_gn_class = [q for q in params_of("Gains") if q["slug"] == "asset_class"][0]
check("...the Asset class picker's values those of the gains rows, `unknown` among them",
      _gn_class["values_source_config"]["card_id"] == MID["report_gains_classes"]
      and _gn_class["values_source_config"]["value_field"][1] == "asset_class"
      and MODELS["report_gains_classes"][0] == "SELECT DISTINCT asset_class FROM web_gains"
      and "COALESCE(g.asset_class, 'unknown') AS asset_class" in _latest_definition("web_gains")
      and all(q["values_source_config"]["card_id"] == MID["report_asset_classes_history"]
              for d in ("Wealth Overview", "Exposure")
              for q in params_of(d) if q["slug"] == "asset_class"),
      _gn_class["values_source_config"])
_gn_missing = [q for q in params_of("Gains") if q["slug"] == "missing_basis"]
check("...Missing cost basis is required, defaulting to ignore, and offers both readings",
      _gn_missing and _gn_missing[0]["required"] and _gn_missing[0]["default"] == ["ignore"]
      and _gn_missing[0]["values_source_config"]["values"] == ["ignore", "zero"], _gn_missing)
_gbody = [d for d in layouts if d.get("name") == "Gains"]
check("the Gains dashboard was laid out", len(_gbody) == 1)
if _gbody:
    _gdc = _gbody[0]["dashcards"]
    check("...with no switch link, and its tiles from the top row",
          all(dc["card_id"] is not None for dc in _gdc)
          and min(dc["row"] for dc in _gdc) == 0, [dc["row"] for dc in _gdc])
    check("...and every picker on every tile",
          all({m["parameter_id"] for m in dc["parameter_mappings"]} ==
              {x["id"] for x in _gbody[0]["parameters"]} for dc in _gdc))

section("every dashboard's grid")

# A heading spans the grid's width on its row, so it counts as a tile.
_lay = layout.layout((layout.Row(3, (("A", 8), ("B", 16, "B2"))), layout.Heading("h"),
                  layout.Twin((layout.Row(2, (("C", 24),)),), (layout.Row(4, (("D", 12),)),)),
                  layout.Row(8, (layout.Stack(6, ("E", "F")), ("G", 18)))))
_lay_twin = layout.layout((layout.Twin((layout.Row(2, (("C", 24),)),), (layout.Row(4, (("D", 12),)),)),
                         layout.Row(1, (("H", 24),))), twin=True)
check("a layout's rows stack and its tiles sit side by side, a stack sharing its row's height",
      _lay == ([("A", 0, 0, 8, 3, "A"), ("B", 0, 8, 16, 3, "B2"), ("C", 4, 0, 24, 2, "C"),
                ("E", 6, 0, 6, 4, "E"), ("F", 10, 0, 6, 4, "F"), ("G", 6, 6, 18, 8, "G")],
               [(3, "h", "heading")]), _lay)
# A new dashboard is one declaration: a twin is a blurb, and each picker
# a slug the picker table holds. One naming a picker no row holds for
# it, a family's currency say, or dropping a picker it lacks from its
# twin, stops at its definition, not at the send.
_new = layout.Dashboard("New", "d.", "twin d.", ("time_range", "source"), (), (layout.Row(3, (("Net worth", 24),)),))
dashboards_index.check_dashboards([_new])
_errors = []
for _bad in (_new._replace(pickers=("currency", "time_range")), _new._replace(twin_drops=("account",))):
    try:
        dashboards_index.check_dashboards([_bad])
        _errors.append(None)
    except ValueError as e:
        _errors.append(str(e))
check("a dashboard naming a picker the table lacks, or dropping one it lacks, is an error at its definition",
      _errors == ["provision: dashboard 'New' names picker 'currency', which PICKERS has no row for",
                  "provision: dashboard 'New' drops 'account' from its twin, a picker it does not carry"],
      _errors)
_saved_dashboards = dashboards_index.DASHBOARDS_BY_NAME
dashboards_index.DASHBOARDS_BY_NAME = {**_saved_dashboards, "New": _new}
try:
    _new_params = [x["slug"] for x in p.dashboard_parameters("New")]
finally:
    dashboards_index.DASHBOARDS_BY_NAME = _saved_dashboards
check("...and one that passes gets the pickers it names, no other dashboard's",
      _new_params == ["time_range", "source"], _new_params)
check("...and a twin lays out its own rows in place of its base's",
      _lay_twin == ([("D", 0, 0, 12, 4, "D"), ("H", 4, 0, 24, 1, "H")], []), _lay_twin)
# A twin tile shows the card it names, by that card's exemption, never
# its base card's: an exempt base naming a money card shows the money
# card's variant, a money base naming an exempt card the card itself.
_exempt = {n: type("C", (), {"exempt": e})() for n, e in (("Days", True), ("Money", False), ("Ratio", True))}
_shown = _new._replace(rows=(layout.Row(3, (("Days", 12, "Money"), ("Money", 12, "Ratio"))),))
_saved_dashboards = dashboards_index.DASHBOARDS
dashboards_index.DASHBOARDS = (_shown,)
try:
    _shown_tiles = [t[0] for t in dashboards_index.dashboard_defs(_exempt)[p.privacy_name("New")].tiles]
finally:
    dashboards_index.DASHBOARDS = _saved_dashboards
check("...and a twin tile shows the card it names, its privacy variant unless that card is exempt",
      _shown_tiles == [p.privacy_name("Money"), "Ratio"], _shown_tiles)
for _d, _def in DEFS.items():
    _spec = _def.tiles + [(_text, _r, 0, 24, 1) for _r, _text, _disp in _def.headings]
    check(f"'{_d}' sits on the 24-column grid without overlaps",
          all(c + w <= 24 for _n, _r, c, w, _h in _spec) and not [
              (a[0], b[0]) for i, a in enumerate(_spec) for b in _spec[i + 1:]
              if a[2] < b[2] + b[3] and b[2] < a[2] + a[3] and a[1] < b[1] + b[4] and b[1] < a[1] + a[4]])

section("the Wealth Overview")

_OV = "Wealth Overview"
_OVT = _OV + p.PRIVACY_SUFFIX
_ov_body = {n: [d for d in layouts if d.get("name") == n][0] for n in (_OV, _OVT)}
_ov_tiles = {n: {dc["card_id"]: dc for dc in b["dashcards"] if dc["card_id"] is not None}
             for n, b in _ov_body.items()}
_ov_params = {n: {x["id"]: x["slug"] for x in b["parameters"]} for n, b in _ov_body.items()}
_by_id = {v: k for k, v in card_ids.items()}

# The figures each picker reaches (the design's table): a borrowed card
# takes the overview's pickers its own tags or home dashboard name, and
# no other.
_ALL = {"currency", "time_range", "source", "tax_wrapper", "asset_class"}
_FLOW = {"currency", "time_range", "source"}
# The three headline figures read the latest snapshot whatever the time
# range.
_LATEST_REACH = _ALL - {"time_range"}
_REACH = {"Net worth": _LATEST_REACH, "Positions value": _LATEST_REACH, "Cash balance": _LATEST_REACH,
          "Net worth — monthly trend": _ALL,
          "Net worth over time": _ALL, "Asset class mix over time": _ALL, "Stalest source (days)": set(),
          "Income received": _FLOW | {"tax_wrapper"}, "Net spend": _FLOW, "Spend — monthly trend": _FLOW,
          "Net cash flow": _FLOW, "Savings rate": _FLOW,
          "Realized gain": _ALL, "Unrealized gain": _ALL,
          "Return year to date (TWR)": {"currency"}, "Return year to date (MWR)": {"currency"},
          "Income yield": {"currency", "source", "tax_wrapper", "asset_class"},
          "Income expected": {"currency", "source", "tax_wrapper"}, "Projected net cash flow": {"currency"}}
_reach = {_by_id[cid]: {_ov_params[_OV][m["parameter_id"]] for m in dc["parameter_mappings"]}
          for cid, dc in _ov_tiles[_OV].items()}
check("each Wealth Overview figure answers the pickers its card has, and no other",
      _reach == _REACH, {c: (_reach.get(c), w) for c, w in _REACH.items() if _reach.get(c) != w})
# On the twin a tile is the privacy card its home twin shows, whose tags
# can differ (the expected income's share follows the Time range there).
_twin_off = []
for _cid, _dc in _ov_tiles[_OVT].items():
    _c = _by_id[_cid]
    _tags = set((CARDS[_c][2].get("native") or {}).get("template-tags") or {})
    _got = {_ov_params[_OVT][m["parameter_id"]] for m in _dc["parameter_mappings"]}
    if sql_of(CARDS[_c][2]) is not None and _got != _tags & (_ALL | {"benchmark"}):
        _twin_off.append((_c, sorted(_got), sorted(_tags & (_ALL | {"benchmark"}))))
check("...and each twin figure the pickers its privacy card has", not _twin_off, _twin_off)
# The twin leaves out the two figures that read 100 by construction, and
# the four left in their rows sit two to a row (a row below the base's
# grid: the switch link takes the first).
_ovt_place = {_by_id[dc["card_id"]]: (dc["row"], dc["col"], dc["size_x"])
              for dc in _ov_body[_OVT]["dashcards"] if dc["card_id"] is not None}
check("the twin carries no received income and no net spend, whose shares read 100",
      not {"Income received (privacy)", "Net spend (privacy)"} & set(_ovt_place)
      and {"Income received", "Net spend"} <= set(_reach), sorted(_ovt_place))
check("...and its other four figures of the time range sit two to a row",
      {c: _ovt_place[c] for c in ("Spend — monthly trend (privacy)", "Net cash flow (privacy)",
                                  "Savings rate (privacy)", "Realized gain (privacy)")}
      == {"Spend — monthly trend (privacy)": (21, 0, 12), "Net cash flow (privacy)": (21, 12, 12),
          "Savings rate (privacy)": (24, 0, 12), "Realized gain (privacy)": (24, 12, 12)}, _ovt_place)
_params_all = {d.get("name"): d["parameters"] for d in layouts}
check("...and both show the asset class mix, the same card, under the title of its kind",
      card_ids["Asset class mix over time"] in _ov_tiles[_OV] and card_ids["Asset class mix over time"] in _ov_tiles[_OVT]
      and all(_ov_tiles[n][card_ids["Asset class mix over time"]]["visualization_settings"].get("card.title")
              == "Asset classes over time" for n in (_OV, _OVT)))
check("...every mapping on both naming a picker the dashboard carries, its card's own id",
      all(m["parameter_id"] in _ov_params[n] and m["card_id"] == cid
          for n in (_OV, _OVT) for cid, dc in _ov_tiles[n].items() for m in dc["parameter_mappings"]))

# A tile's description names what does not reach it; one every picker
# reaches keeps its card's own.
_ov_desc = {_by_id[cid]: dc["visualization_settings"].get("card.description")
            for cid, dc in _ov_tiles[_OV].items()}
check("a figure no picker reaches says so",
      _ov_desc["Stalest source (days)"].endswith(" No picker reaches it."),
      _ov_desc["Stalest source (days)"])
check("the stalest source is one figure, the most days since any fed source's last read",
      sql_of(CARDS["Stalest source (days)"][2]).endswith("\nSELECT max(days_stale) AS max FROM s")
      and not CARDS["Stalest source (days)"][2]["native"]["template-tags"], sql_of(CARDS["Stalest source (days)"][2]))
check("...one the time range misses names that picker",
      _ov_desc["Net worth"] == CARDS["Net worth"][1]
      + " The Time range picker does not reach it."
      and "whatever the Time range" in CARDS["Net worth"][1], _ov_desc["Net worth"])
check("...one several miss names them all",
      _ov_desc["Projected net cash flow"].endswith(
          " The Time range, Source, Tax wrapper and Asset class pickers do not reach it."),
      _ov_desc["Projected net cash flow"])
check("...and one every picker reaches keeps its card's description",
      all(_ov_desc[c] is None for c, w in _REACH.items() if w == _ALL))

# A borrowed or family figure opens its dashboard with the pickers that
# dashboard shares; the twin's open the twins, and none opens money.
_dash_ids = {d.get("name"): int(path.rsplit("/", 1)[1]) for path, d in api_puts_layout}
_params_by_id = {d.get("name"): {x["id"]: x["slug"] for x in d["parameters"]} for d in layouts}
_click_off = []
for _n in (_OV, _OVT):
    for _cid, _dc in _ov_tiles[_n].items():
        _c = _by_id[_cid]
        _home = p.overview_home(CARD_DEFS[_c], _n)
        _cb = _dc["visualization_settings"].get("click_behavior")
        if _home is None:
            if _cb is not None:
                _click_off.append((_n, _c, "opens something"))
            continue
        _target = _params_by_id.get(_home, {})
        _want = {t: s for t, s in _target.items() if s in set(_ov_params[_n].values())}
        if (not _cb or _cb["type"] != "link" or _cb["linkType"] != "dashboard"
                or _cb["targetId"] != _dash_ids[_home]
                or any(m["source"]["type"] == "parameter" and _target[t] != _ov_params[_n][m["source"]["id"]]
                       for t, m in _cb["parameterMapping"].items())
                or {t for t, m in _cb["parameterMapping"].items() if m["source"]["type"] == "parameter"} != set(_want)):
            _click_off.append((_n, _c, _home, _cb))
check("each figure from another dashboard opens it, passing the pickers both carry",
      not _click_off, _click_off)
check("...on the twin, a figure opens its home's twin, and the gains, whose dashboard has none, nothing",
      p.overview_home(CARD_DEFS["Net cash flow (privacy)"], _OVT) == "Cash Flow (privacy)"
      and p.overview_home(CARD_DEFS["Stalest source (days)"], _OVT) == "Data Freshness (privacy)"
      and p.overview_home(CARD_DEFS["Realized gain (privacy)"], _OVT) is None
      and p.overview_home(CARD_DEFS["Net worth (privacy)"], _OVT) is None)
_ytd = _ov_tiles[_OV][card_ids["Return year to date (TWR)"]]["visualization_settings"]["click_behavior"]
check("...a year-to-date return passing its year to the Returns Start year",
      _ytd["parameterMapping"].get(pickers.START_YEAR_PARAM_ID, {}).get("source")
      == {"type": "column", "id": "start_year", "name": "start_year"}, _ytd)
_mix = {n: _ov_tiles[n][card_ids["Asset class mix over time"]]["visualization_settings"]["click_behavior"]
        for n in (_OV, _OVT)}
check("...the asset class mix passing the day clicked to Allocation's As of day, on the overview and its twin",
      all(m["parameterMapping"].get(pickers.ASOF_PARAM_ID, {}).get("source")
          == {"type": "column", "id": "as_of_day", "name": "as_of_day"} for m in _mix.values()), _mix)
# The overview's tiles built for it alone, each from its home
# dashboard's data: no other dashboard shows them.
_OV_BUILT = {"Asset class mix over time", "Projected net cash flow",
             "Return year to date (TWR)", "Return year to date (MWR)"}
_ov_cards = {t[0] for t in DEFS[_OV][3]}
check("...every borrowed figure's home holds its card, and the ones built for the overview sit nowhere else",
      all((c in {t[0] for t in DEFS[h][3]}) != (c in _OV_BUILT) for c, h in HOMES.items())
      and _OV_BUILT <= set(HOMES) and set(HOMES) <= _ov_cards,
      [c for c, h in HOMES.items() if (c in {t[0] for t in DEFS[h][3]}) == (c in _OV_BUILT)])

# The two headings sit below the switch link's shift, full width.
_heads = {n: sorted((dc["row"], dc["visualization_settings"]["text"]) for dc in b["dashcards"]
                    if dc["card_id"] is None and dc["visualization_settings"]["virtual_card"]["display"] == "heading")
          for n, b in _ov_body.items()}
check("the overview and its twin carry the two row headings",
      _heads[_OV] == _heads[_OVT] == [(r + 1, t) for r, t, _d in DEFS[_OV].headings], _heads)
_exp = [dc["visualization_settings"].get("card.title") for n in (_OV, _OVT) for cid, dc in _ov_tiles[n].items()
        if _by_id[cid].startswith("Income expected")]
check("the expected income tile names its twelve months, on the twin in the privacy form",
      _exp == ["Income expected, 12 months", "Income expected, 12 months (privacy)"], _exp)
check("...and Income keeps the card's own name",
      not any(dc["visualization_settings"].get("card.title")
              for d in layouts if d.get("name") == "Income" for dc in d["dashcards"]))

# The retired tiles' cards are archived, their variants too.
_RETIRED = {c + s for c in ("Cash vs positions over time", "Investment income by month", "Fees & taxes by month",
                            "Asset class split")
            for s in ("", p.PRIVACY_SUFFIX)}
check("the overview's retired cards are archived",
      _RETIRED <= set(p.RETIRED_CARD_NAMES), sorted(_RETIRED - set(p.RETIRED_CARD_NAMES)))

section("stacked charts with a band per series")

# Metabase stacks the band whose rows appear last at the bottom and, by
# default, reverses a stacked chart's legend. So every stacked chart with
# bands, area or bar, ranks its rows smallest first, which puts the
# largest band on the axis, and switches the reversal off, which lists
# the largest first. The Exposure charts over time rank with an
# aggregate of their own (see over_time); the Exposure section checks
# them.
_stacked_bands = {n: sql_of(q) for n, (d, _desc, q) in CARDS.items()
                  if d in ("area", "bar", "combo")
                  and VIZ[n].get("stackable.stack_type") == "stacked"
                  and len(VIZ[n].get("graph.dimensions", [])) == 2}
_STACKED_BARS = {c + s for c in ("Cash flow statement by month", "Investing by month",
                                 "Financing and vehicles by month")
                 for s in ("", p.PRIVACY_SUFFIX)}
check("the population holds the stacked bars as well as the areas",
      _STACKED_BARS <= set(_stacked_bands)
      and {CARDS[n][0] for n in _stacked_bands} == {"area", "bar", "combo"},
      sorted(_STACKED_BARS - set(_stacked_bands)))
check("every stacked chart with bands ranks its rows by band",
      bool(_stacked_bands) and all("series_rank" in q or "AS latest FROM e" in q for q in _stacked_bands.values()),
      [n for n, q in _stacked_bands.items() if "series_rank" not in q and "AS latest FROM e" not in q])
check("...the bars, flows each, by the band's total over the window",
      all(f"sum({VIZ[n]['graph.metrics'][0]})" in _stacked_bands.get(n, "")
          and f"{VIZ[n]['graph.dimensions'][1]} AS series_key," in _stacked_bands.get(n, "") for n in _STACKED_BARS),
      [n for n in sorted(_STACKED_BARS)
       if f"sum({VIZ[n]['graph.metrics'][0]})" not in _stacked_bands.get(n, "")])
# The driver's DuckDB fails on a window partitioned by a constant over
# no rows: a card whose series is a constant (Investing, whole grain)
# meets one when a picker contradicts its own filter.
check("a series rank is an aggregate joined back, never a window",
      all("OVER" not in sqlkit._series_order("SELECT 1 AS m, 'k' AS s, 2 AS v", "m", "s", "v", by)
          for by in ("total", "latest")))
check("...and lists its legend in the bands' own order",
      all(VIZ[n].get("legend.is_reversed") is False for n in _stacked_bands),
      [n for n in _stacked_bands if VIZ[n].get("legend.is_reversed") is not False])
check("...ending in that order and nothing after it",
      all(re.search(r"NULLS FIRST, q\.\w+, (month|as_of_day)\s*$|ORDER BY series_rank, i\s*$", q)
          or "AS latest FROM e" in q for q in _stacked_bands.values()))

section("line charts list their legend top line first")

# A line chart takes its series in the order their rows first appear,
# so a chart with one line per series ranks its rows by the series'
# latest value, largest first, and keeps the legend in that order.
_LINE_RANKED = ("Unrealized gain over time", "Card balances over time",
                "Card balances over time (privacy)", "Cumulative return (TWR)")
check("the ranked line charts order their rows largest series first",
      all("series_rank DESC NULLS LAST" in sql_of(CARDS[n][2]) for n in _LINE_RANKED),
      [n for n in _LINE_RANKED if "series_rank DESC" not in sql_of(CARDS[n][2])])
check("...and keep the legend in that order",
      all(VIZ[n].get("legend.is_reversed") is False for n in _LINE_RANKED))
check("Cumulative return (TWR) draws the benchmark's rows last",
      f"ORDER BY q.source = '{sqlkit.BENCHMARK_SERIES}', series_rank DESC NULLS LAST, q.source, year"
      in sql_of(CARDS["Cumulative return (TWR)"][2]))

section("a twin's name drops an address")

# The example columns_privacy_test.go pins too.
ADDRESS_NAME = "Sample Loan, Invented Way 7b, 12345 Nowhere"


def output_columns(sql):
    """The select lists a query's output can come from: its top-level
    selects, and where one takes every column of what it reads, the
    selects of each query nested one level down."""
    sql = re.sub(r"'[^']*'", "''", sql)
    depth, lists, inner, start, nested = 0, [], [], None, None
    for m in re.finditer(r"[()]|\bSELECT\b|\bFROM\b", sql):
        t = m.group()
        if t == "(":
            depth += 1
            if depth == 1:
                nested = m.end()
        elif t == ")":
            depth -= 1
            if depth == 0:
                inner.append(sql[nested:m.start()])
        elif depth == 0 and t == "SELECT":
            start = m.end()
        elif depth == 0 and t == "FROM" and start is not None:
            lists.append(sql[start:m.start()])
            start = None
    if any(re.search(r"(?:^|,)\s*(?:\w+\.)?\*\s*(?:,|$)|COLUMNS\(", x) for x in lists):
        lists += [x for q in inner if "SELECT" in q for x in output_columns(q)]
    return lists


_twin_natives = {n: sql_of(q) for n, (_d, _desc, q) in CARDS.items()
                 if (n.endswith(p.PRIVACY_SUFFIX) or n in EXEMPT) and sql_of(q)}
_named = {n for n, q in _twin_natives.items() if any(re.search(r"\bname\b", x) for x in output_columns(q))}
check("the cards a twin shows with a name in their output are these",
      _named == {"Top 100 positions (privacy)", "Top securities (privacy)",
                              "Yield against duration (privacy)", "Received and expected by position (privacy)",
                              "Expected payments (privacy)", "Dividend yield against payout (privacy)"},
      sorted(_named))
check("...and each wraps it in twin_name",
      all(sqlkit.ADDRESS_PATTERN in _twin_natives[n] for n in _named),
      [n for n in _named if sqlkit.ADDRESS_PATTERN not in _twin_natives[n]])
check("a base card keeps the name whole",
      not any(sqlkit.ADDRESS_PATTERN in sql_of(q) for n, (_d, _desc, q) in CARDS.items()
              if n not in _twin_natives))
check("-p reads the pattern the twins read",
      sqlkit.ADDRESS_PATTERN in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wealthdb", "cmd",
                                             "wealthdb", "columns.go"), encoding="utf-8").read())

section("the Exposure dashboard")

_ex_spec = DEFS["Exposure"][3]
_ex_tiles = [t[0] for t in _ex_spec]
check("every Exposure tile is placed once", len(set(_ex_tiles)) == len(_ex_tiles))
# The description promises the coverage chart last.
check("...the coverage chart last",
      max((t for t in _ex_spec if t[0] not in dashboards_index.BENCHMARK_CARDS), key=lambda t: t[1])[0]
      == "How the figures are classified")
_ex_sql = {n: sql_of(CARDS[n][2]) for n in _ex_tiles if n in CARDS}
# The tiles over the look-through itself; the debt and securities tiles
# read views of their own (checked below).
_ex_look = {n: q for n, q in _ex_sql.items() if re.search(r"FROM web_exposure\b", q)}
_EX_VIEW = re.compile(r"FROM web_exposure(?:_debt|_issuers|_securities)?\b")
check("every Exposure tile is native over an exposure view",
      all(_EX_VIEW.search(q) for q in _ex_sql.values()),
      [n for n, q in _ex_sql.items() if not _EX_VIEW.search(q)])
# A row set per currency: a read without the row filter would sum them.
check("...and every read of one is held to the picked currency",
      all(len(_EX_VIEW.findall(q)) == q.count("AND currency = {{currency}}")
          for q in _ex_sql.values()))
_ex_pickers = [q["slug"] for q in params_of("Exposure")]
check("the Exposure dashboard carries the currency, the time range, the source, the tax wrapper "
      "and the asset class",
      _ex_pickers == ["currency", "time_range", "source", "tax_wrapper", "asset_class", "benchmark"], _ex_pickers)
# A share of what the pickers select is each card's own, over the rows
# it reads; nothing picked, it is the share of net worth.
check("every Exposure tile reads the source, the tax wrapper and the asset class "
      "and computes its shares",
      all("[[AND {{source}}]]" in q and "[[AND {{tax_wrapper}}]]" in q
          and "[[AND {{asset_class}}]]" in q
          and "OVER (PARTITION BY as_of_day)" in q for q in _ex_look.values()),
      [n for n, q in _ex_look.items() if "{{asset_class}}" not in q])
check("the Exposure dashboard has a privacy twin",
      DEFS["Exposure"][2] == "Exposure" + p.PRIVACY_SUFFIX
      and "Exposure" + p.PRIVACY_SUFFIX in DEFS)
_ex_twin = {n: sql_of(CARDS[n][2]) for n, *_ in DEFS["Exposure" + p.PRIVACY_SUFFIX][3] if n in CARDS}
check("...whose every tile is a privacy card or an exempt one",
      list(_ex_twin) == [n if n in EXEMPT else p.privacy_name(n) for n in _ex_tiles],
      list(_ex_twin))
check("...that never shows a value, only shares of the selection",
      all(not re.search(r"\bAS value\b", q) and "share_pct" in q for q in _ex_twin.values()),
      [n for n, q in _ex_twin.items() if re.search(r"\bAS value\b", q)])
check("...and reads the picked currency too",
      all(len(_EX_VIEW.findall(q)) == q.count("AND currency = {{currency}}") for q in _ex_twin.values()))
check("the base breakdowns show the value beside the share, the other charts over time shares alone",
      all(("sum(value) AS value" in q) == (CARDS[n][0] != "area")
          for n, q in _ex_look.items() if n not in ("Currencies over time", "Largest country deviations")))
# The currencies over time plot money, so they leave the exempt cards for
# a twin of the shares, and their old twin name is no longer retired.
check("...but the currencies over time plot the value alone, their twin the share",
      re.search(r"\bAS value\b", _ex_look["Currencies over time"])
      and "share_pct AS share_pct" not in _ex_look["Currencies over time"]
      and VIZ["Currencies over time"].get("graph.metrics") == ["value"]
      and VIZ[p.privacy_name("Currencies over time")].get("graph.metrics") == ["share_pct"]
      and "Currencies over time" not in EXEMPT
      and p.privacy_name("Currencies over time") not in p.RETIRED_CARD_NAMES)
# A reader wants the shares first: every bar plots a share, with its
# figure on the bar and a percent sign; the base card keeps the value for
# the tooltip, where the privacy card has none to show.
_ex_bars = {n: VIZ[n] for n in _ex_tiles if n in CARDS and CARDS[n][0] in ("bar", "row")}
check("every Exposure bar plots a share, labeled, with the value in its tooltip",
      bool(_ex_bars) and all(
          v.get("graph.metrics") in (["share_pct"], ["class_share_pct"])
          and v.get("graph.show_values") is True
          and tooltip_names(v)[:1] == ["value"]
          and any(c.get("suffix") == "%" for c in v.get("column_settings", {}).values())
          for v in _ex_bars.values()),
      [n for n, v in _ex_bars.items() if tooltip_names(v)[:1] != ["value"]])
check("...and its privacy card plots the share with no value to show",
      all(VIZ[n].get("graph.metrics") in (["share_pct"], ["class_share_pct"])
          and "value" not in tooltip_names(VIZ[n])
          for n in _ex_twin if n in CARDS and CARDS[n][0] in ("bar", "row")))
# A ring takes no second bar, and it cannot draw the negative share a
# loan leaves a class or a currency.
_ex_pies = [n for n in _ex_tiles + list(_ex_twin) if n in CARDS and CARDS[n][0] == "pie"]
check("no Exposure tile is a ring", not _ex_pies, _ex_pies)
# The countries on a world map, keyed by their ISO alpha-2 code as the
# exposure view carries it, beside every region and its countries.
check("the country tile is a world map of the shares",
      CARDS["Exposure by country"][0] == "map"
      and VIZ["Exposure by country"].get("map.region") == "world_countries"
      and VIZ["Exposure by country"].get("map.dimension") == "country"
      and VIZ["Exposure by country"].get("map.metric") == "share_pct")
check("...that leaves out what has no country",
      "WHERE country NOT IN ('(none)', 'unknown')" in _ex_sql["Exposure by country"])
# The charts over time rank their bands smallest first by the share at
# the window's end, as every stacked area does (the section above), with
# an aggregate of their own; the currencies, a long tail, fold the small
# ones.
_ex_areas = {n: q for n, q in _ex_sql.items() if CARDS[n][0] == "area"}
check("every chart over time ranks its bands by the latest share, smallest first",
      bool(_ex_areas) and all("ORDER BY max(" in q and "AS latest FROM e" in q
                              and "DESC" not in q.split("ORDER BY")[-1] for q in _ex_areas.values()))
check("...with the legend reading largest first",
      all(VIZ[n].get("legend.is_reversed") is False for n in _ex_areas))
check("...and only the currencies fold their tail into an other band",
      all(("ELSE 'other'" in q) == (n == "Currencies over time") for n, q in _ex_areas.items()))
# The legal situs reads no fund through: a bar of each situs's share, the
# value in the tooltip, under the country map and the region table, with
# its twin, and named in the dashboard's description.
_situs = "Exposure by legal situs"
_ex_at = {t[0]: t for t in _ex_spec}
check("the legal situs tile is a bar of the shares by situs, the value in its tooltip",
      CARDS[_situs][0] == "bar" and VIZ[_situs].get("graph.dimensions") == ["situs"]
      and VIZ[_situs].get("graph.metrics") == ["share_pct"]
      and tooltip_names(VIZ[_situs]) == ["value"]
      and "GROUP BY ALL" in _ex_sql[_situs] and "SELECT situs AS situs" in _ex_sql[_situs])
check("...placed under the country map and the region table",
      all(_ex_at[_situs][1] >= _ex_at[n][1] + _ex_at[n][4]
          for n in ("Exposure by country", "Exposure by region and country")))
check("...with its privacy twin", p.privacy_name(_situs) in _ex_twin
      and VIZ[p.privacy_name(_situs)].get("graph.metrics") == ["share_pct"])
check("...and its description says no fund is looked through", "No fund is looked through" in CARDS[_situs][1])
check("the Exposure dashboard's description names the legal situs", "legal situs" in DEFS["Exposure"][0])
check("the region and country table carries a row per region and one per country",
      CARDS["Exposure by region and country"][0] == "table"
      and "GROUPING SETS ((region), (region, country, country_name))" in _ex_sql["Exposure by region and country"])

def _output_columns(q):
    """The names of the columns a query's rows carry: the alias, else the
    trailing identifier, of each item of every top-level projection, a
    `cte.*` read through to that CTE's own. A query that picks its columns
    by the Benchmark picker reads as the one it wraps, less its sort key."""
    wrapped = re.match(r"SELECT COLUMNS\(lambda c:.*?\n  FROM \(\n(.*)\n\)\n ORDER BY", q, re.S)
    if wrapped:
        return [c for c in _output_columns(wrapped.group(1)) if c != "sort_rank"]
    ctes, out = _ctes(q), []
    for pr in _projections(q):
        depth, item, items = 0, "", []
        for ch in pr:
            depth += {"(": 1, ")": -1}.get(ch, 0)
            if ch == "," and depth == 0:
                items.append(item)
                item = ""
            else:
                item += ch
        items.append(item)
        for it in items:
            star = _CTE_STAR.fullmatch(it)
            names = re.findall(r"[A-Za-z_]\w*", _strip_parens(it))
            if star and star.group(1) in ctes:
                out += _output_columns(ctes[star.group(1)])
            elif names:
                out.append(names[-1])
    return out


def _tile_layout(name):
    """dashboard `name`'s laid-out tiles, card id -> the picker ids mapped
    onto it, and its PUT body."""
    body = [d for d in layouts if d.get("name") == name][0]
    return {dc["card_id"]: {m["parameter_id"] for m in dc["parameter_mappings"]}
            for dc in body["dashcards"] if dc["card_id"] is not None}, body


def _tiles_off_their_pickers(dash, names):
    """The tiles of dashboard `dash` among `names`, by their base names,
    that are sent a picker `dash` lacks, a picker onto a tag their card
    does not declare, or no picker that one of its tags names. A twin's
    tile is the privacy card, or the base card where that is exempt."""
    _layout, body = _tile_layout(dash)
    params = {q["slug"]: q["id"] for q in params_of(dash)}
    sent = {dc["card_id"]: dc["parameter_mappings"] for dc in body["dashcards"] if dc["card_id"] is not None}
    twin = dash.endswith(p.PRIVACY_SUFFIX)
    off = []
    shown = TWIN_SHOWN.get(dash.removesuffix(p.PRIVACY_SUFFIX), {})
    for n in names:
        card = p.privacy_name(shown.get(n, n)) if twin and n not in EXEMPT else n
        tags = CARDS[card][2]["native"]["template-tags"]
        mapped = {m["parameter_id"]: m["target"][1][1] for m in sent[card_ids[card]]}
        named = {params[p.TAG_SLUGS.get(t, t)] for t in tags if p.TAG_SLUGS.get(t, t) in params}
        if not set(mapped) <= set(params.values()) or not set(mapped.values()) <= set(tags) \
                or set(mapped) != named:
            off.append(card)
    return off


def _picker_targets_resolve(names):
    """The cards among `names` one of whose tiles is sent a picker onto a
    tag the card does not declare, or that declare a tag their SQL never
    reads."""
    off = []
    for n in names:
        q = CARDS[n][2]
        tags = q["native"]["template-tags"]
        mapped = {m["target"][1][1] for d in layouts for dc in d["dashcards"]
                  if dc["card_id"] == card_ids[n] for m in dc["parameter_mappings"]}
        if not mapped <= set(tags) or any("{{" + t + "}}" not in sql_of(q) for t in tags):
            off.append(n)
    return off


# A click passes a column of its card's rows on; Metabase states a card's
# columns only once it has run, so the column is checked against its SQL.
_col_off = {n: col for n, c in CARD_DEFS.items() for col, _to in c.links
            if col not in _output_columns(sql_of(c.query))}
check("each column a click passes is one its card's SQL returns", not _col_off, _col_off)
_unc = {n: CARDS[n][2] for n in ("Uncategorized share", "Uncategorized share (privacy)")}
check("the uncategorized-share card is a share of the window's lines, its twin's the same figure alone, "
      "and no account filter",
      all(sql_of(q).startswith("SELECT count(*) FILTER (WHERE spend_primary_label = '(uncategorized)')")
          and _output_columns(sql_of(q)) == ["share"] and "currency" not in q["native"]["template-tags"]
          for q in _unc.values())
      and "account" in _unc["Uncategorized share"]["native"]["template-tags"]
      and "account" not in _unc["Uncategorized share (privacy)"]["native"]["template-tags"],
      {n: sql_of(q)[:120] for n, q in _unc.items()})


# A privacy card's columns are shares and rates, `_pct`, or labels and
# years that name no account and carry no amount.
_LABELS = {"as_of_day", "holding_currency", "currency", "kind", "symbol", "name", "vehicle", "tag",
           "rating", "grade", "maturity", "coupon", "cycle", "rank", "issuer", "curve", "tenor",
           "month", "series", "date", "type", "basis", "duration"}

section("the Exposure dashboard's debt cards")

_ex_debt = {"Debt by credit rating, share of debt and cash": "credit", "Debt by maturity": "maturity",
            "Debt by coupon kind": "coupon", "Public equity by cycle": "cycle"}
_ex_debt_tiles = list(_ex_debt)
check("the four are on the Exposure dashboard and its twin, above the coverage chart",
      all(n in _ex_tiles and p.privacy_name(n) in _ex_twin for n in _ex_debt_tiles)
      and all(_ex_at[n][1] < _ex_at["How the figures are classified"][1] for n in _ex_debt_tiles))
_ex_debt_sql = {n + s: sql_of(CARDS[n + s][2]) for n in _ex_debt_tiles for s in ("", p.PRIVACY_SUFFIX)}
for _n, _dim in _ex_debt.items():
    for _name in (_n, p.privacy_name(_n)):
        _q = _ex_debt_sql[_name]
        check(f"'{_name}' reads its dimension of web_exposure_debt in the picked currency, (none) left out",
              _q.count("FROM web_exposure_debt") == 1 and "AND currency = {{currency}}" in _q
              and f"AND dimension = '{_dim}'" in _q and "WHERE bucket <> '(none)'" in _q, _q[:300])
        _tags = CARDS[_name][2]["native"]["template-tags"]
        check(f"'{_name}' takes the window, the source and the tax wrapper, but no asset class "
              "and no projection picker",
              {"currency", "time_range", "source", "tax_wrapper"} == set(_tags) - {"benchmark"}, sorted(_tags))
_gold_go = _go_package("gold")
# The dimensions are the ones gold's materializer writes (its
# debtDimension constants): one respelt there would leave its card with
# no rows.
_debt_dims = set(re.findall(r'[Dd]ebtDimension\w+\s*=\s*"(\w+)"', _gold_go))
check("the debt cards' dimensions are the ones gold materializes",
      set(_ex_debt.values()) == _debt_dims, sorted(_debt_dims))
_holding_prefix = re.search(r'const HoldingKeyPrefix = "([^"]+)"', _gold_go)

section("the Exposure dashboard's securities card")

# The largest securities sit full width above the coverage chart, on the
# base and the twin. They read the slices the pickers narrow, at the
# latest instant in the window, in the picked currency; the twin shows
# shares alone and hides a key and a name that are a holding's own.
_ex_by_name = {t[0]: t for t in _ex_spec}
_sec = "Top securities"
check("the securities card sits full width just above the coverage chart",
      _ex_by_name[_sec][3] == 24 and _ex_by_name[_sec][1] + _ex_by_name[_sec][4]
      == _ex_by_name["How the figures are classified"][1] and p.privacy_name(_sec) in _ex_twin)
for _name in (_sec, p.privacy_name(_sec)):
    _q = sql_of(CARDS[_name][2])
    check(f"'{_name}' sums each security's slices of the selection at the window's end",
          "FROM web_exposure_securities" in _q and "AND currency = {{currency}}" in _q
          and "e AS (SELECT * FROM w WHERE as_of_day = (SELECT max(as_of_day) FROM w))" in _q
          and "GROUP BY security" in _q and "len(list_distinct(flatten(list(funds)))) AS funds" in _q
          and "LIMIT 100" in _q
          and set(CARDS[_name][2]["native"]["template-tags"])
          == {"currency", "time_range", "source", "tax_wrapper", "asset_class", "benchmark"}, _q)
_sec_cols = {n: [c["name"] for c in VIZ[n]["table.columns"]] for n in (_sec, p.privacy_name(_sec))}
# The share and the benchmark's columns sit by the name, so a full-width
# tile shows them without a scroll.
check("the base card gives the value, the share and the benchmark's by the name, then the view's columns",
      _sec_cols[_sec] == ["security", "name", "value", "share_pct", "benchmark_pct", "difference_pct",
                          "ticker", "asset_class", "sector", "country", "market_cap", "size",
                          "direct_value", "via_funds_value", "funds"], _sec_cols[_sec])
check("...and its twin shares in place of the values",
      _sec_cols[p.privacy_name(_sec)] == ["security", "name", "share_pct", "benchmark_pct", "difference_pct",
                                          "ticker", "asset_class", "sector", "country", "market_cap", "size",
                                          "direct_pct", "via_funds_pct", "funds"]
      and f"LIKE '%{sqlkit.HOLDING_KEY_PREFIX}%'" in sql_of(CARDS[p.privacy_name(_sec)][2]), _sec_cols)


def _aggregates(body):
    """The items of a SELECT list, each without its alias, in lower case
    with its whitespace collapsed."""
    depth, item, items = 0, "", []
    for ch in body + ",":
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            items.append(re.sub(r"\s+as\s+\w+$", "", " ".join(item.lower().split())))
            item = ""
        else:
            item += ch
    return items


# A Go test sums each security's slices as the card does, to prove they
# add up to report_exposure_securities. Its copy reads the table and
# names the sums its own way, so the two must agree on the aggregates and
# the grouping alone: a change to the card's left out of the Go copy
# would leave that test proving a sum the card no longer takes.
_go_sec = re.search(r"const exposureSecuritiesCardSQL = `(.*?)`", open(os.path.join(
    _REPO, "wealthdb", "internal", "gold", "exposure_materialize_test.go"), encoding="utf-8").read(), re.S)
_go_g = _go_sec and re.search(r"WITH g AS \(\s*SELECT (.*?)\s+FROM report_exposure_security_slices\b"
                              r"[^)]*?GROUP BY security\)", _go_sec.group(1), re.S)
_card_g = re.search(r"\ng AS \(\n  SELECT (.*?)\n    FROM e\n   GROUP BY security\)", sql_of(CARDS[_sec][2]), re.S)
check("the Go test sums a security's slices with the card's aggregates",
      _go_g and _card_g and _aggregates(_go_g.group(1)) == _aggregates(_card_g.group(1)),
      "the shapes moved; this check went vacuous" if not (_go_g and _card_g)
      else (_aggregates(_go_g.group(1)), _aggregates(_card_g.group(1))))

section("the Allocation dashboard's day")

# Every Allocation card, on the base and the twin, reads the last day of
# the history on or before the As of day: the picker binds the calendar
# view (web_history_calendar), whose history day the card reads.
_al_cards = [n for n, *_ in DEFS["Allocation"][3]] + [n for n, *_ in DEFS["Allocation" + p.PRIVACY_SUFFIX][3]]
_history_day = ("(SELECT max(history_day) FROM web_history_calendar WHERE TRUE\n"
                "     [[AND {{as_of_day}}]])")
for _name in _al_cards:
    _q = sql_of(CARDS[_name][2])
    _tag = CARDS[_name][2]["native"]["template-tags"]["as_of_day"]
    _reads = "AND as_of_day = " + _history_day if "issuers" not in _name else "SELECT " + _history_day + " AS day"
    check(f"'{_name}' reads the last history day on or before the As of day",
          _reads in _q and _q.count("{{as_of_day}}") == _q.count("FROM web_history_calendar")
          and _tag["dimension"] == ("field", "web_history_calendar", "as_of_day"), _q)

section("the Allocation dashboard's issuers card")

# It sits below the top positions, full width, on the base and the twin,
# and no longer on Exposure. It reads the latest instant on or before the
# as-of day, which reaches it through the daily history.
_al_spec = {t[0]: t for t in DEFS["Allocation"][3]}
_al_twin = {t[0] for t in DEFS["Allocation" + p.PRIVACY_SUFFIX][3]}
check("the issuers card sits below the top positions on Allocation and its twin, full width",
      "Top 100 issuers" in _al_spec and p.privacy_name("Top 100 issuers") in _al_twin
      and _al_spec["Top 100 issuers"][1] == _al_spec["Top 100 positions"][1] + _al_spec["Top 100 positions"][4]
      and _al_spec["Top 100 issuers"][3] == 24)
check("...and is gone from Exposure and its twin",
      "Top 100 issuers" not in _ex_tiles and p.privacy_name("Top 100 issuers") not in _ex_twin)
_iss_sql = {n: sql_of(CARDS[n][2]) for n in ("Top 100 issuers", p.privacy_name("Top 100 issuers"))}
for _name, _q in _iss_sql.items():
    check(f"'{_name}' lists the top hundred issuers at the latest instant on or before the as-of day",
          "FROM web_exposure_issuers" in _q and "currency = {{currency}}" in _q
          and "FROM web_history_calendar" in _q and "[[AND {{as_of_day}}]]" in _q
          and "as_of_day <= (SELECT day FROM d)" in _q
          and "WHERE issuer <> '(none)'" in _q and "LIMIT 100" in _q
          and "lei" not in _output_columns(_q)
          and set(CARDS[_name][2]["native"]["template-tags"]) == {"currency", "as_of_day", "benchmark"}, _q[-300:])
check("the issuers twin hides an issuer named by a holding's own key, gold's, and shows no value",
      _holding_prefix is not None and sqlkit.HOLDING_KEY_PREFIX == _holding_prefix.group(1)
      and f"LIKE '{sqlkit.HOLDING_KEY_PREFIX}%'" in _iss_sql[p.privacy_name("Top 100 issuers")]
      and "value" not in _output_columns(_iss_sql[p.privacy_name("Top 100 issuers")]),
      _holding_prefix and _holding_prefix.group(1))
_credit = "Debt by credit rating, share of debt and cash"
check("the credit bars carry the grade and the unknown share in the tooltip",
      tooltip_names(VIZ[_credit]) == ["value", "grade", "unknown_pct"]
      and tooltip_names(VIZ[p.privacy_name(_credit)]) == ["grade", "unknown_pct"])
# Metabase matches a tooltip column by its key, ["name","<column>"]; a
# plain name matches nothing, and the tooltip then shows nothing more.
_tt = {n: tooltip_names(v) for n, v in VIZ.items() if v.get("graph.tooltip_columns")}
check("every tooltip column is a Metabase column key the card's query returns",
      bool(_tt) and all(c is not None and c in _output_columns(sql_of(CARDS[n][2])) for n, cs in _tt.items() for c in cs),
      {n: cs for n, cs in _tt.items() if any(c is None or c not in _output_columns(sql_of(CARDS[n][2])) for c in cs)})
_scatters = {n: tooltip_names(VIZ[n]) for n in VIZ if CARDS.get(n, ("",))[0] == "scatter"
             and n.removesuffix(p.PRIVACY_SUFFIX) in ("Yield against duration", "Dividend yield against payout",
                                                      "Unrealized gain vs. percent")}
check("a scatter's tooltip names the holding and where it is held; a twin names no account",
      len(_scatters) == 5 and all({"symbol", "name"} <= set(cs)
                                  and bool({"source", "held_in"} & set(cs) if n.endswith(p.PRIVACY_SUFFIX)
                                           else {"account", "held_in"} & set(cs))
                                  and not (n.endswith(p.PRIVACY_SUFFIX) and "account" in cs)
                                  for n, cs in _scatters.items()), _scatters)
# Each bucket is a share of its class, every bucket but (none), as the
# CLI's class_share is: the bars sum to 100.
for _n in _ex_debt:
    for _name in (_n, p.privacy_name(_n)):
        _q = _ex_debt_sql[_name]
        check(f"'{_name}' plots each bucket's share of every bucket but (none)",
              VIZ[_name]["graph.metrics"] == ["class_share_pct"]
              and "c AS (SELECT sum(value) AS total FROM e WHERE bucket <> '(none)')" in _q
              and "exposure_class_share(sum(value), any_value(c.total)) AS class_share_pct" in _q
              and "share_pct AS share_pct" not in _q and "OVER" not in _q.split("UNION ALL BY NAME")[0], _q[-500:])
        check(f"...its label held to two decimals, a bucket under {exposure.SMALLEST_BAR_PCT}% left out of the bars",
              VIZ[_name]["column_settings"]['["name","class_share_pct"]'] == {"suffix": "%", "decimals": 2}
              and ("HAVING coalesce(abs(exposure_class_share(sum(value), any_value(c.total)))"
                   f" >= {exposure.SMALLEST_BAR_PCT}, TRUE)") in _q)
# Each description starts by saying what its card counts, which
# Metabase shows behind the info icon. The maturity card's title names
# the debt alone, so its description names the cash it counts too.
check("each debt card's description says what it counts",
      all(CARDS[n][1].startswith("Counts ") for n in _ex_debt)
      and all("debt and cash" in CARDS[n][1] for n in (_credit, "Debt by maturity")))
check("...and the names they replace are retired",
      all(n + s in p.RETIRED_CARD_NAMES and n + s not in CARDS
          for n in ("Exposure by credit rating", "Exposure by maturity", "Exposure by coupon")
          for s in ("", p.PRIVACY_SUFFIX)))
check("every picker these tiles map lands on a tag they declare and read",
      not _picker_targets_resolve(list(_ex_debt_sql)), _picker_targets_resolve(list(_ex_debt_sql)))
# The bars follow the views' own bucket orders (the CLI's) and the
# credit view's grades: gold's exposure_bucket_order and
# exposure_credit_grade, which web_exposure_debt carries. A card names no
# bucket of its own.
_canonical_go = _go_package("canonical")
_debt_view = _view_body("web_exposure_debt")
# Both macros spell canonical's rating buckets, best first, as literals.
_ratings = _go_list(_canonical_go, "ratingBuckets", "RatingBucket")
_quoted = [f"'{r}'" for r in _ratings or []]
check("the credit order starts with canonical's rating buckets, best first, and the grades split them",
      bool(_quoted)
      and f"WHEN 'credit' THEN [{', '.join(_quoted)}, " in _latest_definition("exposure_bucket_order")
      and (f"WHEN p_bucket IN ({', '.join(_quoted[:4])}) THEN 'IG' "
           f"WHEN p_bucket IN ({', '.join(_quoted[4:])}) THEN 'HY'") in _latest_definition("exposure_credit_grade"),
      _ratings)
check("each card's buckets are in the exposure views' order, each rating with its grade",
      "exposure_bucket_order(dimension, bucket) AS bucket_order" in _debt_view
      and "exposure_credit_grade(bucket) AS grade" in _debt_view
      and all(("ORDER BY bucket_order" in q) != ("exposure_bucket_order('" in q) for q in _ex_debt_sql.values())
      and not any(re.search(r"'(?:AAA|BBB|under 1y|fixed|cyclical)'", q) for q in _ex_debt_sql.values()),
      _debt_view)
check("their descriptions say they cover the last twelve months",
      all("last twelve months" in CARDS[n][1] for n in _ex_debt_sql))

section("the Yield dashboard")

_yield_go = _go_package("yield")

_y_spec = DEFS["Yield"][3]
_y_tiles = [t[0] for t in _y_spec]
_Y_TILES = ["Income yield", "Projected income", "Implied yield", "Realized yield", "Yield by currency",
            "Income sensitivity to rates", "Cash against its benchmark", "Yield against duration",
            "DV01 along the curve", "Dividend yield against payout", "What the yields rest on",
            "Yields over time", "Duration over time"]
check("the Yield dashboard lays out its thirteen tiles once each",
      _y_tiles == _Y_TILES and all(n in CARDS for n in _y_tiles), _y_tiles)
check("...and has a privacy twin of the same layout",
      DEFS["Yield"][2] == "Yield (privacy)"
      and [t[0] for t in DEFS["Yield (privacy)"][3]] ==
      [n if n in EXEMPT else p.privacy_name(n) for n in _y_tiles])
_y_pickers = [q["slug"] for q in params_of("Yield")]
check("the Yield dashboard carries Exposure's five pickers and the projection's four",
      _y_pickers == ["currency", "time_range", "source", "tax_wrapper", "asset_class", "benchmark",
                     "rates", "maturing", "shift", "horizon"]
      and [q["slug"] for q in params_of("Yield (privacy)")] == _y_pickers,
      _y_pickers)
_y_params = {q["slug"]: q for q in params_of("Yield")}
check("...the projection's pickers required, defaulting to the CLI's assumptions",
      all(_y_params[k]["required"] for k in ("rates", "maturing", "shift", "horizon"))
      and _y_params["rates"]["default"] == ["constant"] and _y_params["maturing"]["default"] == ["cash"]
      and _y_params["shift"]["default"] == [0] and _y_params["shift"]["type"] == "number/="
      and _y_params["horizon"]["default"] == ["12"]
      and _y_params["horizon"]["values_source_config"]["values"] == ["12", "24", "36"]
      and _y_params["maturing"]["values_source_config"]["values"] == ["cash", "idle", "roll"],
      _y_params)
_y_all = [n for t in _y_tiles for n in {t, p.privacy_name(t)} if n in CARDS]
_y_sql = {n: sql_of(CARDS[n][2]) for n in _y_all}
# The Asset class picker binds web_yield and web_yield_curve. Its model
# lists the classes of both, so it offers `unknown` where nothing
# classes a holding; the asset class history may never hold it.
_y_class_views = {t["dimension"][1]
                  for n in _y_all for name, t in CARDS[n][2]["native"]["template-tags"].items()
                  if name == "asset_class"}
check("the Yield Asset class picker's values those of the yield views it binds, `unknown` among them",
      _y_params["asset_class"]["values_source_config"]["card_id"] == MID["report_yield_classes"]
      and _y_params["asset_class"]["values_source_config"]["value_field"][1] == "asset_class"
      and _y_class_views == {"web_yield", "web_yield_curve"}
      and MODELS["report_yield_classes"][0]
      == "SELECT asset_class FROM web_yield\nUNION\nSELECT asset_class FROM web_yield_curve"
      and all("COALESCE(p.asset_class, 'unknown') AS asset_class" in _latest_definition(v)
              for v in _y_class_views)
      and {q["values_source_config"]["card_id"] for q in params_of("Yield (privacy)")
           if q["slug"] == "asset_class"} == {MID["report_yield_classes"]},
      (_y_params["asset_class"]["values_source_config"], _y_class_views))
check("every Yield tile and twin is native over the yield views",
      all("FROM web_yield" in q for q in _y_sql.values()),
      [n for n, q in _y_sql.items() if not q])
# A row set per currency and instant: a read without the row filter would
# sum every currency.
_y_reads = {n: len(re.findall(r"FROM web_yield(?:_curve)?\b", q)) for n, q in _y_sql.items()}
check("...and every read of web_yield or web_yield_curve is held to the picked currency",
      all(_y_reads[n] == q.count("currency = {{currency}}") for n, q in _y_sql.items()),
      {n: (_y_reads[n], q.count("currency = {{currency}}")) for n, q in _y_sql.items()})
check("every picker a Yield tile maps lands on a tag it declares and reads",
      not _picker_targets_resolve(_y_all), _picker_targets_resolve(_y_all))
# The cards with an expected figure read today's projection whatever
# the window, so the Time range does not reach them, and the four
# assumptions do: a floating rate floors at zero, so the path and the
# shift move the sensitivity too.
_proj = {"Income yield": {"rates", "maturing", "shift", "horizon"},
         "Projected income": {"rates", "maturing", "shift", "horizon"},
         "Income sensitivity to rates": {"rates", "maturing", "shift", "horizon"}}
for _n in _y_all:
    _tags = set(CARDS[_n][2]["native"]["template-tags"])
    _want = _proj.get(_n.removesuffix(p.PRIVACY_SUFFIX))
    if _want:
        check(f"'{_n}' reads today's parts under {sorted(_want)}, whatever the window",
              "FROM web_yield_parts" in _y_sql[_n] and "AND today" in _y_sql[_n]
              and "time_range" not in _tags and _tags & {"rates", "maturing", "shift", "horizon"} == _want,
              sorted(_tags))
    else:
        check(f"'{_n}' reads the window's last day and takes no projection picker",
              "time_range" in _tags and not _tags & {"rates", "maturing", "shift", "horizon"}, sorted(_tags))
# The formulas are gold's macros, which the engine's tests hold to the
# Go functions (wealthdb/internal/gold/web_macros_test.go).
check("a part's income, a rate and an earning value are gold's macros",
      sqlkit.part_income().startswith("yield_part_income(") and sqlkit.part_income().endswith("{{rates}}, {{shift}})")
      and sqlkit.part_income("{{shift}} + 100").endswith("{{rates}}, {{shift}} + 100)")
      and "rt.path = {{rates}}" in sqlkit.PARTS_FROM and yields._rate("x") == "yield_rate(x, value, weighs)"
      and sqlkit.EARNING_VALUE == "yield_earning_value(value, weighs)"
      and all(_latest_definition(m) for m in ("yield_part_income", "yield_rate", "yield_earning_value")),
      sqlkit.part_income())
check("the cash card lists the worst paid first, the debit balances last",
      "ORDER BY value < 0, gap_pct NULLS FIRST" in _y_sql["Cash against its benchmark"])
# A kind respelt in the engine would empty a tile with no error. The view
# says which kinds are cash and which move with rates.
_kinds = set(re.findall(r'Kind\w+\s+Kind = "(\w+)"', _yield_go))
check("the cash, duration and dividend cards select the yield report's kinds",
      "stock" in _kinds and "WHERE is_cash)" in _y_sql["Cash against its benchmark"]
      and "WHERE rate_sensitive\n" in _y_sql["Yield against duration"]
      and "WHERE kind = 'stock'" in _y_sql["Dividend yield against payout"]
      and {"is_cash", "rate_sensitive"} <= set(re.findall(r"AS (\w+)", _view_body("web_yield"))), sorted(_kinds))
check("the DV01 twin is a share of the day's net worth per basis point",
      "nw AS (SELECT sum(value) AS nw FROM w" in _y_sql["DV01 along the curve (privacy)"]
      and VIZ["DV01 along the curve (privacy)"]["graph.metrics"] == ["dv01_pct"])
# A group of bars per curve currency, a bar per tenor: every currency
# carries every tenor, rows tenor by tenor, the most rate risk first.
check("the DV01 cards group by curve currency, a bar per tenor, in curve order and by risk",
      all(VIZ[n]["graph.dimensions"] == ["curve", "tenor"] and "CROSS JOIN t" in _y_sql[n]
          and "ORDER BY t.tenor_order, k.risk DESC" in _y_sql[n] and "held_in" not in _y_sql[n]
          and not VIZ[n].get("stackable.stack_type")
          for n in ("DV01 along the curve", "DV01 along the curve (privacy)")))
check("the yields and the duration are two charts, the benchmark's line on the left axis",
      "graph.metrics" not in VIZ["Yields over time"] and "graph.metrics" not in VIZ["Duration over time"]
      and VIZ["Yields over time"]["series_settings"]["benchmark_yield_pct"]["axis"] == "left"
      and VIZ["Duration over time"]["series_settings"]["benchmark_duration"]["axis"] == "left")
check("the column reader reads a card's columns, through a CTE's star",
      _output_columns(_y_sql["Cash against its benchmark (privacy)"]) ==
      ["rank", "kind", "currency", "rate_pct", "benchmark_pct", "gap_pct", "share_pct"]
      and _output_columns("WITH q AS (SELECT a, b AS c_pct FROM t)\nSELECT q.* FROM q") == ["a", "c_pct"],
      _output_columns(_y_sql["Cash against its benchmark (privacy)"]))
_y_exempt = [n for n in _y_tiles if n in EXEMPT]
_y_priv = [p.privacy_name(n) for n in _y_tiles if n not in EXEMPT] + _y_exempt
_LABELS = {*_LABELS, "benchmark_duration", "source", "held_in"}
_y_money = {n: [c for c in _output_columns(_y_sql[n]) if not c.endswith("_pct") and c not in _LABELS]
            for n in _y_priv}
check("no Yield privacy or exempt card carries an amount: shares, rates, years and labels alone",
      bool(_y_exempt) and not any(_y_money.values()), {n: c for n, c in _y_money.items() if c})
# The twin's tiles too: a mapping onto a picker the twin lacks is a
# target with no filter behind it.
for _d in ("Yield", "Yield (privacy)"):
    check(f"every {_d} tile answers the pickers its card maps, and only those on the dashboard",
          not _tiles_off_their_pickers(_d, _y_tiles), _tiles_off_their_pickers(_d, _y_tiles))
_horizons = {k: int(v) for k, v in re.findall(r"(Default|Max)HorizonMonths\s*=\s*(\d+)",
                                              _canonical_go + _go_package("config"))}
check("the Yield and the projection's pickers are the engine's rate paths, maturing rules and horizons",
      _go_list(_yield_go, "Paths", "Path") == list(sqlkit.RATE_PATHS)
      and _go_list(_yield_go, "Rules", "Rule") == list(sqlkit.MATURING_RULES)
      and int(p.HORIZONS[0]) == _horizons.get("Default") and int(p.HORIZONS[-1]) == _horizons.get("Max"),
      (sqlkit.RATE_PATHS, sqlkit.MATURING_RULES, p.HORIZONS, _horizons))

section("the Income dashboard's cards of the holdings' income")

_in_spec = DEFS["Income"][3]
# The small tiles first, the charts after, the tables last, each with its
# width.
_IN_ORDER = [[("Income in the window", 4), ("Income received", 4), ("Income expected", 4),
              ("Net income", 4), ("Monthly average income", 4), ("Uncategorized income share", 4)],
             [("Income — monthly trend", 8), ("Withholding", 8), ("Income after withholding", 8)],
             [("Received and expected by month", 24)],
             [("Holdings' interest received", 6), ("Holdings' dividends received", 6), ("Holdings' interest expected", 6),
              ("Holdings' dividends expected", 6)],
             [("Income by type", 12), ("Top 50 payers", 12)],
             [("Received and expected by account", 24)],
             [("Received and expected by position", 24)],
             [("Expected payments", 24)],
             [("Largest receipts", 24)]]
_in_at = {t[0]: t for t in _in_spec}
# A row of text sits between two rows of tiles: the chart's subtitle.
_in_text = {r for r, _t, _d in DEFS["Income"].headings}


def _next_row(name):
    end = _in_at[name][1] + _in_at[name][4]
    return end + (end in _in_text)


check("the Income tiles read small tiles first, then the charts, then the tables",
      [(t[0], t[3]) for t in _in_spec] == [x for row in _IN_ORDER for x in row]
      and all(len({_in_at[n][1] for n, _w in row}) == 1 for row in _IN_ORDER)
      and all(_next_row(_IN_ORDER[k - 1][0][0]) == _in_at[_IN_ORDER[k][0][0]][1]
              for k in range(1, len(_IN_ORDER))),
      [(t[0], t[1], t[3]) for t in _in_spec])
check("...the chart by month under a subtitle naming its run-rate bands",
      DEFS["Income"].headings == [(_in_at["Received and expected by month"][1] - 1,
                                          DEFS["Income"].headings[0][1], "text")]
      and "run-rate" in DEFS["Income"].headings[0][1], DEFS["Income"].headings)


def _twin(n):
    """The card the Income twin shows in place of base card `n`."""
    return p.privacy_name(TWIN_SHOWN["Income"].get(n, n))


check("...and the twin mirrors the order",
      [(t[0], t[1], t[2], t[3], t[4]) for t in DEFS["Income (privacy)"][3]]
      == [(n if n in EXEMPT else _twin(n), r, c, w, h) for n, r, c, w, h in _in_spec])
_IN_PROJECTED = [t[0] for t in _in_spec if t[0] not in INCOME_CARD_NAMES]
_YIELD_TWIN = _twin("Income in the window")
check("...each card of received and expected income with a privacy twin, the income in the window's "
      "the holdings' yield",
      len(_IN_PROJECTED) == 14 and all(_twin(n) in CARDS for n in _IN_PROJECTED)
      and _YIELD_TWIN == "Holdings' income yield (privacy)"
      and "Income in the window (privacy)" not in CARDS, _IN_PROJECTED)
# The income lines' cards by month and by account would repeat the
# received and expected ones, so none is defined, and their names are
# retired.
_SUPERSEDED = ["Income by month", "Income by account"]
check("the income lines' cards by month and by account are not defined, and their names are retired",
      all(n + s not in CARDS and n + s in p.RETIRED_CARD_NAMES
          for n in _SUPERSEDED for s in ("", p.PRIVACY_SUFFIX))
      and not [t for d in DEFS.values() for t in d[3] if t[0].removesuffix(p.PRIVACY_SUFFIX) in _SUPERSEDED])
_in_all = [x for n in _IN_PROJECTED for x in (n, _twin(n))]
_in_sql = {n: sql_of(CARDS[n][2]) for n in _in_all}
# What was received depends on no assumption, so those tiles read the
# income received alone and take no projection picker; what is expected
# reads the parts alone, but on the twin, whose share is of both.
_RECEIVED_ONLY = {n + s for n in ("Income received", "Holdings' interest received", "Holdings' dividends received")
                  for s in ("", p.PRIVACY_SUFFIX)}
_EXPECTED_ONLY = {"Income expected", "Holdings' interest expected", "Holdings' dividends expected",
                  "Expected payments", "Expected payments (privacy)"}
# The withholding and the income after it set the tax booked on any line
# against every line received, not the holdings' income received.
_EVERY_LINE = {n + s for n in ("Withholding", "Income after withholding") for s in ("", p.PRIVACY_SUFFIX)}
# The cards of the holdings alone: the calendar of their payments and
# the twin's yield on their value.
_HOLDINGS_ONLY = {"Expected payments", "Expected payments (privacy)", _YIELD_TWIN}
# The income received holds a row set per currency, a part its rate to
# each: the one is held to the picked currency, the other picks its rate.
# Each arm is a gold macro of income_window, in the picked currency.
_ARM = {"received": "income_received({{currency}})", "other": "income_other({{currency}})",
        "expected": "income_expected(" + sqlkit.PROJECTION_ARGS + ")",
        "run_rate": "income_run_rate({{currency}}, CAST({{horizon}} AS INTEGER))"}
check("every card reads the income received where it shows a received figure, every other line and "
      "the run-rate beside the holdings', and today's parts where it shows an expected one, each in "
      "the picked currency",
      all((_ARM["received"] in q) == (n not in _EXPECTED_ONLY | _EVERY_LINE)
          and (_ARM["other"] in q) == (n not in _EXPECTED_ONLY | _EVERY_LINE and n != _YIELD_TWIN)
          and ("FROM web_income\n   WHERE TRUE" in q) == (n in _EVERY_LINE)
          and (_ARM["run_rate"] in q) == (n not in _RECEIVED_ONLY | _HOLDINGS_ONLY)
          and (_ARM["expected"] in q) == (n not in _RECEIVED_ONLY)
          and "FROM web_yield_parts p\n" not in q and "FROM web_cashflow_plan" not in q
          for n, q in _in_sql.items()),
      [n for n, q in _in_sql.items() if (_ARM["expected"] in q) == (n in _RECEIVED_ONLY)
       or (_ARM["received"] in q) == (n in _EXPECTED_ONLY | _EVERY_LINE)])
_KEPT_DAYS = "day IN (SELECT day FROM web_income_days [[WHERE {{time_range}}]])"
_PICKED_DAYS = "[[AND (status = 'expected' OR day IN (SELECT day FROM web_income_days WHERE {{time_range}}))]]"
check("...the received rows those of the days the Time range selects, the parts those of the horizon",
      all((_KEPT_DAYS in q or _PICKED_DAYS in q) == (n not in _EXPECTED_ONLY) for n, q in _in_sql.items()),
      [n for n, q in _in_sql.items() if (_KEPT_DAYS in q or _PICKED_DAYS in q) == (n in _EXPECTED_ONLY)])
_arm_defs = {x: _latest_definition(f"income_{x}") for x in ("expected", "received", "other", "run_rate")}
check("...each arm gold's: the received to today, the parts to the horizon, every other line by its class, "
      "the run-rate less what this month received",
      "AND day <= income_today()" in _arm_defs["received"] and "WHERE currency = p_ccy" in _arm_defs["received"]
      and "WHERE p.rule = p_maturing\n           AND p.month <= p_horizon" in _arm_defs["expected"]
      and "WHERE income_class IS NOT NULL" in _arm_defs["other"]
      and "GREATEST(0, value - coalesce(mg.got, 0))" in _arm_defs["run_rate"]
      and all(f"SELECT * FROM income_{x}(" in _latest_definition("income_window") for x in _arm_defs),
      _arm_defs)
_tr = [CARDS[n][2]["native"]["template-tags"].get("time_range") for n in _in_all if n not in _EXPECTED_ONLY]
check("...through a Time range field filter on the days the income received covers",
      bool(_tr) and all(t and t["dimension"] == ("field", "web_income_days", "day")
                        and t["widget-type"] == "date/all-options" for t in _tr))
check("every picker a card maps lands on a tag it declares and reads",
      not _picker_targets_resolve(_in_all), _picker_targets_resolve(_in_all))
# One picker reaches one tag of a card, and a card reads two views, so
# the source and account filters are bound to the views their dropdowns
# list and keep each view's rows through them.
_src = [CARDS[n][2]["native"]["template-tags"].get("source") for n in _in_all]
_acc = [CARDS[n][2]["native"]["template-tags"].get("account") for n in _IN_PROJECTED]
check("the Source and Account pickers reach every card through the views they list",
      all(t and t["dimension"] == ("field", "web_sources_latest", "silver_source_id") for t in _src)
      and all(t and t["dimension"] == ("field", "web_income", "account_label") for t in _acc)
      and all(re.search(r"\[\[AND (p\.)?silver_source_id IN \(SELECT silver_source_id FROM web_sources_latest "
                        r"WHERE \{\{source\}\}\)\]\]", q) for q in _in_sql.values()))
for _n in _in_all:
    _tags = set(CARDS[_n][2]["native"]["template-tags"]) - {"currency", "source", "account", "position",
                                                             "tax_wrapper", "type"}
    if _n in _RECEIVED_ONLY:
        _want = {"time_range"}
    elif _n in _EXPECTED_ONLY:
        _want = {"horizon", "rates", "maturing", "shift"}
    else:
        _want = {"time_range", "horizon", "rates", "maturing", "shift"}
    check(f"'{_n}' takes the Time range where it shows a received figure, the Horizon and the "
          "assumptions where it shows an expected one",
          _tags == _want, sorted(_tags))
# A twin ends by saying its figures are shares.
check("an Income twin's description ends in the privacy note",
      all(CARDS[n][1].endswith(sqlkit.PRIVACY_DESC) for n in _in_all if n.endswith(p.PRIVACY_SUFFIX)),
      [n for n in _in_all if n.endswith(p.PRIVACY_SUFFIX) and not CARDS[n][1].endswith(sqlkit.PRIVACY_DESC)])
check("...where no shift is the Shift variable's default",
      sqlkit.PROJECTION_TAGS["shift"]["default"] == "0", sqlkit.PROJECTION_TAGS["shift"])
check("only the calendar takes the Position picker, and it is optional",
      [n for n in _in_all if "position" in CARDS[n][2]["native"]["template-tags"]]
      == ["Expected payments", "Expected payments (privacy)"]
      and income.POSITION_TAG["required"] is False)
_in_params = [q["slug"] for q in params_of("Income (privacy)")]
check("the Income twin carries the same pickers, but the account",
      _in_params == ["currency", "time_range", "horizon", "source", "type", "tax_wrapper", "position",
                     "rates", "maturing", "shift"], _in_params)
check("no card declares a window variable: on Income the Time range and the Horizon set every figure",
      not [n for n in CARDS if "window" in ((CARDS[n][2].get("native") or {}).get("template-tags") or {})])
# A day received counts its share of its month, and the horizon its
# months and the rest of the current one.
check("the monthly average divides by the months the received days and the horizon cover",
      "SELECT (SELECT coalesce(sum(1 / day(last_day(day))), 0) FROM web_income_days [[WHERE {{time_range}}]])"
      " AS received" in _in_sql["Monthly average income"]
      and "CAST({{horizon}} AS INTEGER) + coalesce(((day(last_day(income_today())) - day(income_today()))"
      in _in_sql["Monthly average income"]
      and "/ (SELECT received + expected FROM mo)" in _in_sql["Monthly average income"])
# The withholding of the income received is the tax a source booked, of
# the income expected the table's model; with neither a tile reads 0.
for _n in ("Withholding", "Income after withholding"):
    for _name in (_n, p.privacy_name(_n)):
        check(f"'{_name}' reads the tax a source withheld over the Time range and the table's over the "
              "Horizon, 0 where neither withholds",
              "FROM web_income_withheld" in _in_sql[_name] and _KEPT_DAYS in _in_sql[_name]
              and "coalesce((SELECT withheld FROM tx), 0) + coalesce(sum(withheld), 0)" in _in_sql[_name]
              and "amount * fx * withholding_pct / 100 AS withheld" in _arm_defs["expected"])
check("...set against every income line received and the income expected, of any type",
      all("FROM web_income\n   WHERE TRUE\n     [[AND CAST(occurred_at AS DATE) IN"
          " (SELECT day FROM web_income_days WHERE {{time_range}})]]" in _in_sql[n]
          and "FROM web_yield_received" not in _in_sql[n] and "{{type}}" not in _in_sql[n]
          and "type" not in CARDS[n][2]["native"]["template-tags"]
          and CARDS[n][1].count("A tax line has no Type.") == 1 for n in _EVERY_LINE),
      {n: _in_sql[n] for n in _EVERY_LINE})
_in_priv = [n for n in _in_all if n.endswith(p.PRIVACY_SUFFIX)]
_in_money = {n: [c for c in _output_columns(_in_sql[n]) if not c.endswith("_pct") and c not in _LABELS]
             for n in _in_priv}
check("no projected privacy card carries an amount: shares, yields and labels alone",
      not any(_in_money.values()), {n: c for n, c in _in_money.items() if c})
check("the twin's income is a yield on the value it is earned on",
      "FROM web_yield\n" in _in_sql[_YIELD_TWIN]
      and "* 12 / (SELECT received + expected FROM mo)" in _in_sql[_YIELD_TWIN])
_month_viz = VIZ["Received and expected by month"]
check("the by-month chart stacks a series per type and status, and per class of the other lines, "
      "the expected one lighter",
      _month_viz["graph.dimensions"] == ["month", "series"]
      and set(_month_viz["series_settings"]) == {f"{t} ({s})" for t in income.INCOME_TYPE_COLORS
                                                for s in ("received", "expected")}
      | {f"{b} ({s})" for b in income.INCOME_CLASS_COLORS for s in ("received", "expected, run-rate")}
      and all(_month_viz["series_settings"][f"{b} (expected, run-rate)"]["color"]
              == income._tint(v) for b, v in income.INCOME_CLASS_COLORS.items())
      and all(_month_viz["series_settings"][f"{t} (expected)"]["color"] == income._tint(c) != c
              and _month_viz["series_settings"][f"{t} (received)"]["color"] == c
              for t, c in income.INCOME_TYPE_COLORS.items()))
check("...whose types are the projection's", set(income.INCOME_TYPE_COLORS) == set(
    re.findall(r'Type\w+\s+IncomeType = "(\w+)"', _yield_go)), sorted(income.INCOME_TYPE_COLORS))
check("...and the headline figures' interest and dividends are among them",
      {*income.INTEREST_TYPES, *income.DIVIDEND_TYPES} <= set(income.INCOME_TYPE_COLORS))
check("a lighter shade is the color mixed toward white", income._tint("#000000", 0.5) == "#808080")
_in_layout, _in_body = _tile_layout("Income")
_pos_dc = [dc for dc in _in_body["dashcards"] if dc["card_id"] == card_ids["Received and expected by position"]][0]
_clicks = _pos_dc["visualization_settings"].get("column_settings", {})
check("a click on a position's symbol or name sets the Position picker the calendar reads",
      set(_clicks) == {'["name","symbol"]', '["name","name"]'}
      and all(c["click_behavior"]["type"] == "crossfilter"
              and c["click_behavior"]["parameterMapping"][pickers.POSITION_PARAM_ID]["target"]
              == {"type": "parameter", "id": pickers.POSITION_PARAM_ID} for c in _clicks.values())
      and pickers.POSITION_PARAM_ID in {q["id"] for q in _in_body["parameters"]}, _clicks)
check("...and no other tile carries settings of its own but the pickers that miss it",
      all(set(dc["visualization_settings"]) <= {"card.description"} for dc in _in_body["dashcards"]
          if dc["card_id"] not in (None, card_ids["Received and expected by position"])))
# The twin's name column shows the name the twin renders, `(unnamed)`
# for a holding's own key, so the twin's calendar matches that name too.
_tw_body = _tile_layout("Income (privacy)")[1]
_tw_pos = [dc for dc in _tw_body["dashcards"]
           if dc["card_id"] == card_ids["Received and expected by position (privacy)"]][0]
check("...and on the twin the same, its calendar matching the name the twin shows",
      set(_tw_pos["visualization_settings"].get("column_settings", {})) == set(_clicks)
      and f"position_key, {income.TWIN_POSITION_NAME})]]" in _in_sql["Expected payments (privacy)"]
      and income.TWIN_POSITION_NAME not in _in_sql["Expected payments"], _tw_pos["visualization_settings"])
check("...as each card's description says",
      all("click" in CARDS[n][1].lower()
          for n in ("Received and expected by position", "Expected payments",
                    "Received and expected by position (privacy)", "Expected payments (privacy)")))
for _d in ("Income", "Income (privacy)"):
    check(f"every projected tile of {_d} answers the pickers its card maps, and only those on the dashboard",
          not _tiles_off_their_pickers(_d, _IN_PROJECTED), _tiles_off_their_pickers(_d, _IN_PROJECTED))
# The twin shows the key of a cash balance and of an account's income,
# which the engine builds from these prefixes.
_key_go = _gold_go + _yield_go
check("the keys the positions twin shows are the ones the engine builds",
      all(f'"{k}" +' in _key_go for k in income.SHOWN_KEY_PREFIXES), income.SHOWN_KEY_PREFIXES)

section("the Income pickers reach every card")

# Every Income card, the income lines' and the holdings', takes the Tax
# wrapper; every one but the withholding and the income after it the
# Type, on the base and the twin.
_in_cards = sorted({c for c, *_r in DEFS["Income"][3]})
_in_off = {}
for _n in [x for n in _in_cards for x in (n, n if n in EXEMPT else _twin(n))]:
    _tg = set(CARDS[_n][2]["native"]["template-tags"])
    _reg = set(picks(_n, "Income" + (p.PRIVACY_SUFFIX if _n.endswith(p.PRIVACY_SUFFIX) else "")))
    _typed = _n not in _EVERY_LINE
    if not ("tax_wrapper" in _tg and pickers.INCOME_TAX_WRAPPER_PARAM_ID in _reg
            and ("type" in _tg) == _typed and (pickers.INCOME_TYPE_PARAM_ID in _reg) == _typed):
        _in_off[_n] = sorted(_tg)
check("every Income card carries the Tax wrapper tag, and every one but the withholding's two the Type",
      len(_in_cards) == 20 and not _in_off, _in_off)
_in_tw = {n: CARDS[n][2]["native"]["template-tags"]["tax_wrapper"]["dimension"] for n in _in_all}
check("...the holdings' cards binding it, as the Source, to the view of every account's",
      set(_in_tw.values()) == {("field", "web_sources_latest", "tax_wrapper")}, _in_tw)
check("...and the tax booked reaching it through its account",
      all("(silver_source_id, account_external_id) IN (SELECT silver_source_id, account_external_id FROM accounts"
          " WHERE account_wrapper(tax_wrapper) IN (SELECT tax_wrapper FROM web_sources_latest"
          " WHERE {{tax_wrapper}}))" in _in_sql[n]
          for n in _EVERY_LINE))
# The Type picker lists the lines' labels. A holdings' card keeps a row
# whose type a picked label's line can be (web_income.projected_types),
# and a run-rate's row whose operating-in class it has
# (web_income.income_class), a projected type none. Gold's macros state
# both maps, and the engine's tests hold them to the vocabulary and to
# the projection's typing (wealthdb/internal/gold/web_macros_test.go).
check("the holdings' and the run-rate's cards map a picked label through web_income's columns",
      any("ELSE type IN (SELECT unnest(projected_types) FROM web_income WHERE {{type}})" in q for q in _in_sql.values())
      and any("WHEN 'run_rate' THEN type IN (SELECT income_class FROM web_income WHERE {{type}})" in q
              for q in _in_sql.values())
      and not any("income_detailed" in q for q in _in_sql.values()),
      [n for n, q in _in_sql.items() if "income_detailed" in q])
_view_inc = _view_body("web_income")
check("...the columns gold's macros over the line's detailed type",
      "income_line_class(i.income_detailed) AS income_class" in _view_inc
      and "income_projected_types(i.income_detailed) AS projected_types" in _view_inc, _view_inc)
# Each class and each type the macros give has its band and its color.
_classes = set(re.findall(r"(?:THEN|ELSE) '([^']+)'", _latest_definition("income_line_class")))
_types = set(re.findall(r"'(\w+)'", "".join(re.findall(r"\[([^\]]*)\]",
                                                        _latest_definition("income_projected_types")))))
check("...each class with its band and color, each projected type with its color",
      _classes == set(re.findall(r"WHEN '([^']+)' THEN", _latest_definition("income_class_band")))
      and set(re.findall(r"THEN '([^']+)'", _latest_definition("income_class_band"))) == set(income.INCOME_CLASS_COLORS)
      and _types == set(income.INCOME_TYPE_COLORS), (_classes, _types))

section("every tile names the pickers that miss it")

# A tile's description ends in the sentence naming the filter bar's
# pickers its mappings leave out, on every dashboard, and a tile every
# one reaches keeps its card's own.
_bar_names = {d.get("name"): {x["id"]: x["name"] for x in d["parameters"]
                              if x["id"] not in pickers.INLINE_PICKERS} for d in layouts}
_note_off = []
for _d in layouts:
    for _dc in _d["dashcards"]:
        if _dc["card_id"] is None:
            continue
        _c = _by_id[_dc["card_id"]]
        _want = p.unreached_note({m["parameter_id"] for m in _dc["parameter_mappings"]},
                                 [x for x in _d["parameters"] if x["id"] in _bar_names[_d["name"]]])
        _got = _dc["visualization_settings"].get("card.description")
        if _got != (CARDS[_c][1] + _want if _want else None):
            _note_off.append((_d["name"], _c, _got))
check("every tile that misses a picker of its dashboard says which, in one sentence", not _note_off,
      _note_off[:5])


def _note(dash, card):
    dc = [x for x in _tile_layout(dash)[1]["dashcards"] if x["card_id"] == card_ids[card]][0]
    return dc["visualization_settings"].get("card.description") or ""


check("...the debt cards the Asset class, their class being fixed",
      all(_note(d, c + (s if d.endswith(s) else "")).endswith(
          " The Asset class picker does not reach it.")
          and "Its class is fixed, so it takes no Asset class." in CARDS[c][1]
          for d, s in (("Exposure", p.PRIVACY_SUFFIX), ("Exposure (privacy)", p.PRIVACY_SUFFIX))
          for c in ("Debt by credit rating, share of debt and cash", "Debt by maturity",
                    "Debt by coupon kind", "Public equity by cycle")))
check("...the Cash Flow figures and diagram the Section, saying why",
      all(" The Section, " in _note(d, c + s)
          and cashflow.SECTION_DECLINED_DESC in CARDS[c + s][1]
          for d, s in (("Cash Flow", ""), ("Cash Flow (privacy)", p.PRIVACY_SUFFIX))
          for c in ("Operating in", "Operating out", "Net cash flow", "Savings rate", "Yield share", "Cash flow")))
check("...the withholding the Type",
      all(_note(d, "Withholding" + s).endswith(" The Type and Position pickers do not reach it.")
          for d, s in (("Income", ""), ("Income (privacy)", p.PRIVACY_SUFFIX))),
      _note("Income", "Withholding"))
# An inline picker, such as Allocation's Vehicle or Private Markets'
# Fully funded, sits on its own tile, so no tile's note names it.
_inline_off = [(d["name"], _by_id[dc["card_id"]], x["name"])
               for d in layouts for dc in d["dashcards"] if dc["card_id"] is not None
               for x in d["parameters"] if x["id"] in pickers.INLINE_PICKERS
               and x["name"] in (dc["visualization_settings"].get("card.description")
                                 or "")[len(CARDS[_by_id[dc["card_id"]]][1]):]]
check("...no tile an inline picker, which sits on its own tile",
      not _inline_off and {"Vehicle", "Fully funded"} <= {x["name"] for d in layouts for x in d["parameters"]
                                                          if x["id"] in pickers.INLINE_PICKERS}, _inline_off)

section("every description is short")

# A pop-up reads in one glance: a card says what it shows and at most
# one caveat, and with the pickers that miss its tile it stays under 40
# words; so does every dashboard's blurb. None names the defaults a
# card runs over opened on its own.
_LIMIT = 40
_long_cards = {n: len(CARDS[n][1].split()) for n in CARDS if len(CARDS[n][1].split()) >= _LIMIT}
_long_tiles = {(d["name"], _by_id[dc["card_id"]]): len(
    (dc["visualization_settings"].get("card.description") or CARDS[_by_id[dc["card_id"]]][1]).split())
    for d in layouts for dc in d["dashcards"] if dc["card_id"] is not None}
_long_tiles = {k: v for k, v in _long_tiles.items() if v >= _LIMIT}
_long_blurbs = {n: len(d[0].split()) for n, d in DEFS.items() if len(d[0].split()) >= _LIMIT}
check(f"every card description, with the pickers that miss its tile, and every blurb is under {_LIMIT} words",
      not _long_cards and not _long_tiles and not _long_blurbs, (_long_cards, _long_tiles, _long_blurbs))
check("...and none names what a card runs over opened on its own",
      not [n for n in CARDS if "standalone" in CARDS[n][1]]
      and not [n for n, d in DEFS.items() if "standalone" in d[0]])

section("the cash flow statement by month")

for _n in ("Cash flow statement by month", p.privacy_name("Cash flow statement by month")):
    _ss = VIZ[_n]["series_settings"]
    check(f"'{_n}' draws every section as a bar and the net as a line",
          {k: v["display"] for k, v in _ss.items()}
          == {"operating": "bar", "investing": "bar", "financing": "bar", "vehicles": "bar",
              cashflow.NET_CASH_FLOW: "line"}, _ss)
    check("...and its SQL holds the net series, unranked, so the legend ends with it",
          f"'{cashflow.NET_CASH_FLOW}'" in sql_of(CARDS[_n][2])
          and f"CASE WHEN statement_section <> '{cashflow.NET_CASH_FLOW}' THEN sum(" in sql_of(CARDS[_n][2]))

section("the net worth bridge, the fee tiles and mark age")

_bridge_all = [n + x for n in ("Net worth at start", "Net worth at end", "Why net worth moved",
                               "Saved and gained by month") for x in ("", p.PRIVACY_SUFFIX)]
for _n in _bridge_all:
    _tags = set(CARDS[_n][2]["native"]["template-tags"])
    check(f"'{_n}' takes Currency and the Time range, and declines Source, Section and Investing",
          _tags == {"currency", "time_range"}, _tags)
    check("...and picks its rows by the currency, reading the bridge's months",
          "currency = {{currency}}" in sql_of(CARDS[_n][2]) and "FROM web_bridge" in sql_of(CARDS[_n][2]))
    check("...and says no money on the twin", _n.endswith(p.PRIVACY_SUFFIX) == ("/ NULLIF(abs(" in sql_of(CARDS[_n][2])))
_walk = sql_of(CARDS["Why net worth moved"][2])
check("the walk is a waterfall of the changes: saved, tracking, gain, in that order",
      CARDS["Why net worth moved"][0] == "waterfall"
      and _walk.index("'Net saved'") < _walk.index("'Tracking changes'") < _walk.index("'Investment gain'")
      and "'Start'" not in _walk and "'End'" not in _walk)
check("...and tracking changes only when it is not zero", "WHERE tracked <> 0" in _walk)
_wviz = VIZ["Why net worth moved"]
check("...a rise green, a fall red, the total gray, each step's value printed",
      (_wviz["waterfall.increase_color"], _wviz["waterfall.decrease_color"], _wviz["waterfall.total_color"])
      == (cashflow.BRIDGE_RISE, cashflow.BRIDGE_FALL, sqlkit.BENCHMARK_COLOR)
      and _wviz["waterfall.show_total"] is True and _wviz["graph.show_values"] is True)
check("the figures beside it are scalars that never compact",
      all(CARDS[n][0] == "scalar" and VIZ[n]["scalar.compact_primary_number"] == "never"
          for n in ("Net worth at start", "Net worth at end")))
check("...the base in whole units",
      VIZ["Net worth at end"]["column_settings"]['["name","net_worth"]'] == {"decimals": 0})
check("the waterfall prints full figures", _wviz["graph.label_value_formatting"] == "full")
_mviz = VIZ["Saved and gained by month"]
check("the months are stacked bars with the change as a line, and print no values",
      CARDS["Saved and gained by month"][0] == "combo" and _mviz["stackable.stack_type"] == "stacked"
      and {k: v["display"] for k, v in _mviz["series_settings"].items()}
      == {"net_saved": "bar", "tracking_changes": "bar", "investment_gain": "bar", "change": "line"}
      and "graph.show_values" not in _mviz)
check("the monthly twin divides by each month's own start",
      "/ NULLIF(abs(start_net_worth), 0)" in sql_of(CARDS["Saved and gained by month (privacy)"][2]))

for _n in ("Fees by portfolio", "Fee rate by portfolio"):
    _base, _twin = sql_of(CARDS[_n][2]), sql_of(CARDS[p.privacy_name(_n)][2])
    check(f"'{_n}' reads the fee lines, never the statement", "FROM web_fees" in _base and "web_cashflow" not in _base)
    check("...the twin drops the Account tag, the entity's name and the money",
          "account" not in CARDS[p.privacy_name(_n)][2]["native"]["template-tags"]
          and "SELECT entity_group" in _twin and "mean_value" not in _twin)
_rate = sql_of(CARDS["Fee rate by portfolio"][2])
check("the fee rate is gold's fee_rate_pct over the summed daily value and the days held",
      "fee_rate_pct(fees, value_days, days) AS fee_rate_pct" in _rate and _latest_definition("fee_rate_pct"))
check("...beside the monthly returns chained by gold's chain_returns in the picked currency",
      "chain_returns(twr) AS twr" in _rate and "currency = {{currency}}" in _rate and _latest_definition("chain_returns"))
# The groups are gold's fee_group values: a group gold adds and the
# tiles leave out would drop out of the stacked bars, so the bars would
# stop summing to the fees.
_fee_groups = set(re.findall(r"(?:THEN|ELSE) '(\w+)'", _latest_definition("fee_group")))
check("the fee tiles' groups are the values of gold's fee_group",
      bool(_fee_groups) and set(spending.FEE_GROUP_COLORS) == _fee_groups, (sorted(spending.FEE_GROUP_COLORS), sorted(_fee_groups)))
check("...each with a title", list(spending.FEE_GROUP_TITLES) == list(spending.FEE_GROUP_COLORS))

_mark = next(t for t in DEFS["Data Freshness"][3] if t[0] == "Mark age")
check("Mark age is on Data Freshness, and its twin shows the same card",
      "Mark age" in EXEMPT
      and "Mark age" in [t[0] for t in DEFS["Data Freshness (privacy)"][3]])
check("...it takes no picker", not CARDS["Mark age"][2]["native"]["template-tags"])
check("the returns age is one figure, the days since the run that computed them, and takes no picker",
      sql_of(CARDS["Returns age (days)"][2]).startswith("SELECT max(datesub('day', CAST(epoch_ms(computed_at * 1000)")
      and not CARDS["Returns age (days)"][2]["native"]["template-tags"], sql_of(CARDS["Returns age (days)"][2]))
check("...its bars run from 0 to 100", (VIZ["Mark age"]["graph.y_axis.min"],
                                        VIZ["Mark age"]["graph.y_axis.max"]) == (0, 100))

section("the Cash Flow dashboard's projection")

_PLAN = ["Cash flow projection by month", "Cash flow projection"]
_plan_all = [n + s for n in _PLAN for s in ("", p.PRIVACY_SUFFIX)]
check("the projection cards and their twins are defined",
      all(n in CARDS for n in _plan_all), [n for n in _plan_all if n not in CARDS])
# The projection sits right below the statement, full width, on the base and
# the twin alike.
_cf_spec = [t[0] for t in DEFS["Cash Flow"][3]]
_cf_at = _cf_spec.index("Cash flow statement by month")
_BRIDGE = ["Net worth at start", "Net worth at end", "Why net worth moved", "Saved and gained by month"]
check("the bridge follows the statement and the projection the bridge, its twin's on the twin",
      _cf_spec[_cf_at + 1:_cf_at + 7] == _BRIDGE + _PLAN
      and [t[0] for t in DEFS["Cash Flow (privacy)"][3]][_cf_at + 1:_cf_at + 7]
      == [p.privacy_name(n) for n in _BRIDGE + _PLAN], _cf_spec)
_plan_sql = {n: sql_of(CARDS[n][2]) for n in _plan_all}
# The investment income is the Income cards' expected income, part by
# part, over the months after this one; the principal is the events' of
# the rule; the rest is the look-back's, in the picked currency.
_cfp_def = _latest_definition("cashflow_projection")
check("every projection card reads gold's cashflow_projection under the pickers",
      all("FROM cashflow_projection(" + sqlkit.PROJECTION_ARGS + ")" in q for q in _plan_sql.values()),
      [n for n, q in _plan_sql.items() if "cashflow_projection(" not in q])
check("...which sums the income projection's parts, months 1 to the Horizon",
      "yield_part_income(p.fixed, p.principal, p.spread, COALESCE(rt.rate_pct, 0)" in _cfp_def
      and "WHERE p.rule = p_maturing\n           AND p.month BETWEEN 1 AND p_horizon" in _cfp_def, _cfp_def[:400])
check("...the principal maturities return under the rule, in the picked currency",
      "FROM web_yield_events e" in _cfp_def and "WHERE e.rule = p_maturing\n           AND e.month BETWEEN 1 AND" in _cfp_def
      and "sum(e.amount * reporting_pick(p_ccy, e.fx_usd, e.fx_chf, e.fx_eur, e.fx_gbp))" in _cfp_def)
check("gold's reporting_pick is the cards' currency CASE over the reporting currencies",
      _statement_code(_latest_definition("reporting_pick")).endswith(
          "AS " + sqlkit._ccy_switch("p_ccy", lambda c: c)))
check("...both split by the cash pool's accounts, the rest the vehicles' income",
      all(f"LEFT JOIN web_cashflow_pool pl ON pl.silver_source_id = {a}.silver_source_id" in _cfp_def for a in "pe")
      and "GROUP BY 1, 2" in _cfp_def and "coalesce(xv.v, 0) + coalesce(rv.v, 0) AS vehicles_income" in _cfp_def)
_net_of = re.search(r"SELECT \*, (.*?) AS net\n", _cfp_def, re.S)
check("...and the net is the pool's: it leaves the vehicles' income out",
      _net_of and "+ vehicles" in _net_of[1] and "vehicles_income" not in _net_of[1] and "expected" not in _net_of[1],
      _net_of and _net_of[1])
check("...and the look-back's parts, held to the picked currency",
      "FROM web_cashflow_plan\n         WHERE currency = p_ccy" in _cfp_def
      and all(f"part = '{x}'" in _cfp_def for x in cashflow.PLAN_LOOKBACK_PARTS))
# The projection cards take the currency and the projection's four, and none
# of the dashboard's own pickers: the look-back is fixed at the refresh.
for _n in _plan_all:
    check(f"'{_n}' declares the currency and the projection's four tags alone",
          set(CARDS[_n][2]["native"]["template-tags"]) == {"currency", "rates", "maturing", "shift", "horizon"},
          sorted(CARDS[_n][2]["native"]["template-tags"]))
    check("...and says why, or on the twin what its shares are of",
          CARDS[_n][1].endswith(" Each part is a share of what the holdings are expected to pay.")
          if _n.endswith(p.PRIVACY_SUFFIX)
          else "look-back averages ignore window, source, section and grain" in CARDS[_n][1], CARDS[_n][1])
check("every picker a projection card maps lands on a tag it declares and reads",
      not _picker_targets_resolve(_plan_all), _picker_targets_resolve(_plan_all))
_PROJ_IDS = {pickers.RATES_PARAM_ID, pickers.MATURING_PARAM_ID, pickers.SHIFT_PARAM_ID, pickers.HORIZON_PARAM_ID}
for _name in ("Cash Flow", "Cash Flow (privacy)"):
    _body = [d for d in layouts if d.get("name") == _name][0]
    _maps = {dc["card_id"]: {m["parameter_id"] for m in dc["parameter_mappings"]}
             for dc in _body["dashcards"] if dc["card_id"] is not None}
    _plan_ids = {card_ids[n] for n in _plan_all if n.endswith(p.PRIVACY_SUFFIX) == _name.endswith(p.PRIVACY_SUFFIX)}
    check(f"on '{_name}', the projection tiles answer the currency and the projection's four alone",
          len(_plan_ids) == 2 and all(_maps.get(c) == {pickers.CASHFLOW_CURRENCY_PARAM_ID} | _PROJ_IDS for c in _plan_ids),
          {c: _maps.get(c) for c in _plan_ids})
    check("...and no other tile answers a projection picker",
          not [c for c, m in _maps.items() if c not in _plan_ids and m & _PROJ_IDS],
          [c for c, m in _maps.items() if c not in _plan_ids and m & _PROJ_IDS])
    check("...every one of which the dashboard carries",
          _PROJ_IDS <= {x["id"] for x in _body["parameters"]}, [x["id"] for x in _body["parameters"]])
# The chart stacks what comes in above the axis and what goes out below
# it, with the net as a line over them.
for _n in _PLAN:
    for _name in (_n, p.privacy_name(_n)):
        _cols = _output_columns(_plan_sql[_name])
        _sfx = "_pct" if _name.endswith(p.PRIVACY_SUFFIX) else ""
        _want = ["month", *(c + _sfx for c in (
            [*cashflow.PLAN_INCOME_PARTS, *cashflow.PLAN_OUTFLOW_PARTS, "net", "vehicles_income"] if _n == _PLAN[0] else
            ["investment_income", "principal_returned", "vehicles_income", *cashflow.PLAN_LOOKBACK_PARTS, "net"]))]
        check(f"'{_name}' carries the CLI's parts and the net, by month",
              _cols == _want + ([] if _n == _PLAN[0] else ["quality"]), _cols)
for _name in (_PLAN[0], p.privacy_name(_PLAN[0])):
    _viz = VIZ[_name]
    _metrics = _viz["graph.metrics"]
    check(f"'{_name}' stacks the parts as bars and draws the net and the vehicles' income as lines",
          CARDS[_name][0] == "combo" and _viz["graph.dimensions"] == ["month"]
          and _viz.get("stackable.stack_type") == "stacked"
          and [_viz["series_settings"][m]["display"] for m in _metrics] == ["bar"] * (len(_metrics) - 2) + ["line"] * 2
          and _metrics[-2].startswith("net") and _metrics[-1].startswith("vehicles_income"), _viz)
check("...the outflows below the axis, the principal where it counts",
      all(f"-{x} AS {x}" in _plan_sql[_PLAN[0]] for x in cashflow.PLAN_OUTFLOW_PARTS)
      and "principal_counted AS principal_returned" in _plan_sql[_PLAN[0]])
# The twin shows each part as a share of all the income the projection
# expects over the horizon, on every account. It is blank where the
# horizon expects none, and shows no amount at all.
_plan_money = {n: [c for c in _output_columns(_plan_sql[n]) if not c.endswith("_pct") and c not in
                   {"month", "quality"}] for n in _plan_all if n.endswith(p.PRIVACY_SUFFIX)}
check("no projection twin carries an amount: shares, the month and the quality alone",
      not any(_plan_money.values()), _plan_money)
check("...each a share of the horizon's expected income, blank where there is none",
      all("CASE WHEN sum(expected) > 0 THEN sum(expected) END AS total" in _plan_sql[n]
          and "/ (SELECT total FROM d)" in _plan_sql[n] for n in _plan_money)
      and "coalesce(ex.v, 0) + coalesce(xv.v, 0) AS expected" in _cfp_def)

section("the Wealth Overview and Allocation read the chosen currency")

# A tile that hard-codes one reporting currency keeps showing it whatever
# the picker says, plausibly and without an error. So every money tile on
# these four dashboards is native, reads {{currency}}, and names no
# reporting-currency column outside the CASE the variable drives. The
# Wealth Overview's borrowed tiles are their home dashboards' cards,
# checked there; the overview's mapping of the Currency picker onto
# them is checked in the Wealth Overview's section.
_CCY_CASE = re.compile(r"CASE \{\{currency\}\}(?: WHEN '[A-Z]{3}' THEN -?\w+)+ END")
_WEALTH_DASHES = ("Wealth Overview", "Allocation")
for _d in _WEALTH_DASHES:
    for _name in (_d, _d + p.PRIVACY_SUFFIX):
        for _c, *_ in (t for t in DEFS[_name][3] if card_ids[t[0]] not in _BORROWED):
            _q = CARDS[_c][2]
            _sql = sql_of(_q)
            check(f"'{_c}' declares the currency variable",
                  _q["native"]["template-tags"].get("currency") == sqlkit.currency_tag())
            check("...and reads it", "{{currency}}" in _sql, _sql[:200])
            _rest = _CCY_CASE.sub("", _sql)
            _fixed = re.findall(r"\b\w+_(?:" + "|".join(_CCY_LOWER) + r")\b", _rest)
            check("...and fixes no reporting currency outside the CASE",
                  not _fixed, _fixed)
            check(f"'{_c}' carries no currency marker in its name",
                  not re.search(r"\((?:" + "|".join(sqlkit.REPORTING_CURRENCIES) + r")\)", _c))

# The headline figures stay on the latest holdings, the figure
# `wealthdb holdings sources` prints, whatever the time range; the three
# share their tags, so net worth is positions plus cash.
for _c in ("Net worth", "Positions value", "Cash balance",
           "Net worth (privacy)", "Positions value (privacy)",
           "Cash balance (privacy)"):
    _q = CARDS[_c][2]
    check(f"'{_c}' reads the latest holdings, with no time tag",
          "FROM web_sources_latest" in sql_of(_q)
          and set(_q["native"]["template-tags"]) == {"currency", "source", "tax_wrapper", "asset_class"}
          and "{{time_range}}" not in sql_of(_q) and "whatever the Time range" in CARDS[_c][1])
check("...and no field filter binds the snapshot",
      "snapshot_at" not in REGISTRY["web_sources_latest"])

# ensure_cards archives every retired name it finds AFTER saving the live
# cards, so a name on both lists would be saved and then archived — a
# dashboard tile pointing at the archive.
_retired_live = sorted(set(p.RETIRED_CARD_NAMES) & set(CARDS))
check("no retired card name is still defined", not _retired_live, _retired_live)

section("the reporting currencies")

_vs_multi = _latest_definition("report_spending_vs_year_multi")
check("the rows against last year are written in every reporting currency",
      all(f"'{c}'" in _vs_multi for c in sqlkit.REPORTING_CURRENCIES), _vs_multi)

# The currency list is one contract in three places: the value columns
# gold's `_multi` macros and serving views carry, the partitions the
# returns materializer writes, and every picker, CASE and unpivot here.
# A currency missing from one of them renders blank or not at all, so
# the three are read off disk and compared.
_go_ccys = _go_list(_gold_go, "materializeCurrencies")
check("the returns materializer writes exactly the reporting currencies",
      _go_ccys == list(sqlkit.REPORTING_CURRENCIES), _go_ccys)
# The readings of a missing cost basis are one contract too: the Go
# vocabulary (lots.MissingBasisReadings) and the Gains picker here.
_go_readings = _go_list(_go_package("lots"), "MissingBasisReadings", "MissingBasis")
check("the Gains picker offers exactly the engine's readings of a missing cost basis",
      _go_readings == list(p.MISSING_BASIS_READINGS), _go_readings)


# The long views carry a row set per currency, written by their
# materializers from the same materializeCurrencies list, the cash flow
# projection's look-back parts among them, or by their macro's arms
# (web_spending_vs_year, web_private_flows). The projection's
# parts and principals are in each holding's currency, with its rate to
# every reporting currency beside it; its rates table, the days the
# income received covers and the stock positions' sizes hold no money.
# web_sources_observed carries serving_sources_latest's columns whole.
_LONG_VIEWS = {"web_gains", "web_exposure", "web_exposure_debt", "web_exposure_issuers", "web_exposure_securities",
               "web_yield", "web_yield_curve", "web_yield_received", "web_cashflow_plan", "web_bridge",
               "web_spending_vs_year", "web_private", "web_private_flows"}
_FX_TABLES = {"web_yield_parts": "report_yield_parts", "web_yield_events": "report_yield_events"}
_missing = {v: [c for c in sqlkit.REPORTING_CURRENCIES
                if not re.search(rf"_{c.lower()}\b", _latest_definition(v))]
            for v in p.web_views_wanted()
            if v not in _LONG_VIEWS | set(_FX_TABLES) | {"web_yield_rates", "web_income_days", "web_cashflow_pool",
                                                          "web_position_sizes", "web_history_calendar",
                                                          "web_private_calendar",
                                                          "web_benchmarks", "web_marks", "web_sources_observed"}}
check("every wide serving view carries a value column per reporting currency",
      not any(_missing.values()), {v: m for v, m in _missing.items() if m})
_ym = open(os.path.join(_REPO, "wealthdb", "internal", "gold", "yield_materialize.go"),
           encoding="utf-8").read()
_fx_missing = {v: [c for c in sqlkit.REPORTING_CURRENCIES if not re.search(
    rf"CREATE TABLE IF NOT EXISTS {t} \([^;]*\bfx_{c}\b", _MIG_TEXT.get(138, ""))]
    for v, t in _FX_TABLES.items()}
check("the projection's parts and principals carry a rate to every reporting currency",
      not any(_fx_missing.values()) and "range materializeCurrencies" in _ym, _fx_missing)
# The projection cards filter the look-back parts by name and re-add the tag
# the engine strips from their quality; the Income run-rate filters the
# income-line parts by name. A name respelt on either side would read 0
# with no error.
_cfp = open(os.path.join(_REPO, "wealthdb", "internal", "gold", "cashflow_plan.go"), encoding="utf-8").read()
_plan_parts = _go_list(_cfp, "PlanParts")
check("the projection cards read the look-back parts the engine writes, in its order",
      _plan_parts == list(cashflow.PLAN_LOOKBACK_PARTS), _plan_parts)
_income_parts = [m.group(1) if m else None for m in (
    re.search(rf'\b{c}\s*=\s*"([^"]*)"', _cfp) for c in ("PlanPoolPart", "PlanOutsidePart"))]
check("the Income run-rate reads the engine's income-line parts",
      "c.part IN (" + ", ".join(f"'{x}'" for x in _income_parts) + ")" in _latest_definition("income_run_rate"),
      _income_parts)
_projected = re.search(r'\bPlanProjected\s*=\s*"([^"]*)"', _cfp)
check("...and re-add the tag it strips from the quality",
      _projected is not None and re.search(r"TrimPrefix\(r\.Quality, PlanProjected\)", _ym) is not None
      and f"trim('{_projected.group(1)} ' || lb.quality) AS quality" in _latest_definition("cashflow_projection"),
      _projected and _projected.group(0))
# The Exposure cards compare against labels web_exposure renders and
# vocabularies the engine defines. A label respelt on either side would
# empty or overfill a tile with no error.
_wx = _latest_definition("web_exposure")
_wpb = _latest_definition("exposure_place_bucket")
check("web_exposure renders the '(none)' and 'unknown' labels the country map leaves out",
      "exposure_place_bucket(r.country, r.asset_class) AS country" in _wx
      and "THEN '(none)' ELSE 'unknown' END" in _wpb, (_wx[:300], _wpb))
check("the size tile's class and sizes are the engine's",
      "public_equity" in _go_consts("taxonomy.go", "AssetClass")
      and {"large", "mid", "small"} <= _go_consts("size.go", "Size"),
      sorted(_go_consts("size.go", "Size")))
_gm = open(os.path.join(_REPO, "wealthdb", "internal", "gold",
                        "gains_materialize.go"), encoding="utf-8").read()
check("the gains materializer writes the same currency list",
      "gainsInsertSQL, computedAt, toEpoch, materializeCurrencies" in _gm)
# The gain's split by what was sold and what was kept: the materializer
# writes it, web_gains carries it, and the tiles that add up to the
# total gain read it.
_wg = _latest_definition("web_gains")
_split_sql = {n: sql_of(CARDS[n][2]) for n in
              ("Gain on positions sold", "Gain on positions held", "Gains by month")}
check("the Gains split is materialized, served and read",
      "held_change_x, sold_gain_x" in _gm
      and "AS held_change" in _wg and "AS sold_gain" in _wg
      and "sum(sold_gain)" in _split_sql["Gain on positions sold"]
      and "sum(held_change)" in _split_sql["Gain on positions held"]
      and all(f"sum({c})" in _split_sql["Gains by month"] for c in ("sold_gain", "held_change")),
      _split_sql)
_fxv = _latest_definition("fx_reporting_value")
check("the conversion helper names every reporting currency",
      all(f"'{c}'" in _fxv for c in sqlkit.REPORTING_CURRENCIES), _fxv[:200])

# A currency the CASE does not name must render blank, not as another
# currency's figures: an arm per currency, and no ELSE to fall into.
_case = sqlkit._ccy_case("value")
check("the currency CASE has an arm per reporting currency and no ELSE",
      all(f"WHEN '{c}' THEN value_{c.lower()}" in _case for c in sqlkit.REPORTING_CURRENCIES)
      and "ELSE" not in _case, _case)
check("the long models unpivot every reporting currency",
      all(f"WHEN '{c}' THEN s.value_{c.lower()}" in SPEND_SQL for c in sqlkit.REPORTING_CURRENCIES)
      and "ELSE" not in SPEND_SQL.split("AS value")[0].rsplit("CASE", 1)[-1], SPEND_SQL[-400:])

# The configured default currency is what every dashboard opens on.
check("a reporting currency is taken as the default as configured",
      p.default_currency("gbp") == "GBP")
with quiet():
    _fallback = p.default_currency("JPY")
check("any other currency falls back to USD", _fallback == "USD")
_saved = sqlkit.DEFAULT_CURRENCY
sqlkit.DEFAULT_CURRENCY = "GBP"
try:
    _params = [x for d in DEFS
               for x in params_of(d) if x["slug"] == "currency"]
    check("with a GBP default, every Currency picker opens on GBP",
          bool(_params) and all(x["default"] == ["GBP"] for x in _params),
          [x["default"] for x in _params])
    _gbp_cards = all_cards()
    _tags = [q["native"]["template-tags"]["currency"]
             for _d, _desc, q in _gbp_cards.values() if "currency" in q["native"]["template-tags"]]
    check("...and every native card's currency variable defaults to it",
          bool(_tags) and all(t["default"] in ("GBP", ["GBP"]) for t in _tags),
          sorted({str(t["default"]) for t in _tags}))
    check("...and the merchant ranking's description says it ranks in the picked currency",
          "in the picked currency" in _gbp_cards["Top 50 merchants"][1])
finally:
    sqlkit.DEFAULT_CURRENCY = _saved

section("a percent-styled column is a fraction, not a percentage")

# _percent_viz's contract is "ratio columns (0.07 -> 7%)": Metabase
# multiplies by 100 itself. A card that also multiplies renders 51% as
# 5.1k%, and no shape test would see it — the column exists, the viz
# setting is attached, and only the figure is wrong.
_PCT_CARDS = {}
for _name, _c in CARD_DEFS.items():
    for _key, _setting in (_c.viz.get("column_settings") or {}).items():
        if _setting.get("number_style") == "percent":
            _PCT_CARDS.setdefault(_name, (sql_of(_c.query), []))[1].append(json.loads(_key)[1])

check("some card declares a percent column", bool(_PCT_CARDS), list(_PCT_CARDS))
for _name, (_sql, _cols) in sorted(_PCT_CARDS.items()):
    for _col in _cols:
        # `* 100` and not `* 1000`: `end_day * 1000` converts an epoch
        # day to milliseconds and is not a scaling of anything.
        _scaled = [m.start() for m in re.finditer(r"\bAS\s+" + re.escape(_col) + r"\b", _sql)
                   if re.search(r"\*\s*100(?!\d)",
                                _sql[max(0, m.start() - 60):m.start()])]
        check(f"'{_name}'.{_col} is a fraction, not already a percentage",
              not _scaled, _sql[:300])

# The declared accounts' reserved source has no feed and no snapshot, so
# its latest snapshot reads as the epoch. The colors give it a place of
# its own. Checked against the engine's own constant, read off disk.
_types_go = open(os.path.join(_REPO, "wealthdb", "internal", "canonical", "types.go"),
                encoding="utf-8").read()
check("DECLARED_SOURCE matches canonical.DeclaredSourceID",
      f'const DeclaredSourceID = "{sqlkit.DECLARED_SOURCE}"' in _types_go)
_FRESH = {n: CARD_DEFS[n].query for n in ("Stalest source (days)", "Source freshness",
                                          "Source freshness (privacy)")}

# Freshness is the last read, not the latest snapshot: a source that
# marks quarterly and was read today is current. The sources model and
# every freshness card read it (web_sources_observed), each card counts
# its days from it, and every freshness card keeps the sources that are a
# feed, or the stalest source would be the declared one every day.
check("the sources model carries when a run last read each source",
      "FROM web_sources_observed" in MODELS["report_sources_latest"][0]
      and "EXCLUDE (is_feed)" in MODELS["report_sources_latest"][0],
      MODELS["report_sources_latest"][0][:120])
for _name, _q in _FRESH.items():
    check(f"'{_name}' counts its days from the last read, over the feeds alone",
          "FROM web_sources_observed" in sql_of(_q) and "is_feed" in sql_of(_q)
          and "AS DATE), CAST(now() AS DATE)) AS days_stale" in sql_of(_q), sql_of(_q))
_fresh_sql = sql_of(_FRESH["Source freshness"])
check("'Source freshness' shows the read, the latest mark and the days quiet",
      _output_columns(_fresh_sql) == ["silver_source_id", "observed_at", "days_stale", "valued_at", "days_quiet",
                                      f"total_value_{sqlkit.DEFAULT_CURRENCY.lower()}"], _fresh_sql)
_fresh_twin = sql_of(_FRESH["Source freshness (privacy)"])
check("the freshness twin shows the base's columns, the value a share of the latest net worth, no account",
      _output_columns(_fresh_twin) == _output_columns(_fresh_sql) and "/ nw.nw * 100" in _fresh_twin
      and "account" not in _fresh_twin, _fresh_twin)
check("the days quiet run from the latest mark, not the snapshot a read dated",
      "datesub('day', CAST(valued_at AS DATE), CAST(observed_at AS DATE)) AS days_quiet" in _fresh_sql, _fresh_sql)
check("the sources model renders valued_at as a timestamp",
      "epoch_ms(valued_at * 1000) AS valued_at" in MODELS["report_sources_latest"][0],
      MODELS["report_sources_latest"][0][:200])
check("source_observed is a gold view", _latest_definition("source_observed").startswith("CREATE OR REPLACE VIEW"))
check("web_sources_observed reads it beside each source's latest snapshot",
      "LEFT JOIN source_observed o USING (silver_source_id)" in _latest_definition("web_sources_observed"))
check("the sources reports carry valued_at", "AS valued_at" in _latest_definition("report_sources_multi"))

section("an API call that fails is never read as an empty answer")


class FailingListAPI(FakeClient):
    """A fake client whose GETs fail with `status` (0 is
    no HTTP answer at all) and whose writes succeed, recording every
    call so the test can assert that nothing was created."""

    def __init__(self, status, list_ok=False):
        self.status, self.list_ok, self.calls = status, list_ok, []

    def call(self, path, method="GET", data=None, timeout=None):
        self.calls.append((method, path))
        if method == "GET":
            if self.list_ok:
                return 200, []
            return self.status, ({} if self.status == 0 else {"message": "unavailable"})
        if self.list_ok:
            return self.status, {"message": "forbidden"}
        return 200, {"id": 1}


# Each of these lists what exists and creates what it did not find.
# Read as empty, a listing that failed would create a second
# collection, database, card set or dashboard set of the same name.
for _st in (0, 500):
    api = FailingListAPI(_st)
    with quiet():
        _got = (p.ensure_collection(api, p.COLLECTION_NAME),
                p.pre_defined_cards(api, 7),
                p.ensure_database(api, "gold", "/data/gold.duckdb"),
                p.ensure_dashboards(api, 7, card_ids, MID))
    check(f"a failed listing ({_st}) aborts the collection, cards, database "
          "and dashboards", _got == (None, None, None, 1), _got)
    check("...without creating anything",
          not [c for c in api.calls if c[0] != "GET"], api.calls)
# A collection that cannot be created aborts the run. Falling back to
# the root collection would scope card matching to it, and update or
# archive any item there that shares a pre-defined name.
api = FailingListAPI(403, list_ok=True)
with quiet():
    _coll = p.ensure_collection(api, p.COLLECTION_NAME)
check("a collection that cannot be created aborts rather than using the root one",
      _coll is None, _coll)

section("the Metabase client")


class _Reply:
    """What urlopen answers: a status and a raw body."""

    def __init__(self, status, raw):
        self.status, self.raw = status, raw

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _over(answer, client, *call):
    """(the reply of client.call(*call), the requests urlopen got) where
    urlopen answers each request `r` with answer(r)."""
    sent, real = [], p.metabase.urllib.request.urlopen

    def urlopen(r, timeout):
        sent.append({"url": r.full_url, "method": r.get_method(), "headers": dict(r.header_items()),
                     "data": r.data, "timeout": timeout})
        return answer(r)
    p.metabase.urllib.request.urlopen = urlopen
    try:
        return client.call(*call), sent
    finally:
        p.metabase.urllib.request.urlopen = real


def _raise(e):
    def answer(_r):
        raise e
    return answer


def _http_error(code, raw):
    return _raise(p.metabase.urllib.error.HTTPError("http://mb/x", code, "err", {}, io.BytesIO(raw)))


_mb = p.metabase.Client("http://mb", "sid")
# A read timeout surfaces from urlopen as TimeoutError, not as URLError,
# and must read as no answer like a refused connection does.
check("a call that times out reads as no answer",
      _over(_raise(TimeoutError("read timed out")), _mb, "/api/health")[0] == (0, {}))
check("...and so does a refused connection",
      _over(_raise(p.metabase.urllib.error.URLError("refused")), _mb, "/api/health")[0] == (0, {}))
_ans, _sent = _over(lambda _r: _Reply(200, b'{"id": 4}'), _mb, "/api/card", "POST", {"name": "n"})
check("a call sends its JSON body with the session, under the client's timeout, and decodes the answer",
      _ans == (200, {"id": 4}) and _sent == [{"url": "http://mb/api/card", "method": "POST",
                                              "headers": {"Content-type": "application/json",
                                                          "X-metabase-session": "sid"},
                                              "data": b'{"name": "n"}', "timeout": 30}], _sent)
check("...an empty answer reads as {}, and a call can wait a time of its own",
      _over(lambda _r: _Reply(204, b""), _mb, "/api/health", "GET", None, 5)
      == ((204, {}), [{"url": "http://mb/api/health", "method": "GET",
                       "headers": {"Content-type": "application/json", "X-metabase-session": "sid"},
                       "data": None, "timeout": 5}]))
check("an error status keeps its JSON body",
      _over(_http_error(400, b'{"message": "bad"}'), _mb, "/api/card")[0] == (400, {"message": "bad"}))
check("...and a body that is no JSON reads as its message",
      _over(_http_error(502, b"<html>gateway</html>"), _mb, "/api/card")[0]
      == (502, {"message": "<html>gateway</html>"}))
check("...but a success whose body is no JSON is no answer: what answers is no Metabase",
      _over(lambda _r: _Reply(200, b"<html>hello</html>"), _mb, "/api/health")[0] == (0, {})
      and _over(lambda _r: _Reply(200, b"\xff"), _mb, "/api/health")[0] == (0, {}))
_keyed = _mb.with_auth(api_key="mb_synthetic")
_ans, _sent = _over(lambda _r: _Reply(200, b"[]"), _keyed, "/api/card")
check("a client under an API key sends the key and no session, and the client it came from keeps its own",
      _sent[0]["headers"] == {"Content-type": "application/json", "X-api-key": "mb_synthetic"}
      and (_mb.session, _mb.api_key) == ("sid", None), _sent)


def _listing(status, body):
    return Answering(lambda path, *_a: (status, body))


check("collection() finds the collection of the name that is not archived",
      _listing(200, [{"id": 4, "name": "c", "archived": True}, {"id": 5, "name": "c"}]).collection("c")
      == {"id": 5, "name": "c"})
check("...and None where there is none", _listing(200, [{"id": 4, "name": "d"}]).collection("c") is None)
check("dashboards() lists the collection's dashboards",
      _listing(200, {"data": [{"id": 1, "name": "D"}]}).dashboards(5) == [{"id": 1, "name": "D"}])
for _what, _list, _st, _body in (("collections", "collection", 500, {"message": "down"}),
                                 ("collections", "collection", 200, {"data": []}),
                                 ("dashboards", "dashboards", 403, {"message": "no"})):
    try:
        getattr(_listing(_st, _body), _list)("c")
        _err = None
    except p.metabase.Error as e:
        _err = e
    check(f"a failed listing of {_what} ({_st}) raises, never reads as empty",
          _err is not None and (_err.status, _err.body) == (_st, _body) and str(_err).startswith(
              f"could not list {_what}"), _err)

section("the gold's storage format is one the driver reads")

# The driver bundles the DuckDB of its own version (web/Dockerfile), and
# the engine creates gold files in that version's format
# (gold.StorageVersion): a driver bump must move both.
_driver = re.search(r"metabase_duckdb_driver/releases/download/(\d+)\.(\d+)\.",
                    open(os.path.join(_REPO, "web", "Dockerfile"), encoding="utf-8").read())
_storage = re.search(r'StorageVersion = "v(\d+)\.(\d+)\.',
                     open(os.path.join(_REPO, "wealthdb", "internal", "gold", "open.go"), encoding="utf-8").read())
check("the engine writes the storage format of the DuckDB the driver bundles",
      _driver and _storage and _driver.groups() == _storage.groups(),
      f"{_driver and _driver.groups()} vs {_storage and _storage.groups()}")

section("Metabase never fingerprints a list column")


class FieldAPI(FakeClient):
    """A fake client that records each field write and
    answers it with `status`."""

    def __init__(self, status=200):
        self.status, self.puts = status, []

    def call(self, path, method="GET", data=None, timeout=None):
        self.puts.append((method, path, data))
        return self.status, {"message": "refused"}


_tables = [{"name": "web_yield", "fields": [
    {"id": 1, "name": "tags", "database_type": "VARCHAR[]", "visibility_type": "normal"},
    {"id": 2, "name": "symbol", "database_type": "VARCHAR", "visibility_type": "normal"}]},
    {"name": "report_yield_positions", "fields": [
        {"id": 3, "name": "tags", "database_type": "VARCHAR[]", "visibility_type": "sensitive"},
        {"id": 4, "name": "weights", "database_type": "DOUBLE[]"}]}]
api = FieldAPI()
with quiet():
    p.unfingerprint_lists(api, _tables)
check("each list column not yet kept from fingerprinting is marked sensitive",
      api.puts == [("PUT", "/api/field/1", {"visibility_type": "sensitive"}),
                   ("PUT", "/api/field/4", {"visibility_type": "sensitive"})], api.puts)
# A marked field leaves the metadata a later run reads.
api = FieldAPI()
p.unfingerprint_lists(api, [{"name": t["name"], "fields": [f for f in t["fields"] if f["id"] not in (1, 4)]}
                                 for t in _tables])
check("...so a later run marks nothing", api.puts == [], api.puts)
api = FieldAPI(403)
_err = io.StringIO()
with quiet(), contextlib.redirect_stderr(_err):
    p.unfingerprint_lists(api, _tables)
check("...and a field that cannot be marked is named, and does not stop provisioning",
      len(api.puts) == 2 and "web_yield.tags" in _err.getvalue(), (api.puts, _err.getvalue()))
# The one card that reads a list column reads it in native SQL, which a
# sensitive field leaves as it is: no picker and no model may bind one.
_list_cols = {m.group(1) for text in list(_MIG_TEXT.values()) + [DERIVED_SQL]
              for m in re.finditer(r"^\s+(\w+)\s+\w+(?:\(\d+(?:,\s*\d+)?\))?\[\]", text, re.M)}
check("the gold's list columns are found", "tags" in _list_cols, _list_cols)
check("no picker binds a list column",
      not _list_cols & {c for cs in REGISTRY.values() for c in cs}, _list_cols)
check("no model reads a list column",
      not [m for m, (sql, _d) in p.report_models().items()
           if any(re.search(rf"\b{c}\b", sql) for c in _list_cols)], _list_cols)

section("the projection cards' SQL, run on an invented book")

# The cards' SQL, rendered the way Metabase fills its template tags and
# run on DuckDB over the yield and income tables and their derived
# views. The book is small and invented, and each figure below is
# worked out by hand in its comment, so a wrong join, horizon or
# weighing changes a number. These are the only checks that run the
# projection's SQL, so a host without the duckdb module fails here
# rather than passing without them.
try:
    import duckdb
except ImportError:
    duckdb = None
check("the duckdb module is installed", duckdb is not None, "make test-web runs these tests with it")

# _series_order's rows, as the driver's engine orders them.
if duckdb is not None:
    section("a series' rank breaks its ties by name")

    def ordered_rows(*args, **kwargs):
        """The (series, t) rows of a _series_order query."""
        return duckdb.connect().execute(
            f"SELECT s, t FROM (\n{sqlkit._series_order(*args, **kwargs)}\n)").fetchall()

    def ordered_series(*args, **kwargs):
        """The series in the order their rows first appear."""
        return list(dict.fromkeys(s for s, _ in ordered_rows(*args, **kwargs)))

    # Two series tie on a rank and two more on a NULL one: they have no
    # value at the last t.
    _rows = ("SELECT * FROM (VALUES (2, 'Benchmark', 9.0), (1, 'nil-b', 1.0), (1, 'nil-a', 1.0), (2, 'low', 1.0),"
             " (2, 'tied-b', 5.0), (2, 'tied-a', 5.0), (1, 'Benchmark', 9.0)) AS v(t, s, v)")
    _no_benchmark = _rows.replace("(2, 'Benchmark', 9.0), ", "").replace(", (1, 'Benchmark', 9.0)", "")
    _latest = (_rows, "t", "s", "v", "latest")
    check("a tie on rank orders by the series' name, largest first",
          ordered_series(*_latest, largest_first=True) == ["Benchmark", "tied-a", "tied-b", "low", "nil-a", "nil-b"])
    check("...and smallest first, NULL ranks first",
          ordered_series(*_latest) == ["nil-a", "nil-b", "low", "tied-a", "tied-b", "Benchmark"])
    check("...and by a total",
          ordered_series(_rows, "t", "s", "v", "total") == ["low", "nil-a", "nil-b", "tied-a", "tied-b", "Benchmark"])
    check("a series' rows stay together in t's order",
          [t for s, t in ordered_rows(*_latest, largest_first=True) if s == "Benchmark"] == [1, 2])
    check("rows_last puts a series after the rest, NULL ranks too",
          ordered_series(*_latest, largest_first=True, rows_last="Benchmark")
          == ["tied-a", "tied-b", "low", "nil-a", "nil-b", "Benchmark"])
    check("...and the others keep the places they hold without it",
          ordered_series(*_latest, largest_first=True, rows_last="Benchmark")[:-1]
          == ordered_series(_no_benchmark, "t", "s", "v", "latest", largest_first=True))
    check("legend_last still comes first in a stack, by its NULL rank",
          ordered_series(*_latest, legend_last="low") == ["low", "nil-a", "nil-b", "tied-a", "tied-b", "Benchmark"])

_FIELD = {v: k for k, v in FIELD_IDS.items()}
# The day a relative window counts from, fixed so the checks do not move
# with the calendar.
_RENDER_TODAY = dt.date(2026, 6, 30)


def _render(query, values):
    """Card `query`'s SQL with its tags filled as Metabase fills them
    (tile_timings.render). A date field filter takes its (first, last)
    day as the range `first~last`."""
    tags = query["native"]["template-tags"]
    picked = {name: f"{v[0]}~{v[1]}"
              if tags.get(name, {}).get("widget-type", "").startswith("date") and isinstance(v, (list, tuple))
              else v for name, v in values.items()}
    return tt.render(p.bind(query, 1, FIELD_IDS, MID), picked, _FIELD, _RENDER_TODAY)


def _month_start(m):
    """The first day of month m of the invented book, month 0 being
    October 2026."""
    return dt.date(2026 + (9 + m) // 12, (9 + m) % 12 + 1, 1)


def _book():
    """A DuckDB holding the tables of migrations 0138, 0146, 0149 and 0169
    with the derived views and macros they define (_migration_objects),
    the few gold objects those views read, and the invented book:

    - src-1/acct-1 (USD): cash of 12,000 at the USD benchmark less 1.00,
      and a bond of 8,000 paying 400 in months 2, 8, 14, 20, 26 and 32,
      15% withheld;
    - src-2/acct-2 (CHF, 1 CHF = 1.25 USD): cash of 8,000 CHF (10,000
      USD) at the CHF benchmark, a mortgage of -20,000 USD, and rent of
      100 CHF a month from month 1;
    - over the year to today, in USD: the USD cash received 240 on a
      mean daily value of 11,000, the bond 400 on 8,000, and the CHF
      cash, thin, 150 on 1,000;
    - the USD benchmark 3.00 constant, 3.00 + 0.10 x month forward; the
      CHF one 1.50 on both paths;
    - under the idle rule the CHF cash earns only in months 0 to 5;
    - received: the sold holding's dividend 80 on 15 March 2024; 2025
      interest 50 and the sold holding's dividend 300; 2026 a coupon 400,
      rent 125 and the sold holding's dividend 200, which the withholding
      table would withhold 30 from;
    - the tax src-1 booked as withheld: 12 in 2024, 45 in 2025 and 25 in
      2026, beside a refund of 5, which is no withholding, and a fee of 7,
      which is no tax;
    - the income lines: each line received, and wages of 1,000 on 25
      September 2026 into src-1, which no holding pays;
    - src-1 is taxable, src-2 a joint taxable account;
    - the cash flow projection's run-rate: 200 a month of earnings into
      src-1, 10 of other receipts into src-2.

    Today is 2026-10-21, so month 0 is October 2026."""
    db = duckdb.connect()
    db.execute("CREATE TABLE benchmark_yield (benchmark TEXT, as_of BIGINT, yield_pct DOUBLE, duration DOUBLE);"
               "CREATE TABLE benchmark_exposure (benchmark TEXT, dimension TEXT, bucket TEXT, label TEXT, lei TEXT,"
               " share_pct DOUBLE);"
               "CREATE TABLE benchmark_returns (benchmark TEXT, currency TEXT, granularity TEXT,"
               " window_from_year INTEGER, period TEXT, start_day BIGINT, end_day BIGINT, twr DOUBLE,"
               " twr_annualized DOUBLE, excess DOUBLE, excess_annualized DOUBLE, mwr DOUBLE, mwr_annualized DOUBLE,"
               " portfolio_twr DOUBLE, portfolio_twr_annualized DOUBLE, portfolio_mwr DOUBLE, quality TEXT);"
               "CREATE TABLE benchmark_mwr (benchmark TEXT, currency TEXT, window_from_year INTEGER, series TEXT,"
               " end_day BIGINT, value DOUBLE, mwr DOUBLE, quality TEXT);")
    db.execute("CREATE TABLE schema_meta (gold_schema_version INTEGER, applied_at BIGINT);"
               "CREATE TABLE accounts (silver_source_id TEXT, account_external_id TEXT, display_name TEXT,"
               " account_kind TEXT, tax_wrapper TEXT, nickname TEXT, account_category TEXT,"
               " portfolio_external_id TEXT);"
               "CREATE TABLE income_account_scope (silver_source_id TEXT, account_external_id TEXT, mode TEXT);"
               "CREATE TABLE serving_transactions (silver_source_id TEXT, account_external_id TEXT,"
               " occurred_at BIGINT, kind TEXT, net_amount DECIMAL(28,4), value_usd DECIMAL(28,4),"
               " value_chf DECIMAL(28,4), value_eur DECIMAL(28,4), value_gbp DECIMAL(28,4));"
               + _latest_definition("account_wrapper") + _latest_definition("account_style")
               + _latest_definition("account_display_name") + _latest_definition("account_label")
               + _latest_definition("income_scoped_accounts") +
               "CREATE TABLE web_sources_latest (silver_source_id TEXT, tax_wrapper TEXT);"
               "CREATE TABLE web_income_lines (occurred_at TIMESTAMP, silver_source_id TEXT, account_external_id TEXT,"
               " account_label TEXT, tax_wrapper TEXT, income_detailed TEXT, income_label TEXT,"
               " value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE);"
               + "".join(_latest_definition(m) for m in ("reporting_pick", "income_class_band",
                                                         "income_projected_types", "income_line_class",
                                                         "yield_rate", "yield_earning_value", "yield_part_income",
                                                         "exposure_credit_grade", "exposure_bucket_order",
                                                         "exposure_class_share")) +
               # web_income's two columns of the line's type, over the lines.
               "CREATE VIEW web_income AS SELECT *, income_line_class(income_detailed) AS income_class,"
               " income_projected_types(income_detailed) AS projected_types FROM web_income_lines;")
    # The yield, income and cash flow projection tables and their views;
    # the pool's accounts the Cash Flow checks below define for themselves.
    db.execute("CREATE MACRO cashflow_pool_accounts() AS TABLE"
               " SELECT silver_source_id, account_external_id FROM accounts")
    # income_today reads a table, so it is created once its table is.
    db.execute(_migration_objects(138, 146, 149, 169).replace(
        "CREATE OR REPLACE VIEW web_income_days", _latest_definition("income_today") + "CREATE OR REPLACE VIEW web_income_days"))
    db.execute("".join(_latest_definition(m) for m in ("income_expected", "income_received", "income_other",
                                                       "income_run_rate", "cashflow_projection")))

    def insert(table, rows):
        for r in rows:
            db.execute(f"INSERT INTO {table} ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})",
                       list(r.values()))

    insert("accounts", [{"silver_source_id": "src-1", "account_external_id": "acct-1",
                         "display_name": "Brokerage", "account_kind": "brokerage",
                         "tax_wrapper": "taxable_personal"},
                        {"silver_source_id": "src-2", "account_external_id": "acct-2",
                         "display_name": "Savings", "account_kind": "deposit", "tax_wrapper": "taxable_joint"}])
    wrapper = {"src-1": "taxable_personal", "src-2": "taxable_joint"}
    insert("web_sources_latest", [{"silver_source_id": s, "tax_wrapper": w} for s, w in wrapper.items()])
    as_of = int(dt.datetime(2026, 10, 21, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp())
    # A dollar in each reporting currency.
    per_usd = {"USD": 1.0, "CHF": 0.8}
    held = [("src-1", "acct-1", "cash:USD", "deposit", "cash", "USD", 12000, True, None, 240, 240, 11000, []),
            ("src-1", "acct-1", "isin:XX01", "bond", "fixed_income", "USD", 8000, True, 5.0, 800, 400, 8000, []),
            ("src-2", "acct-2", "cash:CHF", "deposit", "cash", "CHF", 10000, True, None, 150, 150, 1000, ["thin"]),
            ("src-2", "acct-2", "loan:1", "liability", "real_estate", "CHF", -20000, False, 2.0, None, 0, -20000, [])]
    insert("report_yield_positions", [
        {"computed_at": 0, "as_of": as_of, "currency": ccy, "silver_source_id": src,
         "account_external_id": acct, "position_key": key, "kind": kind, "asset_class": cls,
         "tax_wrapper": wrapper[src],
         "holding_currency": hc, "value": v * k, "weighs": w, "implied_pct": imp,
         "income_12m": None if inc is None else inc * k, "received_12m": rec * k, "mean_value": mean * k,
         "tags": ["stated", *tags]}
        for src, acct, key, kind, cls, hc, v, w, imp, inc, rec, mean, tags in held for ccy, k in per_usd.items()])
    fx = {"USD": {"fx_USD": 1.0, "fx_CHF": 0.8}, "CHF": {"fx_USD": 1.25, "fx_CHF": 1.0}}
    parts = []
    for rule in ("cash", "idle"):
        for m in range(37):
            base = {"computed_at": 0, "rule": rule, "month": m, "month_start": _month_start(m), "month_only": False,
                    "basis": "stated", "fixed": 0.0, "principal": 0.0, "spread": 0.0, "roll_constant": 0.0,
                    "roll_forward": 0.0, "roll_principal": 0.0}
            parts.append({**base, **fx["USD"], "silver_source_id": "src-1", "account_external_id": "acct-1",
                          "position_key": "cash:USD", "holding_currency": "USD", "type": "interest",
                          "principal": 12000.0, "spread": -1.0})
            if m % 6 == 2:
                parts.append({**base, **fx["USD"], "silver_source_id": "src-1", "account_external_id": "acct-1",
                              "position_key": "isin:XX01", "holding_currency": "USD", "type": "coupons",
                              "basis": "declared", "fixed": 400.0, "day": _month_start(m) + dt.timedelta(days=14),
                              "withholding_pct": 15.0})
            if rule == "cash" or m <= 5:
                parts.append({**base, **fx["CHF"], "silver_source_id": "src-2", "account_external_id": "acct-2",
                              "position_key": "cash:CHF", "holding_currency": "CHF", "type": "interest",
                              "principal": 8000.0})
            if m >= 1:
                parts.append({**base, **fx["CHF"], "silver_source_id": "src-2", "account_external_id": "acct-2",
                              "position_key": "income:rent", "holding_currency": "CHF", "type": "rent",
                              "basis": "realized", "fixed": 100.0, "day": _month_start(m)})
    insert("report_yield_parts", parts)
    insert("report_yield_rates", [{"computed_at": 0, "currency": c, "month": m, "path": path, "rate_pct": r}
                                  for m in range(37)
                                  for c, path, r in (("USD", "constant", 3.0), ("USD", "forward", 3.0 + 0.1 * m),
                                                     ("CHF", "constant", 1.5), ("CHF", "forward", 1.5))])
    received = [("src-1", "acct-1", "cash:USD", dt.date(2025, 3, 15), "interest", 50.0, None),
                ("src-1", "acct-1", "isin:SOLD", dt.date(2025, 6, 15), "dividends", 300.0, None),
                ("src-1", "acct-1", "isin:XX01", dt.date(2026, 2, 15), "coupons", 400.0, None),
                ("src-2", "acct-2", "income:rent", dt.date(2026, 5, 1), "rent", 125.0, None),
                ("src-1", "acct-1", "isin:SOLD", dt.date(2026, 7, 15), "dividends", 200.0, 30.0),
                ("src-1", "acct-1", "isin:SOLD", dt.date(2024, 3, 15), "dividends", 80.0, None)]
    insert("report_yield_received", [
        {"computed_at": 0, "currency": ccy, "silver_source_id": src, "account_external_id": acct,
         "position_key": key, "day": day, "type": typ, "value": v * k,
         "withheld": None if w is None else w * k}
        for src, acct, key, day, typ, v, w in received for ccy, k in per_usd.items()])
    # The income lines: those received, and wages, which no holding pays.
    detailed = {"interest": ("INCOME_INTEREST_EARNED", "Interest"), "coupons": ("INCOME_INTEREST_EARNED", "Interest"),
                "dividends": ("INCOME_DIVIDENDS", "Dividends"), "rent": ("INCOME_RENTAL", "Rent"),
                "salary": ("INCOME_SALARY", "Salary")}
    label = {"src-1": "Brokerage (src-1 brokerage)", "src-2": "Savings (src-2 deposit)"}
    insert("web_income_lines", [
        {"occurred_at": dt.datetime(day.year, day.month, day.day, 9), "silver_source_id": src,
         "account_external_id": acct, "account_label": label[src], "tax_wrapper": wrapper[src],
         "income_detailed": detailed[typ][0], "income_label": detailed[typ][1],
         **{f"value_{c.lower()}": v * per_usd.get(c, 1.0) for c in sqlkit.REPORTING_CURRENCIES}}
        for src, acct, _key, day, typ, v, _w in
        [*received, ("src-1", "acct-1", None, dt.date(2026, 9, 25), "salary", 1000.0, None)]])
    # The run-rate of the pool's income lines: 200 a month of
    # earnings into src-1 and 10 of other receipts into src-2. The cash
    # flow projection's other_income, the statement's figure, holds a
    # reimbursement besides, which no income line holds.
    insert("report_cashflow_plan", [
        {"computed_at": 0, "currency": ccy, "month": m, "month_start": _month_start(m), "part": part,
         "class": cls, "silver_source_id": src, "account_external_id": acct, "value": v * k, "quality": "trailing"}
        for m in range(1, 37) for ccy, k in per_usd.items()
        for part, cls, src, acct, v in (("pool_income", "earnings", "src-1", "acct-1", 200.0),
                                        ("pool_income", "other_receipts", "src-2", "acct-2", 10.0),
                                        ("other_income", "earnings", "src-1", "acct-1", 200.0),
                                        ("other_income", "other_receipts", "src-2", "acct-2", 17.0))])

    def at(day):
        return int(dt.datetime(day.year, day.month, day.day, 9, tzinfo=dt.timezone.utc).timestamp())
    insert("serving_transactions", [
        {"silver_source_id": "src-1", "account_external_id": "acct-1", "occurred_at": at(day), "kind": kind,
         "net_amount": v, **{f"value_{c.lower()}": v * per_usd.get(c, 1.0) for c in sqlkit.REPORTING_CURRENCIES}}
        for day, kind, v in ((dt.date(2024, 3, 15), "tax", -12.0), (dt.date(2025, 6, 15), "tax", -45.0),
                             (dt.date(2026, 7, 15), "tax", -25.0),
                             (dt.date(2026, 8, 1), "tax", 5.0), (dt.date(2026, 8, 1), "fee", -7.0))])
    return db


if duckdb is not None:
    _db = _book()

    def _run(name, **values):
        """Card `name`'s rows on the book, its tags at `values`."""
        return _db.execute(_render(CARDS[name][2], values)).fetchall()

    def _one(name, **values):
        return _run(name, **values)[0][0]

    def _near(a, b):
        return a is not None and abs(a - b) < 1e-9

    # The bridge cards on invented rows, two months.
    def _bridge_db():
        db = duckdb.connect()
        db.execute("CREATE TABLE web_bridge (month_end TIMESTAMP, currency TEXT, end_day BIGINT, "
                   "start_net_worth DECIMAL(24,2), end_net_worth DECIMAL(24,2), net_saved DECIMAL(24,2), "
                   "onboarded DECIMAL(24,2), gain DECIMAL(24,2))")
        db.execute("INSERT INTO web_bridge VALUES "
                   "(TIMESTAMP '2025-01-31', 'USD', 1, 1000, 1100, 50, 0, 50), "
                   "(TIMESTAMP '2025-02-28', 'USD', 2, 1100, 900, -300, 150, -50), "
                   "(TIMESTAMP '2025-02-28', 'CHF', 2, 9, 9, 0, 0, 0)")
        return db

    def _bridge(name):
        return _bridge_db().execute(_render(CARDS[name][2], {"currency": "USD"})).fetchall()

    check("the walk's steps sum the months",
          [(r[1], r[2]) for r in _bridge("Why net worth moved")]
          == [("Net saved", -250), ("Tracking changes", 150), ("Investment gain", 0)])
    check("...the figures are the first start and the last end",
          (_bridge("Net worth at start")[0][0], _bridge("Net worth at end")[0][0]) == (1000, 900))
    check("...on the twin the start reads 100, the end and the steps shares of it",
          (_bridge("Net worth at start (privacy)")[0][0], _bridge("Net worth at end (privacy)")[0][0]) == (100, 90)
          and [r[2] for r in _bridge("Why net worth moved (privacy)")] == [-0.25, 0.15, 0])
    _z = _bridge_db()
    _z.execute("UPDATE web_bridge SET onboarded = 0")
    check("...and tracking changes leaves the walk at zero",
          [r[1] for r in _z.execute(_render(CARDS["Why net worth moved"][2], {"currency": "USD"})).fetchall()]
          == ["Net saved", "Investment gain"])
    _m = _bridge("Saved and gained by month")
    check("the months keep their signs and the change adds up",
          [r[1:] for r in _m] == [(50, 0, 50, 100), (-300, 150, -50, -200)])
    _mt = _bridge("Saved and gained by month (privacy)")
    check("...on the twin each is a share of its own month's start",
          abs(_mt[0][4] - 10) < 1e-9 and abs(_mt[1][1] - (-300 * 100 / 1100)) < 1e-9, _mt)

    # The income yield: months 1..12 pay 12 x 20 on the USD cash (12,000
    # x (3.00 - 1.00) / 1200), two coupons of 400 and 12 x 12.50 on the
    # CHF cash (8,000 x 1.50 / 1200 CHF at 1.25): 1,190 over the 30,000
    # the assets are worth, the mortgage left out.
    for _args, _want in (({}, 1190.0 / 300),
                         # Forward over 24 months: the USD cash earns
                         # 20 + m in month m, 780 in all; four coupons
                         # 1,600; the CHF cash 300: 2,680 x 12 / 24.
                         ({"rates": "forward", "horizon": "24"}, 2680.0 * 12 / 24 / 300)):
        _got = _one("Income yield", **_args)
        check(f"the income yield under {_args or 'the defaults'} is the book's", _near(_got, _want), (_got, _want))
    for _args, _want in (({}, 1190.0),
                         # 100bp lower: the USD cash earns 10 a month,
                         # the CHF cash 8,000 x 0.50 / 1200 x 1.25.
                         ({"shift": -100}, 120 + 800 + 50.0),
                         # Idle: the CHF cash earns in months 1 to 5 only.
                         ({"maturing": "idle"}, 240 + 800 + 62.5),
                         # In francs: the dollar parts at 0.8.
                         ({"currency": "CHF"}, 192 + 640 + 120.0)):
        _got = _one("Projected income", **_args)
        check(f"the projected income under {_args or 'the defaults'} is the book's", _near(_got, _want),
              (_got, _want))
    # One percent more on the floating principal over 24 months: 12,000
    # / 1200 x 24 in dollars, 8,000 / 1200 x 24 x 1.25 in francs.
    _sens = dict(_run("Income sensitivity to rates", horizon="24"))
    check("the sensitivity over 24 months is each currency's floating principal at one percent",
          _near(_sens.get("USD"), 240.0) and _near(_sens.get("CHF"), 200.0), _sens)
    # 200bp lower, the franc cash's 1.50 would earn -0.50: it floors at
    # zero. The dollar cash earns 3.00 - 1.00 - 2.00 = 0. So the twelve
    # months pay the two coupons alone, and a point more lifts the franc
    # cash only half a point above the floor: 8,000 x 0.50 / 1200 x 12 x
    # 1.25, the dollar cash a full point: 12,000 / 1200 x 12.
    _got = _one("Projected income", shift=-200)
    check("200bp lower, the franc cash earns zero, not a charge", _near(_got, 800.0), (_got, 800.0))
    _sens = dict(_run("Income sensitivity to rates", shift=-200))
    check("...and a point more lifts it half a point above the floor",
          _near(_sens.get("USD"), 120.0) and _near(_sens.get("CHF"), 50.0), _sens)
    # A part's income on its own, as yield.Part.Income's test reads it: a
    # roll at a quarter point (half a point forward), a loan at half a
    # point, a fixed coupon; the month's benchmark is 0.50.
    def _part(rates, shift, **fields):
        cols = {"fixed": 0, "principal": 0, "spread": 0, "roll_constant": 0, "roll_forward": 0,
                "roll_principal": 0, **fields}
        sql = sqlkit.part_income(str(shift)).replace("{{rates}}", f"'{rates}'")
        return _db.execute("SELECT " + sql + " FROM (SELECT " +
                           ", ".join(f"{v}::DOUBLE AS {k}" for k, v in cols.items()) +
                           ") p, (SELECT 0.5::DOUBLE AS rate_pct) rt").fetchone()[0]
    _roll = {"roll_constant": 100000 * 0.25 / 1200, "roll_forward": 100000 * 0.5 / 1200, "roll_principal": 100000}
    for _what, _args, _fields, _want in (
            ("a roll at its rate", ("constant", 0), _roll, 100000 * 0.25 / 1200),
            ("a roll 100bp higher", ("constant", 100), _roll, 100000 * 1.25 / 1200),
            ("a roll 100bp lower", ("constant", -100), _roll, 0.0),
            ("a roll on the forward path 40bp lower", ("forward", -40), _roll, 100000 * 0.1 / 1200),
            ("a loan 100bp lower", ("constant", -100), {"principal": -100000}, 0.0),
            ("a loan at its rate", ("constant", 0), {"principal": -100000}, -100000 * 0.5 / 1200),
            ("a fixed coupon 500bp lower", ("constant", -500), {"fixed": 50}, 50.0)):
        _got = _part(*_args, **_fields)
        check(f"{_what} earns as yield.Part.Income gives it", _near(_got, _want), (_got, _want))
    # The implied yield weighs the assets: the bond's 5.00, not the
    # mortgage's 2.00.
    check("the implied yield weighs the assets alone", _near(_one("Implied yield"), 5.0), _one("Implied yield"))
    # The realized yield pools the assets: 240 + 400 + 150 over 11,000 +
    # 8,000 + 1,000, in either currency. The cash alone is 390 over
    # 12,000. The second source's one asset is thin, and the card, which
    # sees no days, still pools it: 150 over 1,000. The mortgage alone is
    # no asset: nothing received over its debt reads zero, not -0.
    for _args, _want in (({}, 3.95), ({"currency": "CHF"}, 3.95), ({"asset_class": ["cash"]}, 3.25),
                         ({"source": ["src-2"]}, 15.0), ({"asset_class": ["real_estate"]}, 0.0)):
        _got = _one("Realized yield", **_args)
        check(f"the realized yield under {_args or 'the defaults'} pools the holdings",
              _near(_got, _want) and math.copysign(1, _got) > 0, (_got, _want))
    check("...as the yields over time read it",
          [r[3] for r in _run("Yields over time")] == [_one("Realized yield")], _run("Yields over time"))
    # What was received over the Time range, every day received without
    # one: 80 in 2024, 50 + 300 in 2025, 400 + 125 + 200 in 2026. What is
    # expected over the Horizon, the rest of October and the twelve
    # months after it: 13 x 20 on the dollar cash, the coupons of December
    # and June, 13 x 12.50 on the franc cash and twelve months of rent at
    # 125; over 24 months 25 x 20, four coupons, 25 x 12.50 and 24 x 125.
    _y24, _y25, _y26, _y27 = (("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31"),
                              ("2026-01-01", "2026-12-31"), ("2027-01-01", "2027-12-31"))
    # Every other line: the wages of 1,000 in September 2026. The
    # run-rate: 210 a month over the horizon's months, and all of it in
    # October, which has received no other line yet.
    _received = 80 + 350 + 725.0
    _lines = _received + 1000.0
    _exp12, _exp24 = 260 + 800 + 162.5 + 1500, 500 + 1600 + 312.5 + 3000
    _rest = 10 / 31
    _rr12, _rr24 = 210 * 13, 210 * 25
    _e12, _e24 = _exp12 + _rr12, _exp24 + _rr24
    for _args, _want in (({}, _lines + _e12), ({"time_range": _y24}, 80 + _e12),
                         ({"time_range": _y25}, 350 + _e12), ({"time_range": _y26}, 1725 + _e12),
                         ({"time_range": _y27}, _e12), ({"time_range": _y26, "horizon": "24"}, 1725 + _e24)):
        _got = _one("Income in the window", **_args)
        check(f"the income under {_args or 'the defaults'} is every line the Time range received and what "
              "the Horizon expects, the run-rate among it", _near(_got, _want), (_got, _want))
    check("...which is Net income and the income expected",
          _near(_one("Income in the window"), _one("Net income") + _one("Income expected"))
          and _near(_one("Income received"), _one("Net income")),
          (_one("Income in the window"), _one("Net income"), _one("Income expected")))
    check("the received tiles count every line the Time range received, before last year too",
          _near(_one("Income received"), _lines) and _near(_one("Income received", time_range=_y26), 1725.0)
          and _near(_one("Holdings' dividends received", time_range=_y26), 200.0)
          and _near(_one("Holdings' interest received", time_range=_y25), 50.0)
          and _near(_one("Holdings' dividends received", time_range=_y24), 80.0)
          and _near(_one("Income received", time_range=_y27), 0.0))
    check("the expected tiles count what the Horizon expects, the holdings' and the run-rate",
          _near(_one("Income expected"), _e12) and _near(_one("Income expected", horizon="24"), _e24)
          and _near(_one("Holdings' interest expected"), 260 + 800 + 162.5)
          and _near(_one("Holdings' dividends expected"), 0.0))
    # The days received run from the first, 15 March 2024, to 21 October
    # 2026: 17/31 of March, 30 months, and 21/31 of October. The horizon
    # adds 12 and the 10/31 of October left: 43 and 17/31 months. Over
    # 2026 the days received count 9 and 21/31: 22 months.
    _all_months = 43 + 17 / 31
    check("the monthly average divides by the months the days received and the horizon cover",
          _near(_one("Monthly average income"), (_lines + _e12) / _all_months)
          and _near(_one("Monthly average income", time_range=_y26), (1725 + _e12) / 22)
          and _near(_one("Monthly average income", time_range=_y26, horizon="24"), (1725 + _e24) / 34))
    # Withheld: the tax src-1 booked, 12, 45 and 25, not the 30 the table
    # would withhold from the dividend received; and 15% of the two
    # coupons expected. The second source withholds nothing at all.
    check("the withholding counts the tax booked over the Time range and the table's over the Horizon",
          _near(_one("Withholding"), 82 + 120.0) and _near(_one("Withholding", time_range=_y26), 25 + 120.0)
          and _near(_one("Withholding", time_range=_y24), 12 + 120.0)
          and _near(_one("Withholding", time_range=_y27, horizon="24"), 240.0), _one("Withholding"))
    check("...the Account picker keeping an account's tax, the Currency picker its value",
          _near(_one("Withholding", account=["Brokerage (src-1 brokerage)"]), 202.0)
          and _one("Withholding", account=["Savings (src-2 deposit)"]) == 0
          and _near(_one("Withholding", currency="CHF"), 0.8 * 202.0),
          (_one("Withholding", account=["Savings (src-2 deposit)"]), _one("Withholding", currency="CHF")))
    # Every income line received, the wages of 1,000 among them, and the
    # income expected, less the tax: the income in the window less what
    # the Withholding tile takes.
    check("...and the income after it every line received and the income expected, less that tax",
          _near(_one("Income after withholding"), _lines + _e12 - 202.0)
          and _near(_one("Income after withholding"), _one("Income in the window") - _one("Withholding"))
          and _near(_one("Income after withholding", time_range=_y26), 1725 + _e12 - 145.0)
          and _near(_one("Income after withholding (privacy)"), 100 * (_lines + _e12 - 202) / (_lines + _e12))
          and _near(_one("Withholding (privacy)"), 100 * 202 / (_lines + _e12)),
          (_one("Income after withholding"), _one("Withholding (privacy)")))
    # The Type picker lists the income lines' labels; the holdings' cards
    # read the types a label maps to, and wages none.
    _ty = {"Salary": ["Salary"], "Interest": ["Interest"], "Dividends": ["Dividends"]}
    check("the Type picker reaches the holdings' cards through the types its labels map to",
          _one("Income received", type=_ty["Interest"]) == 450
          and _near(_one("Income expected", type=_ty["Interest"]), 260 + 800 + 162.5)
          and _one("Income received", type=_ty["Dividends"]) == 580
          and _one("Income expected", type=_ty["Dividends"]) == 0
          and _near(_one("Income received", type=_ty["Interest"] + _ty["Dividends"]), 1030.0),
          [_one("Income received", type=v) for v in _ty.values()])
    _salary_bands = {s for _m, s, _v in _run("Received and expected by month", type=_ty["Salary"])}
    check("...a label of the other lines selecting those lines and their class's run-rate alone, and the "
          "withholding not narrowed",
          _near(_one("Income received", type=_ty["Salary"]), 1000.0)
          and _near(_one("Income expected", type=_ty["Salary"]), 200 * 13)
          and _near(_one("Income in the window", type=_ty["Salary"]), 1000 + 200 * 13)
          and all(_one(n, type=_ty["Salary"]) == 0 for n in ("Holdings' interest received",
                                                              "Holdings' dividends expected"))
          and _salary_bands == {"salary and earnings (received)", "salary and earnings (expected, run-rate)"}
          and _run("Expected payments", type=_ty["Salary"]) == []
          and _near(_one("Withholding", type=_ty["Salary"]), 202.0),
          _salary_bands)
    # src-1 is taxable, src-2 a joint taxable account.
    _tw = {w: [w] for w in ("taxable_personal", "taxable_joint")}
    check("the Tax wrapper picker keeps an account's rows on every view a card reads",
          _near(_one("Income in the window", tax_wrapper=_tw["taxable_joint"]), 1787.5 + 10 * 13)
          and _near(_one("Income in the window", tax_wrapper=_tw["taxable_personal"]),
                    1030 + 1000 + 260 + 800 + 200 * 13)
          and _one("Withholding", tax_wrapper=_tw["taxable_joint"]) == 0
          and _near(_one("Withholding", tax_wrapper=_tw["taxable_personal"]), 202.0)
          and _near(_one("Income after withholding", tax_wrapper=_tw["taxable_joint"]), 1787.5 + 10 * 13)
          and _near(_one("Income after withholding", tax_wrapper=_tw["taxable_personal"]),
                    1030 + 1000 + 260 + 800 + 200 * 13 - 202.0)
          and len(_run("Received and expected by position", tax_wrapper=_tw["taxable_joint"])) == 4,
          [_one("Income in the window", tax_wrapper=v) for v in _tw.values()])
    _salary_rows = _run("Received and expected by position", type=_ty["Salary"])
    check("...and with a Type picked the positions table lists the holdings that pay it, a wage under its "
          "account by its class",
          [(r[1], r[3]) for r in _salary_rows] == [("Brokerage (src-1 brokerage)", "salary and earnings")]
          and [r[2] for r in _run("Received and expected by position (privacy)", type=_ty["Salary"])]
          == ["salary and earnings"]
          and sorted(r[3] for r in _run("Received and expected by position", type=_ty["Interest"]))
          == ["cash:CHF", "cash:USD", "isin:XX01"], _run("Received and expected by position", type=_ty["Interest"]))
    # A position its bank names by a property: every twin that lists it
    # prints the product alone, and a click on that name still lists it.
    _db.execute("BEGIN")
    _db.execute("UPDATE report_yield_positions SET name = ?, duration = 5 WHERE position_key = 'isin:XX01'",
                [ADDRESS_NAME])
    _shown = [_run("Received and expected by position (privacy)"), _run("Expected payments (privacy)"),
              _db.execute(_render(CARDS["Yield against duration (privacy)"][2], {})).fetchall()]
    _base = _run("Received and expected by position")
    _clicked = _run("Expected payments (privacy)", position="Sample Loan")
    _db.execute("ROLLBACK")
    check("a twin's position name drops the address, the product name kept",
          "Invented" not in str(_shown) and "Nowhere" not in str(_shown)
          and all("Sample Loan" in str(rows) for rows in _shown), _shown)
    check("...and the base card keeps it",
          ADDRESS_NAME in str(_base), _base)
    check("...and the twin's calendar takes the name the twin shows", bool(_clicked), _clicked)

    def _name_book():
        """The two table cards' views, each with a position named by a
        property and one named plainly."""
        db = duckdb.connect()
        db.execute("CREATE TABLE web_positions_history (as_of_day DATE, symbol TEXT, name TEXT, asset_class TEXT,"
                   " vehicle TEXT, line_key TEXT, silver_source_id TEXT, tax_wrapper TEXT, value_usd DOUBLE,"
                   " value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE)")
        db.execute("CREATE TABLE web_history_calendar (as_of_day DATE, history_day DATE)")
        db.execute("INSERT INTO web_history_calendar VALUES (DATE '2026-10-21', DATE '2026-10-21')")
        db.execute("CREATE TABLE benchmark_exposure (benchmark TEXT, dimension TEXT, bucket TEXT, label TEXT, lei TEXT,"
                   " share_pct DOUBLE)")
        db.execute("CREATE TABLE web_position_sizes (symbol TEXT, name TEXT, asset_class TEXT, vehicle TEXT, size TEXT)")
        db.execute("CREATE TABLE web_exposure_securities (as_of_day DATE, currency TEXT, security TEXT, name TEXT,"
                   " ticker TEXT, asset_class TEXT, class_weight DOUBLE, sector TEXT, sector_weight DOUBLE,"
                   " country TEXT, country_weight DOUBLE, market_cap DOUBLE, size TEXT, value DOUBLE,"
                   " direct_value DOUBLE, via_funds_value DOUBLE, funds TEXT[], silver_source_id TEXT,"
                   " tax_wrapper TEXT, benchmark_share DOUBLE)")
        db.execute("INSERT INTO web_exposure_securities VALUES (DATE '2026-10-21', 'USD', 'holding:s:lot-1', 'Sample Lot',"
                   " NULL, 'private_equity', 1, NULL, 1, NULL, 1, NULL, NULL, 50, 50, 0, [], 's', 'taxable_joint', NULL)")
        for key, name in (("a", ADDRESS_NAME), ("b", "Sample Fund")):
            db.execute("INSERT INTO web_positions_history VALUES (DATE '2026-10-21', NULL, ?, 'real_estate', 'loan', ?,"
                       " 's', 'taxable_joint', -100, -80, -90, -70)", [name, key])
            db.execute("INSERT INTO web_exposure_securities VALUES (DATE '2026-10-21', 'USD', ?, ?, NULL, 'debt', 1,"
                       " NULL, 1, NULL, 1, NULL, NULL, 100, 100, 0, [], 's', 'taxable_joint', NULL)", ["isin:" + key, name])
        return db

    _names = _name_book()
    _tables = {n: _names.execute(_render(CARDS[n][2], {})).fetchall()
               for n in ("Top 100 positions (privacy)", "Top securities (privacy)")}
    check("the table twins drop it too",
          "Invented" not in str(_tables) and "Nowhere" not in str(_tables)
          and all("Sample Loan" in str(r) and "Sample Fund" in str(r) for r in _tables.values()), _tables)
    check("a holding's own key reads (unnamed) on the securities twin, and its name shows",
          ("(unnamed)", "Sample Lot") in [tuple(r[:2]) for r in _tables["Top securities (privacy)"]]
          and "holding:" not in str(_tables), _tables["Top securities (privacy)"])
    check("the engine's example drops to its product",
          _names.execute(f"SELECT {sqlkit.twin_name('?')}", [ADDRESS_NAME]).fetchone()[0] == "Sample Loan"
          and _names.execute(f"SELECT {sqlkit.twin_name('?')}", ["Sample Fund, 1234 Nowhere"]).fetchone()[0]
          == "Sample Fund, 1234 Nowhere"
          and _names.execute(f"SELECT {sqlkit.twin_name('NULL')}").fetchone()[0] is None)
    # A wage line older than every day the received figures cover, and
    # tax booked on an account with no income line: with no Time range
    # the one counts as Net income counts it, and a tax wrapper reaches
    # the other through its account.
    _db.execute("BEGIN")
    _db.execute("INSERT INTO web_income_lines (occurred_at, silver_source_id, account_external_id, account_label, tax_wrapper,"
                " income_detailed, income_label, value_usd, value_chf) VALUES (TIMESTAMP '2020-06-01 09:00', 'src-1',"
                " 'acct-1', 'Brokerage (src-1 brokerage)', 'taxable_personal', 'INCOME_SALARY', 'Salary', 500, 400)")
    _db.execute("INSERT INTO accounts (silver_source_id, account_external_id, display_name, account_kind, tax_wrapper)"
                " VALUES ('src-2', 'acct-3', 'Current', 'deposit', 'taxable_joint')")
    _db.execute("INSERT INTO serving_transactions (silver_source_id, account_external_id, occurred_at, kind,"
                " net_amount, value_usd, value_chf, value_eur, value_gbp) VALUES ('src-2', 'acct-3', "
                f"{int(dt.datetime(2026, 4, 1, 9, tzinfo=dt.timezone.utc).timestamp())}, 'tax', -9, -9, -7.2, -9, -9)")
    _old = (_one("Income after withholding", time_range=None), _one("Withholding", tax_wrapper=_tw["taxable_joint"]),
            _one("Withholding", tax_wrapper=list(_tw)), _one("Withholding"))
    _db.execute("ROLLBACK")
    check("with no Time range the income after withholding counts every line, as Net income does, and the tax "
          "booked on an account with no income line follows its account's wrapper",
          _near(_old[0], _lines + 500 + _e12 - 211.0) and _near(_old[1], 9.0)
          and _near(_old[2], _old[3]) and _near(_old[3], 211.0), _old)
    # An older wage, and a refund of tax: a range over the wage's year
    # reaches it, as the days start at the first income line, June 2020,
    # so the year counts seven months; the
    # refund's label keeps its class's run-rate, other receipts; the
    # Account picker keeps an account's run-rate.
    _db.execute("BEGIN")
    _db.execute("INSERT INTO web_income_lines (occurred_at, silver_source_id, account_external_id, account_label, tax_wrapper,"
                " income_detailed, income_label, value_usd, value_chf) VALUES"
                " (TIMESTAMP '2020-06-01 09:00', 'src-1', 'acct-1', 'Brokerage (src-1 brokerage)', 'taxable_personal',"
                " 'INCOME_SALARY', 'Salary', 500, 400),"
                " (TIMESTAMP '2026-04-01 09:00', 'src-2', 'acct-2', 'Savings (src-2 deposit)', 'taxable_joint',"
                " 'INCOME_TAX_REFUND', 'Tax refund', 40, 32)")
    _far = (_one("Income received", time_range=("2020-01-01", "2020-12-31")),
            _one("Monthly average income", time_range=("2020-01-01", "2020-12-31"), horizon="12"),
            _one("Income expected", type=["Tax refund"]), _one("Income received", type=["Tax refund"]))
    _db.execute("ROLLBACK")
    check("a range before the first holding's income reaches the older lines, and a label of the other "
          "receipts keeps their run-rate alone",
          _near(_far[0], 500.0) and _near(_far[1], (500 + _e12) / (7 + 12 + _rest))
          and _near(_far[2], 10 * 13) and _near(_far[3], 40.0), _far)
    check("...and the Account picker keeps an account's run-rate",
          _near(_one("Income expected", account=["Savings (src-2 deposit)"]), 162.5 + 1500 + 10 * 13)
          and _near(_one("Income expected", account=["Brokerage (src-1 brokerage)"]),
                    260 + 800 + 200 * 13),
          [_one("Income expected", account=[a]) for a in ("Savings (src-2 deposit)", "Brokerage (src-1 brokerage)")])
    check("where nothing is withheld, the withholding tiles read 0, not null",
          _one("Withholding", source=["src-2"]) == 0 and _one("Withholding (privacy)", source=["src-2"]) == 0
          and _near(_one("Income after withholding", source=["src-2"]), 1787.5 + 10 * 13)
          and _near(_one("Income after withholding (privacy)", source=["src-2"]), 100.0))
    # A twin's share of nothing reads 0, as the base figure does.
    _scalars = [n for n in _in_all if CARDS[n][0] == "scalar"]
    _nulls = [(n, a) for n in _scalars for a in ({}, {"source": ["src-2"]}, {"time_range": _y27})
              if _one(n, **a) is None]
    check("no headline figure reads null, at the defaults, for one source, or over days not yet come",
          len(_scalars) == 20 and not _nulls, _nulls)
    check("...the twin's received figures reading 0 where nothing was received",
          all(_one(n + p.PRIVACY_SUFFIX, time_range=_y27) == 0
              for n in ("Income received", "Holdings' interest received", "Holdings' dividends received")))
    # With no yield report there is no day received: the holdings'
    # received figures read 0, every other line counts with no Time range
    # picked, the run-rate has no rest of a month, and the monthly average
    # divides by the horizon alone.
    _db.execute("BEGIN")
    _db.execute("DELETE FROM report_yield_positions")
    _empty = {n: _one(n) for n in _scalars}
    _db.execute("ROLLBACK")
    check("with no yield report no figure reads null, and the average is the horizon's",
          not [n for n, v in _empty.items() if v is None] and _empty["Holdings' interest received"] == 0
          and _near(_empty["Income received"], 1000.0)
          and _near(_empty["Income in the window"], 1000 + _exp12 + 210 * 12)
          and _near(_empty["Monthly average income"], (1000 + _exp12 + 210 * 12) / 12), _empty)
    # The second source's: its rent received, its cash's 162.50 and
    # twelve months of rent expected.
    check("the Source picker keeps a source's received and expected rows",
          _near(_one("Income in the window", source=["src-2"]), 1787.5 + 10 * 13),
          _one("Income in the window", source=["src-2"]))
    _accounts = _run("Received and expected by account")
    check("the accounts table splits each account's received and expected income",
          [(r[0], round(r[1], 6), round(r[2], 6), round(r[3], 6)) for r in _accounts]
          == [("Brokerage (src-1 brokerage)", 2030.0, round(1060 + 200 * 13, 6),
               round(3090 + 200 * 13, 6)),
              ("Savings (src-2 deposit)", 125.0, round(1662.5 + 10 * 13, 6),
               round(1787.5 + 10 * 13, 6))], _accounts)
    _months = {(m.date().isoformat(), s): v for m, s, v in _run("Received and expected by month")}
    check("the by-month chart's bands are the Time range's received and the Horizon's expected",
          _near(sum(_months.values()), _lines + _e12)
          and _near(_months.get(("2026-09-01", "salary and earnings (received)")), 1000.0)
          and _near(_months.get(("2026-10-01", "salary and earnings (expected, run-rate)")), 200.0)
          and _near(_months.get(("2026-11-01", "other receipts (expected, run-rate)")), 10.0)
          and _near(_months.get(("2026-12-01", "coupons (expected)")), 400.0)
          and _near(_months.get(("2026-02-01", "coupons (received)")), 400.0)
          and _near(_months.get(("2024-03-01", "dividends (received)")), 80.0)
          and _near(_months.get(("2026-10-01", "interest (expected)")), 32.5)
          and ("2027-11-01", "interest (expected)") not in _months, _months)
    # The current month expects a run-rate's monthly figure less what its
    # class and account received so far, never below 0: before the pay
    # day all 200, after a wage of 150 the 50 left, after 250 nothing. A
    # wage on another account leaves it alone, and next month expects 200.
    _october = ("2026-10-01", "salary and earnings (expected, run-rate)")
    _paid = []
    for _wage in (None, ("2", 150), ("1", 150), ("1", 100)):
        if _wage:
            _db.execute("INSERT INTO web_income_lines (occurred_at, silver_source_id, account_external_id, account_label,"
                        " tax_wrapper, income_detailed, income_label, value_usd, value_chf) VALUES"
                        f" (TIMESTAMP '2026-10-{10 + len(_paid)} 09:00', 'src-{_wage[0]}', 'acct-{_wage[0]}', 'x',"
                        f" 'taxable_personal', 'INCOME_SALARY', 'Salary', {_wage[1]}, {_wage[1] * 0.8})")
        _m = {(m.date().isoformat(), s): v for m, s, v in _run("Received and expected by month")}
        _paid.append((_m.get(_october, 0.0), _m.get(("2026-11-01", _october[1]))))
    _db.execute("DELETE FROM web_income_lines WHERE occurred_at >= TIMESTAMP '2026-10-01'")
    check("this month's run-rate is its figure less what its class and account received, never below 0",
          [round(a, 6) for a, _ in _paid] == [200.0, 200.0, 50.0, 0.0]
          and all(_near(b, 200.0) for _, b in _paid), _paid)
    # An account outside the pool carries its run-rate as outside_income
    # (web_cashflow_plan): the Income cards read it beside the pool's.
    _db.execute("BEGIN")
    _db.execute("INSERT INTO report_cashflow_plan (computed_at, currency, month, month_start, part, class,"
                " silver_source_id, account_external_id, value, quality)"
                " SELECT 0, currency, month, month_start, 'outside_income', 'benefits', silver_source_id,"
                " account_external_id, value / 2, quality FROM report_cashflow_plan"
                " WHERE part = 'pool_income' AND class = 'other_receipts'")
    _outside = (_one("Income expected"), _one("Income in the window", source=["src-2"]))
    # The same class on both parts, an account whose wrapper changed in
    # the look-back: one figure of 300 a month, less this month's wage
    # once, also with a Time range that ends before it.
    _db.execute("INSERT INTO report_cashflow_plan (computed_at, currency, month, month_start, part, class,"
                " silver_source_id, account_external_id, value, quality)"
                " SELECT 0, currency, month, month_start, 'outside_income', class, silver_source_id,"
                " account_external_id, value / 2, quality FROM report_cashflow_plan"
                " WHERE part = 'pool_income' AND class = 'earnings'")
    _db.execute("INSERT INTO web_income_lines (occurred_at, silver_source_id, account_external_id, account_label,"
                " tax_wrapper, income_detailed, income_label, value_usd, value_chf) VALUES"
                " (TIMESTAMP '2026-10-15 09:00', 'src-1', 'acct-1', 'x', 'taxable_personal', 'INCOME_SALARY',"
                " 'Salary', 250, 200)")
    _both = [{(m.date().isoformat(), s): v for m, s, v in _run("Received and expected by month", **a)}.get(_october)
             for a in ({}, {"time_range": _y25})]
    _db.execute("ROLLBACK")
    check("...and an account outside the pool has its run-rate beside the pool's",
          _near(_outside[0], _e12 + 5 * 13) and _near(_outside[1], 1787.5 + 15 * 13), _outside)
    check("...an account with both parts expects its one figure less this month's lines once, whatever the range",
          all(_near(v, 50.0) for v in _both), _both)
    _months26 = {(m.date().isoformat(), s) for m, s, _v in _run("Received and expected by month", time_range=_y26)}
    check("...the received ones moving with the Time range",
          ("2025-06-01", "dividends (received)") not in _months26
          and ("2026-02-01", "coupons (received)") in _months26)
    # The twins divide by the biggest month: September 2026's wages of
    # 1,000. (Each of the horizon's months pays 32.50 and the run-rate's
    # 210, months 2 and 8 the coupon of 400 too, each month but October
    # the rent of 125: December and June 767.50.) The projected income's
    # biggest month is the holdings' own.
    check("the twins divide by the biggest month",
          _near(_one("Projected income (privacy)"), 100 * 1190 / 12 / 432.5)
          and _near(_one("Monthly average income (privacy)"), 100 * (_lines + _e12) / _all_months / 1000)
          and all(_near(v, 100 * _months[(m.date().isoformat(), s)] / 1000)
                  for m, s, v in _run("Received and expected by month (privacy)")),
          (_one("Projected income (privacy)"), _one("Monthly average income (privacy)")))
    # The bond of 8,000 received 400 over the 31 months and 7/31 of days
    # received and expects 800 over the horizon's 12 and 10/31: each a
    # yield per year on its value.
    _bond = [r for r in _run("Received and expected by position (privacy)") if r[1] is None and r[2] == "(unnamed)"
             and r[3] is not None and _near(r[3], 100 * 8000 / 30000)]
    check("the positions twin gives each position's income as a yield on its value",
          len(_bond) == 1 and _near(_bond[0][4], 100 * 400 * 12 / (_all_months - 12 - 10 / 31) / 8000)
          and _near(_bond[0][5], 100 * 800 * 12 / (12 + 10 / 31) / 8000)
          and _near(_bond[0][6], 100 * 1200 * 12 / _all_months / 8000), _bond)
    _names = {r[2] for r in _run("Received and expected by position (privacy)")}
    check("the positions twin keeps a cash or income key and hides a holding's own",
          {"cash:USD", "cash:CHF", "income:rent", "(unnamed)"} <= _names and "isin:SOLD" not in _names, _names)
    check("...where the money card reads the key",
          "isin:SOLD" in {r[3] for r in _run("Received and expected by position")})
    # A click on a twin cell sets the Position picker to the name shown:
    # a cash balance's key, or (unnamed) for the bond, whose key is its own.
    _picked = {k: {r[2] for r in _run("Expected payments (privacy)", position=k)}
               for k in ("cash:USD", "(unnamed)")}
    check("the twin's calendar lists the payments of the name a click picks",
          _picked == {"cash:USD": {"cash:USD"}, "(unnamed)": {"(unnamed)"}}, _picked)
    check("...where the money card's calendar knows no (unnamed)",
          not _run("Expected payments", position="(unnamed)") and _run("Expected payments", position="isin:XX01"))

    section("the Exposure bucket cards' SQL, run on an invented book")

    # The credit rating card on a book of 4,000 debt and cash beside 800
    # of stocks, today, in each of two sources: AAA 600, BBB 2,000,
    # unrated 199.9999 and cash 1,000 in the one, a B line of 0.0001 in
    # the other. Each bucket is a share of the 3,800 of debt and cash, so
    # the bars sum to 100; the B line, under a hundredth of a percent of
    # it, is left out of them.
    _db.execute("DELETE FROM report_exposure_debt")
    _today = _db.execute("SELECT max(as_of) FROM report_yield_positions").fetchone()[0]
    for _src, _bucket, _v in (("src-1", "AAA", 600.0), ("src-1", "BBB", 2000.0), ("src-1", "unrated", 199.9999),
                              ("src-1", "cash", 1000.0), ("src-2", "B", 0.0001), ("src-1", "(none)", 800.0)):
        _db.execute("INSERT INTO report_exposure_debt VALUES (0, 'USD', ?, ?, NULL, 'credit', ?, FALSE, ?)",
                    [_today, _src, _bucket, _v])
    _credit_rows = _run(_credit)
    _shares = {r[0]: r[-1] for r in _credit_rows}
    check("the credit bars are each bucket's share of the debt and cash, summing to 100",
          list(_shares) == ["AAA", "BBB", "unrated", "cash"]
          and _near(_shares["BBB"], 100 * 2000 / 3800) and abs(sum(_shares.values()) - 100) < exposure.SMALLEST_BAR_PCT
          and [r[-1] for r in _run(p.privacy_name(_credit))] == list(_shares.values()), _credit_rows)
    check("...and a source's own, whose one bucket is the whole of its class",
          [(r[0], r[-1]) for r in _run(_credit, source=["src-2"])] == [("B", 100.0)],
          _run(_credit, source=["src-2"]))
    # An overdraft that outweighs the debt leaves no share of the class,
    # as the CLI's class_share has none: the buckets stay, blank.
    for _bucket, _v in (("AAA", 1000.0), ("cash", -2000.0)):
        _db.execute("INSERT INTO report_exposure_debt VALUES (0, 'USD', ?, 'src-3', NULL, 'credit', ?, FALSE, ?)",
                    [_today, _bucket, _v])
    _over = [(r[0], r[-1]) for r in _run(_credit, source=["src-3"])]
    check("a class that sums to less than nothing gives no bucket a share",
          _over == [("AAA", None), ("cash", None)], _over)
    # The four cards over the book the gold test holds `wealthdb exposure
    # <view>` to (testdata/class_share_book.json): each bar is the class
    # share the command prints, and the bars sum to 100.
    with open(os.path.join(_REPO, "wealthdb", "internal", "gold", "testdata", "class_share_book.json"),
              encoding="utf-8") as _f:
        _share_book = json.load(_f)
    _cards = {"credit": (_credit, "credit"), "maturities": ("Debt by maturity", "maturity"),
              "coupons": ("Debt by coupon kind", "coupon"), "cycles": ("Public equity by cycle", "cycle")}
    check("the class share book holds the four bucket views", set(_share_book) == set(_cards), sorted(_share_book))
    for _view, _rows in _share_book.items():
        for _row in _rows:
            _db.execute("INSERT INTO report_exposure_debt VALUES (0, 'USD', ?, 'src-9', NULL, ?, ?, FALSE, ?)",
                        [_today, _cards[_view][1], _row["bucket"], float(_row["value"])])
    for _view, (_name, _dim) in _cards.items():
        _want = [(r["bucket"], r["class_share"]) for r in _share_book.get(_view, []) if r["bucket"] != "(none)"]
        for _n in (_name, p.privacy_name(_name)):
            _bars = _run(_n, source=["src-9"])
            _got = [(r[0], f"{float(r[-1]):.2f}") for r in _bars]
            check(f"'{_n}' draws the class shares `wealthdb exposure {_view}` prints, summing to 100",
                  bool(_want) and _got == _want and abs(sum(r[-1] for r in _bars) - 100) < 1e-9, (_got, _want))

    section("the Exposure currencies over time, run on an invented frame")

    # Two month ends of a selection in USD, worth 1000 and 2000. At the
    # window's end CHF holds 124.7%, a forward's short USD leg -30%, JPY
    # 5%, EUR 0.7% and GBP -0.4%; SEK, held at the first, is gone. A currency
    # keeps its band where its share at the end is 1% or more either way:
    # CHF, USD and JPY. EUR, GBP and SEK fold into `other`, which comes
    # first, the top of the stack; the bands follow by the magnitude of
    # their share, the largest last, on the axis. The base card plots the
    # values, its twin the shares.
    _fx = duckdb.connect()
    _fx.execute("CREATE TABLE web_exposure (as_of_day DATE, currency TEXT, silver_source_id TEXT,"
                " tax_wrapper TEXT, asset_class TEXT, exposure_currency TEXT, value DOUBLE)")
    for _day, _ccy, _v in (("2026-08-31", "CHF", 800.0), ("2026-08-31", "USD", 100.0), ("2026-08-31", "SEK", 40.0),
                           ("2026-08-31", "JPY", 60.0), ("2026-09-30", "CHF", 2494.0), ("2026-09-30", "USD", -600.0),
                           ("2026-09-30", "JPY", 100.0), ("2026-09-30", "EUR", 14.0), ("2026-09-30", "GBP", -8.0)):
        _fx.execute("INSERT INTO web_exposure VALUES (?, 'USD', 'src-1', 'taxable_personal', 'cash', ?, ?)",
                    [_day, _ccy, _v])
    _fx_cards = {}
    for _n in ("Currencies over time", p.privacy_name("Currencies over time")):
        _bands = _fx.execute(_render(CARDS[_n][2], {"time_range": ["2026-08-01", "2026-09-30"]})).fetchall()
        _by = {(d.isoformat(), c): v for d, c, v in _bands}
        _fx_cards[_n] = (_bands, _by, {d: sum(v for (dd, _c), v in _by.items() if dd == d) for d, _c in _by})
    # The bars at the end, beside a benchmark that holds 60% USD, 30% CHF,
    # 9.5% SEK and 0.5% NOK. A currency over 1% on either side keeps its
    # bars, so SEK does on the benchmark's holding alone; the rest fold on
    # both sides.
    _fx.execute("CREATE TABLE benchmark_exposure (benchmark TEXT, dimension TEXT, bucket TEXT, share_pct DOUBLE)")
    _fx.executemany("INSERT INTO benchmark_exposure VALUES ('Mix', 'currency', ?, ?)",
                    [("USD", 60.0), ("CHF", 30.0), ("SEK", 9.5), ("NOK", 0.5)])
    _fx_at = {"time_range": ["2026-08-01", "2026-09-30"], "benchmark": "Mix"}
    _fx_bars = _fx.execute(_render(CARDS["Exposure by currency (privacy)"][2], _fx_at)).fetchall()
    _fx_none = _fx.execute(_render(CARDS["Exposure by currency (privacy)"][2],
                                   {**_fx_at, "benchmark": "None"})).fetchall()
    _fx.close()
    _fx_side = {(s, c): v for c, s, v in _fx_bars}
    check("a currency over 1% on either side keeps its bars, the rest fold into other on both",
          {c for _s, c in _fx_side} == {"CHF", "USD", "JPY", "SEK", "other"}
          and _near(_fx_side.get(("Portfolio", "other")), 0.3) and _near(_fx_side.get(("Benchmark", "other")), 0.5)
          and ("Portfolio", "SEK") not in _fx_side and _near(_fx_side.get(("Benchmark", "SEK")), 9.5), _fx_bars)
    check("...the household first, largest first, other last, so its order sets the bars'",
          [c for c, s, _v in _fx_bars if s == "Portfolio"] == ["CHF", "JPY", "USD", "other"], _fx_bars)
    check("...and None leaves the household's bars alone, one series, folded on its own shares",
          {s for _c, s, _v in _fx_none} == {"Portfolio"}
          and {c for c, _s, _v in _fx_none} == {"CHF", "USD", "JPY", "other"}, _fx_none)
    _bands, _by, _sums = _fx_cards[p.privacy_name("Currencies over time")]
    check("a currency short 30% at the end keeps its own band, below zero",
          _near(_by.get(("2026-09-30", "USD")), -30.0) and _near(_by.get(("2026-08-31", "USD")), 10.0), _bands)
    check("...one under 1% either way folds into other, as one gone by the end does",
          {c for _d, c, _v in _bands} == {"CHF", "USD", "JPY", "other"}
          and _near(_by.get(("2026-09-30", "other")), 0.3) and _near(_by.get(("2026-08-31", "other")), 4.0), _bands)
    check("...the bands sum to 100 on each day",
          len(_sums) == 2 and all(_near(v, 100.0) for v in _sums.values()), _sums)
    check("...other first, then the bands by the magnitude of their share, the largest last",
          list(dict.fromkeys(c for _d, c, _v in _bands)) == ["other", "JPY", "USD", "CHF"], _bands)
    _vbands, _vby, _vsums = _fx_cards["Currencies over time"]
    check("the base card plots the same bands in money, summing to each day's value",
          set(_vby) == set(_by) and _near(_vsums.get("2026-08-31"), 1000.0)
          and _near(_vsums.get("2026-09-30"), 2000.0), _vsums)
    check("...the short currency below zero and the folded ones in other",
          _near(_vby.get(("2026-09-30", "USD")), -600.0) and _near(_vby.get(("2026-09-30", "other")), 6.0)
          and _near(_vby.get(("2026-08-31", "other")), 40.0), _vbands)
    check("...in the twin's order",
          [r[:2] for r in _vbands] == [r[:2] for r in _bands], _vbands)

    section("the Allocation issuers card's SQL, run on an invented book")

    # Issuer ranks at two month ends and at a refresh this month; the
    # daily history holds every day from August on. The card reads the
    # latest instant on or before the as-of day: the September month end
    # for a day inside October before the refresh, the refresh from its
    # day on, a day after the history included, and nothing for a day
    # before the first instant. The day reaches it through the calendar
    # over the history (web_history_calendar).
    _db.execute("CREATE TABLE serving_global_history (as_of_day BIGINT)")
    _db.execute("INSERT INTO serving_global_history SELECT epoch(d)::BIGINT"
                " FROM range(TIMESTAMP '2026-08-01', TIMESTAMP '2026-10-22', INTERVAL 1 DAY) t(d)")
    _db.execute(_migration_objects(166))
    _db.execute("DELETE FROM report_exposure_issuer_ranks")
    for _at, _who, _v in (("2026-08-31 23:59:59", "Example Alpha", 500.0),
                          ("2026-09-30 23:59:59", "Example Beta", 600.0),
                          ("2026-10-21 12:00:00", "Example Gamma", 700.0)):
        _epoch = int(dt.datetime.fromisoformat(_at).replace(tzinfo=dt.timezone.utc).timestamp())
        for _rank, _name, _value in ((1, _who, _v), (2, "(none)", 100.0)):
            _db.execute("INSERT INTO report_exposure_issuer_ranks VALUES"
                        " (0, 'USD', ?, ?, ?, 'LEI0000000000000000X', ?, 50, 50, 100, 0, 0)",
                        [_epoch, _rank, _name, _value])
    _iss = "Top 100 issuers"

    def _issuers(day, name=_iss):
        return _run(name, as_of_day=(day, day) if day else None)

    check("on a day inside this month before the refresh, the issuers card reads the last month end",
          [r[:3] for r in _issuers("2026-10-15")] == [(1, "Example Beta", 600.0)], _issuers("2026-10-15"))
    check("...on the refresh's day, the refresh",
          [r[1] for r in _issuers("2026-10-21")] == ["Example Gamma"], _issuers("2026-10-21"))
    check("...and on a day after the history, the refresh too",
          [r[1] for r in _issuers("2026-10-25")] == ["Example Gamma"], _issuers("2026-10-25"))
    check("...before the first instant, nothing", _issuers("2026-08-15") == [], _issuers("2026-08-15"))
    check("...opened standalone, the latest day",
          [r[1] for r in _issuers(None)] == ["Example Gamma"], _issuers(None))
    check("...and its twin the same rows, with no value",
          [r[:2] for r in _issuers("2026-10-15", p.privacy_name(_iss))] == [(1, "Example Beta")]
          and len(_issuers("2026-10-15", p.privacy_name(_iss))[0]) == 7)

    section("the Exposure securities card's SQL, run on an invented book")

    # Today a stock in three slices: held directly in src-1 (300, sector
    # and country stated), through one fund in src-2 (200, another
    # country) and through two funds, one of them that one, in src-1
    # (100, no sector); a private holding of 500, named by its own key;
    # and cash of 400. A month end before, a stock of 50 alone. The card
    # sums the stock to one row with its heaviest slice's labels and its
    # two funds, each a share of the 1,500.
    _db.execute(_migration_objects(165))
    _sec_now = int(dt.datetime(2026, 10, 21, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp())
    _sec_sep = int(dt.datetime(2026, 9, 30, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp())
    for _at, _src, _w, _cls, _key, _name, _sector, _country, _v, _direct, _funds in (
            (_sec_now, "src-1", "taxable_personal", "public_equity", "symbol:QSTK", "Example Stock", "technology",
             "US", 300.0, 300.0, []),
            (_sec_now, "src-2", "taxable_joint", "public_equity", "symbol:QSTK", "Example Stock", "technology", "IE",
             200.0, 0.0, ["symbol:QF1"]),
            (_sec_now, "src-1", "taxable_personal", "public_equity", "symbol:QSTK", "Example Stock", None, "US",
             100.0, 0.0, ["symbol:QF1", "symbol:QF2"]),
            (_sec_now, "src-1", "taxable_personal", "private_equity", "holding:src-1:QPRV", "Example Private",
             None, None, 500.0, 500.0, []),
            (_sec_now, "src-1", "taxable_personal", "cash", "cash:USD", None, "cash", None, 400.0, 400.0, []),
            (_sec_sep, "src-1", "taxable_personal", "public_equity", "symbol:QOLD", "Example Old", None, None,
             50.0, 50.0, [])):
        _db.execute("INSERT INTO report_exposure_security_slices VALUES (0, 'USD', ?, ?, ?, ?, ?, ?, NULL, ?, ?,"
                    " ?, ?, ?, 5e10, 'large', ?, ?, ?, ?)",
                    [_at, _src, _w, _cls, _key, _name, _sector, _country, _v, None if _sector is None else _v,
                     None if _country is None else _v, _v, _direct, _v - _direct, _funds])
    _secs = _run(_sec)
    check("the securities card sums a stock's slices to one row, its heaviest slice's labels, its funds once",
          [(r[0], r[4], r[5], r[8], r[9], r[10], r[11], round(r[12], 6)) for r in _secs]
          == [("symbol:QSTK", "technology", "US", 600.0, 300.0, 300.0, 2, 40.0),
              ("holding:src-1:QPRV", None, None, 500.0, 500.0, 0.0, 0, round(100 * 500 / 1500, 6)),
              ("cash:USD", "cash", None, 400.0, 400.0, 0.0, 0, round(100 * 400 / 1500, 6))], _secs)
    _secs2 = _run(_sec, source=["src-2"])
    check("...a source picked, its slice alone, the whole of that selection",
          [(r[0], r[5], r[8], r[12]) for r in _secs2] == [("symbol:QSTK", "IE", 200.0, 100.0)], _secs2)
    _secs_sep = _run(_sec, time_range=("2026-09-01", "2026-09-30"))
    check("...a window that ends before today, its last instant",
          [r[0] for r in _secs_sep] == ["symbol:QOLD"], _secs_sep)
    _twin_secs = _run(p.privacy_name(_sec))
    check("...and its twin the same rows as shares, a holding's own key hidden and its name shown",
          [(r[0], r[1], round(r[8], 6), round(r[11], 6)) for r in _twin_secs]
          == [("symbol:QSTK", "Example Stock", 20.0, 40.0), ("(unnamed)", "Example Private", round(100 * 500 / 1500, 6),
                                                            round(100 * 500 / 1500, 6)),
              ("cash:USD", None, round(100 * 400 / 1500, 6), round(100 * 400 / 1500, 6))], _twin_secs)

    section("the Top 100 positions cards' size column, run on an invented book")

    # One day's positions: a stock on two accounts and one on one, both
    # sized, a stock nothing sizes, a fund, and two accounts' cash in
    # francs. The size joins after the ranking, so a
    # card keeps its rows, order and values; a stock on two lines stays
    # one row, and each account's cash is a row of its own.
    _db.execute("CREATE TABLE web_positions_history (as_of_day DATE, silver_source_id TEXT, tax_wrapper TEXT,"
                " line_key TEXT, symbol TEXT, name TEXT, asset_class TEXT, vehicle TEXT, currency TEXT,"
                " value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE)")
    _db.execute("CREATE TABLE web_position_sizes (symbol TEXT, name TEXT, asset_class TEXT, vehicle TEXT,"
                " size TEXT)")
    for _sym, _veh, _v in (("QBIG", "stock", 400.0), ("QBIG", "stock", 200.0), ("QMID", "stock", 500.0),
                           ("QNOS", "stock", 300.0), ("QFND", "fund", 450.0)):
        _db.execute("INSERT INTO web_positions_history VALUES (DATE '2026-10-21', 'src-1', 'taxable_personal',"
                    " NULL, ?, ?, 'public_equity', ?, 'USD', ?, ?, ?, ?)", [_sym, _sym + " Example", _veh, _v, _v, _v, _v])
    for _key, _v in (("src-1/acct-1", 250.0), ("src-1/acct-2", 100.0)):
        _db.execute("INSERT INTO web_positions_history VALUES (DATE '2026-10-21', 'src-1', 'taxable_personal',"
                    " ?, NULL, 'Cash CHF', 'cash', 'demand_deposit', 'CHF', ?, ?, ?, ?)", [_key, _v, _v, _v, _v])
    _db.execute("INSERT INTO web_position_sizes VALUES ('QBIG', 'QBIG Example', 'public_equity', 'stock', 'large'),"
                " ('QMID', 'QMID Example', 'public_equity', 'stock', 'mid'),"
                " ('QNOS', 'QNOS Example', 'public_equity', 'stock', NULL)")
    _top = [(r[0], r[4], r[5]) for r in _run("Top 100 positions")]
    check("the Top 100 positions card gives a stock its size, a fund none, its ranking and values unchanged",
          _top == [("QBIG", "large", 600.0), ("QMID", "mid", 500.0), ("QFND", None, 450.0), ("QNOS", None, 300.0),
                   (None, None, 250.0), (None, None, 100.0)], _top)
    check("...each account's cash in francs a row of its own, named and classed as cash",
          [r[1:4] for r in _run("Top 100 positions") if r[0] is None]
          == [("Cash CHF", "cash", "demand_deposit")] * 2)
    _top_pct = [(r[0], r[4], round(r[5], 6)) for r in _run(p.privacy_name("Top 100 positions"), vehicle=["stock"])]
    check("...and its twin the shares, the vehicle narrowing the list but not the denominator",
          _top_pct == [("QBIG", "large", round(60000 / 2200, 6)), ("QMID", "mid", round(50000 / 2200, 6)),
                       ("QNOS", None, round(30000 / 2200, 6))], _top_pct)
    # The history ends on 2026-10-21 (the issuers' calendar above). A day
    # after it reads that day's positions, on both cards; a day before
    # the history reads none.
    _late = [(r[0], r[5]) for r in _run("Top 100 positions", as_of_day=("2026-10-25", "2026-10-25"))]
    check("a day after the history reads the positions of its last day",
          _late == [(r[0], r[2]) for r in _top]
          and len(_run(p.privacy_name("Top 100 positions"), as_of_day=("2026-10-25", "2026-10-25"))) == 6, _late)
    check("...and a day before the history none",
          _run("Top 100 positions", as_of_day=("2026-07-15", "2026-07-15")) == [])

    section("the Allocation by currency cards' SQL, run on an invented book")

    # One day's lines by currency: positions and cash in
    # francs and dollars on one source, euros on another. The cards sum
    # every bucket, cash included, largest first; the twin's shares total
    # 100; the Source picker narrows both.
    _db.execute("CREATE TABLE web_currencies_history (as_of_day DATE, silver_source_id TEXT, tax_wrapper TEXT,"
                " asset_class TEXT, currency TEXT, value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE,"
                " value_gbp DOUBLE)")
    for _src, _cls, _cc, _v in (("src-1", "public_equity", "USD", 500.0), ("src-1", "cash", "USD", 100.0),
                                ("src-1", "cash", "CHF", 300.0), ("src-1", "fixed_income", "CHF", 200.0),
                                ("src-2", "cash", "EUR", 150.0)):
        _db.execute("INSERT INTO web_currencies_history VALUES (DATE '2026-10-21', ?, 'taxable_personal', ?, ?,"
                    " ?, ?, ?, ?)", [_src, _cls, _cc, _v, _v, _v, _v])
    _ccy = _run("Allocation by currency")
    check("the currency card sums every line by currency, cash included, largest first",
          _ccy == [("USD", 600.0), ("CHF", 500.0), ("EUR", 150.0)], _ccy)
    _ccy_cash = _run("Allocation by currency", asset_class=["cash"])
    check("...its cash alone under the Asset class picker",
          _ccy_cash == [("CHF", 300.0), ("EUR", 150.0), ("USD", 100.0)], _ccy_cash)
    check("...and the Source picker narrows it",
          _run("Allocation by currency", source=["src-2"]) == [("EUR", 150.0)])
    _ccy_pct = _run(p.privacy_name("Allocation by currency"))
    check("...its twin the same buckets as shares that total 100",
          [r[0] for r in _ccy_pct] == ["USD", "CHF", "EUR"] and _near(sum(r[1] for r in _ccy_pct), 100.0),
          _ccy_pct)

    section("the DV01 card's SQL, run on an invented book")

    # Two curves on one day: the USD curve at 3M and 5Y, the CHF curve at
    # 5Y alone, a liability's negative DV01 netting into it. The rows come
    # tenor by tenor, the USD curve first (the most rate risk), the CHF
    # curve's 3M bar empty.
    _db.execute("DELETE FROM report_yield_buckets")
    _at = int(dt.datetime(2030, 1, 15, tzinfo=dt.timezone.utc).timestamp())
    for _cc, _tenor, _order, _held, _v in (("USD", "3M", 1, "cash", 2.0), ("USD", "5Y", 3, "bonds", 30.0),
                                           ("USD", "5Y", 3, "funds", 10.0), ("CHF", "5Y", 3, "bonds", 12.0),
                                           ("CHF", "5Y", 3, "liabilities", -4.0)):
        _db.execute("INSERT INTO report_yield_buckets VALUES (0, ?, 'USD', 'src-1', 'acct-1', 'k', ?, ?, ?, ?, ?)",
                    [_at, _cc, _tenor, _order, _held, _v])
    _dv01 = _run("DV01 along the curve")
    check("the DV01 bars come tenor by tenor, the most rate risk first, an empty bar where a curve has no tenor",
          [(r[0], r[1], r[2]) for r in _dv01] == [("USD", "3M", 2.0), ("CHF", "3M", None),
                                                  ("USD", "5Y", 40.0), ("CHF", "5Y", 8.0)], _dv01)
    _db.execute("DELETE FROM report_yield_buckets")

    section("the Cash Flow projection cards' SQL, run on an invented book")

    # The book above, and migration 0149's look-back parts: each month in
    # dollars 50 of other income, 910 out (700 consumption, 10 fees, 200
    # taxes), a debt service of 300 that ends after month 18, and 100 paid
    # into a vehicle; in francs the same at 0.8. The bond returns 5,000 of
    # principal in month 3 under every rule. A retirement plan, outside
    # the pool, expects a dividend of 60 dollars each month from the first
    # and returns 1,000 of principal in month 5 under every rule. The parts
    # are of the cash and idle rules alone, so under roll nothing is
    # expected.
    _db.execute("CREATE TABLE cashflow_account_scope (silver_source_id TEXT, account_external_id TEXT, mode TEXT);"
                "CREATE TABLE cashflow_wrapper_sides (tax_wrapper TEXT, side TEXT, class TEXT);"
                "CREATE TABLE account_wrapper_history (silver_source_id TEXT, account_external_id TEXT,"
                " tax_wrapper TEXT, until_at BIGINT);"
                "INSERT INTO cashflow_wrapper_sides VALUES ('roth_ira', 'vehicle', 'retirement');"
                "INSERT INTO accounts (silver_source_id, account_external_id, display_name, account_kind, tax_wrapper)"
                " VALUES ('src-3', 'acct-3', 'Plan', 'brokerage', 'roth_ira');"
                + _latest_definition("account_wrapper_spans")
                + _latest_definition("cashflow_pool_spans")
                + _latest_definition("cashflow_pool_accounts"))
    _db.execute(_migration_objects(149, 169, 172))
    _db.executemany("INSERT INTO report_yield_parts (computed_at, silver_source_id, account_external_id, "
                    "position_key, holding_currency, rule, month, month_start, month_only, type, basis, fixed, "
                    "principal, spread, roll_constant, roll_forward, roll_principal, fx_USD, fx_CHF) "
                    "VALUES (0, 'src-3', 'acct-3', 'isin:XX02', 'USD', ?, ?, ?, FALSE, 'dividends', 'stated', 60, "
                    "0, 0, 0, 0, 0, 1.0, 0.8)",
                    [(r, m, _month_start(m)) for r in ("cash", "idle") for m in range(1, 37)])
    _db.executemany("INSERT INTO report_yield_events (computed_at, silver_source_id, account_external_id, "
                    "position_key, holding_currency, rule, month, day, type, amount, fx_USD, fx_CHF) "
                    "VALUES (0, 'src-3', 'acct-3', 'isin:XX03', 'USD', ?, 5, ?, 'maturity', 1000, 1.0, 0.8)",
                    [(r, _month_start(5) + dt.timedelta(days=9)) for r in ("cash", "idle", "roll")])
    _out = {"consumption": 700.0, "fees": 10.0, "taxes": 200.0, "giving": 0.0, "(uncategorized)": 0.0}
    _db.execute("DELETE FROM report_cashflow_plan")
    _plan_rows = []
    for _ccy, _k in (("USD", 1.0), ("CHF", 0.8)):
        for _m in range(1, 37):
            # The other income's 50 a month, split by class and account
            # as gold 0169 stores it, and the income lines' run-rate: in
            # the pool and a wage on the vehicle's account outside
            # it. No Cash Flow card reads either.
            _parts = [("other_income", "earnings", "src-1", "acct-1", 30.0),
                      ("other_income", "other_receipts", "src-2", "acct-2", 20.0),
                      ("pool_income", "earnings", "src-1", "acct-1", 30.0),
                      ("pool_income", "other_receipts", "src-2", "acct-2", 4.0),
                      ("outside_income", "earnings", "src-3", "acct-3", 900.0),
                      *(("operating_out", c, "", "", v) for c, v in _out.items()),
                      ("debt_service", "", "", "", 300.0 if _m <= 18 else 0.0), ("vehicles", "", "", "", -100.0)]
            _plan_rows += [(_ccy, _m, _month_start(_m), part, cls, src, acct, v * _k, "trailing terms")
                           for part, cls, src, acct, v in _parts]
    _db.executemany("INSERT INTO report_cashflow_plan (computed_at, currency, month, month_start, part, class,"
                    " silver_source_id, account_external_id, value, quality)"
                    " VALUES (0, ?, ?, ?, ?, ?, ?, ?, ?, ?)", _plan_rows)
    _db.executemany("INSERT INTO report_yield_events (computed_at, silver_source_id, account_external_id, "
                    "position_key, holding_currency, rule, month, day, type, amount, fx_USD, fx_CHF) "
                    "VALUES (0, 'src-1', 'acct-1', 'isin:XX01', 'USD', ?, 3, ?, 'maturity', 5000, 1.0, 0.8)",
                    [(r, _month_start(3) + dt.timedelta(days=14)) for r in ("cash", "idle", "roll")])

    def _plan(name="Cash flow projection", **values):
        """The projection table's rows on the book, by month index."""
        return {k + 1: r for k, r in enumerate(_run(name, **values))}

    # Each month the pool expects 20 on the dollar cash, 12.50 on the
    # franc cash and 125 of rent, months 2 and 8 the coupon of 400 too:
    # 2,690 over twelve months, and the projected dividends 720 more. Month
    # 3's net is 157.50 + 5,000 + 50 - 910 - 300 - 100.
    _t = _plan()
    check("the projection lists the Horizon's months from the one after this",
          len(_t) == 12 and _t[1][0].date() == _month_start(1) and _t[12][0].date() == _month_start(12), _t.get(1))
    check("...each part as `wealthdb cashflow projection` reads it, and the quality",
          all(_near(a, b) for a, b in zip(_t[3][1:9], (157.5, 5000, 60, 50, 910, 300, -100, 3897.5), strict=True))
          and _near(_t[2][1], 557.5) and _near(_t[2][8], -702.5) and _t[3][9] == "projected trailing terms",
          (_t[2], _t[3]))
    check("...the vehicles' income and principal apart from the pool's, out of the net",
          _near(_t[5][3], 1060) and _t[5][2] == 0
          and _near(_t[5][8], _t[5][1] + 50 - 910 - 300 - 100), _t[5])
    # The pickers move the figures: the Horizon's months, the rates, the
    # shift, the rule and the currency.
    _t24 = _plan(horizon="24")
    check("the Horizon sets the months, the debt service ending where its terms do",
          len(_t24) == 24 and _near(_t24[18][6], 300) and _t24[19][6] == 0, (_t24[18], _t24[19]))
    check("the Rate path and the Shift move the investment income",
          _near(_plan(rates="forward")[1][1], 21 + 12.5 + 125)
          and _near(_plan(shift=-100)[1][1], 10 + 8000 * 0.5 / 1200 * 1.25 + 125))
    _troll = _plan(maturing="roll")
    check("under roll the principal shows but buys its successor, out of the net",
          _troll[3][1] == 0 and _near(_troll[3][2], 5000) and _near(_troll[3][8], 50 - 910 - 300 - 100)
          and _troll[1][3] == 0 and _near(_troll[5][3], 1000), (_troll[3], _troll[5]))
    check("the Currency picks the parts' rate and the look-back's own rows",
          all(_near(a, 0.8 * b) for a, b in zip(_plan(currency="CHF")[3][1:9], _t[3][1:9], strict=True)))
    # The chart's bars sum to its net line, the outflows below the axis;
    # the vehicles' income is a line of its own.
    _bars = _run("Cash flow projection by month")
    check("the chart's bars stack to the net, the outflows negative",
          len(_bars) == 12 and all(_near(sum(r[1:7]), r[7]) for r in _bars)
          and _near(_bars[2][5], -910) and _near(_bars[2][6], -300) and _near(_bars[2][3], 5000)
          and _near(_bars[4][8], 1060), (_bars[2], _bars[4]))
    check("...and under roll draw no principal",
          all(r[3] == 0 and _near(sum(r[1:7]), r[7]) for r in _run("Cash flow projection by month", maturing="roll")))
    # The twins divide by the 3,410 the twelve months expect, the projected
    # dividends included, and blank where nothing is expected.
    _tw = _plan("Cash flow projection (privacy)")
    check("the twin's figures are shares of the horizon's expected income",
          _near(_tw[3][5], 100 * 910 / 3410) and _near(_tw[3][8], 100 * 3897.5 / 3410)
          and _near(sum(r[1] + r[3] for r in _tw.values()), 100 * (3410 + 1000) / 3410)
          and _tw[3][9] == "projected trailing terms", _tw[3])
    check("...the chart's alike",
          all(_near(a, 100 * b / 3410) for ra, rb in zip(_run("Cash flow projection by month (privacy)"), _bars, strict=True)
              for a, b in zip(ra[1:], rb[1:], strict=True)))
    check("...and blank where the horizon expects no income",
          all(v is None for r in _plan("Cash flow projection (privacy)", maturing="roll").values() for v in r[1:9]))
    # The Wealth Overview's figure of the projection is the table's net,
    # summed over the Horizon; the twin's that net as a share of the
    # 3,410 the twelve months expect.
    _net = sum(r[8] for r in _t.values())
    check("the projected net cash flow is the projection's net over the Horizon",
          _near(_run("Projected net cash flow")[0][0], _net), (_run("Projected net cash flow"), _net))
    check("...under roll too",
          _near(_run("Projected net cash flow", maturing="roll")[0][0],
                sum(r[8] for r in _plan(maturing="roll").values())))
    check("...and its twin the share of the horizon's expected income",
          _near(_run("Projected net cash flow (privacy)")[0][0], 100 * _net / 3410))

    section("the Wealth Overview's new figures, run on an invented book")

    # The asset classes on two days: each day's classes as shares of
    # that day's total, the largest at the latest day first in the
    # stack's order, which puts it at the bottom.
    _db.execute("CREATE TABLE web_asset_classes_history (as_of_day DATE, silver_source_id TEXT, tax_wrapper TEXT,"
                " asset_class TEXT, value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE)")
    for _day, _cls, _v in (("2026-09-30", "public_equity", 600.0), ("2026-09-30", "cash", 400.0),
                           ("2026-10-21", "public_equity", 900.0), ("2026-10-21", "cash", 300.0),
                           ("2026-10-21", "real_estate", -200.0)):
        _db.execute("INSERT INTO web_asset_classes_history VALUES (?, 'src-1', 'taxable_personal', ?, ?, ?, ?, ?)",
                    [_day, _cls, _v, _v * 0.8, _v, _v])
    # Beside a benchmark a bar is the same total in its mix: 1,000 at 70%
    # and 30%. Under None the card has its two columns and no series.
    _db.execute("INSERT INTO benchmark_exposure VALUES ('Mix', 'asset_class', 'public_equity', NULL, NULL, 70.0),"
                " ('Mix', 'asset_class', 'fixed_income', NULL, NULL, 30.0)")
    _al = _db.execute(_render(CARDS["Allocation by asset class"][2], {"benchmark": "Mix"}))
    _cols, _rows = [c[0] for c in _al.description], _al.fetchall()
    check("the allocation bars set the benchmark's mix of the same total beside the household's",
          _cols == ["asset_class", "value", "series"]
          and {(c, round(v, 6), s) for c, v, s in _rows if s == "Mix"}
          == {("public_equity", 700.0, "Mix"), ("fixed_income", 300.0, "Mix")}
          and all(s == "Portfolio" for *_x, s in _rows[:3]), (_cols, _rows))
    _al = _db.execute(_render(CARDS["Allocation by asset class"][2], {}))
    check("...and under None they are the household's bars, with no series column",
          [c[0] for c in _al.description] == ["asset_class", "value"] and len(_al.fetchall()) == 3)
    _al = _db.execute(_render(CARDS["Allocation by asset class (privacy)"][2], {"benchmark": "Mix"})).fetchall()
    check("...the twin sets share beside share",
          {(c, round(v, 6)) for c, v, s in _al if s == "Mix"} == {("public_equity", 70.0), ("fixed_income", 30.0)}, _al)

    def _mix_rows(name, **values):
        return [r for r in _db.execute(_render(CARDS[name][2], {"benchmark": "Mix", **values})).fetchall()
                if r[-1] == "Mix"]
    check("...a picked asset class shows no benchmark: a whole mix stands beside a whole allocation only",
          all(_mix_rows(n, asset_class=["cash"]) == [] and _mix_rows(n, asset_class=["public_equity", "cash"]) == []
              for n in ("Allocation by asset class", "Allocation by asset class (privacy)",
                        "Allocation by currency", "Allocation by currency (privacy)"))
          and len(_mix_rows("Allocation by asset class", tax_wrapper=["taxable_personal"])) == 2)
    _db.execute("INSERT INTO web_asset_classes_history VALUES ('2026-10-21', 'src-2', 'taxable_joint', 'real_estate',"
                " -500, -400, -500, -500)")
    check("...nor does a view whose total is not above zero, which no mix scales to",
          _mix_rows("Allocation by asset class", source=["src-2"]) == []
          and _mix_rows("Allocation by asset class (privacy)", source=["src-2"]) == []
          and len(_mix_rows("Allocation by asset class", source=["src-1"])) == 2)
    _db.execute("DELETE FROM web_asset_classes_history WHERE silver_source_id = 'src-2'")
    _mix = [(str(d), c, round(v, 6)) for d, c, v in _run("Asset class mix over time")]
    check("the asset class mix is each day's classes as shares of its total, the smallest at the end first",
          _mix == [("2026-10-21", "real_estate", -20.0), ("2026-09-30", "cash", 40.0), ("2026-10-21", "cash", 30.0),
                   ("2026-09-30", "public_equity", 60.0), ("2026-10-21", "public_equity", 90.0)], _mix)
    _mix = [(str(d), c, round(v, 6)) for d, c, v in _run("Asset class mix over time", asset_class=["cash", "real_estate"])]
    check("...narrowed to two classes, their shares of the two, which sum to 100",
          _mix == [("2026-10-21", "real_estate", -200.0), ("2026-09-30", "cash", 100.0), ("2026-10-21", "cash", 300.0)],
          _mix)
    _mix = _run("Asset class mix over time", time_range=("2026-09-01", "2026-09-30"))
    check("...and the Time range keeps its days", {str(r[0]) for r in _mix} == {"2026-09-30"}, _mix)
    # A day whose classes cancel to float noise has no mix to show.
    for _cls, _v in (("public_equity", 0.1), ("cash", 0.2), ("real_estate", -0.3)):
        _db.execute("INSERT INTO web_asset_classes_history VALUES ('2026-08-31', 'src-1', 'taxable_personal', ?, ?, ?, ?, ?)",
                    [_cls, _v, _v, _v, _v])
    _mix = _run("Asset class mix over time")
    check("...and a day whose classes cancel shows nothing", "2026-08-31" not in {str(r[0]) for r in _mix}, _mix)
    # Nor does a day whose classes sum below zero: its shares would flip
    # every band's sign.
    for _cls, _v in (("public_equity", 100.0), ("real_estate", -400.0)):
        _db.execute("INSERT INTO web_asset_classes_history VALUES ('2026-07-31', 'src-1', 'taxable_personal', ?, ?, ?, ?, ?)",
                    [_cls, _v, _v, _v, _v])
    _mix = _run("Asset class mix over time")
    check("...nor a day whose classes sum below zero",
          {str(r[0]) for r in _mix} == {"2026-09-30", "2026-10-21"}, _mix)
    _db.execute("DELETE FROM web_asset_classes_history WHERE as_of_day IN (DATE '2026-08-31', DATE '2026-07-31')")
    check("...stacked, not normalized, so a negative band draws, with shares shown as percent",
          VIZ["Asset class mix over time"].get("stackable.stack_type") == "stacked"
          and VIZ["Asset class mix over time"].get("legend.is_reversed") is False
          and VIZ["Asset class mix over time"]["column_settings"]['["name","share_pct"]'] == {"suffix": "%"},
          VIZ["Asset class mix over time"])

    # The year-to-date returns read the summary since 1 January of this
    # year, in the chosen currency, and return the year a click passes on.
    _db.execute("CREATE TABLE report_returns (grain TEXT, granularity TEXT, currency TEXT,"
                " window_from_year INTEGER, twr DOUBLE, mwr DOUBLE)")
    _year = dt.date.today().year
    _db.executemany("INSERT INTO report_returns VALUES ('global', 'total', ?, ?, ?, ?)",
                    [("USD", _year, 0.05, 0.04), ("CHF", _year, 0.03, 0.02), ("USD", _year - 1, 0.20, 0.10)])
    _db.execute("INSERT INTO report_returns VALUES ('sources', 'total', 'USD', ?, 0.9, 0.9)", [_year])
    check("the year-to-date returns read this year's global summary in the chosen currency",
          _run("Return year to date (TWR)") == [(0.05, _year)] and _run("Return year to date (MWR)") == [(0.04, _year)]
          and _run("Return year to date (TWR)", currency="CHF") == [(0.03, _year)],
          (_run("Return year to date (TWR)"), _run("Return year to date (MWR)")))
    _db.execute("DELETE FROM report_returns WHERE window_from_year = ? AND currency = 'USD'", [_year])
    check("...and last year's where no refresh has read this one yet",
          _run("Return year to date (TWR)") == [(0.20, _year - 1)], _run("Return year to date (TWR)"))

    # The Returns tiles and the cumulative line on a book of their own:
    # the whole portfolio and two sources, windows since 2024 and 2025,
    # all ending on 30 June 2025, and a benchmark over the same windows.
    _rt = duckdb.connect()
    _end = int(dt.datetime(2025, 6, 30, tzinfo=dt.timezone.utc).timestamp())
    _rt.execute("CREATE TABLE report_returns (grain TEXT, granularity TEXT, is_summary BOOLEAN, currency TEXT,"
                " silver_source_id TEXT, window_from_year INTEGER, end_day BIGINT, twr DOUBLE,"
                " twr_annualized DOUBLE, mwr DOUBLE)")
    _rt.executemany("INSERT INTO report_returns VALUES (?, 'total', TRUE, ?, ?, ?, ?, ?, ?, ?)", [
        ("global", "USD", None, 2024, _end, 0.25, 0.12, 0.24), ("global", "CHF", None, 2024, _end, 0.20, 0.10, 0.19),
        ("global", "USD", None, 2025, _end, 0.10, None, 0.09),
        ("sources", "USD", "src-a", 2024, _end, -0.29, -0.16, -0.27),
        ("sources", "USD", "src-b", 2024, _end, 0.40, 0.18, 0.41),
        ("sources", "USD", "src-a", 2025, _end, -0.15, None, -0.13),
        ("sources", "USD", "src-b", 2025, _end, 0.30, None, 0.31)])
    _rt.execute("CREATE TABLE benchmark_returns (benchmark TEXT, currency TEXT, granularity TEXT,"
                " window_from_year INTEGER, period TEXT, start_day BIGINT, end_day BIGINT, twr DOUBLE,"
                " twr_annualized DOUBLE, excess DOUBLE, excess_annualized DOUBLE, mwr DOUBLE, portfolio_mwr DOUBLE,"
                " quality TEXT)")
    _rt.executemany("INSERT INTO benchmark_returns VALUES ('Mix', 'USD', 'total', ?, 'total', 0, ?, ?, NULL,"
                    " 0.05, NULL, 0.2, 0.24, '')", [(2024, _end, 0.20), (2025, _end, 0.05)])
    _rt.execute("CREATE TABLE benchmark_mwr (benchmark TEXT, currency TEXT, window_from_year INTEGER, series TEXT,"
                " end_day BIGINT, value DOUBLE, mwr DOUBLE, quality TEXT)")
    _rt.execute("INSERT INTO benchmark_mwr VALUES ('Mix', 'USD', 2024, 'portfolio', ?, 100, 0.1, '')", [_end])

    def _rr(name, **values):
        return _rt.execute(_render(CARDS[name][2], {"currency": ["USD"], "start_year": 2024, "benchmark": "Mix",
                                                    **values})).fetchall()

    check("a Return tile reads the whole portfolio with no source picked, in the picked currency",
          _rr("Return (TWR)") == [(0.25,)] and _rr("Return (MWR)") == [(0.24,)]
          and _rr("Annualized return (TWR)") == [(0.12,)]
          and _rr("Return (TWR)", currency=["CHF"]) == [(0.20,)]
          and _rr("Return (TWR)", start_year=2025) == [(0.10,)], _rr("Return (TWR)"))
    check("...the picked source's with one source picked",
          _rr("Return (TWR)", source_ff=["src-a"]) == [(-0.29,)] and _rr("Return (MWR)", source_ff=["src-a"]) == [(-0.27,)]
          and _rr("Annualized return (TWR)", source_ff=["src-b"]) == [(0.18,)], _rr("Return (TWR)", source_ff=["src-a"]))
    check("...and none with several picked, which no stored row answers",
          _rr("Return (TWR)", source_ff=["src-a", "src-b"]) == [(None,)], _rr("Return (TWR)", source_ff=["src-a", "src-b"]))
    check("...each one figure that the Source picker reaches",
          all("source_ff" in CARDS[n][2]["native"]["template-tags"] and _output_columns(sql_of(CARDS[n][2])) == ["max"]
              for n in ("Return (TWR)", "Return (MWR)", "Annualized return (TWR)")))
    check("a whole-portfolio benchmark figure and line read nothing while a source is picked",
          _rr("Excess return (TWR)") == [(5.0,)] and _rr("Excess return (TWR)", source_ff=["src-a"]) == []
          and _rr("Benchmark return (MWR)", source_ff=["src-a"]) == []
          and len(_rr("Money-weighted return over time")) == 1
          and _rr("Money-weighted return over time", source_ff=["src-a"]) == [], _rr("Excess return (TWR)"))
    check("...while the benchmark's own return stays",
          _rr("Benchmark return (TWR)", source_ff=["src-a"]) == [(0.20,)], _rr("Benchmark return (TWR)", source_ff=["src-a"]))
    _cum = {(s, str(d)): round(v, 6) for s, d, v in _rr("Cumulative return (TWR)", source_ff=["src-a"])}
    check("the cumulative line starts at 0, steps to each year's start and ends on the window's day "
          "with the Return tile's figure",
          _cum == {("src-a", "2024-01-01"): 0.0, ("src-a", "2025-01-01"): round(0.71 / 0.85 - 1, 6),
                   ("src-a", "2025-06-30"): -0.29,
                   (sqlkit.ALL_SOURCES_SERIES, "2024-01-01"): 0.0,
                   (sqlkit.ALL_SOURCES_SERIES, "2025-01-01"): round(1.25 / 1.10 - 1, 6),
                   (sqlkit.ALL_SOURCES_SERIES, "2025-06-30"): 0.25,
                   (sqlkit.BENCHMARK_SERIES, "2024-01-01"): 0.0,
                   (sqlkit.BENCHMARK_SERIES, "2025-01-01"): round(1.20 / 1.05 - 1, 6),
                   (sqlkit.BENCHMARK_SERIES, "2025-06-30"): 0.20}, _cum)
    check("...and with no benchmark picked, no benchmark point",
          all(s != sqlkit.BENCHMARK_SERIES for s, _d, _v in _rr("Cumulative return (TWR)", benchmark="None")))
    # In euros, a total loss in 2024, exact and off by float dust: the
    # windows from before it leave nothing to divide by. The benchmark's
    # first window is 2024, where the whole portfolio has no level.
    _rt.executemany("INSERT INTO report_returns VALUES (?, 'total', TRUE, 'EUR', ?, ?, ?, ?, NULL, NULL)", [
        (g, s, y, _end, t) for g, s, t24 in (("sources", "src-l", -1.0), ("sources", "src-d", -1.0 + 1e-12),
                                             ("global", None, -1.0))
        for y, t in ((2023, t24), (2024, t24), (2025, 0.10))])
    _rt.execute("INSERT INTO benchmark_returns SELECT * REPLACE ('EUR' AS currency) FROM benchmark_returns")
    _lost = _rr("Cumulative return (TWR)", currency=["EUR"], start_year=2023)
    check("a window that lost everything has no point, its line ends at -100%, and the benchmark's starts at 0",
          {(s, str(d)): round(v, 6) for s, d, v in _lost if s != sqlkit.BENCHMARK_SERIES}
          == {(s, d): -1.0 for s in ("src-l", "src-d", sqlkit.ALL_SOURCES_SERIES)
              for d in ("2025-01-01", "2025-06-30")}
          and [round(v, 6) for s, _d, v in _lost if s == sqlkit.BENCHMARK_SERIES]
          == [0.0, round(1.20 / 1.05 - 1, 6), 0.20], _lost)

    # A benchmark's figures: its window of the start year, in the picked
    # currency. Under None, no row.
    _mar, _jun = 1711843200, 1719705600   # the ends of March and June 2024
    _db.execute("INSERT INTO benchmark_returns (benchmark, currency, granularity, window_from_year, period, start_day,"
                " end_day, twr, portfolio_twr, excess, mwr, portfolio_mwr, quality) VALUES"
                " ('Mix', 'USD', 'total', 2024, 'total', ?, ?, 0.0525, 0.0405, -0.012, 0.06, 0.045, ''),"
                " ('Mix', 'CHF', 'total', 2024, 'total', ?, ?, 0.0725, 0.1025, 0.03, NULL, NULL, ''),"
                " ('Mix', 'USD', 'total', 2023, 'total', ?, ?, NULL, 0.01, NULL, NULL, NULL, 'benchmark_gap'),"
                " ('Mix', 'USD', 'total', 2025, 'total', ?, ?, NULL, NULL, NULL, NULL, NULL, 'benchmark_no_overlap')",
                [_mar, _jun, _mar, _jun, _mar, _jun, _jun + 86400, _jun])
    _db.execute("INSERT INTO report_returns VALUES ('global', 'total', 'CHF', 2024, 0, 0), "
                "('global', 'total', 'USD', 2024, 0, 0)")
    _fig = {"benchmark": "Mix", "start_year": 2024, "currency": ["USD"]}
    check("a benchmark's figure reads its window in the picked currency",
          _run("Benchmark return (TWR)", **_fig) == [(0.0525,)]
          and _run("Benchmark return (TWR)", **{**_fig, "currency": ["CHF"]}) == [(0.0725,)],
          _run("Benchmark return (TWR)", **_fig))
    check("...the excess in percentage points",
          _near(_one("Excess return (TWR)", **_fig), -1.2), _run("Excess return (TWR)", **_fig))
    check("...the money-weighted one the portfolio's less the same money's in the benchmark",
          _near(_one("Excess return (MWR)", **_fig), -1.5), _run("Excess return (MWR)", **_fig))
    check("...a window with no return has a row with no figure",
          _run("Benchmark return (TWR)", **{**_fig, "start_year": 2023}) == [(None,)]
          and _run("Excess return (TWR)", **{**_fig, "start_year": 2025}) == [(None,)],
          _run("Benchmark return (TWR)", **{**_fig, "start_year": 2023}))
    check("...and None reads no row",
          _run("Benchmark return (TWR)", **{**_fig, "benchmark": "None"}) == []
          and _run("Excess return (MWR)", **{**_fig, "benchmark": "None"}) == [])
    # A period tile's series, tied on every day: a benchmark and two sources
    # with one month in common, read in either order of insertion.
    _ties = [("src-b", 100), ("src-a", 100), ("src-b", 200), ("src-a", 200)]

    def _period_rows(order):
        tied = duckdb.connect()
        tied.execute("CREATE TABLE report_returns (grain TEXT, granularity TEXT, is_summary BOOLEAN, currency TEXT,"
                     " silver_source_id TEXT, end_day BIGINT, twr DOUBLE);"
                     "CREATE TABLE benchmark_returns (benchmark TEXT, currency TEXT, granularity TEXT, end_day BIGINT,"
                     " twr DOUBLE)")
        tied.execute("INSERT INTO benchmark_returns VALUES ('Mix', 'USD', 'monthly', 100, 0.1)")
        for src, day in order:
            tied.execute("INSERT INTO report_returns VALUES ('sources', 'monthly', FALSE, 'USD', ?, ?, 0.1)", [src, day])
        tied.execute("INSERT INTO report_returns VALUES ('global', 'monthly', FALSE, 'USD', NULL, 100, 0.1)")
        return [(r[0], r[1].timestamp()) for r in tied.execute(_render(
            CARDS["Monthly returns (TWR)"][2], {"benchmark": "Mix", "start_year": 0, "currency": ["USD"]})).fetchall()]
    _tied = _period_rows(_ties)
    check("a period tile sorts tied rows by source, whatever order they come in, the benchmark last",
          [s for s, _ in _tied] == ["(all sources)", "src-a", "src-b", "src-a", "src-b", sqlkit.BENCHMARK_SERIES]
          and _tied == _period_rows(_ties[::-1]), _tied)
    _db.execute("DELETE FROM report_returns WHERE twr = 0 AND window_from_year = 2024")
    _db.execute("INSERT INTO benchmark_mwr VALUES ('Mix', 'USD', 2024, 'portfolio', 0, 200, NULL, ''),"
                " ('Mix', 'USD', 2024, 'portfolio', 86400, 220, 0.1, ''),"
                " ('Mix', 'USD', 2024, 'benchmark', 0, 200, NULL, ''),"
                " ('Mix', 'USD', 2024, 'benchmark', 86400, 250, 0.2, '')")
    _db.execute("INSERT INTO report_returns VALUES ('global', 'total', 'USD', 2024, 0, 0)")
    check("the value chart's two sides start level; its twin reads each from 100",
          [(s, v) for _d, s, v in _run("Value against the benchmark", **_fig)]
          == [("Benchmark", 200.0), ("Benchmark", 250.0), ("Portfolio", 200.0), ("Portfolio", 220.0)]
          and [(s, round(v, 6)) for _d, s, v in _run("Value against the benchmark (privacy)", **_fig)]
          == [("Benchmark", 100.0), ("Benchmark", 125.0), ("Portfolio", 100.0), ("Portfolio", 110.0)],
          _run("Value against the benchmark (privacy)", **_fig))
    check("a month with no money-weighted return stays a gap in the line",
          [(s, v) for _d, s, v in _run("Money-weighted return over time", **_fig)]
          == [("Benchmark", None), ("Benchmark", 0.2), ("Portfolio", None), ("Portfolio", 0.1)]
          and VIZ["Money-weighted return over time"]["line.missing"] == "none"
          and VIZ["Money-weighted return over time"]["graph.x_axis.scale"] == "ordinal")
    check("a benchmark's own Returns tiles say the Source picker does not reach them; "
          "the whole-portfolio ones take it, to hide",
          all("source_ff" not in CARDS[n][2]["native"]["template-tags"]
              for n in ("Benchmark return (TWR)", "Benchmark annualized return (TWR)"))
          and all("source_ff" in CARDS[n][2]["native"]["template-tags"]
                  for n in ("Benchmark return (MWR)", "Excess return (TWR)", "Excess return (MWR)",
                            "Excess annualized return (TWR)", "Money-weighted return over time",
                            "Value against the benchmark", "Value against the benchmark (privacy)")))
    _db.execute("DELETE FROM report_returns WHERE twr = 0 AND window_from_year = 2024")

    # The gains twins: each gain over the cost basis it is a gain on. A
    # sale with no cost basis, and a holding with none, count on neither
    # side; the unrealized one reads the window's last month alone.
    _db.execute("CREATE TABLE web_gains (period TIMESTAMP, silver_source_id TEXT, tax_wrapper TEXT, currency TEXT,"
                " missing_basis TEXT, realized DOUBLE, realized_cost_basis DOUBLE, unrealized_end DOUBLE,"
                " cost_basis DOUBLE, at_end BOOLEAN)")
    _db.executemany("INSERT INTO web_gains VALUES (?, 'src-1', 'taxable_personal', 'USD', 'ignore', ?, ?, ?, ?, ?)", [
        ("2026-08-01", 50.0, 200.0, 100.0, 400.0, True),
        ("2026-09-01", 30.0, 100.0, 300.0, 1000.0, True),
        ("2026-09-01", 70.0, None, None, None, True),
        ("2026-09-01", None, None, -20.0, 0.0, True)])
    check("the realized gain's twin is the gain over the cost basis sold, where the sale states both",
          _near(_run("Realized gain (privacy)")[0][0], 80 / 300), _run("Realized gain (privacy)"))
    check("...the unrealized gain's the gain at the window's end over the cost basis held there",
          _near(_run("Unrealized gain (privacy)")[0][0], 300 / 1000), _run("Unrealized gain (privacy)"))

if duckdb is not None:
    section("the cash flow statement and the fee tiles, run on invented rows")

    # Two months of every section, in dollars: January nets 100, February
    # 400. Its gross movement by statement section is 700 in January
    # (400 operating, 300 investing) and 600 in February.
    _cf = duckdb.connect()
    _cf.execute("CREATE TABLE web_cashflow (occurred_at TIMESTAMP, silver_source_id TEXT, section TEXT,"
                " value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE)")
    _cf.executemany("INSERT INTO web_cashflow VALUES (?, 'src-1', ?, ?, 0, 0, 0)", [
        ("2026-01-05", "operating_in", 1000.0), ("2026-01-20", "operating_out", -600.0),
        ("2026-01-25", "investing", -300.0), ("2026-02-05", "operating_in", 1000.0),
        ("2026-02-10", "operating_out", -700.0), ("2026-02-12", "financing", -100.0),
        ("2026-02-20", "investing", 200.0)])

    def _statement(name, **values):
        """(month, series) -> value of a statement card on the rows."""
        return {(r[0].strftime("%Y-%m"), r[1]): r[2]
                for r in _cf.execute(_render(CARDS[name][2], values)).fetchall()}

    def _net(rows):
        return {m: v for (m, s), v in rows.items() if s == cashflow.NET_CASH_FLOW}

    _st, _st_inv = _statement("Cash flow statement by month"), _statement("Cash flow statement by month",
                                                                          section=["investing"])
    check("the statement's net is each month's net cash flow",
          _net(_st) == {"2026-01": 100, "2026-02": 400}
          and _st[("2026-01", "operating")] == 400 and _st[("2026-02", "financing")] == -100, _st)
    check("...and a picked Section narrows the bars, never the net",
          _net(_st_inv) == _net(_st)
          and {k: v for k, v in _st_inv.items() if k[1] != cashflow.NET_CASH_FLOW}
          == {("2026-01", "investing"): -300, ("2026-02", "investing"): 200}, _st_inv)
    _tw = "Cash flow statement by month (privacy)"
    _tw_all, _tw_inv = _statement(_tw), _statement(_tw, section=["investing"])
    check("on the twin each figure is the base's over the biggest month's gross movement",
          _tw_all.keys() == _st.keys() and all(_near(_tw_all[k], _st[k] * 100 / 700) for k in _st), _tw_all)
    check("...and a picked Section narrows its bars alone too",
          _tw_inv.keys() == _st_inv.keys() and all(_near(_tw_inv[k], _st_inv[k] * 100 / 700) for k in _st_inv),
          _tw_inv)

    # The fee lines of three entities over January and February 2026:
    # - src-a's portfolio Growth, on a brokerage and a cash account: an
    #   investment fee of 30, a bank fee of 12 and a refund of 2 on the
    #   cash account, 40 in all; a value of 10,000 and 2,000 at each month
    #   end; returns of 2% and 3% in dollars, 1% and -1% in francs, on
    #   each of its accounts;
    # - src-b's account Everyday: an ATM fee of 5 and another of 3; 1,000
    #   at each month end; 1% in dollars in January;
    # - src-b's account Savings: a value, no fee line.
    # A franc is 0.8 of each dollar figure.
    _fees = duckdb.connect()
    _fees.execute("CREATE TABLE web_fees (day TIMESTAMP, line TEXT, silver_source_id TEXT, account_label TEXT,"
                  " entity_key TEXT, entity_kind TEXT, entity TEXT, fee_group TEXT, currency TEXT,"
                  " value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE, twr DOUBLE);"
                  + _latest_definition("fee_rate_pct") + _latest_definition("chain_returns"))
    _broker, _cash = ("src-a", "Broker (src-a brokerage)", "a-p", "portfolio", "Growth"), \
        ("src-a", "Cash (src-a checking)", "a-p", "portfolio", "Growth")
    _everyday = ("src-b", "Everyday (src-b checking)", "b-a", "account", "Everyday")
    _savings = ("src-b", "Savings (src-b savings)", "c-a", "account", "Savings")

    def _line(day, line, who, group=None, ccy=None, usd=None, twr=None):
        return (day, line, *who, group, ccy, usd, None if usd is None else usd * 0.8, 0, 0, twr)

    _fee_rows = [_line("2026-01-10", "fee", _broker, "investment", usd=30.0),
                 _line("2026-01-15", "fee", _cash, "bank", usd=12.0),
                 _line("2026-02-03", "fee", _cash, "bank", usd=-2.0),
                 _line("2026-01-20", "fee", _everyday, "atm", usd=5.0),
                 _line("2026-02-14", "fee", _everyday, "atm", usd=3.0)]
    for _day in ("2026-01-31", "2026-02-28"):
        _fee_rows += [_line(_day, "value", _broker, usd=10000.0), _line(_day, "value", _cash, usd=2000.0),
                      _line(_day, "value", _everyday, usd=1000.0), _line(_day, "value", _savings, usd=5000.0)]
    for _day, _usd, _chf in (("2026-01-31", 0.02, 0.01), ("2026-02-28", 0.03, -0.01)):
        _fee_rows += [_line(_day, "return", w, ccy=c, twr=t) for w in (_broker, _cash)
                      for c, t in (("USD", _usd), ("CHF", _chf))]
    _fee_rows.append(_line("2026-01-31", "return", _everyday, ccy="USD", twr=0.01))
    _fees.executemany("INSERT INTO web_fees VALUES (" + ", ".join("?" * 14) + ")", _fee_rows)

    def _fee_card(name, **values):
        return _fees.execute(_render(CARDS[name][2], values)).fetchall()

    _jan = ["2026-01-01", "2026-01-31"]
    check("the fees by portfolio sum each group, a refund netted, an entity with no fee left out",
          _fee_card("Fees by portfolio") == [("Growth (src-a portfolio)", 30, 10, 0, 0),
                                             ("Everyday (src-b account)", 0, 0, 8, 0)],
          _fee_card("Fees by portfolio"))
    check("...each entity named with its source and kind, as the account tiles name an account",
          [r[0] for r in _fee_card("Fee rate by portfolio")] == ["Growth (src-a portfolio)",
                                                                  "Everyday (src-b account)"])
    _r = {r[0]: r[1:] for r in _fee_card("Fee rate by portfolio")}
    check("the fee rate is the fees over the summed daily value, on 365 days, beside the mean value",
          _r["Growth (src-a portfolio)"][0] == 12000 and _near(_r["Growth (src-a portfolio)"][1], 40 * 36500 / 24000)
          and _near(_r["Everyday (src-b account)"][1], 8 * 36500 / 2000), _r)
    check("...and the return chains the months of the picked currency, each month once",
          _near(_r["Growth (src-a portfolio)"][2], (1.02 * 1.03 - 1) * 100)
          and _near(_r["Everyday (src-b account)"][2], 1.0), _r)
    _chf = {r[0]: r[1:] for r in _fee_card("Fee rate by portfolio", currency="CHF")}
    check("...in francs the francs' returns, blank where an entity has none",
          _near(_chf["Growth (src-a portfolio)"][2], (1.01 * 0.99 - 1) * 100)
          and _chf["Everyday (src-b account)"][2] is None
          and _near(_chf["Growth (src-a portfolio)"][1], 40 * 36500 / 24000), _chf)
    _acct = _fee_card("Fee rate by portfolio", account=["Cash (src-a checking)"])
    check("a picked account narrows the fees and the value, never the return",
          len(_acct) == 1 and _acct[0][1] == 2000 and _near(_acct[0][2], 10 * 36500 / 4000)
          and _near(_acct[0][3], (1.02 * 1.03 - 1) * 100), _acct)
    check("a picked source keeps its entities alone",
          [r[0] for r in _fee_card("Fees by portfolio", source=["src-b"])] == ["Everyday (src-b account)"])
    _jr = {r[0]: r[1:] for r in _fee_card("Fee rate by portfolio", time_range=_jan)}
    check("a picked window keeps its fees, values and month ends",
          _jr["Growth (src-a portfolio)"][0] == 12000
          and _near(_jr["Growth (src-a portfolio)"][1], 42 * 36500 / 12000)
          and _near(_jr["Growth (src-a portfolio)"][2], 2.0), _jr)
    _tg = _fee_card("Fees by portfolio (privacy)")
    check("the twin names an entity by its source, kind and rank, its groups shares of the fees",
          [r[0] for r in _tg] == ["src-a / portfolio 1", "src-b / account 1"]
          and _near(sum(sum(r[1:]) for r in _tg), 100) and _near(_tg[0][1], 30 * 100 / 48), _tg)
    _tr = _fee_card("Fee rate by portfolio (privacy)")
    check("...its fees shares that sum to 100, beside the same rates and returns",
          _near(sum(r[1] for r in _tr), 100) and _near(_tr[0][1], 40 * 100 / 48)
          and all(_near(t[2], b[1]) and _near(t[3], b[2]) for t, b in zip(_tr, _r.values(), strict=True)), _tr)
    check("...and with one source picked its entities hold all the fees",
          _near(_fee_card("Fee rate by portfolio (privacy)", source=["src-b"])[0][1], 100))

    # Two categories over two whole months, each beside the same month a
    # year earlier, in dollars; a franc is 0.8 of each dollar figure:
    # - Food: 100 against 80 in January, 50 against 70 in February;
    # - Travel: 0 against 40 in January, 30 against 0 in February.
    # January's year before lies before the first line.
    _vs = duckdb.connect()
    _vs.execute("CREATE TABLE web_spending_vs_year (month TIMESTAMP, currency TEXT, category TEXT,"
                " net_spend DECIMAL(28,4), net_spend_year_before DECIMAL(28,4), quality TEXT);"
                + _latest_definition("change_pct"))
    _vs_rows = [("2026-01-01", "Food", 100, 80, "no_year_before"), ("2026-01-01", "Travel", 0, 40, "no_year_before"),
                ("2026-02-01", "Food", 50, 70, ""), ("2026-02-01", "Travel", 30, 0, "")]
    _vs.executemany("INSERT INTO web_spending_vs_year VALUES (?, ?, ?, ?, ?, ?)",
                    [(m, c, cat, n * k, b * k, q) for m, cat, n, b, q in _vs_rows
                     for c, k in (("USD", 1), ("CHF", 0.8))])

    def _vs_card(name, **values):
        return _vs.execute(_render(CARDS[name][2], values)).fetchall()

    check("the bars set each category's window beside the same months a year earlier, largest first",
          _vs_card("Spending against last year") == [("Food", 150, 150), ("Travel", 30, 40)],
          _vs_card("Spending against last year"))
    check("...in the picked currency", _vs_card("Spending against last year", currency="CHF")[0] == ("Food", 120, 120))
    _vt = _vs_card("Categories against last year", time_range=["2026-02-01", "2026-02-28"])
    check("the table orders by what grew, the change blank where the year before is zero",
          _vt == [("Travel", 30, 0, 30, None, None), ("Food", 50, 70, -20, -100 * 20 / 70, None)], _vt)
    _vq = {r[0]: r[-1] for r in _vs_card("Categories against last year")}
    check("...and names the months a year before gold's first line", _vq == {"Food": "no_year_before",
                                                                                "Travel": "no_year_before"}, _vq)
    _vc = _vs_card("Categories against last year", category=["Travel"])
    check("a picked category keeps its rows alone", [r[0] for r in _vc] == ["Travel"], _vc)
    _tw = _vs_card("Categories against last year (privacy)", time_range=["2026-01-01", "2026-01-31"])
    check("the twin shows each side as a share of its own window and keeps the change",
          _tw == [("Food", 100, 80 * 100 / 120, 25, "no_year_before"),
                  ("Travel", 0, 40 * 100 / 120, -100, "no_year_before")], _tw)
    _tb = _vs_card("Spending against last year (privacy)")
    check("...its bars shares that sum to 100 on each side",
          _near(sum(r[1] for r in _tb), 100) and _near(sum(r[2] for r in _tb), 100), _tb)

section("the Private Markets dashboard")

_PM_CHARTS = ("Gain against multiple", "By vintage year", "Cash flows to date", "Commitments")
_PM_PICKERS = ["currency", "as_of_day", "source", "asset_class", "vehicle", "holding", "funded"]
_PM_COMMITMENTS = ("Commitments", p.privacy_name("Commitments"))
check("Private Markets carries the table, the multiples and the charts of the gain, the vintages, the "
      "cash flows and the commitments; the twin the twins of all but the multiples",
      [t[0] for t in DEFS["Private Markets"][3]] == ["Private holdings", "Multiples by holding", *_PM_CHARTS]
      and [t[0] for t in DEFS["Private Markets (privacy)"][3]]
      == ["Private holdings (privacy)", "Multiples by holding", *(p.privacy_name(n) for n in _PM_CHARTS)]
      and "Multiples by holding" in EXEMPT, [t[0] for t in DEFS["Private Markets (privacy)"][3]])
check("...it takes the currency, the as-of day, the source, the asset class, the vehicle, the holdings "
      "left out and whether the fully funded holdings show, the twin all of them",
      [x["slug"] for x in p.dashboard_parameters("Private Markets")] == _PM_PICKERS
      and [x["slug"] for x in p.dashboard_parameters("Private Markets (privacy)")] == _PM_PICKERS)
_pmp = {x["slug"]: x for x in params_of("Private Markets")}
check("...the Holding picker leaves out the holdings it holds, and it, the class and the vehicle list the "
      "holdings' own values",
      _pmp["holding"]["type"] == "string/!=" and _pmp["holding"]["isMultiSelect"]
      and all(_pmp[k]["values_source_config"]["card_id"] == MID["report_private_holdings"]
              for k in ("asset_class", "vehicle", "holding"))
      and _pmp["as_of_day"]["id"] == pickers.ASOF_PARAM_ID and _pmp["as_of_day"]["required"], _pmp)
check("...the Fully funded picker a required choice of Hide and Show, Hide by default",
      _pmp["funded"]["name"] == "Fully funded" and _pmp["funded"]["required"]
      and not _pmp["funded"]["isMultiSelect"] and _pmp["funded"]["default"] == ["Hide"]
      and _pmp["funded"]["values_source_config"]["values"] == ["Hide", "Show"]
      and pickers.PRIVATE_FUNDED_PARAM_ID in pickers.INLINE_PICKERS, _pmp["funded"])
for _d in ("Private Markets", "Private Markets (privacy)"):
    _pmt = {_by_id[dc["card_id"]]: dc for dc in _tile_layout(_d)[1]["dashcards"] if dc["card_id"] is not None}
    check(f"...on '{_d}' it reaches the commitments' tile alone and sits on it",
          all((pickers.PRIVATE_FUNDED_PARAM_ID in {m["parameter_id"] for m in dc["parameter_mappings"]})
              == (n in _PM_COMMITMENTS)
              and dc.get("inline_parameters") == ([pickers.PRIVATE_FUNDED_PARAM_ID] if n in _PM_COMMITMENTS else [])
              for n, dc in _pmt.items()) and set(_pmt) & set(_PM_COMMITMENTS),
          [(n, dc.get("inline_parameters")) for n, dc in _pmt.items()])
check("...the holdings' model lists every holding with its source, class and vehicle",
      "web_private" in MODELS["report_private_holdings"][0] and "NOT is_total" in MODELS["report_private_holdings"][0])
for _n in ("Private holdings", "Private holdings (privacy)", "Multiples by holding",
           *(_c for _b in _PM_CHARTS for _c in (_b, p.privacy_name(_b)))):
    _view = "web_private_flows" if _n.startswith("Cash flows") else "web_private"
    _tags = CARDS[_n][2]["native"]["template-tags"]
    check(f"'{_n}' reads `returns private`'s rows in the picked currency at the picked day, every picker "
          "on its holdings, the Fully funded on the commitments alone",
          f"FROM {_view}\n" in sql_of(CARDS[_n][2]) and "currency = {{currency}}" in sql_of(CARDS[_n][2])
          and set(_tags) == set(_PM_PICKERS) - ({"funded"} if _n not in _PM_COMMITMENTS else set())
          and (_n not in _PM_COMMITMENTS or _tags["funded"]["type"] == "text")
          and all(_tags[k]["dimension"][1] == _view for k in ("source", "asset_class", "vehicle", "holding"))
          and _tags["as_of_day"]["dimension"][1] == "web_private_calendar"
          and _tags["holding"]["widget-type"] == "string/!=", _tags)
_pt = sql_of(CARDS["Private holdings (privacy)"][2])
check("...the twin's table keeps the multiples, the IRR and the stated ones and drops the money and the account",
      all(c in _pt for c in ("dpi", "tvpi", "irr_pct", "marked_at", "holding", "status", "stated_tvpi",
                             "unfunded_pct"))
      and not any(c in _pt.split("\nSELECT holding")[1].split("FROM")[0]
                  for c in ("paid_in", "distributed", "nav", "account_label")), _pt)
check("...the twin's charts name no account",
      not any("account_label" in sql_of(CARDS[p.privacy_name(n)][2]) for n in _PM_CHARTS))
check("...the scatter draws a series per status, on a log scale of the multiple",
      VIZ["Gain against multiple"]["graph.x_axis.scale"] == "log"
      and set(VIZ["Gain against multiple"]["series_settings"]) == {"held", "partially_exited", "exited"}
      and VIZ["Gain against multiple"]["graph.dimensions"] == ["tvpi", "status"])
check("...the retired Gain by holding cards are archived",
      {"Gain by holding", p.privacy_name("Gain by holding")} <= set(p.RETIRED_CARD_NAMES))

if duckdb is not None:
    # Four holdings at two instants, today's and June's quarter end: a
    # fund partly paid back, an SPV that exits after June, a late call
    # with no mark, which leaves the total's NAV blank, and a note of
    # another source and class. An exit in kind that names no holding
    # counts in today's total alone. The cards read gold's own
    # web_private, web_private_calendar and web_private_flows, over
    # stand-ins of the tables they serve.
    def _epoch(*ymd):
        return int(dt.datetime(*ymd, tzinfo=dt.timezone.utc).timestamp())

    def _end(*ymd):
        return _epoch(*ymd) + 86399

    _pm = duckdb.connect()
    _pm.execute(_migration_objects(220, 222))
    _pm.execute("CREATE TABLE accounts (silver_source_id TEXT, account_external_id TEXT, display_name TEXT,"
                " account_kind TEXT)")
    _pm.execute("INSERT INTO accounts VALUES ('src-1', 'a', 'Investor', 'custody'), ('src-2', 'b', 'Notes', 'custody')")
    _pm.execute("CREATE TABLE serving_private_flows (currency TEXT, quarter BIGINT, silver_source_id TEXT,"
                " account_external_id TEXT, instrument_external_id TEXT, holding TEXT, asset_class TEXT,"
                " vehicle TEXT, unattributed BOOLEAN, called DECIMAL(28,4), distributed DECIMAL(28,4),"
                " net DECIMAL(28,4), quality TEXT)")
    for _o in ("account_display_name", "account_label", "web_private", "web_private_calendar", "web_private_flows"):
        _pm.execute(_latest_definition(_o))
    _today, _june = _end(2026, 11, 20), _end(2026, 6, 30)
    _pe, _pd = "private_equity", "private_debt"
    _rows = [
        # as_of, total, source, account, id, holding, class, vehicle, status, first call, paid in,
        # distributed, nav, marked, dpi, tvpi, irr, quality
        (_today, False, "src-1", "a", "f", "Fund", _pe, "fund", "partially_exited", _epoch(2025, 1, 15), 100, 18, 101,
         _epoch(2026, 9, 30), 0.18, 1.19, 0.125, ""),
        (_today, False, "src-1", "a", "s", "SPV", _pe, "spv", "exited", _epoch(2025, 2, 10), 10, 22, 0, None,
         2.2, 2.2, 0.8, "exited"),
        (_today, False, "src-2", "b", "n", "Note", _pd, "convertible_note", "held", _epoch(2025, 6, 1), 20, 0, 30,
         _epoch(2026, 6, 30), 0.0, 1.5, 0.3, ""),
        (_today, False, "src-1", "a", "l", "Late", _pe, "fund", "held", _epoch(2026, 3, 2), 5, 0, None, None,
         0.0, None, None, "no_mark"),
        (_today, True, "", "", "", "Total", None, None, None, _epoch(2025, 1, 15), 135, 43, None, _epoch(2026, 6, 30),
         43 / 135, None, 0.2, "no_mark=1;exited=1;unattributed_exit=1"),
        (_june, False, "src-1", "a", "f", "Fund", _pe, "fund", "partially_exited", _epoch(2025, 1, 15), 75, 18, 60,
         _epoch(2026, 3, 31), 0.24, 1.04, 0.05, ""),
        (_june, False, "src-1", "a", "s", "SPV", _pe, "spv", "held", _epoch(2025, 2, 10), 10, 0, 18, None,
         0.0, 1.8, 0.4, ""),
        (_june, False, "src-2", "b", "n", "Note", _pd, "convertible_note", "held", _epoch(2025, 6, 1), 20, 0, 30,
         _epoch(2026, 6, 30), 0.0, 1.5, 0.3, ""),
        (_june, False, "src-1", "a", "l", "Late", _pe, "fund", "held", _epoch(2026, 3, 2), 5, 0, None, None,
         0.0, None, None, "no_mark"),
        (_june, True, "", "", "", "Total", None, None, None, _epoch(2025, 1, 15), 110, 18, None, _epoch(2026, 3, 31),
         18 / 110, None, None, "no_mark=1"),
    ]
    # Each row's commitment, unfunded, stated TVPI and DPI and their
    # day: the fund's and the late call's capital accounts, the SPV's
    # commitment called whole, the note's a commitment with no
    # unfunded; the totals add them.
    _cap = {(_today, "f"): (150, 50, 1.2, 0.18, _epoch(2026, 9, 30)),
            (_today, "s"): (10, 0, None, None, _epoch(2025, 3, 31)),
            (_today, "n"): (20, None, None, None, None),
            (_today, "l"): (40, 35, None, None, _epoch(2026, 3, 31)),
            (_today, ""): (220, 85, None, None, None),
            (_june, "f"): (150, 75, 1.0, 0.24, _epoch(2026, 3, 31)),
            (_june, "s"): (10, 0, None, None, _epoch(2025, 3, 31)),
            (_june, "n"): (20, None, None, None, None),
            (_june, "l"): (40, 35, None, None, _epoch(2026, 3, 31)),
            (_june, ""): (220, 110, None, None, None)}
    _rows = [r + _cap.get((r[0], r[4]), (None,) * 5) for r in _rows]
    _pm.executemany("INSERT INTO report_private_markets VALUES (0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?,"
                    " ?, ?, ?, ?, ?, ?, ?, ?)", [
                        (r[0], c, *r[1:10], *(None if v is None else v * k for v in r[10:13]), *r[13:18],
                         *(None if v is None else v * k for v in r[18:20]), *r[20:])
                        for c, k in (("USD", 1), ("CHF", 0.9)) for r in _rows])
    _flows = [
        # quarter, source, account, id, holding, class, vehicle, called, distributed
        ((2025, 1, 1), "src-1", "a", "f", "Fund", _pe, "fund", 75, 0),
        ((2025, 1, 1), "src-1", "a", "s", "SPV", _pe, "spv", 10, 0),
        ((2025, 4, 1), "src-2", "b", "n", "Note", _pd, "convertible_note", 20, 0),
        ((2026, 1, 1), "src-1", "a", "f", "Fund", _pe, "fund", 0, 18),
        ((2026, 1, 1), "src-1", "a", "l", "Late", _pe, "fund", 5, 0),
        ((2026, 7, 1), "src-1", "a", "s", "SPV", _pe, "spv", 0, 22),
        ((2026, 7, 1), "src-1", "a", None, None, None, None, 0, 3),
        ((2026, 10, 1), "src-1", "a", "f", "Fund", _pe, "fund", 25, 0),
    ]
    _pm.executemany("INSERT INTO serving_private_flows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '')", [
        (c, _epoch(*q), src, acct, i, h, cl, v, i is None, a * k, b * k, (b - a) * k)
        for c, k in (("USD", 1), ("CHF", 0.9)) for q, src, acct, i, h, cl, v, a, b in _flows])
    _pg = _pm.execute("SELECT holding, account_label, gain FROM web_private WHERE currency = 'USD'"
                      f" AND epoch(as_of) = {_today} ORDER BY is_total, first_call").fetchall()
    check("web_private's gain is what came back and is still marked less what was paid in, none without a NAV",
          [(h, a, g if g is None else float(g)) for h, a, g in _pg]
          == [("Fund", "Investor (src-1 custody)", 19), ("SPV", "Investor (src-1 custody)", 12),
              ("Note", "Notes (src-2 custody)", 10), ("Late", "Investor (src-1 custody)", None),
              ("Total", None, None)], _pg)
    _cal = _pm.execute("SELECT epoch(as_of) FROM web_private_calendar WHERE as_of_day IN"
                       " ('2026-06-30', '2026-08-15', '2026-11-20') ORDER BY as_of_day").fetchall()
    check("the calendar reads each day the latest stored instant on or before its end, none before the first",
          [r[0] for r in _cal] == [_june, _june, _today]
          and not _pm.execute("SELECT 1 FROM web_private_calendar WHERE as_of_day = '2026-06-29'").fetchall(), _cal)

    def _pmr(name, currency="USD", day="2026-11-20", **picked):
        return _pm.execute(_render(CARDS[name][2], {"currency": currency, "as_of_day": day, **picked})).fetchall()

    _ph = _pmr("Private holdings", "CHF")
    check("the table holds the picked currency's rows of the picked day, by first call, the engine's total last",
          [r[0] for r in _ph] == ["Fund", "SPV", "Note", "Late", "Total"] and float(_ph[0][6]) == 90
          and _near(_ph[-1][14], 20) and _ph[-1][18] == "no_mark=1;exited=1;unattributed_exit=1"
          and [r[4] for r in _ph] == ["partially_exited", "exited", "held", "held", None], _ph)
    check("...each holding's commitment and unfunded in the currency beside its paid in, the stated multiples "
          "and their day after the IRR, none on the total but its sums",
          [(r[7] and float(r[7]), r[8] and float(r[8])) for r in _ph]
          == [(135, 45), (9, 0), (18, None), (36, 31.5), (198, 76.5)]
          and _near(_ph[0][15], 1.2) and _near(_ph[0][16], 0.18)
          and _ph[0][17].date() == dt.date(2026, 9, 30) and _ph[-1][15:18] == (None, None, None), _ph)
    _hn = _pmr("Private holdings", holding=["SPV"])
    check("...a holding left out leaves the rows shown and their own total: the sums of what they state, "
          "the TVPI pooled over the rows with a NAV, and no IRR",
          [r[0] for r in _hn] == ["Fund", "Note", "Late", "Total"]
          and tuple(float(v) for v in (_hn[-1][6], *_hn[-1][9:11])) == (125, 18, 131)
          and tuple(float(v) for v in _hn[-1][7:9]) == (210, 85)
          and _near(_hn[-1][12], 18 / 125) and _near(_hn[-1][13], 149 / 120) and _hn[-1][14] is None
          and _hn[-1][15] is None and _hn[-1][18] == "filtered", _hn)
    _hd = _pmr("Private holdings", asset_class=["private_debt"])
    check("...a class keeps its holdings, their total's TVPI pooled over them",
          [r[0] for r in _hd] == ["Note", "Total"] and _near(_hd[-1][13], 1.5) and _hd[-1][14] is None, _hd)
    check("...a source and a vehicle narrow it the same way",
          [r[0] for r in _pmr("Private holdings", source=["src-1"], vehicle=["fund"])] == ["Fund", "Late", "Total"])
    check("...a holding left out that the day does not hold leaves the engine's total",
          _near(_pmr("Private holdings", holding=["Absent"])[-1][14], 20))
    _hj = _pmr("Private holdings", day="2026-08-15")
    check("...a day reads the latest instant on or before it, a day before the first none",
          [(r[0], float(r[6])) for r in _hj] == [("Fund", 75), ("SPV", 10), ("Note", 20), ("Late", 5), ("Total", 110)]
          and not _pmr("Private holdings", day="2026-03-01"), _hj)
    _mb = _pmr("Multiples by holding")
    check("...the chart a bar per holding, its parts adding up to its TVPI, the largest first",
          [r[0] for r in _mb] == ["SPV (src-1)", "Note (src-2)", "Fund (src-1)", "Late (src-1)"]
          and all(_near(r[1] + r[2], t) for r, t in zip(_mb[:3], (2.2, 1.5, 1.19), strict=True)), _mb)
    _tp = _pmr("Private holdings (privacy)")
    check("...the twin's table the same rows, statuses, multiples, IRR and stated multiples",
          [(r[0], r[4], r[8], r[9], r[10], r[11], r[12]) for r in _tp]
          == [(r[0], r[4], r[12], r[13], r[14], r[15], r[16]) for r in _pmr("Private holdings")])
    check("...and the share of each commitment still unfunded, none without an unfunded, the total's over the "
          "commitments that state one",
          [r[6] and round(float(r[6]), 6) for r in _tp] == [round(100 * 50 / 150, 6), 0, None, 87.5, 42.5], _tp)
    _tf = _pmr("Private holdings (privacy)", holding=["SPV"])
    check("...the filtered total's share likewise", _near(_tf[-1][6], 100 * 85 / 190), _tf)
    check("...the twin's table has the columns of the multiples, the marks and the unfunded share alone",
          [d[0] for d in _pm.execute(_render(CARDS["Private holdings (privacy)"][2],
                                             {"currency": "USD", "as_of_day": "2026-11-20"})).description]
          == ["holding", "silver_source_id", "asset_class", "vehicle", "status", "first_call", "unfunded_pct",
              "marked_at", "dpi", "tvpi", "irr_pct", "stated_tvpi", "stated_dpi", "stated_as_of", "quality"])

    _gm = _pmr("Gain against multiple", "CHF")
    check("the scatter a dot per marked holding, its gain against its TVPI, sized by what it paid in, "
          "a series per status",
          [(r[0], r[2], r[3]) for r in _gm] == [("Fund", "partially_exited", 1.19), ("Note", "held", 1.5),
                                                ("SPV", "exited", 2.2)]
          and [(float(r[4]), float(r[5])) for r in _gm] == [(19 * 0.9, 90), (10 * 0.9, 18), (12 * 0.9, 9)], _gm)
    _gt = _pmr("Gain against multiple (privacy)", "CHF")
    check("...the twin each gain and size a share of the total paid in, the source for the account",
          [r[1] for r in _gt] == ["src-1", "src-2", "src-1"]
          and all(_near(r[4], 100 * g / 135) and _near(r[5], 100 * q / 135)
                  for r, g, q in zip(_gt, (19, 10, 12), (100, 20, 10), strict=True)), _gt)
    _gs = _pmr("Gain against multiple (privacy)", holding=["Fund"])
    check("...its shares of what the pickers keep", _near(_gs[0][5], 100 * 20 / 35), _gs)

    _vy = _pmr("By vintage year", source=["src-1"])
    check("the vintages add their holdings' money and pool their TVPI, none with a holding unmarked",
          [(r[0], float(r[1]), r[2] and float(r[2]), float(r[3]), r[5]) for r in _vy]
          == [("2025", 40, 101, 110, 2), ("2026", 0, None, 5, 1)]
          and _near(_vy[0][4], 141 / 110) and _vy[1][4] is None, _vy)
    _vt = _pmr("By vintage year (privacy)", "CHF")
    check("...the twin's money shares of the total paid in, the TVPI as it is",
          _near(sum(r[3] for r in _vt), 100) and _near(_vt[0][1], 100 * 40 / 135), _vt)

    _cf = _pmr("Cash flows to date", "CHF")
    check("the cash flows add up by quarter, the net what came back less what was called, the exit that names "
          "no holding with them",
          [tuple(float(v) for v in r[1:]) for r in _cf]
          == [(76.5, 0.0, -76.5), (94.5, 0.0, -94.5), (99.0, 16.2, -82.8), (99.0, 38.7, -60.3), (121.5, 38.7, -82.8)],
          _cf)
    _cj = _pmr("Cash flows to date", day="2026-08-15")
    check("...up to the day's instant", [float(r[1]) for r in _cj] == [85, 105, 110] and float(_cj[-1][2]) == 18, _cj)
    _cn = _pmr("Cash flows to date", holding=["SPV"])
    check("...with a holding left out, its legs and the exit that names no holding are out",
          [(float(r[1]), float(r[2])) for r in _cn] == [(75, 0), (95, 0), (100, 18), (125, 18)], _cn)
    _ct = _pmr("Cash flows to date (privacy)")
    check("...the twin's shares of all the capital called",
          _near(_ct[-1][1], 100) and _near(_ct[-1][2], 100 * 43 / 135) and _near(_ct[0][3], -100 * 85 / 135), _ct)

    _z = "\u200b"

    def _cmr(*a, **k):
        """The Commitments rows as (axis label, holding, called, unfunded),
        without the year the tooltip names."""
        return [(r[0], r[2], *(None if v is None else round(float(v), 6) for v in r[3:]))
                for r in _pmr(*a, **k)]
    _cm = _cmr("Commitments", "CHF", funded="Show")
    check("the commitments a bar per holding that states one and its unfunded, what was called and what is "
          "unfunded adding up to it, by first call, the year under each vintage's first bar, a gap between years",
          _cm == [("2025", "Fund (src-1)", 90, 45), (_z * 2, "SPV (src-1)", 9, 0), (_z * 3, None, None, None),
                  ("2026", "Late (src-1)", 4.5, 31.5)], _cm)
    _ch = _cmr("Commitments", "CHF")
    check("...by default the fully funded hidden, the gaps and years following the bars that remain",
          _ch == [("2025", "Fund (src-1)", 90, 45), (_z * 2, None, None, None), ("2026", "Late (src-1)", 4.5, 31.5)]
          and _ch == _cmr("Commitments", "CHF", funded="Hide"), _ch)
    _cy = [r[1] for r in _pmr("Commitments", "CHF", funded="Show")]
    check("...each bar's year and holding in the tooltip, the axis left on",
          VIZ["Commitments"]["graph.dimensions"] == ["vintage"]
          and VIZ["Commitments"]["graph.tooltip_columns"] == ['["name","year"]', '["name","holding"]']
          and _cy == ["2025", "2025", None, "2026"]
          and "graph.x_axis.axis_enabled" not in VIZ["Commitments"], _cy)
    _pm.execute("INSERT INTO report_private_markets SELECT * REPLACE ('g' AS instrument_external_id,"
                " 'Next' AS holding, first_call + 366 * 86400 AS first_call)"
                " FROM report_private_markets WHERE instrument_external_id = 'l'")
    _g3 = [r[0] for r in _cmr("Commitments", funded="Show")]
    check("...every label but the years' apart, so no two bars or gaps merge",
          _g3 == ["2025", _z * 2, _z * 3, "2026", _z * 5, "2027"] and len(set(_g3)) == len(_g3), _g3)
    _pm.execute("DELETE FROM report_private_markets WHERE instrument_external_id = 'g'")
    _show = {"funded": "Show"}
    check("...the holding, source, class, vehicle and day pickers reach it",
          [r[1] for r in _cmr("Commitments", holding=["Fund"], **_show)] == ["SPV (src-1)", None, "Late (src-1)"]
          and [r[0] for r in _cmr("Commitments", holding=["Fund"], **_show)] == ["2025", _z * 2, "2026"]
          and [r[:2] for r in _cmr("Commitments", holding=["Fund"])] == [("2026", "Late (src-1)")]
          and not _pmr("Commitments", source=["src-2"], **_show)
          and len(_pmr("Commitments", asset_class=[_pe], **_show)) == 4
          and not _pmr("Commitments", asset_class=[_pd], **_show)
          and [r[:2] for r in _cmr("Commitments", vehicle=["spv"], **_show)] == [("2025", "SPV (src-1)")]
          and not _pmr("Commitments", vehicle=["spv"])
          and len(_pmr("Commitments", day="2026-08-15", **_show)) == 4
          and _cmr("Commitments", day="2026-08-15")[0][3] == 75)
    _ctw = _cmr("Commitments (privacy)", **_show)
    check("...the twin's parts shares of the commitments it draws, adding up to 100, its axis as the base card's",
          _ctw == [("2025", "Fund (src-1)", 50, 25), (_z * 2, "SPV (src-1)", 5, 0), (_z * 3, None, None, None),
                   ("2026", "Late (src-1)", 2.5, 17.5)]
          and [r[2:] for r in _cmr("Commitments (privacy)", vehicle=["spv"], **_show)] == [(100, 0)]
          and _near(sum(r[2] + r[3] for r in _cmr("Commitments (privacy)", source=["src-1"], **_show)
                        if r[2] is not None), 100), _ctw)
    _cth = _cmr("Commitments (privacy)")
    check("...with the fully funded hidden, shares of the commitments that remain, still adding up to 100",
          _cth == [("2025", "Fund (src-1)", round(100 * 100 / 190, 6), round(100 * 50 / 190, 6)),
                   (_z * 2, None, None, None), ("2026", "Late (src-1)", round(100 * 5 / 190, 6), round(100 * 35 / 190, 6))]
          and _near(sum(r[2] + r[3] for r in _cth if r[2] is not None), 100), _cth)
    check("...the twin's columns the axis, the year, the holding and the two shares alone",
          [d[0] for d in _pm.execute(_render(CARDS["Commitments (privacy)"][2],
                                             {"currency": "USD", "as_of_day": "2026-11-20"})).description]
          == ["vintage", "year", "holding", "called_pct", "unfunded_pct"])

    _pm.execute("INSERT INTO report_private_markets SELECT * REPLACE ('c' AS account_external_id,"
                " 'f2' AS instrument_external_id) FROM report_private_markets WHERE instrument_external_id = 'f'")
    _two = [r[0] for r in _pmr("Multiples by holding")]
    check("...one name twice in a source, as one fund in two portfolios, is two bars, a number telling them apart",
          _two == ["SPV (src-1)", "Note (src-2)", "Fund (src-1 1)", "Fund (src-1 2)", "Late (src-1)"], _two)
    _pm.execute("DELETE FROM report_private_markets WHERE account_external_id = 'c'")

section("the benchmarks")

# The small return tiles draw no legend: the benchmark's look is all that
# tells it from the sources. A series_settings key only ever matches a
# series' label, so the rows and the setting must agree on it.
_b_lines = {n for n, c in CARDS.items() if f"'{sqlkit.BENCHMARK_SERIES}'" in sql_of(c[2]) and c[0] == "line"}
check("every line a benchmark joins carries the one label, the small tiles among them",
      _b_lines >= {"Cumulative return (TWR)", "Monthly returns (TWR)", "Quarterly returns (TWR)",
                   "Annual returns (TWR)", "Money-weighted return over time", "Value against the benchmark",
                   "Value against the benchmark (privacy)"}, sorted(_b_lines))
check("...the rows themselves carry it, not only the sort",
      all(f"SELECT '{sqlkit.BENCHMARK_SERIES}', currency, end_day" in sql_of(CARDS[n][2])
          for n in ("Monthly returns (TWR)", "Quarterly returns (TWR)", "Annual returns (TWR)"))
      and f"SELECT '{sqlkit.BENCHMARK_SERIES}', make_date" in sql_of(CARDS["Cumulative return (TWR)"][2]))
check("...and draws in the one style, whichever benchmark is picked",
      all(VIZ[n].get("series_settings") == returns.BENCHMARK_LINE["series_settings"] for n in _b_lines), sorted(_b_lines))
_b_style = returns.BENCHMARK_LINE["series_settings"][sqlkit.BENCHMARK_SERIES]
check("...a style that needs no color vision to tell it from a source's line",
      _b_style["line.style"] == "dashed" and _b_style["line.size"] == "L", _b_style)

_b_dashes = ("Returns", "Allocation", "Exposure", "Yield")
for _d in _b_dashes:
    for _name in (_d, _d + p.PRIVACY_SUFFIX):
        _bp = [x for x in params_of(_name) if x["slug"] == "benchmark"]
        check(f"'{_name}' carries a required Benchmark picker that defaults to None and lists the model",
              len(_bp) == 1 and _bp[0]["required"] and _bp[0]["default"] == ["None"]
              and _bp[0]["id"] == p.BENCHMARK_PARAM_ID
              and _bp[0]["values_source_config"]["card_id"] == MID["report_benchmarks"], _bp)
check("the picker's model reads web_benchmarks", "web_benchmarks" in MODELS["report_benchmarks"][0])
check("...whose value for no benchmark is the one the cards compare with",
      f"SELECT '{sqlkit.NO_BENCHMARK}' AS benchmark" in _latest_definition("web_benchmarks"),
      _latest_definition("web_benchmarks"))
check("every card that exists only beside a benchmark is on a dashboard",
      all(any(c.removesuffix(p.PRIVACY_SUFFIX) == n for d in _b_dashes for c, *_ in DEFS[d][3])
          for n in dashboards_index.BENCHMARK_CARDS))
_b_layouts = {d["name"]: d for d in layouts if d.get("name")}
_id_name = {v: k for k, v in card_ids.items()}
for _d in _b_dashes:
    for _name in (_d, _d + p.PRIVACY_SUFFIX):
        _tiles = [dc for dc in _b_layouts[_name]["dashcards"] if dc["card_id"] is not None]
        _off = [_id_name[dc["card_id"]] for dc in _tiles
                if bool(dc["visualization_settings"].get("card.hide_empty"))
                != (_id_name[dc["card_id"]].removesuffix(p.PRIVACY_SUFFIX) in dashboards_index.BENCHMARK_CARDS)]
        check(f"on '{_name}' only the benchmark's own tiles hide when empty", not _off, _off)
_b_grid = {t[0]: t[1:5] for t in DEFS["Returns"][3]}
_b_top = ("Return (TWR)", "Return (MWR)", "Annualized return (TWR)")
_ann = sql_of(CARDS["Annualized return (TWR)"][2])
check("'Annualized return (TWR)' reads the start year's summary of the global grain or the picked source, "
      "and that figure alone",
      "max(twr_annualized)" in _ann and "grain = 'global' AND granularity = 'total'" in _ann
      and "grain = 'sources' AND granularity = 'total'" in _ann
      and "window_from_year = {{start_year}}" in _ann and _output_columns(_ann) == ["max"]
      and set(CARDS["Annualized return (TWR)"][2]["native"]["template-tags"]) == {"currency", "start_year", "source_ff"},
      _ann)
for _names in (("Benchmark return (TWR)", "Benchmark return (MWR)", "Benchmark annualized return (TWR)"),
               ("Excess return (TWR)", "Excess return (MWR)", "Excess annualized return (TWR)")):
    check(f"'{_names[0]}' and its row stand in the top row's columns, in its order",
          len({_b_grid[n][0] for n in _names}) == 1
          and [_b_grid[n][1:] for n in _names] == [_b_grid[n][1:] for n in _b_top], [_b_grid[n] for n in _names])
check("...directly under it, the charts below them",
      {_b_grid[n][0] for n in _b_top} == {0}
      and sorted({_b_grid[n][0] for n in dashboards_index.BENCHMARK_CARDS if n in _b_grid and n.endswith(("(TWR)", "(MWR)"))
                  and n != "Money-weighted return over time"}) == [3, 6]
      and _b_grid["Cumulative return (TWR)"][0] == 9, _b_grid)
for _name in ("Returns", "Returns" + p.PRIVACY_SUFFIX):
    _shown = {_id_name[dc["card_id"]]: dc["visualization_settings"].get("card.title")
              for dc in _b_layouts[_name]["dashcards"] if dc["card_id"] is not None}
    check(f"'{_name}' titles each Excess tile 'same months', on the card it had",
          [_shown[n] for n in p.EXCESS_CARDS] == ["Excess return (TWR), same months",
                                                  "Excess return (MWR), same months",
                                                  "Excess annualized (TWR), same months"],
          [_shown.get(n) for n in p.EXCESS_CARDS])
for _n in sorted(dashboards_index.BENCHMARK_CARDS):
    _q = sql_of(CARDS[_n][2])
    check(f"'{_n}' reads no row under None",
          "{{benchmark}} <> 'None'" in _q or "benchmark = {{benchmark}}" in _q, _q[:200])
    if "FROM p" in _q:
        check("...not even the household's", "WHERE {{benchmark}} <> 'None'" in _q, _q[-400:])
# A twin of a card that shows money shows none; a twin that reuses its
# base card takes it only where the card names no amount.
for _n in sorted(dashboards_index.BENCHMARK_CARDS):
    _twin = _n if _n in EXEMPT else p.privacy_name(_n)
    _q = sql_of(CARDS[_twin][2])
    check(f"the twin of '{_n}' shows no amount",
          not [c for c in _output_columns(_q) if c.endswith("value") and c != "indexed_value"], _output_columns(_q))
check("the twin's value chart indexes each side to 100 at the window's start",
      "100 * value / first_value(value) OVER (PARTITION BY series ORDER BY end_day) AS indexed_value"
      in sql_of(CARDS["Value against the benchmark (privacy)"][2]))
_b_bars = {"Exposure by asset class": "share_pct", "Exposure by sector": "share_pct",
           "Exposure by region": "share_pct", "Exposure by currency": "share_pct",
           "Public equity by size": "class_share_pct", "Debt by maturity": "class_share_pct",
           "Debt by credit rating, share of debt and cash": "class_share_pct"}
for _n, _metric in _b_bars.items():
    for _name in (_n, p.privacy_name(_n)):
        _q = sql_of(CARDS[_name][2])
        check(f"'{_name}' sets the benchmark's bars beside the household's, whatever benchmark is picked",
              "benchmark_exposure" in _q and f"'{sqlkit.BENCHMARK_SERIES}' AS series" in _q
              and f"'{sqlkit.PORTFOLIO_SERIES}' AS series" in _q and "{{benchmark}} AS series" not in _q, _q[:200])
        check("...and keeps one color per side, the household's the color of its bars with no benchmark",
              VIZ[_name]["graph.dimensions"][1:] == ["series"]
              and VIZ[_name]["series_settings"] == {sqlkit.PORTFOLIO_SERIES: {"color": exposure.EXPOSURE_BAR_COLORS[_metric]},
                                                    sqlkit.BENCHMARK_SERIES: {"color": sqlkit.BENCHMARK_COLOR}},
              VIZ[_name].get("series_settings"))
for _n in ("Allocation by asset class", "Allocation by currency"):
    for _name in (_n, p.privacy_name(_n)):
        _q = sql_of(CARDS[_name][2])
        check(f"'{_name}' adds the benchmark's bars, and drops its series column under None",
              "c <> 'series' OR {{benchmark}} <> 'None'" in _q and "benchmark_exposure" in _q
              and VIZ[_name]["graph.dimensions"][1:] == ["series"], _q[:200])
for _n in ("Top securities", "Top 100 issuers", "Yields over time", "Duration over time"):
    for _name in {_n, _n if _n in EXEMPT else p.privacy_name(_n)}:
        _q = sql_of(CARDS[_name][2])
        check(f"'{_name}' adds the benchmark's columns only with one picked",
              _q.startswith("SELECT COLUMNS(lambda c: c <> 'sort_rank' AND (c NOT IN (")
              and "OR {{benchmark}} <> 'None'" in _q, _q[:200])
check("a card with a window reads the benchmark's rows in the picked currency",
      all("currency IN (SELECT currency FROM report_returns WHERE TRUE\n     AND {{currency}})" in sql_of(CARDS[n][2])
          for n in ("Monthly returns (TWR)", "Cumulative return (TWR)", "Returns by source",
                    "Benchmark return (TWR)", "Money-weighted return over time")))
_clipped = re.search(r'\bbenchmarkStartClipped\s*=\s*"(\w+)"', _gold_go)
check("the cumulative line leaves out the windows the benchmark clips, and starts on the portfolio's level",
      _clipped is not None
      and f"quality NOT LIKE '%{_clipped.group(1)}%'" in sql_of(CARDS["Cumulative return (TWR)"][2])
      and "(1 + o.level) * first_value(1 + twr) OVER (ORDER BY yr) / (1 + twr) - 1"
      in sql_of(CARDS["Cumulative return (TWR)"][2]))
_b_figures = {"Benchmark return (TWR)": "benchmark_return", "Benchmark return (MWR)": "benchmark_mwr",
              "Benchmark annualized return (TWR)": "benchmark_annualized", "Excess return (TWR)": "excess_return",
              "Excess return (MWR)": "excess_mwr", "Excess annualized return (TWR)": "excess_annualized"}
check("a figure is a number, as the top row's are; Returns by source names the months",
      all(CARDS[n][0] == "scalar" and VIZ[n]["scalar.field"] == c and returns._months_compared() not in sql_of(CARDS[n][2])
          for n, c in _b_figures.items())
      and returns._months_compared() in sql_of(CARDS["Returns by source"][2]))
check("...a return in percent, an excess in percentage points",
      all((VIZ[n]["column_settings"][f'["name","{c}"]'].get("suffix") == " pp") == n.startswith("Excess")
          for n, c in _b_figures.items()), {n: VIZ[n]["column_settings"] for n in _b_figures})
check("a card over a family's tags takes the Benchmark tag only where it reads it",
      all(("benchmark" in q["native"]["template-tags"]) == ("{{benchmark}}" in sql_of(q))
          for n, (_d, _desc, q) in CARDS.items() if q.get("type") == "native"),
      [n for n, (_d, _desc, q) in CARDS.items() if q.get("type") == "native"
       and ("benchmark" in q["native"]["template-tags"]) != ("{{benchmark}}" in sql_of(q))])


section("a source keeps its color")
_pal = colors.SOURCE_PALETTE
check("the palette holds 24 distinct colors, none the fixed ones",
      len(set(_pal)) == len(_pal) == 24 and colors.ALL_SOURCES_COLOR not in _pal and sqlkit.BENCHMARK_COLOR not in _pal)


def _contrast(a, b):
    """The WCAG contrast ratio of two #rrggbb colors."""
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


check("every slot and the '(all sources)' color read at 3:1 on a light and on a dark surface",
      all(_contrast(c, bg) >= 3 for c in _pal + (colors.ALL_SOURCES_COLOR,) for bg in ("#fcfcfb", "#1a1a19")),
      [c for c in _pal if min(_contrast(c, "#fcfcfb"), _contrast(c, "#1a1a19")) < 3])
_first = colors.assign_source_colors({}, ["src-b", "src-a", "src-c"])
check("first come, first served: the slots go in the order the sources come",
      [_first[s] for s in ("src-b", "src-a", "src-c")] == list(_pal[:3]), _first)
_more = colors.assign_source_colors(_first, ["src-a", "src-new", "src-b", "src-c"])
check("adding a source recolors none, and the new one takes the next slot",
      all(_more[s] == _first[s] for s in _first) and _more["src-new"] == _pal[3], _more)
check("a load in another order gives the same colors",
      colors.assign_source_colors(_more, ["src-c", "src-new", "src-a", "src-b"]) == _more)
_gone = colors.assign_source_colors({"src-gone": _pal[0]}, ["src-x"])
check("a source gone from gold keeps its slot, so a new one does not take it",
      _gone == {"src-gone": _pal[0], "src-x": _pal[1]}, _gone)
_many = colors.assign_source_colors({}, [f"src-{i:02d}" for i in range(26)])
check("24 sources take 24 distinct colors",
      len({_many[f"src-{i:02d}"] for i in range(24)}) == 24, _many)
check("...and the 25th shares the least-held slot, the first of those",
      _many["src-24"] == _pal[0] and _many["src-25"] == _pal[1], _many)
_held = {f"src-{i:02d}": _pal[i] for i in range(24)}
_held["extra"] = _pal[0]
check("...which is the slot the fewest hold, not always the first",
      colors.assign_source_colors(_held, ["late"])["late"] == _pal[1])
check("a kept color outside the palette is assigned anew",
      colors.assign_source_colors({"src-a": "#000000"}, ["src-a"]) == {"src-a": _pal[0]})

with tempfile.TemporaryDirectory() as _tmpdir:
    _path = os.path.join(_tmpdir, "source-colors.json")
    check("no kept file reads as no assignment", p.load_source_colors(_path) == {})
    p.save_source_colors(_path, _more)
    check("the assignment round-trips through its file", p.load_source_colors(_path) == _more)
    with open(_path, "w") as _f:
        _f.write("[1, 2]")
    check("a file that is not an object of strings reads as no assignment", p.load_source_colors(_path) == {})
    # A directory in the file's place: the save fails at the rename.
    _blocked = os.path.join(_tmpdir, "blocked")
    os.mkdir(_blocked)
    _err = io.StringIO()
    with contextlib.redirect_stderr(_err):
        p.save_source_colors(_blocked, _more)
    check("a save that fails says so and leaves no file beside it",
          "could not save" in _err.getvalue() and not os.path.exists(_blocked + ".tmp"), _err.getvalue())


def _probe_answer(answer):
    """A fake client that answers every call with `answer`, (status,
    body), and the list of paths it was called on."""
    calls = []

    def fake(path, *_a):
        calls.append(path)
        return answer
    return Answering(fake), calls


def _colors_from(answer, path):
    """source_colors over a probe answering `answer`, and the paths
    called."""
    fake, calls = _probe_answer(answer)
    return p.source_colors(fake, 1, path), calls


def _probe(answer):
    """probe_rows over a fake client answering `answer`."""
    fake, _calls = _probe_answer(answer)
    return p.probe_rows(fake, 1, "SELECT 1")


# Metabase answers a failed query with 202 too.
_FAILED = (202, {"status": "failed", "error": "Binder Error: no such table", "data": {"rows": []}})
check("a probe reads the rows a query answers, none included",
      _probe((202, {"status": "completed", "data": {"rows": [[1]]}})) == [[1]]
      and _probe((202, {"data": {"rows": []}})) == [])
for _answer, _what in ((_FAILED, "a query that fails"), ((202, {"error": "boom"}), "an error"),
                       ((500, {}), "a server error")):
    check(f"{_what} is no answer, never an answer of no rows", _probe(_answer) is None, _probe(_answer))

with tempfile.TemporaryDirectory() as _tmpdir:
    _path = os.path.join(_tmpdir, "source-colors.json")
    _got, _calls = _colors_from((202, {"data": {"rows": [["src-b"], ["src-a"], [None]]}}), _path)
    check("the probe's sources take the slots in the order it lists them, declared last",
          _got == {"src-b": _pal[0], "src-a": _pal[1], sqlkit.DECLARED_SOURCE: _pal[2]}
          and _calls == ["/api/dataset"], (_got, _calls))
    check("...and the assignment is kept in the file", p.load_source_colors(_path) == _got)
    os.utime(_path, (1, 1))
    _again, _ = _colors_from((202, {"data": {"rows": [["src-a"], ["src-b"]]}}), _path)
    check("an assignment that does not change is not written again",
          _again == _got and os.stat(_path).st_mtime == 1, _again)
    for _answer, _what in ((_FAILED, "a probe whose query fails"), ((500, {}), "a probe that does not answer")):
        _kept, _ = _colors_from(_answer, _path)
        check(f"{_what} adds no source, not even declared, and leaves the kept file alone",
              _kept == _got and os.stat(_path).st_mtime == 1, _kept)
    _fresh = os.path.join(_tmpdir, "fresh.json")
    _none, _ = _colors_from(_FAILED, _fresh)
    check("...and on a first run it gives declared no slot and writes no file",
          _none == {} and not os.path.exists(_fresh), _none)
    _unkept, _ = _colors_from((202, {"data": {"rows": [["src-a"]]}}), "")
    check("with no file named, the colors are assigned and nothing is written",
          _unkept == {"src-a": _pal[0], sqlkit.DECLARED_SOURCE: _pal[1]} and os.listdir(_tmpdir) == ["source-colors.json"],
          (_unkept, os.listdir(_tmpdir)))

_colors = {"src-a": _pal[0], "src-b": _pal[1]}
_by_source = {n: v for n, v in VIZ.items()
              if len(v.get("graph.dimensions") or []) == 2 and v["graph.dimensions"][1] in colors.SOURCE_SERIES_COLUMNS}
# DESIGN.md §6 lists them.
check("the cards that draw a series per source are the ones expected",
      set(_by_source) == {"Cumulative return (TWR)", "Monthly returns (TWR)", "Quarterly returns (TWR)",
                          "Annual returns (TWR)", "Net worth over time", "Net worth over time (privacy)",
                          "Card balances over time (privacy)", "Unrealized gain over time"}, sorted(_by_source))
_colored = {n: p.with_source_colors(v, _colors) for n, v in _by_source.items()}
check("each takes every source's color and the fixed '(all sources)' color",
      all(c["series_settings"]["src-a"]["color"] == _pal[0] and c["series_settings"]["src-b"]["color"] == _pal[1]
          and c["series_settings"][sqlkit.ALL_SOURCES_SERIES]["color"] == colors.ALL_SOURCES_COLOR
          for c in _colored.values()))
check("...so the same source has the same color on every such card",
      len({json.dumps(c["series_settings"]["src-a"]) for c in _colored.values()}) == 1)
check("...and the benchmark keeps its own gray, dashed line",
      all(c["series_settings"][sqlkit.BENCHMARK_SERIES] == returns.BENCHMARK_LINE["series_settings"][sqlkit.BENCHMARK_SERIES]
          for n, c in _colored.items() if sqlkit.BENCHMARK_SERIES in (_by_source[n].get("series_settings") or {})))
check("...without changing the shared benchmark style",
      set(returns.BENCHMARK_LINE["series_settings"]) == {sqlkit.BENCHMARK_SERIES})
check("...and the rest of a card's settings as they were",
      all({k: v for k, v in c.items() if k != "series_settings"}
          == {k: v for k, v in _by_source[n].items() if k != "series_settings"} for n, c in _colored.items()))
check("a card with no source breakout is left alone",
      all(p.with_source_colors(v, _colors) is v for n, v in VIZ.items() if n not in _by_source))
check("the '(all sources)' line every per-source card draws carries the fixed label",
      all(sqlkit.ALL_SOURCES_SERIES in sql_of(CARDS[n][2]) for n in _by_source
          if n.startswith(("Cumulative", "Monthly", "Quarterly", "Annual", "Unrealized"))))

# The colors reach the payloads ensure_cards saves.
_saved = {}


def _record(_client, _by_name, payloads, _label):
    _saved.update(payloads)
    return {n: i for i, n in enumerate(payloads, start=1)}, len(payloads), 0, 0


_real_upsert, p.upsert_cards = p.upsert_cards, _record
try:
    with quiet():
        p.ensure_cards(FakeSaveAPI(), 1, 7, {}, FIELD_IDS, MID, _colors)
finally:
    p.upsert_cards = _real_upsert
_nw = _saved.get("Net worth over time", {}).get("visualization_settings", {}).get("series_settings", {})
check("ensure_cards saves each per-source card with the sources' colors",
      _nw.get("src-a", {}).get("color") == _pal[0] and _nw.get("src-b", {}).get("color") == _pal[1]
      and all(_saved[n]["visualization_settings"]["series_settings"]["src-a"]["color"] == _pal[0]
              for n in _by_source), _nw)
check("...and any other card's settings as its definition gives them",
      all(_saved[n]["visualization_settings"] == VIZ[n] for n in VIZ if n not in _by_source))


# ---- the offline payload dump -----------------------------------------

section("the offline payload dump")


class RecordingAPI(FakeClient):
    """A fake client over an empty collection: answers the
    sources and withholding probes, hands out ids the way a fresh
    Metabase does, and keeps every model, card and dashboard layout
    provisioning sends."""

    def __init__(self, withholding, sources):
        self.withholding, self.sources = withholding, sources
        self.phase, self.next_card, self.next_dash = "models", 0, 0
        self.sent = {"models": {}, "cards": {}, "dashboards": {}}
        self.ids = {"models": {}, "cards": {}, "dashboards": {}}

    def call(self, path, method="GET", data=None, timeout=None):
        if path == "/api/dataset":
            if "silver_sources" in data["native"]["query"]:
                return 202, {"data": {"rows": [[s] for s in self.sources]}}
            if self.withholding is None:
                return 500, {}
            return 202, {"data": {"rows": [[self.withholding]]}}
        if method == "POST" and path == "/api/card":
            self.next_card += 1
            self.sent[self.phase][data["name"]] = data
            self.ids[self.phase][data["name"]] = self.next_card
            return 200, {"id": self.next_card}
        if method == "POST" and path == "/api/dashboard":
            self.next_dash += 1
            self.ids["dashboards"][data["name"]] = self.next_dash
            return 200, {"id": self.next_dash}
        if method == "PUT" and "dashcards" in (data or {}):
            self.sent["dashboards"][data["name"]] = data
        return 200, {"data": []}


def _dump_text(dump):
    return json.dumps(dump, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def _recorded(withholding, sources):
    """What a provision into an empty collection sends, in the dump's
    shape, driven through RecordingAPI."""
    api = RecordingAPI(withholding, sources)
    with quiet():
        fids = p.offline_field_ids()
        mids = p.ensure_models(api, 1, 1, {})
        api.phase = "cards"
        colors = p.source_colors(api, 1, "")
        ids, descs = p.ensure_cards(api, 1, 1, {}, fids, mids, colors)
        rc = p.ensure_dashboards(api, 1, ids, mids,
                                 p.tile_titles(p.withholding_table(api, 1)), descs)
    fields = {f"{t}.{c}": i for (t, c), i in fids.items()}
    return rc, {**api.sent, "ids": {**api.ids, "fields": fields}}


_saved_globals = (sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS)
_matrix_bad, _unstable, _texts = [], [], {}
try:
    for _ccy in ("USD", "CHF"):
        for _mb in p.MISSING_BASIS_READINGS:
            for _wh in p.DUMP_WITHHOLDING:
                for _srcs in ([], ["src-a", "src-b"]):
                    sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS = _ccy, _mb
                    _key = (_ccy, _mb, _wh, len(_srcs))
                    _first = _dump_text(p.payload_dump(p.DUMP_WITHHOLDING[_wh], _srcs))
                    _rc, _rec = _recorded(p.DUMP_WITHHOLDING[_wh], _srcs)
                    if _rc != 0 or _dump_text(_rec) != _first:
                        _matrix_bad.append(_key)
                    if _dump_text(p.payload_dump(p.DUMP_WITHHOLDING[_wh], _srcs)) != _first:
                        _unstable.append(_key)
                    _texts[_key] = _first
finally:
    sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS = _saved_globals
check("over currency, missing basis, withholding and sources, the dump is what provisioning sends",
      not _matrix_bad, _matrix_bad)
check("...and two dumps give the same bytes", not _unstable, _unstable)
check("each setting reaches the payloads: currency, missing basis, a withholding table, sources",
      all(_texts[a] != _texts[b] for a, b in (
          (("USD", "ignore", "yes", 0), ("CHF", "ignore", "yes", 0)),
          (("USD", "ignore", "yes", 0), ("USD", "zero", "yes", 0)),
          (("USD", "ignore", "yes", 0), ("USD", "ignore", "no", 0)),
          (("USD", "ignore", "yes", 0), ("USD", "ignore", "yes", 2)))))
check("...and a withholding probe that does not answer keeps the cards' names, as one that finds a table",
      _texts[("USD", "ignore", "unknown", 0)] == _texts[("USD", "ignore", "yes", 0)])
_one = json.loads(_texts[("USD", "ignore", "yes", 2)])
check("the dump holds every model, card and dashboard, each with its id",
      set(_one) == {"models", "cards", "dashboards", "ids"}
      and len(_one["models"]) == len(p.report_models()) == len(_one["ids"]["models"])
      and len(_one["cards"]) == len(CARDS) == len(_one["ids"]["cards"])
      and len(_one["dashboards"]) == len(DEFS) == len(_one["ids"]["dashboards"]))
check("...and the id of every field a tag names",
      {t["dimension"][1] for c in _one["cards"].values() if c["dataset_query"]["type"] == "native"
       for t in c["dataset_query"]["native"]["template-tags"].values() if t.get("dimension")}
      <= set(_one["ids"]["fields"].values()))


def _main_with(argv):
    """(exit status, stderr) of main() under `argv`, with any API call an
    error; main()'s globals are restored."""
    saved = (sys.argv, sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS)

    def no_network(*_a):
        raise AssertionError("the dump called the API")
    sys.argv = ["provision.py", *argv]
    err = io.StringIO()
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                rc = p.main(Answering(no_network))
            except SystemExit as e:
                rc = e.code
    finally:
        sys.argv, sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS = saved
    return rc, err.getvalue()


with tempfile.TemporaryDirectory() as _d:
    _out = os.path.join(_d, "dump.json")
    _rc, _ = _main_with(["--dump", _out, "--default-currency", "chf", "--missing-basis", "zero",
                         "--withholding", "no", "--sources", "src-a,src-b"])
    with open(_out, encoding="utf-8") as _f:
        _written = _f.read()
    _saved_globals = (sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS)
    try:
        sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS = "CHF", "zero"
        _want = _dump_text(p.payload_dump(False, ["src-a", "src-b"]))
    finally:
        sqlkit.DEFAULT_CURRENCY, sqlkit.DEFAULT_MISSING_BASIS = _saved_globals
check("--dump writes the payloads with no API call, its options read as provisioning reads them",
      _rc == 0 and _written == _want)
_rc, _err = _main_with([])
check("without --dump, --base, --email and --gold-path are still required",
      _rc == 2 and "error: the following arguments are required: --base, --email, --gold-path" in _err, _err)


# ---- the tile timings tool --------------------------------------------

section("the tile timings tool")

check("it runs the DuckDB release of the driver web/Dockerfile pins",
      _driver and tt.duckdb_release().split(".")[:2] == list(_driver.groups()), tt.duckdb_release())


class DatabaseAPI(FakeClient):
    """A fake client that keeps the details of the
    database ensure_database adds."""

    def call(self, path, method="GET", data=None, timeout=None):
        if method == "POST":
            self.details = data["details"]
            return 200, {"id": 1}
        return 200, {"data": []}


_db_api = DatabaseAPI()
with quiet():
    p.ensure_database(_db_api, "gold", "/gold/wealthdb.db")
check("...with the memory limit and threads provisioning gives the gold database",
      (_db_api.details["memory_limit"], _db_api.details["threads"], _db_api.details["read_only"])
      == (tt.MEMORY_LIMIT, tt.THREADS, True), _db_api.details)

_today = dt.date(2026, 11, 12)                           # a Thursday
_windows = {"past12months~": ("2025-11-01", "2026-11-30"), "past3months": ("2026-08-01", "2026-10-31"),
            "past30days~": ("2026-10-13", "2026-11-12"), "past2years": ("2024-01-01", "2025-12-31"),
            "past1quarters~": ("2026-07-01", "2026-12-31"), "thisday": ("2026-11-12", "2026-11-12"),
            "thisweek": ("2026-11-08", "2026-11-14"), "next2weeks": ("2026-11-15", "2026-11-28"),
            "next2weeks~": ("2026-11-08", "2026-11-28"),
            "2024-03-01~2024-04-30": ("2024-03-01", "2024-04-30"), "~2024-04-30": (None, "2024-04-30"),
            "2024-03-01~": ("2024-03-01", None), "2025-12-31": ("2025-12-31", "2025-12-31")}
_got = {v: tuple(d and d.isoformat() for d in tt.date_window(v, _today)) for v in _windows}
check("a date picker's value reads as Metabase's window", _got == _windows,
      {k: v for k, v in _got.items() if v != _windows[k]})

_q = {"native": {"query": "SELECT {{currency}}, {{n}} FROM t WHERE {{when}} [[AND {{source}}]] [[AND {{kind}}]]",
                 "template-tags": {
                     "currency": {"type": "text", "default": "USD"},
                     "n": {"type": "number", "default": "0"},
                     "when": {"type": "dimension", "widget-type": "date/all-options",
                              "dimension": ["field", 2, None], "default": None},
                     "source": {"type": "dimension", "widget-type": "string/=",
                                "dimension": ["field", 1, None], "default": None},
                     "kind": {"type": "dimension", "widget-type": "string/=",
                              "dimension": ["field", 3, None], "default": ["a"]}}}}
_fields = {1: ("t", "src"), 2: ("t", "day"), 3: ("t", "kind")}
check("a tag with no value drops its clause, and a field filter outside one reads 1 = 1",
      tt.render(_q, {}, _fields, _today)
      == """SELECT 'USD', 0 FROM t WHERE 1 = 1  AND "main"."t"."kind" = 'a'""",
      tt.render(_q, {}, _fields, _today))
_given = tt.render(_q, {"currency": ["O'C"], "n": [3], "when": "past3months", "source": ["x", "y"]},
                   _fields, _today)
check("...and given values, a variable is a literal and a field filter a predicate on its column",
      _given == ("""SELECT 'O''C', 3 FROM t WHERE ("main"."t"."day" >= DATE '2026-08-01'"""
                 """ AND "main"."t"."day" < DATE '2026-11-01')"""
                 """ AND "main"."t"."src" IN ('x', 'y') AND "main"."t"."kind" = 'a'"""), _given)

_tq = tt.queries(_one)
_tiles = [(d, names) for d, db in sorted(_one["dashboards"].items())
          for names in [dc["card_id"] for dc in db["dashcards"] if dc.get("card_id")]]
check("one query per tile of every dashboard, in layout order, then one per model",
      [(d, _one["ids"]["cards"][c]) for d, c, kind, _q2, _v in _tq if kind != "model"] == _tiles
      and [c for d, c, kind, _q2, _v in _tq if kind == "model"] == sorted(_one["models"]))
check("...and every native tile renders with no tag left",
      not [c for _d, c, k, q2, v in _tq if k != "mbql"
               and re.search(r"\{\{|\[\[", tt.render(q2, v, {i: tuple(f.split(".", 1)) for f, i in
                                                             _one["ids"]["fields"].items()}, _today))])
_spend = [v for d, c, k, _q2, v in _tq if d == "Spending" and k == "native" and "time_range" in v]
check("a tile takes its dashboard's picker defaults, the time window included",
      _spend and all(v["time_range"] == "past12months~" for v in _spend), _spend[:1])
check("...and with --wide no time window",
      all(v.get("time_range", None) is None for d, c, k, _q2, v in tt.queries(_one, wide=True)
          if d == "Spending" and k == "native"))

if duckdb is not None:
    section("tied rows come back in one order whatever order gold holds them in")

    def _both_ways(ddl, rows, names, build=None, **values):
        """card name -> its rows on a DuckDB of `ddl` with `rows` (table ->
        tuples) inserted as listed, then on one with each table's rows
        reversed, as a pair. `build` adds to each DuckDB first."""
        out = {}
        for flip in (False, True):
            db = build() if build else duckdb.connect()
            db.execute(ddl)
            for table, rs in rows.items():
                for r in (rs[::-1] if flip else rs):
                    db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(r))})", list(r))
            for n in names:
                out.setdefault(n, []).append(db.execute(_render(CARDS[n][2], values)).fetchall())
        return out

    def _pinned(runs, pins):
        """Check each card of `pins` reads the same rows both ways, and
        the column `pins` names, by index, in the order it gives."""
        for n, (col, want) in pins.items():
            fwd, rev = runs[n]
            got = [r[col] for r in fwd]
            check(f"'{n}' sorts its tied rows one way", fwd == rev and got == want, (got, fwd == rev))

    _CCY = "value_usd DOUBLE, value_chf DOUBLE, value_eur DOUBLE, value_gbp DOUBLE"

    def _ccy(v):
        return (v, v, v, v)

    # Two spending lines alike in all but their labels: their categories,
    # subcategories, accounts and sources tie on net spend, so each card
    # orders them by its labels.
    _sp = _both_ways(
        "CREATE TABLE web_spending (occurred_at TIMESTAMP, silver_source_id TEXT, account_label TEXT,"
        f" account_kind TEXT, spend_primary_label TEXT, spend_label TEXT, merchant_name TEXT, {_CCY})",
        {"web_spending": [("2026-10-01", "src-b", "Card B (src-b card)", "card", "Travel", "Rail", "Shop B",
                           *_ccy(-50.0)),
                          ("2026-10-01", "src-a", "Card A (src-a card)", "card", "Food", "Groceries", "Shop A",
                           *_ccy(-50.0))]},
        [n for c in ("Spending by category", "Spending by subcategory", "Spend by account", "Largest transactions")
         for n in (c, p.privacy_name(c))])
    _pinned(_sp, {"Spending by category": (0, ["Food", "Travel"]),
                  "Spending by category (privacy)": (0, ["Food", "Travel"]),
                  "Spending by subcategory": (0, ["Groceries", "Rail"]),
                  "Spending by subcategory (privacy)": (0, ["Groceries", "Rail"]),
                  "Spend by account": (0, ["Card A (src-a card)", "Card B (src-b card)"]),
                  "Spend by account (privacy)": (0, ["src-a / card", "src-b / card"]),
                  "Largest transactions": (1, ["Card A (src-a card)", "Card B (src-b card)"]),
                  "Largest transactions (privacy)": (1, ["src-a", "src-b"])})

    # Two income lines of one day and one amount.
    _in = _both_ways(
        "CREATE TABLE web_income (occurred_at TIMESTAMP, silver_source_id TEXT, account_label TEXT,"
        f" tax_wrapper TEXT, income_label TEXT, payer_name TEXT, {_CCY})",
        {"web_income": [("2026-10-01", "src-b", "Bank B (src-b deposit)", "taxable_personal", "Salary", "Payer B",
                         *_ccy(100.0)),
                        ("2026-10-01", "src-a", "Bank A (src-a deposit)", "taxable_personal", "Interest", "Payer A",
                         *_ccy(100.0))]},
        ["Income by type", "Income by type (privacy)", "Top 50 payers", "Largest receipts",
         "Largest receipts (privacy)"])
    _pinned(_in, {"Income by type": (0, ["Interest", "Salary"]),
                  "Income by type (privacy)": (0, ["Interest", "Salary"]),
                  "Top 50 payers": (0, ["Payer A", "Payer B"]),
                  "Largest receipts": (1, ["Bank A (src-a deposit)", "Bank B (src-b deposit)"]),
                  "Largest receipts (privacy)": (1, ["Interest", "Salary"])})

    # Two vehicles, two tax wrappers and two management styles of one
    # value each, and two positions of one value.
    _hist = ("CREATE TABLE web_history_calendar (as_of_day DATE, history_day DATE);"
             "CREATE TABLE web_vehicles_history (as_of_day DATE, silver_source_id TEXT, tax_wrapper TEXT,"
             f" asset_class TEXT, vehicle TEXT, {_CCY});"
             "CREATE TABLE web_accounts_history (as_of_day DATE, silver_source_id TEXT, tax_wrapper TEXT,"
             f" asset_class TEXT, management_style TEXT, total_value_usd DOUBLE, total_value_chf DOUBLE,"
             " total_value_eur DOUBLE, total_value_gbp DOUBLE);"
             "CREATE TABLE web_positions_history (as_of_day DATE, silver_source_id TEXT, tax_wrapper TEXT,"
             f" line_key TEXT, symbol TEXT, name TEXT, asset_class TEXT, vehicle TEXT, currency TEXT, {_CCY});"
             "CREATE TABLE web_position_sizes (symbol TEXT, name TEXT, asset_class TEXT, vehicle TEXT, size TEXT)")
    _al = _both_ways(_hist, {
        "web_history_calendar": [("2026-10-21", "2026-10-21")],
        "web_vehicles_history": [("2026-10-21", "src-1", "taxable_personal", "public_equity", v, *_ccy(100.0))
                                 for v in ("stock", "etf")],
        "web_accounts_history": [("2026-10-21", "src-1", w, "public_equity", m, *_ccy(100.0))
                                 for w, m in (("taxable_personal", "self_directed"), ("ira", "advised"))],
        "web_positions_history": [("2026-10-21", "src-1", "taxable_personal", k, s, s + " Example", "public_equity",
                                   "stock", "USD", *_ccy(100.0)) for k, s in (("l-1", "QZZZ"), ("l-2", "QAAA"))]},
        [n for c in ("Allocation by vehicle", "Value by tax wrapper", "Value by management style",
                     "Top 100 positions") for n in (c, p.privacy_name(c))])
    _pinned(_al, {**{n: (0, ["etf", "stock"]) for n in ("Allocation by vehicle", "Allocation by vehicle (privacy)")},
                  **{n: (0, ["ira", "taxable_personal"]) for n in ("Value by tax wrapper", "Value by tax wrapper (privacy)")},
                  **{n: (0, ["advised", "self_directed"])
                     for n in ("Value by management style", "Value by management style (privacy)")},
                  **{n: (0, ["QAAA", "QZZZ"]) for n in ("Top 100 positions", "Top 100 positions (privacy)")}})

    # Two sources and two classes of one gain, and two positions of one
    # unrealized and one realized gain, on two accounts.
    _gn = _both_ways(
        "CREATE TABLE web_gains (period TIMESTAMP, silver_source_id TEXT, account_external_id TEXT, account TEXT,"
        " tax_wrapper TEXT, asset_class TEXT, currency TEXT, missing_basis TEXT, instrument_key TEXT, symbol TEXT,"
        " name TEXT, at_end BOOLEAN, value DOUBLE, cost_basis DOUBLE, unrealized_end DOUBLE, realized DOUBLE,"
        " proceeds DOUBLE, realized_cost_basis DOUBLE, realized_short DOUBLE, realized_long DOUBLE,"
        " realized_other DOUBLE, sold_gain DOUBLE, held_change DOUBLE)",
        {"web_gains": [("2026-09-01", s, a, a.upper(), w, c, "USD", "ignore", k, k.upper(), None, True,
                        200.0, 100.0, 100.0, 50.0, 150.0, 100.0, 50.0, 0.0, 0.0, 50.0, 100.0)
                       for s, a, w, c, k in (("src-b", "acct-b", "taxable_personal", "public_equity", "zz"),
                                             ("src-a", "acct-a", "ira", "fixed_income", "aa"))]},
        ["Gain by source", "Gain by asset class", "Realized gains by tax wrapper", "Largest unrealized gains",
         "Best unrealized %", "Largest realized gains", "Best realized %", "Largest unrealized losses",
         "Worst unrealized %", "Largest realized losses", "Worst realized %"])
    _pinned(_gn, {"Gain by source": (0, ["src-a", "src-b"]),
                  "Gain by asset class": (0, ["fixed_income", "public_equity"]),
                  "Realized gains by tax wrapper": (0, ["ira", "taxable_personal"]),
                  **{n: (0, ["AA", "ZZ"]) for n in ("Largest unrealized gains", "Best unrealized %",
                                                     "Largest realized gains", "Best realized %")}})
    _neg = _both_ways(
        "CREATE TABLE web_gains (period TIMESTAMP, silver_source_id TEXT, account_external_id TEXT, account TEXT,"
        " tax_wrapper TEXT, asset_class TEXT, currency TEXT, missing_basis TEXT, instrument_key TEXT, symbol TEXT,"
        " name TEXT, at_end BOOLEAN, value DOUBLE, cost_basis DOUBLE, unrealized_end DOUBLE, realized DOUBLE,"
        " proceeds DOUBLE, realized_cost_basis DOUBLE)",
        {"web_gains": [("2026-09-01", "src-1", a, a.upper(), "ira", "public_equity", "USD", "ignore", "qq", "QQ",
                        None, True, 50.0, 100.0, -50.0, -50.0, 50.0, 100.0) for a in ("acct-b", "acct-a")]},
        ["Largest unrealized losses", "Worst unrealized %", "Largest realized losses", "Worst realized %"])
    _pinned(_neg, {n: (5, ["ACCT-A", "ACCT-B"])
                   for n in ("Largest unrealized losses", "Worst unrealized %",
                             "Largest realized losses", "Worst realized %")})

    # Two cash flows of one day and one amount, as one class each with
    # no leaf, so the diagram's two edges tie too.
    _cf_ties = _both_ways(
        "CREATE MACRO cashflow_class_label(c) AS c;"
        "CREATE TABLE web_cashflow (occurred_at TIMESTAMP, silver_source_id TEXT, section TEXT, class_node TEXT,"
        f" group_node TEXT, name TEXT, account_label TEXT, class TEXT, {_CCY})",
        {"web_cashflow": [("2026-10-01", "src-1", "vehicles", c, c, "Line", acct, c, *_ccy(-100.0))
                          for c, acct in (("Pool Z", "Account Z"), ("Pool A", "Account A"))]},
        ["Cash flow", "Cash flow (privacy)", "Largest flows", "Largest flows (privacy)"])
    _pinned(_cf_ties, {"Cash flow": (2, ["Household", "Pool A", "Pool Z"]),
                       "Cash flow (privacy)": (2, ["Household", "Pool A", "Pool Z"]),
                       "Largest flows": (2, ["Pool A", "Pool Z"]),
                       "Largest flows (privacy)": (2, ["Pool A", "Pool Z"])})

    # Lines of one size on two days: a top-N card keeps the newest first,
    # whatever order gold holds them in.
    _dated = _both_ways(
        "CREATE TABLE web_spending (occurred_at TIMESTAMP, silver_source_id TEXT, account_label TEXT,"
        f" account_kind TEXT, spend_primary_label TEXT, spend_label TEXT, merchant_name TEXT, {_CCY});"
        "CREATE TABLE web_income (occurred_at TIMESTAMP, silver_source_id TEXT, account_label TEXT,"
        f" tax_wrapper TEXT, income_label TEXT, payer_name TEXT, {_CCY});"
        "CREATE TABLE web_cashflow (occurred_at TIMESTAMP, silver_source_id TEXT, section TEXT, class_node TEXT,"
        f" group_node TEXT, name TEXT, account_label TEXT, class TEXT, {_CCY})",
        {"web_spending": [(d, "src-a", "Card A (src-a card)", "card", "Food", "Groceries", "Shop A", *_ccy(-50.0))
                          for d in ("2026-09-01", "2026-10-01")],
         "web_income": [(d, "src-a", "Bank A (src-a deposit)", "taxable_personal", "Interest", "Payer A",
                         *_ccy(100.0)) for d in ("2026-09-01", "2026-10-01")],
         "web_cashflow": [(d, "src-1", "vehicles", "Pool A", "Pool A", "Line", "Account A", "Pool A", *_ccy(-100.0))
                          for d in ("2026-09-01", "2026-10-01")]},
        ["Largest transactions", "Largest transactions (privacy)", "Largest receipts", "Largest receipts (privacy)",
         "Largest flows"])
    _pinned(_dated, {n: (0, [dt.datetime(2026, 10, 1), dt.datetime(2026, 9, 1)])
                     for n in ("Largest transactions", "Largest transactions (privacy)", "Largest receipts",
                               "Largest receipts (privacy)", "Largest flows")})
    _dated_twin = _both_ways(
        "CREATE MACRO cashflow_class_label(c) AS c;"
        "CREATE TABLE web_cashflow (occurred_at TIMESTAMP, silver_source_id TEXT, section TEXT, class_node TEXT,"
        f" group_node TEXT, name TEXT, account_label TEXT, class TEXT, {_CCY})",
        {"web_cashflow": [(d, "src-1", "vehicles", c, c, "Line", "Account A", c, *_ccy(v))
                          for d, c, v in (("2026-09-01", "Pool A", -100.0), ("2026-10-01", "Pool B", -100.0),
                                          ("2026-08-01", "Pool C", 300.0))]},
        ["Largest flows (privacy)"])
    _pinned(_dated_twin, {"Largest flows (privacy)": (2, ["Pool C", "Pool B", "Pool A"])})

    # Two portfolios of one source and kind with one fee each, the same.
    _fe = _both_ways(
        "CREATE TABLE web_fees (day TIMESTAMP, line TEXT, silver_source_id TEXT, account_label TEXT,"
        f" entity_key TEXT, entity_kind TEXT, entity TEXT, fee_group TEXT, currency TEXT, {_CCY}, twr DOUBLE);"
        + _latest_definition("fee_rate_pct") + _latest_definition("chain_returns"),
        {"web_fees": [("2026-10-01", "fee", "src-1", "Account", k, "portfolio", e, "bank", "USD", *_ccy(10.0), None)
                      for k, e in (("p-2", "Zeta"), ("p-1", "Alpha"))]},
        ["Fees by portfolio", "Fees by portfolio (privacy)", "Fee rate by portfolio", "Fee rate by portfolio (privacy)"])
    _pinned(_fe, {"Fees by portfolio": (0, ["Alpha (src-1 portfolio)", "Zeta (src-1 portfolio)"]),
                  "Fee rate by portfolio": (0, ["Alpha (src-1 portfolio)", "Zeta (src-1 portfolio)"]),
                  "Fees by portfolio (privacy)": (0, ["src-1 / portfolio 1", "src-1 / portfolio 2"]),
                  "Fee rate by portfolio (privacy)": (0, ["src-1 / portfolio 1", "src-1 / portfolio 2"])})

    # Six asset classes gone by the window's end, so of one rank, and one
    # held at it: the bands order by their name, then the day.
    _gone = ("real_estate", "bond", "cash", "alternative", "crypto", "commodity")
    _ex = _both_ways(
        "CREATE TABLE web_exposure (as_of_day DATE, currency TEXT, asset_class TEXT, value DOUBLE)",
        {"web_exposure": [("2026-09-30", "USD", k, 10.0) for k in _gone] + [("2026-10-31", "USD", "equity", 100.0)]},
        ["Asset classes over time"])
    _pinned(_ex, {"Asset classes over time": (1, [*sorted(_gone), "equity"])})

    # Two positions alike in every figure, of two accounts: they order by
    # their key, so the one of src-a comes first whatever its symbol.
    _ga = _both_ways(
        "CREATE TABLE web_gains (currency TEXT, missing_basis TEXT, period TIMESTAMP, at_end BOOLEAN,"
        " silver_source_id TEXT, account_external_id TEXT, instrument_key TEXT, symbol TEXT, name TEXT,"
        " account TEXT, asset_class TEXT, cost_basis DOUBLE, value DOUBLE, unrealized_end DOUBLE)",
        {"web_gains": [("USD", p.sqlkit.DEFAULT_MISSING_BASIS, "2026-10-01", True, src, "acct-1", "k-1", sym, None,
                        "Account (src brokerage)", "equity", 100.0, 120.0, 20.0)
                       for src, sym in (("src-b", "AAA"), ("src-a", "ZZZ"))]},
        ["Unrealized gain vs. percent"])
    _pinned(_ga, {"Unrealized gain vs. percent": (0, ["ZZZ", "AAA"])})

    # Three stocks of one yield and one symbol: they order by name, then
    # by payout.
    _dy = _both_ways(
        "CREATE TABLE web_yield (as_of_day DATE, currency TEXT, kind TEXT, symbol TEXT, name TEXT,"
        " payout_pct DOUBLE, dividend_yield_pct DOUBLE, silver_source_id TEXT, account_label TEXT)",
        {"web_yield": [("2026-10-31", "USD", "stock", "S", n, pay, 3.0, "src", "Account (src brokerage)")
                       for n, pay in (("Beta", 50.0), ("Alpha", 60.0), ("Alpha", 20.0))]},
        ["Dividend yield against payout"])
    _pinned(_dy, {"Dividend yield against payout": (2, [20.0, 60.0, 50.0])})

    # The book with a second account, acct-0, holding twice acct-1's bond
    # (the same payments on twice the value) and, like acct-1's dollars,
    # cash of 12,000 in euros and in pounds, which no benchmark rates.
    # Each card reads it, then again with the tied rows moved behind the
    # rows they tie with. The book is the one the cards above read: no
    # check after this one reads it.
    _bk = _db
    _bk.execute("INSERT INTO accounts (silver_source_id, account_external_id, display_name, account_kind,"
                " tax_wrapper) VALUES ('src-1', 'acct-0', 'Margin', 'brokerage', 'taxable_personal')")
    for _table, _value in (("report_yield_positions", ", value * 2 AS value"), ("report_yield_parts", "")):
        _bk.execute(f"INSERT INTO {_table} SELECT * REPLACE ('acct-0' AS account_external_id{_value})"
                    f" FROM {_table} WHERE position_key = 'isin:XX01'")
    for _ccy in ("EUR", "GBP"):
        _bk.execute("INSERT INTO report_yield_positions SELECT * REPLACE ('acct-0' AS account_external_id,"
                    f" 'cash:{_ccy}' AS position_key, '{_ccy}' AS holding_currency) FROM report_yield_positions"
                    " WHERE position_key = 'cash:USD'")

    def _bk_late():
        """Move acct-1's bond rows and acct-0's euros behind the rows
        tied with them."""
        for table, key in (("report_yield_positions", "position_key = 'isin:XX01' AND account_external_id = 'acct-1'"),
                           ("report_yield_parts", "position_key = 'isin:XX01' AND account_external_id = 'acct-1'"),
                           ("report_yield_positions", "position_key = 'cash:EUR'")):
            _bk.execute(f"CREATE TEMP TABLE moved AS SELECT * FROM {table} WHERE {key}")
            _bk.execute(f"DELETE FROM {table} WHERE {key}")
            _bk.execute(f"INSERT INTO {table} SELECT * FROM moved")
            _bk.execute("DROP TABLE moved")

    _BK_CARDS = {"Expected payments": {"horizon": "12"}, "Expected payments (privacy)": {"horizon": "12"},
                 "Received and expected by position": {}, "Received and expected by position (privacy)": {},
                 "Received and expected by account (privacy)": {}, "Cash against its benchmark (privacy)": {}}
    _bk_early = {n: _bk.execute(_render(CARDS[n][2], v)).fetchall() for n, v in _BK_CARDS.items()}
    _bk_late()
    _bk_after = {n: _bk.execute(_render(CARDS[n][2], v)).fetchall() for n, v in _BK_CARDS.items()}

    def _bk_rows(name, **_values):
        return _bk_early[name], _bk_early[name] == _bk_after[name]

    _pay = {n: _bk_rows(n, horizon="12") for n in ("Expected payments", "Expected payments (privacy)")}
    _coupon = {n: [r for r in rows if r[0] == "2026-12-15"] for n, (rows, _same) in _pay.items()}
    check("'Expected payments' sorts its tied rows one way",
          _pay["Expected payments"][1] and [r[1] for r in _coupon["Expected payments"]]
          == ["Brokerage (src-1 brokerage)", "Margin (src-1 brokerage)"], _coupon["Expected payments"])
    # The twin names no account: acct-0's coupon, a smaller share of its
    # larger value, comes first.
    _twin_pct = [r[-1] for r in _coupon["Expected payments (privacy)"]]
    check("'Expected payments (privacy)' sorts its tied rows one way",
          _pay["Expected payments (privacy)"][1] and len(_twin_pct) == 2 and _twin_pct[0] < _twin_pct[1],
          _coupon["Expected payments (privacy)"])
    for _n in ("Received and expected by position", "Received and expected by position (privacy)",
               "Received and expected by account (privacy)"):
        _rows, _same = _bk_rows(_n)
        check(f"'{_n}' sorts its tied rows one way", _same and len(_rows) > 1, _rows)
    _cash, _same = _bk_rows("Cash against its benchmark (privacy)")
    check("'Cash against its benchmark (privacy)' sorts its tied rows one way",
          _same and [r[2] for r in _cash[:2]] == ["EUR", "GBP"], _cash)

if duckdb is not None:
    with tempfile.TemporaryDirectory() as _d:
        _db = os.path.join(_d, "gold.db")
        _con = duckdb.connect(_db)
        _con.execute("CREATE TABLE t AS SELECT range AS v FROM range(3)")
        _con.close()
        _rel = duckdb.__version__
        # Side by side: each query is a process of its own.
        with concurrent.futures.ThreadPoolExecutor(4) as _pool:
            _ok, _err, _other, _slow = _pool.map(lambda a: tt.run_query(sys.executable, _db, *a), [
                ("SELECT v FROM t", _rel, 60), ("SELECT nope FROM t", _rel, 60),
                ("SELECT v FROM t", "0.0.1", 60), ("SELECT count(*) FROM range(10000000000)", _rel, 0.2)])
        check("a query runs in its own process and reports its rows, seconds and peak memory",
              _ok[0] == "ok" and _ok[1] == 0 and _ok[5] == 3 and _ok[2] >= 0 and _ok[3] > 0 and _ok[4] > 1, _ok)
        check("...a failing one only the name of its error",
              _err[0] == "error:BinderException" and _err[1] == 1 and _err[5] is None, _err)
        check("...one under another DuckDB release does not run", _other[0] == "release:" + _rel, _other)
        check("...and one past the timeout is killed", _slow[0] == "timeout", _slow)

        # An ok tile, an MBQL one the tool skips and one whose query fails.
        _mini = {"ids": {"cards": {"Tile": 2, "Mbql": 3, "Bad": 4}, "fields": {"t.v": 1}},
                 "models": {"m": {"dataset_query": {"type": "native", "native": {
                     "query": "SELECT v FROM t", "template-tags": {}}}}},
                 "cards": {"Tile": {"dataset_query": {"type": "native", "native": {
                     "query": "SELECT v FROM t WHERE TRUE [[AND {{v}}]]", "template-tags": {
                         "v": {"type": "dimension", "widget-type": "number/=",
                               "dimension": ["field", 1, None], "default": None}}}}},
                           "Mbql": {"dataset_query": {"type": "query", "query": {"source-table": 1}}},
                           "Bad": {"dataset_query": {"type": "native", "native": {
                               "query": "SELECT nope FROM t", "template-tags": {}}}}},
                 "dashboards": {"D": {"parameters": [{"id": "p1", "default": [1]}], "dashcards": [
                     {"card_id": None}, {"card_id": 2, "parameter_mappings": [
                         {"parameter_id": "p1", "target": ["dimension", ["template-tag", "v"]]}]},
                     {"card_id": 3, "parameter_mappings": []}, {"card_id": 4, "parameter_mappings": []}]}}}
        _dump_path, _tsv = os.path.join(_d, "dump.json"), os.path.join(_d, "out.tsv")
        with open(_dump_path, "w", encoding="utf-8") as _f:
            json.dump(_mini, _f)
        _real_release = tt.duckdb_release
        try:
            tt.duckdb_release = lambda: _rel
            with quiet():
                _rc = tt.main([_dump_path, _db, _tsv, "--python", sys.executable])
        finally:
            tt.duckdb_release = _real_release
        with open(_tsv, encoding="utf-8") as _f:
            _rows = [line.split("\t") for line in _f.read().splitlines()]
        check("the tool writes one line per query: status, exit, seconds, memory and rows",
              _rows[0] == list(tt.COLUMNS)
              and [r[:5] + r[8:] for r in _rows[1:]] == [["D", "Tile", "native", "ok", "0", "1"],
                                                       ["D", "Mbql", "mbql", "skipped", "", ""],
                                                       ["D", "Bad", "native", "error:BinderException", "1", ""],
                                                       ["", "m", "model", "ok", "0", "3"]], _rows)
        check("...an MBQL tile a line of its own with empty cells",
              _rows[2] == ["D", "Mbql", "mbql", "skipped", "", "", "", "", ""], _rows[2])
        check("...and it exits 1 when a query does not run", _rc == 1, _rc)


if FAILS:
    print(f"provision tests: {FAILS} failed")
else:
    print("provision tests: all passed")
sys.exit(1 if FAILS else 0)

