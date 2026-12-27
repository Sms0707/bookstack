"""Invoked by an operator with `aws lambda invoke`; it has no public endpoint."""
from .. import admin


def handler(event, context):
    action = event.get("action")
    if action == "migrate":
        admin.migrate()
    elif action == "create_staff":
        admin.create_staff(event["email"], event["name"], event["password"])
    else:
        raise ValueError("action must be 'migrate' or 'create_staff'")
    return {"ok": True}
