from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from .config import get_settings


@lru_cache
def get_engine():
    # One Lambda container serves one request at a time, so keep the pool tiny.
    return create_engine(
        get_settings().sqlalchemy_url, pool_size=2, max_overflow=3, pool_pre_ping=True, pool_recycle=300
    )


def get_db():
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session
