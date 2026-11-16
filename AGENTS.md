# Social Service — Agent Instructions

## Purpose and ownership

This service owns the social graph: follows, follow requests for private accounts,
and blocks, persisted in PostgreSQL. It does not own users, profiles or sessions;
those belong to Identity.

Services communicate through HTTP APIs and never through another service's
database. User ids stored here come from Identity and have no foreign key.

## Context and decisions

Before a non-trivial change, read the linked Issue and its acceptance criteria,
the current code, tests and README, and the contracts it touches. Cross-service
decisions are recorded in `udesa-x/docs/` (index, ADRs and specs).

Do not invent unresolved product, API, data or security decisions. Present the
options to the team and agree before implementing.

## Architecture and persistence

- `app/routers/`: HTTP endpoints (`follows`, `blocks`, `profiles`, `internal`).
- `app/models.py` and `app/schemas.py`: SQLAlchemy models and Pydantic schemas.
- `app/auth.py`: authentication and calls to Identity.

Alembic owns schema evolution. Never edit an applied migration in
`alembic/versions/`; add a new one. Graph rules are enforced by the database
(`uq_follow_pair`, `uq_block_pair`, `ck_no_self_follow`, `ck_no_self_block`);
keep them there, not only in code.

## Authentication and security

User requests are authenticated by calling Identity's `POST /auth/validate`.
Social does not receive `JWT_SECRET` and does not validate JWTs locally.

Service-to-service routes live under `/internal` and require
`X-Internal-Api-Key` (`INTERNAL_API_KEY`). Post calls two routes with the user's
token instead, because the result depends on the viewer:
`GET /internal/feed-authors` and `GET /profiles/{id}/social`. In user requests
the acting user always comes from the validated token, never from the URL or
body; only API-key routes such as `/internal/users/{viewer_id}/blocked-ids` take
a user id in the path, because the calling service vouches for it. If trusted
identity or privacy cannot be established, fail closed.

When someone gains a follower, Social writes a `social.follow.accepted` event to
`notification_outbox` in the same transaction as the follow, and a background
task sends pending events to notification-service (`POST /internal/events`,
API key) with retries. It only runs when `NOTIFICATION_SERVICE_URL` is set.

Logging (`app/observability.py`, ADR 0009 in udesa-x) writes the same sanitized
record to stdout and OTLP: the message template as is, never its args or the
exception text. Log with `%s` templates, never f-strings or values concatenated
into the message; diagnose with the logger, `error_type` and `error_code`.

## Testing

Unit tests live in `tests/unit/`; integration tests in `tests/integration/` run
against a real PostgreSQL and a real Identity started with Docker Compose. When
starting Identity's compose as a dependency, name the services you need, as CI
does (`up --build --wait identity-service postgres mailhog`, with a MailHog
overlay the workflow creates). A bare `up` also starts Identity's test runners,
which reset its database.

CI requires at least 85% unit coverage (`--cov-fail-under=85`) and 85% on the
lines changed by a PR (diff-cover).

## Git hygiene and Definition of Done

Work on short-lived branches and merge through PRs into `main`, with review from
another team member. Before merging, the acceptance criteria are met with
evidence, tests are green, and README/docs reflect any change in setup,
contracts or behavior.

## Verification

```bash
pip install -r requirements.txt
ruff check app/ tests/
ruff format --check app/ tests/
pytest tests/unit/ --cov=app --cov-fail-under=85
pytest tests/integration/
```
