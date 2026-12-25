from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import train_test_split

MODEL_DIR = Path(__file__).resolve().parent / "artifacts"
MODEL_PATH = MODEL_DIR / "eta_model.joblib"

FEATURES = [
    "distance_km",
    "traffic_level",
    "time_of_day",
    "day_of_week",
    "incident_count",
    "road_factor",
]

ROAD_FACTORS = {"urban": 1.18, "arterial": 1.0, "highway": 0.82}
ROAD_FREE_FLOW_KMH = {"urban": 28.0, "arterial": 36.0, "highway": 50.0}
ROAD_TYPE_BY_FACTOR = {value: key for key, value in ROAD_FACTORS.items()}

DATASET_SOURCE = "synthetic_demo_data"
DATASET_DESCRIPTION = (
    "Synthetic dispatch dataset calibrated to Madurai demo road speeds (25-50 km/h); "
    "not real-world traffic telemetry."
)

_CACHED_BUNDLE: dict[str, Any] | None = None


def _encode_features(row: dict[str, Any]) -> list[float]:
    road_type = row.get("road_type", "urban")
    if road_type not in ROAD_FACTORS:
        raise ValueError(f"Unsupported road_type: {road_type}")
    return [
        float(row["distance_km"]),
        float(row["traffic_level"]),
        float(row["time_of_day"]),
        float(row["day_of_week"]),
        float(row["incident_count"]),
        float(ROAD_FACTORS[road_type]),
    ]


def baseline_predict_minutes(distance_km: float, road_type: str = "urban") -> float:
    """Simple free-flow distance/speed baseline without congestion or incident modeling."""
    speed = ROAD_FREE_FLOW_KMH.get(road_type, ROAD_FREE_FLOW_KMH["urban"])
    return max(1.0, (float(distance_km) / speed) * 60.0)


def fallback_predict(payload: dict[str, Any], *, reason: str = "model_unavailable") -> dict[str, Any]:
    """Deterministic heuristic ETA used when the persisted ML artifact is unavailable."""
    distance_km = float(payload["distance_km"])
    traffic_level = float(payload.get("traffic_level", 0.15))
    incident_count = int(payload.get("incident_count", 0))
    road_type = payload.get("road_type", "urban")

    base_minutes = baseline_predict_minutes(distance_km, road_type)
    estimated = max(1.0, base_minutes * (1.0 + 0.55 * traffic_level + 0.08 * incident_count))
    spread = max(0.5, round(estimated * 0.15, 1))
    return {
        "predicted_duration_minutes": round(estimated, 1),
        "uncertainty_minutes": spread,
        "range_minutes": [round(max(1.0, estimated - spread), 1), round(estimated + spread, 1)],
        "baseline_duration_minutes": round(base_minutes, 1),
        "prediction_source": "fallback_heuristic",
        "fallback_reason": reason,
        "model": "DeterministicSpeedHeuristic",
        "training_data": DATASET_SOURCE,
        "training_data_description": DATASET_DESCRIPTION,
        "evaluation": None,
    }


def generate_synthetic_dataset(n_samples: int = 2500, seed: int = 2025) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Generate synthetic emergency travel-time samples explicitly marked as demo data."""
    rng = np.random.default_rng(seed)
    road_types = list(ROAD_FACTORS.keys())
    rows: list[list[float]] = []
    targets: list[float] = []
    selected_roads: list[str] = []

    for _ in range(n_samples):
        distance = float(rng.uniform(0.4, 35.0))
        road_type = road_types[int(rng.integers(0, len(road_types)))]
        road_factor = ROAD_FACTORS[road_type]
        speed_kmh = ROAD_FREE_FLOW_KMH[road_type]
        hour = int(rng.integers(0, 24))
        weekday = int(rng.integers(0, 7))
        is_weekend = weekday >= 5

        if not is_weekend and hour in {8, 9, 10, 17, 18, 19}:
            traffic_mean = 0.62 if road_type != "highway" else 0.42
        elif hour in {0, 1, 2, 3, 4, 5}:
            traffic_mean = 0.10
        else:
            traffic_mean = 0.28
        traffic = float(np.clip(rng.normal(traffic_mean, 0.18), 0.0, 1.0))
        incidents = int(rng.choice([0, 0, 0, 1, 1, 2, 3, 4, 5], p=[0.42, 0.14, 0.08, 0.14, 0.06, 0.07, 0.04, 0.03, 0.02]))

        base_minutes = (distance / speed_kmh) * 60.0
        peak_factor = (
            0.28 if (not is_weekend and hour in {8, 9, 10, 17, 18, 19})
            else (0.12 if hour in {7, 11, 16, 20} else 0.0)
        )
        congestion_factor = 1.0 + 0.85 * (traffic ** 1.15) + peak_factor + 0.09 * incidents
        intersection_overhead = 0.6 + 0.15 * np.sqrt(distance) * road_factor
        noise = float(rng.normal(0.0, 0.45 + 0.04 * base_minutes))
        duration = max(1.0, base_minutes * congestion_factor + intersection_overhead + noise)

        rows.append([distance, traffic, float(hour), float(weekday), float(incidents), road_factor])
        targets.append(duration)
        selected_roads.append(road_type)

    return np.array(rows, dtype=float), np.array(targets, dtype=float), selected_roads


def train_and_evaluate(n_samples: int = 2500, seed: int = 2025) -> dict[str, Any]:
    """Train RandomForestRegressor on split synthetic data and evaluate against baseline."""
    X, y, road_types = generate_synthetic_dataset(n_samples=n_samples, seed=seed)
    X_train, X_test, y_train, y_test, _roads_train, roads_test = train_test_split(
        X, y, road_types, test_size=0.2, random_state=seed
    )

    model = RandomForestRegressor(
        n_estimators=60,
        max_depth=12,
        min_samples_leaf=4,
        random_state=seed,
        n_jobs=1,
    )
    model.fit(X_train, y_train)

    y_pred = model.predict(X_test)
    baseline_pred = np.array(
        [baseline_predict_minutes(dist, road_type) for dist, road_type in zip(X_test[:, 0], roads_test)],
        dtype=float,
    )

    metrics = {
        "mae_minutes": round(float(mean_absolute_error(y_test, y_pred)), 2),
        "rmse_minutes": round(float(root_mean_squared_error(y_test, y_pred)), 2),
        "r2": round(float(r2_score(y_test, y_pred)), 4),
        "baseline_name": "FreeFlowSpeedBaseline",
        "baseline_mae_minutes": round(float(mean_absolute_error(y_test, baseline_pred)), 2),
        "baseline_rmse_minutes": round(float(root_mean_squared_error(y_test, baseline_pred)), 2),
        "train_samples": int(len(X_train)),
        "test_samples": int(len(X_test)),
    }

    return {
        "model": model,
        "features": FEATURES,
        "metrics": metrics,
        "dataset_source": DATASET_SOURCE,
        "dataset_description": DATASET_DESCRIPTION,
        "version": "2.0.0",
    }


def save_model_bundle(bundle: dict[str, Any], path: Path = MODEL_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, path, compress=3)
    return path


def load_model_bundle(path: Path = MODEL_PATH, *, train_if_missing: bool = True) -> dict[str, Any] | None:
    global _CACHED_BUNDLE
    if path == MODEL_PATH and _CACHED_BUNDLE is not None:
        return _CACHED_BUNDLE

    if path.exists():
        try:
            loaded = joblib.load(path)
            if isinstance(loaded, dict) and "model" in loaded and "metrics" in loaded:
                if path == MODEL_PATH:
                    _CACHED_BUNDLE = loaded
                return loaded
        except Exception:
            if not train_if_missing:
                return None

    if not train_if_missing:
        return None

    bundle = train_and_evaluate()
    save_model_bundle(bundle, path)
    if path == MODEL_PATH:
        _CACHED_BUNDLE = bundle
    return bundle


def reset_cached_bundle() -> None:
    global _CACHED_BUNDLE
    _CACHED_BUNDLE = None


def predict(payload: dict[str, Any], *, model_path: Path = MODEL_PATH, allow_train: bool = True) -> dict[str, Any]:
    """Predict ambulance travel time using the persisted ML model with deterministic fallback."""
    try:
        distance_km = float(payload["distance_km"])
        if not np.isfinite(distance_km) or distance_km <= 0:
            raise ValueError("distance_km must be positive")
        road_type = payload.get("road_type", "urban")
        encoded = np.array([_encode_features(payload)], dtype=float)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid prediction input: {exc}") from exc

    bundle = load_model_bundle(model_path, train_if_missing=allow_train)
    if bundle is None:
        return fallback_predict(payload, reason="persisted_model_unavailable")

    try:
        model = bundle["model"]
        prediction = float(model.predict(encoded)[0])
        tree_values = np.array([tree.predict(encoded)[0] for tree in model.estimators_], dtype=float)
        uncertainty = float(tree_values.std())
        baseline_minutes = baseline_predict_minutes(distance_km, road_type)
        return {
            "predicted_duration_minutes": round(max(1.0, prediction), 1),
            "uncertainty_minutes": round(uncertainty, 1),
            "range_minutes": [
                round(max(1.0, prediction - uncertainty), 1),
                round(max(1.0, prediction + uncertainty), 1),
            ],
            "baseline_duration_minutes": round(baseline_minutes, 1),
            "prediction_source": "ml_model",
            "model": type(model).__name__,
            "training_data": bundle.get("dataset_source", DATASET_SOURCE),
            "training_data_description": bundle.get("dataset_description", DATASET_DESCRIPTION),
            "evaluation": bundle.get("metrics"),
        }
    except Exception:
        return fallback_predict(payload, reason="ml_inference_error")


if __name__ == "__main__":
    trained = train_and_evaluate()
    saved_path = save_model_bundle(trained)
    print(f"Saved ETA model artifact to {saved_path} ({saved_path.stat().st_size} bytes)")
    print("Evaluation metrics:", trained["metrics"])
