"""The silver shape is one contract in three files.

migrations/ is the schema the collector writes. The Go adapter's test
fixture (wealthdb/internal/silver/fred/testdata/silver_schema.sql) is a
minimal mirror of it, without schema_meta. The synthetic kind repeats
the `rates` table, so one reader serves both kinds. These tests fail
when the three drift apart.
"""

from __future__ import annotations

from pathlib import Path

from collectorkit import silver
from collectorkit.testing import table_shapes

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
REPO = COLLECTOR.parent.parent
MIGRATIONS = [path for _, path in silver.migration_files(COLLECTOR / "migrations")]
GO_COPY = REPO / "wealthdb" / "internal" / "silver" / "fred" / "testdata" / "silver_schema.sql"
SYNTHETIC = REPO / "wealthdb" / "internal" / "silver" / "synthetic" / "testdata" / "silver_schema.sql"


def test_the_go_fixture_mirrors_every_migrated_table():
    migrated, fixture = table_shapes(*MIGRATIONS), table_shapes(GO_COPY)
    assert fixture
    assert set(migrated) - {"schema_meta"} == set(fixture)
    for table, columns in fixture.items():
        assert migrated[table] == columns, table


def test_the_synthetic_kind_repeats_the_rates_table():
    assert table_shapes(SYNTHETIC)["rates"] == table_shapes(*MIGRATIONS)["rates"]
