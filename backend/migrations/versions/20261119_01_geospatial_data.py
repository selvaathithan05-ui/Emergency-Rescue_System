"""Add geospatial fields, provider route metadata, and hospitals."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

from app.database import Base
import app.models

revision = "20261119_01"
down_revision = None
branch_labels = None
depends_on = None


NEW_COLUMNS = {
    "ambulances": [
        ("latitude", sa.Float(), True),
        ("longitude", sa.Float(), True),
    ],
    "emergencies": [
        ("pickup_label", sa.String(255), True),
        ("pickup_latitude", sa.Float(), True),
        ("pickup_longitude", sa.Float(), True),
        ("destination_label", sa.String(255), True),
        ("destination_latitude", sa.Float(), True),
        ("destination_longitude", sa.Float(), True),
    ],
    "incidents": [
        ("latitude", sa.Float(), True),
        ("longitude", sa.Float(), True),
        ("source", sa.String(40), False),
        ("external_id", sa.String(120), True),
    ],
    "journeys": [
        ("route_geometry", sa.Text(), True),
        ("route_mode", sa.String(20), False),
        ("provider", sa.String(40), True),
    ],
}


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table, columns in NEW_COLUMNS.items():
        if table not in existing_tables:
            continue
        existing_columns = {column["name"] for column in inspect(bind).get_columns(table)}
        for name, column_type, nullable in columns:
            if name not in existing_columns:
                server_default = "demo" if name == "route_mode" else "user_report" if name == "source" else None
                op.add_column(
                    table,
                    sa.Column(name, column_type, nullable=nullable, server_default=server_default),
                )


def downgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    for table, columns in reversed(list(NEW_COLUMNS.items())):
        if table not in inspector.get_table_names():
            continue
        existing_columns = {column["name"] for column in inspect(bind).get_columns(table)}
        for name, _, _ in reversed(columns):
            if name in existing_columns:
                op.drop_column(table, name)
    if "hospitals" in inspect(bind).get_table_names():
        op.drop_table("hospitals")
