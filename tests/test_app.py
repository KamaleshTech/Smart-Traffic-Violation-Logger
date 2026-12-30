import importlib
import os
import unittest
from datetime import date

from app import create_app, resolve_database_uri
from models import Violation, db


class AppFlowTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(
            {
                "TESTING": True,
                "WTF_CSRF_ENABLED": False,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "SECRET_KEY": "test-secret",
            }
        )
        self.client = self.app.test_client()

        with self.app.app_context():
            sample = Violation(
                vehicle_number="TN28AB1234",
                owner_name="Arun Kumar",
                violation_type="No Helmet",
                location="Namakkal Main Road",
                violation_date=date.today(),
                fine_amount=1000.0,
                status="Unpaid",
                issued_by="trafficadmin",
            )
            db.session.add(sample)
            db.session.commit()
            self.sample_id = sample.id

    def _login(self):
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["username"] = "trafficadmin"
            sess["full_name"] = "Chief Traffic Officer"

    def test_home_page_renders_public_hero(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Smart Traffic Violation Logger", html)
        self.assertIn("Check Status", html)

    def test_health_endpoint(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["status"], "ok")
        self.assertIn("database", data)

    def test_public_vehicle_check_finds_seeded_plate(self):
        response = self.client.get("/check-violation?vehicle_number=TN28AB1234")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("No Helmet", html)
        self.assertIn("Pending Balance", html)

    def test_public_vehicle_check_ignores_spaces(self):
        response = self.client.get("/check-violation?vehicle_number=TN+28+AB+1234")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Namakkal Main Road", response.get_data(as_text=True))

    def test_qr_endpoint_serves_in_memory_png(self):
        response = self.client.get(f"/qr/{self.sample_id}.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.data.startswith(b"\x89PNG"))

    def test_login_page_renders(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Officer Sign In", response.get_data(as_text=True))

    def test_dashboard_renders_for_logged_in_officer(self):
        self._login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Officer dashboard", html)
        self.assertIn("Collection Rate", html)

    def test_add_edit_toggle_and_delete_violation_flow(self):
        self._login()

        # Create
        create_res = self.client.post(
            "/add-violation",
            data={
                "vehicle_number": "KA01MJ7712",
                "owner_name": "Sneha Nair",
                "violation_type": "Overspeeding",
                "location": "Salem Bypass",
                "violation_date": date.today().isoformat(),
                "fine_amount": "2000",
                "notes": "Speed camera #4",
            },
            follow_redirects=False,
        )
        self.assertEqual(create_res.status_code, 302)
        self.assertIn("/challan/", create_res.headers["Location"])

        with self.app.app_context():
            created = Violation.query.filter_by(vehicle_number="KA01MJ7712").first()
            self.assertIsNotNone(created)
            created_id = created.id

        # Toggle status
        toggle_res = self.client.post(f"/update-status/{created_id}", follow_redirects=False)
        self.assertEqual(toggle_res.status_code, 302)
        with self.app.app_context():
            self.assertEqual(db.session.get(Violation, created_id).status, "Paid")

        # Edit
        edit_res = self.client.post(
            f"/edit-violation/{created_id}",
            data={
                "vehicle_number": "KA01MJ7712",
                "owner_name": "Sneha Nair",
                "violation_type": "Overspeeding",
                "location": "Salem Main Flyover",
                "violation_date": date.today().isoformat(),
                "fine_amount": "2500",
                "notes": "Revised fine",
            },
            follow_redirects=False,
        )
        self.assertEqual(edit_res.status_code, 302)
        with self.app.app_context():
            updated = db.session.get(Violation, created_id)
            self.assertEqual(updated.fine_amount, 2500.0)
            self.assertEqual(updated.location, "Salem Main Flyover")

        # Delete
        del_res = self.client.post(f"/delete-violation/{created_id}", follow_redirects=False)
        self.assertEqual(del_res.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Violation, created_id))

    def test_payment_flow_updates_status_and_method(self):
        pay_res = self.client.post(
            f"/payment/{self.sample_id}",
            data={"payment_confirmation": "confirm", "payment_method": "UPI"},
            follow_redirects=True,
        )
        self.assertEqual(pay_res.status_code, 200)
        html = pay_res.get_data(as_text=True)
        self.assertIn("Paid &amp; Cleared", html)
        self.assertIn("UPI", html)

    def test_csv_export_and_json_api(self):
        # Unauthenticated API call returns 401
        self.assertEqual(self.client.get("/api/violations").status_code, 401)

        self._login()
        csv_res = self.client.get("/export/violations.csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertEqual(csv_res.mimetype, "text/csv")
        self.assertIn("TN28AB1234", csv_res.get_data(as_text=True))

        api_res = self.client.get("/api/violations")
        self.assertEqual(api_res.status_code, 200)
        payload = api_res.get_json()
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["vehicle_number"], "TN28AB1234")

        stats_res = self.client.get("/api/stats")
        self.assertEqual(stats_res.status_code, 200)
        self.assertEqual(stats_res.get_json()["total_violations"], 1)

    def test_csrf_protection_enforced_when_enabled(self):
        secure_app = create_app(
            {
                "TESTING": True,
                "WTF_CSRF_ENABLED": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "SECRET_KEY": "csrf-secret",
            }
        )
        client = secure_app.test_client()
        res = client.post("/login", data={"username": "trafficadmin", "password": "wrong"})
        self.assertEqual(res.status_code, 302)

    def test_404_custom_page_and_api_error(self):
        res = self.client.get("/does-not-exist")
        self.assertEqual(res.status_code, 404)
        self.assertIn("Page not found", res.get_data(as_text=True))

        api_res = self.client.get("/api/does-not-exist")
        self.assertEqual(api_res.status_code, 404)
        self.assertEqual(api_res.get_json()["error"], "Resource not found.")

    def test_database_url_normalization(self):
        old_val = os.environ.get("DATABASE_URL")
        try:
            os.environ["DATABASE_URL"] = "postgres://user:pass@host/db"
            uri, persistent = resolve_database_uri()
            self.assertEqual(uri, "postgresql+psycopg://user:pass@host/db")
            self.assertTrue(persistent)
        finally:
            if old_val is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = old_val

    def test_vercel_api_entrypoint_imports_app(self):
        module = importlib.import_module("api.index")
        self.assertTrue(hasattr(module, "app"))


if __name__ == "__main__":
    unittest.main()
