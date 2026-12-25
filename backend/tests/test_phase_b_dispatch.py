from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.algorithms.routes import ROAD_EDGES, build_graph, optimize_routes, summarize_route
from app.core.config import settings
from app.database import Base, SessionLocal, engine as app_engine, get_db
from app.demo import seed_demo_data
import app.main as app_main
from app.main import app
from app.models import Ambulance, Emergency, Journey, User
from app.security import hash_password


@pytest.fixture
def db_session_factory():
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=test_engine)
    session = SessionLocal(bind=test_engine)
    seed_demo_data(session)
    session.close()
    yield lambda: SessionLocal(bind=test_engine)
    test_engine.dispose()


@pytest.fixture
def client(db_session_factory):
    def override_get_db():
        db = db_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def login(client, email, password="DemoPass123!"):
    response = client.post(
        "/api/v1/auth/login",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


# ---------------------------------------------------------------------------
# 1 & 2. Concurrent Assignment & Duplicate Active Assignment Prevention
# ---------------------------------------------------------------------------


def test_concurrent_ambulance_assignment_allows_only_one_winner(tmp_path, monkeypatch):
    db_file = tmp_path / "concurrent_assign.db"
    db_url = f"sqlite:///{db_file}"
    file_engine = create_engine(db_url, connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(bind=file_engine)
    LocalSession = sessionmaker(bind=file_engine, autoflush=False, autocommit=False)

    db = LocalSession()
    seed_demo_data(db)
    # Create 6 more pending emergencies to compete for available ERS-204 (id=2)
    competing_ids = [2]
    for idx in range(6):
        em = Emergency(
            reference=f"ER-RACE-{idx}",
            category="Medical",
            priority="High",
            pickup_node="central",
            destination_node="hospital",
            status="Pending",
        )
        db.add(em)
        db.flush()
        competing_ids.append(em.id)
    db.commit()
    db.close()

    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(app_main, "SessionLocal", LocalSession)

    def override_get_db():
        session = LocalSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            op_token = login(test_client, "dispatch@ers.local")
            headers = {"Authorization": f"Bearer {op_token}"}

            def attempt_assign(em_id: int):
                return test_client.post(
                    f"/api/v1/emergencies/{em_id}/assign",
                    headers=headers,
                    json={"ambulance_id": 2},
                ).status_code

            with ThreadPoolExecutor(max_workers=len(competing_ids)) as pool:
                statuses = list(pool.map(attempt_assign, competing_ids))

            assert statuses.count(200) == 1
            assert statuses.count(409) == len(competing_ids) - 1

            check_db = LocalSession()
            try:
                amb = check_db.get(Ambulance, 2)
                assert amb.status == "Assigned"
                active_assigned = check_db.query(Emergency).filter(
                    Emergency.ambulance_id == 2,
                    Emergency.status.notin_(["Completed", "Cancelled"]),
                ).all()
                assert len(active_assigned) == 1
            finally:
                check_db.close()
    finally:
        app.dependency_overrides.clear()
        file_engine.dispose()


def test_duplicate_and_invalid_assignments_rejected(client, db_session_factory):
    op_token = login(client, "dispatch@ers.local")
    headers = {"Authorization": f"Bearer {op_token}"}

    # Already-assigned ERS-101 (id=1) cannot be assigned to pending ER-DEMO-002 (id=2)
    res_busy_amb = client.post("/api/v1/emergencies/2/assign", headers=headers, json={"ambulance_id": 1})
    assert res_busy_amb.status_code == 409

    # Available ERS-204 (id=2) cannot overwrite already-assigned ER-DEMO-001 (id=1)
    res_busy_em = client.post("/api/v1/emergencies/1/assign", headers=headers, json={"ambulance_id": 2})
    assert res_busy_em.status_code == 409

    # Verify ERS-204 remained Available and ER-DEMO-001 stayed with ERS-101
    ambs = client.get("/api/v1/ambulances", headers=headers).json()
    assert next(a for a in ambs if a["id"] == 2)["status"] == "Available"
    ems = client.get("/api/v1/emergencies", headers=headers).json()
    assert next(e for e in ems if e["id"] == 1)["ambulance_id"] == 1

    # Cannot assign to a Cancelled or Completed emergency
    cancel_res = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": "Cancelled"})
    assert cancel_res.status_code == 200
    closed_assign = client.post("/api/v1/emergencies/2/assign", headers=headers, json={"ambulance_id": 2})
    assert closed_assign.status_code == 409

    # Partial unique index enforces single active emergency per ambulance even at raw SQL/ORM layer
    db = db_session_factory()
    try:
        db.add(Emergency(
            reference="ER-DUP-DB",
            category="Trauma",
            priority="High",
            pickup_node="central",
            destination_node="hospital",
            status="Dispatched",
            ambulance_id=1,
        ))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Closed historical emergencies CAN share the same ambulance_id without violating partial index
        db.add(Emergency(
            reference="ER-HIST-1",
            category="Trauma",
            priority="Low",
            pickup_node="central",
            destination_node="hospital",
            status="Completed",
            ambulance_id=1,
        ))
        db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3, 4, 5 & 9. Emergency/Ambulance State Machines, Release & Dashboard Counts
# ---------------------------------------------------------------------------


def test_full_lifecycle_synchronizes_ambulance_and_dashboard_counts(client):
    op_token = login(client, "dispatch@ers.local")
    headers = {"Authorization": f"Bearer {op_token}"}

    # Initial seeded dashboard counts: ERS-101 Assigned, ERS-204 Available, ERS-305 Available
    ov0 = client.get("/api/v1/dashboard/overview", headers=headers).json()
    assert ov0["active_emergencies"] == 2
    assert ov0["available_ambulances"] == 2
    assert ov0["assigned_ambulances"] == 1
    assert ov0["en_route_ambulances"] == 0
    assert ov0["transporting_ambulances"] == 0
    assert ov0["responding_ambulances"] == 1
    assert ov0["completed_journeys"] == 0

    # Assign ERS-204 (id=2) to ER-DEMO-002 (id=2)
    assign_res = client.post("/api/v1/emergencies/2/assign", headers=headers, json={"ambulance_id": 2})
    assert assign_res.status_code == 200
    assert assign_res.json()["status"] == "Ambulance Assigned"

    ov1 = client.get("/api/v1/dashboard/overview", headers=headers).json()
    assert ov1["available_ambulances"] == 1
    assert ov1["assigned_ambulances"] == 2
    assert ov1["responding_ambulances"] == 2

    # Dispatched -> ambulance En Route
    r = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": "Dispatched"})
    assert r.status_code == 200
    ambs = client.get("/api/v1/ambulances", headers=headers).json()
    assert next(a for a in ambs if a["id"] == 2)["status"] == "En Route"

    ov2 = client.get("/api/v1/dashboard/overview", headers=headers).json()
    assert ov2["assigned_ambulances"] == 1
    assert ov2["en_route_ambulances"] == 1
    assert ov2["responding_ambulances"] == 2

    # En Route to Pickup -> ambulance stays En Route
    r = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": "En Route to Pickup"})
    assert r.status_code == 200
    ambs = client.get("/api/v1/ambulances", headers=headers).json()
    assert next(a for a in ambs if a["id"] == 2)["status"] == "En Route"

    # Patient Picked Up -> ambulance Transporting Patient
    r = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": "Patient Picked Up"})
    assert r.status_code == 200
    ambs = client.get("/api/v1/ambulances", headers=headers).json()
    assert next(a for a in ambs if a["id"] == 2)["status"] == "Transporting Patient"

    ov3 = client.get("/api/v1/dashboard/overview", headers=headers).json()
    assert ov3["en_route_ambulances"] == 0
    assert ov3["transporting_ambulances"] == 1
    assert ov3["responding_ambulances"] == 2

    # En Route to Hospital -> ambulance stays Transporting Patient
    r = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": "En Route to Hospital"})
    assert r.status_code == 200

    # Completed -> ambulance released to Available and can be reassigned
    r = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": "Completed"})
    assert r.status_code == 200
    ambs = client.get("/api/v1/ambulances", headers=headers).json()
    assert next(a for a in ambs if a["id"] == 2)["status"] == "Available"

    ov4 = client.get("/api/v1/dashboard/overview", headers=headers).json()
    assert ov4["active_emergencies"] == 1
    assert ov4["available_ambulances"] == 2
    assert ov4["transporting_ambulances"] == 0
    assert ov4["responding_ambulances"] == 1
    assert ov4["completed_journeys"] == 1

    # Released ambulance can immediately take a new emergency
    new_em = client.post(
        "/api/v1/emergencies",
        headers=headers,
        json={"category": "Medical", "priority": "Medium", "pickup_node": "central", "destination_node": "hospital"},
    ).json()
    reassigned = client.post(
        f"/api/v1/emergencies/{new_em['id']}/assign",
        headers=headers,
        json={"ambulance_id": 2},
    )
    assert reassigned.status_code == 200


def test_invalid_emergency_and_ambulance_transitions_rejected_atomically(client, db_session_factory):
    op_token = login(client, "dispatch@ers.local")
    headers = {"Authorization": f"Bearer {op_token}"}

    # Pending (id=2) cannot skip to Dispatched or Completed
    for bad_status in ("Dispatched", "En Route to Pickup", "Patient Picked Up", "En Route to Hospital", "Completed"):
        res = client.put("/api/v1/emergencies/2/status", headers=headers, json={"status": bad_status})
        assert res.status_code == 409

    # Ambulance Assigned (id=1) cannot skip straight to Patient Picked Up or Completed
    for bad_skip in ("Patient Picked Up", "En Route to Hospital", "Completed"):
        res = client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": bad_skip})
        assert res.status_code == 409

    # Advance id=1 cleanly to Patient Picked Up, then verify backwards transitions are blocked
    assert client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": "Dispatched"}).status_code == 200
    assert client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": "Patient Picked Up"}).status_code == 200
    for backwards in ("Dispatched", "En Route to Pickup"):
        assert client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": backwards}).status_code == 409

    # Cancellation transitions to Available, and terminal Cancelled cannot transition further
    assert client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": "Cancelled"}).status_code == 200
    ambs = client.get("/api/v1/ambulances", headers=headers).json()
    assert next(a for a in ambs if a["id"] == 1)["status"] == "Available"
    assert client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": "Dispatched"}).status_code == 409
    assert client.put("/api/v1/emergencies/1/status", headers=headers, json={"status": "Cancelled"}).status_code == 409

    # Invalid ambulance state in DB blocks emergency progression without partial mutation
    db = db_session_factory()
    try:
        db.execute(text("UPDATE ambulances SET status = 'Out of Service' WHERE id = 2"))
        db.add(Emergency(
            reference="ER-CORRUPT-AMB",
            category="Cardiac",
            priority="High",
            pickup_node="central",
            destination_node="hospital",
            status="Ambulance Assigned",
            ambulance_id=2,
        ))
        db.commit()
        corrupt_em_id = db.query(Emergency).filter(Emergency.reference == "ER-CORRUPT-AMB").first().id
    finally:
        db.close()

    fail_res = client.put(f"/api/v1/emergencies/{corrupt_em_id}/status", headers=headers, json={"status": "Dispatched"})
    assert fail_res.status_code == 409

    db = db_session_factory()
    try:
        assert db.get(Emergency, corrupt_em_id).status == "Ambulance Assigned"
        assert db.get(Ambulance, 2).status == "Out of Service"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. Driver Ownership via driver_user_id (No String-Matching)
# ---------------------------------------------------------------------------


def test_driver_ownership_uses_foreign_key_not_display_name(client, db_session_factory):
    admin_token = login(client, "admin@ers.local")
    driver_token = login(client, "driver@ers.local")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    drv_headers = {"Authorization": f"Bearer {driver_token}"}

    # Rename the legitimate driver in DB; access via driver_user_id must survive name change
    db = db_session_factory()
    try:
        legit_driver = db.query(User).filter(User.email == "driver@ers.local").first()
        legit_driver.name = "Arjun Kumar"
        db.commit()
    finally:
        db.close()

    assert client.get("/api/v1/ambulances", headers=drv_headers).json()[0]["id"] == 1
    assert len(client.get("/api/v1/emergencies", headers=drv_headers).json()) == 1
    assert client.post("/api/v1/tracking/location", headers=drv_headers, json={"source": "simulated", "node_id": "lake"}).status_code == 200

    # Create a second driver with the SAME display name "A. Kumar" (or "Arjun Kumar") -> must NOT access ERS-101
    impersonator = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={"name": "A. Kumar", "email": "other-kumar@ers.local", "password": "DriverPassword123!", "role": "driver"},
    )
    assert impersonator.status_code == 201
    other_token = login(client, "other-kumar@ers.local", "DriverPassword123!")
    other_headers = {"Authorization": f"Bearer {other_token}"}

    assert client.get("/api/v1/ambulances", headers=other_headers).json() == []
    assert client.get("/api/v1/map", headers=other_headers).json()["ambulances"] == []
    assert client.get("/api/v1/emergencies", headers=other_headers).json() == []
    assert client.put("/api/v1/emergencies/1/status", headers=other_headers, json={"status": "Dispatched"}).status_code == 403
    assert client.post("/api/v1/tracking/location", headers=other_headers, json={"source": "gps", "latitude": 9.9, "longitude": 78.1}).status_code == 422

    # Admin ambulance creation validates driver_user_id role, uniqueness, and existence
    op_user = db_session_factory()
    try:
        op_id = op_user.query(User).filter(User.email == "dispatch@ers.local").first().id
        legit_id = op_user.query(User).filter(User.email == "driver@ers.local").first().id
    finally:
        op_user.close()

    assert client.post("/api/v1/ambulances", headers=admin_headers, json={"vehicle_number": "ERS-X1", "driver_name": "Missing", "driver_user_id": 99999}).status_code == 404
    assert client.post("/api/v1/ambulances", headers=admin_headers, json={"vehicle_number": "ERS-X2", "driver_name": "Op", "driver_user_id": op_id}).status_code == 422
    assert client.post("/api/v1/ambulances", headers=admin_headers, json={"vehicle_number": "ERS-X3", "driver_name": "Arjun", "driver_user_id": legit_id}).status_code == 409


# ---------------------------------------------------------------------------
# 7. Alembic Migration Upgrade & Downgrade + Unambiguous Backfill
# ---------------------------------------------------------------------------


def test_alembic_upgrade_backfill_and_downgrade(tmp_path, monkeypatch):
    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    mig_db = tmp_path / "migration_test.db"
    mig_url = f"sqlite:///{mig_db}"
    monkeypatch.setattr(settings, "database_url", mig_url)
    alembic_cfg = AlembicConfig(str(alembic_ini))

    # 1. Start at baseline 20261119_01
    command.upgrade(alembic_cfg, "20261119_01")

    mig_engine = create_engine(mig_url, connect_args={"check_same_thread": False})
    with mig_engine.begin() as conn:
        pw = hash_password("DemoPass123!")
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (1, 'A. Kumar', 'ak@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (2, 'Dup Driver', 'dup1@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (3, 'Dup Driver', 'dup2@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (4, 'NonDriver', 'nd@ers.local', :pw, 'operator', CURRENT_TIMESTAMP)"), {"pw": pw})

        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (1, 'ERS-101', 'A. Kumar', 'Available', 'central', 'simulated', CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (2, 'ERS-204', 'M. Patel', 'Available', 'lake', 'simulated', CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (3, 'ERS-305', 'Dup Driver', 'Available', 'north', 'simulated', CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (4, 'ERS-406', 'NonDriver', 'Available', 'east', 'simulated', CURRENT_TIMESTAMP)"))

    # 2. Upgrade to head (20261224_02)
    command.upgrade(alembic_cfg, "head")

    with mig_engine.connect() as conn:
        inspector = inspect(conn)
        cols = {c["name"] for c in inspector.get_columns("ambulances")}
        assert "driver_user_id" in cols
        amb_idx = {i["name"] for i in inspector.get_indexes("ambulances")}
        assert "uq_ambulances_driver_user_id" in amb_idx
        em_idx = {i["name"] for i in inspector.get_indexes("emergencies")}
        assert "uq_emergencies_active_ambulance" in em_idx

        rows = {
            r[0]: r[1]
            for r in conn.execute(text("SELECT vehicle_number, driver_user_id FROM ambulances")).fetchall()
        }
        assert rows["ERS-101"] == 1        # Unambiguous driver match backfilled
        assert rows["ERS-204"] is None     # Unmatched demo driver remains NULL
        assert rows["ERS-305"] is None     # Ambiguous duplicate name remains NULL
        assert rows["ERS-406"] is None     # Non-driver user remains NULL

    # Verify ON DELETE SET NULL works on migrated schema
    with mig_engine.begin() as conn:
        conn.execute(text("DELETE FROM users WHERE id = 1"))
        uid = conn.execute(text("SELECT driver_user_id FROM ambulances WHERE id = 1")).scalar_one()
        assert uid is None

    # 3. Downgrade back to 20261119_01 and re-upgrade cleanly
    command.downgrade(alembic_cfg, "20261119_01")
    with mig_engine.connect() as conn:
        cols_after_down = {c["name"] for c in inspect(conn).get_columns("ambulances")}
        assert "driver_user_id" not in cols_after_down

    command.upgrade(alembic_cfg, "head")
    with mig_engine.connect() as conn:
        cols_after_up = {c["name"] for c in inspect(conn).get_columns("ambulances")}
        assert "driver_user_id" in cols_after_up

    mig_engine.dispose()

    # 4. Also verify fresh empty DB upgrades straight from None -> head without errors
    fresh_db = tmp_path / "fresh_migration.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{fresh_db}")
    command.upgrade(alembic_cfg, "head")
    fresh_engine = create_engine(f"sqlite:///{fresh_db}")
    try:
        with fresh_engine.connect() as conn:
            assert "driver_user_id" in {c["name"] for c in inspect(conn).get_columns("ambulances")}
    finally:
        fresh_engine.dispose()


def test_alembic_sqlite_fk_enforced_upgrade_and_downgrade_with_active_emergencies(tmp_path, monkeypatch):
    """Reproduce real ers.db 20261119_01 schema with active emergency FK rows under PRAGMA foreign_keys=ON."""
    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    legacy_db = tmp_path / "legacy_with_emergencies.db"
    legacy_url = f"sqlite:///{legacy_db}"
    monkeypatch.setattr(settings, "database_url", legacy_url)
    alembic_cfg = AlembicConfig(str(alembic_ini))

    legacy_engine = create_engine(legacy_url, connect_args={"check_same_thread": False})
    with legacy_engine.begin() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"))
        conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261119_01')"))
        conn.execute(text("CREATE TABLE users (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR(120) NOT NULL, email VARCHAR(255) NOT NULL UNIQUE, password_hash VARCHAR(255) NOT NULL, role VARCHAR(30) NOT NULL, created_at DATETIME NOT NULL)"))
        conn.execute(text("CREATE TABLE ambulances (id INTEGER NOT NULL PRIMARY KEY, vehicle_number VARCHAR(30) NOT NULL UNIQUE, driver_name VARCHAR(120) NOT NULL, status VARCHAR(30) NOT NULL, node_id VARCHAR(50) NOT NULL, location_source VARCHAR(20) NOT NULL, last_seen DATETIME NOT NULL, latitude FLOAT, longitude FLOAT)"))
        conn.execute(text("CREATE TABLE emergencies (id INTEGER NOT NULL PRIMARY KEY, reference VARCHAR(50) NOT NULL UNIQUE, category VARCHAR(100) NOT NULL, priority VARCHAR(20) NOT NULL, pickup_node VARCHAR(50) NOT NULL, destination_node VARCHAR(50) NOT NULL, pickup_label VARCHAR(255), pickup_latitude FLOAT, pickup_longitude FLOAT, destination_label VARCHAR(255), destination_latitude FLOAT, destination_longitude FLOAT, status VARCHAR(40) NOT NULL, ambulance_id INTEGER REFERENCES ambulances(id), created_at DATETIME NOT NULL)"))
        conn.execute(text("CREATE TABLE incidents (id INTEGER NOT NULL PRIMARY KEY, incident_type VARCHAR(40) NOT NULL, edge_id VARCHAR(50), latitude FLOAT, longitude FLOAT, severity INTEGER NOT NULL, description TEXT NOT NULL, status VARCHAR(20) NOT NULL, reported_by VARCHAR(120) NOT NULL, source VARCHAR(40) NOT NULL, external_id VARCHAR(120), created_at DATETIME NOT NULL)"))
        conn.execute(text("CREATE TABLE journeys (id INTEGER NOT NULL PRIMARY KEY, emergency_id INTEGER NOT NULL REFERENCES emergencies(id), route_name VARCHAR(50) NOT NULL, node_path TEXT NOT NULL, route_geometry TEXT, route_mode VARCHAR(20) NOT NULL, provider VARCHAR(40), distance_km FLOAT NOT NULL, duration_minutes FLOAT NOT NULL, created_at DATETIME NOT NULL)"))
        conn.execute(text("CREATE TABLE notifications (id INTEGER NOT NULL PRIMARY KEY, category VARCHAR(40) NOT NULL, message TEXT NOT NULL, created_at DATETIME NOT NULL)"))
        conn.execute(text("CREATE TABLE hospitals (id INTEGER NOT NULL PRIMARY KEY, source_id VARCHAR(80) NOT NULL UNIQUE, name VARCHAR(255) NOT NULL, latitude FLOAT NOT NULL, longitude FLOAT NOT NULL, address TEXT, source VARCHAR(40) NOT NULL, updated_at DATETIME NOT NULL)"))

        pw = hash_password("DemoPass123!")
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (1, 'Demo Administrator', 'admin@ers.local', :pw, 'admin', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (2, 'Demo Dispatcher', 'dispatch@ers.local', :pw, 'operator', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (3, 'A. Kumar', 'driver@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (4, 'Dup Driver', 'dup1@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": pw})
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (5, 'Dup Driver', 'dup2@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": pw})

        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (1, 'ERS-101', 'A. Kumar', 'Available', 'central', 'simulated', CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (2, 'ERS-204', 'M. Patel', 'En Route', 'lake', 'simulated', CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO ambulances (id, vehicle_number, driver_name, status, node_id, location_source, last_seen) VALUES (3, 'ERS-305', 'Dup Driver', 'Available', 'north', 'simulated', CURRENT_TIMESTAMP)"))

        conn.execute(text("INSERT INTO emergencies (id, reference, category, priority, pickup_node, destination_node, status, ambulance_id, created_at) VALUES (1, 'ER-DEMO-001', 'Cardiac', 'Critical', 'market', 'hospital', 'Ambulance Assigned', 1, CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO emergencies (id, reference, category, priority, pickup_node, destination_node, status, ambulance_id, created_at) VALUES (2, 'ER-DEMO-002', 'Road injury', 'High', 'north', 'hospital', 'Pending', NULL, CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO emergencies (id, reference, category, priority, pickup_node, destination_node, status, ambulance_id, created_at) VALUES (3, 'ER-HIST-001', 'Medical', 'Low', 'central', 'hospital', 'Completed', 1, CURRENT_TIMESTAMP)"))

    # 1. Upgrade from 20261119_01 -> head with active emergency FK rows intact
    command.upgrade(alembic_cfg, "head")

    with legacy_engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
        inspector = inspect(conn)
        assert "driver_user_id" in {c["name"] for c in inspector.get_columns("ambulances")}
        amb_idx = {i["name"] for i in inspector.get_indexes("ambulances")}
        assert {"ix_ambulances_driver_user_id", "uq_ambulances_driver_user_id", "ix_ambulances_status"}.issubset(amb_idx)
        em_idx = {i["name"] for i in inspector.get_indexes("emergencies")}
        assert {"uq_emergencies_active_ambulance", "ix_emergencies_status", "ix_emergencies_created_at"}.issubset(em_idx)

        # 2 & 3. Original records, references, and unambiguous backfill verified
        amb_rows = {
            r[0]: r[1]
            for r in conn.execute(text("SELECT vehicle_number, driver_user_id FROM ambulances")).fetchall()
        }
        assert amb_rows == {"ERS-101": 3, "ERS-204": None, "ERS-305": None}
        em_rows = conn.execute(text("SELECT reference, status, ambulance_id FROM emergencies ORDER BY id")).fetchall()
        assert em_rows == [
            ("ER-DEMO-001", "Ambulance Assigned", 1),
            ("ER-DEMO-002", "Pending", None),
            ("ER-HIST-001", "Completed", 1),
        ]

        # 4. FK enforcement on driver_user_id
        fk_list = conn.execute(text("PRAGMA foreign_key_list(ambulances)")).fetchall()
        assert any(row[2] == "users" and row[3] == "driver_user_id" and row[6] == "SET NULL" for row in fk_list)

    # Verify invalid driver_user_id rejected by SQLite FK
    with legacy_engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(text("UPDATE ambulances SET driver_user_id = 99999 WHERE id = 2"))

    # 5. Verify partial unique indexes on non-null driver_user_id & active emergencies
    with legacy_engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(text("UPDATE ambulances SET driver_user_id = 3 WHERE id = 2"))
    with legacy_engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO emergencies (reference, category, priority, pickup_node, destination_node, status, ambulance_id, created_at) VALUES ('ER-DUP-ACT', 'Medical', 'High', 'central', 'hospital', 'Dispatched', 1, CURRENT_TIMESTAMP)"))

    # Verify ON DELETE SET NULL on driver_user_id when deleting user 3
    with legacy_engine.begin() as conn:
        conn.execute(text("DELETE FROM users WHERE id = 3"))
        assert conn.execute(text("SELECT driver_user_id FROM ambulances WHERE id = 1")).scalar_one() is None
        # Re-insert driver user and re-link before testing downgrade -> re-upgrade
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (3, 'A. Kumar', 'driver@ers.local', :pw, 'driver', CURRENT_TIMESTAMP)"), {"pw": hash_password("DemoPass123!")})
        conn.execute(text("UPDATE ambulances SET driver_user_id = 3 WHERE id = 1"))

    # 6. Downgrade to 20261119_01 while emergencies still reference ambulances
    command.downgrade(alembic_cfg, "20261119_01")
    with legacy_engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
        inspector = inspect(conn)
        assert "driver_user_id" not in {c["name"] for c in inspector.get_columns("ambulances")}
        assert conn.execute(text("SELECT reference, ambulance_id FROM emergencies ORDER BY id")).fetchall() == [
            ("ER-DEMO-001", 1),
            ("ER-DEMO-002", None),
            ("ER-HIST-001", 1),
        ]

    # 7. Upgrade again to head
    command.upgrade(alembic_cfg, "head")
    with legacy_engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
        assert conn.execute(text("SELECT driver_user_id FROM ambulances WHERE id = 1")).scalar_one() == 3

    legacy_engine.dispose()


# ---------------------------------------------------------------------------
# 8. Route Reliability & Consistent Cost Calculations
# ---------------------------------------------------------------------------


def test_route_reliability_and_consistent_scoring():
    # All baseline demo edges should be healthy (0.80..1.0), never inverted 0.05..0.16
    for *_rest, reliability in ROAD_EDGES:
        assert 0.80 <= reliability <= 1.0

    routes = optimize_routes("central", "hospital", priority="Critical")
    assert len(routes) >= 3
    assert routes[0]["cost"] <= routes[1]["cost"] <= routes[2]["cost"]
    assert 0.80 <= routes[0]["reliability"] <= 1.0

    # summarize_route must match optimize_routes cost identically
    graph = build_graph()
    summary = summarize_route(graph, routes[0]["nodes"], priority="Critical", name="Route A")
    assert summary["cost"] == routes[0]["cost"]

    # Incidents monotonically lower reliability and raise cost
    class MockIncident:
        def __init__(self, edge_id, incident_type, severity, status="Verified"):
            self.edge_id = edge_id
            self.incident_type = incident_type
            self.severity = severity
            self.status = status

    sev2_routes = optimize_routes("central", "hospital", priority="High", incidents=[MockIncident("lake-hospital", "Accident", 2)])
    sev5_routes = optimize_routes("central", "hospital", priority="High", incidents=[MockIncident("lake-hospital", "Accident", 5)])

    baseline_path = summarize_route(build_graph(), ["central", "lake", "hospital"], priority="High")
    sev2_path = summarize_route(build_graph([MockIncident("lake-hospital", "Accident", 2)]), ["central", "lake", "hospital"], priority="High")
    sev5_path = summarize_route(build_graph([MockIncident("lake-hospital", "Accident", 5)]), ["central", "lake", "hospital"], priority="High")

    assert baseline_path["reliability"] > sev2_path["reliability"] > sev5_path["reliability"]
    assert baseline_path["cost"] < sev2_path["cost"] < sev5_path["cost"]
    assert sev2_routes[0]["cost"] <= sev5_routes[0]["cost"]


# ---------------------------------------------------------------------------
# 10. SQLite Foreign-Key Enforcement
# ---------------------------------------------------------------------------


def test_sqlite_foreign_keys_enforced(db_session_factory):
    with app_engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1

    db = db_session_factory()
    try:
        assert db.execute(text("PRAGMA foreign_keys")).scalar_one() == 1

        # Dangling ambulance_id on emergencies rejected
        db.add(Emergency(
            reference="ER-BAD-FK",
            category="Medical",
            priority="Low",
            pickup_node="central",
            destination_node="hospital",
            status="Pending",
            ambulance_id=99999,
        ))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Dangling emergency_id on journeys rejected
        db.add(Journey(
            emergency_id=99999,
            route_name="Route X",
            node_path='["central", "hospital"]',
            distance_km=1.0,
            duration_minutes=2.0,
        ))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.close()
