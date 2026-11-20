import numpy as np
from sklearn.ensemble import RandomForestRegressor


FEATURES = ["distance_km", "traffic_level", "time_of_day", "day_of_week", "incident_count", "road_type", "historical_average_minutes"]
ROAD_FACTORS = {"urban": 1.18, "arterial": 1.0, "highway": 0.82}


def _encoded(row):
    return [
        row["distance_km"],
        row["traffic_level"],
        row["time_of_day"],
        row["day_of_week"],
        row["incident_count"],
        ROAD_FACTORS[row["road_type"]],
        row["historical_average_minutes"],
    ]


def _train():
    rng = np.random.default_rng(2025)
    rows = []
    targets = []
    factors = list(ROAD_FACTORS.values())
    for _ in range(1600):
        distance = rng.uniform(0.5, 35)
        traffic = rng.uniform(0, 1)
        hour = int(rng.integers(0, 24))
        weekday = int(rng.integers(0, 7))
        incidents = int(rng.integers(0, 6))
        road_factor = factors[int(rng.integers(0, len(factors)))]
        average = distance * road_factor * 2.3
        peak = 1.0 if hour in {7, 8, 9, 17, 18, 19} else 0.0
        duration = average * (1 + traffic * 0.9 + peak * 0.25 + incidents * 0.08) + rng.normal(0, 1.2)
        rows.append([distance, traffic, hour, weekday, incidents, road_factor, average])
        targets.append(max(1, duration))
    return RandomForestRegressor(n_estimators=80, min_samples_leaf=2, random_state=2025, n_jobs=1).fit(rows, targets)


MODEL = _train()


def predict(payload):
    features = np.array([_encoded(payload)])
    prediction = float(MODEL.predict(features)[0])
    tree_values = np.array([tree.predict(features)[0] for tree in MODEL.estimators_])
    uncertainty = float(tree_values.std())
    return {
        "predicted_duration_minutes": round(prediction, 1),
        "uncertainty_minutes": round(uncertainty, 1),
        "range_minutes": [round(max(1, prediction - uncertainty), 1), round(prediction + uncertainty, 1)],
        "model": "RandomForestRegressor",
        "training_data": "synthetic, deterministic demo data; not real-world validated",
    }
