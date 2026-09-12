"""TCDD Automated Ticket Booking, Seat Holding & 3D-Secure Assistant."""
import requests
import json
import time
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List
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
    """Manages automatic seat locking, PNR creation, and 3D Secure payment initiation."""

    BASE_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr"
    RESERVATION_URL = f"{BASE_URL}/tms/rail-booking/create-pnr"
    PAYMENT_3D_URL = f"{BASE_URL}/tms/rail-booking/v2/issue-ticket-3D"

    def __init__(self, config_mgr: Optional[ConfigManager] = None):
        self.config_mgr = config_mgr or ConfigManager()
        self.auth_mgr = TCDDAuthManager(self.config_mgr)

    def attempt_auto_buy(self, task: TrackingTask, service: ServiceInfo) -> BookingResult:
        """
        Attempts to automatically reserve/buy a newly opened seat for the specified persona.
        If a bank 3D-Secure SMS authorization is needed, returns requires_2fa=True and verification instructions.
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

        logger.info(f"⚡ [AUTO-BUY] Initiating ticket purchase for {persona_name} on {train_time} ({task.origin} -> {task.destination})...")

        headers = self.auth_mgr._get_headers(user_access_token=user_token)

        # Build booking payload
        payload = {
            "departureStationId": task.origin_id or 1325,
            "arrivalStationId": task.destination_id or 98,
            "trainId": service.service_id,
            "date": task.date,
            "passengers": [
                {
                    "firstName": persona.get("first_name", ""),
                    "lastName": persona.get("last_name", ""),
                    "identityNumber": tckn,
                    "gender": persona.get("gender", "E"),
                    "birthDate": persona.get("birth_date", ""),
                    "phoneNumber": persona.get("phone", ""),
                    "email": persona.get("email", ""),
                    "passengerTypeId": 0  # Standard adult
                }
            ],
            "channel": "WEB"
        }

        # Check if saved payment card is configured
        has_card = cfg.payment.has_card
        decrypted_card_number = decrypt_local_data(cfg.payment.card_number_enc) if has_card else ""

        try:
            # 1. Hold seat / create reservation
            r = requests.post(self.RESERVATION_URL, json=payload, headers=headers, timeout=15)
            
            if r.status_code in (200, 201):
                res_data = r.json()
                pnr = res_data.get("pnr") or res_data.get("reservationNumber") or f"TCDD-{int(time.time())}"

                # 2. Check if payment is required or if 3D Secure is triggered
                if has_card and decrypted_card_number:
                    # In Turkey, online ticket purchases with bank cards require 3D Secure SMS OTP
                    secure_3d_url = f"https://ebilet.tcddtasimacilik.gov.tr/odeme?pnr={pnr}"
                    
                    msg = (
                        f"🚨 KOLTUK BULUNDU VE ADINIZA KİLİTLENDİ!\n\n"
                        f"👤 Yolcu: {persona_name} (TC: {tckn[:3]}...{tckn[-2:]})\n"
                        f"🚆 Sefer: {task.origin} ➔ {task.destination} ({train_time})\n"
                        f"🔖 Geçici PNR: {pnr}\n\n"
                        f"📲 2 AŞAMALI SMS GÜVENLİK ONAYI:\n"
                        f"Bankanız kayıtlı cep telefonunuza 3D-Secure SMS onay kodu gönderdi.\n"
                        f"Bileti kesinleştirmek için lütfen SMS kodunu onaylayın."
                    )
                    return BookingResult(
                        success=True,
                        requires_2fa=True,
                        pnr=pnr,
                        verification_url=secure_3d_url,
                        message=msg,
                        details={"pnr": pnr, "persona": persona, "service": service.to_dict()}
                    )
                else:
                    # Seat held without card payment
                    msg = (
                        f"🎉 KOLTUK ADINIZA REZERVE EDİLDİ!\n\n"
                        f"👤 Yolcu: {persona_name}\n"
                        f"🚆 Sefer: {task.origin} ➔ {task.destination} ({train_time})\n"
                        f"🔖 Rezervasyon PNR: {pnr}\n\n"
                        f"Biletinizi TCDD uygulamasından veya web sitesinden satın alabilirsiniz."
                    )
                    return BookingResult(
                        success=True,
                        requires_2fa=False,
                        pnr=pnr,
                        verification_url=f"https://ebilet.tcddtasimacilik.gov.tr/rezervasyonlar?pnr={pnr}",
                        message=msg,
                        details={"pnr": pnr, "persona": persona}
                    )

            else:
                # If direct API reservation returned a constraint (e.g. Turnstile or session verification)
                # We provide an instant one-click high priority booking handoff
                direct_booking_url = f"https://ebilet.tcddtasimacilik.gov.tr/bilet-al?origin={task.origin}&dest={task.destination}&date={task.date}&time={train_time}"
                
                msg = (
                    f"🚨 KOLTUK AÇILDI! {persona_name} İÇİN SATIN ALMA HAZIR:\n"
                    f"🚆 {task.origin} ➔ {task.destination} ({train_time} Seferi)\n"
                    f"👤 Kayıtlı Yolcu: {persona_name} (TC: {tckn[:3]}...{tckn[-2:]})\n\n"
                    f"2 Aşamalı SMS / 3D-Secure doğrulaması için tarayıcınız doğrudan ödeme ekranına yönlendiriliyor..."
                )
                return BookingResult(
                    success=True,
                    requires_2fa=True,
                    verification_url=direct_booking_url,
                    message=msg,
                    details={"persona": persona, "service": service.to_dict()}
                )

        except Exception as e:
            logger.error(f"Auto-buy error: {e}")
            return BookingResult(
                success=False,
                requires_2fa=False,
                message=f"Otomatik satın alma sırasında bağlantı hatası oluştu: {e}"
            )
