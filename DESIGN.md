# Design

## Requirements
**Students:** register with a VIT email; search by title, author, ISBN or department; see live
availability; hold a copy; cancel; renew; join a waitlist; see current loans and history.
**Staff:** manage titles and physical copies; issue and return; record fine payments;
view loans and overdues; deactivate students; see summary figures.
**Non-functional:** never lend one copy twice; survive exam-period bursts; low idle cost.

## Architecture
```mermaid
flowchart LR
  C[Client] --> G[API Gateway HTTP API]
  G --> A[API Lambda - FastAPI]
  E[EventBridge every 15 min] --> S[Scheduled Lambda]
  O[Operator CLI] --> M[Operator Lambda]
  subgraph VPC private subnets
    A
    S
    M
    D[(RDS PostgreSQL)]
  end
  A --> D
  S --> D
  M --> D
  A -->|gateway endpoint| B[(S3 outbox)]
  S -->|gateway endpoint| B
  B --> N[Mailer Lambda, outside VPC] --> SES[Amazon SES]
  N -.failures.-> Q[SQS dead-letter queue]
```
One codebase is a modular monolith: routers (HTTP), services (rules), models (data). The same
app runs under uvicorn locally and under Lambda through Mangum.

## Borrowing flow
```
request -> REQUESTED (copy HELD) -> issue -> BORROWED (copy ON_LOAN) -> return -> RETURNED
              |-> CANCELLED (student)
              |-> EXPIRED (not collected within 24 h)
```
A physical book cannot be borrowed over HTTP, so "borrow" places a timed hold and staff confirm
the hand-over. The loan period starts at issue, not at request. Staff record returns, so a
student cannot mark a book returned while keeping it.

## Database
| Table | Key columns | Constraints and indexes |
|---|---|---|
| `users` | email, password_hash, role, is_active | unique email, role check |
| `books` | isbn, title, author, department, is_archived | unique isbn |
| `book_copies` | book_id, barcode, status | unique barcode, (book_id, status) |
| `loans` | user_id, book_id, copy_id, status, pickup_by, due_at, fine_amount | partial unique on open `copy_id` and open `(user_id, book_id)` |
| `waitlist` | user_id, book_id, id (FIFO order) | unique (user_id, book_id) |
| `notifications` | user_id, subject, body, sent_at | partial index on unsent |

Availability is counted from copy rows, not kept in a counter that could drift. `book_id` on
`loans` duplicates the copy's book on purpose, to enforce one open loan per title per student.
Nothing with history is deleted.

## API
| Method and path | Who |
|---|---|
| `POST /auth/register`, `POST /auth/login` | public |
| `GET /auth/me`, `GET /books`, `GET /books/{id}` | signed in |
| `POST /loans`, `POST /loans/{id}/cancel`, `POST /loans/{id}/renew` | student |
| `GET /me/loans?scope=current\|history\|all`, `GET /me/waitlist` | student |
| `POST`, `DELETE /books/{id}/waitlist` | student |
| `POST /staff/books`, `PATCH /staff/books/{id}`, `GET`, `POST /staff/books/{id}/copies`, `PATCH /staff/copies/{id}` | staff |
| `GET /staff/loans`, `POST /staff/loans/{id}/issue`, `/return`, `/pay-fine` | staff |
| `GET /staff/users`, `PATCH /staff/users/{id}`, `GET /staff/stats` | staff |
| `GET /health` | public |

Errors: 401 unauthenticated, 403 wrong role, 404 missing (or someone else's loan), 409 rule
conflict, 422 invalid input.

## Key decisions
- **Concurrency.** Every change to a title's copies or queue locks the book row
  (`SELECT ... FOR UPDATE`), then the user row. The first stops two students taking the last
  copy, the second stops parallel requests beating the loan limit. Promoting a waitlist can lock
  several users, so a deadlock is possible in theory; the transaction is retried. Partial unique
  indexes back this up in the database. Trade-off: borrows of one popular title are serialised,
  which is fine at this scale.
- **PostgreSQL over DynamoDB.** The domain is relational and needs multi-row transactions and
  flexible staff queries.
- **Lambda over ECS or EC2.** Library traffic is bursty and idle at night. Trade-off: cold starts.
- **No NAT gateway, no interface endpoints.** Functions in the VPC can reach only RDS and, by a
  gateway endpoint, S3. Email goes through S3 to a mailer outside the VPC.
- **Transactional outbox.** A notification row is committed with the change that caused it, then
  delivered. A delivery failure never undoes a loan and is retried. Delivery is at least once, so
  duplicates are possible. On Lambda the S3 write adds a little latency to write requests.
- **No RDS Proxy.** Each container holds very few connections and API throttling limits bursts.
  Add it, or reserved concurrency, if connections run out.
- **Secrets.** Secrets Manager generates them; CloudFormation injects them as Lambda environment
  variables. Anyone allowed to read the function configuration can see them, and rotation needs
  a redeploy.
- **Own JWT auth.** Keeps local development simple. Role and active flag are read from the
  database on each request. VIT SSO or Cognito would be the next step.
- **Waitlist.** FIFO. A student who is blocked (overdue, fines, limit) keeps their place and is
  passed over until eligible.

## Assumptions
One library; 3 open loans; 24 h pickup; 14-day loans; 1 renewal unless others are waiting;
Rs 5 per started day late; borrowing blocked at Rs 100 or with any overdue book; fines are paid
at the desk. These are invented defaults, not VIT policy, and are configurable.

## Known limitations
- Email ownership is **not verified**, so someone could register another student's address.
- No password reset, token revocation or per-account login lockout (only API-wide throttling).
- No way to mark a borrowed copy as lost; it has to be returned first, then withdrawn.
- Single-AZ database with one day of backups.
- `ILIKE` search scans the table; add `pg_trgm` indexes when the catalogue grows.
- Offset pagination; no audit log of staff actions.
