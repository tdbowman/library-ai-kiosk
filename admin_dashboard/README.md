# Admin dashboard

A password-protected web dashboard for library staff, showing how the kiosk is
used: questions per day, the questions and answers themselves, response times,
when people ask and about what, and errors. It reads the analytics tables the
kiosk writes (PostgreSQL `library_stats`) and changes nothing in them, except
through the **Clean Up Test Data** form, which deletes records between two dates.

## Run it

It uses the kiosk's `.env` (one folder up). It won't start until `ADMIN_USERNAME`,
`ADMIN_PASSWORD` and `ADMIN_SECRET_KEY` are set to real values (see `.env.example`).

**As a service** (HTTPS on port 5000, restarted if it stops): `run-admin.sh`, started by
`deploy/launchd/edu.example.kiosk.admin.plist` on a Mac or
`deploy/systemd/library-kiosk-admin.service` on Linux. See `docs/DEPLOYMENT.md`.

**For development**, on this computer only:

```bash
source ../venv/bin/activate
python app.py          # http://127.0.0.1:5000
```

Only staff should be able to reach port 5000: ask IT to limit it to staff networks.

## Pages

| Page | Shows |
|---|---|
| Dashboard (`/`) | Questions per day, success rate, recent errors, failed questions; Clean Up Test Data |
| Queries (`/queries`) | Every question with its answer, newest first |
| Response times (`/response-times`) | Answer times by day and hour |
| Research (`/research`) | Questions by hour and weekday, common topics and keywords; CSV export (`/export-research`) |

Most pages take `?days=N` to set the period they cover.
