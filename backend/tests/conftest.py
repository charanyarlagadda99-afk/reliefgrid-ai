from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal, configure_database, dispose_database, init_db
from app.seed import seed_demo_scenario


@pytest.fixture()
def isolated_db():
    """Provide an isolated fresh SQLite DB per test function."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_reliefgrid.db"
        url = f"sqlite:///{db_path.as_posix()}"
        configure_database(url)
        init_db()
        db = SessionLocal()
        try:
            seed_demo_scenario(db, reset=True)
            yield db
        finally:
            db.close()
            dispose_database()


@pytest.fixture()
def api_client():
    """Provide a FastAPI TestClient wired to an isolated fresh SQLite DB."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_api_reliefgrid.db"
        url = f"sqlite:///{db_path.as_posix()}"
        os.environ["DATABASE_URL"] = url
        os.environ["GEMINI_API_KEY"] = ""
        get_settings.cache_clear()
        configure_database(url)
        from app.main import create_app

        app = create_app()
        try:
            with TestClient(app) as client:
                yield client
        finally:
            dispose_database()
            get_settings.cache_clear()
