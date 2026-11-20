import asyncio
from unittest.mock import AsyncMock, patch

from app.core.config import settings
from app.services.geospatial import calculate_geographic_routes


class GeoIncident:
    id = 9
    incident_type = "Closure"
    severity = 5
    latitude = 9.005
    longitude = 78.005


def test_provider_route_excludes_verified_closure_and_reports_source(monkeypatch):
    direct_route = {
        "distance_km": 1.5,
        "duration_minutes": 5,
        "traffic_delay_minutes": None,
        "coordinates": [[78, 9], [78.01, 9.01]],
    }
    detour_route = {
        "distance_km": 2.2,
        "duration_minutes": 7,
        "traffic_delay_minutes": None,
        "coordinates": [[78, 9], [78, 9.01], [78.01, 9.01]],
    }
    monkeypatch.setattr(settings, "routing_provider", "osrm")
    with patch("app.services.geospatial._osrm_routes", new=AsyncMock(return_value=[direct_route, detour_route])):
        result = asyncio.run(calculate_geographic_routes(
            (78, 9),
            (78.01, 9.01),
            incidents=[GeoIncident()],
        ))

    assert result["provider"] == "osrm"
    assert result["recommended"]["coordinates"] == detour_route["coordinates"]
    assert result["data_source"]["traffic"] is None
    assert result["data_source"]["attribution"] == "© OpenStreetMap contributors"


def test_missing_ors_key_falls_back_to_osrm_with_metadata(monkeypatch):
    route = {
        "distance_km": 1.5,
        "duration_minutes": 5,
        "traffic_delay_minutes": None,
        "coordinates": [[78, 9], [78.01, 9.01]],
    }
    monkeypatch.setattr(settings, "routing_provider", "ors")
    monkeypatch.setattr(settings, "ors_api_key", "")
    with patch("app.services.geospatial._osrm_routes", new=AsyncMock(return_value=[route])):
        result = asyncio.run(calculate_geographic_routes((78, 9), (78.01, 9.01)))

    assert result["provider"] == "osrm"
    assert result["data_source"]["fallback"] == "primary_provider_unavailable"
