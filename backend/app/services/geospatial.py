from datetime import datetime, timezone
import math
import threading
import time

import httpx

from app.core.config import settings
from app.models import Incident

OPENSTREETMAP_ATTRIBUTION = "© OpenStreetMap contributors"
_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()
_nominatim_lock = threading.Lock()
_last_nominatim_request = 0.0


class GeospatialServiceError(Exception):
    pass


def _cache_get(key):
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        expires, value = entry
        if expires <= time.monotonic():
            del _cache[key]
            return None
        return value


def _cache_set(key, value, ttl_seconds):
    with _cache_lock:
        if len(_cache) >= 1000:
            now = time.monotonic()
            expired = [entry_key for entry_key, (expires, _) in _cache.items() if expires <= now]
            for entry_key in expired:
                del _cache[entry_key]
            if len(_cache) >= 1000:
                _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic() + ttl_seconds, value)


def search_places(query: str):
    global _last_nominatim_request
    normalized = " ".join(query.split()).casefold()
    cache_key = f"nominatim:{normalized}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    url = f"{settings.nominatim_url.rstrip('/')}/search"
    try:
        with _nominatim_lock:
            wait = 1.0 - (time.monotonic() - _last_nominatim_request)
            if wait > 0:
                time.sleep(wait)
            _last_nominatim_request = time.monotonic()
            response = httpx.get(
                url,
                params={"q": query, "format": "jsonv2", "addressdetails": 1, "limit": 5, "countrycodes": "in"},
                headers={"User-Agent": settings.geospatial_user_agent},
                timeout=15,
            )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise GeospatialServiceError("OpenStreetMap geocoding is temporarily unavailable") from exc

    try:
        payload = response.json()
        results = [{
            "label": item["display_name"],
            "latitude": float(item["lat"]),
            "longitude": float(item["lon"]),
            "source_id": f"osm:{item['osm_type']}:{item['osm_id']}",
            "category": item.get("type"),
        } for item in payload]
    except (ValueError, KeyError, TypeError) as exc:
        raise GeospatialServiceError("OpenStreetMap returned an invalid geocoding response") from exc

    result = {
        "results": results,
        "source": "OpenStreetMap Nominatim",
        "attribution": OPENSTREETMAP_ATTRIBUTION,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }
    _cache_set(cache_key, result, 3600)
    return result


def search_hospitals(latitude: float, longitude: float, radius_km: float):
    cache_key = f"hospitals:{latitude:.4f}:{longitude:.4f}:{radius_km:.1f}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    radius_m = int(radius_km * 1000)
    query = (
        "[out:json][timeout:20];("
        f'nwr(around:{radius_m},{latitude},{longitude})["amenity"="hospital"];'
        f'nwr(around:{radius_m},{latitude},{longitude})["healthcare"="hospital"];'
        ");out center tags;"
    )
    try:
        response = httpx.post(
            settings.overpass_url,
            content=query,
            headers={"User-Agent": settings.geospatial_user_agent, "Content-Type": "text/plain"},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GeospatialServiceError("OpenStreetMap hospital search is temporarily unavailable") from exc

    hospitals = {}
    for element in payload.get("elements", []):
        tags = element.get("tags", {})
        point = element.get("center", element)
        if "lat" not in point or "lon" not in point:
            continue
        source_id = f"osm:{element.get('type')}:{element.get('id')}"
        address = ", ".join(filter(None, [
            tags.get("addr:street"),
            tags.get("addr:suburb"),
            tags.get("addr:city"),
            tags.get("addr:state"),
        ]))
        hospitals[source_id] = {
            "source_id": source_id,
            "name": tags.get("name", "Unnamed hospital"),
            "latitude": float(point["lat"]),
            "longitude": float(point["lon"]),
            "address": address or None,
            "source": "OpenStreetMap Overpass",
        }

    result = {
        "hospitals": list(hospitals.values()),
        "source": "OpenStreetMap Overpass",
        "attribution": OPENSTREETMAP_ATTRIBUTION,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }
    _cache_set(cache_key, result, 1800)
    return result


def _point_to_segment_distance_m(point, start, end):
    lat0 = math.radians(point[1])
    scale_x = 111320 * math.cos(lat0)
    scale_y = 110540
    px, py = 0.0, 0.0
    ax, ay = (start[0] - point[0]) * scale_x, (start[1] - point[1]) * scale_y
    bx, by = (end[0] - point[0]) * scale_x, (end[1] - point[1]) * scale_y
    dx, dy = bx - ax, by - ay
    length_squared = dx * dx + dy * dy
    if length_squared == 0:
        return math.hypot(ax, ay)
    fraction = max(0.0, min(1.0, -(ax * dx + ay * dy) / length_squared))
    return math.hypot(ax + fraction * dx, ay + fraction * dy)


def _distance_to_route_m(latitude, longitude, coordinates):
    point = (longitude, latitude)
    if len(coordinates) == 1:
        return _point_to_segment_distance_m(point, coordinates[0], coordinates[0])
    return min(
        _point_to_segment_distance_m(point, start, end)
        for start, end in zip(coordinates, coordinates[1:])
    )


def _apply_incident_penalties(routes, incidents, priority):
    blocked_radius_m = 120
    priority_multiplier = {"Critical": 0.7, "High": 0.85, "Medium": 1, "Low": 1.1}[priority]
    candidates = []
    for route in routes:
        coordinates = route["coordinates"]
        cost = route["duration_minutes"]
        blocked = False
        applied = []
        incident_penalty = 0
        for incident in incidents:
            if incident.latitude is None or incident.longitude is None:
                continue
            distance = _distance_to_route_m(incident.latitude, incident.longitude, coordinates)
            if incident.incident_type == "Closure" and distance <= blocked_radius_m:
                blocked = True
                applied.append(incident.id)
            elif distance <= blocked_radius_m:
                penalty = incident.severity * 2.5 * priority_multiplier
                incident_penalty += penalty
                applied.append(incident.id)
        if blocked:
            continue
        route["incident_penalty_minutes"] = round(incident_penalty, 1)
        route["cost"] = round(cost + incident_penalty, 2)
        route["incident_ids"] = applied
        candidates.append(route)
    return sorted(candidates, key=lambda route: route["cost"])


async def _osrm_routes(start, destination):
    coordinates = f"{start[0]},{start[1]};{destination[0]},{destination[1]}"
    url = f"{settings.osrm_base_url.rstrip('/')}/route/v1/driving/{coordinates}"
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(url, params={
            "alternatives": "3",
            "overview": "full",
            "geometries": "geojson",
            "steps": "false",
        }, headers={"User-Agent": settings.geospatial_user_agent})
        response.raise_for_status()
        payload = response.json()
    if payload.get("code") != "Ok":
        raise GeospatialServiceError("OSRM could not find a drivable route")
    routes = []
    for item in payload.get("routes", []):
        coordinates = item.get("geometry", {}).get("coordinates", [])
        if not coordinates:
            continue
        routes.append({
            "distance_km": round(item["distance"] / 1000, 2),
            "duration_minutes": round(item["duration"] / 60, 1),
            "traffic_delay_minutes": None,
            "coordinates": coordinates,
        })
    return routes


async def _ors_routes(start, destination):
    if not settings.ors_api_key:
        raise GeospatialServiceError("OpenRouteService API key is not configured")
    url = "https://api.openrouteservice.org/v2/directions/driving-car/geojson"
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(url, headers={
            "Authorization": settings.ors_api_key,
            "Content-Type": "application/json",
            "User-Agent": settings.geospatial_user_agent,
        }, json={
            "coordinates": [start, destination],
            "instructions": False,
            "alternative_routes": {"target_count": 3, "weight_factor": 1.4, "share_factor": 0.6},
        })
        response.raise_for_status()
        payload = response.json()
    routes = []
    for feature in payload.get("features", []):
        summary = feature.get("properties", {}).get("summary", {})
        coordinates = feature.get("geometry", {}).get("coordinates", [])
        if not coordinates:
            continue
        routes.append({
            "distance_km": round(summary["distance"] / 1000, 2),
            "duration_minutes": round(summary["duration"] / 60, 1),
            "traffic_delay_minutes": None,
            "coordinates": coordinates,
        })
    return routes


async def _tomtom_routes(start, destination):
    if not settings.tomtom_api_key:
        raise GeospatialServiceError("TomTom API key is not configured")
    points = f"{start[1]},{start[0]}:{destination[1]},{destination[0]}"
    url = f"https://api.tomtom.com/routing/1/calculateRoute/{points}/json"
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(url, params={
            "key": settings.tomtom_api_key,
            "traffic": "true",
            "routeType": "fastest",
            "maxAlternatives": 2,
            "computeTravelTimeFor": "all",
        }, headers={"User-Agent": settings.geospatial_user_agent})
        response.raise_for_status()
        payload = response.json()
    routes = []
    for item in payload.get("routes", []):
        summary = item.get("summary", {})
        coordinates = [
            [point["longitude"], point["latitude"]]
            for leg in item.get("legs", [])
            for point in leg.get("points", [])
        ]
        if not coordinates:
            continue
        duration_seconds = summary.get("travelTimeInSeconds", 0)
        delay_seconds = summary.get("trafficDelayInSeconds", 0)
        routes.append({
            "distance_km": round(summary.get("lengthInMeters", 0) / 1000, 2),
            "duration_minutes": round(duration_seconds / 60, 1),
            "traffic_delay_minutes": round(delay_seconds / 60, 1),
            "coordinates": coordinates,
        })
    return routes


async def calculate_geographic_routes(start, destination, priority="High", incidents=()):
    providers = {
        "osrm": _osrm_routes,
        "ors": _ors_routes,
        "tomtom": _tomtom_routes,
    }
    selected = settings.routing_provider.casefold()
    if selected not in providers:
        raise GeospatialServiceError(f"Unsupported ROUTING_PROVIDER: {selected}")

    fallback_reason = None
    try:
        routes = await providers[selected](start, destination)
        provider = selected
    except (httpx.HTTPError, GeospatialServiceError) as exc:
        if selected == "osrm":
            raise GeospatialServiceError("The configured OSRM routing service is unavailable") from exc
        fallback_reason = "primary_provider_unavailable"
        try:
            routes = await _osrm_routes(start, destination)
            provider = "osrm"
        except (httpx.HTTPError, GeospatialServiceError) as fallback_exc:
            raise GeospatialServiceError("The primary and fallback routing services are unavailable") from fallback_exc

    multiplier = {"Critical": 0.9, "High": 0.95, "Medium": 1, "Low": 1.05}[priority]
    for index, route in enumerate(routes):
        route.update({
            "name": f"Route {chr(65 + index)}",
            "traffic_level": None,
            "reliability": None,
            "incident_edges": 0,
            "cost": route["duration_minutes"] * multiplier,
            "provider": provider,
        })
    routes = _apply_incident_penalties(routes, incidents, priority)
    if not routes:
        raise GeospatialServiceError("Provider routes intersect verified road closures or no route was returned")
    for index, route in enumerate(routes):
        route["name"] = f"Route {chr(65 + index)}"

    live_traffic = provider == "tomtom"
    road_network = "TomTom Maps" if provider == "tomtom" else "OpenStreetMap"
    return {
        "recommended": routes[0],
        "alternatives": routes[1:],
        "provider": provider,
        "data_source": {
            "routing": {"name": provider.upper(), "road_network": road_network},
            "traffic": "TomTom live traffic" if live_traffic else None,
            "attribution": OPENSTREETMAP_ATTRIBUTION if provider != "tomtom" else "TomTom Maps",
            "license": "Open Database License (ODbL) for OSM data" if provider != "tomtom" else "TomTom service terms",
            "fallback": fallback_reason,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        },
    }
