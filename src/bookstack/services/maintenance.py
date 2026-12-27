"""Periodic jobs: expire uncollected holds, serve waitlists, send due reminders."""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Loan, LoanStatus, WaitlistEntry, utcnow
from . import circulation
from .notifications import flush_outbox


def expire_holds(db: Session) -> int:
    ids = db.scalars(select(Loan.id).where(
        Loan.status == LoanStatus.REQUESTED, Loan.pickup_by < utcnow())).all()
    db.commit()

    def expire(loan_id: int) -> int:
        loan = circulation.lock_loan(db, loan_id)
        if loan.status != LoanStatus.REQUESTED:  # changed since we listed it
            return 0
        circulation._release(db, loan, LoanStatus.EXPIRED)
        circulation.notify(db, loan.user_id, "Your hold has expired",
                           f"'{loan.book.title}' was not collected in time.")
        return 1

    return sum(circulation.run_tx(db, lambda: expire(i)) for i in ids)


def serve_waitlists(db: Session) -> None:
    """Catches students who were blocked when a copy freed up and are eligible now."""
    ids = db.scalars(select(WaitlistEntry.book_id).distinct()).all()
    db.commit()
    for book_id in ids:
        circulation.run_tx(
            db, lambda: circulation.promote_waitlist(db, circulation.lock_book(db, book_id)))


def send_due_reminders(db: Session) -> int:
    horizon = utcnow() + timedelta(days=get_settings().due_reminder_days)

    def remind() -> int:
        loans = db.scalars(select(Loan).where(
            Loan.status == LoanStatus.BORROWED, Loan.reminder_sent.is_(False), Loan.due_at <= horizon)
            .with_for_update(of=Loan, skip_locked=True).limit(500)).all()
        for loan in loans:
            circulation.notify(db, loan.user_id, "Library book due",
                               f"'{loan.book.title}' is due on {loan.due_at:%d %b %Y}.")
            loan.reminder_sent = True
        return len(loans)

    return circulation.run_tx(db, remind)


def run_all(db: Session) -> dict:
    expired = expire_holds(db)
    serve_waitlists(db)
    reminders = send_due_reminders(db)
    return {"expired_holds": expired, "reminders": reminders, "notifications_sent": flush_outbox(db)}
