"""TCDD Authentication & User Session Manager."""
import requests
import json
import time
import base64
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

    def __init__(self, config_mgr: Optional[ConfigManager] = None):
        self.config_mgr = config_mgr or ConfigManager()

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

                # Fetch full customer profile
                profile = self.load_customer(access_token)
                if profile:
                    cfg.tcdd_user.first_name = profile.get("firstName") or profile.get("name") or ""
                    cfg.tcdd_user.last_name = profile.get("lastName") or profile.get("surname") or ""
                    cfg.tcdd_user.tckn = str(profile.get("identityNumber") or profile.get("tckn") or "")
                    cfg.tcdd_user.phone = profile.get("phone") or profile.get("phoneNumber") or ""
                    cfg.tcdd_user.email = profile.get("email") or ""

                    # Automatically add the account owner as primary Persona
                    full_name = f"{cfg.tcdd_user.first_name} {cfg.tcdd_user.last_name}".strip() or username
                    primary_persona = {
                        "id": "self",
                        "first_name": cfg.tcdd_user.first_name or username,
                        "last_name": cfg.tcdd_user.last_name or "",
                        "full_name": full_name,
                        "tckn": cfg.tcdd_user.tckn,
                        "gender": profile.get("gender", "E"),  # E: Bay, K: Bayan
                        "birth_date": profile.get("birthDate", ""),
                        "phone": cfg.tcdd_user.phone,
                        "email": cfg.tcdd_user.email,
                        "is_self": True,
                        "label": f"{full_name} (Hesap Sahibi)"
                    }
                    # Update or insert primary persona
                    personas = [p for p in cfg.tcdd_user.saved_personas if p.get("id") != "self"]
                    personas.insert(0, primary_persona)
                    cfg.tcdd_user.saved_personas = personas

                self.config_mgr.save(cfg)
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

    # --- Persona (Passenger) Management ---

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
        """Saves a passenger persona to local config."""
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
        return persona

    def delete_persona(self, persona_id: str) -> bool:
        """Deletes a persona by id."""
        cfg = self.config_mgr.get()
        initial_len = len(cfg.tcdd_user.saved_personas)
        cfg.tcdd_user.saved_personas = [p for p in cfg.tcdd_user.saved_personas if str(p.get("id")) != str(persona_id)]
        if len(cfg.tcdd_user.saved_personas) < initial_len:
            self.config_mgr.save(cfg)
            return True
        return False
