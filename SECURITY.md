# Security Policy

SafeHer AI handles location data, emergency contacts and SOS alerts, so security and privacy reports are taken seriously.

## Reporting a vulnerability

Please do not open a public issue for a security problem.

- Email **yashshelke276@gmail.com** with the subject `SafeHer AI security report`. This is the address listed on the maintainer's public GitHub profile.
- Include the affected endpoint or file, steps to reproduce, the impact you expect, and any suggested fix.
- Do not include real personal data, real location traces or live credentials in the report.

This is a personal project maintained by one person, so there is no fixed response-time commitment. Reports are read and answered on a best-effort basis.

## Supported versions

Only the latest commit on `main` and the deployed app at <https://safeher-ai-five.vercel.app> are supported. There are no versioned releases.

## Scope

In scope: the Django backend in `backend/`, the React frontend in `frontend/`, and the deployment files `render.yaml`, `Procfile` and `frontend/vercel.json`.

Out of scope: third-party services (Google Maps, Resend, Render, Vercel), social engineering, denial-of-service testing against the hosted app, and automated scanning that generates large volumes of requests or SOS emails.

Never trigger SOS alerts against real contacts when testing. Use your own test account and your own email address.

## Current security posture

This section describes what the code on `main` does today (commit `dc92a51`). Several open pull requests change these points. When one is merged, update the matching row.

| Area | Behaviour on `main` | Related open PR |
|---|---|---|
| Authentication | JWT through `djangorestframework-simplejwt`. Access tokens last 2 hours, refresh tokens 7 days. Refresh tokens rotate and rotated tokens are blacklisted. | |
| Default API permission | `DEFAULT_PERMISSION_CLASSES` is `AllowAny`, so the API is open unless a view overrides it. A comment in `settings.py` says this keeps the frontend working without auth headers. Some responses are therefore not scoped to a signed-in user. | #19 |
| Secret key | `DJANGO_SECRET_KEY` falls back to `unsafe-development-secret-key` when unset. `render.yaml` does not set it, so it must be added in the host dashboard. | #2 |
| Debug mode | `DJANGO_DEBUG` defaults to on (`1`). `render.yaml` sets it to `0`. | |
| Allowed hosts and CORS | `ALLOWED_HOSTS = ["*"]` and `CORS_ALLOW_ALL_ORIGINS = True`. | #2 |
| HTTPS settings | No HSTS, secure-cookie or SSL-redirect settings. | #22 |
| Rate limiting | None on login, registration, SOS or other endpoints. | #23 |
| Token storage | The frontend keeps the session (including tokens) in `window.localStorage` (`AuthProvider.tsx`). Any script running on the page can read it. | |
| Password rules | Django's four default validators are enabled. | |
| Secrets in the repo | `.env`, `*.sqlite3` and `db.sqlite3` are git-ignored. Keys are read from environment variables. | |

Because of the points above, treat the current deployment as a demonstration and do not rely on it for real emergencies.

## Privacy: data the app stores

| Data | Model | Source |
|---|---|---|
| Account details (username, email, phone) | `accounts.User` | Registration |
| Trusted contacts (name, phone, email, relationship) | `accounts.EmergencyContact` | Contacts screen |
| Location points, area type, speed | `tracking.LocationLog` | Live tracking |
| Risk results with coordinates and factors | `tracking.RiskAnalysis` | Risk analysis |
| SOS and alert records with coordinates, message and notified contacts | `alerts.EmergencyAlert` | SOS and alerts |
| Voice trigger records with the matched keyword and the transcribed text | `alerts.VoiceTrigger` | Voice SOS |
| Agent decisions with coordinates in the payload | `agents.AgentAction` | Agent engine |

Notes:

- Records can be saved with `session_id = "anonymous"` and no user when the request is unauthenticated.
- Voice recognition uses the browser's `SpeechRecognition` / `webkitSpeechRecognition` API. Depending on the browser, audio may be processed by the browser vendor's speech service. The backend receives only the transcribed text.
- Browser geolocation (`navigator.geolocation.watchPosition`) is used for tracking. If it is unavailable, the app falls back to a fixed Mumbai CST location.
- SOS emails contain the contact's name, a place label, coordinates and a Google Maps link, and are sent through Resend (when `RESEND_API_KEY` is set) or the configured SMTP/console email backend.
- When `GOOGLE_MAPS_API_KEY` is set, coordinates are sent to Google for reverse geocoding and place lookup. The browser-side key (`VITE_GOOGLE_MAPS_API_KEY`) is visible to anyone using the site, so restrict it by HTTP referrer in the Google Cloud console.
- There is no data retention or deletion policy in the code. Rows stay in the database until an administrator removes them.

## Guidance for deployers

1. Set a strong, unique `DJANGO_SECRET_KEY`. Never use the fallback value.
2. Keep `DJANGO_DEBUG=0` in production.
3. Provide `DATABASE_URL` for PostgreSQL rather than SQLite.
4. Store `RESEND_API_KEY`, SMTP credentials and `GOOGLE_MAPS_API_KEY` only in the host's environment settings. Never commit them.
5. Restrict Google Maps API keys by referrer (browser key) and by API (server key).
6. Review `ALLOWED_HOSTS` and CORS before exposing the API publicly.
7. Rotate any key that was ever pasted into an issue, a log or a commit.

## Safe testing

- Use throwaway accounts and your own contacts.
- With no SMTP credentials the backend uses the console email backend, so SOS emails are printed to the server log instead of being sent.
- Phone alerts are simulated. `_dispatch_alert` in `backend/alerts/services.py` only logs the message and reports a `simulated_sms` channel.
