"""Standard profile (phase 11): the same seeded run on Kafka, PostgreSQL and S3 (SeaweedFS).

Skipped unless the Compose stack is up and these are set (values for deploy/compose):

    DS_TEST_KAFKA=localhost:9092
    DS_TEST_PG=postgresql+psycopg://datasentinel:datasentinel-dev@localhost:55432
    DS_TEST_S3=http://localhost:9000            (SeaweedFS S3, bucket "warehouse", key datasentinel)
    DS_TEST_S3_SECRET=datasentinel-dev

The pass condition is the reproducibility claim across infrastructures: every gold table from the
standard profile equals the one from the development profile for the same seed.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pyarrow as pa
import pytest
import sqlalchemy as sa

from datasentinel.core.config import Settings
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.runner import Simulation
from tests.conftest import T0

KAFKA, PG, S3 = (os.environ.get(k) for k in ("DS_TEST_KAFKA", "DS_TEST_PG", "DS_TEST_S3"))
pytestmark = pytest.mark.skipif(
    not (KAFKA and PG and S3), reason="needs the Compose stack (DS_TEST_KAFKA, DS_TEST_PG, DS_TEST_S3)"
)
GOLD = ("gold.daily_revenue", "gold.inventory_position", "gold.customer_features", "gold.shipment_sla")
HOURS = 4


def _fresh_databases(run: str) -> tuple[str, str]:
    """Empty catalogue and operational databases for this run, so tests never share state."""
    admin = sa.create_engine(f"{PG}/datasentinel", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        for name in (f"cat_{run}", f"ops_{run}"):
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return f"{PG}/cat_{run}", f"{PG}/ops_{run}"


def _sorted(table: pa.Table) -> pa.Table:
    keys = [
        (name, "ascending") for name in table.column_names if table.schema.field(name).type != pa.float64()
    ]
    return table.sort_by(keys)


def _run(settings: Settings) -> dict[str, pa.Table]:
    config = EnterpriseConfig(seed=11, start=T0, customers=150, products=25, base_orders_per_hour=40)
    sim = Simulation(settings, config)
    try:
        sim.run(HOURS)
        return {t: _sorted(sim.lakehouse.read(t)) for t in GOLD}
    finally:
        sim.close()


def test_standard_profile_reproduces_the_development_profile(tmp_path: Path) -> None:
    run = uuid.uuid4().hex[:8]
    catalog_db, ops_db = _fresh_databases(run)
    standard = Settings(
        data_dir=tmp_path / "standard",
        kafka_bootstrap=KAFKA,
        kafka_prefix=f"run{run}-",
        catalog_db=catalog_db,
        operational_db=ops_db,
        warehouse=f"s3://warehouse/{run}",
        s3_endpoint=S3,
        s3_access_key="datasentinel",
        s3_secret_key=os.environ.get("DS_TEST_S3_SECRET", "datasentinel-dev"),  # type: ignore[arg-type]
    )
    expected = _run(Settings(data_dir=tmp_path / "dev"))
    actual = _run(standard)
    for table in GOLD:
        assert actual[table].num_rows > 0, table
        assert actual[table].equals(expected[table]), table
