"use client";

import { useEffect, useRef, useState } from "react";

const MADURAI_CENTER = [78.1198, 9.9252];

export default function ERSMap({ mapData, route, emergencies = [] }) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const maplibreRef = useRef(null);
  const markersRef = useRef([]);
  const lastFitKeyRef = useRef("");
  const [mapReady, setMapReady] = useState(false);
  const [mapError, setMapError] = useState("");

  useEffect(() => {
    let disposed = false;
    import("maplibre-gl").then(({ default: maplibregl }) => {
      if (disposed || !containerRef.current) return;
      const map = new maplibregl.Map({
        container: containerRef.current,
        center: MADURAI_CENTER,
        zoom: 12,
        style: {
          version: 8,
          sources: {
            osm: {
              type: "raster",
              tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
              tileSize: 256,
              attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
            },
          },
          layers: [{ id: "osm", type: "raster", source: "osm" }],
        },
        attributionControl: true,
      });
      maplibreRef.current = maplibregl;
      mapRef.current = map;
      map.on("load", () => setMapReady(true));
      map.on("error", event => {
        if (event.error?.message) setMapError("Map tiles may be temporarily unavailable.");
      });
    }).catch(() => setMapError("Map could not be loaded. Check the browser network connection."));

    return () => {
      disposed = true;
      markersRef.current.forEach(marker => marker.remove());
      markersRef.current = [];
      mapRef.current?.remove();
      mapRef.current = null;
      maplibreRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!mapReady || !map || !mapData) return;

    markersRef.current.forEach(marker => marker.remove());
    markersRef.current = [];
    if (map.getLayer("recommended-route")) map.removeLayer("recommended-route");
    if (map.getSource("recommended-route")) map.removeSource("recommended-route");

    const bounds = new maplibreRef.current.LngLatBounds();
    let hasBounds = false;
    const addMarker = (longitude, latitude, label, color, className = "") => {
      if (!Number.isFinite(longitude) || !Number.isFinite(latitude)) return;
      const element = document.createElement("div");
      element.className = `geo-marker ${className}`;
      element.style.backgroundColor = color;
      element.title = label;
      element.textContent = className.includes("hospital")
        ? "H"
        : className.includes("vehicle")
          ? "+"
          : className.includes("emergency")
            ? "E"
            : "!";
      const marker = new maplibreRef.current.Marker({ element }).setLngLat([longitude, latitude]).addTo(map);
      markersRef.current.push(marker);
      bounds.extend([longitude, latitude]);
      hasBounds = true;
    };

    for (const hospitalItem of mapData.hospitals || []) {
      addMarker(hospitalItem.longitude, hospitalItem.latitude, hospitalItem.name, "#e6505d", "hospital");
    }
    for (const node of mapData.nodes || []) {
      addMarker(node.lon, node.lat, `${node.label} (demo network node)`, "#526a83", "network-node");
    }

    for (const em of emergencies || []) {
      if (["Completed", "Cancelled"].includes(em.status)) continue;
      const pickupNode = (mapData.nodes || []).find(item => item.id === em.pickup_node);
      const latitude = Number.isFinite(em.pickup_latitude) ? em.pickup_latitude : pickupNode?.lat;
      const longitude = Number.isFinite(em.pickup_longitude) ? em.pickup_longitude : pickupNode?.lon;
      const place = em.pickup_label || pickupNode?.label || em.pickup_node;
      addMarker(longitude, latitude, `${em.reference} · ${em.category} (${em.status}) · ${place}`, "#d63f52", "emergency");
    }

    for (const vehicle of mapData.ambulances || []) {
      const node = (mapData.nodes || []).find(item => item.id === vehicle.node_id);
      const hasLiveGps =
        vehicle.location_source === "gps" &&
        Number.isFinite(vehicle.latitude) &&
        Number.isFinite(vehicle.longitude);
      const latitude = hasLiveGps ? vehicle.latitude : (vehicle.latitude ?? node?.lat);
      const longitude = hasLiveGps ? vehicle.longitude : (vehicle.longitude ?? node?.lon);
      const sourceLabel = hasLiveGps
        ? "LIVE DEVICE GPS"
        : vehicle.location_source === "gps"
          ? "GPS UNAVAILABLE"
          : "SIMULATED";
      addMarker(
        longitude,
        latitude,
        `${vehicle.vehicle_number} · ${vehicle.status} (${sourceLabel})`,
        hasLiveGps ? "#35b985" : "#2f7f6b",
        hasLiveGps ? "vehicle gps-live" : "vehicle simulated",
      );
    }

    for (const incident of mapData.incidents || []) {
      if (incident.status === "Resolved") continue;
      if (incident.latitude != null && incident.longitude != null) {
        addMarker(incident.longitude, incident.latitude, `${incident.status}: ${incident.incident_type}`, "#e7a03f", "incident");
      } else {
        const road = (mapData.roads || []).find(item => item.id === incident.edge_id);
        const start = (mapData.nodes || []).find(item => item.id === road?.from);
        const end = (mapData.nodes || []).find(item => item.id === road?.to);
        if (start && end) addMarker((start.lon + end.lon) / 2, (start.lat + end.lat) / 2, `${incident.status}: ${incident.incident_type}`, "#e7a03f", "incident");
      }
    }

    const coordinates = route?.recommended?.coordinates;
    if (coordinates?.length > 1) {
      map.addSource("recommended-route", {
        type: "geojson",
        data: { type: "Feature", geometry: { type: "LineString", coordinates }, properties: {} },
      });
      map.addLayer({
        id: "recommended-route",
        type: "line",
        source: "recommended-route",
        paint: { "line-color": "#1687e8", "line-width": 5, "line-opacity": 0.9 },
      });
      coordinates.forEach(point => {
        bounds.extend(point);
        hasBounds = true;
      });
    }
    const fitKey = JSON.stringify({
      route: route?.journey_id ?? route?.recommended?.coordinates ?? null,
      hospitals: (mapData.hospitals || []).map(item => item.source_id ?? item.id),
      emergencies: (emergencies || [])
        .filter(item => !["Completed", "Cancelled"].includes(item.status))
        .map(item => [item.id, item.pickup_latitude, item.pickup_longitude]),
    });
    if (hasBounds && fitKey !== lastFitKeyRef.current) {
      map.fitBounds(bounds, { padding: 48, maxZoom: 14, duration: 0 });
      lastFitKeyRef.current = fitKey;
    }
  }, [mapData, mapReady, route, emergencies]);

  const hasAnyLiveGps = (mapData?.ambulances || []).some(
    vehicle =>
      vehicle.location_source === "gps" &&
      Number.isFinite(vehicle.latitude) &&
      Number.isFinite(vehicle.longitude),
  );

  return (
    <div className="real-map-wrap">
      <div ref={containerRef} className="real-map" aria-label="OpenStreetMap emergency map" />
      {mapError && <div className="map-warning">{mapError}</div>}
      <div className="map-corner-label">
        MADURAI, TAMIL NADU · {hasAnyLiveGps ? "LIVE GPS ACTIVE" : "SIMULATED FLEET"} ·{" "}
        {mapData?.data_sources?.hospitals === "OpenStreetMap Overpass" ? "OSM HOSPITALS" : "DEMO HOSPITALS"}
      </div>
    </div>
  );
}
