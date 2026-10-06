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

    @patch("notifyseat.providers.tcdd.TCDDProvider.get_trains_by_station_and_date")
    @patch("notifyseat.providers.tcdd.TCDDProvider.get_seat_availability_for_train")
    @patch("notifyseat.providers.tcdd.TCDDProvider.get_train_segment_times")
    def test_way_station_departure_time_and_seats(self, mock_get_segments, mock_get_seats, mock_get_trains):
        """Verify that intermediate (way_station) stations use exact segment departure time (10:10) rather than docking arrival time or previous leg time."""
        mock_get_trains.side_effect = [
            # Origin (Eskişehir, id=93) - way_station for 81032
            [
                {
                    "trainId": 192536,
                    "trainNumber": "81032",
                    "trainName": "81032 İSTANBUL - ANKARA",
                    "stationInfo": "way_station",
                    "tsDepartureTime": "2026-09-14T04:48:00",  # Previous station (Bozüyük) departure: 07:48 local
                    "tsArrivalTime": "2026-09-14T07:05:00",    # Boarding/arrival time at Eskişehir: 10:05 local
                    "lineStartStationId": 1325,
                    "lineEndStationId": 98
                }
            ],
            # Destination (Ankara Gar, id=98)
            [
                {
                    "trainNumber": "81032",
                    "tsArrivalTime": "2026-09-14T08:31:00"     # Arrival at Ankara: 11:31 local
                }
            ]
        ]
        mock_get_segments.return_value = ({192536: "10:10"}, {192536: "11:31"})
        mock_get_seats.return_value = (
            2,
            {"Ekonomi": 2, "Business": 0},
            [{"class": "Ekonomi", "car": "2+2 EKONOMİ", "count": 2}],
            515.0,
            "TRY"
        )

        from notifyseat.providers.tcdd import TCDDProvider
        provider = TCDDProvider()

        with patch.object(provider, "_check_via_ytp_api", return_value=None):
            trains = provider.get_scheduled_trains("Eskişehir", "Ankara Gar", "14.09.2026")
            self.assertEqual(len(trains), 1)
            t = trains[0]
            self.assertEqual(t.service_id, "81032")
            # Must be 10:10 (from exact segment departureTime), NOT 10:05 (arrival) and NOT 07:48!
            self.assertEqual(t.departure_time, "10:10")
            self.assertEqual(t.arrival_time, "11:31")
            self.assertEqual(t.total_available_seats, 2)
            self.assertEqual(t.class_breakdown.get("Ekonomi"), 2)
            self.assertEqual(t.price, 515.0)

    @patch("requests.post")
    def test_get_train_segment_times_parsing(self, mock_post):
        """Test parsing of /tms/train/load-train-segment-info response."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [
            {
                "trainId": 185234,
                "departureStationId": 93,
                "arrivalStationId": 188,
                "departureTime": "2026-09-14T00:24:00",  # UTC 00:24 -> 03:24 local
                "arrivalTime": "2026-09-14T02:29:00"
            },
            {
                "trainId": 185234,
                "departureStationId": 188,
                "arrivalStationId": 98,
                "departureTime": "2026-09-14T02:31:00",
                "arrivalTime": "2026-09-14T03:37:00"   # UTC 03:37 -> 06:37 local
            }
        ]
        mock_post.return_value = mock_resp

        from notifyseat.providers.tcdd import TCDDProvider
        provider = TCDDProvider()
        dep_map, arr_map = provider.get_train_segment_times(
            train_ids=[185234],
            orig_station_id=93,
            dest_station_id=98
        )

        self.assertEqual(dep_map.get(185234), "03:24")
        self.assertEqual(arr_map.get(185234), "06:37")

    @patch("requests.post")
    def test_get_seat_availability_for_train_parsing(self, mock_post):
        """Test parsing of /tms/seat-maps/load-by-train-id endpoint response."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "seatMaps": [
                {
                    "seatMapTemplate": {
                        "car": {"id": 191, "name": "2+1 BUSINESS"}
                    },
                    "availableSeatCount": 0,
                    "minPrice": {"priceAmount": 775.0, "priceCurrency": "TRY"}
                },
                {
                    "seatMapTemplate": {
                        "car": {"id": 192, "name": "2+2 EKONOMİ"}
                    },
                    "availableSeatCount": 3,
                    "minPrice": {"priceAmount": 515.0, "priceCurrency": "TRY"}
                }
            ]
        }
        mock_post.return_value = mock_resp

        from notifyseat.providers.tcdd import TCDDProvider
        provider = TCDDProvider()
        tot, cls_bd, car_bd, min_p, curr = provider.get_seat_availability_for_train(
            train_id=192536,
            from_station_id=93,
            to_station_id=98
        )

        self.assertEqual(tot, 3)
        self.assertEqual(cls_bd.get("Ekonomi"), 3)
        self.assertEqual(cls_bd.get("Business"), 0)
        self.assertEqual(min_p, 515.0)
        self.assertEqual(curr, "TRY")
        self.assertEqual(len(car_bd), 1)
        self.assertEqual(car_bd[0]["count"], 3)

    @patch("requests.post")
    def test_get_seat_availability_excludes_handicapped_seats(self, mock_post):
        """Verify that handicapped/wheelchair seats (cabinClassId 12 or H suffix) are excluded from bookable seat count."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "seatMaps": [
                {
                    "seatMapTemplate": {
                        "car": {"id": 192, "name": "2+2 EKONOMİ"},
                        "name": "CAF 2 (32+2) ENGELLİ"
                    },
                    "availableSeatCount": 2,
                    "minPrice": {"priceAmount": 515.0, "priceCurrency": "TRY"},
                    "seatPrices": [
                        {"seatNumber": "1A", "cabinClassId": 2, "price": {"priceAmount": 515.0}},
                        {"seatNumber": "1B", "cabinClassId": 2, "price": {"priceAmount": 515.0}},
                        {"seatNumber": "9H", "cabinClassId": 12, "price": {"priceAmount": 515.0}},
                        {"seatNumber": "10H", "cabinClassId": 12, "price": {"priceAmount": 515.0}},
                    ],
                    "allocationSeats": [
                        {"seatNumber": "1A", "genders": ["M"]},
                        {"seatNumber": "1B", "genders": ["F"]},
                    ]
                }
            ]
        }
        mock_post.return_value = mock_resp

        from notifyseat.providers.tcdd import TCDDProvider
        provider = TCDDProvider()
        tot, cls_bd, car_bd, min_p, curr = provider.get_seat_availability_for_train(
            train_id=193454,
            from_station_id=93,
            to_station_id=98
        )

        # The 2 free seats are 9H and 10H (handicapped). Normal free seats should be 0!
        self.assertEqual(tot, 0)
        self.assertEqual(cls_bd.get("Ekonomi"), 0)
        self.assertEqual(len(car_bd), 0)

    def test_tracking_task_expiration(self):
        """Verify that TrackingTask accurately detects expired dates and departure windows."""
        from datetime import datetime, timedelta
        from notifyseat.core.models import TrackingTask

        # Past date is expired
        past_task = TrackingTask(
            origin="Eskişehir",
            destination="Ankara Gar",
            date=(datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d"),
            time_filter="14:30"
        )
        self.assertTrue(past_task.is_expired())

        # Future date is NOT expired
        future_task = TrackingTask(
            origin="Eskişehir",
            destination="Ankara Gar",
            date=(datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d"),
            time_filter="14:30"
        )
        self.assertFalse(future_task.is_expired())

    def test_database_clean_expired_tasks(self):
        """Verify that Database.clean_expired_tasks purges past tasks from SQLite."""
        import tempfile
        from pathlib import Path
        from datetime import datetime, timedelta
        from notifyseat.core.database import Database
        from notifyseat.core.models import TrackingTask

        with tempfile.TemporaryDirectory() as tmpdir:
            test_db_path = Path(tmpdir) / "test.db"
            db = Database(test_db_path)

            # Insert 1 past task and 1 future task
            past_task = TrackingTask(
                id="past1",
                origin="Eskişehir",
                destination="Ankara Gar",
                date=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            )
            future_task = TrackingTask(
                id="fut1",
                origin="Eskişehir",
                destination="Ankara Gar",
                date=(datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
            )
            db.create_task(past_task)
            db.create_task(future_task)

            # list_tasks automatically purges past_task
            remaining = db.list_tasks()
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0].id, "fut1")
            self.assertIsNone(db.get_task("past1"))

    @patch("requests.post")
    def test_tcdd_booking_manager_seat_lock_and_pnr_creation(self, mock_post):
        """Verify full seat-maps lookup, select-seat lock, and create-pnr reservation flow."""
        booking_mgr = TCDDBookingManager(self.cfg_mgr)
        user_token = "valid_test_token"

        persona = {
            "first_name": "TEST",
            "last_name": "OWNER",
            "full_name": "TEST OWNER",
            "tckn": "12345678901",
            "phone": "05555551111",
            "birth_date": "1990-01-01",
            "gender": "E"
        }

        task = TrackingTask(
            id="test-task-1",
            origin="Eskişehir",
            destination="Ankara Gar",
            origin_id=93,
            destination_id=98,
            date="2026-09-18",
            time_filter="11:30",
            auto_buy=True,
            passenger_persona=persona
        )

        service = ServiceInfo(
            service_id="193418",
            service_name="YHT 81104",
            departure_time="11:30",
            arrival_time="12:40",
            origin="Eskişehir",
            destination="Ankara Gar",
            date="2026-09-18",
            total_available_seats=1
        )

        # 1. Mock seat-maps response
        mock_seat_map_resp = MagicMock()
        mock_seat_map_resp.status_code = 200
        mock_seat_map_resp.json.return_value = {
            "seatMaps": [
                {
                    "trainCarId": 929932,
                    "seatMapTemplate": {"car": {"id": 929932, "name": "5"}},
                    "allocationSeats": [{"seatNumber": "1A"}, {"seatNumber": "2A"}],
                    "seatPrices": [
                        {"seatNumber": "1A", "cabinClassId": 2, "bookingClassId": 4, "fareFamilyId": 1, "price": {"priceAmount": 750.0, "priceCurrency": "TRY"}},
                        {"seatNumber": "3A", "cabinClassId": 2, "bookingClassId": 4, "fareFamilyId": 1, "price": {"priceAmount": 750.0, "priceCurrency": "TRY"}}
                    ]
                }
            ]
        }

        # 2. Mock select-seat response
        mock_select_seat_resp = MagicMock()
        mock_select_seat_resp.status_code = 200
        mock_select_seat_resp.json.return_value = {
            "allocationId": "test-alloc-uuid-12345",
            "selectedBookingClassId": 4,
            "lockFor": 10
        }

        # 3. Mock create-pnr response
        mock_create_pnr_resp = MagicMock()
        mock_create_pnr_resp.status_code = 200
        mock_create_pnr_resp.json.return_value = {
            "locator": "R26TESTLOC",
            "status": "HK",
            "expirationTime": "2026-09-18T12:00:00",
            "price": {"priceAmount": 750.0, "priceCurrency": "TRY"}
        }

        mock_post.side_effect = [
            mock_seat_map_resp,      # load-by-train-id
            mock_select_seat_resp,   # select-seat
            mock_create_pnr_resp     # create-pnr
        ]

        with patch.object(booking_mgr.auth_mgr, "get_valid_token", return_value=user_token):
            result = booking_mgr.attempt_auto_buy(task, service)

            self.assertTrue(result.success)
            self.assertTrue(result.requires_2fa)
            self.assertEqual(result.pnr, "R26TESTLOC")
            self.assertIn("R26TESTLOC", result.message)
            self.assertIn("TEST OWNER", result.message)
            self.assertIn("biletlerim-rezervasyonlarim", result.verification_url)
            self.assertEqual(mock_post.call_count, 3)

    @patch("requests.post")
    @patch("notifyseat.providers.tcdd_browser_buyer.TCDDBrowserBuyer.execute_auto_buy")
    def test_tcdd_browser_buyer_integration(self, mock_browser_buy, mock_post):
        """Verify that when select-seat encounters Turnstile captcha, browser buyer is launched."""
        booking_mgr = TCDDBookingManager(self.cfg_mgr)
        user_token = "valid_test_token"

        persona = {
            "first_name": "TEST",
            "last_name": "OWNER",
            "full_name": "TEST OWNER",
            "tckn": "12345678901",
            "phone": "05555551111",
            "birth_date": "1990-01-01",
            "gender": "E"
        }

        task = TrackingTask(
            id="test-task-bb",
            origin="Eskişehir",
            destination="Ankara Gar",
            origin_id=93,
            destination_id=98,
            date="2026-09-18",
            time_filter="11:30",
            auto_buy=True,
            passenger_persona=persona
        )

        service = ServiceInfo(
            service_id="193418",
            service_name="YHT 81104",
            departure_time="11:30",
            arrival_time="12:40",
            origin="Eskişehir",
            destination="Ankara Gar",
            date="2026-09-18",
            total_available_seats=1
        )

        mock_seat_map = MagicMock(status_code=200)
        mock_seat_map.json.return_value = {
            "seatMaps": [{
                "trainCarId": 1234,
                "seatMapTemplate": {"car": {"id": 1234, "name": "3"}},
                "allocationSeats": [],
                "seatPrices": [{"seatNumber": "5B", "cabinClassId": 2, "bookingClassId": 4, "fareFamilyId": 1, "price": {"priceAmount": 450.0, "priceCurrency": "TRY"}}]
            }]
        }

        # Mock select-seat returning CAPTCHA error
        mock_captcha_err = MagicMock(status_code=400, text='{"messageKey":"E02.CAPTCHA_REQUIRED"}')

        mock_post.side_effect = [mock_seat_map, mock_captcha_err]
        mock_browser_buy.return_value = {
            "success": True,
            "pnr": "PNR-BROWSER-999",
            "message": "Bilet başarıyla satın alındı!"
        }

        with patch.object(booking_mgr.auth_mgr, "get_valid_token", return_value=user_token):
            res = booking_mgr.attempt_auto_buy(task, service)
            self.assertTrue(res.success)
            self.assertEqual(res.pnr, "PNR-BROWSER-999")
            mock_browser_buy.assert_called_once()


if __name__ == "__main__":
    unittest.main()


