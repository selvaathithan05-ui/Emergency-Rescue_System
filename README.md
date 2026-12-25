# ERS — Emergency Route Intelligence System

An end-to-end emergency dispatch, ambulance fleet tracking, dual-engine route optimization, and machine-learning ETA prediction platform built with **FastAPI**, **SQLAlchemy**, **Alembic**, **Next.js**, **MapLibre GL JS**, **NetworkX**, and **scikit-learn**.

> **Project Integrity Note:** This repository transparently distinguishes provider-backed capabilities (OpenStreetMap Nominatim/Overpass geocoding, OSRM/OpenRouteService/TomTom routing) from demo/synthetic components (seeded Madurai dispatch fleet and a synthetic-data Random Forest ETA model calibrated for demonstration corridors).

---

## Table of Contents

- [Problem Statement & Objectives](#problem-statement--objectives)
- [Key Features](#key-features)
- [Application Screenshots](#application-screenshots)
- [Technology Stack](#technology-stack)
- [Architecture Overview](#architecture-overview)
- [System Workflow & Lifecycles](#system-workflow--lifecycles)
- [ML ETA Prediction Methodology](#ml-eta-prediction-methodology)
- [Setup & Execution (Windows)](#setup--execution-windows)
- [Environment Variables](#environment-variables)
- [Database Migrations](#database-migrations)
- [Demo Accounts (Local Development Only)](#demo-accounts-local-development-only)
- [API & WebSocket Reference](#api--websocket-reference)
- [Testing & Verification](#testing--verification)
- [Current Limitations & Future Roadmap](#current-limitations--future-roadmap)

---

## Problem Statement & Objectives

Emergency medical dispatch systems must coordinate incident intake, conflict-free vehicle assignment, dynamic routing around road disruptions, live telemetry, and realistic travel-time estimation under strict authorization rules.

ERS addresses this end-to-end through four engineering objectives:

1. **Conflict-Free Dispatch:** Guarantee at most one active emergency per ambulance via database-level locks, atomic conditional updates, partial unique indexes, and strict state machines.
2. **Role-Scoped Security:** Enforce fail-closed public registration (`viewer`), admin-managed provisioning, JWT-authenticated WebSocket channels with role/ownership filtering, and UTF-8 72-byte bcrypt boundary validation.
3. **Resilient Dual Routing:** Support real geographic routing via OSRM/OpenRouteService/TomTom and OpenStreetMap Nominatim/Overpass lookups alongside a weighted NetworkX demo road graph with incident closure awareness.
4. **Honest ML Travel-Time Estimation:** Augment dispatch and route selection with a persisted scikit-learn `RandomForestRegressor` benchmarked against a deterministic baseline, exposing explicit source labels (`ml_model` vs `fallback`) and synthetic-data disclaimers in the UI.

---

## Key Features

### Emergency Creation & Dispatch
- Create emergencies using either **demo Madurai corridor nodes** or **custom pickup/hospital coordinates** resolved via OpenStreetMap Nominatim (`/api/v1/places/search`) and hospital POI search (`/api/v1/places/hospitals`).
- Filter dispatch queues by status and progress requests cleanly through validated lifecycle transitions.

### Atomic Ambulance Assignment
- Concurrent assignment protection using SQLite `BEGIN IMMEDIATE` / PostgreSQL row updates combined with atomic `UPDATE ... WHERE` checks and partial unique indexes (`ix_emergencies_active_ambulance_unique`, `ix_journeys_active_ambulance_unique`).
- Enforces strict **Emergency** and **Ambulance** state machines so completed or cancelled emergencies immediately release their assigned ambulance back to `Available`.

### Role-Based Access Control (RBAC)
- Four enforced roles: `admin`, `operator`, `driver`, and `viewer`.
- Public `POST /api/v1/auth/register` always assigns the `viewer` role; operators, drivers, and admins are provisioned exclusively by admins via `POST /api/v1/admin/users` or the CLI bootstrap utility (`python -m app.bootstrap`).
- Drivers are linked cleanly via nullable `Ambulance.driver_user_id` (`ON DELETE SET NULL`) and isolated via `get_driver_ambulance(...)`, ensuring drivers only receive and transmit telemetry for their assigned vehicle.

### Live GPS & Simulated Fleet Tracking
- Browser Geolocation transmission via `POST /api/v1/tracking/location` and live updates over WebSockets (`/ws/live-map` and `/ws/notifications`).
- The UI explicitly badges telemetry as **`LIVE GPS`** (hardware coordinates received) or **`SIMULATED`** (seeded demo positions), avoiding misleading live-tracking indicators when browser GPS is inactive.
- Safe handling of GPS-tracked (`node_id="gps"`) and geographic (`destination_node="geographic"`) emergencies during active incident rerouting.

### Route Optimization
- **Geographic Routing:** Real road geometry, turn-by-turn steps, and alternatives via OSRM (`ROUTING_PROVIDER=osrm`), OpenRouteService (`ors`), or TomTom (`tomtom`), with automatic fallback when external providers are unavailable.
- **Demo Graph Routing:** NetworkX Dijkstra shortest path and Yen's K-shortest alternative paths (`shortest_simple_paths`) over a 10-node seeded Madurai network with road closure filtering and corrected reliability weighting (`1.0 - reliability` penalty).

### ML-Based Emergency ETA Prediction
- Persisted `RandomForestRegressor` model (`backend/app/ml/artifacts/eta_model.joblib`) integrated across `/api/v1/predictions/travel-time`, `/api/v1/routes/optimize`, `/api/v1/routes/directions`, `/api/v1/emergencies`, `/api/v1/ambulances`, and `/api/v1/dashboard/overview`.
- Returns point estimate, uncertainty interval (`eta_range_minutes`), `eta_source` (`ml_model` or deterministic `fallback`), model benchmark metrics, and training-data disclosure.

---

## Application Screenshots

> Captured directly from the running Next.js + FastAPI application against the local migrated SQLite database.

### 1. Overview Dashboard & Dispatch Summary
![ERS Overview Dashboard](docs/screenshots/01_overview_dashboard.png)

### 2. Emergency Management & Atomic Assignment
![ERS Emergency Dispatch](docs/screenshots/02_emergencies_dispatch.png)

### 3. Ambulance Fleet & Ownership Status
![ERS Ambulance Fleet](docs/screenshots/04_ambulance_fleet.png)

### 4. Route Intelligence & ML ETA Comparison
![ERS Route Intelligence and ML ETA](docs/screenshots/05_route_ml_eta.png)

> **Map Tile Capture Limitation:** The standalone MapLibre `/map` view could not render external OpenStreetMap raster tiles in the offline headless capture sandbox (producing the offline banner visible inside the Overview map container). To avoid displaying an unrendered map tile canvas, a standalone `/map` screenshot was omitted; in a network-connected browser with WebGL enabled, `ERSMap.jsx` renders OSM tiles, ambulance markers, route polylines, and incident pins.

---

## Technology Stack

| Layer | Technologies & Libraries |
| :--- | :--- |
| **Backend API** | Python 3.12, FastAPI `0.115.12`, Uvicorn `0.34.0`, Pydantic Settings `2.8.1` |
| **Database & ORM** | SQLAlchemy `2.0.40`, Alembic `1.15.2`, SQLite (local dev with `PRAGMA foreign_keys=ON`), PostgreSQL 16 + PostGIS (`docker-compose.yml`) |
| **Security & Auth** | `python-jose` (`3.4.0`, HS256 JWT), `passlib` (`1.7.4`) + `bcrypt` (`4.0.1`) with 72-byte UTF-8 boundary enforcement |
| **Geospatial & Routing** | NetworkX `3.4.2`, `httpx` `0.28.1`, OSRM / OpenRouteService / TomTom, OpenStreetMap Nominatim & Overpass API |
| **Machine Learning** | `scikit-learn` `1.6.1`, `numpy` `2.2.4`, `joblib` artifact persistence |
| **Frontend UI** | Next.js `16.4.6` (App Router), React `19.0.0`, Tailwind CSS `3.4.17`, MapLibre GL JS `6.19.0` |
| **Testing** | `pytest` `8.3.5`, FastAPI `TestClient` (SQLite isolated test DBs), Next.js production compiler |

---

## Architecture Overview

Full component diagrams, sequence flows, database ER schemas, and WebSocket authorization details are documented in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

```mermaid
flowchart LR
    UI["Next.js App Router UI<br/>(frontend/app)"] -->|HTTPS REST + JWT| API["FastAPI Backend<br/>(backend/app/main.py)"]
    UI -->|WSS /ws/live-map & /ws/notifications| WS["ConnectionManager<br/>(Role & Ownership Scoped)"]

    API --> AUTH["Security & RBAC<br/>(security.py, bootstrap.py)"]
    API --> DISP["Atomic Dispatch & FSM<br/>(services/dispatch.py)"]
    API --> ROUTE["Routing & Incident Reroute<br/>(services/routing.py, algorithms/routes.py)"]
    API --> GEO["Geospatial Clients<br/>(services/geospatial.py)"]
    API --> ETA["ML ETA Service<br/>(services/eta.py, ml/travel_time.py)"]

    DISP --> DB[("SQLAlchemy / Alembic<br/>SQLite or PostgreSQL+PostGIS")]
    ROUTE --> DB
    ETA --> ART[("eta_model.joblib")]
    GEO -.-> EXT["OSRM / ORS / TomTom / OSM"]
```

### Repository Structure

```text
Emergency-Rescue_System-main/
├── backend/
│   ├── app/
│   │   ├── algorithms/routes.py    # NetworkX Madurai demo graph, Dijkstra & Yen alternatives
│   │   ├── core/config.py          # Pydantic Settings & environment configuration
│   │   ├── ml/
│   │   │   ├── travel_time.py      # RandomForestRegressor pipeline, baseline & metrics
│   │   │   └── artifacts/
│   │   │       └── eta_model.joblib
│   │   ├── services/
│   │   │   ├── dispatch.py         # Atomic ambulance assignment & state machine transitions
│   │   │   ├── eta.py              # Leg-aware ML ETA computation & fallback wrapper
│   │   │   ├── geospatial.py       # OSRM/ORS/TomTom routing + Nominatim/Overpass clients
│   │   │   └── routing.py          # Active-journey incident rerouting (demo graph + GPS-safe)
│   │   ├── bootstrap.py            # Production secret validation & admin CLI bootstrap
│   │   ├── database.py             # SQLAlchemy engine, SQLite FK hook & session dependency
│   │   ├── demo.py                 # Idempotent demo seeder (non-production only)
│   │   ├── main.py                 # FastAPI endpoints, lifespan migrations, WebSocket manager
│   │   ├── models.py               # ORM models + partial unique dispatch indexes
│   │   ├── schemas.py              # Request/response validation & 72-byte password check
│   │   └── security.py             # JWT signing/verification, bcrypt, RBAC & WS auth
│   ├── migrations/versions/        # Alembic revisions (20261119_01, 20261224_02)
│   ├── tests/                      # API, dispatch, security/GPS, routing, geospatial & ML tests
│   ├── alembic.ini
│   ├── Dockerfile
│   └── requirements.txt
├── docs/
│   ├── ARCHITECTURE.md             # Detailed architecture & Mermaid sequence/ER diagrams
│   └── screenshots/                # Genuine screenshots captured from running UI
├── frontend/
│   ├── app/
│   │   ├── ambulances/page.jsx
│   │   ├── components/ERSMap.jsx   # MapLibre GL map component with live GPS/simulated markers
│   │   ├── emergencies/page.jsx
│   │   ├── incidents/page.jsx
│   │   ├── map/page.jsx
│   │   ├── overview/page.jsx
│   │   ├── routes/page.jsx
│   │   ├── globals.css
│   │   ├── layout.jsx
│   │   └── page.jsx                # Unified workspace shell, auth, dispatch & WebSocket client
│   ├── next.config.mjs
│   └── package.json
├── .env.example                    # Placeholder-only environment template
├── .gitignore
├── docker-compose.yml              # Optional PostgreSQL+PostGIS, backend & frontend stack
└── README.md
```

---

## System Workflow & Lifecycles

### 1. Dispatch & Assignment Flow
1. Dispatcher/Admin creates an emergency (`POST /api/v1/emergencies`) using either a demo graph node or OSM-geocoded coordinates.
2. Dispatcher selects an `Available` ambulance and calls `POST /api/v1/emergencies/{id}/assign`.
3. `assign_ambulance_atomic` opens an immediate transaction, verifies the emergency is `Pending` and the ambulance is `Available`, executes conditional `UPDATE` checks, computes an initial route (`Journey`), and persists an active assignment guarded by DB partial unique indexes (`CONFLICT 409` on race attempts).
4. A WebSocket broadcast notifies admins, operators, and specifically the assigned ambulance's authenticated `driver` (`ConnectionManager.broadcast`).

### 2. Synchronized Lifecycles

| Emergency State Machine | Allowed Next States | Linked Ambulance Status |
| :--- | :--- | :--- |
| `Pending` | `Cancelled` | *(unassigned)* |
| `Ambulance Assigned` | `Dispatched`, `En Route to Pickup`, `Cancelled` | `Assigned` |
| `Dispatched` | `En Route to Pickup`, `Patient Picked Up`, `Cancelled` | `En Route` |
| `En Route to Pickup` | `Patient Picked Up`, `Cancelled` | `En Route` |
| `Patient Picked Up` | `En Route to Hospital`, `Completed`, `Cancelled` | `Transporting Patient` |
| `En Route to Hospital` | `Completed`, `Cancelled` | `Transporting Patient` |
| `Completed` / `Cancelled` | *(terminal)* | `Available` *(released automatically)* |

### 3. Incident Reporting & GPS-Safe Rerouting
- Authorized personnel (`admin`, `operator`, `driver`) can report a road incident (`POST /api/v1/incidents`) and dispatchers (`admin`, `operator`) can verify/resolve it (`/verify`, `/resolve`).
- Demo-node journeys recalculate using Dijkstra while excluding verified blocked edges.
- GPS-tracked (`origin_node="gps"`) or custom coordinate (`destination_node="geographic"`) emergencies bypass the fixed demo graph and recalculate via `calculate_geographic_routes` using the ambulance's persisted coordinates, preventing graph `KeyError` crashes.

---

## ML ETA Prediction Methodology

The ETA module in [backend/app/ml/travel_time.py](backend/app/ml/travel_time.py) predicts ambulance travel duration in minutes without fabricating live city traffic feeds.

| Specification | Implementation Details |
| :--- | :--- |
| **Algorithm** | `scikit-learn` `RandomForestRegressor` (`n_estimators=60`, `max_depth=12`, `min_samples_leaf=4`, `random_state=2025`, `n_jobs=1`) |
| **Input Features (6)** | `distance_km`, `traffic_level` (`0.0–1.0`), `time_of_day` (`0–23`), `day_of_week` (`0–6`), `incident_count` (`0–5`), `road_factor` (`urban: 1.18`, `arterial: 1.0`, `highway: 0.82`) |
| **Dataset & Split** | `2,500` synthetic samples deterministically generated (`seed=2025`) with an **80/20 train/test split** (`2,000` training / `500` held-out test samples) |
| **Test Set Metrics** | **MAE:** `3.34 min` \| **RMSE:** `5.05 min` \| **R²:** `0.966` |
| **Baseline Comparison** | `FreeFlowSpeedBaseline` (`road_type` base speed without congestion/incident penalties): **MAE:** `12.03 min` \| **RMSE:** `17.38 min` |
| **Artifact Persistence** | Pre-trained and saved to `backend/app/ml/artifacts/eta_model.joblib`; API predictions load the persisted artifact rather than retraining per request |
| **Safe Fallback** | `fallback_predict` computes deterministic travel-time bounds if the model artifact is unavailable or `allow_train=False` |

> **Synthetic Dataset Disclaimer:** The training dataset (`synthetic_demo_data`) is **synthetically generated** and calibrated around Madurai demo corridor speeds (`25–50 km/h`). It does **not** use historical EMS dispatch logs or live municipal traffic telemetry. Both backend API responses (`training_data_note`) and frontend UI badges (`ML ETA · SYNTHETIC` vs `FALLBACK ESTIMATE`) surface this explicitly so predictions are never mistaken for real-world clinical dispatch guarantees.

---

## Setup & Execution (Windows)

### Prerequisites
- **Python 3.12+**
- **Node.js 20+** and **npm**
- *(Optional)* **Docker Desktop** if running the PostgreSQL + PostGIS stack via `docker-compose.yml`

### 1. Backend Setup (PowerShell)

```powershell
cd backend

# Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install Python dependencies
pip install -r requirements.txt

# Copy environment template into backend\.env (Pydantic Settings reads backend\.env)
Copy-Item ..\.env.example .\.env

# Run database migrations (upgrades local SQLite backend/ers.db to head)
.\.venv\Scripts\python.exe -m alembic upgrade head

# (Optional) Regenerate/verify persisted ML artifact and print test metrics
.\.venv\Scripts\python.exe -m app.ml.travel_time

# Start FastAPI server (auto-runs Alembic head check, dev demo seed & optional bootstrap admin)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

> **Optional Production Admin Bootstrap:** When running with `SEED_DEMO_DATA_ENABLED=false` or `ENVIRONMENT=production`, create your initial administrator cleanly with:
> ```powershell
> .\.venv\Scripts\python.exe -m app.bootstrap --email admin@your-domain.example --password "YourStrongPassword123!" --name "System Administrator"
> ```

### 2. Frontend Setup (PowerShell)

Open a second terminal from the repository root:

```powershell
cd frontend

# Install Node dependencies
npm install

# Run development server (defaults to http://localhost:3000 targeting http://localhost:8000)
npm run dev
```

To build and serve the production frontend bundle:

```powershell
# Optional: set backend URL if not running on http://localhost:8000
$env:NEXT_PUBLIC_API_URL = "http://127.0.0.1:8000"

npm run build
npm run start
```

### 3. Docker Compose (Optional PostgreSQL + PostGIS Stack)

The repository includes `docker-compose.yml` to orchestrate PostgreSQL 16 + PostGIS 3.4, FastAPI, and Next.js:

```powershell
docker compose up --build
```

---

## Environment Variables

Configure variables using `.env.example` (place `.env` inside `backend/` when running Uvicorn directly from `backend/`). Never commit `.env` or real secrets.

| Variable | Default / Placeholder | Description |
| :--- | :--- | :--- |
| `ENVIRONMENT` | `development` | Runtime mode: `development`, `test`, or `production` (disables demo seeding & enforces secret checks in `production`) |
| `SEED_DEMO_DATA_ENABLED` | `true` | Enables automatic seeding of demo Madurai nodes, vehicles, and demo users outside `production` |
| `BOOTSTRAP_ADMIN_EMAIL` | *(empty)* | Optional email used at startup/CLI to provision an initial `admin` if none exists |
| `BOOTSTRAP_ADMIN_PASSWORD` | *(empty)* | Password for `BOOTSTRAP_ADMIN_EMAIL` (must be >= 8 chars and <= 72 UTF-8 bytes) |
| `BOOTSTRAP_ADMIN_NAME` | `System Administrator` | Display name for the bootstrapped admin account |
| `DATABASE_URL` | `sqlite:///./ers.db` | SQLAlchemy connection string (SQLite for local dev or `postgresql+psycopg://...`) |
| `SECRET_KEY` | `replace-this-demo-key-before-deployment` | JWT signing key (must be replaced with >= 32 UTF-8 bytes when `ENVIRONMENT=production`) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Bearer & WebSocket JWT expiration window in minutes |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated allowed frontend origins |
| `ROUTING_PROVIDER` | `osrm` | Primary geographic routing engine (`osrm`, `ors`, or `tomtom`) |
| `OSRM_BASE_URL` | `https://router.project-osrm.org` | Base URL for OSRM routing HTTP requests |
| `ORS_API_KEY` | *(empty)* | Optional API key when `ROUTING_PROVIDER=ors` |
| `TOMTOM_API_KEY` | *(empty)* | Optional API key when `ROUTING_PROVIDER=tomtom` |
| `GEOSPATIAL_USER_AGENT` | `ERS-Emergency-Route-Intelligence/1.0` | HTTP `User-Agent` header sent to OpenStreetMap Nominatim / Overpass APIs |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | Geocoding endpoint for `/api/v1/places/search` |
| `OVERPASS_URL` | `https://overpass-api.de/api/interpreter` | Hospital POI search endpoint for `/api/v1/places/hospitals` |
| `ROUTE_IMPROVEMENT_THRESHOLD` | `0.1` | Minimum relative route improvement ratio (`0.0–1.0`) required before triggering automatic incident reroute |
| `ROUTE_RECALC_MIN_INTERVAL_SECONDS` | `60` | Cooldown window in seconds between automatic route recalculations |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | Frontend build/runtime URL pointing to the FastAPI backend *(set in shell or `frontend/.env.local`)* |

---

## Database Migrations

Schema changes are managed via Alembic under `backend/migrations/versions/`:

- `20261119_01` — Baseline schema plus coordinate columns for custom pickup/hospital locations (`emergencies`, `ambulances`, `hospitals`, `incidents`, `journeys`, `users`, `notifications`).
- `20261224_02` — Adds SQLite FK-safe `ambulances.driver_user_id` (`REFERENCES users(id) ON DELETE SET NULL`), unique partial assignment indexes (`ix_emergencies_active_ambulance_unique`, `ix_journeys_active_ambulance_unique`), unique driver index, and unambiguous driver backfill.

Useful Alembic commands (from `backend/`):

```powershell
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic heads
.\.venv\Scripts\python.exe -m alembic upgrade head
```

---

## Demo Accounts (Local Development Only)

When `ENVIRONMENT=development` and `SEED_DEMO_DATA_ENABLED=true`, `backend/app/demo.py` idempotently seeds three local demonstration users (pre-selectable on the login screen):

| Role | Email | Password | Intended Permissions |
| :--- | :--- | :--- | :--- |
| **Admin** | `admin@ers.local` | `DemoPass123!` | Full dispatch access, user creation (`/admin/users`), ambulance registration |
| **Operator (Dispatcher)** | `dispatch@ers.local` | `DemoPass123!` | Create/assign emergencies, transition dispatch status, verify/resolve incidents |
| **Driver** | `driver@ers.local` | `DemoPass123!` | Assigned to `ERS-101`; share GPS location, report incidents, view own vehicle events |

> **Security Reminder:** Never use demo credentials in a public deployment. Set `ENVIRONMENT=production`, `SEED_DEMO_DATA_ENABLED=false`, a strong random `SECRET_KEY`, and provision credentials via `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD`.

---

## API & WebSocket Reference

Interactive OpenAPI documentation is served automatically when the backend is running:
- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **ReDoc:** `http://127.0.0.1:8000/redoc`

### Key REST Endpoints (`/api/v1`)

| Group | Method & Path | Role Access | Purpose |
| :--- | :--- | :--- | :--- |
| **Health** | `GET /health` | Public | Backend health, active routing provider & configuration flags |
| **Auth** | `POST /api/v1/auth/register` | Public | Register user (always provisioned as `viewer`) |
| **Auth** | `POST /api/v1/auth/login` | Public | OAuth2 password login returning bearer JWT + user profile |
| **Auth** | `GET /api/v1/auth/me` | Authenticated | Current user profile |
| **Admin** | `POST /api/v1/admin/users` | `admin` | Provision `admin`, `operator`, `driver`, or `viewer` accounts |
| **Dashboard & Map** | `GET /api/v1/dashboard/overview`, `GET /api/v1/map` | `admin`, `operator`, `driver` | Role-scoped overview KPIs, active emergencies/ETA, fleet map state |
| **Fleet** | `GET /api/v1/ambulances`, `POST /api/v1/ambulances` | `admin`/`operator`/`driver` (`POST`: `admin`) | View ambulances (`driver` sees own vehicle) or create ambulance |
| **Dispatch** | `GET/POST /api/v1/emergencies`, `POST .../assign`, `PUT .../status` | `admin`, `operator` (`GET` allows `driver` for assigned) | Create emergency, atomic ambulance assign, state machine transition |
| **Routes** | `POST /api/v1/routes/optimize`, `POST /api/v1/routes/directions` | `admin`, `operator`, `driver` | Demo graph optimization or live geographic routing + ML ETA |
| **Places** | `POST /api/v1/places/search`, `GET /api/v1/places/hospitals` | `admin`, `operator`, `driver` | OSM Nominatim geocoding & Overpass nearby hospital search |
| **ML ETA** | `POST /api/v1/predictions/travel-time` | `admin`, `operator`, `driver` | Direct travel-time prediction (`ml_model` vs `fallback`) |
| **Incidents** | `GET/POST /api/v1/incidents`, `PUT .../verify`, `PUT .../resolve` | `POST`: `admin`/`operator`/`driver`; verify/resolve: `admin`/`operator` | Report, verify & trigger reroute, or resolve road incidents |
| **Tracking** | `POST /api/v1/tracking/location` | `admin`, `operator`, `driver` | Persist GPS/manual vehicle coordinates (drivers restricted to own vehicle) |

### WebSocket Endpoints
- `WS /ws/live-map?token=<JWT>` — Requires valid non-viewer JWT (`admin`, `operator`, `driver`); broadcasts `location_update`, `emergency_assigned`, `emergency_status_updated`, and `reroute_update` scoped so `driver` clients receive updates only for their bound `driver_user_id` ambulance.
- `WS /ws/notifications?token=<JWT>` — Real-time role-scoped dispatch and incident notifications.

---

## Testing & Verification

### Backend Tests & Compilation (PowerShell, from `backend/`)

```powershell
# Run full automated test suite (security, GPS reroute, atomic dispatch, migrations, routing, ML ETA)
.\.venv\Scripts\python.exe -m pytest -v

# Verify Python bytecode compilation across app, tests, and migrations
.\.venv\Scripts\python.exe -m compileall -q app tests migrations
```

Test suites located in `backend/tests/`:
- `test_phase_a_security_gps.py` — Registration privilege escalation prevention, admin provisioning, WebSocket RBAC/isolation, bcrypt 72-byte UTF-8 boundary, GPS/geographic rerouting stability.
- `test_phase_b_dispatch.py` — Atomic concurrent ambulance assignment, emergency & ambulance state machines, driver ownership (`driver_user_id`), route reliability scoring, SQLite FK-safe upgrade/downgrade migration tests.
- `test_phase_d_ml_eta.py` — Synthetic dataset generation & train/test leakage checks, Random Forest vs baseline MAE/RMSE benchmarks, persisted artifact loading, fallback predictions, API & dispatch integration.
- `test_api.py`, `test_geospatial.py`, `test_routes.py` — Core CRUD, geocoding/routing provider fallbacks, and Dijkstra/Yen graph behavior.

### Frontend Build Check (PowerShell, from `frontend/`)

```powershell
npm run build
```

---

## Current Limitations & Future Roadmap

| Area | Current Limitation | Planned Enhancement |
| :--- | :--- | :--- |
| **ML Training Data** | Trained on deterministic synthetic corridor data (`synthetic_demo_data`), not real ambulance telemetry | Retrain pipeline on anonymized historical EMS dispatch logs and live traffic APIs |
| **Fleet Simulation** | Seeded ambulances use `SIMULATED` coordinates until a browser with granted Geolocation posts updates | Integrate dedicated mobile/IoT OBD-GPS device ingestion with heartbeat staleness alerts |
| **Hospital Capacity** | Overpass/demo hospitals store static names and locations without live ICU/ED bed occupancy feeds | Integrate HL7/FHIR hospital capacity feeds for automated hospital selection |
| **WebSocket Scaling** | `ConnectionManager` maintains connections in process memory (single backend instance) | Introduce Redis Pub/Sub adapter for horizontally scaled multi-worker deployments |
| **External Rate Limits** | Public OSRM and Nominatim instances enforce usage/rate policies suitable only for demos | Deploy self-hosted OSRM/Nominatim containers or provisioned commercial routing keys |
| **Automated UI Tests** | Frontend relies on Next.js build checks + backend integration suite; no Playwright E2E suite yet | Add headless Playwright dispatch & login regression tests |
