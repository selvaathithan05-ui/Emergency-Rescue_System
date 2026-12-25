from dataclasses import dataclass
from datetime import datetime, timezone
import json

from sqlalchemy.orm import Session

from app.algorithms.routes import NODES, build_graph, optimize_routes, summarize_route
from app.core.config import settings
from app.models import Ambulance, Emergency, Incident, Journey, Notification
from app.services.geospatial import GeospatialServiceError, _apply_incident_penalties, calculate_geographic_routes


@dataclass(frozen=True)
class _IncidentSnapshot:
    id: int
    incident_type: str
    severity: int
    latitude: float | None
    longitude: float | None


def _is_blocked(graph, path):
    return any(not graph.has_edge(start, end) for start, end in zip(path, path[1:]))


def recalculate_emergency_route(db: Session, emergency: Emergency):
    if emergency.status in {"Completed", "Cancelled"}:
        return None

    journeys = (
        db.query(Journey)
        .filter(Journey.emergency_id == emergency.id)
        .order_by(Journey.created_at.desc(), Journey.id.desc())
        .all()
    )
    if not journeys:
        return None
    current_journey = journeys[0]
    if current_journey.route_mode != "demo":
        return None
    current_path = json.loads(current_journey.node_path)
    ambulance = db.get(Ambulance, emergency.ambulance_id) if emergency.ambulance_id else None
    start_node = ambulance.node_id if ambulance else (current_path[0] if current_path else None)
    if start_node not in NODES or emergency.destination_node not in NODES:
        return {
            "status": "skipped",
            "emergency_id": emergency.id,
            "reason": "gps_location_active" if start_node == "gps" else "non_demo_nodes",
        }
    if start_node in current_path:
        current_path = current_path[current_path.index(start_node):]
    else:
        current_path = []
    incidents = db.query(Incident).filter(Incident.status.in_(["Verified", "Active"])).all()
    graph = build_graph(incidents)
    route_blocked = not current_path or _is_blocked(graph, current_path)
    if start_node == emergency.destination_node:
        return {"status": "arrived", "emergency_id": emergency.id}

    now = datetime.now(timezone.utc)
    created_at = current_journey.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    elapsed = (now - created_at).total_seconds()
    if not route_blocked and elapsed < settings.route_recalc_min_interval_seconds:
        return {"status": "deferred", "emergency_id": emergency.id, "reason": "minimum_recalculation_interval"}

    try:
        routes = optimize_routes(start_node, emergency.destination_node, emergency.priority, incidents)
    except ValueError:
        return {"status": "skipped", "emergency_id": emergency.id, "reason": "invalid_demo_nodes"}
    if not routes:
        return {"status": "unreachable", "emergency_id": emergency.id}

    current_route_available = not route_blocked and all(node in graph for node in current_path)
    if current_route_available:
        current_cost = summarize_route(graph, current_path, emergency.priority)["cost"]
        improvement = (current_cost - routes[0]["cost"]) / max(current_cost, 0.01)
        if routes[0]["nodes"] == current_path or improvement < settings.route_improvement_threshold:
            return {"status": "unchanged", "emergency_id": emergency.id}
    else:
        improvement = None

    updated = routes[0]
    journey = Journey(
        emergency_id=emergency.id,
        route_name=updated["name"],
        node_path=json.dumps(updated["nodes"]),
        distance_km=updated["distance_km"],
        duration_minutes=updated["duration_minutes"],
    )
    db.add(journey)
    db.add(Notification(
        category="route_change",
        message=f"Route updated for {emergency.reference}: {current_journey.route_name} to {updated['name']}",
    ))
    db.flush()
    return {
        "status": "recalculated",
        "emergency_id": emergency.id,
        "journey_id": journey.id,
        "previous_route": current_path,
        "recommended": updated,
        "improvement": improvement,
        "reason": "route_blocked" if route_blocked else "significant_improvement",
    }


def recalculate_routes_for_active_emergencies(db: Session):
    active = (
        db.query(Emergency)
        .filter(Emergency.status.notin_(["Completed", "Cancelled"]))
        .all()
    )
    updates = []
    for emergency in active:
        result = recalculate_emergency_route(db, emergency)
        if result is not None:
            updates.append(result)
    return updates


async def recalculate_geographic_routes_for_active_emergencies(db: Session, force=False):
    emergency_rows = (
        db.query(Emergency)
        .filter(Emergency.status.notin_(["Completed", "Cancelled"]))
        .all()
    )
    incident_rows = db.query(Incident).filter(
        Incident.status.in_(["Verified", "Active"]),
        Incident.latitude.is_not(None),
        Incident.longitude.is_not(None),
    ).all()
    incidents = [
        _IncidentSnapshot(
            id=item.id,
            incident_type=item.incident_type,
            severity=item.severity,
            latitude=item.latitude,
            longitude=item.longitude,
        )
        for item in incident_rows
    ]

    # Collect read-only snapshots before awaiting external HTTP calls so no DB write lock is held.
    candidates = []
    for emergency in emergency_rows:
        if emergency.destination_latitude is None or emergency.destination_longitude is None:
            continue
        journey = (
            db.query(Journey)
            .filter(Journey.emergency_id == emergency.id, Journey.route_mode == "provider")
            .order_by(Journey.created_at.desc(), Journey.id.desc())
            .first()
        )
        if journey is None or not journey.route_geometry:
            continue
        current_geometry = json.loads(journey.route_geometry)
        if not current_geometry:
            continue
        ambulance = db.get(Ambulance, emergency.ambulance_id) if emergency.ambulance_id else None
        candidates.append({
            "emergency_id": emergency.id,
            "emergency_reference": emergency.reference,
            "priority": emergency.priority,
            "destination": (emergency.destination_longitude, emergency.destination_latitude),
            "journey_route_name": journey.route_name,
            "journey_duration_minutes": journey.duration_minutes,
            "journey_distance_km": journey.distance_km,
            "journey_created_at": journey.created_at,
            "current_geometry": current_geometry,
            "start": (
                (ambulance.longitude, ambulance.latitude)
                if ambulance and ambulance.latitude is not None and ambulance.longitude is not None
                else tuple(current_geometry[0])
            ),
        })

    # End the read snapshot before performing external async HTTP requests.
    db.rollback()

    updates = []
    for item in candidates:
        current_geometry = item["current_geometry"]
        current_route = _apply_incident_penalties([{
            "coordinates": current_geometry,
            "duration_minutes": item["journey_duration_minutes"],
            "distance_km": item["journey_distance_km"],
        }], incidents, item["priority"])
        route_blocked = not current_route
        incident_affects_route = route_blocked or bool(current_route[0]["incident_penalty_minutes"])
        if not force and not incident_affects_route:
            continue

        created_at = item["journey_created_at"]
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - created_at).total_seconds()
        if not route_blocked and elapsed < settings.route_recalc_min_interval_seconds:
            updates.append({"status": "deferred", "emergency_id": item["emergency_id"], "reason": "minimum_recalculation_interval"})
            continue

        try:
            result = await calculate_geographic_routes(item["start"], item["destination"], item["priority"], incidents)
        except GeospatialServiceError as exc:
            db.add(Notification(
                category="route_error",
                message=f"Geographic route update failed for {item['emergency_reference']}: {exc}",
            ))
            db.commit()
            updates.append({"status": "failed", "emergency_id": item["emergency_id"], "reason": str(exc)})
            continue

        recommended = result["recommended"]
        if not route_blocked:
            improvement = (
                current_route[0]["cost"] - recommended["cost"]
            ) / max(current_route[0]["cost"], 0.01)
            if recommended["coordinates"] == current_geometry or improvement < settings.route_improvement_threshold:
                updates.append({"status": "unchanged", "emergency_id": item["emergency_id"]})
                continue
        else:
            improvement = None

        new_journey = Journey(
            emergency_id=item["emergency_id"],
            route_name=recommended["name"],
            node_path="[]",
            route_geometry=json.dumps(recommended["coordinates"]),
            route_mode="provider",
            provider=result["provider"],
            distance_km=recommended["distance_km"],
            duration_minutes=recommended["duration_minutes"],
        )
        db.add(new_journey)
        db.add(Notification(
            category="route_change",
            message=f"Geographic route updated for {item['emergency_reference']}: {item['journey_route_name']} to {recommended['name']}",
        ))
        db.commit()
        db.refresh(new_journey)
        updates.append({
            "status": "recalculated",
            "emergency_id": item["emergency_id"],
            "journey_id": new_journey.id,
            "previous_route": current_geometry,
            "recommended": recommended,
            "data_source": result["data_source"],
            "improvement": improvement,
            "reason": "route_blocked" if route_blocked else "significant_improvement",
        })
    return updates
