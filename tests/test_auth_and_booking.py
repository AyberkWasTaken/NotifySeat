"""Unit tests for TCDD Authentication, Personas, Payment Security, and Auto-Buy."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock
from notifyseat.core.models import TrackingTask, TransportType, TaskStatus, ServiceInfo, CheckResult
from notifyseat.core.config import ConfigManager, AppConfig
from notifyseat.core.database import Database
from notifyseat.core.security import mask_card_number, encrypt_local_data, decrypt_local_data
from notifyseat.providers.tcdd_auth import TCDDAuthManager
from notifyseat.providers.tcdd_booking import TCDDBookingManager, BookingResult
from notifyseat.notifiers.manager import NotificationManager
from notifyseat.engine.worker import TaskWorker


class TestAuthAndBooking(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.config_path = Path(self.temp_dir.name) / "config.json"
        self.db = Database(self.db_path)
        self.cfg_mgr = ConfigManager(self.config_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_security_card_masking_and_encryption(self):
        raw_card = "4543123456789012"
        masked = mask_card_number(raw_card)
        self.assertEqual(masked, "**** **** **** 9012")

        enc = encrypt_local_data(raw_card)
        self.assertNotEqual(enc, raw_card)
        dec = decrypt_local_data(enc)
        self.assertEqual(dec, raw_card)

    def test_persona_management(self):
        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        p1 = auth_mgr.add_persona(
            first_name="Sample",
            last_name="Test",
            tckn="12345678901",
            gender="E",
            birth_date="1995-01-01"
        )
        self.assertEqual(p1["first_name"], "Sample")
        self.assertEqual(p1["tckn"], "12345678901")

        p2 = auth_mgr.add_persona(
            first_name="Second",
            last_name="Passenger",
            tckn="98765432109",
            gender="K"
        )
        self.assertEqual(len(auth_mgr.get_personas()), 2)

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
            "refreshToken": "ref-12345",
            "userId": "user-999"
        }
        mock_post.return_value = mock_response
        mock_load_customer.return_value = {
            "firstName": "Sample",
            "lastName": "User",
            "identityNumber": "12345678901",
            "gender": "E",
            "phone": "05551234567"
        }

        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        success, msg, data = auth_mgr.login("testuser", "secretpass")
        self.assertTrue(success)
        self.assertIn("başarıyla giriş yapıldı", msg)

        cfg = self.cfg_mgr.get()
        self.assertTrue(cfg.tcdd_user.logged_in)
        self.assertEqual(cfg.tcdd_user.username, "testuser")
        self.assertEqual(cfg.tcdd_user.access_token, "header.eyJleHAiOjE5MDAwMDAwMDAsImlhdCI6MTgwMDAwMDAwMH0.sig")

        # Persona automatically created for self
        personas = auth_mgr.get_personas()
        self.assertTrue(any(p.get("is_self") for p in personas))

    def test_database_task_with_auto_buy(self):
        persona = {
            "id": "1",
            "full_name": "Sample Test",
            "tckn": "12345678901"
        }
        task = TrackingTask(
            origin="İstanbul(Söğütlüçeşme)",
            destination="Ankara Gar",
            date="2026-09-20",
            auto_buy=True,
            auto_stop_on_found=True,
            passenger_persona=persona
        )
        saved = self.db.create_task(task)
        self.assertTrue(saved.auto_buy)
        self.assertTrue(saved.auto_stop_on_found)
        self.assertEqual(saved.passenger_persona["full_name"], "Sample Test")

        loaded = self.db.get_task(saved.id)
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded.auto_buy)
        self.assertEqual(loaded.passenger_persona["tckn"], "12345678901")

    @patch.object(TCDDBookingManager, "attempt_auto_buy")
    def test_worker_auto_buy_and_3d_secure_notification(self, mock_attempt_buy):
        mock_attempt_buy.return_value = BookingResult(
            success=True,
            requires_2fa=True,
            pnr="PNR12345",
            verification_url="https://ebilet.tcddtasimacilik.gov.tr/odeme?pnr=PNR12345",
            message="Bankanız 3D-Secure SMS onay kodu gönderdi."
        )

        cfg = self.cfg_mgr.get()
        cfg.desktop.enabled = True
        notifier_mgr = NotificationManager(cfg, self.db)
        worker = TaskWorker(self.db, notifier_mgr)

        persona = {"full_name": "Sample Test", "tckn": "12345678901"}
        task = TrackingTask(
            id="101",
            origin="İstanbul(Söğütlüçeşme)",
            destination="Ankara Gar",
            date="2026-09-20",
            status=TaskStatus.ACTIVE,
            last_checked_at="2026-09-12T10:00:00",
            last_found_seats=0,  # Baseline was sold out
            auto_buy=True,
            auto_stop_on_found=True,
            passenger_persona=persona
        )
        self.db.create_task(task)

        # Mock provider returning newly opened seats
        mock_service = ServiceInfo(
            service_id="81001",
            service_name="YHT 81001",
            departure_time="09:15",
            arrival_time="13:40",
            origin="İstanbul(Söğütlüçeşme)",
            destination="Ankara Gar",
            date="2026-09-20",
            total_available_seats=1,
            class_breakdown={"Business": 1}
        )
        mock_result = CheckResult(
            task_id=task.id,
            success=True,
            found=True,
            seats_count=1,
            services=[mock_service]
        )

        with patch("notifyseat.providers.registry.registry.get") as mock_reg_get:
            mock_provider = MagicMock()
            mock_provider.check_route.return_value = mock_result
            mock_reg_get.return_value = mock_provider

            res = worker.execute_task(task, notify=True)

            self.assertTrue(res.found)
            # Verify auto-buy was called
            mock_attempt_buy.assert_called_once()

    def test_sync_personas_from_tcdd(self):
        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        cfg = self.cfg_mgr.get()
        cfg.tcdd_user.logged_in = True
        cfg.tcdd_user.access_token = "dummy_token"
        self.cfg_mgr.save(cfg)

        mock_profile = {
            "id": 1000001,
            "user": {
                "firstName": "TEST",
                "lastName": "OWNER",
                "citizenshipNo": "12345678901",
                "mobileNumber": "05555551111",
                "email": "owner@example.com",
                "gender": "M",
                "birthdate": 631152000000
            },
            "registeredPassengers": [
                {
                    "id": 2000002,
                    "name": "SAMPLE",
                    "lastname": "PASSENGER",
                    "gender": "M",
                    "birthdate": 788918400000,
                    "identityNumber": "98765432101",
                    "phoneAreaCode": "555",
                    "phoneNumber": "5551112",
                    "email": "passenger@example.com"
                }
            ]
        }

        with patch.object(auth_mgr, "load_customer", return_value=mock_profile):
            ok, count, msg = auth_mgr.sync_personas_from_tcdd()
            self.assertTrue(ok)
            self.assertEqual(count, 2)
            personas = auth_mgr.get_personas()
            self.assertEqual(len(personas), 2)
            
            # Account owner
            owner = personas[0]
            self.assertTrue(owner["is_self"])
            self.assertEqual(owner["full_name"], "TEST OWNER")
            self.assertEqual(owner["tckn"], "12345678901")

            # Passenger
            passenger = personas[1]
            self.assertFalse(passenger["is_self"])
            self.assertEqual(passenger["full_name"], "SAMPLE PASSENGER")
            self.assertEqual(passenger["tckn"], "98765432101")
            self.assertEqual(passenger["phone"], "05555551112")

    @patch("requests.put")
    def test_sync_persona_to_tcdd(self, mock_put):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_put.return_value = mock_resp

        auth_mgr = TCDDAuthManager(self.cfg_mgr)
        cfg = self.cfg_mgr.get()
        cfg.tcdd_user.logged_in = True
        cfg.tcdd_user.access_token = "dummy_token"
        self.cfg_mgr.save(cfg)

        mock_profile = {
            "id": 1000001,
            "registeredPassengers": []
        }

        persona = {
            "id": "new",
            "first_name": "Ali",
            "last_name": "Yılmaz",
            "tckn": "98765432101",
            "gender": "E",
            "birth_date": "15/05/1995",
            "phone": "05551234567",
            "email": "ali@test.com"
        }

        with patch.object(auth_mgr, "load_customer", return_value=mock_profile), \
             patch.object(auth_mgr, "sync_personas_from_tcdd"):
            ok, msg = auth_mgr.sync_persona_to_tcdd(persona)
            self.assertTrue(ok)
            mock_put.assert_called_once()
            call_kwargs = mock_put.call_args[1]
            sent_payload = call_kwargs["json"]
            self.assertEqual(len(sent_payload["registeredPassengers"]), 1)
            self.assertEqual(sent_payload["registeredPassengers"][0]["name"], "ALI")
            self.assertEqual(sent_payload["registeredPassengers"][0]["birthdate"], "1995-05-15")

    @patch("requests.post")
    def test_get_scheduled_trains_fallback(self, mock_post):
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.side_effect = [
            # Trains from Istanbul
            [
                {
                    "trainNumber": "81006",
                    "trainName": "81006 İSTANBUL - ANKARA",
                    "tsDepartureTime": "2026-09-14T08:10:00",
                    "lineEndStationId": 98
                }
            ],
            # Trains to Ankara
            [
                {
                    "trainNumber": "81006",
                    "tsArrivalTime": "2026-09-14T12:39:00"
                }
            ]
        ]

        from notifyseat.providers.tcdd import TCDDProvider
        provider = TCDDProvider()

        with patch.object(provider, "_check_via_ytp_api", return_value=None):
            trains = provider.get_scheduled_trains("İstanbul(Söğütlüçeşme)", "Ankara Gar", "14.09.2026")
            self.assertEqual(len(trains), 1)
            self.assertEqual(trains[0].service_id, "81006")
            self.assertEqual(trains[0].departure_time, "11:10")
            self.assertEqual(trains[0].arrival_time, "15:39")

    def test_tcdd_utc_to_local(self):
        from notifyseat.providers.tcdd import tcdd_utc_to_local

        # UTC morning YHT departure 02:30 -> 05:30 local Istanbul time
        d, t = tcdd_utc_to_local("2026-09-14T02:30:00")
        self.assertEqual(d, "2026-09-14")
        self.assertEqual(t, "05:30")

        # UTC night train departure 19:17 -> 22:17 local Istanbul time
        d, t = tcdd_utc_to_local("2026-09-14T19:17:00")
        self.assertEqual(d, "2026-09-14")
        self.assertEqual(t, "22:17")

        # Millisecond timestamp
        # 1726281000000 = 2024-09-14 02:30:00 UTC -> 05:30 local
        d, t = tcdd_utc_to_local(1726281000000)
        self.assertEqual(t, "05:30")

    @patch("notifyseat.providers.tcdd.TCDDProvider.get_trains_by_station_and_date")
    def test_reverse_direction_trains_filtered(self, mock_get_trains):
        mock_get_trains.side_effect = [
            # Origin (Eskişehir, id=93)
            [
                {
                    "trainNumber": "81100",
                    "trainName": "81100 ESKİŞEHİR - ANKARA",
                    "tsDepartureTime": "2026-09-14T03:35:00",
                    "lineStartStationId": 93,
                    "lineEndStationId": 98
                },
                {
                    # Reverse train: Sivas to Istanbul (visits Ankara BEFORE Eskişehir)
                    "trainNumber": "81459",
                    "trainName": "81459 SİVAS - İSTANBUL",
                    "tsDepartureTime": "2026-09-14T16:31:00",
                    "lineStartStationId": 566,
                    "lineEndStationId": 1325
                },
                {
                    # Train originating at destination (Ankara)
                    "trainNumber": "81001",
                    "trainName": "81001 ANKARA - İSTANBUL",
                    "tsDepartureTime": "2026-09-14T06:42:00",
                    "lineStartStationId": 98,
                    "lineEndStationId": 1325
                }
            ],
            # Destination (Ankara Gar, id=98)
            [
                {
                    "trainNumber": "81100",
                    "tsArrivalTime": "2026-09-14T04:59:00"
                },
                {
                    "trainNumber": "81459",
                    # Arrived at Ankara earlier (12:37 UTC) than it departed Eskişehir (16:31 UTC)
                    "tsArrivalTime": "2026-09-14T12:37:00"
                }
            ]
        ]

        from notifyseat.providers.tcdd import TCDDProvider
        provider = TCDDProvider()

        with patch.object(provider, "_check_via_ytp_api", return_value=None):
            trains = provider.get_scheduled_trains("Eskişehir", "Ankara Gar", "14.09.2026")
            self.assertEqual(len(trains), 1)
            self.assertEqual(trains[0].service_id, "81100")
            self.assertEqual(trains[0].departure_time, "06:35")
            self.assertEqual(trains[0].arrival_time, "07:59")


if __name__ == "__main__":
    unittest.main()
