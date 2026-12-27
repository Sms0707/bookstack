from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Book, BookCopy, CopyStatus
from ..schemas import BookOut


def with_counts(db: Session, books: list[Book]) -> list[BookOut]:
    """One grouped query for the whole page, so listing has no N+1 problem."""
    counts = {
        row.book_id: (row.total, row.available)
        for row in db.execute(
            select(
                BookCopy.book_id,
                func.count().filter(BookCopy.status != CopyStatus.WITHDRAWN).label("total"),
                func.count().filter(BookCopy.status == CopyStatus.AVAILABLE).label("available"),
            ).where(BookCopy.book_id.in_([b.id for b in books])).group_by(BookCopy.book_id)
        )
    }
    out = []
    for book in books:
        item = BookOut.model_validate(book)
        item.total_copies, item.available_copies = counts.get(book.id, (0, 0))
        out.append(item)
    return out


def search_filters(q: str | None, department: str | None, available: bool | None) -> list:
    filters = [Book.is_archived.is_(False)]
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        filters.append(or_(*(c.ilike(like, escape="\\") for c in (Book.title, Book.author, Book.isbn))))
    if department:
        filters.append(func.lower(Book.department) == department.lower())
    if available is not None:
        exists = select(BookCopy.id).where(
            BookCopy.book_id == Book.id, BookCopy.status == CopyStatus.AVAILABLE).exists()
        filters.append(exists if available else ~exists)
    return filters
