# ERS — Emergency Route Intelligence System

ERS is a local emergency-dispatch platform with a FastAPI API, SQLAlchemy persistence (SQLite locally; PostgreSQL in Compose), a Next.js/MapLibre dashboard, WebSocket events, and NetworkX routing for the seeded demo network. Geographic integrations add OpenStreetMap place search and hospital discovery, provider road directions, route geometry, and browser-device GPS. Demo dispatch records and graph routes remain visibly distinguished from provider data.

## Run locally

### Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item ..\.env.example .env
python -m uvicorn app.main:app --reload
```

The API is at `http://localhost:8000`, interactive docs at `/docs`, and its default SQLite database is `backend/ers.db`. Startup runs Alembic migrations and seeds demo records only when the database is empty. `python -m uvicorn` avoids Windows environments that block the `uvicorn.exe` launcher.

### Frontend

In another terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000`. The dashboard routes are `/overview`, `/map`, `/emergencies`, `/ambulances`, `/incidents`, and `/routes`; `/` also opens the complete dashboard. Sign in once and the session is retained for the browser tab while navigating between these pages. The demo login is prefilled in the UI:

| Role | Email | Password |
|---|---|---|
| Administrator | `admin@ers.local` | `DemoPass123!` |
| Dispatcher | `dispatch@ers.local` | `DemoPass123!` |
| Driver | `driver@ers.local` | `DemoPass123!` |

Set `NEXT_PUBLIC_API_URL` to override the backend URL. Set `DATABASE_URL`, `SECRET_KEY`, `CORS_ORIGINS`, and provider settings in the backend environment; do not use demo secrets in a deployed environment.

### Docker Compose

```powershell
docker compose up --build
```

Compose starts the frontend, API, and PostGIS database. Local Python development uses SQLite to avoid requiring Docker. Copy `.env.example` to `.env` before Compose to configure provider keys; blank ORS/TomTom keys are supported, and OSRM remains the default.

## Real-world map and routing providers

The map uses MapLibre GL with OpenStreetMap raster tiles and attribution. Place search calls Nominatim only after a user submits a search (not autocomplete); nearby hospitals come from a radius-limited Overpass query and are cached in the database with OSM source IDs. The default center and demo network are in Madurai, Tamil Nadu.

`ROUTING_PROVIDER` selects `osrm` (default), `ors`, or `tomtom`. The real directions endpoint is `POST /api/v1/routes/directions`; the dispatcher UI exposes explicit place search and route calculation. OSRM uses OSM road data and estimated travel time, not live traffic. ORS requires `ORS_API_KEY` and also does not provide live traffic. TomTom requires `TOMTOM_API_KEY` and returns provider traffic delay estimates. If ORS or TomTom is selected but unavailable, the service falls back to OSRM and includes the fallback in the response’s `data_source` metadata. Keys remain backend-only.

The public OSRM endpoint and OSM tile servers are shared community services, suitable for local development and low-volume evaluation, not a production emergency service or SLA. Configure `OSRM_BASE_URL` to a self-hosted OSRM instance for production workloads. Nominatim requests are cached, serialized to at most one per second per backend process, and use an identifying `GEOSPATIAL_USER_AGENT`. Search is an explicit user action, not autocomplete. Follow the [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/); do not use autocomplete or submit patient-identifying information. For production traffic, use a contracted/self-hosted geocoder and tile service. OSM-derived data requires attribution and is under ODbL.

TomTom traffic delay is included when TomTom routing is configured. Incident reports are currently operator/driver submitted and labeled by source; this integration does not automatically ingest an external incident-feed API. Verify provider-specific feed coverage, terms, and credentials before enabling that in a deployment.

`POST /api/v1/routes/optimize` continues to run the local NetworkX demo graph using Dijkstra-based alternatives and A*. `POST /api/v1/routes/directions` computes provider-backed routes from WGS84 latitude/longitude coordinates, filters alternatives that intersect verified geolocated closures, and records provider and route geometry in journey history when an emergency ID is supplied. Geolocated verified incidents add a route penalty; closure avoidance is bounded by the provider's alternative-route results and a 120 m proximity check, and is not guaranteed to match a road segment. Verify routes with dispatch before use. Provider APIs, open data, and model estimates are not certified emergency navigation.

Driver accounts can explicitly start device GPS sharing from the dashboard. The browser requires location permission and a secure context (localhost or HTTPS); location updates are labeled `gps`, stored with their source, and broadcast live. Simulated points stay labeled as demo data.

## API highlights

- `POST /api/v1/auth/login` — OAuth2 form fields `username` (email) and `password`; returns a bearer token.
- `GET /api/v1/auth/me`, `GET /api/v1/dashboard/overview`, `GET /api/v1/map`
- `GET|POST /api/v1/emergencies`, `POST /api/v1/emergencies/{id}/assign`
- `GET|POST /api/v1/incidents`, `PUT /api/v1/incidents/{id}/verify|resolve`
- `POST /api/v1/routes/optimize`, `POST /api/v1/routes/directions`
- `POST /api/v1/places/search`, `GET /api/v1/places/hospitals?latitude=...&longitude=...`
- `POST /api/v1/tracking/location`
- `WS /ws/live-map?token=<access-token>` and `WS /ws/notifications?token=<access-token>`

New users may register with `POST /api/v1/auth/register`; public registration creates operator accounts only. Administrators and drivers are provisioned through the seeded demo accounts. Drivers can see only their own vehicle and assigned requests and can only submit their own location updates. This demo currently uses role checks for emergency creation/assignment and incident verification/resolution; production deployments need a full permission review, migrations, audit policies, rate limiting, patient-data controls, and role-scoped WebSocket subscriptions.

## Verify

```powershell
cd backend
pytest
```
