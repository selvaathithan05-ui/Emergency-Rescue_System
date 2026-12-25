import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from jose import jwt
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from app.bootstrap import ensure_bootstrap_admin, validate_production_settings
from app.core.config import settings
from app.database import Base, SessionLocal, get_db
from app.demo import seed_demo_data
from app.main import ConnectionManager, app
from app.models import Emergency, Incident, Journey, User
from app.security import ALGORITHM, hash_password, verify_password
from app.services.geospatial import GeospatialServiceError
from app.services.routing import recalculate_emergency_route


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
# 1. Public Registration Privilege Escalation, Allowlists, and Admin Bootstrap
# ---------------------------------------------------------------------------


def test_public_registration_creates_viewer_and_blocks_protected_endpoints(client, monkeypatch):
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Public User",
            "email": "viewer@example.com",
            "password": "ViewerPassword123!",
        },
    )
    assert reg.status_code == 200
    assert reg.json()["role"] == "viewer"

    for bad_role in ("admin", "operator", "driver", "viewer"):
        elevated = client.post(
            "/api/v1/auth/register",
            json={
                "name": "Role Injector",
                "email": f"inject-{bad_role}@example.com",
                "password": "ViewerPassword123!",
                "role": bad_role,
            },
        )
        assert elevated.status_code == 422

    viewer_token = login(client, "viewer@example.com", "ViewerPassword123!")
    headers = {"Authorization": f"Bearer {viewer_token}"}

    # Viewer can inspect their own identity
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["role"] == "viewer"

    monkeypatch.setattr("app.main.search_places", lambda q: {"results": []})
    monkeypatch.setattr("app.main.search_hospitals", lambda lat, lon, r: {"hospitals": []})

    protected_calls = [
        ("GET", "/api/v1/dashboard/overview", None),
        ("GET", "/api/v1/map", None),
        ("GET", "/api/v1/ambulances", None),
        ("POST", "/api/v1/ambulances", {"vehicle_number": "ERS-999", "driver_name": "X"}),
        ("GET", "/api/v1/emergencies", None),
        ("POST", "/api/v1/emergencies", {"category": "Medical", "priority": "High", "pickup_node": "central", "destination_node": "hospital"}),
        ("POST", "/api/v1/emergencies/2/assign", {"ambulance_id": 1}),
        ("PUT", "/api/v1/emergencies/1/status", {"status": "Dispatched"}),
        ("POST", "/api/v1/routes/optimize", {"start_node": "central", "destination_node": "hospital"}),
        ("POST", "/api/v1/routes/directions", {"start_latitude": 9.92, "start_longitude": 78.11, "destination_latitude": 9.93, "destination_longitude": 78.12}),
        ("POST", "/api/v1/places/search", {"query": "Madurai"}),
        ("GET", "/api/v1/places/hospitals?latitude=9.92&longitude=78.11", None),
        ("GET", "/api/v1/emergencies/1/routes", None),
        ("POST", "/api/v1/predictions/travel-time", {"distance_km": 5, "traffic_level": 0.2, "time_of_day": 10, "day_of_week": 1, "incident_count": 0, "road_type": "urban", "historical_average_minutes": 10}),
        ("GET", "/api/v1/incidents", None),
        ("POST", "/api/v1/incidents", {"incident_type": "Closure", "edge_id": "central-market", "severity": 4}),
        ("PUT", "/api/v1/incidents/2/verify", None),
        ("PUT", "/api/v1/incidents/1/resolve", None),
        ("POST", "/api/v1/tracking/location", {"source": "gps", "latitude": 9.92, "longitude": 78.12}),
        ("GET", "/api/v1/notifications", None),
        ("POST", "/api/v1/admin/users", {"name": "New Op", "email": "op@example.com", "password": "OperatorPassword1!", "role": "operator"}),
    ]
    for method, path, payload in protected_calls:
        res = client.request(method, path, headers=headers, json=payload)
        assert res.status_code == 403, f"Expected 403 for viewer on {method} {path}, got {res.status_code}"


def test_admin_user_creation_and_existing_admin_preserved(client):
    admin_token = login(client, "admin@ers.local")
    operator_token = login(client, "dispatch@ers.local")
    driver_token = login(client, "driver@ers.local")

    for non_admin_token in (operator_token, driver_token):
        forbidden = client.post(
            "/api/v1/admin/users",
            headers={"Authorization": f"Bearer {non_admin_token}"},
            json={
                "name": "Unauthorized Op",
                "email": "unauth-op@example.com",
                "password": "ValidPassword123!",
                "role": "operator",
            },
        )
        assert forbidden.status_code == 403

    created = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "name": "M. Patel",
            "email": "mpatel@ers.local",
            "password": "DriverPassword123!",
            "role": "driver",
        },
    )
    assert created.status_code == 201
    assert created.json()["role"] == "driver"

    duplicate = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "name": "Duplicate",
            "email": "mpatel@ers.local",
            "password": "DriverPassword123!",
            "role": "driver",
        },
    )
    assert duplicate.status_code == 409

    # New driver can log in
    new_driver_token = login(client, "mpatel@ers.local", "DriverPassword123!")
    assert new_driver_token

    # Existing admin remains intact and active
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "admin@ers.local"
    assert me.json()["role"] == "admin"


def test_bootstrap_admin_and_production_secret_validation(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal(bind=engine)
    try:
        # Empty DB gets initial admin via bootstrap
        created = ensure_bootstrap_admin(
            db,
            email="root@ers.example",
            password="StrongBootstrapPassword123!",
            name="Root Admin",
        )
        assert created is not None
        assert created.role == "admin"
        assert created.email == "root@ers.example"

        # Second call does not duplicate or overwrite existing admin
        second = ensure_bootstrap_admin(
            db,
            email="other-admin@ers.example",
            password="AnotherStrongPassword123!",
        )
        assert second is None
        assert db.query(User).filter(User.role == "admin").count() == 1
    finally:
        db.close()
        engine.dispose()

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "secret_key", "replace-this-demo-key-before-deployment")
    with pytest.raises(RuntimeError):
        validate_production_settings()

    monkeypatch.setattr(settings, "secret_key", "short-secret")
    with pytest.raises(RuntimeError):
        validate_production_settings()

    monkeypatch.setattr(settings, "secret_key", "A" * 32)
    validate_production_settings()


# ---------------------------------------------------------------------------
# 2. WebSocket Authorization and Role/Ownership Scoped Broadcasts
# ---------------------------------------------------------------------------


def test_websocket_rejects_unauthorized_deleted_and_viewer_users(client, db_session_factory):
    # Register a viewer
    reg = client.post(
        "/api/v1/auth/register",
        json={"name": "WS Viewer", "email": "ws-viewer@example.com", "password": "ViewerPassword123!"},
    )
    assert reg.status_code == 200
    viewer_token = login(client, "ws-viewer@example.com", "ViewerPassword123!")

    # Expired token
    expired_token = jwt.encode(
        {"sub": "1", "role": "admin", "exp": datetime.now(timezone.utc) - timedelta(minutes=5)},
        settings.secret_key,
        algorithm=ALGORITHM,
    )
    # Deleted / nonexistent user ID
    ghost_token = jwt.encode(
        {"sub": "99999", "role": "admin", "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        settings.secret_key,
        algorithm=ALGORITHM,
    )

    for endpoint in ("/ws/live-map", "/ws/notifications"):
        for bad_url in (
            endpoint,
            f"{endpoint}?token=invalid.jwt.token",
            f"{endpoint}?token={expired_token}",
            f"{endpoint}?token={ghost_token}",
            f"{endpoint}?token={viewer_token}",
        ):
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(bad_url):
                    pass
            assert exc_info.value.code == 1008


def test_websocket_broadcasts_are_role_and_ownership_scoped(client):
    admin_token = login(client, "admin@ers.local")
    operator_token = login(client, "dispatch@ers.local")
    driver1_token = login(client, "driver@ers.local")  # A. Kumar -> ERS-101 (id=1)

    # Provision a second driver mapped to a separate ambulance via driver_user_id
    created = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "name": "M. Patel",
            "email": "driver2@ers.local",
            "password": "DriverPassword123!",
            "role": "driver",
        },
    )
    assert created.status_code == 201
    driver2_id = created.json()["id"]
    amb2 = client.post(
        "/api/v1/ambulances",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"vehicle_number": "ERS-902", "driver_name": "M. Patel", "driver_user_id": driver2_id},
    )
    assert amb2.status_code == 200
    driver2_token = login(client, "driver2@ers.local", "DriverPassword123!")

    with (
        client.websocket_connect(f"/ws/live-map?token={operator_token}") as ws_op,
        client.websocket_connect(f"/ws/live-map?token={driver1_token}") as ws_d1,
        client.websocket_connect(f"/ws/live-map?token={driver2_token}") as ws_d2,
    ):
        # A) Emergency created -> operator receives, drivers do NOT
        create_em = client.post(
            "/api/v1/emergencies",
            headers={"Authorization": f"Bearer {operator_token}"},
            json={"category": "Cardiac", "priority": "High", "pickup_node": "central", "destination_node": "hospital"},
        )
        assert create_em.status_code == 200
        assert ws_op.receive_json()["type"] == "emergency.created"

        # B) Driver 1 GPS update -> operator and Driver 1 receive; Driver 2 does NOT
        gps_res = client.post(
            "/api/v1/tracking/location",
            headers={"Authorization": f"Bearer {driver1_token}"},
            json={"source": "gps", "latitude": 9.915, "longitude": 78.122},
        )
        assert gps_res.status_code == 200
        assert ws_op.receive_json()["type"] == "ambulance.location"
        d1_gps = ws_d1.receive_json()
        assert d1_gps["type"] == "ambulance.location"
        assert d1_gps["ambulance_id"] == 1

        # C) Route change on Emergency 1 (assigned to Driver 1) + incident.verified:
        # First restore Driver 1 to central demo node so demo route optimizes & recalculates
        client.post(
            "/api/v1/tracking/location",
            headers={"Authorization": f"Bearer {driver1_token}"},
            json={"source": "simulated", "node_id": "central"},
        )
        assert ws_op.receive_json()["type"] == "ambulance.location"
        assert ws_d1.receive_json()["type"] == "ambulance.location"

        client.post(
            "/api/v1/routes/optimize",
            headers={"Authorization": f"Bearer {operator_token}"},
            json={"start_node": "central", "destination_node": "hospital", "priority": "Critical", "emergency_id": 1},
        )
        rep = client.post(
            "/api/v1/incidents",
            headers={"Authorization": f"Bearer {operator_token}"},
            json={"incident_type": "Closure", "edge_id": "lake-hospital", "severity": 5},
        )
        assert rep.status_code == 200
        assert ws_op.receive_json()["type"] == "incident.reported"
        assert ws_d1.receive_json()["type"] == "incident.reported"
        assert ws_d2.receive_json()["type"] == "incident.reported"

        ver = client.put(
            f"/api/v1/incidents/{rep.json()['id']}/verify",
            headers={"Authorization": f"Bearer {operator_token}"},
        )
        assert ver.status_code == 200

        op_route = ws_op.receive_json()
        assert op_route["type"] == "route.changed"
        op_verified = ws_op.receive_json()
        assert op_verified["type"] == "incident.verified"
        assert "route_updates" in op_verified

        # Driver 1 gets own route.changed and stripped incident.verified
        d1_route = ws_d1.receive_json()
        assert d1_route["type"] == "route.changed"
        assert d1_route["emergency_id"] == 1
        d1_verified = ws_d1.receive_json()
        assert d1_verified["type"] == "incident.verified"
        assert "route_updates" not in d1_verified

        # Driver 2 NEVER saw emergency.created, Driver 1's locations, or Driver 1's route.changed:
        # Next message waiting on Driver 2's socket must be the stripped incident.verified!
        d2_verified = ws_d2.receive_json()
        assert d2_verified["type"] == "incident.verified"
        assert "route_updates" not in d2_verified


def test_connection_manager_concurrent_mutation_safe():
    class FakeWebSocket:
        def __init__(self, fail=False):
            self.fail = fail
            self.accepted = False
            self.sent = []
            self.closed_code = None

        async def accept(self):
            self.accepted = True

        async def send_json(self, data):
            if self.fail:
                raise RuntimeError("socket gone")
            await asyncio.sleep(0)
            self.sent.append(data)

        async def close(self, code=1000):
            self.closed_code = code

    async def scenario():
        mgr = ConnectionManager()
        ws_ok = FakeWebSocket()
        ws_fail = FakeWebSocket(fail=True)
        ws_drop = FakeWebSocket()
        ws_expired = FakeWebSocket()

        await mgr.connect(ws_ok, user_id=1, role="operator", ambulance_id=None, exp=None)
        await mgr.connect(ws_fail, user_id=2, role="operator", ambulance_id=None, exp=None)
        await mgr.connect(ws_drop, user_id=3, role="operator", ambulance_id=None, exp=None)
        await mgr.connect(ws_expired, user_id=4, role="operator", ambulance_id=None, exp=1.0)

        await asyncio.gather(
            mgr.broadcast({"type": "ping"}),
            mgr.disconnect(ws_drop),
        )
        assert ws_ok.sent == [{"type": "ping"}]
        assert ws_expired.closed_code == 1008
        assert ws_fail not in mgr.connections
        assert ws_drop not in mgr.connections
        assert ws_expired not in mgr.connections

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. GPS Rerouting Crash & Transaction Ordering
# ---------------------------------------------------------------------------


def test_gps_tracked_ambulance_does_not_crash_demo_reroute_on_incident_verify_or_resolve(client):
    operator_token = login(client, "dispatch@ers.local")
    driver_token = login(client, "driver@ers.local")
    op_headers = {"Authorization": f"Bearer {operator_token}"}
    drv_headers = {"Authorization": f"Bearer {driver_token}"}

    # Plan a demo journey for Emergency 1 (assigned to ERS-101 / A. Kumar)
    opt = client.post(
        "/api/v1/routes/optimize",
        headers=op_headers,
        json={"start_node": "central", "destination_node": "hospital", "priority": "Critical", "emergency_id": 1},
    )
    assert opt.status_code == 200
    initial_journey_id = opt.json()["journey_id"]

    # Driver switches to device GPS -> ambulance.node_id becomes "gps"
    gps = client.post(
        "/api/v1/tracking/location",
        headers=drv_headers,
        json={"source": "gps", "latitude": 9.921, "longitude": 78.124},
    )
    assert gps.status_code == 200

    # Report & verify a road closure -> previously crashed with HTTP 500 ValueError
    inc = client.post(
        "/api/v1/incidents",
        headers=op_headers,
        json={"incident_type": "Closure", "edge_id": "lake-hospital", "severity": 5, "description": "GPS test closure"},
    )
    assert inc.status_code == 200
    incident_id = inc.json()["id"]

    ver = client.put(f"/api/v1/incidents/{incident_id}/verify", headers=op_headers)
    assert ver.status_code == 200
    assert ver.json()["status"] == "Verified"

    res = client.put(f"/api/v1/incidents/{incident_id}/resolve", headers=op_headers)
    assert res.status_code == 200
    assert res.json()["status"] == "Resolved"

    # Existing journey history remains intact
    history = client.get("/api/v1/emergencies/1/routes", headers=op_headers)
    assert history.status_code == 200
    assert history.json()[0]["id"] == initial_journey_id


def test_recalculate_emergency_route_handles_geographic_destination_safely(db_session_factory):
    db = db_session_factory()
    try:
        em = Emergency(
            reference="ER-GEO-SAFE",
            category="Medical",
            priority="High",
            pickup_node="geographic",
            destination_node="geographic",
            status="Ambulance Assigned",
            ambulance_id=2,
        )
        db.add(em)
        db.flush()
        db.add(Journey(
            emergency_id=em.id,
            route_name="Route A",
            node_path= '["central", "hospital"]',
            route_mode="demo",
            distance_km=1.0,
            duration_minutes=3.0,
        ))
        db.commit()
        db.refresh(em)
        outcome = recalculate_emergency_route(db, em)
        assert outcome == {"status": "skipped", "emergency_id": em.id, "reason": "non_demo_nodes"}
    finally:
        db.close()


def test_geographic_rerouting_persists_incident_even_if_provider_fails(client, monkeypatch):
    operator_token = login(client, "dispatch@ers.local")
    driver_token = login(client, "driver@ers.local")
    op_headers = {"Authorization": f"Bearer {operator_token}"}
    drv_headers = {"Authorization": f"Bearer {driver_token}"}

    async def initial_directions(start, destination, priority, incidents):
        return {
            "recommended": {
                "name": "Route A",
                "coordinates": [[78.1198, 9.9252], [78.1205, 9.9230], [78.1210, 9.9200]],
                "distance_km": 2.0,
                "duration_minutes": 6.0,
                "cost": 6.0,
                "incident_penalty_minutes": 0,
            },
            "alternatives": [],
            "provider": "osrm",
            "data_source": {
                "routing": {"name": "OSRM", "road_network": "OpenStreetMap"},
                "traffic": None,
                "attribution": "© OpenStreetMap contributors",
                "license": "ODbL",
                "fallback": None,
                "retrieved_at": "2026-12-24T00:00:00+00:00",
            },
        }

    monkeypatch.setattr("app.main.calculate_geographic_routes", initial_directions)
    geo_res = client.post(
        "/api/v1/routes/directions",
        headers=op_headers,
        json={
            "start_latitude": 9.9252,
            "start_longitude": 78.1198,
            "destination_latitude": 9.9200,
            "destination_longitude": 78.1210,
            "emergency_id": 1,
        },
    )
    assert geo_res.status_code == 200

    # Driver shares GPS
    client.post(
        "/api/v1/tracking/location",
        headers=drv_headers,
        json={"source": "gps", "latitude": 9.9240, "longitude": 78.1200},
    )

    # Geolocated closure right on the route segment
    inc = client.post(
        "/api/v1/incidents",
        headers=op_headers,
        json={"incident_type": "Closure", "latitude": 9.9230, "longitude": 78.1205, "severity": 5},
    )
    assert inc.status_code == 200
    incident_id = inc.json()["id"]

    # Simulate external provider outage during verify
    monkeypatch.setattr(
        "app.services.routing.calculate_geographic_routes",
        AsyncMock(side_effect=GeospatialServiceError("Provider down")),
    )
    ver = client.put(f"/api/v1/incidents/{incident_id}/verify", headers=op_headers)
    assert ver.status_code == 200
    assert ver.json()["status"] == "Verified"

    # Incident remained persisted as Verified despite provider failure
    listed = client.get("/api/v1/incidents", headers=op_headers)
    assert any(item["id"] == incident_id and item["status"] == "Verified" for item in listed.json())

    # Restore provider and verify a second closure on the route -> blocked route bypasses cooldown
    # and recalculates using the driver's live GPS origin.
    async def rerouted_directions(start, destination, priority, incidents):
        assert start == (78.1200, 9.9240)
        return {
            "recommended": {
                "name": "Route A",
                "coordinates": [[78.1200, 9.9240], [78.1250, 9.9220], [78.1210, 9.9200]],
                "distance_km": 2.4,
                "duration_minutes": 7.0,
                "cost": 7.0,
                "incident_penalty_minutes": 0,
            },
            "alternatives": [],
            "provider": "osrm",
            "data_source": {
                "routing": {"name": "OSRM", "road_network": "OpenStreetMap"},
                "traffic": None,
                "attribution": "© OpenStreetMap contributors",
                "license": "ODbL",
                "fallback": None,
                "retrieved_at": "2026-12-24T00:01:00+00:00",
            },
        }

    inc2 = client.post(
        "/api/v1/incidents",
        headers=op_headers,
        json={"incident_type": "Closure", "latitude": 9.9230, "longitude": 78.1205, "severity": 5},
    )
    assert inc2.status_code == 200
    monkeypatch.setattr("app.services.routing.calculate_geographic_routes", rerouted_directions)
    ver2 = client.put(f"/api/v1/incidents/{inc2.json()['id']}/verify", headers=op_headers)
    assert ver2.status_code == 200
    assert ver2.json()["status"] == "Verified"

    history = client.get("/api/v1/emergencies/1/routes", headers=op_headers)
    assert history.status_code == 200
    assert len(history.json()) == 2
    assert history.json()[-1]["coordinates"][0] == [78.1200, 9.9240]

    # Resolve original incident cleanly as well
    res = client.put(f"/api/v1/incidents/{incident_id}/resolve", headers=op_headers)
    assert res.status_code == 200
    assert res.json()["status"] == "Resolved"


# ---------------------------------------------------------------------------
# 4. Password 72-Byte Boundary Validation (ASCII + Multibyte UTF-8)
# ---------------------------------------------------------------------------


def test_password_72_utf8_byte_boundaries_and_no_silent_truncation(client):
    admin_token = login(client, "admin@ers.local")

    # Exactly 72 ASCII bytes -> accepted
    pw_72_ascii = "A" * 72
    r72 = client.post(
        "/api/v1/auth/register",
        json={"name": "ASCII 72", "email": "ascii72@example.com", "password": pw_72_ascii},
    )
    assert r72.status_code == 200
    assert login(client, "ascii72@example.com", pw_72_ascii)

    # 73 ASCII bytes -> rejected with 422 on register and admin create; login 401 (must not truncate!)
    pw_73_ascii = "A" * 72 + "B"
    r73 = client.post(
        "/api/v1/auth/register",
        json={"name": "ASCII 73", "email": "ascii73@example.com", "password": pw_73_ascii},
    )
    assert r73.status_code == 422

    admin_r73 = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"name": "Admin 73", "email": "admin73@example.com", "password": pw_73_ascii, "role": "viewer"},
    )
    assert admin_r73.status_code == 422

    bad_login = client.post(
        "/api/v1/auth/login",
        data={"username": "ascii72@example.com", "password": pw_73_ascii},
    )
    assert bad_login.status_code == 401

    # Multibyte UTF-8: "€" is 3 UTF-8 bytes -> 24 chars = 72 bytes (valid); 25 chars = 75 bytes (422)
    pw_72_mb = "€" * 24
    pw_75_mb = "€" * 25
    assert len(pw_72_mb.encode("utf-8")) == 72
    assert len(pw_75_mb.encode("utf-8")) == 75

    rmb_ok = client.post(
        "/api/v1/auth/register",
        json={"name": "MB 72", "email": "mb72@example.com", "password": pw_72_mb},
    )
    assert rmb_ok.status_code == 200
    assert login(client, "mb72@example.com", pw_72_mb)

    rmb_over = client.post(
        "/api/v1/auth/register",
        json={"name": "MB 75", "email": "mb75@example.com", "password": pw_75_mb},
    )
    assert rmb_over.status_code == 422

    # 73-byte multibyte + ASCII login must NOT match 72-byte multibyte hash
    bad_mb_login = client.post(
        "/api/v1/auth/login",
        data={"username": "mb72@example.com", "password": pw_72_mb + "x"},
    )
    assert bad_mb_login.status_code == 401

    # Direct security helper boundary verification
    hashed = hash_password(pw_72_mb)
    assert verify_password(pw_72_mb, hashed) is True
    assert verify_password(pw_72_mb + "x", hashed) is False
    with pytest.raises(ValueError):
        hash_password(pw_75_mb)
