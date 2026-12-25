from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "ERS Emergency Route Intelligence System"
    api_prefix: str = "/api/v1"
    environment: Literal["development", "test", "production"] = "development"
    seed_demo_data_enabled: bool = True
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""
    bootstrap_admin_name: str = "System Administrator"
    database_url: str = "sqlite:///./ers.db"
    secret_key: str = "replace-this-demo-key-before-deployment"
    access_token_expire_minutes: int = 60
    cors_origins: str = "http://localhost:3000"
    route_improvement_threshold: float = Field(default=0.1, ge=0, le=1)
    route_recalc_min_interval_seconds: int = Field(default=60, ge=0)
    routing_provider: str = "osrm"
    osrm_base_url: str = "https://router.project-osrm.org"
    ors_api_key: str = ""
    tomtom_api_key: str = ""
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    geospatial_user_agent: str = "ERS-Emergency-Route-Intelligence/1.0"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


settings = Settings()
