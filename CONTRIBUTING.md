# Contributing to SafeHer AI

Thanks for helping improve SafeHer AI. This project is MIT licensed (see [LICENSE](LICENSE)). The full setup and architecture are in the [README](README.md). This guide covers the day-to-day workflow.

## Prerequisites

- Python 3.11 (the version used by `render.yaml`)
- Node.js 20 and npm

## Local setup

Backend (from the repository root):

```bash
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver 8000
```

Frontend (in a second terminal):

```bash
cd frontend
npm ci                           # installs exactly what package-lock.json lists
npm run dev                      # http://localhost:8080, proxies /api to port 8000
```

With `DJANGO_DEBUG` unset the backend runs in development mode. It uses SQLite, a development secret key, and allows `localhost` plus the Vite dev origins. To load variables from `backend/.env`, install `python-dotenv` (`pip install python-dotenv`). It is optional and not in `requirements.txt`.

Never commit `.env` files, API keys or real secrets. For production variables and how to generate a secret key, see [Configuration](README.md#configuration) in the README.

## Checks to run before opening a PR

```bash
# Backend, from backend/
python manage.py check
python manage.py makemigrations --check --dry-run   # fails if a model change has no migration
python manage.py test

# Frontend, from frontend/
npm run lint
npx tsc -p tsconfig.app.json --noEmit
npm test
npm run build
```

Run the checks that cover the files you changed, and say in the PR which ones you ran. If you change a Django model, commit the migration with it.

## Branches, commits and pull requests

- Branch from `main` with a descriptive name such as `fix/...`, `feat/...`, `docs/...` or `ci/...`.
- Keep each PR to one reviewable change. Do not mix refactors with fixes.
- Write commit messages in the conventional style used in this repository (`fix(backend): ...`, `docs: ...`).
- In the PR description, explain what changed and why, and list how you validated it. Include screenshots for UI changes.
- Do not merge your own PR without the maintainer's approval.

## Credits and attribution

This repository is an independent copy of [atharva-404/safeher-ai](https://github.com/atharva-404/safeher-ai). The original commits, authorship and license are preserved. Keep them intact.

- If someone else contributes to your change, credit them with a `Co-authored-by:` trailer in the commit message, using the name and email they use for their own commits.
- In issues, PR descriptions and comments, refer to people in plain text or with a profile link. Avoid `@`-mentioning people who are not part of the discussion, because it sends them a notification.

## Security

Do not open a public issue for a vulnerability or post secrets in a PR. Contact the maintainer privately through the contact details on their GitHub profile.
