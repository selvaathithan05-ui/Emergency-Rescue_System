# ERS System Architecture

This document describes the implemented architecture of the **Emergency Route Intelligence System (ERS)** across the frontend, backend services, database layer, real-time WebSocket stream, and ML ETA prediction pipeline.

---

## 1. High-Level System Architecture

```mermaid
flowchart LR
    subgraph Client["Frontend (Next.js 16 + React 19)"]
        UI["Unified Command Dashboard<br/>(app/page.jsx + App Router pages)"]
        Map["MapLibre GL Canvas<br/>(app/components/ERSMap.jsx)"]
        Geo["Browser Geolocation API"]
    end

    subgraph API["Backend (FastAPI + Uvicorn)"]
        Main["REST & WebSocket Endpoints<br/>(app/main.py)"]
        Sec["JWT, Bcrypt & RBAC<br/>(app/security.py, app/bootstrap.py)"]
        Dispatch["Atomic Dispatch & State Machines<br/>(app/services/dispatch.py)"]
        Graph["NetworkX Demo Graph Optimizer<br/>(app/algorithms/routes.py)"]
        GeoSvc["Geospatial Provider Client<br/>(app/services/geospatial.py)"]
        Reroute["Active Route Recalculation<br/>(app/services/routing.py)"]
        ETA["ETA Integration Service<br/>(app/services/eta.py)"]
        ML["RandomForest ETA Artifact<br/>(app/ml/travel_time.py + eta_model.joblib)"]
    end

    subgraph DB["Persistence (SQLAlchemy 2.0 + Alembic)"]
        SQLite[("SQLite (ers.db, PRAGMA FK=ON)<br/>or PostgreSQL 16 / PostGIS (Compose)")]
    end

    subgraph External["External Geospatial Services"]
        Tiles["OpenStreetMap Raster Tiles"]
        Nom["OSM Nominatim Geocoding"]
        Overpass["OSM Overpass Hospitals"]
        Providers["OSRM (default) / ORS / TomTom"]
    end

    UI -->|REST JSON + Bearer JWT| Main
    UI <-->|WS /ws/live-map?token=...| Main
    Geo -->|GPS watchPosition >=5s| UI
    Map -->|XYZ tiles| Tiles

    Main --> Sec
    Main --> Dispatch
    Main --> Graph
    Main --> GeoSvc
    Main --> Reroute
    Main --> ETA
    Dispatch --> SQLite
    Main --> SQLite
    Reroute --> Graph
    Reroute --> GeoSvc
    Reroute --> SQLite
    ETA --> ML
    ETA --> SQLite

    GeoSvc -->|1 req/s + 1h cache| Nom
    GeoSvc -->|30m cache| Overpass
    GeoSvc -->|Async HTTP + OSRM fallback| Providers
```

---

## 2. Layer Responsibilities

### 2.1 Frontend (`frontend/`)
- **App Router Shell (`app/page.jsx`, `app/*/page.jsx`):** Serves `/`, `/overview`, `/map`, `/emergencies`, `/ambulances`, `/incidents`, and `/routes`. Manages tab-scoped JWT authentication (`sessionStorage`), role-based UI visibility (`admin`, `operator`, `driver`, `viewer`), emergency creation (demo nodes or custom OSM/coordinate locations), atomic ambulance assignment, valid status progression, and incident reporting/verification/resolution.
- **Map Visualization (`app/components/ERSMap.jsx`):** Dynamically loads MapLibre GL with OpenStreetMap raster tiles centered on Madurai (`[78.1198, 9.9252]`), renders hospitals, demo nodes, active emergency pickups, unresolved incidents, and route GeoJSON lines, and visually distinguishes live device GPS ambulances (`LIVE DEVICE GPS`) from simulated units (`SIMULATED`).

### 2.2 Backend (`backend/app/`)
- **API & Lifecycle (`app/main.py`):** Validates production secrets (`validate_production_settings`), runs Alembic migrations (`upgrade head`), optionally seeds demo fixtures (`demo.py`) and initial bootstrap admin (`bootstrap.py`), and exposes 26 REST endpoints + 2 WebSocket channels.
- **Security & Ownership (`app/security.py`, `app/schemas.py`):**
  - `bcrypt` password hashing with strict 72 UTF-8 byte boundary validation (`truncate_error=True`).
  - `HS256` JWT tokens (60-minute expiry) and positive `require_roles(...)` allowlists across every protected endpoint.
  - Public `/api/v1/auth/register` creates `"viewer"` accounts only (`403` on protected dispatch/fleet/routing routes, `1008` on WebSockets). Privileged accounts (`admin`, `operator`, `driver`) are provisioned via `POST /api/v1/admin/users` or startup bootstrap.
  - Driver ownership resolved centrally via `get_driver_ambulance(db, user)` using `Ambulance.driver_user_id == user.id`.
- **Dispatch & State Machines (`app/services/dispatch.py`):** Enforces concurrency-safe atomic assignment and synchronized emergency/ambulance lifecycle transitions.
- **Routing & Rerouting (`app/algorithms/routes.py`, `app/services/geospatial.py`, `app/services/routing.py`):**
  - Dual routing: NetworkX k-shortest simple paths on the 6-node Madurai demo graph (`ROAD_EDGES` reliability `0.84`–`0.95`, additive `_edge_cost`), and provider-backed road directions (OSRM, OpenRouteService, or TomTom with automatic OSRM fallback and 120 m incident proximity filtering/penalties).
  - Incident verification/resolution commits the incident first, runs demo rerouting safely (skipping `node_id="gps"` / `"geographic"` without crashing), and performs async provider recalculations using read-only snapshots outside DB write locks.

---

## 3. Request & Dispatch Workflow

```mermaid
sequenceDiagram
    actor Op as Dispatcher (Operator/Admin)
    participant FE as Next.js UI
    participant API as FastAPI (main.py)
    participant Dispatch as services/dispatch.py
    participant DB as SQLite / Postgres
    participant WS as ConnectionManager

    Op->>FE: Create Emergency (Demo node or OSM/Coords)
    FE->>API: POST /api/v1/emergencies
    API->>DB: Insert Emergency (status="Pending")
    API->>WS: Broadcast emergency.created (admin, operator)
    API-->>FE: EmergencyOut + ML ETA (pickup_to_hospital)

    Op->>FE: Select Available Ambulance & Click Assign
    FE->>API: POST /api/v1/emergencies/{id}/assign
    API->>Dispatch: assign_ambulance_atomic()
    Dispatch->>DB: BEGIN IMMEDIATE (SQLite) / Row Update
    Dispatch->>DB: Conditional UPDATE ambulances (Available -> Assigned)
    Dispatch->>DB: Conditional UPDATE emergencies (Pending -> Ambulance Assigned)
    Dispatch->>DB: Commit (or Rollback -> 409 Conflict)
    API->>WS: Broadcast ambulance.assigned (admin, operator, target driver)
    API-->>FE: EmergencyOut + ML ETA (to_pickup)

    Op->>FE: Advance Status (Dispatched -> Picked Up -> Completed)
    FE->>API: PUT /api/v1/emergencies/{id}/status
    API->>Dispatch: transition_emergency_status()
    Dispatch->>DB: Synchronize Emergency & Ambulance statuses atomically
    API->>WS: Broadcast emergency.status (admin, operator, target driver)
    API-->>FE: Updated EmergencyOut (Available upon Completed/Cancelled)
```

### Validated State Machines
- **Emergency Lifecycle:** `Pending → Ambulance Assigned → Dispatched → En Route to Pickup → Patient Picked Up → En Route to Hospital → Completed` (`Cancelled` permitted from any non-terminal state; terminal states are immutable).
- **Ambulance Lifecycle:** `Available → Assigned → En Route → Transporting Patient → Available`.

---

## 4. GPS & WebSocket Data Flow

1. **Driver Acquisition (`page.jsx`):** Authenticated `driver` accounts toggle **Share device GPS**, invoking `navigator.geolocation.watchPosition` (throttled client-side to >= 5 seconds).
2. **Persistence (`POST /api/v1/tracking/location`):** Validates `driver` role, looks up vehicle via `get_driver_ambulance(db, user)`, updates `latitude`, `longitude`, `node_id = "gps"`, `location_source = "gps"`, and `last_seen`.
3. **Scoped WebSocket Broadcast (`ConnectionManager`):**
   - `authenticate_websocket_user` verifies the JWT signature, expiry, live DB `User` existence, and role (`admin`, `operator`, `driver`; `viewer` closed with code `1008`). Handshake DB session closes immediately before entering the socket receive loop.
   - Broadcasts snapshot `self.connections` under `asyncio.Lock`, disconnect stale/expired sockets cleanly, and isolate driver events so drivers only receive their own vehicle's `ambulance.location`, `ambulance.assigned`, `emergency.status`, `route.changed`, and `route_updates`-stripped incident notices.
   - Frontend automatically reconnects on socket close (`3s` delay) and refreshes dashboard/map/ETA state.

---

## 5. ML ETA Prediction Pipeline

```mermaid
flowchart LR
    Train["Synthetic Generator<br/>(2,500 Madurai-calibrated samples)"] -->|80/20 split| Fit["RandomForestRegressor<br/>(6 features, no target leakage)"]
    Fit -->|Evaluated on 500 test samples| Metrics["MAE: 3.34m | RMSE: 5.05m | R²: 0.966<br/>vs Baseline MAE: 12.03m"]
    Fit -->|joblib.dump| Artifact["backend/app/ml/artifacts/eta_model.joblib"]

    Artifact -->|Loaded once & cached| Predict["ml/travel_time.py: predict()"]
    Predict -->|Unavailable / error| Fallback["fallback_predict()<br/>(DeterministicSpeedHeuristic)"]
    Predict --> Routes["/routes/optimize & /routes/directions"]
    Predict --> Emergencies["/emergencies (pickup / hospital legs)"]
    Predict --> TravelAPI["POST /api/v1/predictions/travel-time"]
```

- **Features (`6`):** `distance_km`, `traffic_level`, `time_of_day`, `day_of_week`, `incident_count`, `road_factor` (`urban`, `arterial`, `highway`). `historical_average_minutes` is excluded from model features to prevent target-proxy data leakage.
- **Transparency:** Every prediction response identifies `"prediction_source"` (`"ml_model"` or `"fallback_heuristic"`) and `"training_data": "synthetic_demo_data"`. The UI distinguishes **ML ETA · SYNTHETIC** from **FALLBACK ESTIMATE** badges.

---

## 6. Database Relationship Overview

```mermaid
erDiagram
    users {
        int id PK
        string name
        string email UK
        string password_hash
        string role
        datetime created_at
    }
    ambulances {
        int id PK
        string vehicle_number UK
        string driver_name
        int driver_user_id FK "NULL, ON DELETE SET NULL, partial unique"
        string status "Indexed"
        string node_id
        float latitude
        float longitude
        string location_source
        datetime last_seen
    }
    emergencies {
        int id PK
        string reference UK
        string category
        string priority
        string pickup_node
        string destination_node
        string pickup_label
        float pickup_latitude
        float pickup_longitude
        string destination_label
        float destination_latitude
        float destination_longitude
        string status "Indexed"
        int ambulance_id FK "Partial unique on active emergencies"
        datetime created_at "Indexed"
    }
    journeys {
        int id PK
        int emergency_id FK "Indexed"
        string route_name
        text node_path
        text route_geometry
        string route_mode
        string provider
        float distance_km
        float duration_minutes
        datetime created_at
    }
    incidents {
        int id PK
        string incident_type
        string edge_id "Indexed"
        float latitude
        float longitude
        int severity
        text description
        string status "Indexed"
        string reported_by
        string source
        string external_id
        datetime created_at
    }
    hospitals {
        int id PK
        string source_id UK
        string name
        float latitude
        float longitude
        text address
        string source
        datetime updated_at
    }
    notifications {
        int id PK
        string category
        text message
        datetime created_at
    }

    users ||--o| ambulances : "driver_user_id (ON DELETE SET NULL)"
    ambulances ||--o{ emergencies : "ambulance_id (1 active max)"
    emergencies ||--o{ journeys : "emergency_id"
```

- SQLite connections automatically enable `PRAGMA foreign_keys=ON` and `PRAGMA busy_timeout=5000` (`backend/app/database.py`).
- Migration chain: `20261119_01` (geospatial fields & hospitals) → `20261224_02` (SQLite FK-safe `driver_user_id` column, unambiguous backfill, partial unique constraints, and status/FK indexes).
