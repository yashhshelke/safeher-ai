# AI Functionality and Limitations

This document explains what the "AI" in SafeHer AI actually does, how its scores are computed, and where it should not be trusted. It reflects the code on `main`. File paths are relative to the repository root.

**SafeHer AI is a demonstration project. It is not a certified safety product and must not replace calling emergency services (112 / 100 in India).**

## Components

| Component | File | What it is |
|---|---|---|
| Contextual score used by live tracking | `backend/tracking/services.py` | A fixed additive rule (no model) used by `/api/start-tracking`, `/api/location` and `/api/risk`. |
| ML risk engine | `backend/tracking/ml_engine.py` | A scikit-learn gradient boosting classifier with a rule-based fallback. Used by `POST /api/risk/analyze/`. |
| Agentic decision engine | `backend/agents/engine.py` | A threshold-based rule set that turns a risk score into a list of actions. Used by `POST /api/agent/trigger/`. |
| Voice SOS detection | `backend/alerts/services.py` (`process_voice`), `frontend/src/hooks/use-voice-sos*.ts` | Browser speech-to-text plus keyword matching. |
| Safe route ranking | `backend/routes/services.py` | Heuristic scoring against configured safe zones. |

## Live tracking score (`tracking/services.py`)

`risk_from_context` adds three terms and clamps the total to 0-100:

| Term | Values |
|---|---|
| Time | 35 at night (or when the night demo toggle is on), otherwise 15 |
| Area | 45 isolated demo toggle, 38 isolated, 20 normal, 12 crowded |
| Manual | 90 for an SOS, 6 for a manual source, otherwise 0 |

`safety_score = 100 - risk_score`. Status is `High Risk` at 70 and above, `Moderate` from 40, otherwise `Safe`. `alertTriggered` is true when the risk score is above 70. The idle state before tracking starts is a fixed snapshot with a safety score of 94.

## ML risk engine (`tracking/ml_engine.py`)

- **Model:** `StandardScaler` plus `GradientBoostingClassifier` (150 estimators, depth 4, learning rate 0.08, `random_state=42`).
- **Training data:** 3000 synthetic rows generated at import time with a seeded random generator. Labels come from the engine's own rule formula plus Gaussian noise. No real incident, crime or user data is used, and no model file is stored.
- **Features (9):** hour of day, is-night, area type, latitude, longitude, speed (km/h, clamped 0-200), SOS flag, route deviation (none, minor under 0.5 km, major from 0.5 km), and unsafe-zone proximity (none, nearby, inside).
- **Classes:** Low (0-30), Medium (31-70), High (71-100).
- **Output:** the class probabilities are converted to a 0-100 score using class midpoints 15, 50 and 85. An SOS forces the score to 95. The response also includes `confidence`, a human-readable `factors` map, and a numeric `risk_factors_detail` breakdown.
- **Fallback:** if training fails (for example scikit-learn cannot be imported), the engine uses the rule formula directly and reports confidence `1.0`.
- **Rule formula:** night (5 day, 30 night) + area (10 crowded, 20 normal, 40 isolated) + movement (up to 15, proportional to speed up to 100 km/h) + deviation (0, 10, 20) + unsafe zone (0, 10, 20) + SOS (60), capped at 100.

Because the classifier learns the same rule that labels its training data, it reproduces the rule rather than discovering new risk patterns. The latitude and longitude features are drawn from a Mumbai-centred range (18.8-19.2 N, 72.7-73.0 E) in training, so predictions elsewhere are extrapolations.

## Agentic decision engine (`agents/engine.py`)

| Risk score | Plan |
|---|---|
| 85 and above, or SOS | Full emergency: send SOS, alert authorities (112), notify contacts, start recording, share location, recommend safe place |
| 71 to 84 | High risk: notify contacts, share location, recommend safe place, increase monitoring (10 s) |
| 31 to 70 | Medium: share location, increase monitoring (30 s) |
| 30 and below | Low: standard monitoring (60 s) |

A route deviation of 0.5 km or more at medium risk or above adds a `RECOMMEND_SAFE_ROUTE` action at priority 1.

**The engine only decides and records.** `POST /api/agent/trigger/` saves each action to `AgentAction` with status `EXECUTED` and returns the plan. Nothing in the backend contacts authorities, starts audio or video recording, or shares live location in response to these actions. The `payload` fields (for example `duration_seconds: 300`) describe intent only.

> The README's "Agentic Response Thresholds" block lists 85 / 70 / 50. The code uses 85 / 71 / 31, as in the table above.

## SOS delivery (`alerts/services.py`)

- `dispatch_sos` creates an `EmergencyAlert` row and tries to email each trusted contact that has an email address. If the user has no contacts, it emails the user instead.
- Email goes through Resend when `RESEND_API_KEY` is set, otherwise through Django's email backend. With no SMTP credentials that backend is the console backend, which only prints to the server log.
- SMS is **simulated**. `_dispatch_alert` is a stub that logs the message and returns `delivered: true` with channel `simulated_sms`. No SMS or push message is sent. Because the stub reports `delivered: true`, check the `email` fields of `contacts_notified` rather than that flag.
- Request timeouts for email delivery are 5 seconds.

## Voice SOS

- Speech-to-text runs in the browser through `SpeechRecognition` or `webkitSpeechRecognition`. If neither exists, the hook reports `unsupported`.
- The backend checks whether the transcript contains one of `help`, `save me`, `emergency`, `danger`, `sos`, `bachao`, `madad` (`SAFEHER_VOICE_KEYWORDS`). Matching is a case-insensitive substring test.
- Confidence is `1.0` for an exact match of the whole text and `0.85` for any other match. It is a fixed value, not a model output.
- An SOS is dispatched automatically only when a keyword matches and the request includes a latitude.

Expect false positives (a phrase such as "I can help you" contains `help`) and false negatives (other languages, accents, noisy audio, unsupported browsers).

## Safe routes and safe places

- `routes/services.py` scores route options from time of day, area type and the distance from the route's middle waypoint to the nearest configured safe zone. Haversine distance is computed locally.
- `SAFEHER_SAFE_ZONES` in `backend/safeher_ai/settings.py` lists eight Mumbai locations (police stations, hospitals, railway stations). They are the fallback when Google Maps is unavailable.
- With `GOOGLE_MAPS_API_KEY` set, the backend can reverse-geocode, classify the area type, look up nearby places and request directions through Google APIs.

## Known limitations

- **Not validated.** Scores have not been tested against real safety outcomes. Treat them as illustrations.
- **Synthetic, Mumbai-centred training data.** Results outside Mumbai are not meaningful.
- **Area type and unsafe zones are inputs.** The model does not know a place is unsafe unless the client or the Google lookup says so.
- **Two scoring paths.** Live tracking and `/api/risk/analyze/` use different formulas and thresholds, so the same situation can score differently.
- **Actions are not executed.** See the agentic engine section.
- **Simulated SMS.** Only email can reach a contact.
- **Single-instance state.** The live tracking snapshot is kept in process memory (`backend/tracking/state.py`), so it is not shared between server processes.
- **Demo controls.** The night-mode and isolated-area toggles override real conditions, and are meant for demonstrations.
- **No human review or explanation guarantees.** The `factors` text is generated from the same inputs as the score, not from the model's internals.

## Improving the system

Changes that would make the documented behaviour more honest or useful include training on audited real-world data, adding real SMS or push delivery behind the existing `_dispatch_alert` hook, executing or removing the placeholder agent actions, and unifying the two scoring paths. These are suggestions, not planned work.
