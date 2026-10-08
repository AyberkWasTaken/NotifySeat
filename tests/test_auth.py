"""Unit tests for TCDD Authentication, Persona Management, and Database Integration."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock
from notifyseat.core.models import TrackingTask, TransportType, TaskStatus
from notifyseat.core.config import ConfigManager, AppConfig
from notifyseat.core.database import Database
from notifyseat.providers.tcdd_auth import TCDDAuthManager


class TestAuthAndPersonas(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.config_path = Path(self.temp_dir.name) / "config.json"
        self.db = Database(self.db_path)
        self.cfg_mgr = ConfigManager(self.config_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_persona_management(self):
        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        p1 = auth_mgr.add_persona(
            first_name="Ahmet",
            last_name="Yılmaz",
            tckn="12345678901",
            gender="E",
            birth_date="01/01/1990",
            phone="05551234567",
            email="ahmet@example.com"
        )
        self.assertEqual(p1["first_name"], "Ahmet")
        self.assertEqual(p1["tckn"], "12345678901")
        self.assertIn("123...01", p1["label"])

        p2 = auth_mgr.add_persona(
            first_name="Ayşe",
            last_name="Demir",
            tckn="98765432109",
            gender="K"
        )
        personas = auth_mgr.get_personas()
        self.assertEqual(len(personas), 2)

        # Delete persona
        deleted = auth_mgr.delete_persona(p2["id"])
        self.assertTrue(deleted)
        self.assertEqual(len(auth_mgr.get_personas()), 1)

    @patch("requests.post")
    @patch.object(TCDDAuthManager, "load_customer")
    def test_tcdd_login_flow(self, mock_load_customer, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "accessToken": "header.eyJleHAiOjE5MDAwMDAwMDAsImlhdCI6MTgwMDAwMDAwMH0.sig",
            "refreshToken": "ref-token-xyz",
            "userId": "user-42"
        }
        mock_post.return_value = mock_response
        mock_load_customer.return_value = {
            "firstName": "Sample",
            "lastName": "Developer",
            "citizenshipNo": "11223344556",
            "email": "user@tcdd.gov.tr",
            "phoneNumber": "05321234567",
            "registeredPassengers": []
        }

        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        success, msg, data = auth_mgr.login("user@tcdd.gov.tr", "SecretPass123")
        self.assertTrue(success)
        self.assertIn("başarıyla giriş yapıldı", msg)

        cfg = self.cfg_mgr.get()
        self.assertTrue(cfg.tcdd_user.logged_in)
        self.assertEqual(cfg.tcdd_user.username, "user@tcdd.gov.tr")
        self.assertEqual(cfg.tcdd_user.access_token, "header.eyJleHAiOjE5MDAwMDAwMDAsImlhdCI6MTgwMDAwMDAwMH0.sig")
        self.assertEqual(cfg.tcdd_user.first_name, "Sample")

        # Verify account owner is automatically registered as self persona
        personas = auth_mgr.get_personas()
        self.assertTrue(any(p.get("is_self") for p in personas))

    @patch.object(TCDDAuthManager, "get_valid_token", return_value="mock-token")
    @patch.object(TCDDAuthManager, "load_customer")
    def test_sync_personas_from_tcdd(self, mock_load, mock_token):
        mock_load.return_value = {
            "firstName": "Sample",
            "lastName": "Dev",
            "citizenshipNo": "11223344556",
            "registeredPassengers": [
                {
                    "id": 101,
                    "name": "Mehmet",
                    "lastname": "Kaya",
                    "identityNumber": "99887766554",
                    "gender": "M",
                    "birthdate": 788918400000,
                    "phoneAreaCode": "532",
                    "phoneNumber": "1112233"
                }
            ]
        }
        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        ok, cnt, msg = auth_mgr.sync_personas_from_tcdd()
        self.assertTrue(ok)
        self.assertEqual(cnt, 2)  # 1 self + 1 registered passenger

        personas = auth_mgr.get_personas()
        p_names = [p["full_name"] for p in personas]
        self.assertIn("Sample Dev", p_names)
        self.assertIn("Mehmet Kaya", p_names)

    def test_database_task_with_auto_buy_and_persona(self):
        persona = {
            "id": "1",
            "full_name": "Canan Dağ",
            "tckn": "33445566778"
        }
        task = TrackingTask(
            origin="Ankara Gar",
            destination="Eskişehir",
            date="2026-11-15",
            auto_buy=True,
            passenger_persona=persona
        )
        saved = self.db.create_task(task)
        self.assertTrue(saved.auto_buy)
        self.assertIsNotNone(saved.passenger_persona)
        self.assertEqual(saved.passenger_persona["full_name"], "Canan Dağ")

        loaded = self.db.get_task(saved.id)
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded.auto_buy)
        self.assertEqual(loaded.passenger_persona["tckn"], "33445566778")

    def test_task_expiration_and_cleanup(self):
        # Past task
        past_task = TrackingTask(
            id="past1",
            origin="Ankara",
            destination="İstanbul",
            date="2020-01-01"
        )
        self.assertTrue(past_task.is_expired())
        self.db.create_task(past_task)

        # Future task
        future_task = TrackingTask(
            id="future1",
            origin="Ankara",
            destination="İstanbul",
            date="2030-01-01"
        )
        self.assertFalse(future_task.is_expired())
        self.db.create_task(future_task)

        cleaned = self.db.clean_expired_tasks()
        self.assertIn("past1", cleaned)
        self.assertNotIn("future1", cleaned)

        remaining = self.db.list_tasks(auto_clean=False)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].id, "future1")


if __name__ == "__main__":
    unittest.main()
