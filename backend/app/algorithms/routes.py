from itertools import islice

import networkx as nx


NODES = {
    "central": {"label": "Madurai Central", "lat": 9.9252, "lon": 78.1198},
    "market": {"label": "Market Junction", "lat": 9.9320, "lon": 78.1270},
    "lake": {"label": "Lake Road", "lat": 9.9160, "lon": 78.1300},
    "east": {"label": "East Cross", "lat": 9.9190, "lon": 78.1440},
    "hospital": {"label": "Government Rajaji Hospital", "lat": 9.9250, "lon": 78.1200},
    "north": {"label": "North Circle", "lat": 9.9400, "lon": 78.1340},
}

# Distances and free-flow speeds are demo-network data, not live map measurements.
ROAD_EDGES = [
    ("central", "market", "central-market", 1.2, 35, 0.10),
    ("market", "north", "market-north", 1.1, 30, 0.08),
    ("north", "east", "north-east", 1.6, 40, 0.12),
    ("east", "hospital", "east-hospital", 1.4, 35, 0.10),
    ("central", "lake", "central-lake", 1.5, 45, 0.06),
    ("lake", "east", "lake-east", 1.0, 30, 0.14),
    ("market", "lake", "market-lake", 1.3, 25, 0.16),
    ("central", "east", "central-east", 3.2, 50, 0.05),
    ("lake", "hospital", "lake-hospital", 1.8, 35, 0.09),
]

PRIORITY_WEIGHTS = {
    "Critical": {"time": 1.25, "traffic": 1.0, "risk": 0.75},
    "High": {"time": 1.1, "traffic": 1.0, "risk": 0.8},
    "Medium": {"time": 1.0, "traffic": 0.9, "risk": 1.0},
    "Low": {"time": 0.9, "traffic": 0.8, "risk": 1.1},
}


def build_graph(incidents=()):
    graph = nx.Graph()
    graph.add_nodes_from(NODES)
    incident_by_edge = {}
    for incident in incidents:
        if incident.status not in {"Verified", "Active"}:
            continue
        incident_by_edge.setdefault(incident.edge_id, []).append(incident)

    for source, target, edge_id, distance, speed, reliability in ROAD_EDGES:
        events = incident_by_edge.get(edge_id, [])
        if any(event.incident_type == "Closure" for event in events):
            continue
        traffic = 0.15 if edge_id == "market-lake" else 0.05
        severity_penalty = sum(event.severity * 0.12 for event in events)
        if any(event.incident_type == "Traffic" for event in events):
            traffic = min(0.95, traffic + 0.55)
        if any(event.incident_type == "Accident" for event in events):
            traffic = min(0.95, traffic + 0.25)
        graph.add_edge(
            source,
            target,
            edge_id=edge_id,
            distance=distance,
            time=distance / speed * 60 * (1 + traffic),
            traffic=traffic,
            reliability=max(0.05, reliability - severity_penalty),
        )
    return graph


def _route_summary(graph, path, weights, name):
    edges = [graph[u][v] for u, v in zip(path, path[1:])]
    distance = sum(edge["distance"] for edge in edges)
    duration = sum(edge["time"] for edge in edges)
    traffic = sum(edge["traffic"] for edge in edges) / len(edges) if edges else 0
    reliability = sum(edge["reliability"] for edge in edges) / len(edges) if edges else 1
    incidents = sum(1 for edge in edges if edge["traffic"] >= 0.4)
    # Cost units are normalized around minutes to keep the scoring interpretable.
    cost = weights["time"] * duration + weights["traffic"] * traffic * 15 + weights["risk"] * (1 - reliability) * 20
    return {
        "name": name,
        "nodes": path,
        "labels": [NODES[node]["label"] for node in path],
        "coordinates": [[NODES[node]["lon"], NODES[node]["lat"]] for node in path],
        "distance_km": round(distance, 2),
        "duration_minutes": round(duration, 1),
        "traffic_level": round(traffic, 2),
        "reliability": round(reliability, 2),
        "incident_edges": incidents,
        "cost": round(cost, 2),
    }


def summarize_route(graph, path, priority="High", name="Current route"):
    return _route_summary(graph, path, PRIORITY_WEIGHTS[priority], name)


def optimize_routes(start_node, destination_node, priority="High", incidents=(), limit=3):
    if start_node not in NODES or destination_node not in NODES:
        raise ValueError("Unknown start or destination node")
    graph = build_graph(incidents)
    if start_node not in graph or destination_node not in graph:
        return []
    weights = PRIORITY_WEIGHTS[priority]
    for _, _, data in graph.edges(data=True):
        data["cost"] = (
            weights["time"] * data["time"]
            + weights["traffic"] * data["traffic"] * 15
            + weights["risk"] * (1 - data["reliability"]) * 20
        )
    try:
        paths = islice(nx.shortest_simple_paths(graph, start_node, destination_node, weight="cost"), limit)
        routes = [_route_summary(graph, path, weights, f"Route {chr(65 + index)}") for index, path in enumerate(paths)]
    except nx.NetworkXNoPath:
        return []
    return sorted(routes, key=lambda route: route["cost"])


def dijkstra_route(start_node, destination_node, incidents=(), priority="High"):
    routes = optimize_routes(start_node, destination_node, priority, incidents, limit=1)
    return routes[0] if routes else None


def astar_route(start_node, destination_node, incidents=(), priority="High"):
    graph = build_graph(incidents)
    if start_node not in graph or destination_node not in graph:
        return None
    weights = PRIORITY_WEIGHTS[priority]
    for _, _, data in graph.edges(data=True):
        data["cost"] = (
            weights["time"] * data["time"]
            + weights["traffic"] * data["traffic"] * 15
            + weights["risk"] * (1 - data["reliability"]) * 20
        )
    try:
        path = nx.astar_path(graph, start_node, destination_node, heuristic=lambda _a, _b: 0, weight="cost")
    except nx.NetworkXNoPath:
        return None
    return _route_summary(graph, path, weights, "Recommended")
