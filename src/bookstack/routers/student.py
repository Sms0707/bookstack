from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import OPEN_LOAN, Loan, User, WaitlistEntry
from ..schemas import LoanIn, LoanOut, WaitlistOut
from ..security import require_student
from ..services import circulation
from ..services.notifications import flush_outbox
from .common import loan_out

router = APIRouter(tags=["student"])
Id = Annotated[int, Path(gt=0, le=2_147_483_647)]


def change(db: Session, tasks: BackgroundTasks, operation):
    result = circulation.run_tx(db, operation)
    tasks.add_task(flush_outbox, db)
    return result


@router.post("/loans", status_code=201, response_model=LoanOut)
def borrow(body: LoanIn, tasks: BackgroundTasks, user: User = Depends(require_student),
           db: Session = Depends(get_db)):
    """Holds a copy. Collect it at the desk within the pickup window."""
    loan = change(db, tasks, lambda: circulation.request_book(db, user.id, body.book_id))
    if loan is None:
        raise HTTPException(409, "No copy available; you can join the waitlist")
    return loan_out(loan)


@router.get("/me/loans", response_model=list[LoanOut])
def my_loans(scope: Literal["current", "history", "all"] = "current",
             limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=1_000_000),
             user: User = Depends(require_student), db: Session = Depends(get_db)):
    query = select(Loan).where(Loan.user_id == user.id)
    if scope == "current":
        query = query.where(Loan.status.in_(OPEN_LOAN))
    elif scope == "history":
        query = query.where(Loan.status.not_in(OPEN_LOAN))
    query = query.order_by(Loan.requested_at.desc(), Loan.id.desc()).limit(limit).offset(offset)
    return [loan_out(loan) for loan in db.scalars(query)]


@router.post("/loans/{loan_id}/cancel", response_model=LoanOut)
def cancel(loan_id: Id, tasks: BackgroundTasks, user: User = Depends(require_student),
           db: Session = Depends(get_db)):
    return loan_out(change(db, tasks, lambda: circulation.cancel(db, loan_id, user.id)))


@router.post("/loans/{loan_id}/renew", response_model=LoanOut)
def renew(loan_id: Id, tasks: BackgroundTasks, user: User = Depends(require_student),
          db: Session = Depends(get_db)):
    return loan_out(change(db, tasks, lambda: circulation.renew(db, loan_id, user.id)))


def waitlist_out(db: Session, entry: WaitlistEntry) -> WaitlistOut:
    return WaitlistOut(book_id=entry.book_id, book_title=entry.book.title,
                       position=circulation.queue_position(db, entry), created_at=entry.created_at)


@router.post("/books/{book_id}/waitlist", status_code=201, response_model=WaitlistOut)
def join(book_id: Id, user: User = Depends(require_student), db: Session = Depends(get_db)):
    entry = circulation.run_tx(db, lambda: circulation.join_waitlist(db, user.id, book_id))
    return waitlist_out(db, entry)


@router.delete("/books/{book_id}/waitlist", status_code=204)
def leave(book_id: Id, user: User = Depends(require_student), db: Session = Depends(get_db)):
    def operation():
        circulation.lock_book(db, book_id)
        if not db.scalar(select(WaitlistEntry.id).where(
                WaitlistEntry.user_id == user.id, WaitlistEntry.book_id == book_id)):
            raise HTTPException(404, "You are not on this waitlist")
        circulation.remove_from_waitlist(db, user.id, book_id)

    circulation.run_tx(db, operation)


@router.get("/me/waitlist", response_model=list[WaitlistOut])
def my_waitlist(user: User = Depends(require_student), db: Session = Depends(get_db)):
    entries = db.scalars(select(WaitlistEntry).where(WaitlistEntry.user_id == user.id)
                         .order_by(WaitlistEntry.id)).all()
    return [waitlist_out(db, e) for e in entries]
