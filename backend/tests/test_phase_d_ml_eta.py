from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.database import Base, SessionLocal, get_db
from app.demo import seed_demo_data
from app.main import app
from app.ml import travel_time
from app.services.eta import estimate_route_eta


@pytest.fixture
def client():
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=test_engine)
    session = SessionLocal(bind=test_engine)
    seed_demo_data(session)
    session.close()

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


def login(client, email, password="DemoPass123!"):
    res = client.post("/api/v1/auth/login", data={"username": email, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_ml_training_evaluation_beats_baseline_and_persists_without_retraining(tmp_path, monkeypatch):
    bundle = travel_time.train_and_evaluate()
    metrics = bundle["metrics"]

    assert bundle["dataset_source"] == "synthetic_demo_data"
    assert "historical_average_minutes" not in bundle["features"]
    assert metrics["train_samples"] == 2000
    assert metrics["test_samples"] == 500
    assert metrics["mae_minutes"] > 0
    assert metrics["rmse_minutes"] >= metrics["mae_minutes"]
    assert metrics["mae_minutes"] < metrics["baseline_mae_minutes"]
    assert metrics["rmse_minutes"] < metrics["baseline_rmse_minutes"]
    assert metrics["r2"] > 0.85

    artifact = tmp_path / "eta_model.joblib"
    travel_time.save_model_bundle(bundle, artifact)
    assert artifact.exists()

    # Ensure predict loads persisted model without invoking train_and_evaluate again
    monkeypatch.setattr(
        travel_time,
        "train_and_evaluate",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should not retrain when persisted artifact exists")),
    )
    sample = {
        "distance_km": 6.5,
        "traffic_level": 0.4,
        "time_of_day": 9,
        "day_of_week": 2,
        "incident_count": 1,
        "road_type": "urban",
    }
    pred = travel_time.predict(sample, model_path=artifact, allow_train=False)
    assert pred["prediction_source"] == "ml_model"
    assert pred["predicted_duration_minutes"] >= 1.0
    assert pred["range_minutes"][0] <= pred["predicted_duration_minutes"] <= pred["range_minutes"][1]
    assert pred["training_data"] == "synthetic_demo_data"
    assert pred["evaluation"]["mae_minutes"] == metrics["mae_minutes"]


def test_persisted_artifact_exists_and_fallback_handles_missing_or_corrupt_model(tmp_path, monkeypatch):
    assert travel_time.MODEL_PATH.exists()

    sample = {
        "distance_km": 4.0,
        "traffic_level": 0.2,
        "time_of_day": 14,
        "day_of_week": 3,
        "incident_count": 0,
        "road_type": "arterial",
    }

    missing_path = tmp_path / "missing.joblib"
    fb_missing = travel_time.predict(sample, model_path=missing_path, allow_train=False)
    assert fb_missing["prediction_source"] == "fallback_heuristic"
    assert fb_missing["fallback_reason"] == "persisted_model_unavailable"
    assert fb_missing["predicted_duration_minutes"] > 1.0
    assert fb_missing["evaluation"] is None

    corrupt_path = tmp_path / "corrupt.joblib"
    corrupt_path.write_bytes(b"not-a-joblib-file")
    fb_corrupt = travel_time.predict(sample, model_path=corrupt_path, allow_train=False)
    assert fb_corrupt["prediction_source"] == "fallback_heuristic"

    # estimate_route_eta falls back cleanly if predict raises unexpectedly
    monkeypatch.setattr("app.services.eta.predict", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    eta = estimate_route_eta(distance_km=5.0, duration_minutes=9.0, traffic_level=0.3, incident_count=1)
    assert eta["prediction_source"] == "fallback_heuristic"
    assert eta["predicted_duration_minutes"] >= 1.0


def test_predictions_endpoint_validation_and_backward_compatibility(client):
    token = login(client, "dispatch@ers.local")
    headers = {"Authorization": f"Bearer {token}"}

    # Supports 6-feature payload without historical_average_minutes
    res_new = client.post(
        "/api/v1/predictions/travel-time",
        headers=headers,
        json={
            "distance_km": 8.0,
            "traffic_level": 0.5,
            "time_of_day": 18,
            "day_of_week": 4,
            "incident_count": 2,
            "road_type": "urban",
        },
    )
    assert res_new.status_code == 200
    body = res_new.json()
    assert body["prediction_source"] == "ml_model"
    assert body["training_data"] == "synthetic_demo_data"
    assert body["evaluation"]["mae_minutes"] < body["evaluation"]["baseline_mae_minutes"]

    # Also remains compatible with legacy 7-feature payload
    res_legacy = client.post(
        "/api/v1/predictions/travel-time",
        headers=headers,
        json={
            "distance_km": 8.0,
            "traffic_level": 0.5,
            "time_of_day": 18,
            "day_of_week": 4,
            "incident_count": 2,
            "road_type": "urban",
            "historical_average_minutes": 15.0,
        },
    )
    assert res_legacy.status_code == 200

    # Invalid inputs rejected with 422
    for invalid in (
        {"distance_km": -1, "traffic_level": 0.2, "time_of_day": 10, "day_of_week": 1, "incident_count": 0, "road_type": "urban"},
        {"distance_km": 5, "traffic_level": 1.5, "time_of_day": 10, "day_of_week": 1, "incident_count": 0, "road_type": "urban"},
        {"distance_km": 5, "traffic_level": 0.2, "time_of_day": 25, "day_of_week": 1, "incident_count": 0, "road_type": "urban"},
        {"distance_km": 5, "traffic_level": 0.2, "time_of_day": 10, "day_of_week": 1, "incident_count": 0, "road_type": "dirt_track"},
    ):
        assert client.post("/api/v1/predictions/travel-time", headers=headers, json=invalid).status_code == 422


def test_eta_integrated_across_routes_and_emergency_dispatch_lifecycle(client, monkeypatch):
    op_token = login(client, "dispatch@ers.local")
    drv_token = login(client, "driver@ers.local")
    op_headers = {"Authorization": f"Bearer {op_token}"}
    drv_headers = {"Authorization": f"Bearer {drv_token}"}

    # 1. Demo route optimize includes eta_prediction
    opt = client.post(
        "/api/v1/routes/optimize",
        headers=op_headers,
        json={"start_node": "central", "destination_node": "hospital", "priority": "Critical"},
    )
    assert opt.status_code == 200
    assert opt.json()["recommended"]["eta_prediction"]["prediction_source"] == "ml_model"
    assert opt.json()["recommended"]["eta_prediction"]["training_data"] == "synthetic_demo_data"

    # 2. Geographic directions include eta_prediction
    async def fake_geo(start, destination, priority, incidents):
        return {
            "recommended": {
                "name": "Route A",
                "coordinates": [[78.1198, 9.9252], [78.1210, 9.9200]],
                "distance_km": 4.2,
                "duration_minutes": 9.0,
                "traffic_delay_minutes": None,
                "incident_ids": [],
                "cost": 9.0,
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

    monkeypatch.setattr("app.main.calculate_geographic_routes", fake_geo)
    geo = client.post(
        "/api/v1/routes/directions",
        headers=op_headers,
        json={"start_latitude": 9.9252, "start_longitude": 78.1198, "destination_latitude": 9.9200, "destination_longitude": 78.1210},
    )
    assert geo.status_code == 200
    assert geo.json()["recommended"]["eta_prediction"]["prediction_source"] == "ml_model"

    # 3. Emergency lifecycle transitions update eta_leg and eta_minutes dynamically
    created = client.post(
        "/api/v1/emergencies",
        headers=op_headers,
        json={
            "category": "Cardiac",
            "priority": "Critical",
            "pickup_label": "Madurai Junction",
            "pickup_latitude": 9.9195,
            "pickup_longitude": 78.1103,
            "destination_label": "Meenakshi Mission Hospital",
            "destination_latitude": 9.9476,
            "destination_longitude": 78.1631,
        },
    )
    assert created.status_code == 200
    em = created.json()
    assert em["eta_leg"] == "pickup_to_hospital"
    assert em["eta_minutes"] is not None
    assert em["eta_source"] == "ml_model"
    assert em["eta_training_data"] == "synthetic_demo_data"

    assigned = client.post(f"/api/v1/emergencies/{em['id']}/assign", headers=op_headers, json={"ambulance_id": 2})
    assert assigned.status_code == 200
    assert assigned.json()["eta_leg"] == "to_pickup"
    assert assigned.json()["eta_minutes"] is not None

    # Complete ER-DEMO-001 (assigned to driver ERS-101) -> eta clears to None
    client.put("/api/v1/emergencies/1/status", headers=drv_headers, json={"status": "Dispatched"})
    picked = client.put("/api/v1/emergencies/1/status", headers=drv_headers, json={"status": "Patient Picked Up"})
    assert picked.json()["eta_leg"] == "to_hospital"
    assert picked.json()["eta_minutes"] is not None

    completed = client.put("/api/v1/emergencies/1/status", headers=drv_headers, json={"status": "Completed"})
    assert completed.json()["eta_minutes"] is None
    assert completed.json()["eta_source"] is None
