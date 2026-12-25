from datetime import datetime, timedelta, timezone
import math
from typing import Any

from sqlalchemy.orm import Session

from app.algorithms.routes import NODES
from app.ml.travel_time import MODEL_PATH, fallback_predict, predict
from app.models import Ambulance, Emergency, Incident, Journey

IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r_km = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2.0 * r_km * math.asin(min(1.0, math.sqrt(a)))


def _infer_road_type(distance_km: float, duration_minutes: float | None) -> str:
    if not duration_minutes or duration_minutes <= 0:
        return "urban"
    speed_kmh = distance_km / (duration_minutes / 60.0)
    if speed_kmh >= 42.0:
        return "highway"
    if speed_kmh >= 32.0:
        return "arterial"
    return "urban"


def _resolve_node_or_coords(
    node_id: str | None,
    latitude: float | None,
    longitude: float | None,
) -> tuple[float, float] | None:
    if latitude is not None and longitude is not None:
        return float(longitude), float(latitude)
    if node_id and node_id in NODES:
        node = NODES[node_id]
        return float(node["lon"]), float(node["lat"])
    return None


def estimate_route_eta(
    *,
    distance_km: float,
    duration_minutes: float | None = None,
    traffic_level: float | None = None,
    incident_count: int = 0,
    road_type: str | None = None,
    now: datetime | None = None,
    allow_train: bool = True,
) -> dict[str, Any]:
    """Estimate travel time for a route using the persisted ML model with safe fallback."""
    safe_distance = max(0.2, float(distance_km)) if distance_km and distance_km > 0 else 0.5
    safe_traffic = 0.15 if traffic_level is None else min(1.0, max(0.0, float(traffic_level)))
    safe_incidents = max(0, int(incident_count or 0))
    local_now = (now or datetime.now(IST_TZ)).astimezone(IST_TZ)
    inferred_road = road_type or _infer_road_type(safe_distance, duration_minutes)

    payload = {
        "distance_km": safe_distance,
        "traffic_level": safe_traffic,
        "time_of_day": local_now.hour,
        "day_of_week": local_now.weekday(),
        "incident_count": safe_incidents,
        "road_type": inferred_road,
    }
    try:
        return predict(payload, model_path=MODEL_PATH, allow_train=allow_train)
    except Exception:
        return fallback_predict(payload, reason="prediction_error")


def estimate_emergency_eta(
    db: Session,
    emergency: Emergency,
    *,
    active_incident_count: int | None = None,
) -> dict[str, Any]:
    """Compute ML-predicted ETA metadata for an active emergency without altering DB schema."""
    empty = {
        "eta_minutes": None,
        "eta_range_minutes": None,
        "eta_source": None,
        "eta_distance_km": None,
        "eta_leg": None,
        "eta_training_data": None,
    }
    if emergency.status in {"Completed", "Cancelled"}:
        return empty

    pickup = _resolve_node_or_coords(
        emergency.pickup_node,
        emergency.pickup_latitude,
        emergency.pickup_longitude,
    )
    destination = _resolve_node_or_coords(
        emergency.destination_node,
        emergency.destination_latitude,
        emergency.destination_longitude,
    )

    ambulance = db.get(Ambulance, emergency.ambulance_id) if emergency.ambulance_id else None
    ambulance_pos = (
        _resolve_node_or_coords(ambulance.node_id, ambulance.latitude, ambulance.longitude)
        if ambulance is not None
        else None
    )

    latest_journey = (
        db.query(Journey)
        .filter(Journey.emergency_id == emergency.id)
        .order_by(Journey.created_at.desc(), Journey.id.desc())
        .first()
    )

    origin: tuple[float, float] | None = None
    target: tuple[float, float] | None = None
    eta_leg: str

    if emergency.status in {"Patient Picked Up", "En Route to Hospital"}:
        eta_leg = "to_hospital"
        origin = ambulance_pos or pickup
        target = destination
    elif emergency.status in {"Ambulance Assigned", "Dispatched", "En Route to Pickup"} and ambulance_pos is not None:
        eta_leg = "to_pickup"
        origin = ambulance_pos
        target = pickup or destination
    else:
        eta_leg = "pickup_to_hospital"
        origin = pickup
        target = destination

    distance_km: float | None = None
    duration_hint: float | None = None
    if eta_leg in {"pickup_to_hospital", "to_hospital"} and latest_journey is not None and latest_journey.distance_km > 0:
        distance_km = float(latest_journey.distance_km)
        duration_hint = float(latest_journey.duration_minutes)
    elif origin is not None and target is not None:
        straight_km = _haversine_km(origin[0], origin[1], target[0], target[1])
        # Apply a 1.3 road circuity factor when estimating from straight-line coordinates.
        distance_km = max(0.3, straight_km * 1.3)

    if distance_km is None:
        return empty

    if active_incident_count is None:
        active_incident_count = (
            db.query(Incident).filter(Incident.status.in_(["Verified", "Active"])).count()
        )

    prediction = estimate_route_eta(
        distance_km=distance_km,
        duration_minutes=duration_hint,
        traffic_level=0.15,
        incident_count=min(5, active_incident_count),
    )
    return {
        "eta_minutes": prediction["predicted_duration_minutes"],
        "eta_range_minutes": prediction["range_minutes"],
        "eta_source": prediction["prediction_source"],
        "eta_distance_km": round(distance_km, 2),
        "eta_leg": eta_leg,
        "eta_training_data": prediction["training_data"],
    }
