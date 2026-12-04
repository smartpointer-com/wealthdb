"""The silver shape is one contract in three places.

migrations/ is the schema the collector writes. The Go adapter's test
fixture (wealthdb/internal/silver/ecb/testdata/silver_schema.sql) is a
minimal mirror of it, without schema_meta. Its `fx_rates` table is the
fred collector's with `loaded_at` added, so one engine reader serves both
kinds. These tests fail when they drift apart.
"""

from __future__ import annotations

from pathlib import Path

from collectorkit import silver
from collectorkit.testing import table_shapes

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
REPO = COLLECTOR.parent.parent


def _migrations(collector: Path) -> list[Path]:
    return [path for _, path in silver.migration_files(collector / "migrations")]


GO_COPY = REPO / "wealthdb" / "internal" / "silver" / "ecb" / "testdata" / "silver_schema.sql"
FRED = REPO / "collectors" / "fred"


def test_the_go_fixture_mirrors_every_migrated_table():
    migrated, fixture = table_shapes(*_migrations(COLLECTOR)), table_shapes(GO_COPY)
    assert fixture
    assert set(migrated) - {"schema_meta"} == set(fixture)
    for table, columns in fixture.items():
        assert migrated[table] == columns, table


def test_the_fx_rates_table_is_freds_and_loaded_at():
    ecb = table_shapes(*_migrations(COLLECTOR))["fx_rates"]
    assert ecb[:-1] == table_shapes(*_migrations(FRED))["fx_rates"]
    assert ecb[-1][:2] == ("loaded_at", "INTEGER")
