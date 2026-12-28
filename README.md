# 🚌 Bus Ticket Booking: Backend (Django REST API)

The REST API behind **GoBus**, a bus ticket booking app. Users search buses for a travel date, pick seats on a live seat map, book, and cancel. The API guarantees that a seat can never be sold twice for the same journey, even when two people book at the same moment.

- **Live app:** https://bus-ticket-booking-react.vercel.app
- **Live API:** https://bus-ticket-booking-backend-zbwn.onrender.com/api/buses/ (free tier: the first request after a while can take ~1 minute while the server wakes up)
- **Frontend repo:** [Bus_Ticket_Booking-React-](https://github.com/suhasgp2003/Bus_Ticket_Booking-React-)

```
┌──────────────────────┐   HTTPS + Token auth   ┌───────────────────────┐
│  React frontend      │ ─────────────────────► │  Django REST API      │
│  (Vite, on Vercel)   │ ◄───────────────────── │  (on Railway)         │
└──────────────────────┘          JSON          └──┬─────────────┬──────┘
                                                   │             │ queue emails
                                            ┌──────▼──────┐  ┌───▼───┐     ┌───────────────┐
                                            │ PostgreSQL  │  │ Redis │ ◄── │ Celery worker │ ──► email
                                            └─────────────┘  └───────┘     └───────────────┘
```

## Features

- **Per-date booking:** every bus runs daily; users book seats for a specific travel date (today up to 60 days ahead). The same seat can be booked on different days.
- **No double booking:** bookings for one bus on one date are serialised with a row lock, and a database constraint backs it up.
- **Seat map per date:** each seat shows whether it is free on the chosen date; the bus list shows free-seat counts.
- **Cancellation:** users cancel their own upcoming bookings; journeys that have already departed can't be booked or cancelled.
- **Accounts:** registration with Django's password validators, token login, and rate limiting on both.
- **Background email notifications:** account creation, booking confirmation and cancellation are queued in Redis and sent by a Celery worker with automatic retries, so requests never wait for the mail provider. A failed email never fails a booking.
- **Admin:** staff manage buses, trips and bookings in the Django admin; buses can also be managed through the API.

## Data model

```
Bus ──< Seat                 a bus has fixed seats (generated when the bus is created)
 │
 └──< Trip ──< Booking >── Seat
      (bus + travel_date)    Booking also links to the User and stores price_paid
```

| Model | Key fields | Rules enforced by the database |
|---|---|---|
| `Bus` | name, number, origin, destination, start/reach time, no_of_seats, price | `bus_number` is unique |
| `Seat` | bus, seat_number, row, column, seat_type (window/aisle) | seat number unique per bus |
| `Trip` | bus, travel_date | one trip per bus per day |
| `Booking` | user, trip, seat, price_paid, booking_time | **one booking per seat per trip** |

Design decisions:
- **Availability is derived, not stored.** A seat is booked on a date if a `Booking` row exists for that trip. There is no `is_booked` flag that could drift out of sync.
- **Trips are created on demand.** The first booking for a bus on a date creates its `Trip`, inside the booking transaction.
- **`price_paid` is a snapshot,** so changing a bus's fare doesn't rewrite past tickets.
- **Bookings are protected** (`on_delete=PROTECT`): a bus with bookings can't be deleted by accident.

## How double booking is prevented

```python
with transaction.atomic():
    # Lock this bus's trip on this date: concurrent bookings for it queue here.
    trip, _ = Trip.objects.select_for_update().get_or_create(bus=bus, travel_date=travel_date)
    taken = Booking.objects.filter(trip=trip, seat_id__in=seat_ids)   # safe to check now
    ...
    Booking.objects.bulk_create([...])
```

1. The trip row lock makes concurrent requests for the same bus and date run one at a time, so the second request sees the first one's seats as taken and gets a clean `400`.
2. If two requests create the trip at the same moment, the unique `(bus, travel_date)` constraint makes one of them fetch and lock the other's row instead.
3. The unique `(trip, seat)` constraint is the final safety net: even a bug in the code above couldn't store two bookings for one seat.

A test fires two simultaneous requests against PostgreSQL to verify this (`ConcurrentBookingTests`).

## API

Base URL: `/api/`. Authenticated endpoints need the header `Authorization: Token <token>`. Errors are returned as `{"error": "..."}`.

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| POST | `/api/register/` | – | Create an account; returns `token` and `user_id` |
| POST | `/api/login/` | – | Log in; returns `token` and `user_id` |
| GET | `/api/buses/?date=YYYY-MM-DD` | – | Buses with `available_seats` on that date (default: today) |
| GET | `/api/buses/{id}/?date=YYYY-MM-DD` | – | One bus with its seat map; each seat has `is_booked` for that date |
| POST | `/api/buses/` | Staff | Create a bus (its seats are generated automatically) |
| PUT / PATCH | `/api/buses/{id}/` | Staff | Update a bus (seat count can't change) |
| DELETE | `/api/buses/{id}/` | Staff | Delete a bus (`409` if it has bookings) |
| POST | `/api/booking/` | User | Book seats on one bus for one date |
| DELETE | `/api/booking/cancel/` | User | Cancel your own bookings by booking ID |
| GET | `/api/user/{user_id}/bookings/` | User | Your bookings, latest travel date first (`403` for anyone else's) |

### Examples

Search buses for a date:
```bash
curl "http://localhost:8000/api/buses/?date=2027-01-15"
```

Book two seats:
```bash
curl -X POST http://localhost:8000/api/booking/ \
  -H "Authorization: Token <your-token>" \
  -H "Content-Type: application/json" \
  -d '{"seats": [12, 13], "travel_date": "2027-01-15"}'
```

Cancel a booking:
```bash
curl -X DELETE http://localhost:8000/api/booking/cancel/ \
  -H "Authorization: Token <your-token>" \
  -H "Content-Type: application/json" \
  -d '{"bookings": [42]}'
```

Booking rules: all seats must be on the same bus; the date must be from today up to 60 days ahead; a bus that has already left today can't be booked. Taken seats return `400` with the seat numbers, for example `{"error": "Some seats are already booked.", "seats": ["S1"]}`.

## Tech stack

Python · Django 6.1 · Django REST Framework · PostgreSQL (psycopg 3) · Celery + Redis · django-cors-headers · WhiteNoise · Gunicorn · deployed on Railway

## Running locally

Prerequisites: Python 3.12+ and PostgreSQL.

```bash
git clone https://github.com/suhasgp2003/Bus_Ticket_Booking.git
cd Bus_Ticket_Booking

python -m venv env
env\Scripts\activate            # macOS/Linux: source env/bin/activate
pip install -r requirements.txt
```

Create a PostgreSQL database, then a `.env` file next to `manage.py`:

```env
DEBUG=True
SECRET_KEY=any-long-random-string
DB_NAME=bus_booking_db
DB_USER=postgres
DB_PASSWORD=your-db-password
DB_HOST=localhost
DB_PORT=5432
```

```bash
python manage.py migrate
python manage.py createsuperuser     # to add buses in /admin/
python manage.py runserver           # API at http://localhost:8000/api/
```

### Optional settings

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | unset | Full Postgres URL; when set, it replaces the `DB_*` variables |
| `ALLOWED_HOSTS` | the old Render host | Comma-separated hosts (`localhost` is added when `DEBUG=True`; Railway's `RAILWAY_PUBLIC_DOMAIN` is added automatically) |
| `CSRF_TRUSTED_ORIGINS` | the old Render URL | Needed for the admin behind HTTPS (the Railway domain is added automatically) |
| `BOOKING_WINDOW_DAYS` | `60` | How far ahead tickets can be booked |
| `AUTH_THROTTLE_RATE` | `5/min` | Login/register attempts per IP |
| `EMAIL_BACKEND` | console | Where emails go (see below) |
| `CELERY_BROKER_URL` | unset | Redis URL for the email queue (see below); unset sends emails inline |

### Email

By default emails are printed to the server console. To send real email:

- **SMTP:** set `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` plus `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`.
- **Brevo over HTTPS** (for hosts that block SMTP, such as Railway below the Pro plan): set `EMAIL_BACKEND=bookings.email_backend.BrevoEmailBackend`, `BREVO_API_KEY`, `DEFAULT_FROM_EMAIL` (a verified sender) and optionally `BREVO_SENDER_NAME`. See [BREVO_SETUP.md](BREVO_SETUP.md).

`EMAIL_TIMEOUT` (default 5 seconds) caps each email call.

### Background emails (Celery + Redis)

Calling the mail provider takes up to a few seconds, so it is kept out of the request:

1. After the booking transaction commits (`transaction.on_commit`), the view builds the email text and puts it on a Redis queue. This takes milliseconds, and nothing is queued if the transaction rolls back.
2. A Celery worker sends it. Network failures (timeouts, refused connections) are retried up to 5 times with exponential backoff; permanent errors such as a bad API key fail immediately and are logged.
3. The task receives plain strings, not database IDs, so it still works for cancellations, whose bookings are already deleted when the worker runs.

If Redis can't be reached, the email is sent inline instead (after a connect timeout of about a second), so it isn't lost. With `CELERY_BROKER_URL` unset, emails are always sent inline, which is handy for local development.

To run the queue locally, start Redis (for example `docker run -p 6379:6379 redis`), add `CELERY_BROKER_URL=redis://localhost:6379/0` to `.env`, and start a worker next to `runserver`:

```bash
celery -A TransportNetwork worker -l info                 # macOS/Linux
celery -A TransportNetwork worker -l info --pool=solo     # Windows
```

In production, run the same worker command as a separate process with the same environment variables as the web service.

## Deploying on Railway

One Railway project with four services; **web** and **worker** are both deployed from this repository:

| Service | How to create | Settings |
|---|---|---|
| **Postgres** | New → Database → PostgreSQL | – |
| **Redis** | New → Database → Redis | – |
| **web** | New → GitHub repo | **Pre-deploy command:** `python manage.py migrate`<br>**Start command:** `python manage.py collectstatic --noinput && gunicorn TransportNetwork.wsgi --workers 2`<br>**Networking:** Generate Domain |
| **worker** | New → GitHub repo (same repo) | **Start command:** `celery -A TransportNetwork worker -l info --concurrency 2`<br>No public domain |

Variables for both **web** and **worker** (the `${{...}}` values are Railway references to the database services):

```env
DATABASE_URL=${{Postgres.DATABASE_URL}}
CELERY_BROKER_URL=${{Redis.REDIS_URL}}
SECRET_KEY=a-long-random-string
EMAIL_BACKEND=bookings.email_backend.BrevoEmailBackend
BREVO_API_KEY=your-brevo-api-key
DEFAULT_FROM_EMAIL=your-verified-sender@example.com
```

Notes:
- The Python version comes from `.python-version`; dependencies from `requirements.txt`.
- Gunicorn listens on the `PORT` Railway provides, and the service's Railway domain is added to `ALLOWED_HOSTS` automatically.
- Railway blocks outbound SMTP below the Pro plan, so use the Brevo HTTPS backend there.
- Railway's Free plan allows 3 services per project. To stay on it, either leave out Redis and the worker (unset `CELERY_BROKER_URL`: emails are sent inline), or drop the separate worker and start it inside the web service: `celery -A TransportNetwork worker -l info --concurrency 1 & gunicorn TransportNetwork.wsgi --workers 2`.

## Tests

```bash
# Fast, isolated: in-memory SQLite
python manage.py test --settings=TransportNetwork.test_settings

# Against PostgreSQL (uses the DB_* values from .env; creates and drops a separate test database).
# This also runs the concurrent-booking tests, which need real row locks.
python manage.py test --settings=TransportNetwork.test_settings_postgres
```

The suite covers permissions, validation, booking and cancellation rules, per-date availability, database constraints, the data migration to trips, email queueing, retries and failure handling, CORS, and query counts (guarding against N+1 queries).

## Project structure

```
TransportNetwork/
├── TransportNetwork/
│   ├── settings.py               # Configuration, read from environment variables
│   ├── celery.py                 # Celery app (worker entry point)
│   ├── test_settings.py          # SQLite settings for tests
│   ├── test_settings_postgres.py # PostgreSQL settings for tests
│   └── urls.py                   # /admin/ and /api/
├── bookings/
│   ├── models.py                 # Bus, Seat, Trip, Booking
│   ├── views.py                  # API views (booking, cancellation, search)
│   ├── serializers.py            # Request validation and response shapes
│   ├── permissions.py            # Staff-only writes for buses
│   ├── signals.py                # Generates seats when a bus is created
│   ├── emails.py                 # Notification emails (queued, or inline fallback)
│   ├── tasks.py                  # Celery task that sends an email, with retries
│   ├── email_backend.py          # Brevo HTTPS email backend
│   ├── admin.py
│   ├── migrations/
│   └── test_*.py, tests.py       # Test suite
├── manage.py
├── requirements.txt
└── .python-version               # Python version used by Railway's build
```

## Possible improvements

- Payments (Razorpay/Stripe)
- Pagination and server-side route filtering on the bus list
- Token expiry and a logout endpoint
- OpenAPI/Swagger documentation
- CI pipeline running the tests on every push

## Author

**Suhas GP** · [GitHub @suhasgp2003](https://github.com/suhasgp2003)
