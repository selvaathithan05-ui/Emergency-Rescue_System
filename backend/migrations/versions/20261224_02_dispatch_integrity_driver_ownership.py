"""Add driver_user_id FK, partial unique constraints, and status indexes."""

import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261224_02"
down_revision = "20261119_01"
branch_labels = None
depends_on = None


def _index_names(inspector, table_name: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}


def _backfill_unambiguous_driver_ownership(bind) -> None:
    users = bind.execute(
        sa.text("SELECT id, name FROM users WHERE role = 'driver'")
    ).fetchall()
    ambulances = bind.execute(
        sa.text("SELECT id, driver_name FROM ambulances WHERE driver_user_id IS NULL")
    ).fetchall()

    users_by_name: dict[str, list[int]] = {}
    for user_id, name in users:
        key = (name or "").strip().casefold()
        if key:
            users_by_name.setdefault(key, []).append(user_id)

    ambulances_by_name: dict[str, list[int]] = {}
    for ambulance_id, driver_name in ambulances:
        key = (driver_name or "").strip().casefold()
        if key:
            ambulances_by_name.setdefault(key, []).append(ambulance_id)

    # Link only unambiguous 1-to-1 name matches so duplicate or unmatched names stay NULL.
    for key, user_ids in users_by_name.items():
        ambulance_ids = ambulances_by_name.get(key, [])
        if len(user_ids) == 1 and len(ambulance_ids) == 1:
            already_linked = bind.execute(
                sa.text("SELECT 1 FROM ambulances WHERE driver_user_id = :uid LIMIT 1"),
                {"uid": user_ids[0]},
            ).first()
            if already_linked is None:
                bind.execute(
                    sa.text("UPDATE ambulances SET driver_user_id = :uid WHERE id = :aid"),
                    {"uid": user_ids[0], "aid": ambulance_ids[0]},
                )


def _sqlite_has_table_level_driver_fk(bind) -> bool:
    table_sql = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name='ambulances'")
    ).scalar() or ""
    return bool(re.search(r"FOREIGN\s+KEY\s*\(\s*[\"'`]?driver_user_id", table_sql, re.IGNORECASE))


def _sqlite_rebuild_drop_driver_user_id(bind) -> None:
    """Safely rebuild SQLite ambulances table only when a table-level FK prevents DROP COLUMN."""
    pre_violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if pre_violations:
        raise RuntimeError(f"Cannot rebuild ambulances; existing foreign key violations detected: {pre_violations}")

    fk_was_on = bool(bind.exec_driver_sql("PRAGMA foreign_keys").scalar())
    inspector = inspect(bind)
    fk_names = [
        fk["name"]
        for fk in inspector.get_foreign_keys("ambulances")
        if "driver_user_id" in (fk.get("constrained_columns") or []) and fk.get("name")
    ]

    with op.get_context().autocommit_block():
        active_conn = op.get_bind()
        try:
            if fk_was_on:
                active_conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            with op.batch_alter_table("ambulances") as batch_op:
                for fk_name in fk_names:
                    batch_op.drop_constraint(fk_name, type_="foreignkey")
                batch_op.drop_column("driver_user_id")
        finally:
            if fk_was_on:
                active_conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            post_violations = active_conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if post_violations:
                raise RuntimeError(f"Foreign key violations detected after ambulances rebuild: {post_violations}")


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)

    ambulance_cols = {col["name"] for col in inspector.get_columns("ambulances")}
    if "driver_user_id" not in ambulance_cols:
        if bind.dialect.name == "sqlite":
            # Add nullable FK column directly without rebuilding the table so active
            # emergencies referencing ambulances remain intact under PRAGMA foreign_keys=ON.
            op.execute(
                sa.text(
                    "ALTER TABLE ambulances "
                    "ADD COLUMN driver_user_id INTEGER NULL "
                    "REFERENCES users(id) ON DELETE SET NULL"
                )
            )
        else:
            op.add_column("ambulances", sa.Column("driver_user_id", sa.Integer(), nullable=True))
            op.create_foreign_key(
                "fk_ambulances_driver_user_id_users",
                "ambulances",
                "users",
                ["driver_user_id"],
                ["id"],
                ondelete="SET NULL",
            )

    _backfill_unambiguous_driver_ownership(bind)

    inspector = inspect(bind)
    amb_indexes = _index_names(inspector, "ambulances")
    if "ix_ambulances_driver_user_id" not in amb_indexes:
        op.create_index("ix_ambulances_driver_user_id", "ambulances", ["driver_user_id"])
    if "uq_ambulances_driver_user_id" not in amb_indexes:
        op.create_index(
            "uq_ambulances_driver_user_id",
            "ambulances",
            ["driver_user_id"],
            unique=True,
            sqlite_where=sa.text("driver_user_id IS NOT NULL"),
            postgresql_where=sa.text("driver_user_id IS NOT NULL"),
        )
    if "ix_ambulances_status" not in amb_indexes:
        op.create_index("ix_ambulances_status", "ambulances", ["status"])

    em_indexes = _index_names(inspector, "emergencies")
    if "uq_emergencies_active_ambulance" not in em_indexes:
        op.create_index(
            "uq_emergencies_active_ambulance",
            "emergencies",
            ["ambulance_id"],
            unique=True,
            sqlite_where=sa.text("ambulance_id IS NOT NULL AND status NOT IN ('Completed', 'Cancelled')"),
            postgresql_where=sa.text("ambulance_id IS NOT NULL AND status NOT IN ('Completed', 'Cancelled')"),
        )
    if "ix_emergencies_status" not in em_indexes:
        op.create_index("ix_emergencies_status", "emergencies", ["status"])
    if "ix_emergencies_created_at" not in em_indexes:
        op.create_index("ix_emergencies_created_at", "emergencies", ["created_at"])

    inc_indexes = _index_names(inspector, "incidents")
    if "ix_incidents_status" not in inc_indexes:
        op.create_index("ix_incidents_status", "incidents", ["status"])

    j_indexes = _index_names(inspector, "journeys")
    if "ix_journeys_emergency_id" not in j_indexes:
        op.create_index("ix_journeys_emergency_id", "journeys", ["emergency_id"])


def downgrade():
    bind = op.get_bind()
    inspector = inspect(bind)

    j_indexes = _index_names(inspector, "journeys")
    if "ix_journeys_emergency_id" in j_indexes:
        op.drop_index("ix_journeys_emergency_id", table_name="journeys")

    inc_indexes = _index_names(inspector, "incidents")
    if "ix_incidents_status" in inc_indexes:
        op.drop_index("ix_incidents_status", table_name="incidents")

    em_indexes = _index_names(inspector, "emergencies")
    for idx_name in ("ix_emergencies_created_at", "ix_emergencies_status", "uq_emergencies_active_ambulance"):
        if idx_name in em_indexes:
            op.drop_index(idx_name, table_name="emergencies")

    amb_indexes = _index_names(inspector, "ambulances")
    for idx_name in ("ix_ambulances_status", "uq_ambulances_driver_user_id", "ix_ambulances_driver_user_id"):
        if idx_name in amb_indexes:
            op.drop_index(idx_name, table_name="ambulances")

    ambulance_cols = {col["name"] for col in inspector.get_columns("ambulances")}
    if "driver_user_id" in ambulance_cols:
        if bind.dialect.name == "sqlite":
            version = bind.dialect.server_version_info or (0, 0, 0)
            if version >= (3, 35, 0) and not _sqlite_has_table_level_driver_fk(bind):
                # Drop column-level FK directly without rebuilding ambulances.
                op.execute(sa.text("ALTER TABLE ambulances DROP COLUMN driver_user_id"))
            else:
                _sqlite_rebuild_drop_driver_user_id(bind)
        else:
            for fk in inspector.get_foreign_keys("ambulances"):
                if "driver_user_id" in (fk.get("constrained_columns") or []) and fk.get("name"):
                    op.drop_constraint(fk["name"], "ambulances", type_="foreignkey")
            op.drop_column("ambulances", "driver_user_id")
