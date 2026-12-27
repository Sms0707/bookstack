from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Barcode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RegisterIn(BaseModel):
    email: EmailStr
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def bcrypt_limit(cls, v: str) -> str:
        if len(v.encode()) > 72:
            raise ValueError("password must be at most 72 bytes")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(ORM):
    id: int
    email: str
    name: str
    role: str
    is_active: bool


class BookIn(BaseModel):
    isbn: str
    title: Text
    author: Text
    department: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]

    @field_validator("isbn")
    @classmethod
    def normalise_isbn(cls, v: str) -> str:
        v = v.replace("-", "").replace(" ", "").upper()
        ok = (len(v) == 13 and v.isdigit()) or (
            len(v) == 10 and v[:9].isdigit() and (v[9].isdigit() or v[9] == "X")
        )
        if not ok:
            raise ValueError("ISBN must have 10 or 13 characters")
        return v


class BookPatch(BaseModel):
    title: Text | None = None
    author: Text | None = None
    department: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    is_archived: bool | None = None


class BookOut(ORM):
    id: int
    isbn: str
    title: str
    author: str
    department: str
    is_archived: bool
    total_copies: int = 0
    available_copies: int = 0


class BookPage(BaseModel):
    items: list[BookOut]
    total: int
    limit: int
    offset: int


class CopiesIn(BaseModel):
    barcodes: list[Barcode] = Field(min_length=1, max_length=100)


class CopyPatch(BaseModel):
    withdrawn: bool


class CopyOut(ORM):
    id: int
    book_id: int
    barcode: str
    status: str


class LoanIn(BaseModel):
    book_id: int = Field(gt=0, le=2_147_483_647)


class LoanOut(ORM):
    id: int
    user_id: int
    book_id: int
    book_title: str
    barcode: str
    status: str
    requested_at: datetime
    pickup_by: datetime
    issued_at: datetime | None
    due_at: datetime | None
    returned_at: datetime | None
    renewals: int
    fine_amount: int
    fine_paid: bool
    is_overdue: bool


class WaitlistOut(BaseModel):
    book_id: int
    book_title: str
    position: int
    created_at: datetime


class UserPatch(BaseModel):
    is_active: bool


class StatsOut(BaseModel):
    titles: int
    copies: int
    pending_pickups: int
    active_loans: int
    overdue_loans: int
    waiting: int
    unpaid_fines: int
