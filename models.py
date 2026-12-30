from datetime import date, datetime, timedelta, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text


db = SQLAlchemy()


def utc_now():
    """Return a timezone-naive UTC timestamp for SQLite/Postgres consistency."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Single source of truth for violation categories and suggested standard fines (INR)
VIOLATION_TYPES = [
    {"name": "No Helmet", "default_fine": 1000.0, "icon": "bi-shield-exclamation"},
    {"name": "Overspeeding", "default_fine": 2000.0, "icon": "bi-speedometer2"},
    {"name": "Signal Violation", "default_fine": 1000.0, "icon": "bi-stoplights"},
    {"name": "Drunk Driving", "default_fine": 10000.0, "icon": "bi-exclamation-triangle"},
    {"name": "No Seat Belt", "default_fine": 1000.0, "icon": "bi-person-slash"},
    {"name": "Wrong Parking", "default_fine": 500.0, "icon": "bi-sign-no-parking"},
    {"name": "Triple Riding", "default_fine": 1000.0, "icon": "bi-people"},
    {"name": "Mobile Usage While Driving", "default_fine": 1500.0, "icon": "bi-phone"},
]

VIOLATION_FINE_MAP = {item["name"]: item["default_fine"] for item in VIOLATION_TYPES}
VIOLATION_TYPE_NAMES = [item["name"] for item in VIOLATION_TYPES]

PAYMENT_METHODS = [
    {"id": "UPI", "label": "UPI Instant Pay", "hint": "GPay, PhonePe, Paytm, BHIM", "icon": "bi-qr-code-scan"},
    {"id": "Card", "label": "Credit / Debit Card", "hint": "Visa, Mastercard, RuPay", "icon": "bi-credit-card-2-front"},
    {"id": "Net Banking", "label": "Net Banking", "hint": "All major Indian banks", "icon": "bi-bank"},
]


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(120), nullable=True, default="Traffic Officer")
    role = db.Column(db.String(40), nullable=True, default="Officer")
    created_at = db.Column(db.DateTime, nullable=True, default=utc_now)


class Violation(db.Model):
    __tablename__ = "violations"

    id = db.Column(db.Integer, primary_key=True)
    vehicle_number = db.Column(db.String(20), nullable=False, index=True)
    owner_name = db.Column(db.String(120), nullable=True)
    violation_type = db.Column(db.String(100), nullable=False, index=True)
    location = db.Column(db.String(200), nullable=False)
    violation_date = db.Column(db.Date, nullable=False, index=True)
    fine_amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Unpaid", index=True)
    payment_method = db.Column(db.String(40), nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    issued_by = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, nullable=True, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=True, default=utc_now, onupdate=utc_now)

    @property
    def challan_code(self):
        year = self.violation_date.year if self.violation_date else datetime.now().year
        return f"CH-{year}-{self.id:04d}"

    def to_dict(self):
        return {
            "id": self.id,
            "challan_code": self.challan_code,
            "vehicle_number": self.vehicle_number,
            "owner_name": self.owner_name or "",
            "violation_type": self.violation_type,
            "location": self.location,
            "violation_date": self.violation_date.isoformat() if self.violation_date else None,
            "fine_amount": round(float(self.fine_amount), 2),
            "status": self.status,
            "payment_method": self.payment_method or "",
            "paid_at": self.paid_at.isoformat() if self.paid_at else None,
            "notes": self.notes or "",
            "issued_by": self.issued_by or "",
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self):
        return f"<Violation {self.id} {self.vehicle_number}>"


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(60), nullable=False, index=True)
    entity_type = db.Column(db.String(40), nullable=False, default="violation")
    entity_id = db.Column(db.Integer, nullable=True)
    actor = db.Column(db.String(80), nullable=False, default="system")
    summary = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)


def _safe_add_columns(table_name, column_defs):
    """Add missing columns safely for pre-existing SQLite/Postgres databases."""
    inspector = inspect(db.engine)
    if table_name not in inspector.get_table_names():
        return

    existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
    with db.engine.begin() as conn:
        for col_name, sql_type in column_defs.items():
            if col_name not in existing_cols:
                conn.execute(
                    text(f'ALTER TABLE {table_name} ADD COLUMN {col_name} {sql_type}')
                )


def ensure_schema_upgrades():
    """Upgrade legacy tables in place so existing data is never lost."""
    is_postgres = db.engine.dialect.name == "postgresql"
    dt_type = "TIMESTAMP" if is_postgres else "DATETIME"
    text_type = "TEXT"

    _safe_add_columns(
        "users",
        {
            "full_name": "VARCHAR(120) DEFAULT 'Traffic Officer'",
            "role": "VARCHAR(40) DEFAULT 'Officer'",
            "created_at": dt_type,
        },
    )
    _safe_add_columns(
        "violations",
        {
            "owner_name": "VARCHAR(120)",
            "payment_method": "VARCHAR(40)",
            "paid_at": dt_type,
            "notes": text_type,
            "issued_by": "VARCHAR(80)",
            "created_at": dt_type,
            "updated_at": dt_type,
        },
    )


def seed_demo_data(officer_username="trafficadmin"):
    """Populate realistic sample records on an empty demo database."""
    if Violation.query.first() is not None:
        return

    today = date.today()
    now = utc_now()

    samples = [
        ("TN28AB1234", "Arun Kumar", "No Helmet", "Namakkal Main Road Junction", 2, 1000.0, "Unpaid", None, "Rider spotted without protective headgear near bus stand signal."),
        ("TN09CK4521", "Priya Sundaram", "Overspeeding", "Chennai Anna Salai Flyover", 5, 2000.0, "Paid", "UPI", "Speed gun recorded 92 km/h in a 60 km/h zone."),
        ("TN37DQ8890", "Karthik Raja", "Signal Violation", "Coimbatore Avinashi Road", 9, 1000.0, "Unpaid", None, "Crossed red stop line during peak evening traffic."),
        ("KA01MJ7712", "Sneha Nair", "Wrong Parking", "Salem Five Roads Circle", 14, 500.0, "Paid", "Card", "Parked inside marked no-parking ambulance corridor."),
        ("TN28AB1234", "Arun Kumar", "Mobile Usage While Driving", "Mohanur Road Checkpoint", 21, 1500.0, "Unpaid", None, "Repeat offense flagged during afternoon patrol."),
        ("TN45BZ3018", "Vignesh M", "No Seat Belt", "Trichy NH-45 Toll Plaza", 34, 1000.0, "Paid", "Net Banking", "Driver unfastened at highway inspection lane."),
        ("TN58ER6642", "Deepika R", "Triple Riding", "Madurai Mattuthavani Ring Rd", 49, 1000.0, "Unpaid", None, "Three passengers on a two-wheeler without helmets."),
        ("TN66HT1120", "Suresh Babu", "Drunk Driving", "Erode Perundurai Main Road", 63, 10000.0, "Unpaid", None, "Breathalyzer reading above permissible legal limit."),
        ("TN10PQ5589", "Meena Lakshmi", "Overspeeding", "Vellore Bypass Highway", 82, 2000.0, "Paid", "UPI", "Automated camera detection at km marker 118."),
        ("TN72KL9045", "Harishankar V", "Signal Violation", "Tirunelveli High Ground", 104, 1000.0, "Paid", "UPI", "Cleared online via citizen portal QR scan."),
        ("TN22WX7331", "Divya Bharathi", "No Helmet", "Tambaram GST Road", 128, 1000.0, "Paid", "Card", "Settled same week through digital challan link."),
        ("TN33NM2408", "Prakash S", "Wrong Parking", "Karur Bus Stand East Gate", 155, 500.0, "Paid", "Net Banking", "Obstructing pedestrian crossing ramp."),
    ]

    for vehicle, owner, v_type, loc, days_ago, fine, status, method, notes in samples:
        v_date = today - timedelta(days=days_ago)
        paid_time = (now - timedelta(days=max(days_ago - 1, 0))) if status == "Paid" else None
        violation = Violation(
            vehicle_number=vehicle,
            owner_name=owner,
            violation_type=v_type,
            location=loc,
            violation_date=v_date,
            fine_amount=fine,
            status=status,
            payment_method=method,
            paid_at=paid_time,
            notes=notes,
            issued_by=officer_username,
            created_at=now - timedelta(days=days_ago),
            updated_at=paid_time or (now - timedelta(days=days_ago)),
        )
        db.session.add(violation)

    db.session.flush()

    db.session.add_all([
        AuditLog(
            action="system.seed",
            entity_type="system",
            actor="system",
            summary="Initialized demo dataset with 12 sample traffic challans.",
            created_at=now - timedelta(minutes=25),
        ),
        AuditLog(
            action="violation.paid",
            entity_type="violation",
            entity_id=2,
            actor="citizen",
            summary="Challan TN09CK4521 marked Paid via UPI (₹2,000.00).",
            created_at=now - timedelta(hours=3),
        ),
        AuditLog(
            action="violation.created",
            entity_type="violation",
            entity_id=1,
            actor=officer_username,
            summary="Logged No Helmet challan for TN28AB1234 (₹1,000.00).",
            created_at=now - timedelta(hours=6),
        ),
    ])
    db.session.commit()
