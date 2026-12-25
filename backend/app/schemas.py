from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.security import MAX_PASSWORD_BYTES


def _normalize_and_validate_email(value: str) -> str:
    email = value.strip().lower()
    if not email or len(email) > 255 or any(ch.isspace() for ch in email) or email.count("@") != 1:
        raise ValueError("Enter a valid email address")
    local, domain = email.split("@", 1)
    if not local or not domain or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise ValueError("Enter a valid email address")
    return email


def _validate_password_length(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must not exceed {MAX_PASSWORD_BYTES} UTF-8 bytes")
    return value


class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str
    password: str = Field(min_length=8)
    model_config = ConfigDict(extra="forbid")

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        return _validate_password_length(value)


class AdminUserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str
    password: str = Field(min_length=8)
    role: Literal["admin", "operator", "driver", "viewer"]
    model_config = ConfigDict(extra="forbid")

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        return _validate_password_length(value)


class AmbulanceCreate(BaseModel):
    vehicle_number: str = Field(min_length=1, max_length=30)
    driver_name: str = Field(min_length=1, max_length=120)
    driver_user_id: int | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    id: int
    name: str
    email: str
    role: str
    model_config = ConfigDict(from_attributes=True)


class EmergencyCreate(BaseModel):
    category: str = Field(min_length=1, max_length=100)
    priority: Literal["Critical", "High", "Medium", "Low"] = "Medium"
    pickup_node: str | None = None
    destination_node: str | None = None
    pickup_label: str | None = Field(default=None, max_length=255)
    pickup_latitude: float | None = Field(default=None, ge=-90, le=90)
    pickup_longitude: float | None = Field(default=None, ge=-180, le=180)
    destination_label: str | None = Field(default=None, max_length=255)
    destination_latitude: float | None = Field(default=None, ge=-90, le=90)
    destination_longitude: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def validate_pickup_and_destination(self):
        if (self.pickup_latitude is None) != (self.pickup_longitude is None):
            raise ValueError("Pickup latitude and longitude must be provided together")
        if (self.destination_latitude is None) != (self.destination_longitude is None):
            raise ValueError("Destination latitude and longitude must be provided together")
        if not self.pickup_node and self.pickup_latitude is None:
            raise ValueError("Provide a pickup node or pickup coordinates")
        if not self.destination_node and self.destination_latitude is None:
            raise ValueError("Provide a destination node or destination coordinates")
        return self


class Assignment(BaseModel):
    ambulance_id: int


class IncidentCreate(BaseModel):
    incident_type: Literal["Accident", "Closure", "Traffic", "Construction", "Flooding", "Obstruction"]
    edge_id: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    severity: int = Field(default=2, ge=1, le=5)
    description: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_location(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Incident latitude and longitude must be provided together")
        if self.edge_id is None and self.latitude is None:
            raise ValueError("Provide a road edge or incident coordinates")
        return self


class PlaceSearch(BaseModel):
    query: str = Field(min_length=3, max_length=200)


class HospitalSearch(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_km: float = Field(default=15, gt=0, le=50)


class GeoRouteRequest(BaseModel):
    start_latitude: float = Field(ge=-90, le=90)
    start_longitude: float = Field(ge=-180, le=180)
    destination_latitude: float = Field(ge=-90, le=90)
    destination_longitude: float = Field(ge=-180, le=180)
    priority: Literal["Critical", "High", "Medium", "Low"] = "High"
    emergency_id: int | None = None


class RouteRequest(BaseModel):
    start_node: str
    destination_node: str
    priority: Literal["Critical", "High", "Medium", "Low"] = "High"
    emergency_id: int | None = None


class LocationUpdate(BaseModel):
    node_id: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    source: Literal["simulated", "gps"] = "simulated"

    @model_validator(mode="after")
    def validate_location(self):
        if self.source == "gps" and (self.latitude is None or self.longitude is None):
            raise ValueError("GPS updates require latitude and longitude")
        if self.source == "simulated" and not self.node_id:
            raise ValueError("Simulated updates require a demo node")
        return self


class TravelTimeRequest(BaseModel):
    distance_km: float = Field(gt=0, le=500)
    traffic_level: float = Field(ge=0, le=1)
    time_of_day: int = Field(ge=0, le=23)
    day_of_week: int = Field(ge=0, le=6)
    incident_count: int = Field(ge=0, le=100)
    road_type: Literal["urban", "arterial", "highway"] = "urban"
    historical_average_minutes: float | None = Field(default=None, gt=0, le=600)


class EmergencyStatus(BaseModel):
    status: Literal["Dispatched", "En Route to Pickup", "Patient Picked Up", "En Route to Hospital", "Completed", "Cancelled"]


class EmergencyOut(BaseModel):
    id: int
    reference: str
    category: str
    priority: str
    pickup_node: str
    destination_node: str
    pickup_label: str | None
    pickup_latitude: float | None
    pickup_longitude: float | None
    destination_label: str | None
    destination_latitude: float | None
    destination_longitude: float | None
    status: str
    ambulance_id: int | None
    created_at: datetime
    eta_minutes: float | None = None
    eta_range_minutes: list[float] | None = None
    eta_source: str | None = None
    eta_distance_km: float | None = None
    eta_leg: str | None = None
    eta_training_data: str | None = None
    model_config = ConfigDict(from_attributes=True)


class IncidentOut(BaseModel):
    id: int
    incident_type: str
    edge_id: str
    latitude: float | None
    longitude: float | None
    severity: int
    description: str
    status: str
    source: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)
