import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.demo import seed_demo_data
from app.main import app
from app.database import SessionLocal


@pytest.fixture
def client():
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=test_engine)
    test_session = SessionLocal(bind=test_engine)
    seed_demo_data(test_session)
    test_session.close()

    def override_get_db():
        db = SessionLocal(bind=test_engine)
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    test_engine.dispose()


def login(client, email):
    response = client.post(
        "/api/v1/auth/login",
        data={"username": email, "password": "DemoPass123!"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def test_route_history_persists_and_is_role_scoped(client):
    dispatcher_token = login(client, "dispatch@ers.local")
    response = client.post(
        "/api/v1/routes/optimize",
        headers={"Authorization": f"Bearer {dispatcher_token}"},
        json={
            "start_node": "central",
            "destination_node": "hospital",
            "priority": "Critical",
            "emergency_id": 1,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["journey_id"] is not None
    assert len(body["alternatives"]) >= 2

    driver_token = login(client, "driver@ers.local")
    own_route = client.get(
        f"/api/v1/routes/{body['journey_id']}",
        headers={"Authorization": f"Bearer {driver_token}"},
    )
    assert own_route.status_code == 200
    assert own_route.json()["nodes"][0] == "central"

    forbidden = client.post(
        "/api/v1/routes/optimize",
        headers={"Authorization": f"Bearer {driver_token}"},
        json={
            "start_node": "central",
            "destination_node": "hospital",
            "emergency_id": 2,
        },
    )
    assert forbidden.status_code == 403


def test_registration_cannot_create_privileged_accounts(client):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Untrusted Admin",
            "email": "new-admin@example.com",
            "password": "SecurePassword123!",
            "role": "admin",
        },
    )
    assert response.status_code == 422


def test_verified_closure_recalculates_active_route_and_keeps_history(client):
    token = login(client, "dispatch@ers.local")
    headers = {"Authorization": f"Bearer {token}"}
    optimized = client.post(
        "/api/v1/routes/optimize",
        headers=headers,
        json={
            "start_node": "central",
            "destination_node": "hospital",
            "priority": "Critical",
            "emergency_id": 1,
        },
    )
    assert optimized.status_code == 200
    original_route = optimized.json()["recommended"]
    assert original_route["nodes"] == ["central", "lake", "hospital"]

    reported = client.post(
        "/api/v1/incidents",
        headers=headers,
        json={
            "incident_type": "Closure",
            "edge_id": "lake-hospital",
            "severity": 5,
            "description": "Demo road closure",
        },
    )
    assert reported.status_code == 200
    verified = client.put(f"/api/v1/incidents/{reported.json()['id']}/verify", headers=headers)
    assert verified.status_code == 200

    history = client.get("/api/v1/emergencies/1/routes", headers=headers)
    assert history.status_code == 200
    assert len(history.json()) == 2
    updated_nodes = history.json()[-1]["nodes"]
    assert updated_nodes != original_route["nodes"]
    assert not any(set(segment) == {"lake", "hospital"} for segment in zip(updated_nodes, updated_nodes[1:]))


def test_provider_directions_persist_geometry_and_provider(client, monkeypatch):
    async def fake_directions(start, destination, priority, incidents):
        return {
            "recommended": {
                "name": "Route A",
                "coordinates": [[78.1198, 9.9252], [78.1210, 9.9200]],
                "distance_km": 2.1,
                "duration_minutes": 6.4,
                "cost": 6.4,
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
                "retrieved_at": "2026-11-19T00:00:00+00:00",
            },
        }

    monkeypatch.setattr("app.main.calculate_geographic_routes", fake_directions)
    token = login(client, "dispatch@ers.local")
    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/api/v1/routes/directions",
        headers=headers,
        json={
            "start_latitude": 9.9252,
            "start_longitude": 78.1198,
            "destination_latitude": 9.9200,
            "destination_longitude": 78.1210,
            "emergency_id": 1,
        },
    )
    assert response.status_code == 200
    journey_id = response.json()["journey_id"]
    history = client.get("/api/v1/emergencies/1/routes", headers=headers)
    assert history.status_code == 200
    journey = next(item for item in history.json() if item["id"] == journey_id)
    assert journey["route_mode"] == "provider"
    assert journey["provider"] == "osrm"
    assert journey["coordinates"][0] == [78.1198, 9.9252]


def test_driver_gps_update_stores_real_coordinates(client):
    token = login(client, "driver@ers.local")
    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/api/v1/tracking/location",
        headers=headers,
        json={"source": "gps", "latitude": 9.91, "longitude": 78.12},
    )
    assert response.status_code == 200
    assert response.json()["label"] == "DEVICE GPS"
    map_response = client.get("/api/v1/map", headers=headers)
    ambulance = map_response.json()["ambulances"][0]
    assert ambulance["latitude"] == 9.91
    assert ambulance["longitude"] == 78.12


def test_osm_place_search_is_authenticated_and_returns_attribution(client, monkeypatch):
    monkeypatch.setattr("app.main.search_places", lambda query: {
        "results": [{
            "label": "Madurai, Tamil Nadu, India",
            "latitude": 9.9252,
            "longitude": 78.1198,
            "source_id": "osm:relation:1",
            "category": "city",
        }],
        "source": "OpenStreetMap Nominatim",
        "attribution": "© OpenStreetMap contributors",
        "retrieved_at": "2026-11-19T00:00:00+00:00",
    })
    response = client.post("/api/v1/places/search", json={"query": "Madurai Tamil Nadu"})
    assert response.status_code == 401

    token = login(client, "dispatch@ers.local")
    response = client.post(
        "/api/v1/places/search",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": "Madurai Tamil Nadu"},
    )
    assert response.status_code == 200
    assert response.json()["source"] == "OpenStreetMap Nominatim"
    assert response.json()["results"][0]["latitude"] == 9.9252
