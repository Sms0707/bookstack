from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from fastapi.testclient import TestClient

from bookstack.main import app
from bookstack.models import Loan, utcnow
from bookstack.services import maintenance


def borrow(client, who, book_id):
    return client.post("/loans", headers=who, json={"book_id": book_id})


def available(client, who, book_id):
    return client.get(f"/books/{book_id}", headers=who).json()["available_copies"]


def age(db, loan_id, **fields):
    loan = db.get(Loan, loan_id)
    for key, delta in fields.items():
        setattr(loan, key, utcnow() - delta)
    db.commit()


def test_full_lifecycle(client, student, staff, book):
    me, bid = student(), book()
    loan = borrow(client, me, bid).json()
    assert loan["status"] == "requested" and available(client, me, bid) == 0
    issued = client.post(f"/staff/loans/{loan['id']}/issue", headers=staff).json()
    assert issued["status"] == "borrowed" and issued["due_at"]
    returned = client.post(f"/staff/loans/{loan['id']}/return", headers=staff).json()
    assert returned["status"] == "returned" and returned["fine_amount"] == 0
    assert available(client, me, bid) == 1
    assert client.get("/me/loans", headers=me).json() == []
    assert len(client.get("/me/loans?scope=history", headers=me).json()) == 1
    assert client.post(f"/staff/loans/{loan['id']}/return", headers=staff).status_code == 409


def test_borrow_rules(client, student, book):
    me, first = student(), book(copies=2)
    assert borrow(client, me, first).status_code == 201
    assert borrow(client, me, first).status_code == 409  # same title twice
    assert borrow(client, me, book()).status_code == 201
    assert borrow(client, me, book()).status_code == 201
    assert "Limit" in borrow(client, me, book()).json()["detail"]
    assert borrow(client, me, 999999).status_code == 404


def test_last_copy_goes_to_exactly_one_student(student, book):
    bid = book(copies=1)
    students = [student() for _ in range(10)]
    with ThreadPoolExecutor(10) as pool:
        codes = list(pool.map(lambda s: borrow(TestClient(app), s, bid).status_code, students))
    assert sorted(codes) == [201] + [409] * 9


def test_loan_limit_holds_under_parallel_requests(student, book):
    me = student()
    books = [book() for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda b: borrow(TestClient(app), me, b).status_code, books))
    assert codes.count(201) == 3


def test_cannot_touch_someone_elses_loan(client, student, book):
    owner, other = student(), student()
    loan = borrow(client, owner, book()).json()
    assert client.post(f"/loans/{loan['id']}/cancel", headers=other).status_code == 404
    assert client.post(f"/loans/{loan['id']}/renew", headers=other).status_code == 404
    assert client.post(f"/loans/{loan['id']}/cancel", headers=owner).status_code == 200


def test_waitlist_is_fifo(client, student, staff, book):
    a, b, c, bid = student(), student(), student(), book()
    loan = borrow(client, a, bid).json()
    assert client.post(f"/books/{bid}/waitlist", headers=b).json()["position"] == 1
    assert client.post(f"/books/{bid}/waitlist", headers=c).json()["position"] == 2
    assert client.post(f"/books/{bid}/waitlist", headers=b).status_code == 409
    client.post(f"/loans/{loan['id']}/cancel", headers=a)
    assert client.get("/me/loans", headers=b).json()[0]["status"] == "requested"
    assert client.get("/me/loans", headers=c).json() == []
    assert client.get("/me/waitlist", headers=c).json()[0]["position"] == 1
    assert client.delete(f"/books/{bid}/waitlist", headers=c).status_code == 204


def test_waitlist_refused_when_copy_free(client, student, book):
    assert client.post(f"/books/{book()}/waitlist", headers=student()).status_code == 409


def test_uncollected_hold_expires_and_passes_on(client, db, student, staff, book):
    a, b, bid = student(), student(), book()
    loan = borrow(client, a, bid).json()
    client.post(f"/books/{bid}/waitlist", headers=b)
    age(db, loan["id"], pickup_by=timedelta(hours=1))
    assert client.post(f"/staff/loans/{loan['id']}/issue", headers=staff).status_code == 409
    assert maintenance.run_all(db)["expired_holds"] == 1
    assert client.get("/me/loans?scope=history", headers=a).json()[0]["status"] == "expired"
    assert len(client.get("/me/loans", headers=b).json()) == 1
    assert maintenance.run_all(db)["expired_holds"] == 0  # safe to run again


def test_overdue_fines_block_until_paid(client, db, student, staff, book):
    me = student()
    loan = borrow(client, me, book()).json()
    client.post(f"/staff/loans/{loan['id']}/issue", headers=staff)
    age(db, loan["id"], due_at=timedelta(days=29, hours=1))  # 30 days started = Rs 150
    current = client.get("/me/loans", headers=me).json()[0]
    assert current["is_overdue"] and current["fine_amount"] == 150
    assert "overdue" in borrow(client, me, book()).json()["detail"]
    assert client.post(f"/loans/{loan['id']}/renew", headers=me).status_code == 409
    assert client.post(f"/staff/loans/{loan['id']}/return", headers=staff).json()["fine_amount"] == 150
    other = book()
    assert "fines" in borrow(client, me, other).json()["detail"]
    assert client.post(f"/staff/loans/{loan['id']}/pay-fine", headers=staff).status_code == 200
    assert client.post(f"/staff/loans/{loan['id']}/pay-fine", headers=staff).status_code == 409
    assert borrow(client, me, other).status_code == 201


def test_renewal_rules(client, student, staff, book):
    me, waiter, bid = student(), student(), book()
    loan = borrow(client, me, bid).json()
    due = client.post(f"/staff/loans/{loan['id']}/issue", headers=staff).json()["due_at"]
    client.post(f"/books/{bid}/waitlist", headers=waiter)
    assert client.post(f"/loans/{loan['id']}/renew", headers=me).status_code == 409
    client.delete(f"/books/{bid}/waitlist", headers=waiter)
    assert client.post(f"/loans/{loan['id']}/renew", headers=me).json()["due_at"] > due
    assert client.post(f"/loans/{loan['id']}/renew", headers=me).status_code == 409


def test_due_reminder_sent_once(client, db, student, staff, book):
    loan = borrow(client, student(), book()).json()
    client.post(f"/staff/loans/{loan['id']}/issue", headers=staff)
    age(db, loan["id"], due_at=timedelta(days=-1))
    assert maintenance.run_all(db)["reminders"] == 1
    assert maintenance.run_all(db)["reminders"] == 0


def test_staff_cannot_remove_stock_in_use(client, student, staff, book):
    me, bid = student(), book()
    borrow(client, me, bid)
    copy = client.get(f"/staff/books/{bid}/copies", headers=staff).json()[0]
    assert client.patch(f"/staff/copies/{copy['id']}", headers=staff, json={"withdrawn": True}).status_code == 409
    assert client.patch(f"/staff/books/{bid}", headers=staff, json={"is_archived": True}).status_code == 409


def test_new_copy_serves_waitlist(client, student, staff, book):
    me, bid = student(), book(copies=0)
    client.post(f"/books/{bid}/waitlist", headers=me)
    client.post(f"/staff/books/{bid}/copies", headers=staff, json={"barcodes": ["NEW-1"]})
    assert client.get("/me/loans", headers=me).json()[0]["barcode"] == "NEW-1"


def test_refused_request_still_serves_the_queue(client, db, student, staff, book):
    blocked, other = student(), student()
    old = borrow(client, blocked, book()).json()
    client.post(f"/staff/loans/{old['id']}/issue", headers=staff)
    age(db, old["id"], due_at=timedelta(days=1))
    bid = book(copies=0)
    client.post(f"/books/{bid}/waitlist", headers=blocked)
    client.post(f"/staff/books/{bid}/copies", headers=staff, json={"barcodes": ["Q-1"]})
    assert client.get(f"/books/{bid}", headers=other).json()["available_copies"] == 1  # passed over
    client.post(f"/staff/loans/{old['id']}/return", headers=staff)  # eligible again, Rs 5 fine
    assert borrow(client, other, bid).status_code == 409  # the queue goes first
    assert client.get("/me/loans", headers=blocked).json()[0]["book_id"] == bid
