import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
import app.main as app_main


@pytest.fixture(autouse=True, scope="session")
def isolate_lifespan_database(tmp_path_factory):
    """Keep pytest startup migrations and demo seeding isolated from backend/ers.db."""
    temp_dir = tmp_path_factory.mktemp("ers_lifespan")
    temp_db = temp_dir / "lifespan.db"
    original_url = settings.database_url
    original_session_local = app_main.SessionLocal

    temp_engine = create_engine(
        f"sqlite:///{temp_db}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    settings.database_url = f"sqlite:///{temp_db}"
    app_main.SessionLocal = sessionmaker(bind=temp_engine, autoflush=False, autocommit=False)
    try:
        yield
    finally:
        app_main.SessionLocal = original_session_local
        settings.database_url = original_url
        temp_engine.dispose()
