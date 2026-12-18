# Deployment

SafeHer AI deploys as two parts: the Django API (configured for Render) and the Vite React frontend (configured for Vercel). This guide is based on `render.yaml`, `Procfile`, `backend/start.sh`, `frontend/vercel.json` and the settings in `backend/safeher_ai/settings.py`.

The live frontend is at <https://safeher-ai-five.vercel.app>.

Review the security-related settings in this guide before exposing the API publicly.

## Overview

| Part | Platform | Config | Build | Start |
|---|---|---|---|---|
| Backend API | Render web service (Python 3.11.9) | `render.yaml`, `Procfile` | `pip install -r requirements.txt` in `backend/` | `./start.sh` |
| Database | Render PostgreSQL (`safeher-db`) | `render.yaml` | n/a | n/a |
| Frontend | Vercel | `frontend/vercel.json` | `npm run build` (output `dist/`) | static hosting |

## Backend on Render

`render.yaml` defines a web service `safeher-ai-backend` with `rootDir: backend`, `autoDeploy: true`, and a PostgreSQL database `safeher-db`. The database connection string is injected as `DATABASE_URL`.

`backend/start.sh` runs:

```bash
python manage.py migrate
gunicorn safeher_ai.wsgi:application --bind 0.0.0.0:$PORT
```

So migrations run on every start. `PORT` is provided by the platform.

### Environment variables

| Variable | Set by | Notes |
|---|---|---|
| `DJANGO_DEBUG` | `render.yaml` (`0`) | Keep `0` in production. The code default is `1`. |
| `PYTHON_VERSION` | `render.yaml` (`3.11.9`) | |
| `PYTHONIOENCODING` | `render.yaml` (`utf-8`) | |
| `DATABASE_URL` | `render.yaml` (from `safeher-db`) | Switches Django from SQLite to PostgreSQL through `dj-database-url`. |
| `DJANGO_SECRET_KEY` | **You, in the Render dashboard** | Not in `render.yaml`. If unset, the code falls back to `unsafe-development-secret-key`. Always set a long random value. |
| `GOOGLE_MAPS_API_KEY` | You | Optional. Enables geocoding, place lookup and directions. Without it the app uses the configured safe zones. |
| `RESEND_API_KEY`, `RESEND_FROM_EMAIL` | You | Optional. Sends SOS emails through the Resend API. The fallback sender is `onboarding@resend.dev`. |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` | You | Optional SMTP. If `EMAIL_HOST_USER` or `EMAIL_HOST_PASSWORD` is missing, the console email backend is used and no email is sent. |

`backend/safeher_ai/settings.py` calls `load_dotenv` when `python-dotenv` is installed, but it is not listed in `backend/requirements.txt`. On a host, use the platform's environment settings rather than a `.env` file.

### Create an admin user

Run in the Render shell for the service:

```bash
python manage.py createsuperuser
```

### Settings to review before real use

At the time of writing, `settings.py` has `ALLOWED_HOSTS = ["*"]`, `CORS_ALLOW_ALL_ORIGINS = True` and `AllowAny` as the default API permission.

The repository configures no static file serving (no `STATIC_ROOT` and no WhiteNoise), so expect the Django admin pages to load without their CSS when served by Gunicorn alone.

## Frontend on Vercel

1. Import the repository in Vercel and set the **Root Directory** to `frontend`.
2. Framework preset: Vite. Build command `npm run build`, output directory `dist`.
3. Add environment variables (Project Settings, Environment Variables):

| Variable | Purpose |
|---|---|
| `VITE_API_BASE_URL` | Base URL of the backend, for example `https://your-service.onrender.com`. |
| `VITE_GOOGLE_MAPS_API_KEY` | Optional browser Google Maps key. |

`frontend/src/lib/safeher-api.ts` uses `VITE_API_BASE_URL` when set. In a production build with the variable unset, it falls back to a hard-coded Render URL (`https://safeher-ai-xzqa.onrender.com`). Set the variable for any deployment that uses its own backend.

Vite variables are embedded in the built JavaScript at build time. Anyone can read `VITE_GOOGLE_MAPS_API_KEY` in the browser, so restrict that key by HTTP referrer in Google Cloud, and redeploy after changing it.

`frontend/vercel.json` rewrites every path to `/index.html`, so client-side routes such as `/login` and `/dashboard` work on refresh.

## Connecting the two

1. Deploy the backend and note its public URL.
2. Set `VITE_API_BASE_URL` to that URL in Vercel and redeploy the frontend.
3. Open the frontend, register an account and check that `GET <backend>/api/routes/maps-status/` responds.

## Verification checklist

- Backend logs show `Running database migrations...` followed by Gunicorn starting.
- `POST /api/register/` and `POST /api/login/` return tokens.
- The dashboard loads and tracking can start.
- With email configured, an SOS from a test account reaches your own test address. Do not test SOS against real contacts.
- Browser console shows no failed `/api` requests.

## Rollback

Both Render and Vercel keep earlier deployments, so redeploying a previous one restores the earlier build. Database migrations are not reversed automatically. Back up the PostgreSQL database before deploying a migration you cannot undo.

## Limitations

- Render's free tier may sleep when idle, which delays the first request. This behaviour is platform-specific and not configured in the repository.
- The live tracking snapshot is stored in process memory, so running several Gunicorn workers or instances gives each its own state.
- `start.sh` uses Gunicorn's default settings (no explicit worker count).
