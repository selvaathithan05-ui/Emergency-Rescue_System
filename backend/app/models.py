from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(30), default="operator")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Ambulance(Base):
    __tablename__ = "ambulances"
    __table_args__ = (
        Index(
            "uq_ambulances_driver_user_id",
            "driver_user_id",
            unique=True,
            sqlite_where=text("driver_user_id IS NOT NULL"),
            postgresql_where=text("driver_user_id IS NOT NULL"),
        ),
        Index("ix_ambulances_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    vehicle_number: Mapped[str] = mapped_column(String(30), unique=True)
    driver_name: Mapped[str] = mapped_column(String(120))
    driver_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(30), default="Available")
    node_id: Mapped[str] = mapped_column(String(50), default="central")
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_source: Mapped[str] = mapped_column(String(20), default="simulated")
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    driver_user: Mapped[User | None] = relationship()


class Emergency(Base):
    __tablename__ = "emergencies"
    __table_args__ = (
        Index(
            "uq_emergencies_active_ambulance",
            "ambulance_id",
            unique=True,
            sqlite_where=text("ambulance_id IS NOT NULL AND status NOT IN ('Completed', 'Cancelled')"),
            postgresql_where=text("ambulance_id IS NOT NULL AND status NOT IN ('Completed', 'Cancelled')"),
        ),
        Index("ix_emergencies_status", "status"),
        Index("ix_emergencies_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    category: Mapped[str] = mapped_column(String(100))
    priority: Mapped[str] = mapped_column(String(20), default="Medium")
    pickup_node: Mapped[str] = mapped_column(String(50))
    destination_node: Mapped[str] = mapped_column(String(50))
    pickup_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pickup_latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    pickup_longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    destination_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    destination_latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    destination_longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="Pending")
    ambulance_id: Mapped[int | None] = mapped_column(ForeignKey("ambulances.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ambulance: Mapped[Ambulance | None] = relationship()


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_status", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    incident_type: Mapped[str] = mapped_column(String(40))
    edge_id: Mapped[str | None] = mapped_column(String(50), index=True, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    severity: Mapped[int] = mapped_column(Integer, default=2)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="Reported")
    reported_by: Mapped[str] = mapped_column(String(120), default="Demo operator")
    source: Mapped[str] = mapped_column(String(40), default="user_report")
    external_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Journey(Base):
    __tablename__ = "journeys"
    __table_args__ = (Index("ix_journeys_emergency_id", "emergency_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    emergency_id: Mapped[int] = mapped_column(ForeignKey("emergencies.id"))
    route_name: Mapped[str] = mapped_column(String(50))
    node_path: Mapped[str] = mapped_column(Text)
    route_geometry: Mapped[str | None] = mapped_column(Text, nullable=True)
    route_mode: Mapped[str] = mapped_column(String(20), default="demo")
    provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    distance_km: Mapped[float] = mapped_column(Float)
    duration_minutes: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    category: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Hospital(Base):
    __tablename__ = "hospitals"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(40), default="OpenStreetMap")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
