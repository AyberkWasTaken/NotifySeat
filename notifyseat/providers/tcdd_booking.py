"""TCDD Automated Ticket Booking, Seat Holding & 3D-Secure Assistant."""
import requests
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple
from notifyseat.core.models import TrackingTask, ServiceInfo
from notifyseat.core.config import ConfigManager
from notifyseat.core.logger import logger
from notifyseat.providers.tcdd import TCDDProvider
from notifyseat.providers.tcdd_auth import TCDDAuthManager
from notifyseat.core.security import decrypt_local_data


@dataclass
class BookingResult:
    success: bool
    requires_2fa: bool = False
    pnr: Optional[str] = None
    verification_url: Optional[str] = None
    message: str = ""
    details: Dict[str, Any] = field(default_factory=dict)


class TCDDBookingManager:
    """
    Manages automatic seat locking, official PNR creation, and 3D-Secure payment initiation
    via reverse-engineered TCDD production APIs (/tms/inventory/select-seat and /crs/rail-booking/create-pnr).
    """

    BASE_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr"
    SEAT_MAP_URL = f"{BASE_URL}/tms/seat-maps/load-by-train-id"
    SELECT_SEAT_URL = f"{BASE_URL}/tms/inventory/select-seat?environment=dev&userId=1"
    CREATE_PNR_URL = f"{BASE_URL}/crs/rail-booking/create-pnr?environment=dev&userId=1"
    GET_RESERVATION_URL = f"{BASE_URL}/crs/rail-booking/get-reservation?environment=dev&userId=1"

    def __init__(self, config_mgr: Optional[ConfigManager] = None):
        self.config_mgr = config_mgr or ConfigManager()
        self.auth_mgr = TCDDAuthManager(self.config_mgr)

    def _build_request_headers(self, user_token: str, captcha_session: Optional[str] = None) -> Dict[str, str]:
        """Builds standard headers required by TCDD CRS and TMS booking endpoints."""
        xsrf = str(uuid.uuid4())
        session_id = captcha_session or str(uuid.uuid4())
        return {
            "Host": "web-api-prod-ytp.tcddtasimacilik.gov.tr",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:155.0) Gecko/20100101 Firefox/155.0",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "tr",
            "Authorization": TCDDProvider.JWT_TOKENS[0],
            "unit-id": "3895",
            "sales-channel": "2",
            "User-Authorization": user_token,
            "Content-Type": "application/json",
            "captcha-session": session_id,
            "X-TMS-XSRF-TOKEN": xsrf,
            "Origin": "https://ebilet.tcddtasimacilik.gov.tr",
            "Cookie": f"TMS-XSRF-TOKEN={xsrf}",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site"
        }

    def find_available_seat(
        self,
        train_id: int,
        from_station_id: int,
        to_station_id: int,
        user_token: str
    ) -> Optional[Dict[str, Any]]:
        """
        Queries TCDD /tms/seat-maps/load-by-train-id to locate the first free standard seat.
        Excludes handicapped (cabinClassId 12, 13) and wheelchair seats.
        """
        headers = self._build_request_headers(user_token)
        payload = {
            "trainId": train_id,
            "fromStationId": from_station_id,
            "toStationId": to_station_id
        }

        try:
            r = requests.post(self.SEAT_MAP_URL, json=payload, headers=headers, timeout=8)
            if r.status_code != 200:
                logger.warning(f"[AUTO-BUY] seat-maps load failed with status {r.status_code}: {r.text[:200]}")
                return None

            data = r.json()
            seat_maps = data.get("seatMaps", [])
            for sm in seat_maps:
                car_info = sm.get("seatMapTemplate", {}).get("car", {})
                car_id = sm.get("trainCarId") or car_info.get("id")
                car_name = car_info.get("name", "")

                allocated = {
                    s.get("seatNumber")
                    for s in sm.get("allocationSeats", [])
                    if s.get("seatNumber")
                }

                for sp in sm.get("seatPrices", []):
                    num = sp.get("seatNumber")
                    if not num or num in allocated:
                        continue

                    # Exclude handicapped / companion seats
                    if sp.get("cabinClassId") in (12, 13) or str(num).endswith("H") or "ENGELL" in str(num).upper():
                        continue

                    price_data = sp.get("price", {})
                    return {
                        "trainCarId": car_id,
                        "seatNumber": num,
                        "bookingClassId": sp.get("bookingClassId", 4),
                        "cabinClassId": sp.get("cabinClassId", 2),
                        "fareFamilyId": sp.get("fareFamilyId", 1),
                        "price": price_data.get("priceAmount", 0.0),
                        "currency": price_data.get("priceCurrency", "TRY"),
                        "carName": car_name or "Standard"
                    }
        except Exception as e:
            logger.error(f"[AUTO-BUY] Error fetching seat map: {e}")

        return None

    def lock_seat(
        self,
        seat_info: Dict[str, Any],
        from_station_id: int,
        to_station_id: int,
        gender: str,
        user_token: str,
        captcha_session: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Calls TCDD /tms/inventory/select-seat to lock the chosen seat for 10 minutes.
        Returns dict with success status and allocationId if successful.
        """
        headers = self._build_request_headers(user_token, captcha_session=captcha_session)
        payload = {
            "trainCarId": seat_info["trainCarId"],
            "fromStationId": from_station_id,
            "toStationId": to_station_id,
            "gender": "M" if gender in ("M", "E") else "K",
            "seatNumber": seat_info["seatNumber"],
            "passengerTypeId": 0,
            "totalPassengerCount": 1,
            "fareFamilyId": 0
        }

        try:
            r = requests.post(self.SELECT_SEAT_URL, json=payload, headers=headers, timeout=10)
            if r.status_code in (200, 201):
                data = r.json()
                return {
                    "success": True,
                    "allocationId": data.get("allocationId"),
                    "bookingClassId": data.get("selectedBookingClassId", seat_info.get("bookingClassId", 4)),
                    "lockFor": data.get("lockFor", 10),
                    "data": data
                }
            elif r.status_code == 400 and "CAPTCHA" in r.text:
                return {
                    "success": False,
                    "captcha_required": True,
                    "message": "Güvenlik doğrulaması gerekli (Cloudflare Turnstile)."
                }
            else:
                return {
                    "success": False,
                    "captcha_required": False,
                    "status_code": r.status_code,
                    "message": r.text
                }
        except Exception as e:
            logger.error(f"[AUTO-BUY] select-seat request failed: {e}")
            return {"success": False, "captcha_required": False, "message": str(e)}

    def create_pnr(
        self,
        allocation_id: str,
        seat_info: Dict[str, Any],
        task: TrackingTask,
        persona: Dict[str, Any],
        user_token: str,
        captcha_session: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Calls TCDD /crs/rail-booking/create-pnr to create an official reservation on production servers.
        Returns dict with locator (PNR), status, price, and expirationTime.
        """
        headers = self._build_request_headers(user_token, captcha_session=captcha_session)

        phone = persona.get("phone", "").replace(" ", "").replace("+90", "").lstrip("0")
        phone_area = phone[:3] if len(phone) >= 10 else "555"
        phone_num = phone[3:] if len(phone) >= 10 else (phone or "5551111")

        birth_date = persona.get("birth_date", "").replace("-", "").replace(".", "")
        if not birth_date or len(birth_date) != 8:
            birth_date = "19900101"

        provider = TCDDProvider()
        from_id = task.origin_id
        if not from_id and task.origin:
            st = provider.get_station_by_name(task.origin)
            if st:
                from_id = int(st["id"])

        to_id = task.destination_id
        if not to_id and task.destination:
            st = provider.get_station_by_name(task.destination)
            if st:
                to_id = int(st["id"])

        if not from_id or not to_id:
            return {"success": False, "message": f"Kalkış ({task.origin}) veya varış ({task.destination}) istasyonu doğrulanamadı."}

        payload = {
            "lang": "TR",
            "allocationId": allocation_id,
            "passengers": [
                {
                    "name": persona.get("first_name", ""),
                    "lastName": persona.get("last_name", ""),
                    "birthDate": birth_date,
                    "gender": "M" if persona.get("gender", "E") in ("M", "E") else "K",
                    "typeId": 1,
                    "contact": False,
                    "phoneCountryCode": "90",
                    "phoneAreaCode": phone_area,
                    "phoneNumber": phone_num,
                    "email": persona.get("email", ""),
                    "countryId": 1,
                    "identityNumber": persona.get("tckn", ""),
                    "gdpr": False,
                    "tariffCardNumber": None,
                    "passengerMultiLegSeatSelections": [
                        [
                            {
                                "trainCarId": seat_info["trainCarId"],
                                "seatNumber": seat_info["seatNumber"],
                                "fromStationId": from_id,
                                "toStationId": to_id,
                                "lockForDate": int(time.time() * 1000) + 600000,
                                "selectedBookingClassId": seat_info.get("bookingClassId", 4),
                                "selectedFareFamilyId": seat_info.get("fareFamilyId", 1),
                                "selectedCabinClassId": seat_info.get("cabinClassId", 2)
                            }
                        ]
                    ]
                }
            ],
            "preReservation": False
        }

        try:
            r = requests.post(self.CREATE_PNR_URL, json=payload, headers=headers, timeout=12)
            if r.status_code in (200, 201):
                data = r.json()
                price_obj = data.get("price", {})
                price_amount = price_obj.get("priceAmount", seat_info.get("price", 0.0))
                return {
                    "success": True,
                    "locator": data.get("locator"),
                    "status": data.get("status"),
                    "expirationTime": data.get("expirationTime"),
                    "price": price_amount,
                    "data": data
                }
            else:
                return {
                    "success": False,
                    "status_code": r.status_code,
                    "message": r.text
                }
        except Exception as e:
            logger.error(f"[AUTO-BUY] create-pnr request failed: {e}")
            return {"success": False, "message": str(e)}

    def attempt_auto_buy(self, task: TrackingTask, service: ServiceInfo) -> BookingResult:
        """
        Executes end-to-end auto-buy:
        1. Selects persona and retrieves valid user credentials.
        2. Queries real wagon seat maps to pick the first free seat.
        3. Locks seat via /tms/inventory/select-seat (getting allocationId).
        4. Creates production PNR reservation via /crs/rail-booking/create-pnr.
        5. Directs to user reservation page for 3D-Secure bank OTP SMS verification.
        """
        user_token = self.auth_mgr.get_valid_token()
        cfg = self.config_mgr.get()

        # Determine target passenger persona
        persona = task.passenger_persona
        if not persona:
            personas = self.auth_mgr.get_personas()
            if personas:
                persona = personas[0]

        if not persona:
            return BookingResult(
                success=False,
                requires_2fa=False,
                message="Koltuk bulundu ancak biletlenecek yolcu profili (Persona) seçilmemiş. Lütfen 'notifyseat personas' ile bir yolcu ekleyin."
            )

        persona_name = persona.get("full_name") or f"{persona.get('first_name', '')} {persona.get('last_name', '')}".strip()
        tckn = persona.get("tckn", "")
        train_time = service.departure_time
        provider = TCDDProvider()

        origin_id = task.origin_id
        if not origin_id and task.origin:
            st = provider.get_station_by_name(task.origin)
            if st:
                origin_id = int(st["id"])

        dest_id = task.destination_id
        if not dest_id and task.destination:
            st = provider.get_station_by_name(task.destination)
            if st:
                dest_id = int(st["id"])

        if not origin_id or not dest_id:
            return BookingResult(
                success=False,
                requires_2fa=False,
                message=f"Kalkış ({task.origin}) veya varış ({task.destination}) istasyon kimliği TCDD sisteminde doğrulanamadı."
            )

        train_id = getattr(service, "train_id", None)
        if not train_id:
            try:
                if str(service.service_id).isdigit() and len(str(service.service_id)) > 5:
                    train_id = int(service.service_id)
                else:
                    station_trains = provider.get_trains_by_station_and_date(origin_id, str(task.date))
                    for t in station_trains:
                        if str(t.get("trainNumber")) == str(service.service_id) or str(t.get("trainId")) == str(service.service_id):
                            train_id = int(t["trainId"])
                            break
            except Exception as e:
                logger.debug(f"Could not resolve trainId for {service.service_id}: {e}")

        if not train_id:
            try:
                train_id = int(service.service_id)
            except (ValueError, TypeError):
                train_id = None

        if not train_id:
            return BookingResult(
                success=False,
                requires_2fa=False,
                message=f"Sefer ({service.service_name}) için TCDD tren kimlik numarası (trainId) çözülemedi."
            )

        logger.info(f"⚡ [AUTO-BUY] Initiating ticket purchase for {persona_name} on {train_time} ({task.origin} -> {task.destination}, trainId: {train_id})...")

        # 1. Find an available seat
        seat_info = self.find_available_seat(train_id, origin_id, dest_id, user_token)
        if not seat_info:
            return BookingResult(
                success=False,
                requires_2fa=False,
                message=f"Seferde ({train_time}) boş standart koltuk haritası alınamadı veya tüm koltuklar dolu."
            )

        car_name = seat_info.get("carName", "")
        seat_num = seat_info.get("seatNumber", "")
        seat_price = seat_info.get("price", 0.0)

        # 2. Lock the seat
        lock_res = self.lock_seat(
            seat_info=seat_info,
            from_station_id=origin_id,
            to_station_id=dest_id,
            gender=persona.get("gender", "E"),
            user_token=user_token
        )

        if lock_res.get("success"):
            allocation_id = lock_res["allocationId"]
            logger.info(f"✔ [AUTO-BUY] Seat {seat_num} locked successfully! Allocation ID: {allocation_id}")

            # 3. Create PNR reservation
            pnr_res = self.create_pnr(
                allocation_id=allocation_id,
                seat_info=seat_info,
                task=task,
                persona=persona,
                user_token=user_token
            )

            if pnr_res.get("success"):
                pnr = pnr_res.get("locator")
                exp_time = pnr_res.get("expirationTime", "")
                final_price = pnr_res.get("price", seat_price)
                res_url = "https://ebilet.tcddtasimacilik.gov.tr/biletlerim-rezervasyonlarim"

                msg = (
                    f"🚨 KOLTUK BULUNDU VE RESMİ OLARAK ADINIZA KİLİTLENDİ!\n\n"
                    f"👤 Yolcu: {persona_name} (TCKN: {tckn[:3]}...{tckn[-2:]})\n"
                    f"🚆 Sefer: {task.origin} ➔ {task.destination} ({train_time})\n"
                    f"💺 Koltuk: {car_name}. Vagon - Koltuk {seat_num}\n"
                    f"🔖 Rezervasyon PNR: {pnr}\n"
                    f"⏳ Rezervasyon Bitiş: {exp_time}\n"
                    f"💰 Bilet Fiyatı: {final_price:.2f} TRY\n\n"
                    f"📲 2 AŞAMALI SMS GÜVENLİK ONAYI:\n"
                    f"Koltuk TCDD sisteminde adınıza rezerve edilip kilitlendi.\n"
                    f"Bankanızın 3D-Secure SMS onay kodunu tetiklemek için lütfen açılan rezervasyon sayfasından 'Satın Al'a tıklayın."
                )

                return BookingResult(
                    success=True,
                    requires_2fa=True,
                    pnr=pnr,
                    verification_url=res_url,
                    message=msg,
                    details={
                        "pnr": pnr,
                        "seat": seat_info,
                        "persona": persona,
                        "service": service.to_dict(),
                        "expirationTime": exp_time,
                        "price": final_price
                    }
                )

        # If Cloudflare Turnstile blocked headless lock_seat or create-pnr:
        # Launch automated browser assistant to select seat, fill persona & card, and trigger 3D-Secure SMS!
        try:
            from notifyseat.providers.tcdd_browser_buyer import TCDDBrowserBuyer
            browser_buyer = TCDDBrowserBuyer(self.config_mgr)
            browser_res = browser_buyer.execute_auto_buy(task, service, persona)
            if browser_res.get("success"):
                return BookingResult(
                    success=True,
                    requires_2fa=False,
                    pnr=browser_res.get("pnr"),
                    message=browser_res.get("message", "Bilet başarıyla satın alındı!"),
                    details={
                        "pnr": browser_res.get("pnr"),
                        "seat": seat_info,
                        "persona": persona,
                        "service": service.to_dict()
                    }
                )
        except Exception as e:
            logger.warning(f"Browser automation fallback encounter: {e}")

        # Provide direct instant access link and explicit seat instructions
        res_url = "https://ebilet.tcddtasimacilik.gov.tr/biletlerim-rezervasyonlarim"
        direct_url = f"https://ebilet.tcddtasimacilik.gov.tr/bilet-al?origin={task.origin}&dest={task.destination}&date={task.date}&time={train_time}"
        
        msg = (
            f"🚨 KOLTUK AÇILDI! {persona_name} İÇİN HEMEN BİLETLENDİRİLEBİLİR:\n\n"
            f"🚆 Sefer: {task.origin} ➔ {task.destination} ({train_time} Treni)\n"
            f"💺 Boş Koltuk: {car_name}. Vagon - No: {seat_num}\n"
            f"👤 Kayıtlı Yolcu: {persona_name} (TCKN: {tckn[:3]}...{tckn[-2:]})\n"
            f"💰 Fiyat: {seat_price:.2f} TRY\n\n"
            f"⚠️ TCDD bot güvenlik doğrulaması (Turnstile) devreye girdiğinden koltuk doğrudan tarayıcınıza açılıyor."
        )

        return BookingResult(
            success=True,
            requires_2fa=True,
            verification_url=direct_url,
            message=msg,
            details={
                "seat": seat_info,
                "persona": persona,
                "service": service.to_dict()
            }
        )
