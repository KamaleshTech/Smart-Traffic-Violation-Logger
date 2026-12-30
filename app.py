from collections import Counter, defaultdict
import csv
from datetime import date, datetime
from functools import wraps
import io
import os
import secrets
import tempfile
from urllib.parse import urlparse

import qrcode
from qrcode.constants import ERROR_CORRECT_M
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, or_
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from models import (
    PAYMENT_METHODS,
    VIOLATION_FINE_MAP,
    VIOLATION_TYPES,
    VIOLATION_TYPE_NAMES,
    AuditLog,
    User,
    Violation,
    db,
    ensure_schema_upgrades,
    seed_demo_data,
    utc_now,
)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IS_VERCEL = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))

DEFAULT_OFFICER_USERNAME = os.environ.get("ADMIN_USERNAME", "trafficadmin")
DEFAULT_OFFICER_PASSWORD = os.environ.get("ADMIN_PASSWORD", "Traffic@123")
ALLOWED_PAYMENT_METHODS = {item["id"] for item in PAYMENT_METHODS}


def resolve_database_uri():
    """Choose PostgreSQL when configured, /tmp SQLite on Vercel, or local instance SQLite."""
    raw_url = (
        os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_URL")
        or os.environ.get("POSTGRES_PRISMA_URL")
        or ""
    ).strip()

    if raw_url:
        if raw_url.startswith("postgres://"):
            return "postgresql+psycopg://" + raw_url[len("postgres://") :], True
        if raw_url.startswith("postgresql://") and "+psycopg" not in raw_url.split("://", 1)[0]:
            return "postgresql+psycopg://" + raw_url[len("postgresql://") :], True
        return raw_url, True

    if IS_VERCEL:
        # Vercel's deployment filesystem is read-only; temp dir (/tmp on Linux) is writable per instance.
        tmp_path = os.path.join(tempfile.gettempdir(), "traffic_violations.db").replace("\\", "/")
        return f"sqlite:///{tmp_path}", False

    instance_dir = os.path.join(BASE_DIR, "instance")
    os.makedirs(instance_dir, exist_ok=True)
    db_path = os.path.join(instance_dir, "traffic_violations.db").replace("\\", "/")
    return f"sqlite:///{db_path}", True


def is_safe_redirect(target):
    if not target:
        return False
    parsed = urlparse(target)
    return (
        not parsed.scheme
        and not parsed.netloc
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
    )


def sanitize_csv_cell(value):
    """Prevent spreadsheet formula injection in exported CSV files."""
    text_val = str(value if value is not None else "")
    if text_val and text_val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text_val
    return text_val


def format_plate(plate):
    """Format an uppercase Indian vehicle registration string for clean display."""
    clean = "".join(ch for ch in (plate or "").upper() if ch.isalnum())
    if len(clean) >= 8 and clean[:2].isalpha() and clean[2:4].isdigit():
        rest = clean[4:]
        split_idx = 0
        while split_idx < len(rest) and rest[split_idx].isalpha():
            split_idx += 1
        series = rest[:split_idx]
        number = rest[split_idx:]
        if series and number:
            return f"{clean[:2]} {clean[2:4]} {series} {number}"
    return (plate or "").strip().upper()


def log_activity(action, summary, entity_type="violation", entity_id=None, actor=None):
    if actor is None:
        actor = session.get("username") or "system"
    entry = AuditLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        actor=actor,
        summary=summary[:255],
    )
    db.session.add(entry)


def login_required(view_function):
    @wraps(view_function)
    def wrapped_view(*args, **kwargs):
        if not session.get("logged_in"):
            flash("Please sign in as an officer to continue.", "danger")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view_function(*args, **kwargs)

    return wrapped_view


def api_login_required(view_function):
    @wraps(view_function)
    def wrapped_view(*args, **kwargs):
        if not session.get("logged_in"):
            return jsonify({"error": "Authentication required."}), 401
        return view_function(*args, **kwargs)

    return wrapped_view


def get_violation_payload(form_data):
    vehicle_number = "".join(
        ch for ch in form_data.get("vehicle_number", "").strip().upper() if ch.isalnum() or ch == "-"
    ).replace("-", "")
    owner_name = form_data.get("owner_name", "").strip()
    violation_type = form_data.get("violation_type", "").strip()
    location = form_data.get("location", "").strip()
    violation_date_text = form_data.get("violation_date", "").strip()
    fine_amount_text = form_data.get("fine_amount", "").strip()
    notes = form_data.get("notes", "").strip()

    errors = []

    if not vehicle_number:
        errors.append("Vehicle number is required.")
    elif len(vehicle_number) < 4 or len(vehicle_number) > 20:
        errors.append("Vehicle number must be between 4 and 20 characters.")

    if not violation_type:
        errors.append("Violation type is required.")

    if not location:
        errors.append("Location is required.")

    if len(owner_name) > 120:
        errors.append("Owner name cannot exceed 120 characters.")

    violation_date = None
    if not violation_date_text:
        errors.append("Violation date is required.")
    else:
        try:
            violation_date = datetime.strptime(violation_date_text, "%Y-%m-%d").date()
        except ValueError:
            errors.append("Please provide a valid violation date.")

    fine_amount = None
    if not fine_amount_text:
        errors.append("Fine amount is required.")
    else:
        try:
            fine_amount = round(float(fine_amount_text), 2)
            if fine_amount < 0 or fine_amount > 1_000_000:
                raise ValueError
        except ValueError:
            errors.append("Fine amount must be a valid amount between 0 and 1,000,000.")
            fine_amount = None

    raw = {
        "vehicle_number": vehicle_number,
        "owner_name": owner_name,
        "violation_type": violation_type,
        "location": location,
        "violation_date": violation_date_text,
        "fine_amount": fine_amount_text,
        "notes": notes,
    }

    if errors:
        return {"ok": False, "errors": errors, "raw": raw}

    return {
        "ok": True,
        "vehicle_number": vehicle_number,
        "owner_name": owner_name or None,
        "violation_type": violation_type,
        "location": location,
        "violation_date": violation_date,
        "fine_amount": fine_amount,
        "notes": notes or None,
        "raw": raw,
    }


def build_qr_png_bytes(target_url):
    """Generate a crisp QR code PNG entirely in memory (no filesystem writes)."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(target_url)
    qr.make(fit=True)

    qr_image = qr.make_image(fill_color="#121518", back_color="#ffffff")
    buffer = io.BytesIO()
    qr_image.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


def build_filtered_violation_query(args):
    """Apply consistent filtering and sorting across history view, CSV export, and API."""
    query = Violation.query

    vehicle_number = args.get("vehicle_number", "").strip()
    date_text = args.get("date", "").strip()
    date_from_text = args.get("date_from", "").strip()
    date_to_text = args.get("date_to", "").strip()
    status = args.get("status", "").strip()
    violation_type = args.get("violation_type", "").strip()
    sort_key = args.get("sort", "newest").strip()

    if vehicle_number:
        pattern = f"%{vehicle_number}%"
        compact = f"%{vehicle_number.replace(' ', '').replace('-', '')}%"
        query = query.filter(
            or_(
                Violation.vehicle_number.ilike(compact),
                Violation.owner_name.ilike(pattern),
                Violation.location.ilike(pattern),
            )
        )

    if date_text:
        try:
            selected_date = datetime.strptime(date_text, "%Y-%m-%d").date()
            query = query.filter(Violation.violation_date == selected_date)
        except ValueError:
            pass

    if date_from_text:
        try:
            start_date = datetime.strptime(date_from_text, "%Y-%m-%d").date()
            query = query.filter(Violation.violation_date >= start_date)
        except ValueError:
            pass

    if date_to_text:
        try:
            end_date = datetime.strptime(date_to_text, "%Y-%m-%d").date()
            query = query.filter(Violation.violation_date <= end_date)
        except ValueError:
            pass

    if status in ("Paid", "Unpaid"):
        query = query.filter(Violation.status == status)

    if violation_type:
        query = query.filter(Violation.violation_type == violation_type)

    sort_map = {
        "newest": (Violation.violation_date.desc(), Violation.id.desc()),
        "oldest": (Violation.violation_date.asc(), Violation.id.asc()),
        "fine_high": (Violation.fine_amount.desc(), Violation.id.desc()),
        "fine_low": (Violation.fine_amount.asc(), Violation.id.desc()),
    }
    order_clauses = sort_map.get(sort_key, sort_map["newest"])
    query = query.order_by(*order_clauses)

    return query, sort_key


def build_month_buckets(months=6):
    today = date.today()
    buckets = []
    year = today.year
    month = today.month
    for _ in range(months):
        buckets.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    buckets.reverse()
    return buckets


def build_dashboard_analytics():
    """Aggregate KPIs, trend series, and category breakdown for the officer dashboard."""
    all_violations = Violation.query.all()
    total_violations = len(all_violations)
    paid_list = [v for v in all_violations if v.status == "Paid"]
    unpaid_list = [v for v in all_violations if v.status != "Paid"]

    total_fines = round(sum(float(v.fine_amount) for v in all_violations), 2)
    collected_revenue = round(sum(float(v.fine_amount) for v in paid_list), 2)
    pending_revenue = round(sum(float(v.fine_amount) for v in unpaid_list), 2)
    collection_rate = round((collected_revenue / total_fines) * 100, 1) if total_fines > 0 else 0.0

    today = date.today()
    today_count = sum(1 for v in all_violations if v.violation_date == today)

    vehicle_counts = Counter(v.vehicle_number for v in all_violations)
    repeat_offenders = sum(1 for count in vehicle_counts.values() if count > 1)

    # 6-month trend series
    buckets = build_month_buckets(6)
    bucket_labels = [date(y, m, 1).strftime("%b %y") for y, m in buckets]
    count_by_month = defaultdict(int)
    revenue_by_month = defaultdict(float)

    for v in all_violations:
        if not v.violation_date:
            continue
        key = (v.violation_date.year, v.violation_date.month)
        count_by_month[key] += 1
        if v.status == "Paid":
            revenue_by_month[key] += float(v.fine_amount)

    trend_counts = [count_by_month[b] for b in buckets]
    trend_revenue = [round(revenue_by_month[b], 2) for b in buckets]

    # Violation type breakdown (sorted descending by count)
    type_counts = Counter(v.violation_type for v in all_violations)
    top_types = type_counts.most_common(6)
    type_labels = [item[0] for item in top_types]
    type_values = [item[1] for item in top_types]

    return {
        "total_violations": total_violations,
        "paid_violations": len(paid_list),
        "unpaid_violations": len(unpaid_list),
        "total_fines": total_fines,
        "collected_revenue": collected_revenue,
        "pending_revenue": pending_revenue,
        "collection_rate": collection_rate,
        "today_count": today_count,
        "repeat_offenders": repeat_offenders,
        "charts": {
            "months": bucket_labels,
            "counts": trend_counts,
            "revenue": trend_revenue,
            "type_labels": type_labels,
            "type_values": type_values,
        },
    }


def _get_or_create_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


def create_app(test_config=None):
    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "templates"),
        static_folder=os.path.join(BASE_DIR, "static"),
    )

    # Ensure url_for(..., _external=True) honors HTTPS headers behind Vercel's proxy.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db_uri, is_persistent = resolve_database_uri()

    secret_key = os.environ.get("SECRET_KEY", "").strip()
    if not secret_key:
        secret_key = "smart-traffic-violation-logger-dev-secret-change-me"

    app.config.update(
        SECRET_KEY=secret_key,
        SQLALCHEMY_DATABASE_URI=db_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={
            "pool_pre_ping": True,
            "pool_recycle": 300,
        },
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=IS_VERCEL,
        WTF_CSRF_ENABLED=True,
        DB_PERSISTENT=is_persistent,
    )

    if test_config:
        app.config.update(test_config)
        # SQLite :memory: rejects pool_recycle in some configs; keep engine options clean.
        if str(app.config.get("SQLALCHEMY_DATABASE_URI", "")).startswith("sqlite://"):
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {}
    elif db_uri.startswith("sqlite://"):
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {}

    db.init_app(app)

    with app.app_context():
        db.create_all()
        ensure_schema_upgrades()

        if User.query.first() is None:
            default_user = User(
                username=DEFAULT_OFFICER_USERNAME,
                password_hash=generate_password_hash(DEFAULT_OFFICER_PASSWORD),
                full_name="Chief Traffic Officer",
                role="Administrator",
            )
            db.session.add(default_user)
            db.session.commit()

        should_seed = (
            os.environ.get("SEED_DEMO_DATA", "").strip() == "1"
            or (IS_VERCEL and not app.config.get("DB_PERSISTENT", True))
        )
        if should_seed and not app.config.get("TESTING"):
            seed_demo_data(DEFAULT_OFFICER_USERNAME)

    # ------------------------------------------------------------------
    # Request hooks, Jinja helpers, and security headers
    # ------------------------------------------------------------------

    @app.context_processor
    def inject_globals():
        return {
            "csrf_token": _get_or_create_csrf_token,
            "violation_types": VIOLATION_TYPES,
            "violation_type_names": VIOLATION_TYPE_NAMES,
            "violation_fine_map": VIOLATION_FINE_MAP,
            "payment_methods": PAYMENT_METHODS,
            "format_plate": format_plate,
            "today_iso": date.today().isoformat(),
            "current_year": date.today().year,
            "ephemeral_storage": IS_VERCEL and not app.config.get("DB_PERSISTENT", True),
        }

    @app.before_request
    def protect_csrf():
        if not app.config.get("WTF_CSRF_ENABLED", True):
            return
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            # Skip CSRF only for explicit non-cookie API calls if needed; browser forms always include token.
            if request.path.startswith("/api/"):
                return
            expected = session.get("_csrf_token")
            submitted = (
                request.form.get("csrf_token")
                or request.headers.get("X-CSRF-Token")
                or ""
            )
            if not expected or not secrets.compare_digest(expected, submitted):
                flash("Your session expired or the security token was invalid. Please try again.", "danger")
                return redirect(request.referrer or url_for("index"))

    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    # ------------------------------------------------------------------
    # Health & public routes
    # ------------------------------------------------------------------

    @app.route("/health")
    def health():
        try:
            db.session.execute(func.count(Violation.id))
            db_ok = True
        except Exception:
            db_ok = False
        return jsonify(
            {
                "status": "ok" if db_ok else "degraded",
                "database": db.engine.dialect.name,
                "persistent": bool(app.config.get("DB_PERSISTENT", True)),
                "vercel": IS_VERCEL,
            }
        ), (200 if db_ok else 503)

    @app.route("/favicon.ico")
    def favicon():
        return send_file(
            os.path.join(app.static_folder, "img", "favicon.svg"),
            mimetype="image/svg+xml",
        )

    @app.route("/qr/<int:violation_id>.png")
    def violation_qr(violation_id):
        violation = db.get_or_404(Violation, violation_id)
        public_url = url_for("public_status", violation_id=violation.id, _external=True)
        png_buffer = build_qr_png_bytes(public_url)

        as_download = request.args.get("download") == "1"
        response = send_file(
            png_buffer,
            mimetype="image/png",
            as_attachment=as_download,
            download_name=f"{violation.challan_code}-QR.png",
        )
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    @app.route("/")
    def index():
        if not session.get("logged_in"):
            total_public = Violation.query.count()
            paid_public = Violation.query.filter_by(status="Paid").count()
            return render_template(
                "index.html",
                dashboard=False,
                public_stats={
                    "total": total_public,
                    "paid": paid_public,
                },
            )

        analytics = build_dashboard_analytics()
        recent_violations = Violation.query.order_by(Violation.id.desc()).limit(6).all()
        recent_activity = AuditLog.query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(6).all()

        return render_template(
            "index.html",
            dashboard=True,
            recent_violations=recent_violations,
            recent_activity=recent_activity,
            **analytics,
        )

    @app.route("/check-violation")
    def check_violation():
        vehicle_number = request.args.get("vehicle_number", "").strip().upper()
        compact_query = "".join(ch for ch in vehicle_number if ch.isalnum())

        violations = []
        searched = bool(vehicle_number)
        summary = {"total": 0, "unpaid": 0, "paid": 0, "pending_amount": 0.0, "paid_amount": 0.0}

        if compact_query:
            violations = (
                Violation.query
                .filter(Violation.vehicle_number.ilike(compact_query))
                .order_by(Violation.violation_date.desc(), Violation.id.desc())
                .all()
            )
            summary["total"] = len(violations)
            summary["unpaid"] = sum(1 for v in violations if v.status != "Paid")
            summary["paid"] = sum(1 for v in violations if v.status == "Paid")
            summary["pending_amount"] = round(
                sum(float(v.fine_amount) for v in violations if v.status != "Paid"), 2
            )
            summary["paid_amount"] = round(
                sum(float(v.fine_amount) for v in violations if v.status == "Paid"), 2
            )

        return render_template(
            "vehicle_search.html",
            vehicle_number=compact_query or vehicle_number,
            violations=violations,
            searched=searched,
            summary=summary,
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("logged_in"):
            return redirect(url_for("index"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            next_page = request.form.get("next", "").strip()

            if not username or not password:
                flash("Username and password are required.", "danger")
                return render_template("login.html", next_page=next_page)

            user = User.query.filter_by(username=username).first()

            if user and check_password_hash(user.password_hash, password):
                session.clear()
                session["logged_in"] = True
                session["user_id"] = user.id
                session["username"] = user.username
                session["full_name"] = user.full_name or user.username
                _get_or_create_csrf_token()

                log_activity(
                    "officer.login",
                    f"Officer {user.username} signed into the command portal.",
                    entity_type="user",
                    entity_id=user.id,
                    actor=user.username,
                )
                db.session.commit()

                if is_safe_redirect(next_page):
                    return redirect(next_page)

                flash(f"Welcome back, {user.full_name or user.username}.", "success")
                return redirect(url_for("index"))

            flash("Invalid username or password.", "danger")
            return render_template("login.html", next_page=next_page, entered_username=username)

        return render_template("login.html", next_page=request.args.get("next", ""))

    @app.route("/logout")
    def logout():
        actor = session.get("username")
        if actor:
            log_activity(
                "officer.logout",
                f"Officer {actor} signed out.",
                entity_type="user",
                actor=actor,
            )
            db.session.commit()
        session.clear()
        flash("You have been signed out safely.", "success")
        return redirect(url_for("index"))

    @app.route("/status/<int:violation_id>")
    def public_status(violation_id):
        violation = db.get_or_404(Violation, violation_id)
        qr_image_url = url_for("violation_qr", violation_id=violation.id)
        qr_download_url = url_for("violation_qr", violation_id=violation.id, download=1)
        public_verify_url = url_for("public_status", violation_id=violation.id, _external=True)

        return render_template(
            "public_status.html",
            violation=violation,
            qr_image_url=qr_image_url,
            qr_download_url=qr_download_url,
            public_verify_url=public_verify_url,
        )

    @app.route("/payment/<int:violation_id>", methods=["GET", "POST"])
    def make_payment(violation_id):
        violation = db.get_or_404(Violation, violation_id)

        if violation.status == "Paid":
            flash("This challan is already settled.", "success")
            return redirect(url_for("public_status", violation_id=violation.id))

        if request.method == "POST":
            confirmation = request.form.get("payment_confirmation", "").strip()
            method = request.form.get("payment_method", "UPI").strip()
            if method not in ALLOWED_PAYMENT_METHODS:
                method = "UPI"

            if confirmation != "confirm":
                flash("Please confirm the payment to continue.", "danger")
                return render_template("payment.html", violation=violation)

            violation.status = "Paid"
            violation.payment_method = method
            violation.paid_at = utc_now()
            log_activity(
                "violation.paid",
                f"Challan {violation.challan_code} ({violation.vehicle_number}) paid via {method} (₹{violation.fine_amount:,.2f}).",
                entity_id=violation.id,
                actor="citizen",
            )
            db.session.commit()

            flash(
                f"Payment confirmed via {method} (demo flow — no real transaction occurred).",
                "success",
            )
            return redirect(url_for("public_status", violation_id=violation.id))

        return render_template("payment.html", violation=violation)

    # ------------------------------------------------------------------
    # Officer management routes
    # ------------------------------------------------------------------

    @app.route("/add-violation", methods=["GET", "POST"])
    @login_required
    def add_violation():
        if request.method == "POST":
            payload = get_violation_payload(request.form)

            if not payload["ok"]:
                for message in payload["errors"]:
                    flash(message, "danger")
                return render_template("add_violation.html", form_data=payload["raw"]), 400

            violation = Violation(
                vehicle_number=payload["vehicle_number"],
                owner_name=payload["owner_name"],
                violation_type=payload["violation_type"],
                location=payload["location"],
                violation_date=payload["violation_date"],
                fine_amount=payload["fine_amount"],
                status="Unpaid",
                notes=payload["notes"],
                issued_by=session.get("username", "officer"),
            )

            db.session.add(violation)
            db.session.flush()
            log_activity(
                "violation.created",
                f"Logged {violation.violation_type} for {violation.vehicle_number} (₹{violation.fine_amount:,.2f}).",
                entity_id=violation.id,
            )
            db.session.commit()

            flash(f"Challan {violation.challan_code} created successfully.", "success")
            return redirect(url_for("challan", violation_id=violation.id))

        return render_template("add_violation.html", form_data={})

    @app.route("/history")
    @login_required
    def history():
        query, sort_key = build_filtered_violation_query(request.args)

        page = max(request.args.get("page", 1, type=int), 1)
        per_page = 12
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)

        filtered_total = query.count()
        filtered_amount = round(
            sum(float(v.fine_amount) for v in query.all()), 2
        ) if filtered_total else 0.0

        active_filters = sum(
            1
            for key in ("vehicle_number", "date", "date_from", "date_to", "status", "violation_type")
            if request.args.get(key, "").strip()
        )

        # Preserve filters across pagination links
        filter_params = {
            k: v
            for k, v in request.args.items()
            if k != "page" and str(v).strip()
        }

        return render_template(
            "history.html",
            violations=pagination.items,
            pagination=pagination,
            filtered_total=filtered_total,
            filtered_amount=filtered_amount,
            sort_key=sort_key,
            active_filters=active_filters,
            filter_params=filter_params,
        )

    @app.route("/export/violations.csv")
    @login_required
    def export_violations_csv():
        query, _ = build_filtered_violation_query(request.args)
        rows = query.all()

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Challan Code",
            "ID",
            "Vehicle Number",
            "Owner Name",
            "Violation Type",
            "Location",
            "Violation Date",
            "Fine Amount (INR)",
            "Status",
            "Payment Method",
            "Paid At (UTC)",
            "Issued By",
            "Notes",
        ])

        for v in rows:
            writer.writerow([
                sanitize_csv_cell(v.challan_code),
                v.id,
                sanitize_csv_cell(v.vehicle_number),
                sanitize_csv_cell(v.owner_name or ""),
                sanitize_csv_cell(v.violation_type),
                sanitize_csv_cell(v.location),
                v.violation_date.isoformat() if v.violation_date else "",
                f"{float(v.fine_amount):.2f}",
                sanitize_csv_cell(v.status),
                sanitize_csv_cell(v.payment_method or ""),
                v.paid_at.isoformat(sep=" ", timespec="seconds") if v.paid_at else "",
                sanitize_csv_cell(v.issued_by or ""),
                sanitize_csv_cell(v.notes or ""),
            ])

        mem = io.BytesIO(output.getvalue().encode("utf-8-sig"))
        mem.seek(0)
        stamp = date.today().isoformat()
        return send_file(
            mem,
            mimetype="text/csv",
            as_attachment=True,
            download_name=f"traffic-violations-{stamp}.csv",
        )

    @app.route("/update-status/<int:violation_id>", methods=["POST"])
    @login_required
    def update_status(violation_id):
        violation = db.get_or_404(Violation, violation_id)

        if violation.status == "Unpaid":
            violation.status = "Paid"
            violation.payment_method = violation.payment_method or "Officer Verified"
            violation.paid_at = utc_now()
        else:
            violation.status = "Unpaid"
            violation.payment_method = None
            violation.paid_at = None

        log_activity(
            "violation.status_changed",
            f"Marked {violation.challan_code} ({violation.vehicle_number}) as {violation.status}.",
            entity_id=violation.id,
        )
        db.session.commit()

        flash(f"Challan {violation.challan_code} is now {violation.status}.", "success")

        referrer = request.referrer
        if referrer and urlparse(referrer).netloc == request.host:
            return redirect(referrer)
        return redirect(url_for("history"))

    @app.route("/edit-violation/<int:violation_id>", methods=["GET", "POST"])
    @login_required
    def edit_violation(violation_id):
        violation = db.get_or_404(Violation, violation_id)

        if request.method == "POST":
            payload = get_violation_payload(request.form)

            if not payload["ok"]:
                for message in payload["errors"]:
                    flash(message, "danger")
                return render_template(
                    "edit_violation.html",
                    violation=violation,
                    form_data=payload["raw"],
                ), 400

            violation.vehicle_number = payload["vehicle_number"]
            violation.owner_name = payload["owner_name"]
            violation.violation_type = payload["violation_type"]
            violation.location = payload["location"]
            violation.violation_date = payload["violation_date"]
            violation.fine_amount = payload["fine_amount"]
            violation.notes = payload["notes"]

            log_activity(
                "violation.updated",
                f"Updated {violation.challan_code} ({violation.vehicle_number}).",
                entity_id=violation.id,
            )
            db.session.commit()

            flash(f"Challan {violation.challan_code} updated successfully.", "success")
            return redirect(url_for("history"))

        return render_template("edit_violation.html", violation=violation, form_data=None)

    @app.route("/delete-violation/<int:violation_id>", methods=["POST"])
    @login_required
    def delete_violation(violation_id):
        violation = db.get_or_404(Violation, violation_id)
        code = violation.challan_code
        plate = violation.vehicle_number

        log_activity(
            "violation.deleted",
            f"Deleted {code} ({plate}).",
            entity_id=violation.id,
        )
        db.session.delete(violation)
        db.session.commit()

        flash(f"Challan {code} deleted successfully.", "success")
        return redirect(url_for("history"))

    @app.route("/challan/<int:violation_id>")
    @login_required
    def challan(violation_id):
        violation = db.get_or_404(Violation, violation_id)
        qr_image_url = url_for("violation_qr", violation_id=violation.id)
        qr_download_url = url_for("violation_qr", violation_id=violation.id, download=1)
        public_verify_url = url_for("public_status", violation_id=violation.id, _external=True)

        return render_template(
            "challan.html",
            violation=violation,
            qr_image_url=qr_image_url,
            qr_download_url=qr_download_url,
            public_verify_url=public_verify_url,
        )

    # ------------------------------------------------------------------
    # REST JSON API (for integrations & future SPA/mobile clients)
    # ------------------------------------------------------------------

    @app.route("/api/stats")
    @api_login_required
    def api_stats():
        return jsonify(build_dashboard_analytics())

    @app.route("/api/violations")
    @api_login_required
    def api_violations():
        query, _ = build_filtered_violation_query(request.args)
        page = max(request.args.get("page", 1, type=int), 1)
        per_page = min(max(request.args.get("per_page", 20, type=int), 1), 100)
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        return jsonify(
            {
                "items": [v.to_dict() for v in pagination.items],
                "page": pagination.page,
                "per_page": pagination.per_page,
                "total": pagination.total,
                "pages": pagination.pages,
            }
        )

    @app.route("/api/violations/<int:violation_id>")
    @api_login_required
    def api_violation_detail(violation_id):
        violation = Violation.query.get(violation_id)
        if not violation:
            return jsonify({"error": "Violation not found."}), 404
        return jsonify(violation.to_dict())

    # ------------------------------------------------------------------
    # Error handlers
    # ------------------------------------------------------------------

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Resource not found."}), 404
        return render_template("error.html", code=404, title="Page not found", message="The record or page you requested does not exist or has been removed."), 404

    @app.errorhandler(500)
    def server_error(error):
        db.session.rollback()
        if request.path.startswith("/api/"):
            return jsonify({"error": "Internal server error."}), 500
        return render_template("error.html", code=500, title="Something went wrong", message="An unexpected server error occurred. Please try again in a moment."), 500

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
