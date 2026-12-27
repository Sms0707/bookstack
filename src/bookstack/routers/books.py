from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Book
from ..schemas import BookOut, BookPage
from ..security import current_user
from ..services import catalogue

router = APIRouter(prefix="/books", tags=["catalogue"], dependencies=[Depends(current_user)])
Id = Annotated[int, Path(gt=0, le=2_147_483_647)]


@router.get("", response_model=BookPage)
def search(
    q: str | None = Query(None, max_length=100, description="Title, author or ISBN"),
    department: str | None = Query(None, max_length=60),
    available: bool | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1_000_000),
    db: Session = Depends(get_db),
):
    filters = catalogue.search_filters(q, department, available)
    total = db.scalar(select(func.count()).select_from(Book).where(*filters))
    books = db.scalars(select(Book).where(*filters).order_by(Book.title, Book.id)
                       .limit(limit).offset(offset)).all()
    return BookPage(items=catalogue.with_counts(db, books), total=total, limit=limit, offset=offset)


@router.get("/{book_id}", response_model=BookOut)
def detail(book_id: Id, db: Session = Depends(get_db)):
    book = db.get(Book, book_id)
    if book is None or book.is_archived:
        raise HTTPException(404, "Book not found")
    return catalogue.with_counts(db, [book])[0]
