"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import ERSMap from "./components/ERSMap";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const demoAccounts = {
  admin: { username: "admin@ers.local", password: "DemoPass123!" },
  operator: { username: "dispatch@ers.local", password: "DemoPass123!" },
  driver: { username: "driver@ers.local", password: "DemoPass123!" },
};

const EMERGENCY_TRANSITIONS = {
  Pending: ["Cancelled"],
  "Ambulance Assigned": ["Dispatched", "En Route to Pickup", "Cancelled"],
  Dispatched: ["En Route to Pickup", "Patient Picked Up", "Cancelled"],
  "En Route to Pickup": ["Patient Picked Up", "Cancelled"],
  "Patient Picked Up": ["En Route to Hospital", "Completed", "Cancelled"],
  "En Route to Hospital": ["Completed", "Cancelled"],
  Completed: [],
  Cancelled: [],
};

const emptyGeoEndpoint = defaultQuery => ({
  query: defaultQuery,
  label: "",
  latitude: "",
  longitude: "",
  results: [],
});

export default function Home({ page = "overview" }) {
  const [token, setToken] = useState("");
  const [user, setUser] = useState(null);
  const [authReady, setAuthReady] = useState(false);
  const [overview, setOverview] = useState(null);
  const [mapData, setMapData] = useState(null);
  const [requests, setRequests] = useState([]);
  const [loadingDashboard, setLoadingDashboard] = useState(false);
  const [routes, setRoutes] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [busyAction, setBusyAction] = useState("");
  const [demoRole, setDemoRole] = useState("operator");
  const [wsConnected, setWsConnected] = useState(false);

  const [placeQueries, setPlaceQueries] = useState({
    start: "Madurai, Tamil Nadu",
    destination: "Government Rajaji Hospital, Madurai, Tamil Nadu",
  });
  const [placeResults, setPlaceResults] = useState({ start: [], destination: [] });
  const [selectedPlaces, setSelectedPlaces] = useState({ start: null, destination: null });
  const [nearbyHospitals, setNearbyHospitals] = useState([]);
  const [sharingGps, setSharingGps] = useState(false);
  const [gpsState, setGpsState] = useState("idle"); // idle | acquiring | active | unavailable
  const [gpsStatus, setGpsStatus] = useState("");
  const [routeEmergencyId, setRouteEmergencyId] = useState("");
  const [incidentLocation, setIncidentLocation] = useState(null);
  const [form, setForm] = useState({ start_node: "central", destination_node: "hospital", priority: "Critical" });
  const [incidentForm, setIncidentForm] = useState({ incident_type: "Closure", edge_id: "lake-hospital", severity: 3, description: "" });

  // Emergency creation state (supports demo nodes and custom OSM/coordinate locations)
  const [emergencyLocationMode, setEmergencyLocationMode] = useState("demo");
  const [emergency, setEmergency] = useState({
    category: "Medical",
    priority: "High",
    pickup_node: "market",
    destination_node: "hospital",
  });
  const [pickupGeo, setPickupGeo] = useState(() => emptyGeoEndpoint("Madurai Junction, Tamil Nadu"));
  const [destGeo, setDestGeo] = useState(() => emptyGeoEndpoint("Government Rajaji Hospital, Madurai"));
  const [assignSelections, setAssignSelections] = useState({});
  const [assignEtaPreviews, setAssignEtaPreviews] = useState({});

  const tokenRef = useRef(token);
  tokenRef.current = token;

  const showAllPages = page === "overview";
  const isDispatcher = user?.role === "admin" || user?.role === "operator";
  const isDriver = user?.role === "driver";
  const isViewer = Boolean(user && !isDispatcher && !isDriver);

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
    const authToken = tokenRef.current;
    const response = await fetch(`${API}/api/v1${path}`, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
        ...options.headers,
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Request failed");
    return data;
  }

  async function login(event) {
    event?.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const body = new URLSearchParams(demoAccounts[demoRole]);
      const response = await fetch(`${API}/api/v1/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Login failed");
      sessionStorage.setItem("ers-token", data.access_token);
      sessionStorage.setItem("ers-user", JSON.stringify(data.user));
      setToken(data.access_token);
      setUser(data.user);
    } catch (e) {
      setError(`${e.message}. Start the backend and use the demo account.`);
    } finally {
      setBusy(false);
    }
  }

  async function loadDashboard() {
    if (!tokenRef.current || isViewer) return;
    setLoadingDashboard(true);
    try {
      const [stats, map, emergencies] = await Promise.all([
        api("/dashboard/overview"),
        api("/map"),
        api("/emergencies"),
      ]);
      setOverview(stats);
      setMapData(map);
      setRequests(emergencies);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoadingDashboard(false);
    }
  }

  useEffect(() => {
    if (token && !isViewer) loadDashboard();
  }, [token, isViewer]);

  useEffect(() => {
    if (!token || isViewer) {
      setWsConnected(false);
      return undefined;
    }
    let disposed = false;
    let socket = null;
    let reconnectTimer = null;

    const connect = () => {
      if (disposed) return;
      const socketUrl = `${API.replace(/^http/, "ws")}/ws/live-map?token=${encodeURIComponent(token)}`;
      socket = new WebSocket(socketUrl);
      socket.onopen = () => {
        if (!disposed) setWsConnected(true);
      };
      socket.onmessage = message => {
        const event = JSON.parse(message.data);
        if (event.type === "route.changed") {
          setRoutes({
            recommended: event.recommended,
            alternatives: [],
            journey_id: event.journey_id,
            data_source: event.data_source || null,
            data_label: event.data_source ? "PROVIDER ROUTE" : "DEMO DATA",
          });
        }
        loadDashboard();
      };
      socket.onclose = () => {
        if (disposed) return;
        setWsConnected(false);
        reconnectTimer = setTimeout(connect, 3000);
      };
      socket.onerror = () => {
        socket?.close();
      };
    };

    connect();
    return () => {
      disposed = true;
      setWsConnected(false);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [token, isViewer]);

  useEffect(() => {
    if (!sharingGps || !isDriver) {
      if (!sharingGps && gpsState !== "unavailable") {
        setGpsState("idle");
        setGpsStatus("");
      }
      return undefined;
    }
    if (!navigator.geolocation) {
      setGpsState("unavailable");
      setGpsStatus("");
      setError("This browser does not support device GPS.");
      setSharingGps(false);
      return undefined;
    }
    setGpsState("acquiring");
    setGpsStatus("Acquiring GPS…");
    let lastSent = 0;
    const watchId = navigator.geolocation.watchPosition(
      async position => {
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
          setGpsState("active");
          setGpsStatus(`Live GPS · ±${Math.round(position.coords.accuracy)}m`);
          await loadDashboard();
        } catch (e) {
          setGpsState("unavailable");
          setGpsStatus("");
          setError(`GPS update rejected: ${e.message}`);
          setSharingGps(false);
        }
      },
      e => {
        setGpsState("unavailable");
        setGpsStatus("");
        setError(`Device GPS unavailable: ${e.message}`);
        setSharingGps(false);
      },
      { enableHighAccuracy: true, maximumAge: 5000, timeout: 15000 },
    );
    return () => navigator.geolocation.clearWatch(watchId);
  }, [sharingGps, isDriver, token]);

  async function calculateRoute(event) {
    event.preventDefault();
    setError("");
    setRoutes(null);
    try {
      setRoutes(await api("/routes/optimize", { method: "POST", body: JSON.stringify(form) }));
    } catch (e) {
      setError(e.message);
    }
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
    } catch (e) {
      setError(e.message);
    }
  }

  async function searchEmergencyPlace(kind) {
    const endpoint = kind === "pickup" ? pickupGeo : destGeo;
    const setter = kind === "pickup" ? setPickupGeo : setDestGeo;
    const trimmed = endpoint.query.trim();
    if (trimmed.length < 3) {
      setError("Enter at least 3 characters to search OpenStreetMap places.");
      return;
    }
    setError("");
    setBusyAction(`search-em-${kind}`);
    try {
      const data = await api("/places/search", {
        method: "POST",
        body: JSON.stringify({ query: trimmed }),
      });
      const first = data.results[0];
      setter(prev => ({
        ...prev,
        results: data.results,
        ...(first
          ? {
              label: first.label,
              latitude: String(first.latitude),
              longitude: String(first.longitude),
            }
          : {}),
      }));
      if (!first) setError("No OpenStreetMap places matched that query.");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyAction("");
    }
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
    } catch (e) {
      setError(e.message);
    }
  }

  function useAmbulanceGpsAsOrigin() {
    const ambulance = mapData?.ambulances.find(
      item => item.location_source === "gps" && Number.isFinite(item.latitude) && Number.isFinite(item.longitude),
    );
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
    setError("");
    setRoutes(null);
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
    } catch (e) {
      setError(e.message);
    }
  }

  function locateIncident() {
    if (!navigator.geolocation) {
      setError("This browser does not support device GPS.");
      return;
    }
    navigator.geolocation.getCurrentPosition(
      position => {
        setIncidentLocation({
          latitude: position.coords.latitude,
          longitude: position.coords.longitude,
        });
      },
      e => setError(`Could not read device location: ${e.message}`),
      { enableHighAccuracy: true, maximumAge: 10000, timeout: 15000 },
    );
  }

  function parseCoordinate(value, min, max, label) {
    if (value === "" || value === null || value === undefined) {
      throw new Error(`${label} is required.`);
    }
    const num = Number(value);
    if (!Number.isFinite(num) || num < min || num > max) {
      throw new Error(`${label} must be between ${min} and ${max}.`);
    }
    return num;
  }

  async function createEmergency(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    let payload;
    try {
      if (!emergency.category.trim()) throw new Error("Emergency category is required.");
      if (emergencyLocationMode === "demo") {
        if (!emergency.pickup_node || !emergency.destination_node) {
          throw new Error("Both pickup and destination demo nodes are required.");
        }
        payload = {
          category: emergency.category.trim(),
          priority: emergency.priority,
          pickup_node: emergency.pickup_node,
          destination_node: emergency.destination_node,
        };
      } else {
        const pickupLat = parseCoordinate(pickupGeo.latitude, -90, 90, "Pickup latitude");
        const pickupLon = parseCoordinate(pickupGeo.longitude, -180, 180, "Pickup longitude");
        const destLat = parseCoordinate(destGeo.latitude, -90, 90, "Destination latitude");
        const destLon = parseCoordinate(destGeo.longitude, -180, 180, "Destination longitude");
        payload = {
          category: emergency.category.trim(),
          priority: emergency.priority,
          pickup_label: (pickupGeo.label || pickupGeo.query || `${pickupLat}, ${pickupLon}`).trim().slice(0, 255),
          pickup_latitude: pickupLat,
          pickup_longitude: pickupLon,
          destination_label: (destGeo.label || destGeo.query || `${destLat}, ${destLon}`).trim().slice(0, 255),
          destination_latitude: destLat,
          destination_longitude: destLon,
        };
      }
    } catch (validationError) {
      setError(validationError.message);
      return;
    }

    setBusyAction("create-emergency");
    try {
      const created = await api("/emergencies", { method: "POST", body: JSON.stringify(payload) });
      setNotice(`Emergency ${created.reference} created (${created.priority} · ${created.status}).`);
      await loadDashboard();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyAction("");
    }
  }

  function haversineKm(lon1, lat1, lon2, lat2) {
    const toRad = deg => (deg * Math.PI) / 180;
    const r = 6371;
    const dLat = toRad(lat2 - lat1);
    const dLon = toRad(lon2 - lon1);
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
    return 2 * r * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  function resolveCoords(nodeId, lat, lon) {
    if (Number.isFinite(lat) && Number.isFinite(lon)) return { lat, lon };
    const node = (mapData?.nodes || []).find(item => item.id === nodeId);
    return node ? { lat: node.lat, lon: node.lon } : null;
  }

  function computeDispatchDistanceKm(vehicle, emergencyRow) {
    const ambPos = resolveCoords(vehicle?.node_id, vehicle?.latitude, vehicle?.longitude);
    const pickupPos = resolveCoords(
      emergencyRow?.pickup_node,
      emergencyRow?.pickup_latitude,
      emergencyRow?.pickup_longitude,
    );
    if (!ambPos || !pickupPos) return 1.5;
    return Math.max(0.3, Math.round(haversineKm(ambPos.lon, ambPos.lat, pickupPos.lon, pickupPos.lat) * 1.3 * 100) / 100);
  }

  const activeAssignedAmbulanceIds = new Set(
    requests
      .filter(item => item.ambulance_id != null && !["Completed", "Cancelled"].includes(item.status))
      .map(item => item.ambulance_id),
  );
  const availableAmbulances = (mapData?.ambulances || []).filter(
    vehicle => vehicle.status === "Available" && !activeAssignedAmbulanceIds.has(vehicle.id),
  );

  useEffect(() => {
    if (!token || !isDispatcher || !mapData || !availableAmbulances.length) {
      setAssignEtaPreviews({});
      return undefined;
    }
    const pendingRows = requests.filter(row => row.status === "Pending" && row.ambulance_id == null);
    if (!pendingRows.length) {
      setAssignEtaPreviews({});
      return undefined;
    }

    let cancelled = false;
    const activeIncidentCount = (mapData.incidents || []).filter(i => ["Verified", "Active"].includes(i.status)).length;
    const now = new Date();
    const hour = now.getHours();
    const weekday = (now.getDay() + 6) % 7;

    Promise.all(
      pendingRows.map(async row => {
        const chosenId = assignSelections[row.id];
        const vehicle =
          availableAmbulances.find(a => String(a.id) === String(chosenId)) || availableAmbulances[0];
        if (!vehicle) return [row.id, null];
        const distanceKm = computeDispatchDistanceKm(vehicle, row);
        try {
          const pred = await api("/predictions/travel-time", {
            method: "POST",
            body: JSON.stringify({
              distance_km: distanceKm,
              traffic_level: 0.15,
              time_of_day: hour,
              day_of_week: weekday,
              incident_count: Math.min(5, activeIncidentCount),
              road_type: "urban",
            }),
          });
          return [row.id, { ...pred, vehicle_number: vehicle.vehicle_number, distance_km: distanceKm }];
        } catch {
          const fallbackMin = Math.max(1.0, Math.round(distanceKm * 2.1 * (1 + 0.08 * Math.min(5, activeIncidentCount)) * 10) / 10);
          return [
            row.id,
            {
              predicted_duration_minutes: fallbackMin,
              range_minutes: [Math.max(1.0, Math.round(fallbackMin * 0.85 * 10) / 10), Math.round(fallbackMin * 1.15 * 10) / 10],
              prediction_source: "fallback_heuristic",
              vehicle_number: vehicle.vehicle_number,
              distance_km: distanceKm,
            },
          ];
        }
      }),
    ).then(entries => {
      if (cancelled) return;
      const next = {};
      for (const [id, value] of entries) {
        if (value) next[id] = value;
      }
      setAssignEtaPreviews(next);
    });

    return () => {
      cancelled = true;
    };
  }, [token, isDispatcher, requests, mapData, assignSelections]);

  async function assignAmbulance(row) {
    const chosenId = assignSelections[row.id];
    const targetId = availableAmbulances.some(a => String(a.id) === String(chosenId))
      ? chosenId
      : availableAmbulances[0]?.id;
    if (!targetId) {
      setError("No available ambulances to assign.");
      return;
    }
    setError("");
    setNotice("");
    setBusyAction(`assign-${row.id}`);
    try {
      const updated = await api(`/emergencies/${row.id}/assign`, {
        method: "POST",
        body: JSON.stringify({ ambulance_id: Number(targetId) }),
      });
      const vehicle = (mapData?.ambulances || []).find(item => item.id === Number(targetId));
      setNotice(`Assigned ${vehicle?.vehicle_number || `#${targetId}`} to ${updated.reference}.`);
      await loadDashboard();
    } catch (e) {
      setError(e.message);
      await loadDashboard();
    } finally {
      setBusyAction("");
    }
  }

  async function updateEmergencyStatus(row, nextStatus) {
    setError("");
    setNotice("");
    setBusyAction(`status-${row.id}`);
    try {
      const updated = await api(`/emergencies/${row.id}/status`, {
        method: "PUT",
        body: JSON.stringify({ status: nextStatus }),
      });
      setNotice(`${updated.reference} status updated to ${updated.status}.`);
      await loadDashboard();
    } catch (e) {
      setError(e.message);
      await loadDashboard();
    } finally {
      setBusyAction("");
    }
  }

  async function reportIncident(event) {
    event.preventDefault();
    setError("");
    setNotice("");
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
      setNotice("Road incident reported.");
      await loadDashboard();
    } catch (e) {
      setError(e.message);
    }
  }

  async function updateIncident(incident, action) {
    setError("");
    setNotice("");
    try {
      await api(`/incidents/${incident.id}/${action}`, { method: "PUT" });
      setNotice(`Incident #${incident.id} marked ${action === "verify" ? "Verified" : "Resolved"}.`);
      await loadDashboard();
    } catch (e) {
      setError(e.message);
    }
  }

  function formatNodeOrLabel(label, nodeId) {
    if (label) return label;
    const node = (mapData?.nodes || []).find(item => item.id === nodeId);
    return node?.label || nodeId;
  }

  function renderEtaBadge(source) {
    if (source === "ml_model") {
      return <span className="eta-badge ml">ML ETA · SYNTHETIC</span>;
    }
    return <span className="eta-badge fallback">FALLBACK ESTIMATE</span>;
  }

  function formatEtaLeg(leg) {
    if (leg === "to_pickup") return "to pickup";
    if (leg === "to_hospital") return "to hospital";
    return "route";
  }

  function renderAmbulanceLocationText(vehicle) {
    const hasLiveGps =
      vehicle.location_source === "gps" &&
      Number.isFinite(vehicle.latitude) &&
      Number.isFinite(vehicle.longitude);
    if (hasLiveGps) {
      return (
        <>
          <span className="source-badge gps">LIVE GPS</span>
          {vehicle.latitude.toFixed(4)}, {vehicle.longitude.toFixed(4)}
        </>
      );
    }
    if (vehicle.location_source === "gps") {
      return (
        <>
          <span className="source-badge unavailable">GPS UNAVAILABLE</span>
          Awaiting fix
        </>
      );
    }
    const node = (mapData?.nodes || []).find(n => n.id === vehicle.node_id);
    return (
      <>
        <span className="source-badge simulated">SIMULATED</span>
        {node?.label || vehicle.node_id}
      </>
    );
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

  const visibleRequests = page === "emergencies" ? requests : requests.slice(0, 8);
  const myDriverAmbulance = isDriver ? (mapData?.ambulances || [])[0] || null : null;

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
        <div className="sidebar-bottom">
          <span className={`status-dot ${wsConnected ? "" : "offline"}`} />
          {wsConnected ? "Live WebSocket connected" : "Connecting live stream…"}
        </div>
      </aside>
      <section className="main-content">
        <header className="topbar" id="overview">
          <div><p className="eyebrow">COMMAND CENTER / {page.toUpperCase()}</p><h1>{pageTitles[page] || pageTitles.overview}</h1></div>
          <div className="user-chip">
            {isDriver && (
              <>
                <span className={`gps-pill ${gpsState}`}>
                  {gpsState === "active"
                    ? gpsStatus
                    : gpsState === "acquiring"
                      ? "Acquiring GPS…"
                      : gpsState === "unavailable"
                        ? "GPS unavailable"
                        : "GPS off (Simulated)"}
                </span>
                <button className="gps-toggle" onClick={() => setSharingGps(!sharingGps)}>
                  {sharingGps ? "Stop GPS" : "Share device GPS"}
                </button>
              </>
            )}
            <span className="avatar">{user?.name?.slice(0, 1) || "D"}</span>
            <div>
              <b>{user?.name}</b>
              <small>{user?.role}</small>
            </div>
            <button
              className="text-button"
              onClick={() => {
                setSharingGps(false);
                setGpsState("idle");
                setGpsStatus("");
                sessionStorage.removeItem("ers-token");
                sessionStorage.removeItem("ers-user");
                setToken("");
                setUser(null);
              }}
            >
              Log out
            </button>
          </div>
        </header>
        <div className="demo-banner">
          <b>DATA SOURCES</b>
          <span>Map tiles and place search use OpenStreetMap. Route results identify their provider; dispatch records stay demo data unless live device GPS is active.</span>
        </div>
        {notice && <div className="notice-banner">{notice}<button onClick={() => setNotice("")}>Dismiss</button></div>}
        {error && <div className="error-banner">{error}<button onClick={() => setError("")}>Dismiss</button></div>}

        {isViewer ? (
          <section className="panel">
            <h2>Restricted Access</h2>
            <p className="empty-note">Viewer accounts do not have permission to view active dispatch, fleet, or emergency records.</p>
          </section>
        ) : (
          <>
            {showAllPages && (
              <div className="metrics">
                <Metric label="Active emergencies" value={overview?.active_emergencies} tone="red" />
                <Metric label="Available ambulances" value={overview?.available_ambulances} tone="green" />
                <Metric label="Responding" value={overview?.responding_ambulances} tone="blue" />
                <Metric label="Active road incidents" value={overview?.active_incidents} tone="orange" />
              </div>
            )}
            <div className={`dashboard-grid ${page !== "overview" ? "single-page-grid" : ""}`}>
              {(showAllPages || page === "map") && (
                <section className="panel map-panel" id="map">
                  <div className="panel-heading">
                    <div><p className="eyebrow">LIVE SITUATION</p><h2>Madurai response map</h2></div>
                    <span className="live-tag"><i /> OPENSTREETMAP</span>
                  </div>
                  <ERSMap mapData={mapData} route={routes} emergencies={requests} />
                  <div className="map-legend">
                    <span><i className="legend-ambulance" /> Ambulance / GPS</span>
                    <span><i className="legend-emergency" /> Active emergency</span>
                    <span><i className="legend-hospital" /> Hospital</span>
                    <span><i className="legend-incident" /> Incident</span>
                    <span>© OpenStreetMap contributors</span>
                  </div>
                </section>
              )}
              {(showAllPages || page === "routes") && (
                <section className="panel route-panel" id="routes">
                  <div className="panel-heading"><div><p className="eyebrow">ROUTE INTELLIGENCE</p><h2>Compare routes</h2></div><span className="icon-badge">↗</span></div>
                  <form className="route-form" onSubmit={calculateRoute}>
                    <label>From<select value={form.start_node} onChange={e => setForm({ ...form, start_node: e.target.value })}>{mapData?.nodes.map(n => <option key={n.id} value={n.id}>{n.label}</option>)}</select></label>
                    <label>Destination<select value={form.destination_node} onChange={e => setForm({ ...form, destination_node: e.target.value })}>{mapData?.nodes.map(n => <option key={n.id} value={n.id}>{n.label}</option>)}</select></label>
                    <label>Emergency priority<select value={form.priority} onChange={e => setForm({ ...form, priority: e.target.value })}>{["Critical", "High", "Medium", "Low"].map(x => <option key={x}>{x}</option>)}</select></label>
                    <button>Find best route</button>
                  </form>
                  {routes ? (
                    <div className="route-results">
                      <div className="recommended">RECOMMENDED · {routes.recommended.name}</div>
                      {[routes.recommended, ...routes.alternatives].map((r, i) => (
                        <div className="route-row" key={`${r.name}-${i}`}>
                          <div>
                            <b>{i === 0 ? "Best option" : r.name}</b>
                            <small>{r.labels?.join("  →  ") || `${selectedPlaces.start?.label || "Origin"} → ${selectedPlaces.destination?.label || "Destination"}`}</small>
                          </div>
                          <div className="route-stats">
                            <b>{r.duration_minutes} min</b>
                            <small>{r.distance_km} km · {r.reliability == null ? routes.data_source?.routing?.name || "Demo route" : `${Math.round(r.reliability * 100)}% reliability`}</small>
                            {r.eta_prediction?.predicted_duration_minutes != null && (
                              <small>
                                ML ETA: ~{r.eta_prediction.predicted_duration_minutes} min{" "}
                                {renderEtaBadge(r.eta_prediction.prediction_source)}
                              </small>
                            )}
                          </div>
                        </div>
                      ))}
                      {routes.recommended?.eta_prediction?.evaluation && (
                        <div className="ml-eval-note">
                          Model: {routes.recommended.eta_prediction.model} ({routes.recommended.eta_prediction.training_data}) ·{" "}
                          Test MAE {routes.recommended.eta_prediction.evaluation.mae_minutes}m vs{" "}
                          Baseline {routes.recommended.eta_prediction.evaluation.baseline_mae_minutes}m
                        </div>
                      )}
                    </div>
                  ) : (
                    <p className="empty-note">Calculate a route to compare travel time, congestion, and road reliability.</p>
                  )}
                  {routes?.data_source && (
                    <div className="provider-attribution">
                      <b>{routes.data_source.routing.name} · {routes.data_source.routing.road_network}</b>
                      <span>{routes.data_source.traffic || "Traffic estimates are not live for this provider."}</span>
                      <small>{routes.data_source.attribution} · {routes.data_source.retrieved_at}</small>
                      {routes.data_source.fallback && <small>Primary provider unavailable; OSRM fallback used.</small>}
                    </div>
                  )}
                  <div className="geo-route-divider">REAL ROAD ROUTING · MADURAI &amp; TAMIL NADU</div>
                  <form className="geo-search-form" onSubmit={calculateGeographicRoute}>
                    {["start", "destination"].map(kind => (
                      <div className="place-search" key={kind}>
                        <label>{kind === "start" ? "Origin" : "Destination"}
                          <input value={placeQueries[kind]} onChange={e => setPlaceQueries({ ...placeQueries, [kind]: e.target.value })} placeholder="Search a place in India" />
                        </label>
                        <button type="button" className="search-place-button" onClick={() => searchPlace(kind)}>Search OpenStreetMap</button>
                        {!!placeResults[kind].length && (
                          <select
                            aria-label={`Select ${kind}`}
                            value={selectedPlaces[kind]?.source_id || ""}
                            onChange={e => setSelectedPlaces({ ...selectedPlaces, [kind]: placeResults[kind].find(place => place.source_id === e.target.value) })}
                          >
                            {placeResults[kind].map(place => <option key={place.source_id} value={place.source_id}>{place.label}</option>)}
                          </select>
                        )}
                      </div>
                    ))}
                    {isDriver && <button type="button" className="search-place-button" onClick={useAmbulanceGpsAsOrigin}>Use my latest device GPS as origin</button>}
                    <div className="hospital-search-row">
                      <button type="button" className="search-place-button" onClick={searchNearbyHospitals}>Find nearby OSM hospitals</button>
                      {nearbyHospitals.length > 0 && (
                        <select
                          aria-label="Nearby hospitals"
                          defaultValue=""
                          onChange={e => {
                            const hospital = nearbyHospitals.find(item => item.source_id === e.target.value);
                            if (hospital) setSelectedPlaces({ ...selectedPlaces, destination: { ...hospital, label: hospital.name } });
                          }}
                        >
                          <option value="" disabled>Choose an OSM hospital</option>
                          {nearbyHospitals.map(hospital => <option key={hospital.source_id} value={hospital.source_id}>{hospital.name}{hospital.address ? ` · ${hospital.address}` : ""}</option>)}
                        </select>
                      )}
                    </div>
                    <label className="route-emergency-select">Associate with emergency (optional)
                      <select value={routeEmergencyId} onChange={e => setRouteEmergencyId(e.target.value)}>
                        <option value="">No emergency history</option>
                        {requests.filter(item => !["Completed", "Cancelled"].includes(item.status)).map(item => <option key={item.id} value={item.id}>{item.reference} · {item.category}</option>)}
                      </select>
                    </label>
                    <button className="real-route-button">Calculate provider route</button>
                  </form>
                </section>
              )}
            </div>

            <div className={`dashboard-grid lower-grid ${page !== "overview" ? "single-page-grid" : ""}`}>
              {(showAllPages || page === "emergencies") && (
                <section className="panel" id="requests">
                  <div className="panel-heading">
                    <div><p className="eyebrow">DISPATCH</p><h2>{page === "emergencies" ? "All emergency requests" : "Recent emergencies"}</h2></div>
                    <div className="geo-inline-row">
                      {showAllPages && requests.length > 8 && (
                        <Link className="panel-link" href="/emergencies">View all ({requests.length})</Link>
                      )}
                      <span className="count-pill">{requests.length} total</span>
                    </div>
                  </div>

                  {loadingDashboard && !requests.length ? (
                    <p className="empty-note">Loading emergency requests…</p>
                  ) : visibleRequests.length === 0 ? (
                    <p className="empty-note">No emergency requests recorded yet.</p>
                  ) : (
                    <div className="emergency-list">
                      {visibleRequests.map(row => {
                        const assignedVehicle = row.ambulance_id != null
                          ? (mapData?.ambulances || []).find(item => item.id === row.ambulance_id)
                          : null;
                        const allowedNext = EMERGENCY_TRANSITIONS[row.status] || [];
                        const canManageStatus = isDispatcher || (isDriver && myDriverAmbulance && row.ambulance_id === myDriverAmbulance.id);
                        const canAssign = isDispatcher && row.status === "Pending" && row.ambulance_id == null;
                        const chosenAmbSelection = assignSelections[row.id];
                        const selectedAmbId = availableAmbulances.some(a => String(a.id) === String(chosenAmbSelection))
                          ? String(chosenAmbSelection)
                          : (availableAmbulances[0]?.id ? String(availableAmbulances[0].id) : "");

                        return (
                          <div className="emergency-row" key={row.id}>
                            <div className="emergency-row-header">
                              <div className={`priority-mark ${row.priority.toLowerCase()}`} />
                              <div className="emergency-main">
                                <b>{row.reference} · {row.category} ({row.priority})</b>
                                <small>
                                  {formatNodeOrLabel(row.pickup_label, row.pickup_node)} → {formatNodeOrLabel(row.destination_label, row.destination_node)}
                                  {assignedVehicle ? ` · Unit: ${assignedVehicle.vehicle_number} (${assignedVehicle.status})` : row.ambulance_id ? ` · Unit #${row.ambulance_id}` : ""}
                                </small>
                                {row.eta_minutes != null && (
                                  <div className="eta-line">
                                    {renderEtaBadge(row.eta_source)}
                                    <span>
                                      ETA ({formatEtaLeg(row.eta_leg)}): ~{row.eta_minutes} min
                                      {row.eta_range_minutes?.length === 2 ? ` (${row.eta_range_minutes[0]}–${row.eta_range_minutes[1]}m)` : ""}
                                      {row.eta_distance_km != null ? ` · ${row.eta_distance_km} km` : ""}
                                    </span>
                                  </div>
                                )}
                              </div>
                              <span className="status-pill">{row.status}</span>
                            </div>

                            {(canAssign || (canManageStatus && allowedNext.length > 0)) && (
                              <div className="emergency-actions">
                                {canAssign && (
                                  <div className="assign-inline">
                                    <select
                                      aria-label={`Assign ambulance to ${row.reference}`}
                                      value={selectedAmbId}
                                      disabled={!availableAmbulances.length || busyAction === `assign-${row.id}`}
                                      onChange={e => setAssignSelections(prev => ({ ...prev, [row.id]: e.target.value }))}
                                    >
                                      {availableAmbulances.length === 0 ? (
                                        <option value="">No available ambulances</option>
                                      ) : (
                                        availableAmbulances.map(amb => (
                                          <option key={amb.id} value={amb.id}>
                                            {amb.vehicle_number} · {amb.driver_name}
                                          </option>
                                        ))
                                      )}
                                    </select>
                                    <button
                                      type="button"
                                      className="assign-btn"
                                      disabled={!availableAmbulances.length || !selectedAmbId || busyAction === `assign-${row.id}`}
                                      onClick={() => assignAmbulance(row)}
                                    >
                                      {busyAction === `assign-${row.id}` ? "Assigning…" : "Assign"}
                                    </button>
                                    {assignEtaPreviews[row.id] && (
                                      <div className="eta-preview-note">
                                        {renderEtaBadge(assignEtaPreviews[row.id].prediction_source)}
                                        <span>
                                          Dispatch preview ({assignEtaPreviews[row.id].vehicle_number} → pickup): ~
                                          {assignEtaPreviews[row.id].predicted_duration_minutes} min
                                          {assignEtaPreviews[row.id].range_minutes?.length === 2
                                            ? ` (${assignEtaPreviews[row.id].range_minutes[0]}–${assignEtaPreviews[row.id].range_minutes[1]}m)`
                                            : ""}
                                          {` · ${assignEtaPreviews[row.id].distance_km} km`}
                                        </span>
                                      </div>
                                    )}
                                  </div>
                                )}

                                {canManageStatus && allowedNext.length > 0 && (
                                  <div className="status-actions">
                                    {allowedNext.map(nextStatus => (
                                      <button
                                        key={nextStatus}
                                        type="button"
                                        className={`status-btn ${nextStatus === "Completed" ? "complete" : nextStatus === "Cancelled" ? "cancel" : ""}`}
                                        disabled={busyAction === `status-${row.id}`}
                                        onClick={() => updateEmergencyStatus(row, nextStatus)}
                                      >
                                        {busyAction === `status-${row.id}` ? "Updating…" : nextStatus}
                                      </button>
                                    ))}
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {isDispatcher && (
                    <form className="dispatch-create-form" onSubmit={createEmergency}>
                      <div className="dispatch-create-title">
                        <b>Create emergency request</b>
                        <div className="location-mode-tabs">
                          <button
                            type="button"
                            className={`mode-tab ${emergencyLocationMode === "demo" ? "active" : ""}`}
                            onClick={() => setEmergencyLocationMode("demo")}
                          >
                            Demo nodes
                          </button>
                          <button
                            type="button"
                            className={`mode-tab ${emergencyLocationMode === "geographic" ? "active" : ""}`}
                            onClick={() => setEmergencyLocationMode("geographic")}
                          >
                            Custom location
                          </button>
                        </div>
                      </div>

                      <div className="dispatch-create-grid">
                        <label>Category
                          <select aria-label="Emergency category" value={emergency.category} onChange={e => setEmergency({ ...emergency, category: e.target.value })}>
                            {["Medical", "Cardiac", "Road injury", "Other"].map(x => <option key={x}>{x}</option>)}
                          </select>
                        </label>
                        <label>Priority
                          <select aria-label="Priority" value={emergency.priority} onChange={e => setEmergency({ ...emergency, priority: e.target.value })}>
                            {["Critical", "High", "Medium", "Low"].map(x => <option key={x}>{x}</option>)}
                          </select>
                        </label>
                      </div>

                      {emergencyLocationMode === "demo" ? (
                        <div className="dispatch-create-grid">
                          <label>Pickup node
                            <select aria-label="Pickup node" value={emergency.pickup_node} onChange={e => setEmergency({ ...emergency, pickup_node: e.target.value })}>
                              {(mapData?.nodes || []).map(node => <option key={node.id} value={node.id}>{node.label}</option>)}
                            </select>
                          </label>
                          <label>Destination node
                            <select aria-label="Destination node" value={emergency.destination_node} onChange={e => setEmergency({ ...emergency, destination_node: e.target.value })}>
                              {(mapData?.nodes || []).map(node => <option key={node.id} value={node.id}>{node.label}</option>)}
                            </select>
                          </label>
                        </div>
                      ) : (
                        <>
                          <div className="geo-endpoint-box">
                            <strong>Custom pickup location</strong>
                            <div className="geo-inline-row">
                              <input
                                aria-label="Pickup place search"
                                placeholder="Search OSM place (min 3 chars)"
                                value={pickupGeo.query}
                                onChange={e => setPickupGeo({ ...pickupGeo, query: e.target.value })}
                              />
                              <button
                                type="button"
                                className="search-place-button"
                                disabled={busyAction === "search-em-pickup"}
                                onClick={() => searchEmergencyPlace("pickup")}
                              >
                                {busyAction === "search-em-pickup" ? "Searching…" : "Search OSM"}
                              </button>
                            </div>
                            {pickupGeo.results.length > 0 && (
                              <select
                                aria-label="Select pickup search result"
                                value={pickupGeo.label}
                                onChange={e => {
                                  const match = pickupGeo.results.find(item => item.label === e.target.value);
                                  if (match) {
                                    setPickupGeo(prev => ({
                                      ...prev,
                                      label: match.label,
                                      latitude: String(match.latitude),
                                      longitude: String(match.longitude),
                                    }));
                                  }
                                }}
                              >
                                {pickupGeo.results.map(item => <option key={item.source_id} value={item.label}>{item.label}</option>)}
                              </select>
                            )}
                            <input
                              aria-label="Pickup label"
                              placeholder="Pickup label (e.g. Madurai Junction)"
                              value={pickupGeo.label}
                              onChange={e => setPickupGeo({ ...pickupGeo, label: e.target.value })}
                            />
                            <div className="coord-pair">
                              <input
                                aria-label="Pickup latitude"
                                type="number"
                                step="any"
                                placeholder="Pickup latitude"
                                value={pickupGeo.latitude}
                                onChange={e => setPickupGeo({ ...pickupGeo, latitude: e.target.value })}
                              />
                              <input
                                aria-label="Pickup longitude"
                                type="number"
                                step="any"
                                placeholder="Pickup longitude"
                                value={pickupGeo.longitude}
                                onChange={e => setPickupGeo({ ...pickupGeo, longitude: e.target.value })}
                              />
                            </div>
                          </div>

                          <div className="geo-endpoint-box">
                            <strong>Custom destination location</strong>
                            <div className="geo-inline-row">
                              <input
                                aria-label="Destination place search"
                                placeholder="Search OSM hospital or place"
                                value={destGeo.query}
                                onChange={e => setDestGeo({ ...destGeo, query: e.target.value })}
                              />
                              <button
                                type="button"
                                className="search-place-button"
                                disabled={busyAction === "search-em-destination"}
                                onClick={() => searchEmergencyPlace("destination")}
                              >
                                {busyAction === "search-em-destination" ? "Searching…" : "Search OSM"}
                              </button>
                            </div>
                            {destGeo.results.length > 0 && (
                              <select
                                aria-label="Select destination search result"
                                value={destGeo.label}
                                onChange={e => {
                                  const match = destGeo.results.find(item => item.label === e.target.value);
                                  if (match) {
                                    setDestGeo(prev => ({
                                      ...prev,
                                      label: match.label,
                                      latitude: String(match.latitude),
                                      longitude: String(match.longitude),
                                    }));
                                  }
                                }}
                              >
                                {destGeo.results.map(item => <option key={item.source_id} value={item.label}>{item.label}</option>)}
                              </select>
                            )}
                            {nearbyHospitals.length > 0 && (
                              <select
                                aria-label="Use cached OSM hospital as destination"
                                defaultValue=""
                                onChange={e => {
                                  const h = nearbyHospitals.find(item => item.source_id === e.target.value);
                                  if (h) {
                                    setDestGeo(prev => ({
                                      ...prev,
                                      label: h.name,
                                      latitude: String(h.latitude),
                                      longitude: String(h.longitude),
                                    }));
                                  }
                                }}
                              >
                                <option value="" disabled>Or choose a nearby OSM hospital…</option>
                                {nearbyHospitals.map(h => <option key={h.source_id} value={h.source_id}>{h.name}</option>)}
                              </select>
                            )}
                            <input
                              aria-label="Destination label"
                              placeholder="Destination label (e.g. Rajaji Hospital)"
                              value={destGeo.label}
                              onChange={e => setDestGeo({ ...destGeo, label: e.target.value })}
                            />
                            <div className="coord-pair">
                              <input
                                aria-label="Destination latitude"
                                type="number"
                                step="any"
                                placeholder="Destination latitude"
                                value={destGeo.latitude}
                                onChange={e => setDestGeo({ ...destGeo, latitude: e.target.value })}
                              />
                              <input
                                aria-label="Destination longitude"
                                type="number"
                                step="any"
                                placeholder="Destination longitude"
                                value={destGeo.longitude}
                                onChange={e => setDestGeo({ ...destGeo, longitude: e.target.value })}
                              />
                            </div>
                          </div>
                        </>
                      )}

                      <button className="primary-create-btn" disabled={busyAction === "create-emergency"}>
                        {busyAction === "create-emergency" ? "Creating…" : "Create request"}
                      </button>
                    </form>
                  )}
                </section>
              )}

              {(showAllPages || page === "ambulances") && (
                <section className="panel" id="ambulances">
                  <div className="panel-heading"><div><p className="eyebrow">FLEET STATUS</p><h2>Ambulance availability</h2></div><span className="count-pill">{mapData?.ambulances.length || 0} vehicles</span></div>
                  {loadingDashboard && !mapData ? (
                    <p className="empty-note">Loading ambulance fleet…</p>
                  ) : !mapData?.ambulances?.length ? (
                    <p className="empty-note">No ambulances assigned or registered for your view.</p>
                  ) : (
                    <div className="fleet-list">
                      {mapData.ambulances.map(vehicle => {
                        const activeEmergency = requests.find(
                          item => item.ambulance_id === vehicle.id && !["Completed", "Cancelled"].includes(item.status),
                        );
                        return (
                          <div className="fleet-row" key={vehicle.id}>
                            <div className="vehicle-icon">✚</div>
                            <div className="emergency-main">
                              <b>{vehicle.vehicle_number}</b>
                              <small>{vehicle.driver_name} · {renderAmbulanceLocationText(vehicle)}</small>
                              {activeEmergency?.eta_minutes != null && (
                                <div className="eta-line">
                                  {renderEtaBadge(activeEmergency.eta_source)}
                                  <span>
                                    {activeEmergency.reference} ({formatEtaLeg(activeEmergency.eta_leg)}): ~{activeEmergency.eta_minutes} min
                                  </span>
                                </div>
                              )}
                            </div>
                            <span className={`fleet-status ${vehicle.status === "Available" ? "available" : "busy"}`}>{vehicle.status}</span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                  <div className="feed-note">
                    {isDispatcher
                      ? `${availableAmbulances.length} unassigned available unit(s) ready for dispatch. Updates arrive over WebSocket.`
                      : "Updates refresh as new dispatch events arrive over WebSocket."}
                  </div>
                </section>
              )}

              {(showAllPages || page === "incidents") && (
                <section className="panel" id="incidents">
                  <div className="panel-heading"><div><p className="eyebrow">ROAD CONDITIONS</p><h2>Incident reports</h2></div><span className="count-pill">{mapData?.incidents.filter(x => x.status !== "Resolved").length || 0} open</span></div>
                  <div className="incident-list">
                    {mapData?.incidents.filter(x => x.status !== "Resolved").map(incident => (
                      <div className="incident-row" key={incident.id}>
                        <div className={`incident-type-mark ${incident.status === "Reported" ? "unverified" : ""}`}>!</div>
                        <div className="emergency-main"><b>{incident.incident_type} · {incident.edge_id}</b><small>{incident.description || "No description"} · {incident.status}</small></div>
                        {incident.status === "Reported" && isDispatcher && <button className="small-action" onClick={() => updateIncident(incident, "verify")}>Verify</button>}
                        {["Verified", "Active"].includes(incident.status) && isDispatcher && <button className="small-action resolve" onClick={() => updateIncident(incident, "resolve")}>Resolve</button>}
                      </div>
                    ))}
                  </div>
                  <form className="incident-form" onSubmit={reportIncident}>
                    <select aria-label="Incident type" value={incidentForm.incident_type} onChange={e => setIncidentForm({ ...incidentForm, incident_type: e.target.value })}>{["Closure", "Accident", "Traffic", "Construction", "Flooding", "Obstruction"].map(x => <option key={x}>{x}</option>)}</select>
                    <select aria-label="Affected road" value={incidentForm.edge_id} onChange={e => setIncidentForm({ ...incidentForm, edge_id: e.target.value })}>{mapData?.roads.map(road => <option key={road.id} value={road.id}>{mapData.nodes.find(node => node.id === road.from)?.label} — {mapData.nodes.find(node => node.id === road.to)?.label}</option>)}</select>
                    <input aria-label="Incident description" placeholder="Brief description (optional)" maxLength={1000} value={incidentForm.description} onChange={e => setIncidentForm({ ...incidentForm, description: e.target.value })} />
                    <button type="button" className="search-place-button" onClick={locateIncident}>Use my device location</button>
                    {incidentLocation && <small className="gps-location-note">Location attached from this device GPS.</small>}
                    <button>Report road incident</button>
                  </form>
                  <div className="feed-note">Verified road closures immediately trigger route reevaluation for active journeys.</div>
                </section>
              )}
            </div>
          </>
        )}
        <footer>ERS • Emergency Route Intelligence System <span>Average response time: {overview?.average_response_minutes ?? "Collecting data"}</span></footer>
      </section>
    </main>
  );
}

function Metric({ label, value, tone }) {
  return (
    <article className="metric-card">
      <span className={`metric-icon ${tone}`}>✦</span>
      <div><small>{label}</small><strong>{value ?? "—"}</strong></div>
      <span className="metric-caption">Live demo</span>
    </article>
  );
}
