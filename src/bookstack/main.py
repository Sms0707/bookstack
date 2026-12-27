from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .routers import auth, books, staff, student


def create_app() -> FastAPI:
    get_settings()  # fail fast on missing configuration
    app = FastAPI(title="BookStack", version="1.0.0",
                  description="Library management API for VIT Vellore's Central Library.")
    for module in (auth, books, student, staff):
        app.include_router(module.router)

    @app.get("/health", tags=["ops"])
    def health(db: Session = Depends(get_db)):
        db.execute(text("select 1"))
        return {"status": "ok"}

    return app


app = create_app()
