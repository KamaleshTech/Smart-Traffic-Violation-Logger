# Smart Traffic Violation Logger

A production-ready Flask traffic enforcement & e-challan platform with live QR verification, analytics dashboard, audit trail, CSV exports, REST JSON API, and Vercel serverless deployment support.

## Highlights

- **Operations Command Dashboard**: KPI cards (total challans, pending balance, revenue collected, collection rate), 6-month enforcement trend chart, offense category breakdown, and live activity timeline
- **Serverless QR Verification**: High-clarity QR codes generated completely **in memory** (`/qr/<id>.png`) — zero filesystem writes, compatible with Vercel
- **Smart e-Challan Forms**: Live Indian HSRP license plate preview, quick-select offense presets with standard statutory fines, optional owner details & officer notes, and preserved form values on validation errors
- **Advanced Violation Registry**: Multi-criteria filtering (plate/owner/location, date range, status, type), sorting, pagination, filtered value summary, and formula-safe **CSV export**
- **Citizen Self-Service Portal**: Instant hero vehicle lookup, per-vehicle balance summary, online verification page, simulated multi-method payment flow (`UPI`, `Card`, `Net Banking`), printable A4 receipts, copy link & QR download
- **Security & API Ready**: CSRF protection on all form actions, `ProxyFix` HTTPS URL handling, HttpOnly/SameSite session cookies, security headers, custom `404`/`500` pages, `/health` probe, and authenticated JSON API (`/api/stats`, `/api/violations`)

## Local Development

```bash
python -m venv venv
# Windows: venv\Scripts\activate
# macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000/

Default officer credentials (configurable via env vars):
- Username: `trafficadmin`
- Password: `Traffic@123`

## Deploy to Vercel

This repo is pre-configured for Vercel serverless deployment via [`vercel.json`](vercel.json) and [`api/index.py`](api/index.py).

### What was fixed for Vercel
1. **Added `vercel.json` + `api/index.py` + `.vercelignore`** so all routes and static assets resolve reliably on Vercel Python serverless functions.
2. **Eliminated read-only disk writes**:
   - QR codes are generated in memory via `io.BytesIO()` instead of writing to `static/qrcodes/*.png`.
   - SQLite automatically falls back to writable `/tmp/traffic_violations.db` on Vercel when no PostgreSQL `DATABASE_URL` is set, and seeds demo records so fresh previews work immediately.
3. **Added PostgreSQL support (`psycopg[binary]`)**: setting `DATABASE_URL` (or `POSTGRES_URL` from Neon / Supabase / Vercel Postgres) enables full persistent storage with automatic URL normalization.
4. **Added `ProxyFix`** so generated QR codes always encode `https://<your-vercel-domain>/status/<id>`.

### Recommended Vercel Environment Variables

In **Vercel Project Settings → Environment Variables**, configure:

| Variable | Description |
| --- | --- |
| `SECRET_KEY` | Long random string used to sign session cookies and CSRF tokens |
| `DATABASE_URL` | PostgreSQL connection string (e.g., Neon or Supabase) for permanent data storage |
| `ADMIN_USERNAME` | Initial officer username (default: `trafficadmin`) |
| `ADMIN_PASSWORD` | Initial officer password (change from default in production) |
| `SEED_DEMO_DATA` | Optional `1` to seed sample violations on an empty database |

## Testing

```bash
python -m unittest discover -s tests -v
```
