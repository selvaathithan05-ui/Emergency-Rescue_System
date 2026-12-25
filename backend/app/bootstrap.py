import argparse
import sys

from sqlalchemy.orm import Session

from app.core.config import settings
from app.database import SessionLocal
from app.models import User
from app.security import hash_password, validate_password_bytes

DEFAULT_INSECURE_SECRET = "replace-this-demo-key-before-deployment"


def validate_production_settings() -> None:
    """Reject insecure default signing keys when running in production."""
    if settings.environment != "production":
        return
    if settings.secret_key == DEFAULT_INSECURE_SECRET or len(settings.secret_key.encode("utf-8")) < 32:
        raise RuntimeError("Production environment requires a SECRET_KEY of at least 32 UTF-8 bytes.")


def ensure_bootstrap_admin(
    db: Session,
    *,
    email: str,
    password: str,
    name: str = "System Administrator",
) -> User | None:
    """Create an initial admin account only when no admin exists and email is unused."""
    normalized_email = email.strip().lower()
    if not normalized_email or not password:
        return None
    if len(password) < 8:
        raise ValueError("Bootstrap admin password must be at least 8 characters long")
    validate_password_bytes(password)

    existing_admin = db.query(User).filter(User.role == "admin").first()
    if existing_admin is not None:
        return None

    existing_user = db.query(User).filter(User.email == normalized_email).first()
    if existing_user is not None:
        raise ValueError(f"Cannot bootstrap admin: email {normalized_email} already belongs to a non-admin user")

    admin_user = User(
        name=name.strip() or "System Administrator",
        email=normalized_email,
        password_hash=hash_password(password),
        role="admin",
    )
    db.add(admin_user)
    db.commit()
    db.refresh(admin_user)
    return admin_user


def bootstrap_admin_from_settings(db: Session) -> User | None:
    if not settings.bootstrap_admin_email.strip() and not settings.bootstrap_admin_password:
        return None
    if not settings.bootstrap_admin_email.strip() or not settings.bootstrap_admin_password:
        raise ValueError("Both BOOTSTRAP_ADMIN_EMAIL and BOOTSTRAP_ADMIN_PASSWORD must be set together")
    return ensure_bootstrap_admin(
        db,
        email=settings.bootstrap_admin_email,
        password=settings.bootstrap_admin_password,
        name=settings.bootstrap_admin_name,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap an initial ERS administrator user.")
    parser.add_argument("--email", default=settings.bootstrap_admin_email)
    parser.add_argument("--password", default=settings.bootstrap_admin_password)
    parser.add_argument("--name", default=settings.bootstrap_admin_name)
    args = parser.parse_args(argv)
    if not args.email or not args.password:
        print("Error: --email and --password (or BOOTSTRAP_ADMIN_EMAIL/PASSWORD) are required.", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        created = ensure_bootstrap_admin(db, email=args.email, password=args.password, name=args.name)
    if created is None:
        print("Administrator already exists; no changes made.")
    else:
        print(f"Bootstrapped administrator account id={created.id} email={created.email}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
