from sqlalchemy.orm import Session

from ..db import get_engine
from ..services import maintenance


def handler(event, context):
    with Session(get_engine(), expire_on_commit=False) as db:
        result = maintenance.run_all(db)
    print(result)
    return result
