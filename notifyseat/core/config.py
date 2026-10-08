"""Configuration management for NotifySeat."""
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any
import json
import os
from pathlib import Path


DEFAULT_CONFIG_PATH = Path.home() / ".notifyseat" / "config.json"


@dataclass
class EmailConfig:
    enabled: bool = False
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    use_tls: bool = True
    username: str = ""
    password: str = ""
    sender_email: str = ""
    recipient_email: str = ""


@dataclass
class WhatsAppConfig:
    enabled: bool = False
    phone_number: str = ""
    apikey: str = ""


@dataclass
class DesktopConfig:
    enabled: bool = True
    sound_enabled: bool = True
    sound_type: str = "chime"  # chime, bell, custom


@dataclass
class SMSConfig:
    enabled: bool = False
    provider: str = "netgsm"  # netgsm, twilio, custom_webhook
    api_key: str = ""
    api_secret: str = ""
    phone_number: str = ""
    sender_header: str = ""


@dataclass
class WebhookConfig:
    enabled: bool = False
    url: str = ""
    method: str = "POST"
    custom_headers: Dict[str, str] = field(default_factory=dict)


@dataclass
class TCDDUserConfig:
    logged_in: bool = False
    username: str = ""
    access_token: str = ""
    refresh_token: str = ""
    token_expires_at: float = 0.0
    user_id: str = ""
    first_name: str = ""
    last_name: str = ""
    tckn: str = ""
    phone: str = ""
    email: str = ""
    saved_personas: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class PaymentConfig:
    saved_cards: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def has_cards(self) -> bool:
        return len(self.saved_cards) > 0

    @property
    def default_card(self) -> Optional[Dict[str, Any]]:
        for c in self.saved_cards:
            if c.get("is_default"):
                return c
        return self.saved_cards[0] if self.saved_cards else None


@dataclass
class AppConfig:
    email: EmailConfig = field(default_factory=EmailConfig)
    whatsapp: WhatsAppConfig = field(default_factory=WhatsAppConfig)
    desktop: DesktopConfig = field(default_factory=DesktopConfig)
    sms: SMSConfig = field(default_factory=SMSConfig)
    webhook: WebhookConfig = field(default_factory=WebhookConfig)
    tcdd_user: TCDDUserConfig = field(default_factory=TCDDUserConfig)
    payment: PaymentConfig = field(default_factory=PaymentConfig)
    default_check_interval: int = 90
    user_name: str = "Ayberk"
    web_host: str = "127.0.0.1"
    web_port: int = 8080
    tcdd_token: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "email": asdict(self.email),
            "whatsapp": asdict(self.whatsapp),
            "desktop": asdict(self.desktop),
            "sms": asdict(self.sms),
            "webhook": asdict(self.webhook),
            "tcdd_user": asdict(self.tcdd_user),
            "payment": asdict(self.payment),
            "default_check_interval": self.default_check_interval,
            "user_name": self.user_name,
            "web_host": self.web_host,
            "web_port": self.web_port,
            "tcdd_token": self.tcdd_token
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AppConfig":
        cfg = cls()
        if "email" in data:
            cfg.email = EmailConfig(**data["email"])
        if "whatsapp" in data:
            cfg.whatsapp = WhatsAppConfig(**data["whatsapp"])
        if "desktop" in data:
            cfg.desktop = DesktopConfig(**data["desktop"])
        if "sms" in data:
            cfg.sms = SMSConfig(**data["sms"])
        if "webhook" in data:
            cfg.webhook = WebhookConfig(**data["webhook"])
        if "tcdd_user" in data:
            cfg.tcdd_user = TCDDUserConfig(**data["tcdd_user"])
        if "payment" in data:
            p_data = data["payment"]
            if isinstance(p_data, dict):
                # Auto-migrate legacy single card format if present
                if "saved_cards" in p_data:
                    cfg.payment = PaymentConfig(saved_cards=p_data["saved_cards"])
                elif p_data.get("has_card") and p_data.get("card_number_enc"):
                    migrated = [{
                        "id": "1",
                        "alias": "Varsayılan Kart",
                        "card_holder": p_data.get("card_holder", ""),
                        "card_number_masked": p_data.get("card_number_masked", ""),
                        "card_number_enc": p_data.get("card_number_enc", ""),
                        "expire_month": p_data.get("expire_month", ""),
                        "expire_year": p_data.get("expire_year", ""),
                        "cvv_enc": "",
                        "is_default": True
                    }]
                    cfg.payment = PaymentConfig(saved_cards=migrated)
                else:
                    cfg.payment = PaymentConfig()
        if "default_check_interval" in data:
            cfg.default_check_interval = int(data["default_check_interval"])
        if "user_name" in data:
            cfg.user_name = str(data["user_name"])
        if "web_host" in data:
            cfg.web_host = str(data["web_host"])
        if "web_port" in data:
            cfg.web_port = int(data["web_port"])
        if "tcdd_token" in data:
            cfg.tcdd_token = str(data["tcdd_token"])
        return cfg


class ConfigManager:
    """Manages reading and writing application configuration to local disk."""

    def __init__(self, config_path: Optional[Path] = None):
        self.config_path = config_path or DEFAULT_CONFIG_PATH
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config = self.load()

    def load(self) -> AppConfig:
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    cfg = AppConfig.from_dict(data)
                    if cfg.default_check_interval >= 300:
                        cfg.default_check_interval = 90
                        self.save(cfg)
                    return cfg
            except Exception:
                return AppConfig()
        cfg = AppConfig()
        self.save(cfg)
        return cfg

    def save(self, config: Optional[AppConfig] = None) -> None:
        if config is not None:
            self.config = config
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(self.config.to_dict(), f, indent=2, ensure_ascii=False)

    def get(self) -> AppConfig:
        return self.config
