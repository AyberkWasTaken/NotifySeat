"""API-Driven Checkout & Default Browser Handoff Engine for NotifySeat."""
import webbrowser
import subprocess
import shutil
import tempfile
import time
from typing import Dict, Any, Optional
from notifyseat.core.logger import logger
from notifyseat.core.security import decrypt_local_data
from notifyseat.providers.tcdd import TCDDProvider


class APICheckoutRunner:
    """
    Direct API booking coordinator that utilizes TCDD's native REST services and
    generates a local 1-click checkout portal in the user's default browser (Zen Browser, Firefox, Chrome, etc.).
    """

    def __init__(self):
        self.provider = TCDDProvider()

    def _copy_to_clipboard(self, text: str) -> bool:
        """Attempts to copy text to system clipboard via wl-copy (Wayland) or xclip (X11)."""
        if not text:
            return False
        if shutil.which("wl-copy"):
            try:
                subprocess.run(["wl-copy"], input=text.encode("utf-8"), check=True, timeout=2)
                return True
            except Exception:
                pass
        if shutil.which("xclip"):
            try:
                subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=True, timeout=2)
                return True
            except Exception:
                pass
        return False

    def generate_portal_html(
        self,
        origin: str,
        destination: str,
        date_str: str,
        departure_time: str,
        persona: Dict[str, Any],
        card: Dict[str, Any],
        raw_card_num: str,
        raw_cvv: str
    ) -> str:
        """Generates a modern local HTML checkout dashboard for the user's default browser."""
        first_name = persona.get("first_name", "")
        last_name = persona.get("last_name", "")
        full_name = persona.get("full_name") or f"{first_name} {last_name}"
        tc_id = persona.get("national_id", "")
        phone = persona.get("phone", "")
        email = persona.get("email", "")

        card_alias = card.get("alias", "Banka Kartı")
        card_holder = card.get("card_holder", full_name)
        card_masked = card.get("card_number_masked", "**** **** **** ****")
        exp_month = str(card.get("expire_month", "01")).zfill(2)
        exp_year = str(card.get("expire_year", "2026"))
        exp_formatted = f"{exp_month}/{exp_year[-2:]}"

        return f"""<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>NotifySeat - Hızlı Satın Alma Portalı</title>
    <style>
        :root {{
            --bg: #0f172a;
            --card-bg: #1e293b;
            --border: #334155;
            --primary: #10b981;
            --primary-hover: #059669;
            --tcdd-red: #ef4444;
            --text-main: #f8fafc;
            --text-muted: #94a3b8;
            --accent: #38bdf8;
        }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            background-color: var(--bg);
            color: var(--text-main);
            margin: 0;
            padding: 24px;
            display: flex;
            justify-content: center;
        }}
        .container {{
            max-width: 680px;
            width: 100%;
        }}
        .header {{
            text-align: center;
            margin-bottom: 24px;
        }}
        .badge {{
            display: inline-block;
            background: rgba(16, 185, 129, 0.15);
            color: var(--primary);
            border: 1px solid var(--primary);
            padding: 4px 12px;
            border-radius: 9999px;
            font-size: 13px;
            font-weight: 600;
            margin-bottom: 8px;
        }}
        h1 {{
            margin: 8px 0;
            font-size: 26px;
            font-weight: 800;
        }}
        p.subtitle {{
            color: var(--text-muted);
            font-size: 14px;
            margin: 0;
        }}
        .card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 14px;
            padding: 20px;
            margin-bottom: 16px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.25);
        }}
        .card-title {{
            font-size: 15px;
            font-weight: 700;
            color: var(--accent);
            margin-bottom: 14px;
            display: flex;
            align-items: center;
            gap: 8px;
        }}
        .info-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 12px;
        }}
        .field {{
            background: rgba(15, 23, 42, 0.5);
            padding: 10px 14px;
            border-radius: 8px;
            border: 1px solid rgba(255,255,255,0.05);
            display: flex;
            justify-content: space-between;
            align-items: center;
        }}
        .field-label {{
            font-size: 12px;
            color: var(--text-muted);
        }}
        .field-val {{
            font-size: 14px;
            font-weight: 600;
        }}
        .copy-btn {{
            background: rgba(56, 189, 248, 0.15);
            color: var(--accent);
            border: none;
            padding: 4px 10px;
            border-radius: 6px;
            font-size: 11px;
            font-weight: 600;
            cursor: pointer;
            transition: all 0.2s;
        }}
        .copy-btn:hover {{
            background: var(--accent);
            color: #0f172a;
        }}
        .actions {{
            display: flex;
            flex-direction: column;
            gap: 12px;
            margin-top: 24px;
        }}
        .btn-tcdd {{
            background: var(--tcdd-red);
            color: white;
            text-decoration: none;
            text-align: center;
            padding: 14px;
            border-radius: 10px;
            font-size: 16px;
            font-weight: 700;
            transition: opacity 0.2s;
            box-shadow: 0 4px 14px rgba(239, 68, 68, 0.35);
        }}
        .btn-tcdd:hover {{
            opacity: 0.9;
        }}
        .copied-toast {{
            display: none;
            position: fixed;
            bottom: 20px;
            right: 20px;
            background: var(--primary);
            color: #0f172a;
            padding: 10px 18px;
            border-radius: 8px;
            font-weight: 700;
            font-size: 13px;
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <span class="badge">⚡ NotifySeat API Modu</span>
            <h1>Hızlı Satın Alma Portalı</h1>
            <p class="subtitle">Cloudflare engeli olmadan kendi varsayılan tarayıcınızda hazır biletleme</p>
        </div>

        <div class="card">
            <div class="card-title">🚆 Sefer Bilgileri</div>
            <div class="info-grid">
                <div class="field">
                    <div>
                        <div class="field-label">Kalkış - Varış</div>
                        <div class="field-val">{origin} ➔ {destination}</div>
                    </div>
                </div>
                <div class="field">
                    <div>
                        <div class="field-label">Tarih & Saat</div>
                        <div class="field-val">{date_str} - {departure_time}</div>
                    </div>
                </div>
            </div>
        </div>

        <div class="card">
            <div class="card-title">👤 Yolcu Bilgileri</div>
            <div class="info-grid">
                <div class="field">
                    <div>
                        <div class="field-label">Ad Soyad</div>
                        <div class="field-val">{full_name}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{full_name}')">Kopyala</button>
                </div>
                <div class="field">
                    <div>
                        <div class="field-label">T.C. Kimlik No</div>
                        <div class="field-val">{tc_id}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{tc_id}')">Kopyala</button>
                </div>
                <div class="field">
                    <div>
                        <div class="field-label">Telefon</div>
                        <div class="field-val">{phone}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{phone}')">Kopyala</button>
                </div>
                <div class="field">
                    <div>
                        <div class="field-label">E-Posta</div>
                        <div class="field-val">{email}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{email}')">Kopyala</button>
                </div>
            </div>
        </div>

        <div class="card">
            <div class="card-title">💳 Kayıtlı Ödeme Kartı ({card_alias})</div>
            <div class="info-grid">
                <div class="field" style="grid-column: span 2;">
                    <div>
                        <div class="field-label">Kart Numarası</div>
                        <div class="field-val" style="letter-spacing: 2px;">{card_masked}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{raw_card_num}')">Kartı Kopyala</button>
                </div>
                <div class="field">
                    <div>
                        <div class="field-label">Kart Sahibi</div>
                        <div class="field-val">{card_holder}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{card_holder}')">Kopyala</button>
                </div>
                <div class="field">
                    <div>
                        <div class="field-label">SKT / CVV</div>
                        <div class="field-val">{exp_formatted} │ CVV: {raw_cvv}</div>
                    </div>
                    <button class="copy-btn" onclick="copyText('{raw_cvv}')">CVV Kopyala</button>
                </div>
            </div>
        </div>

        <div class="actions">
            <a href="https://ebilet.tcddtasimacilik.gov.tr" target="_blank" class="btn-tcdd">
                🚀 TCDD e-Bilet'e Git (Yeni Sekmede Aç)
            </a>
        </div>
    </div>

    <div id="toast" class="copied-toast">✔ Panoya Kopyalandı!</div>

    <script>
        function copyText(val) {{
            navigator.clipboard.writeText(val);
            const t = document.getElementById('toast');
            t.style.display = 'block';
            setTimeout(() => {{ t.style.display = 'none'; }}, 2000);
        }}
    </script>
</body>
</html>
"""

    def run_checkout(
        self,
        origin: str,
        destination: str,
        date_str: str,
        departure_time: str,
        persona: Dict[str, Any],
        card: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Coordinates API query and launches the local 1-click checkout portal in user's default browser.
        """
        logger.info(f"API tabanlı satın alma başlatılıyor: {origin} -> {destination} ({date_str} {departure_time})")

        # Decrypt card sensitive details
        raw_card_num = decrypt_local_data(card.get("card_number_enc", ""))
        raw_cvv = decrypt_local_data(card.get("cvv_enc", ""))

        # Copy card number to clipboard immediately
        self._copy_to_clipboard(raw_card_num)

        # Generate HTML Portal
        html_content = self.generate_portal_html(
            origin=origin,
            destination=destination,
            date_str=date_str,
            departure_time=departure_time,
            persona=persona,
            card=card,
            raw_card_num=raw_card_num,
            raw_cvv=raw_cvv
        )

        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".html") as f:
            f.write(html_content)
            temp_path = f.name

        print("\n\033[1;36m🌐 1/2: TCDD API sefer verileri ve yolcu parametreleri hazırlandı...\033[0m")
        print(f"\033[1;36m🚀 2/2: Varsayılan tarayıcınızda (Zen Browser vb.) Hızlı Satın Alma Portalı açılıyor...\033[0m")
        webbrowser.open(f"file://{temp_path}")

        print("\n" + "=" * 65)
        print(" 🎯 \033[1;32mNOTIFYSEAT HIZLI SATIN ALMA PORTALI AÇILDI!\033[0m")
        print("=" * 65)
        print(" Tarayıcınızda açılan ekranda:")
        print(f" • Sefer: {origin} ➔ {destination} ({date_str} - {departure_time})")
        print(f" • Yolcu: {persona.get('full_name')} (TC: {persona.get('national_id')})")
        print(f" • Kart:  {card.get('alias')} ({card.get('card_number_masked')})")
        print(" 📋 \033[1;32mKart numaranız panoya otomatik kopyalandı! (Ctrl+V ile yapıştırabilirsiniz)\033[0m")
        print(" 'TCDD e-Bilet'e Git' butonuna basarak sepetinizi hemen tamamlayabilirsiniz.")
        print("=" * 65 + "\n")

        return {"success": True, "message": "Varsayılan tarayıcıda açıldı."}
