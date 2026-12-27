# BookStack

Library management backend for VIT Vellore's Central Library. Students search the catalogue,
hold a copy from anywhere, and collect it at the desk. Staff manage stock and circulation.

## Stack
| Layer | Choice |
|---|---|
| API | Python 3.13, FastAPI |
| Data | PostgreSQL 16, SQLAlchemy 2, Alembic |
| Cloud | API Gateway (HTTP API), Lambda, RDS, S3, SES, EventBridge Scheduler, Secrets Manager, CloudWatch |
| Infrastructure as code | AWS SAM (`template.yaml`) |

## Run locally
Needs Python 3.13 and Docker (or your own PostgreSQL 16).

```bash
docker compose up -d
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # then set JWT_SECRET
export PYTHONPATH=src
python -m bookstack.admin migrate
python -m bookstack.admin create-staff librarian@vit.ac.in "Head Librarian"
uvicorn bookstack.main:app --reload
```
Swagger UI is at http://localhost:8000/docs. A static spec is in `docs/openapi.json`.
Locally, notifications are written to `.outbox/`. Run the periodic jobs by hand with
`python -c "from bookstack.handlers.scheduled import handler; handler({}, None)"`.

## Test
```bash
pytest          # uses the bookstack_test database, which is WIPED on each run
```

## Deploy to AWS
You need an AWS account, the AWS CLI (configured) and the SAM CLI.
**This creates billable resources** (mainly RDS and Secrets Manager). Check current pricing
and set a budget alert first.

```bash
sam build
sam deploy --guided --stack-name bookstack --region ap-south-1 --capabilities CAPABILITY_IAM
```
Use a lowercase stack name, as it is part of the S3 bucket name. The first deploy takes a while
because RDS has to be created. Then run migrations and create the first librarian, using the
`OperatorFunctionName` output:

```bash
aws lambda invoke --function-name <OperatorFunctionName> \
  --cli-binary-format raw-in-base64-out --payload '{"action":"migrate"}' out.json && cat out.json

aws lambda invoke --function-name <OperatorFunctionName> \
  --cli-binary-format raw-in-base64-out \
  --payload '{"action":"create_staff","email":"librarian@vit.ac.in","name":"Librarian","password":"CHANGE-ME"}' out.json
```
The payload stays in your shell history, so clear it or use `--payload file://staff.json`.
Check `curl <ApiUrl>/health`. Docs are at `<ApiUrl>/docs`.

**Email:** verify the `SenderEmail` address in SES. While SES is in sandbox mode, recipients must
be verified too.

**Remove:** empty the notification bucket, then `sam delete`. A final RDS snapshot is kept;
delete it separately if you do not want it billed.

## Environment variables
| Name | Required | Default | Meaning |
|---|---|---|---|
| `JWT_SECRET` | yes | none | Token signing key, 32+ characters |
| `DATABASE_URL` | local | none | Full SQLAlchemy URL; overrides the `DB_*` values |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_SSLMODE` | AWS | set by template | Connection parts |
| `NOTIFICATIONS_BUCKET` | no | unset | S3 outbox; unset writes to `LOCAL_OUTBOX_DIR` (`.outbox`) |
| `SENDER_EMAIL` | no | empty | Mailer function only; empty disables email |
| `ALLOWED_EMAIL_DOMAIN` | no | `vitstudent.ac.in` | Who may register |
| `JWT_EXPIRY_MINUTES` | no | 60 | Token lifetime |
| `MAX_ACTIVE_LOANS`, `LOAN_DAYS`, `PICKUP_WINDOW_HOURS`, `MAX_RENEWALS` | no | 3, 14, 24, 1 | Lending policy |
| `FINE_PER_DAY`, `FINE_BLOCK_THRESHOLD`, `DUE_REMINDER_DAYS` | no | 5, 100, 2 | Fines (rupees) and reminders |
