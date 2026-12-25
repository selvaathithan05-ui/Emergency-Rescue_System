import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.algorithms.routes import NODES, ROAD_EDGES, optimize_routes
from app.bootstrap import bootstrap_admin_from_settings, validate_production_settings
from app.core.config import settings
from app.database import SessionLocal, get_db
from app.demo import seed_demo_data
from app.models import Ambulance, Emergency, Hospital, Incident, Journey, Notification, User
from app.schemas import (
    AdminUserCreate,
    AmbulanceCreate,
    Assignment,
    EmergencyCreate,
    EmergencyOut,
    EmergencyStatus,
    GeoRouteRequest,
    IncidentCreate,
    IncidentOut,
    LocationUpdate,
    PlaceSearch,
    RouteRequest,
    TravelTimeRequest,
    UserCreate,
    UserOut,
)
from app.services.dispatch import assign_ambulance_atomic, transition_emergency_status
from app.services.eta import estimate_emergency_eta, estimate_route_eta
from app.services.geospatial import GeospatialServiceError, calculate_geographic_routes, search_hospitals, search_places
from app.services.routing import recalculate_geographic_routes_for_active_emergencies, recalculate_routes_for_active_emergencies
from app.security import (
    authenticate_websocket_user,
    create_access_token,
    get_current_user,
    get_driver_ambulance,
    hash_password,
    require_roles,
    verify_password,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_production_settings()
    alembic_config = AlembicConfig(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    command.upgrade(alembic_config, "head")
    with SessionLocal() as db:
        if settings.seed_demo_data_enabled and settings.environment != "production":
            seed_demo_data(db)
        bootstrap_admin_from_settings(db)
    yield


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@dataclass
class _ConnectionInfo:
    user_id: int
    role: str
    ambulance_id: int | None
    exp: float | None


class ConnectionManager:
    def __init__(self):
        self.connections: dict[WebSocket, _ConnectionInfo] = {}
        self._lock = asyncio.Lock()

    async def connect(
        self,
        websocket: WebSocket,
        *,
        user_id: int,
        role: str,
        ambulance_id: int | None,
        exp: float | None,
    ):
        await websocket.accept()
        async with self._lock:
            self.connections[websocket] = _ConnectionInfo(
                user_id=user_id,
                role=role,
                ambulance_id=ambulance_id,
                exp=exp,
            )

    async def disconnect(self, websocket: WebSocket):
        async with self._lock:
            self.connections.pop(websocket, None)

    async def bind_driver_ambulance(self, driver_user_id: int | None, ambulance_id: int):
        if driver_user_id is None:
            return
        async with self._lock:
            for info in self.connections.values():
                if info.role == "driver" and info.user_id == driver_user_id:
                    info.ambulance_id = ambulance_id

    async def broadcast(
        self,
        event: dict,
        *,
        allowed_roles: tuple[str, ...] = ("admin", "operator"),
        target_ambulance_id: int | None = None,
        driver_event: dict | None = None,
    ):
        async with self._lock:
            snapshot = list(self.connections.items())

        now_ts = datetime.now(timezone.utc).timestamp()
        stale: list[WebSocket] = []
        expired: list[WebSocket] = []

        for connection, info in snapshot:
            if info.exp is not None and now_ts >= info.exp:
                expired.append(connection)
                continue

            payload: dict | None = None
            if info.role in {"admin", "operator"}:
                if info.role in allowed_roles:
                    payload = event
            elif info.role == "driver" and "driver" in allowed_roles:
                if target_ambulance_id is not None:
                    if info.ambulance_id == target_ambulance_id:
                        payload = driver_event if driver_event is not None else event
                else:
                    payload = driver_event if driver_event is not None else event

            if payload is None:
                continue

            try:
                await connection.send_json(payload)
            except Exception:
                stale.append(connection)

        if stale or expired:
            async with self._lock:
                for connection in stale + expired:
                    self.connections.pop(connection, None)
            for connection in expired:
                try:
                    await connection.close(code=1008)
                except Exception:
                    pass


manager = ConnectionManager()


@app.get("/health")
def health():
    return {
        "status": "ok",
        "mode": "mixed",
        "data_label": "Demo dispatch data with provider-backed geospatial results",
        "routing_provider": settings.routing_provider,
        "ors_configured": bool(settings.ors_api_key),
        "tomtom_configured": bool(settings.tomtom_api_key),
        "geocoding_provider": "OpenStreetMap Nominatim",
    }


@app.post(f"{settings.api_prefix}/auth/register", response_model=UserOut)
def register(payload: UserCreate, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(409, "Email is already registered")
    user = User(name=payload.name, email=payload.email, password_hash=hash_password(payload.password), role="viewer")
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@app.post(
    f"{settings.api_prefix}/admin/users",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_roles("admin"))],
)
def create_user_admin(payload: AdminUserCreate, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(409, "Email is already registered")
    user = User(
        name=payload.name,
        email=payload.email,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@app.post(f"{settings.api_prefix}/auth/login")
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form.username.strip().lower()).first()
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password", headers={"WWW-Authenticate": "Bearer"})
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": UserOut.model_validate(user)}


@app.get(f"{settings.api_prefix}/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@app.get(f"{settings.api_prefix}/dashboard/overview")
def dashboard(db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator", "driver"))):
    return {
        "active_emergencies": db.query(Emergency).filter(Emergency.status.notin_(["Completed", "Cancelled"])).count(),
        "available_ambulances": db.query(Ambulance).filter(Ambulance.status == "Available").count(),
        "assigned_ambulances": db.query(Ambulance).filter(Ambulance.status == "Assigned").count(),
        "en_route_ambulances": db.query(Ambulance).filter(Ambulance.status == "En Route").count(),
        "transporting_ambulances": db.query(Ambulance).filter(Ambulance.status == "Transporting Patient").count(),
        "responding_ambulances": db.query(Ambulance).filter(
            Ambulance.status.in_(["Assigned", "En Route", "Transporting Patient"])
        ).count(),
        "active_incidents": db.query(Incident).filter(Incident.status.in_(["Verified", "Active"])).count(),
        "completed_journeys": db.query(Emergency).filter(Emergency.status == "Completed").count(),
        "average_response_minutes": None,
        "data_label": "DEMO DATA",
    }


@app.get(f"{settings.api_prefix}/map")
def map_data(db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "operator", "driver"))):
    if user.role == "driver":
        ambulance = get_driver_ambulance(db, user)
        ambulances = [ambulance] if ambulance is not None else []
    else:
        ambulances = db.query(Ambulance).all()
    return {
        "nodes": [{"id": key, **value} for key, value in NODES.items()],
        "roads": [{"id": edge[2], "from": edge[0], "to": edge[1]} for edge in ROAD_EDGES],
        "ambulances": [{
            "id": row.id, "vehicle_number": row.vehicle_number, "driver_name": row.driver_name,
            "driver_user_id": row.driver_user_id, "status": row.status, "node_id": row.node_id,
            "latitude": row.latitude, "longitude": row.longitude, "location_source": row.location_source,
        } for row in ambulances],
        "incidents": [IncidentOut.model_validate(row).model_dump(mode="json") for row in db.query(Incident).all()],
        "hospitals": [{
            "id": row.id, "name": row.name, "latitude": row.latitude, "longitude": row.longitude,
            "address": row.address, "source": row.source,
        } for row in db.query(Hospital).order_by(Hospital.name).limit(100).all()],
        "data_sources": {
            "road_network": "DEMO DATA",
            "hospitals": "OpenStreetMap Overpass" if db.query(Hospital).count() else "Not loaded",
            "ambulance_location": "DEVICE GPS or DEMO DATA",
            "routing": settings.routing_provider.upper(),
            "traffic": "TomTom live traffic" if settings.routing_provider.casefold() == "tomtom" else "Not provided by selected routing provider",
        },
        "data_label": "DEMO DATA",
    }


@app.get(f"{settings.api_prefix}/ambulances")
def list_ambulances(db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "operator", "driver"))):
    if user.role == "driver":
        ambulance = get_driver_ambulance(db, user)
        rows = [ambulance] if ambulance is not None else []
    else:
        rows = db.query(Ambulance).order_by(Ambulance.id).all()
    return [{
        "id": row.id, "vehicle_number": row.vehicle_number, "driver_name": row.driver_name,
        "driver_user_id": row.driver_user_id, "status": row.status, "node_id": row.node_id,
        "latitude": row.latitude, "longitude": row.longitude, "location_source": row.location_source,
    } for row in rows]


@app.post(f"{settings.api_prefix}/ambulances", dependencies=[Depends(require_roles("admin"))])
async def create_ambulance(payload: AmbulanceCreate, db: Session = Depends(get_db)):
    driver_name = payload.driver_name
    if payload.driver_user_id is not None:
        driver_user = db.get(User, payload.driver_user_id)
        if driver_user is None:
            raise HTTPException(404, "Driver user not found")
        if driver_user.role != "driver":
            raise HTTPException(422, "Assigned user must have the driver role")
        if db.query(Ambulance).filter(Ambulance.driver_user_id == payload.driver_user_id).first():
            raise HTTPException(409, "Driver user is already assigned to another ambulance")
        driver_name = driver_user.name
    row = Ambulance(
        vehicle_number=payload.vehicle_number,
        driver_name=driver_name,
        driver_user_id=payload.driver_user_id,
        status="Available",
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Ambulance vehicle number or driver assignment already exists") from exc
    db.refresh(row)
    await manager.bind_driver_ambulance(row.driver_user_id, row.id)
    return {
        "id": row.id,
        "vehicle_number": row.vehicle_number,
        "driver_name": row.driver_name,
        "driver_user_id": row.driver_user_id,
        "status": row.status,
    }


def _serialize_emergency(db: Session, emergency: Emergency, *, active_incident_count: int | None = None) -> EmergencyOut:
    base = EmergencyOut.model_validate(emergency)
    eta = estimate_emergency_eta(db, emergency, active_incident_count=active_incident_count)
    return base.model_copy(update=eta)


@app.get(f"{settings.api_prefix}/emergencies", response_model=list[EmergencyOut])
def emergencies(db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "operator", "driver"))):
    query = db.query(Emergency)
    if user.role == "driver":
        ambulance = get_driver_ambulance(db, user)
        rows = [] if ambulance is None else query.filter(Emergency.ambulance_id == ambulance.id).order_by(Emergency.created_at.desc()).all()
    else:
        rows = query.order_by(Emergency.created_at.desc()).all()
    active_incident_count = db.query(Incident).filter(Incident.status.in_(["Verified", "Active"])).count()
    return [_serialize_emergency(db, row, active_incident_count=active_incident_count) for row in rows]


@app.post(f"{settings.api_prefix}/emergencies", response_model=EmergencyOut)
async def create_emergency(payload: EmergencyCreate, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    if payload.pickup_node and payload.pickup_node not in NODES:
        raise HTTPException(422, "Unknown demo pickup node")
    if payload.destination_node and payload.destination_node not in NODES:
        raise HTTPException(422, "Unknown demo destination node")
    values = payload.model_dump()
    values["pickup_node"] = payload.pickup_node or "geographic"
    values["destination_node"] = payload.destination_node or "geographic"
    emergency = Emergency(reference=f"ER-{uuid.uuid4().hex[:8].upper()}", **values)
    db.add(emergency)
    db.add(Notification(category="emergency", message=f"New {payload.priority.lower()} priority emergency {emergency.reference} created"))
    db.commit()
    db.refresh(emergency)
    await manager.broadcast({"type": "emergency.created", "reference": emergency.reference}, allowed_roles=("admin", "operator"))
    return _serialize_emergency(db, emergency)


@app.post(f"{settings.api_prefix}/emergencies/{{emergency_id}}/assign", response_model=EmergencyOut)
async def assign_ambulance(emergency_id: int, payload: Assignment, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    emergency, ambulance = assign_ambulance_atomic(db, emergency_id=emergency_id, ambulance_id=payload.ambulance_id)
    await manager.broadcast(
        {"type": "ambulance.assigned", "emergency_id": emergency.id, "ambulance_id": ambulance.id},
        allowed_roles=("admin", "operator", "driver"),
        target_ambulance_id=ambulance.id,
    )
    return _serialize_emergency(db, emergency)


@app.put(f"{settings.api_prefix}/emergencies/{{emergency_id}}/status", response_model=EmergencyOut)
async def update_emergency_status(
    emergency_id: int,
    payload: EmergencyStatus,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "operator", "driver")),
):
    driver_ambulance = get_driver_ambulance(db, user) if user.role == "driver" else None
    emergency = transition_emergency_status(
        db,
        emergency_id=emergency_id,
        new_status=payload.status,
        actor=user,
        driver_ambulance=driver_ambulance,
    )
    target_ambulance_id = emergency.ambulance_id
    await manager.broadcast(
        {"type": "emergency.status", "emergency_id": emergency.id, "status": emergency.status},
        allowed_roles=("admin", "operator", "driver") if target_ambulance_id is not None else ("admin", "operator"),
        target_ambulance_id=target_ambulance_id,
    )
    return _serialize_emergency(db, emergency)


def _authorize_emergency_route(db: Session, emergency_id: int, user: User):
    emergency = db.get(Emergency, emergency_id)
    if emergency is None:
        raise HTTPException(404, "Emergency not found")
    if user.role == "driver":
        ambulance = get_driver_ambulance(db, user)
        if ambulance is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This emergency is not assigned to your ambulance")
    elif user.role not in {"admin", "operator"}:
        raise HTTPException(403, "Insufficient role permissions")
    if emergency.status in {"Completed", "Cancelled"}:
        raise HTTPException(409, "Cannot plan a route for a closed emergency")
    return emergency


@app.post(f"{settings.api_prefix}/routes/optimize")
def route_optimize(
    payload: RouteRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "operator", "driver")),
):
    emergency = _authorize_emergency_route(db, payload.emergency_id, user) if payload.emergency_id is not None else None
    incidents = db.query(Incident).filter(Incident.status.in_(["Verified", "Active"])).all()
    try:
        routes = optimize_routes(payload.start_node, payload.destination_node, payload.priority, incidents)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not routes:
        raise HTTPException(404, "No available route connects these locations")
    journey_id = None
    if emergency is not None:
        journey = Journey(
            emergency_id=emergency.id,
            route_name=routes[0]["name"],
            node_path=json.dumps(routes[0]["nodes"]),
            distance_km=routes[0]["distance_km"],
            duration_minutes=routes[0]["duration_minutes"],
        )
        db.add(journey)
        db.commit()
        db.refresh(journey)
        journey_id = journey.id
    enriched = [
        {
            **route,
            "eta_prediction": estimate_route_eta(
                distance_km=route["distance_km"],
                duration_minutes=route["duration_minutes"],
                traffic_level=route.get("traffic_level"),
                incident_count=route.get("incident_edges", 0),
            ),
        }
        for route in routes
    ]
    return {"recommended": enriched[0], "alternatives": enriched[1:], "journey_id": journey_id, "data_label": "DEMO DATA"}


@app.post(f"{settings.api_prefix}/routes/directions")
async def geographic_directions(
    payload: GeoRouteRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "operator", "driver")),
):
    emergency = _authorize_emergency_route(db, payload.emergency_id, user) if payload.emergency_id is not None else None
    incidents = db.query(Incident).filter(
        Incident.status.in_(["Verified", "Active"]),
        Incident.latitude.is_not(None),
        Incident.longitude.is_not(None),
    ).all()
    try:
        result = await calculate_geographic_routes(
            (payload.start_longitude, payload.start_latitude),
            (payload.destination_longitude, payload.destination_latitude),
            payload.priority,
            incidents,
        )
    except GeospatialServiceError as exc:
        raise HTTPException(502, str(exc)) from exc

    journey_id = None
    if emergency:
        emergency.destination_latitude = payload.destination_latitude
        emergency.destination_longitude = payload.destination_longitude
        result_route = result["recommended"]
        journey = Journey(
            emergency_id=emergency.id,
            route_name=result_route["name"],
            node_path="[]",
            route_geometry=json.dumps(result_route["coordinates"]),
            route_mode="provider",
            provider=result["provider"],
            distance_km=result_route["distance_km"],
            duration_minutes=result_route["duration_minutes"],
        )
        db.add(journey)
        db.commit()
        db.refresh(journey)
        journey_id = journey.id

    def _enrich_geo_route(item: dict) -> dict:
        delay = item.get("traffic_delay_minutes")
        dur = item.get("duration_minutes") or 0
        traffic_ratio = min(1.0, max(0.0, delay / max(dur, 1.0))) if delay is not None else None
        return {
            **item,
            "eta_prediction": estimate_route_eta(
                distance_km=item["distance_km"],
                duration_minutes=item.get("duration_minutes"),
                traffic_level=traffic_ratio,
                incident_count=len(item.get("incident_ids") or []),
            ),
        }

    return {
        **result,
        "recommended": _enrich_geo_route(result["recommended"]),
        "alternatives": [_enrich_geo_route(alt) for alt in result.get("alternatives", [])],
        "journey_id": journey_id,
    }


@app.post(f"{settings.api_prefix}/places/search")
def places_search(payload: PlaceSearch, _user: User = Depends(require_roles("admin", "operator", "driver"))):
    try:
        return search_places(payload.query)
    except GeospatialServiceError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get(f"{settings.api_prefix}/places/hospitals")
def nearby_hospitals(
    latitude: float = Query(ge=-90, le=90),
    longitude: float = Query(ge=-180, le=180),
    radius_km: float = Query(default=15, gt=0, le=50),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles("admin", "operator", "driver")),
):
    try:
        result = search_hospitals(latitude, longitude, radius_km)
    except GeospatialServiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    for data in result["hospitals"]:
        hospital = db.query(Hospital).filter(Hospital.source_id == data["source_id"]).first()
        if hospital is None:
            hospital = Hospital(**data)
            db.add(hospital)
        else:
            hospital.name = data["name"]
            hospital.latitude = data["latitude"]
            hospital.longitude = data["longitude"]
            hospital.address = data["address"]
            hospital.updated_at = datetime.now(timezone.utc)
    db.commit()
    return result


@app.get(f"{settings.api_prefix}/routes/{{journey_id}}")
def get_journey_route(
    journey_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "operator", "driver")),
):
    journey = db.get(Journey, journey_id)
    if journey is None:
        raise HTTPException(404, "Journey route not found")
    emergency = db.get(Emergency, journey.emergency_id)
    if user.role == "driver":
        ambulance = get_driver_ambulance(db, user)
        if ambulance is None or emergency is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This journey is not assigned to your ambulance")
    return {
        "id": journey.id,
        "emergency_id": journey.emergency_id,
        "route_name": journey.route_name,
        "nodes": json.loads(journey.node_path),
        "coordinates": json.loads(journey.route_geometry) if journey.route_geometry else None,
        "route_mode": journey.route_mode,
        "provider": journey.provider,
        "distance_km": journey.distance_km,
        "duration_minutes": journey.duration_minutes,
        "created_at": journey.created_at,
    }


@app.get(f"{settings.api_prefix}/emergencies/{{emergency_id}}/routes")
def emergency_route_history(
    emergency_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "operator", "driver")),
):
    emergency = db.get(Emergency, emergency_id)
    if emergency is None:
        raise HTTPException(404, "Emergency not found")
    if user.role == "driver":
        ambulance = get_driver_ambulance(db, user)
        if ambulance is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This emergency is not assigned to your ambulance")
    journeys = (
        db.query(Journey)
        .filter(Journey.emergency_id == emergency_id)
        .order_by(Journey.created_at.asc(), Journey.id.asc())
        .all()
    )
    return [{
        "id": journey.id,
        "route_name": journey.route_name,
        "nodes": json.loads(journey.node_path),
        "coordinates": json.loads(journey.route_geometry) if journey.route_geometry else None,
        "route_mode": journey.route_mode,
        "provider": journey.provider,
        "distance_km": journey.distance_km,
        "duration_minutes": journey.duration_minutes,
        "created_at": journey.created_at,
    } for journey in journeys]


@app.post(f"{settings.api_prefix}/predictions/travel-time")
def predict_travel_time(payload: TravelTimeRequest, _user: User = Depends(require_roles("admin", "operator", "driver"))):
    from app.ml.travel_time import predict
    try:
        return predict(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get(f"{settings.api_prefix}/incidents", response_model=list[IncidentOut])
def incidents(db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator", "driver"))):
    return db.query(Incident).order_by(Incident.created_at.desc()).all()


@app.post(f"{settings.api_prefix}/incidents", response_model=IncidentOut)
async def report_incident(
    payload: IncidentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "operator", "driver")),
):
    valid_edges = {edge[2] for edge in ROAD_EDGES}
    if payload.edge_id and payload.edge_id not in valid_edges:
        raise HTTPException(422, "Unknown road edge")
    values = payload.model_dump()
    values["edge_id"] = payload.edge_id or "geographic"
    incident = Incident(**values, status="Reported", reported_by=user.name)
    db.add(incident)
    db.commit()
    db.refresh(incident)
    await manager.broadcast(
        {"type": "incident.reported", "incident_id": incident.id, "edge_id": incident.edge_id},
        allowed_roles=("admin", "operator", "driver"),
    )
    return incident


async def _broadcast_incident_route_updates(db: Session, event_type: str, incident: Incident, updates: list[dict]):
    for update in updates:
        if update.get("status") != "recalculated":
            continue
        emergency = db.get(Emergency, update["emergency_id"])
        target_ambulance_id = emergency.ambulance_id if emergency else None
        await manager.broadcast(
            {"type": "route.changed", **update},
            allowed_roles=("admin", "operator", "driver") if target_ambulance_id is not None else ("admin", "operator"),
            target_ambulance_id=target_ambulance_id,
        )
    await manager.broadcast(
        {"type": event_type, "incident_id": incident.id, "edge_id": incident.edge_id, "route_updates": updates},
        allowed_roles=("admin", "operator", "driver"),
        driver_event={"type": event_type, "incident_id": incident.id, "edge_id": incident.edge_id},
    )


@app.put(f"{settings.api_prefix}/incidents/{{incident_id}}/verify", response_model=IncidentOut)
async def verify_incident(incident_id: int, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found")
    # Persist incident status first so async external routing never holds a write lock or rolls it back.
    incident.status = "Verified"
    db.commit()
    db.refresh(incident)

    updates = recalculate_routes_for_active_emergencies(db)
    db.commit()
    updates.extend(await recalculate_geographic_routes_for_active_emergencies(db))

    await _broadcast_incident_route_updates(db, "incident.verified", incident, updates)
    return incident


@app.put(f"{settings.api_prefix}/incidents/{{incident_id}}/resolve", response_model=IncidentOut)
async def resolve_incident(incident_id: int, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found")
    # Persist incident status first so async external routing never holds a write lock or rolls it back.
    incident.status = "Resolved"
    db.commit()
    db.refresh(incident)

    updates = recalculate_routes_for_active_emergencies(db)
    db.commit()
    updates.extend(await recalculate_geographic_routes_for_active_emergencies(db, force=True))

    await _broadcast_incident_route_updates(db, "incident.resolved", incident, updates)
    return incident


@app.post(f"{settings.api_prefix}/tracking/location")
async def update_location(payload: LocationUpdate, db: Session = Depends(get_db), user: User = Depends(require_roles("driver"))):
    if payload.source == "simulated" and payload.node_id not in NODES:
        raise HTTPException(422, "Unknown location node")
    ambulance = get_driver_ambulance(db, user)
    if ambulance is None:
        raise HTTPException(422, "Driver account is required to update ambulance GPS")
    if payload.source == "gps":
        ambulance.latitude = payload.latitude
        ambulance.longitude = payload.longitude
        ambulance.node_id = "gps"
    else:
        ambulance.node_id = payload.node_id
        ambulance.latitude = NODES[payload.node_id]["lat"]
        ambulance.longitude = NODES[payload.node_id]["lon"]
    ambulance.location_source = payload.source
    ambulance.last_seen = datetime.now(timezone.utc)
    db.commit()
    await manager.broadcast(
        {
            "type": "ambulance.location",
            "ambulance_id": ambulance.id,
            "node_id": ambulance.node_id,
            "latitude": ambulance.latitude,
            "longitude": ambulance.longitude,
            "source": ambulance.location_source,
        },
        allowed_roles=("admin", "operator", "driver"),
        target_ambulance_id=ambulance.id,
    )
    return {"status": "updated", "source": payload.source, "label": "DEMO DATA" if payload.source == "simulated" else "DEVICE GPS"}


@app.get(f"{settings.api_prefix}/notifications")
def notifications(db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    rows = db.query(Notification).order_by(Notification.created_at.desc()).limit(20).all()
    return [{"id": row.id, "category": row.category, "message": row.message, "created_at": row.created_at} for row in rows]


@app.websocket("/ws/live-map")
@app.websocket("/ws/notifications")
async def live_map_socket(
    websocket: WebSocket,
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    auth_header = websocket.headers.get("authorization", "")
    resolved_token = token
    if not resolved_token and auth_header.lower().startswith("bearer "):
        resolved_token = auth_header[7:].strip()

    auth_result = authenticate_websocket_user(resolved_token, db)
    db.close()
    if auth_result is None:
        await websocket.close(code=1008)
        return

    user, ambulance_id, exp = auth_result
    await manager.connect(
        websocket,
        user_id=user.id,
        role=user.role,
        ambulance_id=ambulance_id,
        exp=exp,
    )
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await manager.disconnect(websocket)
