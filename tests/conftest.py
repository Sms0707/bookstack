import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://bookstack:bookstack@localhost/bookstack_test")
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long"
os.environ.pop("NOTIFICATIONS_BUCKET", None)

import itertools

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from bookstack import admin
from bookstack.config import get_settings
from bookstack.db import get_engine
from bookstack.main import app
from bookstack.models import Base

counter = itertools.count(1)


@pytest.fixture(scope="session", autouse=True)
def schema():
    """Build the schema through the real migrations. THE TEST DATABASE IS WIPED."""
    assert str(get_engine().url.database).endswith("_test"), "refusing to wipe a non-test database"
    with get_engine().begin() as conn:
        conn.execute(text("drop schema public cascade; create schema public"))
    admin.migrate()


@pytest.fixture(autouse=True)
def clean(tmp_path):
    get_settings().local_outbox_dir = str(tmp_path / "outbox")
    with get_engine().begin() as conn:
        tables = ",".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(text(f"truncate {tables} restart identity cascade"))


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def db():
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


def login(client, email, password="password123"):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def staff(client):
    admin.create_staff("lib@vit.ac.in", "Librarian", "password123")
    return login(client, "lib@vit.ac.in")


@pytest.fixture
def student(client):
    def make():
        email = f"s{next(counter)}@vitstudent.ac.in"
        r = client.post("/auth/register", json={"email": email, "name": "S", "password": "password123"})
        assert r.status_code == 201, r.text
        return login(client, email)

    return make


@pytest.fixture
def book(client, staff):
    def make(copies=1, title="Data Structures"):
        n = next(counter)
        r = client.post("/staff/books", headers=staff, json={
            "isbn": f"978{n:010d}", "title": title, "author": "A. Author", "department": "SCOPE"})
        assert r.status_code == 201, r.text
        if copies:
            client.post(f"/staff/books/{r.json()['id']}/copies", headers=staff,
                        json={"barcodes": [f"B{n}-{i}" for i in range(copies)]})
        return r.json()["id"]

    return make
