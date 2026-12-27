from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Role(StrEnum):
    STUDENT = "student"
    STAFF = "staff"


class CopyStatus(StrEnum):
    AVAILABLE = "available"
    HELD = "held"  # set aside for a student to collect
    ON_LOAN = "on_loan"
    WITHDRAWN = "withdrawn"  # lost, damaged or removed


class LoanStatus(StrEnum):
    REQUESTED = "requested"
    BORROWED = "borrowed"
    RETURNED = "returned"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


OPEN_LOAN = (LoanStatus.REQUESTED, LoanStatus.BORROWED)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10), default=Role.STUDENT)
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    __table_args__ = (CheckConstraint("role in ('student','staff')", name="ck_users_role"),)


class Book(Base):
    __tablename__ = "books"
    id: Mapped[int] = mapped_column(primary_key=True)
    isbn: Mapped[str] = mapped_column(String(13), unique=True)
    title: Mapped[str] = mapped_column(String(300), index=True)
    author: Mapped[str] = mapped_column(String(300))
    department: Mapped[str] = mapped_column(String(60), index=True)
    is_archived: Mapped[bool] = mapped_column(default=False)
    copies: Mapped[list["BookCopy"]] = relationship(back_populates="book")


class BookCopy(Base):
    __tablename__ = "book_copies"
    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id"))
    barcode: Mapped[str] = mapped_column(String(40), unique=True)
    status: Mapped[str] = mapped_column(String(12), default=CopyStatus.AVAILABLE)
    book: Mapped[Book] = relationship(back_populates="copies")
    __table_args__ = (
        CheckConstraint("status in ('available','held','on_loan','withdrawn')", name="ck_copies_status"),
        Index("ix_copies_book_status", "book_id", "status"),
    )


class Loan(Base):
    __tablename__ = "loans"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id"))
    copy_id: Mapped[int] = mapped_column(ForeignKey("book_copies.id"))
    status: Mapped[str] = mapped_column(String(10))
    requested_at: Mapped[datetime] = mapped_column(default=utcnow)
    pickup_by: Mapped[datetime]
    issued_at: Mapped[datetime | None]
    due_at: Mapped[datetime | None]
    returned_at: Mapped[datetime | None]
    renewals: Mapped[int] = mapped_column(default=0)
    fine_amount: Mapped[int] = mapped_column(default=0)
    fine_paid: Mapped[bool] = mapped_column(default=False)
    reminder_sent: Mapped[bool] = mapped_column(default=False)
    book: Mapped[Book] = relationship(lazy="joined")
    copy: Mapped[BookCopy] = relationship(lazy="joined")
    user: Mapped[User] = relationship()
    __table_args__ = (
        CheckConstraint(
            "status in ('requested','borrowed','returned','cancelled','expired')", name="ck_loans_status"
        ),
        CheckConstraint("fine_amount >= 0", name="ck_loans_fine"),
        # Database-level safety nets, independent of application locking.
        Index("uq_loans_open_copy", "copy_id", unique=True,
              postgresql_where=text("status in ('requested','borrowed')")),
        Index("uq_loans_open_user_book", "user_id", "book_id", unique=True,
              postgresql_where=text("status in ('requested','borrowed')")),
        Index("ix_loans_user", "user_id", "requested_at"),
        Index("ix_loans_status_due", "status", "due_at"),
    )


class WaitlistEntry(Base):
    __tablename__ = "waitlist"
    id: Mapped[int] = mapped_column(primary_key=True)  # also the FIFO order
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    book: Mapped[Book] = relationship(lazy="joined")
    __table_args__ = (
        Index("uq_waitlist_user_book", "user_id", "book_id", unique=True),
        Index("ix_waitlist_book", "book_id", "id"),
    )


class Notification(Base):
    """Transactional outbox: written with the change that caused it, delivered afterwards."""

    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[datetime | None]
    __table_args__ = (Index("ix_notifications_unsent", "id", postgresql_where=text("sent_at is null")),)
