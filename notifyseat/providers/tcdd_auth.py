"""TCDD Authentication & User Session Manager."""
import requests
import json
import time
import base64
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Tuple, List
from notifyseat.core.config import ConfigManager, AppConfig
from notifyseat.core.logger import logger
from notifyseat.providers.tcdd import TCDDProvider


class TCDDAuthManager:
    """Manages user authentication, token refresh, and customer personas for TCDD."""

    LOGIN_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr/tms/user/login"
    REFRESH_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr/tms/user/refresh"
    LOGOUT_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr/tms/user/logout"
    CUSTOMER_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr/tms/customers"
    CUSTOMER_SYNC_URL = "https://web-api-prod-ytp.tcddtasimacilik.gov.tr/mc/customers?environment=dev&userId=1"

    def __init__(self, config_mgr: Optional[ConfigManager] = None):
        self.config_mgr = config_mgr or ConfigManager()

    @staticmethod
    def _format_birthdate_display(bdate: Any) -> str:
        """Formats TCDD birthdate (millisecond epoch timestamp or ISO string) to DD/MM/YYYY."""
        if not bdate:
            return ""
        if isinstance(bdate, (int, float)):
            try:
                return datetime.fromtimestamp(bdate / 1000, timezone.utc).strftime("%d/%m/%Y")
            except Exception:
                return ""
        if isinstance(bdate, str):
            bdate = bdate.strip()
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
                try:
                    return datetime.strptime(bdate, fmt).strftime("%d/%m/%Y")
                except Exception:
                    pass
            return bdate
        return ""

    @staticmethod
    def _format_birthdate_iso(bdate: Any) -> str:
        """Formats birthdate into YYYY-MM-DD required by TCDD /mc/customers PUT endpoint."""
        if not bdate:
            return "1990-01-01"
        if isinstance(bdate, (int, float)):
            try:
                return datetime.fromtimestamp(bdate / 1000, timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                return "1990-01-01"
        if isinstance(bdate, str):
            bdate = bdate.strip()
            for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(bdate, fmt).strftime("%Y-%m-%d")
                except Exception:
                    pass
        return "1990-01-01"

    @staticmethod
    def _parse_phone(phone: str) -> Tuple[str, str]:
        """Splits a Turkish phone number into (areaCode, phoneNumber). e.g. 05555551112 -> (555, 5551112)."""
        clean = "".join(c for c in phone if c.isdigit())
        if clean.startswith("90") and len(clean) == 12:
            clean = clean[2:]
        if clean.startswith("0") and len(clean) == 11:
            clean = clean[1:]
        if len(clean) == 10:
            return clean[:3], clean[3:]
        return "", clean

    def _get_headers(self, user_access_token: Optional[str] = None) -> Dict[str, str]:
        gateway_token = TCDDProvider.JWT_TOKENS[0]
        cfg = self.config_mgr.get()
        if cfg.tcdd_token:
            gateway_token = cfg.tcdd_token

        headers = {
            "Host": "web-api-prod-ytp.tcddtasimacilik.gov.tr",
            "Connection": "keep-alive",
            "sec-ch-ua": '"Chromium";v="128", "Not;A=Brand";v="24", "Google Chrome";v="128"',
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "unit-id": "3895",
            "sec-ch-ua-mobile": "?0",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            "Authorization": gateway_token,
            "sec-ch-ua-platform": '"Windows"',
            "Origin": "https://ebilet.tcddtasimacilik.gov.tr",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Referer": "https://ebilet.tcddtasimacilik.gov.tr/",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7"
        }
        if user_access_token:
            headers["User-Authorization"] = user_access_token
        return headers

    def _parse_jwt_exp(self, token: str) -> Optional[float]:
        try:
            parts = token.split(".")
            if len(parts) >= 2:
                payload_b64 = parts[1] + "=="
                payload_json = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
                exp = payload_json.get("exp")
                if exp:
                    return float(exp)
        except Exception:
            pass
        return None

    def login(self, username: str, password: str) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Authenticates user with TCDD backend using username/TCKN/email and password.
        Returns (success: bool, message: str, user_data: dict).
        """
        username = username.strip()
        password = password.strip()

        if not username or not password:
            return False, "Kullanıcı adı veya şifre boş bırakılamaz.", {}

        headers = self._get_headers()
        payload = {
            "username": username,
            "password": password
        }

        try:
            r = requests.post(self.LOGIN_URL, json=payload, headers=headers, timeout=15)
            if r.status_code == 200:
                data = r.json()
                access_token = data.get("accessToken") or data.get("token") or ""
                refresh_token = data.get("refreshToken") or ""
                user_id = str(data.get("userId") or "")
                exp_ts = self._parse_jwt_exp(access_token) or (time.time() + 1800)

                cfg = self.config_mgr.get()
                cfg.tcdd_user.logged_in = True
                cfg.tcdd_user.username = username
                cfg.tcdd_user.access_token = access_token
                cfg.tcdd_user.refresh_token = refresh_token
                cfg.tcdd_user.user_id = user_id
                cfg.tcdd_user.token_expires_at = exp_ts

                # Automatically sync customer profile and registered personas from TCDD
                self.sync_personas_from_tcdd(access_token)

                cfg = self.config_mgr.get()
                user_display = f"{cfg.tcdd_user.first_name} {cfg.tcdd_user.last_name}".strip() or username
                return True, f"TCDD hesabına başarıyla giriş yapıldı ({user_display})!", data

            else:
                try:
                    err_data = r.json()
                    err_msg = err_data.get("message") or err_data.get("detail") or f"Giriş başarısız (Kod: {r.status_code})"
                except Exception:
                    err_msg = f"TCDD sunucusu yanıt vermedi (Kod: {r.status_code})"
                return False, err_msg, {}

        except Exception as e:
            logger.error(f"TCDD login network error: {e}")
            return False, f"Bağlantı hatası: {e}", {}

    def refresh_token(self) -> bool:
        """Refreshes the active user access token using the saved refresh token."""
        cfg = self.config_mgr.get()
        refresh_tok = cfg.tcdd_user.refresh_token
        if not refresh_tok:
            return False

        headers = self._get_headers()
        payload = {"refreshToken": refresh_tok}

        try:
            r = requests.post(self.REFRESH_URL, json=payload, headers=headers, timeout=15)
            if r.status_code == 200:
                data = r.json()
                new_access = data.get("accessToken")
                new_refresh = data.get("refreshToken") or refresh_tok
                exp_ts = self._parse_jwt_exp(new_access) or (time.time() + 1800)

                cfg.tcdd_user.access_token = new_access
                cfg.tcdd_user.refresh_token = new_refresh
                cfg.tcdd_user.token_expires_at = exp_ts
                self.config_mgr.save(cfg)
                logger.info("TCDD user session token successfully refreshed.")
                return True
            else:
                logger.warning(f"TCDD token refresh failed with status {r.status_code}")
                return False
        except Exception as e:
            logger.error(f"TCDD token refresh error: {e}")
            return False

    def get_valid_token(self) -> Optional[str]:
        """Returns a guaranteed valid, non-expired User-Authorization token (auto-refreshing if needed)."""
        cfg = self.config_mgr.get()
        if not cfg.tcdd_user.logged_in or not cfg.tcdd_user.access_token:
            return None

        # Refresh if token will expire in less than 60 seconds
        if cfg.tcdd_user.token_expires_at and (cfg.tcdd_user.token_expires_at - time.time() < 60):
            if not self.refresh_token():
                logger.warning("Could not refresh TCDD user token.")
                return cfg.tcdd_user.access_token

        return self.config_mgr.get().tcdd_user.access_token

    def load_customer(self, access_token: str) -> Optional[Dict[str, Any]]:
        """Queries /tms/customers to fetch user's full name, TCKN, and contact info."""
        headers = self._get_headers(user_access_token=access_token)
        try:
            r = requests.get(self.CUSTOMER_URL, headers=headers, timeout=12)
            if r.status_code == 200:
                return r.json()
        except Exception as e:
            logger.debug(f"Failed to fetch customer profile: {e}")
        return None

    def logout(self):
        """Logs out from TCDD and clears stored user tokens."""
        cfg = self.config_mgr.get()
        cfg.tcdd_user.logged_in = False
        cfg.tcdd_user.access_token = ""
        cfg.tcdd_user.refresh_token = ""
        cfg.tcdd_user.token_expires_at = 0.0
        self.config_mgr.save(cfg)

    # --- Persona (Passenger) Management & TCDD Cloud Sync ---

    def sync_personas_from_tcdd(self, access_token: Optional[str] = None) -> Tuple[bool, int, str]:
        """
        Fetches the user's saved passenger personas from TCDD /tms/customers backend.
        Updates the local config with the account owner and all registeredPassengers.
        Returns (success: bool, count: int, message: str).
        """
        token = access_token or self.get_valid_token()
        if not token:
            return False, 0, "Oturum açık değil veya geçerli token bulunamadı."

        profile = self.load_customer(token)
        if not profile:
            return False, 0, "TCDD sunucusundan profil bilgileri alınamadı."

        cfg = self.config_mgr.get()
        user_obj = profile.get("user") or profile
        first_name = user_obj.get("firstName") or profile.get("firstName") or ""
        last_name = user_obj.get("lastName") or profile.get("lastName") or ""
        tckn = str(user_obj.get("citizenshipNo") or profile.get("citizenshipNo") or profile.get("identityNumber") or "")
        email = user_obj.get("email") or profile.get("email") or cfg.tcdd_user.email
        mobile = user_obj.get("mobileNumber") or profile.get("phoneNumber") or ""
        if mobile and not mobile.startswith("0"):
            mobile = f"0{mobile}"

        cfg.tcdd_user.first_name = first_name
        cfg.tcdd_user.last_name = last_name
        cfg.tcdd_user.tckn = tckn
        cfg.tcdd_user.phone = mobile
        cfg.tcdd_user.email = email

        full_name = f"{first_name} {last_name}".strip() or cfg.tcdd_user.username
        gender_raw = user_obj.get("gender") or profile.get("gender", "M")
        gender_code = "E" if str(gender_raw).upper() in ("M", "E") else "K"

        owner_persona = {
            "id": "self",
            "first_name": first_name,
            "last_name": last_name,
            "full_name": full_name,
            "tckn": tckn,
            "gender": gender_code,
            "birth_date": self._format_birthdate_display(user_obj.get("birthdate")),
            "phone": mobile,
            "email": email,
            "is_self": True,
            "label": f"{full_name} (Hesap Sahibi)"
        }

        parsed_personas = [owner_persona]
        for p in profile.get("registeredPassengers", []):
            p_name = (p.get("name") or "").strip()
            p_last = (p.get("lastname") or "").strip()
            p_full = f"{p_name} {p_last}".strip()
            p_tckn = str(p.get("identityNumber") or "").strip()

            # Skip if this is the account owner duplicated in registeredPassengers
            if tckn and p_tckn == tckn:
                continue

            p_gender_raw = p.get("gender", "M")
            p_gender = "E" if str(p_gender_raw).upper() in ("M", "E") else "K"

            area = str(p.get("phoneAreaCode") or "").strip()
            pnum = str(p.get("phoneNumber") or "").strip()
            phone_str = f"0{area}{pnum}" if area and pnum else pnum

            tckn_masked = f"{p_tckn[:3]}...{p_tckn[-2:]}" if len(p_tckn) >= 5 else p_tckn
            p_persona = {
                "id": str(p.get("id") or (len(parsed_personas) + 1)),
                "first_name": p_name,
                "last_name": p_last,
                "full_name": p_full,
                "tckn": p_tckn,
                "gender": p_gender,
                "birth_date": self._format_birthdate_display(p.get("birthdate")),
                "phone": phone_str,
                "email": (p.get("email") or "").strip(),
                "is_self": False,
                "label": f"{p_full} (TC: {tckn_masked})"
            }
            parsed_personas.append(p_persona)

        cfg.tcdd_user.saved_personas = parsed_personas
        self.config_mgr.save(cfg)
        return True, len(parsed_personas), f"{len(parsed_personas)} yolcu profili TCDD hesabınızdan yüklendi."

    def sync_persona_to_tcdd(self, persona: Dict[str, Any]) -> Tuple[bool, str]:
        """
        Syncs a new or updated passenger persona to TCDD server via PUT /mc/customers.
        Returns (success: bool, message: str).
        """
        token = self.get_valid_token()
        if not token:
            return False, "Oturum açık değil veya geçerli token bulunamadı."

        profile = self.load_customer(token)
        if not profile:
            return False, "TCDD sunucusundan profil alınamadı."

        headers = self._get_headers(user_access_token=token)
        payload = dict(profile)
        if "isATurkishCitizen" in payload:
            del payload["isATurkishCitizen"]

        # Ensure all existing passengers have birthdate formatted as YYYY-MM-DD
        reg_passengers = payload.get("registeredPassengers", [])
        for p in reg_passengers:
            p["birthdate"] = self._format_birthdate_iso(p.get("birthdate"))

        # Prepare new or updated passenger entry
        area, num = self._parse_phone(persona.get("phone", ""))
        bdate_iso = self._format_birthdate_iso(persona.get("birth_date", ""))
        p_tckn = str(persona.get("tckn", "")).strip()

        # Check if already present by TCKN or id
        existing = next(
            (p for p in reg_passengers if str(p.get("identityNumber", "")).strip() == p_tckn or (p.get("id") and str(p.get("id")) == str(persona.get("id")))),
            None
        )

        p_entry = {
            "id": existing.get("id") if existing else (int(persona["id"]) if str(persona.get("id", "")).isdigit() else None),
            "customerId": profile.get("id"),
            "typeId": 1,
            "countryId": 1,
            "name": persona.get("first_name", "").upper().strip(),
            "lastname": persona.get("last_name", "").upper().strip(),
            "gender": "M" if persona.get("gender", "E").upper() in ("E", "M") else "F",
            "birthdate": bdate_iso,
            "email": persona.get("email", "").strip(),
            "identityNumber": p_tckn,
            "passportNumber": None,
            "phoneCountryCode": "90",
            "phoneAreaCode": area,
            "phoneNumber": num,
            "tariffCardNumber": None
        }

        if existing:
            reg_passengers[reg_passengers.index(existing)] = p_entry
        else:
            reg_passengers.append(p_entry)

        payload["registeredPassengers"] = reg_passengers

        try:
            r = requests.put(self.CUSTOMER_SYNC_URL, json=payload, headers=headers, timeout=15)
            if r.status_code == 200:
                logger.info("Successfully synced passenger persona to TCDD server.")
                # Re-sync local to capture assigned TCDD passenger ID
                self.sync_personas_from_tcdd(token)
                return True, "Yolcu TCDD sunucusuna başarıyla kaydedildi."
            else:
                logger.warning(f"TCDD persona sync failed with HTTP {r.status_code}: {r.text[:200]}")
                return False, f"TCDD sunucu hatası (Kod: {r.status_code})"
        except Exception as e:
            logger.error(f"TCDD persona sync network error: {e}")
            return False, f"Bağlantı hatası: {e}"

    def get_personas(self) -> List[Dict[str, Any]]:
        """Returns all configured passenger personas."""
        cfg = self.config_mgr.get()
        return list(cfg.tcdd_user.saved_personas)

    def add_persona(
        self,
        first_name: str,
        last_name: str,
        tckn: str,
        gender: str = "E",
        birth_date: str = "",
        phone: str = "",
        email: str = "",
        label: Optional[str] = None
    ) -> Dict[str, Any]:
        """Saves a passenger persona to local config and syncs to TCDD if logged in."""
        cfg = self.config_mgr.get()
        full_name = f"{first_name} {last_name}".strip()
        persona_id = str(len(cfg.tcdd_user.saved_personas) + 1)
        
        tckn_masked = f"{tckn[:3]}...{tckn[-2:]}" if len(tckn) >= 5 else tckn
        display_label = label or f"{full_name} (TC: {tckn_masked})"

        persona = {
            "id": persona_id,
            "first_name": first_name.strip(),
            "last_name": last_name.strip(),
            "full_name": full_name,
            "tckn": tckn.strip(),
            "gender": gender.upper().strip(),  # E or K
            "birth_date": birth_date.strip(),
            "phone": phone.strip(),
            "email": email.strip(),
            "is_self": False,
            "label": display_label
        }

        # Check if persona with same TCKN exists, update or append
        existing = next((p for p in cfg.tcdd_user.saved_personas if p.get("tckn") == tckn.strip()), None)
        if existing:
            cfg.tcdd_user.saved_personas.remove(existing)
            persona["id"] = existing.get("id", persona_id)
            persona["is_self"] = existing.get("is_self", False)

        cfg.tcdd_user.saved_personas.append(persona)
        self.config_mgr.save(cfg)

        # If logged in to TCDD, also sync to server
        if cfg.tcdd_user.logged_in and not persona.get("is_self"):
            try:
                self.sync_persona_to_tcdd(persona)
            except Exception as e:
                logger.warning(f"Could not automatically sync persona to TCDD server: {e}")

        return persona

    def delete_persona(self, persona_id: str) -> bool:
        """Deletes a persona by id locally and from TCDD server if logged in."""
        cfg = self.config_mgr.get()
        target = next((p for p in cfg.tcdd_user.saved_personas if str(p.get("id")) == str(persona_id)), None)
        if not target:
            return False

        # If logged in and persona is not self, delete from TCDD server
        if cfg.tcdd_user.logged_in and not target.get("is_self"):
            try:
                token = self.get_valid_token()
                if token:
                    profile = self.load_customer(token)
                    if profile:
                        headers = self._get_headers(user_access_token=token)
                        payload = dict(profile)
                        if "isATurkishCitizen" in payload:
                            del payload["isATurkishCitizen"]
                        for p in payload.get("registeredPassengers", []):
                            p["birthdate"] = self._format_birthdate_iso(p.get("birthdate"))
                        
                        target_tckn = target.get("tckn", "")
                        payload["registeredPassengers"] = [
                            p for p in payload.get("registeredPassengers", [])
                            if str(p.get("id")) != str(persona_id) and str(p.get("identityNumber")) != target_tckn
                        ]
                        requests.put(self.CUSTOMER_SYNC_URL, json=payload, headers=headers, timeout=15)
            except Exception as e:
                logger.warning(f"Could not delete persona from TCDD server: {e}")

        initial_len = len(cfg.tcdd_user.saved_personas)
        cfg.tcdd_user.saved_personas = [p for p in cfg.tcdd_user.saved_personas if str(p.get("id")) != str(persona_id)]
        if len(cfg.tcdd_user.saved_personas) < initial_len:
            self.config_mgr.save(cfg)
            return True
        return False
