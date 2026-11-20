from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.algorithms.routes import NODES, ROAD_EDGES, optimize_routes
from app.core.config import settings
from app.database import SessionLocal, get_db
from app.demo import seed_demo_data
from app.models import Ambulance, Emergency, Hospital, Incident, Journey, Notification, User
from app.schemas import AmbulanceCreate, Assignment, EmergencyCreate, EmergencyOut, EmergencyStatus, GeoRouteRequest, HospitalSearch, IncidentCreate, IncidentOut, LocationUpdate, PlaceSearch, RouteRequest, TravelTimeRequest, UserCreate, UserOut
from app.services.geospatial import GeospatialServiceError, calculate_geographic_routes, search_hospitals, search_places
from app.services.routing import recalculate_emergency_route, recalculate_geographic_routes_for_active_emergencies, recalculate_routes_for_active_emergencies
from app.security import create_access_token, get_current_user, hash_password, require_roles, verify_password

@asynccontextmanager
async def lifespan(_app: FastAPI):
    alembic_config = AlembicConfig(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    command.upgrade(alembic_config, "head")
    with SessionLocal() as db:
        seed_demo_data(db)
    yield


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ConnectionManager:
    def __init__(self):
        self.connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.connections.add(websocket)

    def disconnect(self, websocket: WebSocket):
        self.connections.discard(websocket)

    async def broadcast(self, event):
        stale = []
        for connection in self.connections:
            try:
                await connection.send_json(event)
            except Exception:
                stale.append(connection)
        for connection in stale:
            self.disconnect(connection)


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
    if db.query(User).filter(User.email == payload.email.lower()).first():
        raise HTTPException(409, "Email is already registered")
    user = User(name=payload.name, email=payload.email.lower(), password_hash=hash_password(payload.password), role="operator")
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@app.post(f"{settings.api_prefix}/auth/login")
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form.username.lower()).first()
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password", headers={"WWW-Authenticate": "Bearer"})
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": UserOut.model_validate(user)}


@app.get(f"{settings.api_prefix}/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@app.get(f"{settings.api_prefix}/dashboard/overview")
def dashboard(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return {
        "active_emergencies": db.query(Emergency).filter(Emergency.status.notin_(["Completed", "Cancelled"])).count(),
        "available_ambulances": db.query(Ambulance).filter(Ambulance.status == "Available").count(),
        "responding_ambulances": db.query(Ambulance).filter(Ambulance.status.in_(["En Route", "Transporting Patient"])).count(),
        "active_incidents": db.query(Incident).filter(Incident.status.in_(["Verified", "Active"])).count(),
        "completed_journeys": db.query(Emergency).filter(Emergency.status == "Completed").count(),
        "average_response_minutes": None,
        "data_label": "DEMO DATA",
    }


@app.get(f"{settings.api_prefix}/map")
def map_data(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    ambulances = db.query(Ambulance).all()
    if user.role == "driver":
        ambulances = [ambulance for ambulance in ambulances if ambulance.driver_name == user.name]
    return {
        "nodes": [{"id": key, **value} for key, value in NODES.items()],
        "roads": [{"id": edge[2], "from": edge[0], "to": edge[1]} for edge in ROAD_EDGES],
        "ambulances": [{
            "id": row.id, "vehicle_number": row.vehicle_number, "driver_name": row.driver_name,
            "status": row.status, "node_id": row.node_id, "latitude": row.latitude,
            "longitude": row.longitude, "location_source": row.location_source,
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
def list_ambulances(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(Ambulance).order_by(Ambulance.id).all()
    if user.role == "driver":
        rows = [row for row in rows if row.driver_name == user.name]
    return [{
        "id": row.id, "vehicle_number": row.vehicle_number, "driver_name": row.driver_name,
        "status": row.status, "node_id": row.node_id, "latitude": row.latitude,
        "longitude": row.longitude, "location_source": row.location_source,
    } for row in rows]


@app.post(f"{settings.api_prefix}/ambulances", dependencies=[Depends(require_roles("admin"))])
def create_ambulance(payload: AmbulanceCreate, db: Session = Depends(get_db)):
    row = Ambulance(**payload.model_dump(), status="Available")
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "vehicle_number": row.vehicle_number, "driver_name": row.driver_name, "status": row.status}


@app.get(f"{settings.api_prefix}/emergencies", response_model=list[EmergencyOut])
def emergencies(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    query = db.query(Emergency)
    if user.role == "driver":
        ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first()
        return [] if ambulance is None else query.filter(Emergency.ambulance_id == ambulance.id).order_by(Emergency.created_at.desc()).all()
    return query.order_by(Emergency.created_at.desc()).all()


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
    await manager.broadcast({"type": "emergency.created", "reference": emergency.reference})
    return emergency


@app.post(f"{settings.api_prefix}/emergencies/{{emergency_id}}/assign", response_model=EmergencyOut)
async def assign_ambulance(emergency_id: int, payload: Assignment, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    emergency = db.get(Emergency, emergency_id)
    ambulance = db.get(Ambulance, payload.ambulance_id)
    if emergency is None or ambulance is None:
        raise HTTPException(404, "Emergency or ambulance not found")
    if ambulance.status != "Available":
        raise HTTPException(409, "Ambulance is not available")
    emergency.ambulance_id = ambulance.id
    emergency.status = "Ambulance Assigned"
    ambulance.status = "Assigned"
    db.add(Notification(category="assignment", message=f"{ambulance.vehicle_number} assigned to {emergency.reference}"))
    db.commit()
    db.refresh(emergency)
    await manager.broadcast({"type": "ambulance.assigned", "emergency_id": emergency.id, "ambulance_id": ambulance.id})
    return emergency


@app.put(f"{settings.api_prefix}/emergencies/{{emergency_id}}/status", response_model=EmergencyOut)
async def update_emergency_status(emergency_id: int, payload: EmergencyStatus, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    emergency = db.get(Emergency, emergency_id)
    if emergency is None:
        raise HTTPException(404, "Emergency not found")
    if user.role == "driver":
        ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first()
        if ambulance is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This emergency is not assigned to your ambulance")
    elif user.role not in {"admin", "operator"}:
        raise HTTPException(403, "Insufficient role permissions")
    if emergency.status in {"Completed", "Cancelled"}:
        raise HTTPException(409, "Emergency is already closed")
    emergency.status = payload.status
    if payload.status in {"Completed", "Cancelled"} and emergency.ambulance_id:
        ambulance = db.get(Ambulance, emergency.ambulance_id)
        if ambulance:
            ambulance.status = "Available"
    db.commit()
    db.refresh(emergency)
    await manager.broadcast({"type": "emergency.status", "emergency_id": emergency.id, "status": emergency.status})
    return emergency


@app.post(f"{settings.api_prefix}/routes/optimize")
def route_optimize(payload: RouteRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    emergency = None
    if payload.emergency_id is not None:
        emergency = db.get(Emergency, payload.emergency_id)
        if emergency is None:
            raise HTTPException(404, "Emergency not found")
        if user.role == "driver":
            ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first()
            if ambulance is None or emergency.ambulance_id != ambulance.id:
                raise HTTPException(403, "This emergency is not assigned to your ambulance")
        elif user.role not in {"admin", "operator"}:
            raise HTTPException(403, "Insufficient role permissions")
        if emergency.status in {"Completed", "Cancelled"}:
            raise HTTPException(409, "Cannot plan a route for a closed emergency")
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
    return {"recommended": routes[0], "alternatives": routes[1:], "journey_id": journey_id, "data_label": "DEMO DATA"}


def _authorize_emergency_route(db: Session, emergency_id: int, user: User):
    emergency = db.get(Emergency, emergency_id)
    if emergency is None:
        raise HTTPException(404, "Emergency not found")
    if user.role == "driver":
        ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first()
        if ambulance is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This emergency is not assigned to your ambulance")
    elif user.role not in {"admin", "operator"}:
        raise HTTPException(403, "Insufficient role permissions")
    if emergency.status in {"Completed", "Cancelled"}:
        raise HTTPException(409, "Cannot plan a route for a closed emergency")
    return emergency


@app.post(f"{settings.api_prefix}/routes/directions")
async def geographic_directions(payload: GeoRouteRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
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
    return {**result, "journey_id": journey_id}


@app.post(f"{settings.api_prefix}/places/search")
def places_search(payload: PlaceSearch, _user: User = Depends(get_current_user)):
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
    _user: User = Depends(get_current_user),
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
def get_journey_route(journey_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    journey = db.get(Journey, journey_id)
    if journey is None:
        raise HTTPException(404, "Journey route not found")
    emergency = db.get(Emergency, journey.emergency_id)
    if user.role == "driver":
        ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first()
        if ambulance is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This journey is not assigned to your ambulance")
    elif user.role not in {"admin", "operator"}:
        raise HTTPException(403, "Insufficient role permissions")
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
def emergency_route_history(emergency_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    emergency = db.get(Emergency, emergency_id)
    if emergency is None:
        raise HTTPException(404, "Emergency not found")
    if user.role == "driver":
        ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first()
        if ambulance is None or emergency.ambulance_id != ambulance.id:
            raise HTTPException(403, "This emergency is not assigned to your ambulance")
    elif user.role not in {"admin", "operator"}:
        raise HTTPException(403, "Insufficient role permissions")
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
def predict_travel_time(payload: TravelTimeRequest, _user: User = Depends(get_current_user)):
    from app.ml.travel_time import predict
    return predict(payload.model_dump())


@app.get(f"{settings.api_prefix}/incidents", response_model=list[IncidentOut])
def incidents(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return db.query(Incident).order_by(Incident.created_at.desc()).all()


@app.post(f"{settings.api_prefix}/incidents", response_model=IncidentOut)
async def report_incident(payload: IncidentCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    valid_edges = {edge[2] for edge in ROAD_EDGES}
    if payload.edge_id and payload.edge_id not in valid_edges:
        raise HTTPException(422, "Unknown road edge")
    values = payload.model_dump()
    values["edge_id"] = payload.edge_id or "geographic"
    incident = Incident(**values, status="Reported", reported_by=user.name)
    db.add(incident)
    db.commit()
    db.refresh(incident)
    await manager.broadcast({"type": "incident.reported", "incident_id": incident.id, "edge_id": incident.edge_id})
    return incident


@app.put(f"{settings.api_prefix}/incidents/{{incident_id}}/verify", response_model=IncidentOut)
async def verify_incident(incident_id: int, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found")
    incident.status = "Verified"
    db.flush()
    updates = recalculate_routes_for_active_emergencies(db)
    updates.extend(await recalculate_geographic_routes_for_active_emergencies(db))
    db.commit()
    db.refresh(incident)
    for update in updates:
        if update["status"] == "recalculated":
            await manager.broadcast({"type": "route.changed", **update})
    await manager.broadcast({"type": "incident.verified", "incident_id": incident.id, "route_updates": updates})
    return incident


@app.put(f"{settings.api_prefix}/incidents/{{incident_id}}/resolve", response_model=IncidentOut)
async def resolve_incident(incident_id: int, db: Session = Depends(get_db), _user: User = Depends(require_roles("admin", "operator"))):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found")
    incident.status = "Resolved"
    db.flush()
    updates = recalculate_routes_for_active_emergencies(db)
    updates.extend(await recalculate_geographic_routes_for_active_emergencies(db, force=True))
    db.commit()
    db.refresh(incident)
    for update in updates:
        if update["status"] == "recalculated":
            await manager.broadcast({"type": "route.changed", **update})
    await manager.broadcast({"type": "incident.resolved", "incident_id": incident.id, "route_updates": updates})
    return incident


@app.post(f"{settings.api_prefix}/tracking/location")
async def update_location(payload: LocationUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if payload.source == "simulated" and payload.node_id not in NODES:
        raise HTTPException(422, "Unknown location node")
    ambulance = db.query(Ambulance).filter(Ambulance.driver_name == user.name).first() if user.role == "driver" else None
    if user.role != "driver":
        raise HTTPException(403, "Only authenticated driver accounts may update GPS")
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
    await manager.broadcast({
        "type": "ambulance.location",
        "ambulance_id": ambulance.id,
        "node_id": ambulance.node_id,
        "latitude": ambulance.latitude,
        "longitude": ambulance.longitude,
        "source": ambulance.location_source,
    })
    return {"status": "updated", "source": payload.source, "label": "DEMO DATA" if payload.source == "simulated" else "DEVICE GPS"}


@app.get(f"{settings.api_prefix}/notifications")
def notifications(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    rows = db.query(Notification).order_by(Notification.created_at.desc()).limit(20).all()
    return [{"id": row.id, "category": row.category, "message": row.message, "created_at": row.created_at} for row in rows]


@app.websocket("/ws/live-map")
@app.websocket("/ws/notifications")
async def live_map_socket(websocket: WebSocket, token: str):
    from jose import JWTError, jwt
    try:
        jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except JWTError:
        await websocket.close(code=1008)
        return
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
