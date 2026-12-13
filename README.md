# Online Cinema

Backend for an online cinema built with FastAPI: sign-up with e-mail activation, JWT authorization, a movie catalog
with search and filters, a cart, orders and payments through Stripe.

## Features

- **Accounts.** Registration, an activation e-mail with a link, resending the activation token, login (a pair of
  JWTs: access and refresh), token refresh, logout (the refresh token is revoked), password change, and password
  reset by e-mail. Three roles: user, moderator and admin (each role inherits the rights of the previous one).
- **Catalog.** Pagination, filters (year, IMDb rating, genre), sorting (price, release year, popularity), and search by
  title, description, actor and director. Likes and dislikes, ratings from 1 to 10, favorites (with the same filters),
  comments with replies, comment likes, notifications about replies and likes, and a list of genres with movie counts.
- **Moderator.** Create, update and delete movies; manage genres and stars. A movie that is part of any order cannot
  be deleted.
- **Cart and orders.** A purchased movie cannot be added to the cart or ordered again. The price is fixed when the
  order is placed. Only an unpaid order can be canceled.
- **Payments.** Stripe Checkout with one payment page per order (reused while it is open, closed when the order is
  canceled), payment confirmation through a webhook (the signature is verified), payment history, refunds by a
  moderator, and a confirmation e-mail.
- **Background jobs.** Celery with Redis: sending e-mails, hourly removal of expired activation tokens, and a job
  every 15 minutes that finishes refunds left half-done (`celery-beat`).
- **API documentation.** Swagger UI, ReDoc and the OpenAPI schema are available only to authorized users.

## Tech stack

Python 3.12, FastAPI, SQLAlchemy 2 (async) with asyncpg, PostgreSQL 16, Alembic, Celery + Redis, Stripe, Poetry,
Docker Compose, pytest, black, flake8, mypy and GitHub Actions. Compose also starts MailHog (catches e-mails) and
MinIO (S3 storage) for development.

## Quick start (Docker)

Docker Desktop must be running.

1. Copy `.env.example` to `.env` and fill in the required values (see "Environment variables"). Generate the two JWT
   keys by running this twice:
   ```
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
2. Start everything with one command:
   ```
   docker compose up --build
   ```
   The `web` container applies the migrations, creates the user groups and starts the server.
3. Create the demo accounts and the demo catalog:
   ```
   docker compose exec web python -m src.demo_data
   ```
4. Open http://localhost:8000/docs and sign in with a demo account from the table below.

| What | Address |
|---|---|
| API and documentation | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Development mail (MailHog) | http://localhost:8025 |
| MinIO console | http://localhost:9001 |

### Signing in to the documentation

The documentation is protected on purpose, as the assignment requires: the browser asks for the **e-mail and
password** of a registered, active user. To run protected requests from Swagger UI, call `POST /accounts/login/`,
click **Authorize** and paste the `access_token`. If you see only `{"detail":"Not authenticated"}` instead of a login
window, refresh the page or open it in a private window: browsers remember a canceled login.

## Demo data

The script `src/demo_data.py` creates three active accounts (one per role) and a catalog of 10 movies with genres,
stars and directors. Titles, years, runtimes and directors are real; ratings, vote counts and prices are illustrative.

| Role | E-mail | Password |
|---|---|---|
| User | demo.user@example.com | Demo1234! |
| Moderator | demo.moderator@example.com | Demo1234! |
| Admin | demo.admin@example.com | Demo1234! |

- Without options the script creates everything (including the user groups). With `--groups-only` it creates only the
  user groups, which the app needs to register anyone: this is how the `web` container runs it on start.
- Without Docker: `poetry run alembic upgrade head`, then `poetry run python -m src.demo_data`.
- Custom password: `docker compose exec -e DEMO_PASSWORD='MyStr0ng!Pass' web python -m src.demo_data`
  (at least 8 characters, upper and lower case, a digit and a special character from `@ $ ! % * ? & #`).
- Running it again is safe: nothing is duplicated, the password is set again, and existing movies are left unchanged.
  To start from an empty database run `docker compose down -v` (this deletes **all** data), then
  `docker compose up --build`.

<details>
<summary>What to try on the demo catalog (<code>GET /movies/</code>)</summary>

| Query | Expected result |
|---|---|
| `year=1994` | 3 movies: The Shawshank Redemption, Pulp Fiction, Forrest Gump |
| `q=pacino` | 2 movies (search by actor): The Godfather, Heat |
| `q=nolan` | 2 movies (search by director): The Dark Knight, Inception |
| `imdb_min=9` | 3 movies: The Shawshank Redemption, The Godfather, The Dark Knight |
| `sort_by=price&order=desc` | Inception (12.99) first, then The Dark Knight (11.99) |
| `GET /genres/` | genres with movie counts: Drama (6), Crime (4), Action (3) and others |

</details>

The remaining features (likes, ratings, favorites, comments, cart, orders, payment) are for the reviewer to try as
the demo user.

## Stripe test mode

1. Put a test `STRIPE_SECRET_KEY` into `.env`.
2. Run `stripe listen --forward-to localhost:8000/payments/webhook/`. It prints a `whsec_...` value: use it as
   `STRIPE_WEBHOOK_SECRET` and restart the containers after changing `.env`.
3. Create an order, call `POST /payments/orders/{order_id}/checkout/` and open the returned `checkout_url`.
4. Pay with the card `4242 4242 4242 4242` (any future date and any CVC). The order becomes `paid`.

## Environment variables

An example is in `.env.example`. The app does not start without these values:

| Variable | Purpose |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | database credentials for Docker Compose |
| `DATABASE_URL` | connection string (`postgresql+asyncpg://...`); filled in automatically in Docker, needed only without Docker |
| `SECRET_KEY_ACCESS`, `SECRET_KEY_REFRESH` | token signing keys (different from each other, at least 32 characters) |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Stripe keys (any placeholder works if you do not try payments) |

All other variables have defaults (token lifetimes, currency, Redis and mail addresses, links used in e-mails, the
password hashing cost `BCRYPT_ROUNDS` and so on). The full list is in `src/config.py`.

## API

The full list of requests with examples is in Swagger UI (`/docs`) after signing in. Endpoint groups:

| Prefix | What it does |
|---|---|
| `/accounts` | registration, activation (and resending it), login, token refresh, logout, password change and reset |
| `/admin` | change a user's group, manual activation (admin) |
| `/movies` | catalog (`page`, `per_page`, `year`, `imdb_min`, `genre_id`, `q`, `sort_by`, `order`), details, likes, ratings, favorites, comments; create, update and delete (moderator) |
| `/genres`, `/stars` | lists (genres come with movie counts); create, rename, delete (moderator) |
| `/comments`, `/notifications` | comment likes, notifications about replies and likes |
| `/cart` | the cart; any user's cart (moderator) |
| `/orders` | place an order from the cart, cancel it; all orders with filters (moderator) |
| `/payments` | pay with Stripe Checkout, webhook, payment history; all payments and refunds (moderator) |

## Project structure

```
.
├── .github/workflows/ci.yml   CI/CD pipeline
├── alembic/                   database migrations
├── src/
│   ├── main.py                application and router wiring
│   ├── config.py              settings from .env
│   ├── database.py            database connection
│   ├── dates.py               UTC date helper
│   ├── exceptions.py          domain errors
│   ├── stripe_gateway.py      every call to the Stripe API
│   ├── refunds.py             finishing a refund (used by the endpoint and the scheduled job)
│   ├── celery_app.py, tasks.py   Celery: e-mails and periodic cleanup
│   ├── demo_data.py        initial data: user groups, demo accounts, demo catalog
│   ├── models/                database models
│   ├── schemas/               request and response schemas
│   ├── routes/                endpoints
│   ├── security/              JWT, passwords, permission checks
│   └── notifications/         e-mail sending
├── tests/                     unit, integration, functional
├── Dockerfile, docker-compose.yaml
├── pyproject.toml, poetry.lock
└── pytest.ini, coveragerc, .flake8, .env.example
```

## Development without Docker

```
poetry install
alembic upgrade head          # needs a running database from DATABASE_URL in .env
python -m src.demo_data --groups-only   # user groups (required to register users)
uvicorn src.main:app --reload
```

To create a migration after changing the models: `alembic revision --autogenerate -m "description"`.

## Tests and code quality

```
poetry run pytest                                       # all tests
poetry run pytest --cov=src --cov-report=term-missing   # with coverage
poetry run black --check .
poetry run flake8 .
poetry run mypy src
```

The tests use a separate in-memory SQLite database, replace Stripe and e-mail, and need no running services (no Docker,
no Redis). There are three levels: `tests/unit` (password rules, JWT, dates), `tests/integration` (endpoints together
with the database) and `tests/functional` (one end-to-end scenario from registration to a paid movie).

## CI/CD

GitHub Actions (`.github/workflows/ci.yml`):

- on every pull request and every push to `main`: `black`, `flake8`, `mypy`, and the tests with coverage (the coverage
  report is saved as an artifact);
- after a successful merge into `main`, the app is deployed to AWS EC2 over SSH (`git pull` and
  `docker compose up -d --build`).

Deployment needs the repository secrets `EC2_HOST`, `EC2_USER` and `EC2_SSH_KEY`. The server must have Docker, the
repository cloned into `~/online-cinema`, and a `.env` file with production values. Do not expose the database, Redis
and MinIO ports to the internet.

## Key decisions

- Access and refresh tokens are signed with different keys. Refresh tokens are stored in the database, so logout
  really revokes them. Every token has a unique `jti`.
- Login, resending the activation link and password reset give the same answer for a known and an unknown e-mail.
- The Stripe webhook verifies the signature and the age of the request, and a repeated event changes nothing.
- Order items keep the price at order time (`price_at_order`).
- An order has one Stripe Checkout Session at a time: its id is stored on the order and reused while the session is
  open. Canceling an order expires the session, and a payment that still arrives for an order that is no longer
  pending (canceled, or already paid) is refunded automatically and recorded as refunded. The same happens when the
  amount paid is not the order total; then the order is canceled too, and its movies stay in the cart.
- A refund is recorded before Stripe is asked (the payment becomes `refund_pending`) and carries an idempotency key.
  If anything fails halfway, repeating the request or the scheduled job finishes it: the money is never returned
  twice, and a payment never looks successful when its money may already be back.
- E-mails are queued only after the database commit, and an unavailable queue does not break registration or the
  webhook.
- The cart is emptied only after the payment succeeds (the Stripe webhook removes the paid movies), as in the
  assignment. Until then it still lists the movies of a pending order, and the pending-order check prevents ordering
  them twice.
