"""The silver shape is one contract in three files.

migrations/ is the schema the collector writes. The Go adapter's test
fixture (wealthdb/internal/silver/refdata/testdata/silver_schema.sql) is
the migrations' text, in order: the Go tests cut it at a migration's
header for an older silver. The synthetic kind repeats every reference
table so a generator can write the same records through the same
reader. These tests fail when the three drift apart.
"""

from __future__ import annotations

from pathlib import Path

from collectorkit import silver
from collectorkit.testing import table_shapes

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
REPO = COLLECTOR.parent.parent
MIGRATIONS = [path for _, path in silver.migration_files(COLLECTOR / "migrations")]
GO_COPY = REPO / "wealthdb" / "internal" / "silver" / "refdata" / "testdata" / "silver_schema.sql"
SYNTHETIC = REPO / "wealthdb" / "internal" / "silver" / "synthetic" / "testdata" / "silver_schema.sql"
# The tables of a silver that hold no reference record: its schema
# version and its runs.
BOOKKEEPING = frozenset({"schema_meta", "dump_runs"})


def test_the_go_fixture_is_the_migrations_in_order():
    assert GO_COPY.read_text() == "".join(m.read_text() for m in MIGRATIONS)


def test_the_synthetic_kind_repeats_the_reference_tables():
    refdata, synthetic = table_shapes(*MIGRATIONS), table_shapes(SYNTHETIC)
    tables = sorted(refdata.keys() - BOOKKEEPING)
    assert "compositions" in tables
    for table in tables:
        assert synthetic.get(table) == refdata[table], table
