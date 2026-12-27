import json
from pathlib import Path

import jwt

from bookstack.config import get_settings


def test_registration_rules(client, student):
    body = {"email": "x@gmail.com", "name": "X", "password": "password123"}
    assert client.post("/auth/register", json=body).status_code == 422
    body["email"] = "Dup@vitstudent.ac.in"
    assert client.post("/auth/register", json=body).status_code == 201
    body["email"] = "dup@vitstudent.ac.in"
    assert client.post("/auth/register", json=body).status_code == 409
    body |= {"email": "long@vitstudent.ac.in", "password": "é" * 40}  # 80 bytes
    assert client.post("/auth/register", json=body).status_code == 422


def test_role_cannot_be_chosen_at_registration(client):
    r = client.post("/auth/register", json={
        "email": "a@vitstudent.ac.in", "name": "A", "password": "password123", "role": "staff"})
    assert r.json()["role"] == "student"


def test_auth_and_permissions(client, student, staff):
    assert client.get("/books").status_code == 401
    forged = jwt.encode({"sub": "1", "exp": 9999999999}, "wrong-secret-wrong-secret-wrong-secret", "HS256")
    assert client.get("/books", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    expired = jwt.encode({"sub": "1", "exp": 1}, get_settings().jwt_secret, "HS256")
    assert client.get("/books", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    me = student()
    assert client.get("/staff/stats", headers=me).status_code == 403
    assert client.post("/loans", headers=staff, json={"book_id": 1}).status_code == 403


def test_deactivated_student_loses_access_immediately(client, student, staff):
    me = student()
    user_id = client.get("/auth/me", headers=me).json()["id"]
    client.patch(f"/staff/users/{user_id}", headers=staff, json={"is_active": False})
    assert client.get("/auth/me", headers=me).status_code == 401


def test_search_filters_and_counts(client, student, staff, book):
    book(copies=2, title="Operating Systems")
    book(copies=0, title="100% Python")
    me = student()

    def titles(**params):
        return [b["title"] for b in client.get("/books", headers=me, params=params).json()["items"]]

    assert titles(q="operat") == ["Operating Systems"]
    assert titles(q="%") == ["100% Python"]  # wildcard is matched literally
    assert titles(available=True) == ["Operating Systems"]
    assert titles(available=False) == ["100% Python"]
    assert titles(department="scope") == ["100% Python", "Operating Systems"]
    item = client.get("/books", headers=me, params={"q": "operat"}).json()["items"][0]
    assert (item["total_copies"], item["available_copies"]) == (2, 2)


def test_catalogue_conflicts_and_validation(client, staff, student, book):
    bid = book()
    dup = client.get(f"/books/{bid}", headers=student()).json()
    r = client.post("/staff/books", headers=staff, json={k: dup[k] for k in ("isbn", "title", "author", "department")})
    assert r.status_code == 409
    barcode = client.get(f"/staff/books/{bid}/copies", headers=staff).json()[0]["barcode"]
    r = client.post(f"/staff/books/{bid}/copies", headers=staff, json={"barcodes": ["new", barcode]})
    assert r.status_code == 409
    assert len(client.get(f"/staff/books/{bid}/copies", headers=staff).json()) == 1  # all or nothing
    assert client.get("/books/99999999999", headers=staff).status_code == 422


def test_hold_produces_notification(client, student, book):
    client.post("/loans", headers=student(), json={"book_id": book()})
    files = list(Path(get_settings().local_outbox_dir).rglob("*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text())["subject"].startswith("Your book")
