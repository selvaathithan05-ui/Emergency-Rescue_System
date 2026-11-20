from app.algorithms.routes import optimize_routes


class Incident:
    def __init__(self, edge_id, incident_type, severity=3, status="Active"):
        self.edge_id = edge_id
        self.incident_type = incident_type
        self.severity = severity
        self.status = status


def test_optimizer_returns_multiple_routes():
    routes = optimize_routes("central", "hospital")
    assert len(routes) >= 3
    assert routes[0]["cost"] <= routes[1]["cost"]


def test_closed_road_is_excluded():
    routes = optimize_routes("central", "hospital", incidents=[Incident("east-hospital", "Closure")])
    assert routes
    assert all(not any(set(segment) == {"east", "hospital"} for segment in zip(route["nodes"], route["nodes"][1:])) for route in routes)


def test_unverified_incident_does_not_change_route():
    baseline = optimize_routes("central", "hospital")
    reported = optimize_routes("central", "hospital", incidents=[Incident("central-lake", "Closure", status="Reported")])
    assert baseline[0]["nodes"] == reported[0]["nodes"]
