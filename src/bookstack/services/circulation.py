"""All borrowing rules live here.

Locking protocol: lock the BOOK row first, then the USER row. The book lock serialises
every change to that title's copies and queue; the user lock makes per-student limits
safe when one student borrows two different titles at once.
"""
import math
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (OPEN_LOAN, Book, BookCopy, CopyStatus, Loan, LoanStatus, Notification, User,
                      WaitlistEntry, utcnow)


def run_tx(db: Session, operation):
    """Run operation and commit. Retries if PostgreSQL aborts us to break a deadlock."""
    for attempt in range(3):
        try:
            result = operation()
            db.commit()
            return result
        except OperationalError as exc:
            db.rollback()
            if getattr(exc.orig, "sqlstate", None) != "40P01" or attempt == 2:
                raise
        except Exception:
            db.rollback()
            raise


def lock_book(db: Session, book_id: int) -> Book:
    book = db.scalar(select(Book).where(Book.id == book_id).with_for_update()
                     .execution_options(populate_existing=True))
    if book is None:
        raise HTTPException(404, "Book not found")
    return book


def lock_user(db: Session, user_id: int) -> User:
    return db.scalar(select(User).where(User.id == user_id).with_for_update()
                     .execution_options(populate_existing=True))


def lock_loan(db: Session, loan_id: int, owner_id: int | None = None) -> Loan:
    book_id = db.scalar(select(Loan.book_id).where(Loan.id == loan_id))
    if book_id is None:
        raise HTTPException(404, "Loan not found")
    lock_book(db, book_id)
    loan = db.scalar(select(Loan).where(Loan.id == loan_id).with_for_update(of=Loan)
                     .execution_options(populate_existing=True))
    # 404 rather than 403, so students cannot probe which loan ids exist.
    if owner_id is not None and loan.user_id != owner_id:
        raise HTTPException(404, "Loan not found")
    return loan


def fine_for(due_at: datetime, at: datetime) -> int:
    late = (at - due_at).total_seconds()
    return math.ceil(late / 86400) * get_settings().fine_per_day if late > 0 else 0


def is_overdue(loan: Loan) -> bool:
    return loan.status == LoanStatus.BORROWED and loan.due_at < utcnow()


def outstanding_fines(db: Session, user_id: int) -> int:
    """Unpaid fines on returned books plus what is accruing on overdue ones."""
    unpaid = db.scalar(select(func.coalesce(func.sum(Loan.fine_amount), 0))
                       .where(Loan.user_id == user_id, Loan.fine_paid.is_(False)))
    overdue = db.scalars(select(Loan.due_at).where(
        Loan.user_id == user_id, Loan.status == LoanStatus.BORROWED, Loan.due_at < utcnow()))
    return unpaid + sum(fine_for(due, utcnow()) for due in overdue)


def block_reason(db: Session, user: User) -> str | None:
    settings = get_settings()
    if not user.is_active:
        return "Account is deactivated"
    open_count = db.scalar(select(func.count()).select_from(Loan)
                           .where(Loan.user_id == user.id, Loan.status.in_(OPEN_LOAN)))
    if open_count >= settings.max_active_loans:
        return f"Limit of {settings.max_active_loans} active loans reached"
    if db.scalar(select(Loan.id).where(Loan.user_id == user.id, Loan.status == LoanStatus.BORROWED,
                                       Loan.due_at < utcnow()).limit(1)):
        return "Return your overdue books first"
    if outstanding_fines(db, user.id) >= settings.fine_block_threshold:
        return "Unpaid fines are at or above the borrowing limit"
    return None


def has_open_loan(db: Session, user_id: int, book_id: int) -> bool:
    return db.scalar(select(Loan.id).where(
        Loan.user_id == user_id, Loan.book_id == book_id, Loan.status.in_(OPEN_LOAN))) is not None


def free_copy(db: Session, book_id: int) -> BookCopy | None:
    return db.scalar(select(BookCopy).where(
        BookCopy.book_id == book_id, BookCopy.status == CopyStatus.AVAILABLE)
        .order_by(BookCopy.id).limit(1).execution_options(populate_existing=True))


def notify(db: Session, user_id: int, subject: str, body: str) -> None:
    db.add(Notification(user_id=user_id, subject=subject, body=body))


def _hold(db: Session, user_id: int, book: Book, copy: BookCopy) -> Loan:
    pickup_by = utcnow() + timedelta(hours=get_settings().pickup_window_hours)
    copy.status = CopyStatus.HELD
    loan = Loan(user_id=user_id, book=book, copy=copy, status=LoanStatus.REQUESTED, pickup_by=pickup_by)
    db.add(loan)
    notify(db, user_id, "Your book is ready for pickup",
           f"'{book.title}' is held for you until {pickup_by:%d %b %Y %H:%M} UTC.")
    db.flush()
    return loan


def request_book(db: Session, user_id: int, book_id: int) -> Loan | None:
    """Returns None when no copy is left. The caller turns that into an error after
    committing, so that waitlist promotions made on the way are not rolled back."""
    book = lock_book(db, book_id)
    user = lock_user(db, user_id)
    if book.is_archived:
        raise HTTPException(404, "Book not found")
    if has_open_loan(db, user.id, book.id):
        raise HTTPException(409, "You already have this book")
    if reason := block_reason(db, user):
        raise HTTPException(409, reason)
    promote_waitlist(db, book)  # people already queued go first
    if has_open_loan(db, user.id, book.id):  # the caller was at the head of the queue
        return db.scalar(select(Loan).where(
            Loan.user_id == user.id, Loan.book_id == book.id, Loan.status.in_(OPEN_LOAN)))
    copy = free_copy(db, book.id)
    if copy is None:
        return None
    loan = _hold(db, user.id, book, copy)
    remove_from_waitlist(db, user.id, book.id)
    return loan


def remove_from_waitlist(db: Session, user_id: int, book_id: int) -> None:
    entry = db.scalar(select(WaitlistEntry).where(
        WaitlistEntry.user_id == user_id, WaitlistEntry.book_id == book_id))
    if entry:
        db.delete(entry)
        db.flush()


def promote_waitlist(db: Session, book: Book) -> None:
    """Give free copies to waiting students in FIFO order. Caller holds the book lock.

    A student who is currently blocked keeps their place and is passed over.
    """
    if book.is_archived:
        return
    db.flush()
    entries = db.scalars(select(WaitlistEntry).where(WaitlistEntry.book_id == book.id)
                         .order_by(WaitlistEntry.id)).unique().all()
    for entry in entries:
        copy = free_copy(db, book.id)
        if copy is None:
            return
        user = lock_user(db, entry.user_id)
        if block_reason(db, user) or has_open_loan(db, user.id, book.id):
            continue
        _hold(db, user.id, book, copy)
        db.delete(entry)
        db.flush()


def _release(db: Session, loan: Loan, status: LoanStatus) -> None:
    loan.status = status
    loan.copy.status = CopyStatus.AVAILABLE
    promote_waitlist(db, loan.book)


def cancel(db: Session, loan_id: int, user_id: int) -> Loan:
    loan = lock_loan(db, loan_id, owner_id=user_id)
    if loan.status != LoanStatus.REQUESTED:
        raise HTTPException(409, "Only uncollected requests can be cancelled")
    _release(db, loan, LoanStatus.CANCELLED)
    return loan


def issue(db: Session, loan_id: int) -> Loan:
    loan = lock_loan(db, loan_id)
    if loan.status != LoanStatus.REQUESTED:
        raise HTTPException(409, f"Loan is {loan.status}, not awaiting pickup")
    if loan.pickup_by < utcnow():
        raise HTTPException(409, "Pickup window has expired")
    if not lock_user(db, loan.user_id).is_active:
        raise HTTPException(409, "Account is deactivated")
    loan.status = LoanStatus.BORROWED
    loan.issued_at = utcnow()
    loan.due_at = loan.issued_at + timedelta(days=get_settings().loan_days)
    loan.copy.status = CopyStatus.ON_LOAN
    return loan


def return_book(db: Session, loan_id: int) -> Loan:
    loan = lock_loan(db, loan_id)
    if loan.status != LoanStatus.BORROWED:
        raise HTTPException(409, f"Loan is {loan.status}, not borrowed")
    loan.returned_at = utcnow()
    loan.fine_amount = fine_for(loan.due_at, loan.returned_at)
    _release(db, loan, LoanStatus.RETURNED)
    return loan


def renew(db: Session, loan_id: int, user_id: int) -> Loan:
    loan = lock_loan(db, loan_id, owner_id=user_id)
    user = lock_user(db, user_id)
    settings = get_settings()
    if loan.status != LoanStatus.BORROWED:
        raise HTTPException(409, "Only borrowed books can be renewed")
    if is_overdue(loan):
        raise HTTPException(409, "Overdue books cannot be renewed")
    if loan.renewals >= settings.max_renewals:
        raise HTTPException(409, "Renewal limit reached")
    if outstanding_fines(db, user.id) >= settings.fine_block_threshold:
        raise HTTPException(409, "Unpaid fines are at or above the borrowing limit")
    if db.scalar(select(WaitlistEntry.id).where(WaitlistEntry.book_id == loan.book_id).limit(1)):
        raise HTTPException(409, "Other students are waiting for this book")
    loan.renewals += 1
    loan.due_at += timedelta(days=settings.loan_days)
    loan.reminder_sent = False
    return loan


def join_waitlist(db: Session, user_id: int, book_id: int) -> WaitlistEntry:
    book = lock_book(db, book_id)
    lock_user(db, user_id)
    if book.is_archived:
        raise HTTPException(404, "Book not found")
    if has_open_loan(db, user_id, book_id):
        raise HTTPException(409, "You already have this book")
    if db.scalar(select(WaitlistEntry.id).where(
            WaitlistEntry.user_id == user_id, WaitlistEntry.book_id == book_id)):
        raise HTTPException(409, "You are already on the waitlist")
    if free_copy(db, book_id) and not db.scalar(
            select(WaitlistEntry.id).where(WaitlistEntry.book_id == book_id).limit(1)):
        raise HTTPException(409, "A copy is available; borrow it instead")
    entry = WaitlistEntry(user_id=user_id, book=book)
    db.add(entry)
    db.flush()
    return entry


def queue_position(db: Session, entry: WaitlistEntry) -> int:
    return db.scalar(select(func.count()).select_from(WaitlistEntry).where(
        WaitlistEntry.book_id == entry.book_id, WaitlistEntry.id <= entry.id))
