from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (Book, BookCopy, CopyStatus, Loan, LoanStatus, Role, User, WaitlistEntry, utcnow)
from ..schemas import (BookIn, BookOut, BookPatch, CopiesIn, CopyOut, CopyPatch, LoanOut, StatsOut,
                       UserOut, UserPatch)
from ..security import require_staff
from ..services import catalogue, circulation
from .common import loan_out
from .student import change

router = APIRouter(prefix="/staff", tags=["staff"], dependencies=[Depends(require_staff)])
Id = Annotated[int, Path(gt=0, le=2_147_483_647)]


@router.post("/books", status_code=201, response_model=BookOut)
def add_book(body: BookIn, db: Session = Depends(get_db)):
    book = Book(**body.model_dump())
    db.add(book)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "A book with this ISBN already exists")
    return catalogue.with_counts(db, [book])[0]


@router.patch("/books/{book_id}", response_model=BookOut)
def edit_book(book_id: Id, body: BookPatch, db: Session = Depends(get_db)):
    """Set is_archived to retire a title; history is kept, so books are never deleted."""
    def operation():
        book = circulation.lock_book(db, book_id)
        changes = body.model_dump(exclude_unset=True, exclude_none=True)
        if changes.get("is_archived"):
            if db.scalar(select(Loan.id).where(
                    Loan.book_id == book_id, Loan.status.in_(("requested", "borrowed"))).limit(1)):
                raise HTTPException(409, "This book has open loans")
            for entry in db.scalars(select(WaitlistEntry).where(WaitlistEntry.book_id == book_id)):
                circulation.notify(db, entry.user_id, "Waitlist cancelled",
                                   f"'{book.title}' has been withdrawn from the catalogue.")
                db.delete(entry)
        for key, value in changes.items():
            setattr(book, key, value)
        return book

    return catalogue.with_counts(db, [circulation.run_tx(db, operation)])[0]


@router.post("/books/{book_id}/copies", status_code=201, response_model=list[CopyOut])
def add_copies(book_id: Id, body: CopiesIn, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    def operation():
        book = circulation.lock_book(db, book_id)
        copies = [BookCopy(book_id=book_id, barcode=b) for b in body.barcodes]
        db.add_all(copies)
        try:
            db.flush()
        except IntegrityError:
            raise HTTPException(409, "Duplicate barcode; no copies were added")
        circulation.promote_waitlist(db, book)
        return copies

    return change(db, tasks, operation)


@router.get("/books/{book_id}/copies", response_model=list[CopyOut])
def list_copies(book_id: Id, db: Session = Depends(get_db)):
    return db.scalars(select(BookCopy).where(BookCopy.book_id == book_id).order_by(BookCopy.id)).all()


@router.patch("/copies/{copy_id}", response_model=CopyOut)
def set_copy_state(copy_id: Id, body: CopyPatch, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    def operation():
        book_id = db.scalar(select(BookCopy.book_id).where(BookCopy.id == copy_id))
        if book_id is None:
            raise HTTPException(404, "Copy not found")
        book = circulation.lock_book(db, book_id)
        copy = db.get(BookCopy, copy_id, populate_existing=True)
        if copy.status in (CopyStatus.HELD, CopyStatus.ON_LOAN):
            raise HTTPException(409, "Copy is held or on loan; close the loan first")
        copy.status = CopyStatus.WITHDRAWN if body.withdrawn else CopyStatus.AVAILABLE
        circulation.promote_waitlist(db, book)
        return copy

    return change(db, tasks, operation)


@router.get("/loans", response_model=list[LoanOut])
def list_loans(status: LoanStatus | None = None, user_id: int | None = Query(None, gt=0, le=2_147_483_647),
               barcode: str | None = Query(None, max_length=40), overdue: bool = False,
               limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=1_000_000),
               db: Session = Depends(get_db)):
    query = select(Loan)
    if status:
        query = query.where(Loan.status == status)
    if user_id:
        query = query.where(Loan.user_id == user_id)
    if barcode:
        query = query.where(Loan.copy.has(BookCopy.barcode == barcode))
    if overdue:
        query = query.where(Loan.status == LoanStatus.BORROWED, Loan.due_at < utcnow())
    query = query.order_by(Loan.requested_at.desc(), Loan.id.desc()).limit(limit).offset(offset)
    return [loan_out(loan) for loan in db.scalars(query)]


@router.post("/loans/{loan_id}/issue", response_model=LoanOut)
def issue(loan_id: Id, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    return loan_out(change(db, tasks, lambda: circulation.issue(db, loan_id)))


@router.post("/loans/{loan_id}/return", response_model=LoanOut)
def return_book(loan_id: Id, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    return loan_out(change(db, tasks, lambda: circulation.return_book(db, loan_id)))


@router.post("/loans/{loan_id}/pay-fine", response_model=LoanOut)
def pay_fine(loan_id: Id, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """Records a payment collected at the desk."""
    def operation():
        loan = circulation.lock_loan(db, loan_id)
        if loan.status != LoanStatus.RETURNED or loan.fine_amount == 0 or loan.fine_paid:
            raise HTTPException(409, "No payable fine on this loan")
        loan.fine_paid = True
        db.flush()
        circulation.promote_waitlist(db, loan.book)
        return loan

    return loan_out(change(db, tasks, operation))


@router.get("/users", response_model=list[UserOut])
def list_users(email: str | None = Query(None, max_length=254), limit: int = Query(50, ge=1, le=100),
               offset: int = Query(0, ge=0, le=1_000_000), db: Session = Depends(get_db)):
    query = select(User).order_by(User.id).limit(limit).offset(offset)
    if email:
        query = query.where(User.email == email.lower())
    return db.scalars(query).all()


@router.patch("/users/{user_id}", response_model=UserOut)
def set_user_state(user_id: Id, body: UserPatch, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if user.role == Role.STAFF:
        raise HTTPException(409, "Staff accounts are managed by an operator")
    user.is_active = body.is_active
    db.commit()
    return user


@router.get("/stats", response_model=StatsOut)
def stats(db: Session = Depends(get_db)):
    def count(model, *where):
        return db.scalar(select(func.count()).select_from(model).where(*where))

    return StatsOut(
        titles=count(Book, Book.is_archived.is_(False)),
        copies=count(BookCopy, BookCopy.status != CopyStatus.WITHDRAWN),
        pending_pickups=count(Loan, Loan.status == LoanStatus.REQUESTED),
        active_loans=count(Loan, Loan.status == LoanStatus.BORROWED),
        overdue_loans=count(Loan, Loan.status == LoanStatus.BORROWED, Loan.due_at < utcnow()),
        waiting=count(WaitlistEntry),
        unpaid_fines=db.scalar(select(func.coalesce(func.sum(Loan.fine_amount), 0))
                               .where(Loan.fine_paid.is_(False))),
    )
