from fastapi import HTTPException
from sqlalchemy import exists, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Ambulance, Emergency, Notification, User

CLOSED_EMERGENCY_STATUSES = frozenset({"Completed", "Cancelled"})

EMERGENCY_TRANSITIONS: dict[str, frozenset[str]] = {
    "Pending": frozenset({"Cancelled"}),
    "Ambulance Assigned": frozenset({"Dispatched", "En Route to Pickup", "Cancelled"}),
    "Dispatched": frozenset({"En Route to Pickup", "Patient Picked Up", "Cancelled"}),
    "En Route to Pickup": frozenset({"Patient Picked Up", "Cancelled"}),
    "Patient Picked Up": frozenset({"En Route to Hospital", "Completed", "Cancelled"}),
    "En Route to Hospital": frozenset({"Completed", "Cancelled"}),
    "Completed": frozenset(),
    "Cancelled": frozenset(),
}

AMBULANCE_TRANSITIONS: dict[str, frozenset[str]] = {
    "Available": frozenset({"Assigned"}),
    "Assigned": frozenset({"En Route", "Available"}),
    "En Route": frozenset({"Transporting Patient", "Available"}),
    "Transporting Patient": frozenset({"Available"}),
}

EMERGENCY_TO_AMBULANCE_STATUS: dict[str, str] = {
    "Ambulance Assigned": "Assigned",
    "Dispatched": "En Route",
    "En Route to Pickup": "En Route",
    "Patient Picked Up": "Transporting Patient",
    "En Route to Hospital": "Transporting Patient",
    "Completed": "Available",
    "Cancelled": "Available",
}


def _begin_write_transaction(db: Session) -> None:
    """Release any implicit read snapshot and acquire an immediate write lock on SQLite."""
    db.rollback()
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))


def assign_ambulance_atomic(db: Session, *, emergency_id: int, ambulance_id: int) -> tuple[Emergency, Ambulance]:
    """Atomically assign an available ambulance to a pending emergency."""
    _begin_write_transaction(db)
    try:
        emergency = db.get(Emergency, emergency_id)
        ambulance = db.get(Ambulance, ambulance_id)
        if emergency is None or ambulance is None:
            db.rollback()
            raise HTTPException(404, "Emergency or ambulance not found")
        if emergency.status in CLOSED_EMERGENCY_STATUSES:
            db.rollback()
            raise HTTPException(409, "Emergency is already closed")
        if emergency.ambulance_id is not None or emergency.status != "Pending":
            db.rollback()
            raise HTTPException(409, "Emergency already has an assigned ambulance or is not pending assignment")
        if ambulance.status != "Available":
            db.rollback()
            raise HTTPException(409, "Ambulance is not available")

        amb_res = db.execute(
            update(Ambulance)
            .where(
                Ambulance.id == ambulance_id,
                Ambulance.status == "Available",
                ~exists().where(
                    Emergency.ambulance_id == ambulance_id,
                    Emergency.status.notin_(CLOSED_EMERGENCY_STATUSES),
                ),
            )
            .values(status="Assigned")
            .execution_options(synchronize_session=False)
        )
        if amb_res.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Ambulance is not available or is already assigned to an active emergency")

        em_res = db.execute(
            update(Emergency)
            .where(
                Emergency.id == emergency_id,
                Emergency.ambulance_id.is_(None),
                Emergency.status == "Pending",
            )
            .values(ambulance_id=ambulance_id, status="Ambulance Assigned")
            .execution_options(synchronize_session=False)
        )
        if em_res.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Emergency already has an assigned ambulance or is not pending assignment")

        db.add(Notification(category="assignment", message=f"{ambulance.vehicle_number} assigned to {emergency.reference}"))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Ambulance assignment conflict") from exc

    db.expire_all()
    return db.get(Emergency, emergency_id), db.get(Ambulance, ambulance_id)


def transition_emergency_status(
    db: Session,
    *,
    emergency_id: int,
    new_status: str,
    actor: User,
    driver_ambulance: Ambulance | None,
) -> Emergency:
    """Validate and atomically synchronize emergency and ambulance state transitions."""
    _begin_write_transaction(db)
    try:
        emergency = db.get(Emergency, emergency_id)
        if emergency is None:
            db.rollback()
            raise HTTPException(404, "Emergency not found")

        if actor.role == "driver":
            if driver_ambulance is None or emergency.ambulance_id != driver_ambulance.id:
                db.rollback()
                raise HTTPException(403, "This emergency is not assigned to your ambulance")
        elif actor.role not in {"admin", "operator"}:
            db.rollback()
            raise HTTPException(403, "Insufficient role permissions")

        current_status = emergency.status
        if current_status in CLOSED_EMERGENCY_STATUSES:
            db.rollback()
            raise HTTPException(409, "Emergency is already closed")

        allowed_next = EMERGENCY_TRANSITIONS.get(current_status, frozenset())
        if new_status not in allowed_next:
            db.rollback()
            raise HTTPException(409, f"Invalid emergency status transition from '{current_status}' to '{new_status}'")

        target_amb_status = EMERGENCY_TO_AMBULANCE_STATUS[new_status]
        if emergency.ambulance_id is None:
            if new_status != "Cancelled":
                db.rollback()
                raise HTTPException(409, "Cannot progress an unassigned emergency without an ambulance")
        else:
            ambulance = db.get(Ambulance, emergency.ambulance_id)
            if ambulance is None:
                db.rollback()
                raise HTTPException(409, "Assigned ambulance record not found")
            current_amb_status = ambulance.status
            if current_amb_status != target_amb_status:
                if target_amb_status not in AMBULANCE_TRANSITIONS.get(current_amb_status, frozenset()):
                    db.rollback()
                    raise HTTPException(
                        409,
                        f"Invalid ambulance status transition from '{current_amb_status}' to '{target_amb_status}'",
                    )
                amb_res = db.execute(
                    update(Ambulance)
                    .where(Ambulance.id == ambulance.id, Ambulance.status == current_amb_status)
                    .values(status=target_amb_status)
                    .execution_options(synchronize_session=False)
                )
                if amb_res.rowcount != 1:
                    db.rollback()
                    raise HTTPException(409, "Ambulance status changed concurrently; retry")

        em_res = db.execute(
            update(Emergency)
            .where(Emergency.id == emergency.id, Emergency.status == current_status)
            .values(status=new_status)
            .execution_options(synchronize_session=False)
        )
        if em_res.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Emergency status changed concurrently; retry")

        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Emergency state transition conflict") from exc

    db.expire_all()
    return db.get(Emergency, emergency_id)
