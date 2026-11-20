"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import ERSMap from "./components/ERSMap";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const demoAccounts = {
  admin: { username: "admin@ers.local", password: "DemoPass123!" },
  operator: { username: "dispatch@ers.local", password: "DemoPass123!" },
  driver: { username: "driver@ers.local", password: "DemoPass123!" },
};

export default function Home({ page = "overview" }) {
  const [token, setToken] = useState("");
  const [user, setUser] = useState(null);
  const [authReady, setAuthReady] = useState(false);
  const [overview, setOverview] = useState(null);
  const [mapData, setMapData] = useState(null);
  const [requests, setRequests] = useState([]);
  const [routes, setRoutes] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [demoRole, setDemoRole] = useState("operator");
  const [placeQueries, setPlaceQueries] = useState({ start: "Madurai, Tamil Nadu", destination: "Government Rajaji Hospital, Madurai, Tamil Nadu" });
  const [placeResults, setPlaceResults] = useState({ start: [], destination: [] });
  const [selectedPlaces, setSelectedPlaces] = useState({ start: null, destination: null });
  const [nearbyHospitals, setNearbyHospitals] = useState([]);
  const [sharingGps, setSharingGps] = useState(false);
  const [gpsStatus, setGpsStatus] = useState("");
  const [routeEmergencyId, setRouteEmergencyId] = useState("");
  const [incidentLocation, setIncidentLocation] = useState(null);
  const [form, setForm] = useState({ start_node: "central", destination_node: "hospital", priority: "Critical" });
  const [emergency, setEmergency] = useState({ category: "Medical", priority: "High", pickup_node: "market", destination_node: "hospital" });
  const [incidentForm, setIncidentForm] = useState({ incident_type: "Closure", edge_id: "lake-hospital", severity: 3, description: "" });
  const showAllPages = page === "overview";
  const pageTitles = {
    overview: "Good response starts with good information.",
    map: "Live emergency map",
    emergencies: "Emergency requests",
    ambulances: "Ambulance fleet",
    incidents: "Road incidents",
    routes: "Route intelligence",
  };

  useEffect(() => {
    const savedToken = sessionStorage.getItem("ers-token");
    const savedUser = sessionStorage.getItem("ers-user");
    if (savedToken && savedUser) {
      setToken(savedToken);
      setUser(JSON.parse(savedUser));
    }
    setAuthReady(true);
  }, []);

  async function api(path, options = {}) {
    const response = await fetch(`${API}/api/v1${path}`, {
      ...options,
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...options.headers },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Request failed");
    return data;
  }

  async function login(event) {
    event?.preventDefault();
    setBusy(true);
    setError("");
    try {
      const body = new URLSearchParams(demoAccounts[demoRole]);
      const response = await fetch(`${API}/api/v1/auth/login`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Login failed");
      sessionStorage.setItem("ers-token", data.access_token);
      sessionStorage.setItem("ers-user", JSON.stringify(data.user));
      setToken(data.access_token);
      setUser(data.user);
    } catch (e) {
      setError(`${e.message}. Start the backend and use the demo account.`);
    } finally { setBusy(false); }
  }

  async function loadDashboard() {
    try {
      const [stats, map, emergencies] = await Promise.all([api("/dashboard/overview"), api("/map"), api("/emergencies")]);
      setOverview(stats); setMapData(map); setRequests(emergencies);
    } catch (e) { setError(e.message); }
  }

  useEffect(() => { if (token) loadDashboard(); }, [token]);
  useEffect(() => {
    if (!token) return;
    const socketUrl = `${API.replace(/^http/, "ws")}/ws/live-map?token=${encodeURIComponent(token)}`;
    const socket = new WebSocket(socketUrl);
    socket.onmessage = message => {
      const event = JSON.parse(message.data);
      if (event.type === "route.changed") {
        setRoutes({ recommended: event.recommended, alternatives: [], journey_id: event.journey_id, data_label: "DEMO DATA" });
      }
      loadDashboard();
    };
    return () => socket.close();
  }, [token]);

  useEffect(() => {
    if (!sharingGps || user?.role !== "driver") return undefined;
    if (!navigator.geolocation) {
      setError("This browser does not support device GPS.");
      setSharingGps(false);
      return undefined;
    }
    let lastSent = 0;
    const watchId = navigator.geolocation.watchPosition(async position => {
      if (Date.now() - lastSent < 5000) return;
      lastSent = Date.now();
      try {
        await api("/tracking/location", {
          method: "POST",
          body: JSON.stringify({
            source: "gps",
            latitude: position.coords.latitude,
            longitude: position.coords.longitude,
          }),
        });
        setGpsStatus(`GPS shared · ±${Math.round(position.coords.accuracy)}m`);
      } catch (e) {
        setError(e.message);
        setSharingGps(false);
      }
    }, e => {
      setError(`Device GPS unavailable: ${e.message}`);
      setSharingGps(false);
    }, { enableHighAccuracy: true, maximumAge: 5000, timeout: 15000 });
    return () => navigator.geolocation.clearWatch(watchId);
  }, [sharingGps, user?.role, token]);

  async function calculateRoute(event) {
    event.preventDefault();
    setError(""); setRoutes(null);
    try { setRoutes(await api("/routes/optimize", { method: "POST", body: JSON.stringify(form) })); }
    catch (e) { setError(e.message); }
  }

  async function searchPlace(kind) {
    setError("");
    try {
      const data = await api("/places/search", {
        method: "POST",
        body: JSON.stringify({ query: placeQueries[kind] }),
      });
      setPlaceResults(previous => ({ ...previous, [kind]: data.results }));
      setSelectedPlaces(previous => ({ ...previous, [kind]: data.results[0] || null }));
    } catch (e) { setError(e.message); }
  }

  async function searchNearbyHospitals() {
    setError("");
    const center = selectedPlaces.start || { latitude: 9.9252, longitude: 78.1198 };
    try {
      const query = new URLSearchParams({
        latitude: center.latitude,
        longitude: center.longitude,
        radius_km: "15",
      });
      const data = await api(`/places/hospitals?${query}`);
      setNearbyHospitals(data.hospitals);
      await loadDashboard();
    } catch (e) { setError(e.message); }
  }

  function useAmbulanceGpsAsOrigin() {
    const ambulance = mapData?.ambulances.find(item => item.location_source === "gps" && item.latitude != null && item.longitude != null);
    if (!ambulance) {
      setError("Share device GPS first; no live ambulance location is available.");
      return;
    }
    setSelectedPlaces(previous => ({
      ...previous,
      start: {
        source_id: `gps:${ambulance.id}`,
        label: `${ambulance.vehicle_number} · current device GPS`,
        latitude: ambulance.latitude,
        longitude: ambulance.longitude,
      },
    }));
  }

  async function calculateGeographicRoute(event) {
    event.preventDefault();
    if (!selectedPlaces.start || !selectedPlaces.destination) {
      setError("Search for and select both route locations first.");
      return;
    }
    setError(""); setRoutes(null);
    try {
      const data = await api("/routes/directions", {
        method: "POST",
        body: JSON.stringify({
          start_latitude: selectedPlaces.start.latitude,
          start_longitude: selectedPlaces.start.longitude,
          destination_latitude: selectedPlaces.destination.latitude,
          destination_longitude: selectedPlaces.destination.longitude,
          priority: form.priority,
          ...(routeEmergencyId ? { emergency_id: Number(routeEmergencyId) } : {}),
        }),
      });
      setRoutes(data);
    } catch (e) { setError(e.message); }
  }

  function locateIncident() {
    if (!navigator.geolocation) {
      setError("This browser does not support device GPS.");
      return;
    }
    navigator.geolocation.getCurrentPosition(position => {
      setIncidentLocation({
        latitude: position.coords.latitude,
        longitude: position.coords.longitude,
      });
    }, e => setError(`Could not read device location: ${e.message}`), {
      enableHighAccuracy: true,
      maximumAge: 10000,
      timeout: 15000,
    });
  }

  async function createEmergency(event) {
    event.preventDefault();
    setError("");
    try {
      await api("/emergencies", { method: "POST", body: JSON.stringify(emergency) });
      await loadDashboard();
    } catch (e) { setError(e.message); }
  }

  async function reportIncident(event) {
    event.preventDefault();
    setError("");
    try {
      await api("/incidents", {
        method: "POST",
        body: JSON.stringify({
          ...incidentForm,
          ...(incidentLocation ? { edge_id: null, ...incidentLocation } : {}),
          severity: Number(incidentForm.severity),
        }),
      });
      setIncidentLocation(null);
      await loadDashboard();
    } catch (e) { setError(e.message); }
  }

  async function updateIncident(incident, action) {
    setError("");
    try {
      await api(`/incidents/${incident.id}/${action}`, { method: "PUT" });
      await loadDashboard();
    } catch (e) { setError(e.message); }
  }

  if (!authReady) return <main className="login-shell"><p className="muted">Loading emergency operations…</p></main>;

  if (!token) return (
    <main className="login-shell">
      <section className="login-card">
        <div className="brand-mark">ERS</div>
        <p className="eyebrow">EMERGENCY ROUTE INTELLIGENCE</p>
        <h1>Emergency operations,<br />with a clearer route.</h1>
        <p className="muted">Sign in to the local demonstration command center.</p>
        <form onSubmit={login}>
          <label>Demo role<select value={demoRole} onChange={e => setDemoRole(e.target.value)}>{Object.keys(demoAccounts).map(role => <option key={role} value={role}>{role}</option>)}</select></label>
          <label>Demo account<input value={demoAccounts[demoRole].username} readOnly /></label>
          <label>Password<input value={demoAccounts[demoRole].password} type="password" readOnly /></label>
          <button disabled={busy}>{busy ? "Connecting…" : "Open dispatch dashboard"}</button>
        </form>
        {error && <p className="error">{error}</p>}
        <span className="demo-label">DEMO DATA · No live traffic provider connected</span>
      </section>
    </main>
  );

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark small">ERS</span><strong>Response Ops</strong></div>
        <p className="section-label">OPERATIONS</p>
        <Link className={`nav-item ${page === "overview" ? "active" : ""}`} href="/overview">Overview</Link>
        <Link className={`nav-item ${page === "map" ? "active" : ""}`} href="/map">Live emergency map</Link>
        <Link className={`nav-item ${page === "emergencies" ? "active" : ""}`} href="/emergencies">Emergency requests</Link>
        <Link className={`nav-item ${page === "ambulances" ? "active" : ""}`} href="/ambulances">Ambulances</Link>
        <Link className={`nav-item ${page === "incidents" ? "active" : ""}`} href="/incidents">Road incidents</Link>
        <Link className={`nav-item ${page === "routes" ? "active" : ""}`} href="/routes">Route intelligence</Link>
        <div className="sidebar-bottom"><span className="status-dot" /> Demo environment online</div>
      </aside>
      <section className="main-content">
        <header className="topbar" id="overview">
          <div><p className="eyebrow">COMMAND CENTER / {page.toUpperCase()}</p><h1>{pageTitles[page] || pageTitles.overview}</h1></div>
          <div className="user-chip">
            {user?.role === "driver" && <button className="gps-toggle" onClick={() => setSharingGps(!sharingGps)}>{sharingGps ? "Stop GPS" : "Share device GPS"}</button>}
            <span className="avatar">{user?.name?.slice(0, 1) || "D"}</span><div><b>{user?.name}</b><small>{user?.role}{gpsStatus ? ` · ${gpsStatus}` : ""}</small></div><button className="text-button" onClick={() => { setSharingGps(false); sessionStorage.removeItem("ers-token"); sessionStorage.removeItem("ers-user"); setToken(""); setUser(null); }}>Log out</button>
          </div>
        </header>
        <div className="demo-banner"><b>DATA SOURCES</b><span>Map tiles and place search use OpenStreetMap. Route results identify their provider; dispatch records stay demo data unless device GPS is shared.</span></div>
        {error && <div className="error-banner">{error}<button onClick={() => setError("")}>Dismiss</button></div>}
        {showAllPages && <div className="metrics">
          <Metric label="Active emergencies" value={overview?.active_emergencies} tone="red" />
          <Metric label="Available ambulances" value={overview?.available_ambulances} tone="green" />
          <Metric label="Responding" value={overview?.responding_ambulances} tone="blue" />
          <Metric label="Active road incidents" value={overview?.active_incidents} tone="orange" />
        </div>}
        <div className={`dashboard-grid ${page !== "overview" ? "single-page-grid" : ""}`}>
          {(showAllPages || page === "map") && <section className="panel map-panel" id="map">
            <div className="panel-heading"><div><p className="eyebrow">LIVE SITUATION</p><h2>Madurai response map</h2></div><span className="live-tag"><i /> OPENSTREETMAP</span></div>
            <ERSMap mapData={mapData} route={routes} />
            <div className="map-legend"><span><i className="legend-ambulance" /> Ambulance / GPS</span><span><i className="legend-hospital" /> Hospital</span><span><i className="legend-incident" /> Incident</span><span>© OpenStreetMap contributors</span></div>
          </section>}
          {(showAllPages || page === "routes") && <section className="panel route-panel" id="routes">
            <div className="panel-heading"><div><p className="eyebrow">ROUTE INTELLIGENCE</p><h2>Compare routes</h2></div><span className="icon-badge">↗</span></div>
            <form className="route-form" onSubmit={calculateRoute}>
              <label>From<select value={form.start_node} onChange={e => setForm({ ...form, start_node: e.target.value })}>{mapData?.nodes.map(n => <option key={n.id} value={n.id}>{n.label}</option>)}</select></label>
              <label>Destination<select value={form.destination_node} onChange={e => setForm({ ...form, destination_node: e.target.value })}>{mapData?.nodes.map(n => <option key={n.id} value={n.id}>{n.label}</option>)}</select></label>
              <label>Emergency priority<select value={form.priority} onChange={e => setForm({ ...form, priority: e.target.value })}>{["Critical", "High", "Medium", "Low"].map(x => <option key={x}>{x}</option>)}</select></label>
              <button>Find best route</button>
            </form>
            {routes ? <div className="route-results">
              <div className="recommended">RECOMMENDED · {routes.recommended.name}</div>
              {[routes.recommended, ...routes.alternatives].map((r, i) => <div className="route-row" key={`${r.name}-${i}`}><div><b>{i === 0 ? "Best option" : r.name}</b><small>{r.labels?.join("  →  ") || `${selectedPlaces.start?.label || "Origin"} → ${selectedPlaces.destination?.label || "Destination"}`}</small></div><div className="route-stats"><b>{r.duration_minutes} min</b><small>{r.distance_km} km · {r.reliability == null ? routes.data_source?.routing?.name || "Demo route" : `${Math.round(r.reliability * 100)}% reliability`}</small></div></div>)}
            </div> : <p className="empty-note">Calculate a route to compare travel time, congestion, and road reliability.</p>}
            {routes?.data_source && <div className="provider-attribution">
              <b>{routes.data_source.routing.name} · {routes.data_source.routing.road_network}</b>
              <span>{routes.data_source.traffic || "Traffic estimates are not live for this provider."}</span>
              <small>{routes.data_source.attribution} · {routes.data_source.retrieved_at}</small>
              {routes.data_source.fallback && <small>Primary provider unavailable; OSRM fallback used.</small>}
            </div>}
            <div className="geo-route-divider">REAL ROAD ROUTING · MADURAI &amp; TAMIL NADU</div>
            <form className="geo-search-form" onSubmit={calculateGeographicRoute}>
              {["start", "destination"].map(kind => <div className="place-search" key={kind}>
                <label>{kind === "start" ? "Origin" : "Destination"}
                  <input value={placeQueries[kind]} onChange={e => setPlaceQueries({ ...placeQueries, [kind]: e.target.value })} placeholder="Search a place in India" />
                </label>
                <button type="button" className="search-place-button" onClick={() => searchPlace(kind)}>Search OpenStreetMap</button>
                {!!placeResults[kind].length && <select aria-label={`Select ${kind}`} value={selectedPlaces[kind]?.source_id || ""} onChange={e => setSelectedPlaces({ ...selectedPlaces, [kind]: placeResults[kind].find(place => place.source_id === e.target.value) })}>
                  {placeResults[kind].map(place => <option key={place.source_id} value={place.source_id}>{place.label}</option>)}
                </select>}
              </div>)}
              {user?.role === "driver" && <button type="button" className="search-place-button" onClick={useAmbulanceGpsAsOrigin}>Use my latest device GPS as origin</button>}
              <div className="hospital-search-row">
                <button type="button" className="search-place-button" onClick={searchNearbyHospitals}>Find nearby OSM hospitals</button>
                {nearbyHospitals.length > 0 && <select aria-label="Nearby hospitals" defaultValue="" onChange={e => {
                  const hospital = nearbyHospitals.find(item => item.source_id === e.target.value);
                  if (hospital) setSelectedPlaces({ ...selectedPlaces, destination: { ...hospital, label: hospital.name } });
                }}>
                  <option value="" disabled>Choose an OSM hospital</option>
                  {nearbyHospitals.map(hospital => <option key={hospital.source_id} value={hospital.source_id}>{hospital.name}{hospital.address ? ` · ${hospital.address}` : ""}</option>)}
                </select>}
              </div>
              <label className="route-emergency-select">Associate with emergency (optional)
                <select value={routeEmergencyId} onChange={e => setRouteEmergencyId(e.target.value)}>
                  <option value="">No emergency history</option>
                  {requests.filter(item => !["Completed", "Cancelled"].includes(item.status)).map(item => <option key={item.id} value={item.id}>{item.reference} · {item.category}</option>)}
                </select>
              </label>
              <button className="real-route-button">Calculate provider route</button>
            </form>
          </section>}
        </div>
        <div className={`dashboard-grid lower-grid ${page !== "overview" ? "single-page-grid" : ""}`}>
          {(showAllPages || page === "emergencies") && <section className="panel" id="requests">
            <div className="panel-heading"><div><p className="eyebrow">DISPATCH</p><h2>Recent emergencies</h2></div><span className="count-pill">{requests.length} total</span></div>
            <div className="emergency-list">{requests.slice(0, 5).map(row => <div className="emergency-row" key={row.id}><div className={`priority-mark ${row.priority.toLowerCase()}`} /><div className="emergency-main"><b>{row.reference} · {row.category}</b><small>{row.pickup_node} → {row.destination_node}</small></div><span className="status-pill">{row.status}</span></div>)}</div>
            {user?.role !== "driver" && <form className="inline-create" onSubmit={createEmergency}>
              <select aria-label="Emergency category" value={emergency.category} onChange={e => setEmergency({ ...emergency, category: e.target.value })}>{["Medical", "Cardiac", "Road injury", "Other"].map(x => <option key={x}>{x}</option>)}</select>
              <select aria-label="Priority" value={emergency.priority} onChange={e => setEmergency({ ...emergency, priority: e.target.value })}>{["Critical", "High", "Medium", "Low"].map(x => <option key={x}>{x}</option>)}</select>
              <button>Create request</button>
            </form>}
          </section>}
          {(showAllPages || page === "ambulances") && <section className="panel" id="ambulances">
            <div className="panel-heading"><div><p className="eyebrow">FLEET STATUS</p><h2>Ambulance availability</h2></div><span className="count-pill">{mapData?.ambulances.length || 0} vehicles</span></div>
            <div className="fleet-list">{mapData?.ambulances.map(vehicle => <div className="fleet-row" key={vehicle.id}><div className="vehicle-icon">✚</div><div className="emergency-main"><b>{vehicle.vehicle_number}</b><small>{vehicle.driver_name} · {mapData.nodes.find(n => n.id === vehicle.node_id)?.label}</small></div><span className={`fleet-status ${vehicle.status === "Available" ? "available" : "busy"}`}>{vehicle.status}</span></div>)}</div>
            <div className="feed-note">Updates refresh as new dispatch events arrive over WebSocket.</div>
          </section>}
          {(showAllPages || page === "incidents") && <section className="panel" id="incidents">
            <div className="panel-heading"><div><p className="eyebrow">ROAD CONDITIONS</p><h2>Incident reports</h2></div><span className="count-pill">{mapData?.incidents.filter(x => x.status !== "Resolved").length || 0} open</span></div>
            <div className="incident-list">{mapData?.incidents.filter(x => x.status !== "Resolved").map(incident => <div className="incident-row" key={incident.id}>
              <div className={`incident-type-mark ${incident.status === "Reported" ? "unverified" : ""}`}>!</div>
              <div className="emergency-main"><b>{incident.incident_type} · {incident.edge_id}</b><small>{incident.description || "No description"} · {incident.status}</small></div>
              {incident.status === "Reported" && user?.role !== "driver" && <button className="small-action" onClick={() => updateIncident(incident, "verify")}>Verify</button>}
              {["Verified", "Active"].includes(incident.status) && user?.role !== "driver" && <button className="small-action resolve" onClick={() => updateIncident(incident, "resolve")}>Resolve</button>}
            </div>)}</div>
            <form className="incident-form" onSubmit={reportIncident}>
              <select aria-label="Incident type" value={incidentForm.incident_type} onChange={e => setIncidentForm({ ...incidentForm, incident_type: e.target.value })}>{["Closure", "Accident", "Traffic", "Construction", "Flooding", "Obstruction"].map(x => <option key={x}>{x}</option>)}</select>
              <select aria-label="Affected road" value={incidentForm.edge_id} onChange={e => setIncidentForm({ ...incidentForm, edge_id: e.target.value })}>{mapData?.roads.map(road => <option key={road.id} value={road.id}>{mapData.nodes.find(node => node.id === road.from)?.label} — {mapData.nodes.find(node => node.id === road.to)?.label}</option>)}</select>
              <input aria-label="Incident description" placeholder="Brief description (optional)" maxLength={1000} value={incidentForm.description} onChange={e => setIncidentForm({ ...incidentForm, description: e.target.value })} />
              <button type="button" className="search-place-button" onClick={locateIncident}>Use my device location</button>
              {incidentLocation && <small className="gps-location-note">Location attached from this device GPS.</small>}
              <button>Report road incident</button>
            </form>
            <div className="feed-note">Verified road closures immediately trigger route reevaluation for active journeys.</div>
          </section>}
        </div>
        <footer>ERS • Emergency Route Intelligence System <span>Average response time: {overview?.average_response_minutes ?? "Collecting data"}</span></footer>
      </section>
    </main>
  );
}

function Metric({ label, value, tone }) {
  return <article className="metric-card"><span className={`metric-icon ${tone}`}>✦</span><div><small>{label}</small><strong>{value ?? "—"}</strong></div><span className="metric-caption">Live demo</span></article>;
}

