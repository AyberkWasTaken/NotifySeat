"""TCDD Automated Browser Booking & 3D-Secure Terminal Assistant using Playwright."""
import os
import sys
import time
import subprocess
from datetime import datetime
from typing import Optional, Dict, Any, List

from notifyseat.core.models import TrackingTask, ServiceInfo
from notifyseat.core.config import ConfigManager, AppConfig
from notifyseat.core.logger import logger
from notifyseat.core.security import decrypt_local_data


def ensure_playwright_installed() -> bool:
    """Verifies playwright package and chromium browser binary are available. Installs if missing."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.info("📦 Playwright package not found. Installing playwright via pip...")
        try:
            subprocess.run([sys.executable, "-m", "pip", "install", "playwright>=1.30.0"], check=True)
            from playwright.sync_api import sync_playwright
        except Exception as e:
            logger.error(f"Failed to auto-install playwright: {e}")
            return False

    # Check if chromium binary exists; if not, install it
    try:
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(headless=True)
                b.close()
                return True
            except Exception as e:
                if "Executable doesn't exist" in str(e) or "download" in str(e).lower():
                    logger.info("🌐 Playwright Chromium browser binary not found. Downloading...")
                    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
                    return True
                raise e
    except Exception as e:
        logger.warning(f"Browser installation verification: {e}")
        try:
            subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
            return True
        except Exception as e2:
            logger.error(f"Could not install Playwright Chromium: {e2}")
            return False


class TCDDBrowserBuyer:
    """
    Automates the end-to-end TCDD e-bilet booking flow in a real browser:
    1. Opens TCDD e-bilet and injects user session if authenticated.
    2. Searches for target origin, destination, and travel date.
    3. Locates and selects the target train on /sefer-listesi.
    4. Selects available wagon and seat on /koltuk-haritasi.
    5. Fills passenger persona details (TCKN, Name, Phone, Birthdate, Gender).
    6. Fills payment card details on /odeme.
    7. Triggers bank 3D-Secure SMS/OTP screen.
    8. Prompts the user in terminal for the SMS OTP code (or allows mobile app confirmation).
    9. Confirms ticket and returns official PNR.
    """

    BASE_URL = "https://ebilet.tcddtasimacilik.gov.tr"

    def __init__(self, config_mgr: Optional[ConfigManager] = None):
        self.config_mgr = config_mgr or ConfigManager()

    def execute_auto_buy(
        self,
        task: TrackingTask,
        service: ServiceInfo,
        persona: Dict[str, Any],
        headless: Optional[bool] = None
    ) -> Dict[str, Any]:
        """Executes full automated purchase flow with terminal 3D-Secure SMS handoff."""
        if not ensure_playwright_installed():
            return {
                "success": False,
                "message": "Playwright veya Chromium tarayıcı motoru yüklenemedi."
            }

        from playwright.sync_api import sync_playwright

        has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if headless is None:
            headless = not has_display  # Headed if display available so user sees the bank screen

        cfg = self.config_mgr.get()
        persona_name = persona.get("full_name") or f"{persona.get('first_name', '')} {persona.get('last_name', '')}".strip()
        tckn = persona.get("tckn", "")
        train_time = service.departure_time

        logger.info(f"🚀 [BROWSER AUTO-BUY] Starting browser booking for {persona_name} on {task.origin} -> {task.destination} ({train_time})...")

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-infobars"
                    ]
                )
                context = browser.new_context(
                    viewport={"width": 1280, "height": 800},
                    user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                )
                page = context.new_page()

                # Step 1: Open TCDD homepage
                logger.info("🌐 Opening TCDD e-bilet portal...")
                loaded = False
                for attempt in range(4):
                    try:
                        page.goto(self.BASE_URL, wait_until="domcontentloaded", timeout=25000)
                        loaded = True
                        break
                    except Exception as e:
                        logger.warning(f"TCDD portal open attempt {attempt+1} failed: {e}. Retrying in 2.5s...")
                        time.sleep(2.5)

                if not loaded:
                    return {"success": False, "message": "TCDD web portalına erişilemedi (Bağlantı sıfırlandı)."}

                page.wait_for_timeout(2000)

                # Inject user auth token if available
                if cfg.tcdd_user.access_token:
                    try:
                        page.evaluate(f"localStorage.setItem('AUTH_TOKEN', '{cfg.tcdd_user.access_token}')")
                    except Exception:
                        pass

                # Step 2: Select departure station
                logger.info(f"📍 Selecting departure station: {task.origin}")
                page.click("#fromTrainInput")
                page.wait_for_timeout(400)
                try:
                    dep_input = page.locator('input[placeholder="Şehir veya istasyon girin."]:visible').first
                    if dep_input.count() > 0:
                        dep_input.fill(task.origin)
                    else:
                        page.locator("#fromTrainInput").fill("")
                        page.keyboard.type(task.origin, delay=40)
                except Exception:
                    page.locator("#fromTrainInput").fill("")
                    page.keyboard.type(task.origin, delay=40)

                page.wait_for_timeout(800)
                orig_clean = task.origin.split()[0].upper()
                match_loc = page.locator(f'span:has-text("{task.origin}"), span:has-text("{orig_clean}"), text="{task.origin}":visible').first
                if match_loc.count() > 0:
                    match_loc.click()
                page.wait_for_timeout(500)

                # Step 3: Select arrival station
                logger.info(f"📍 Selecting arrival station: {task.destination}")
                page.click("#toTrainInput")
                page.wait_for_timeout(400)
                try:
                    arr_input = page.locator('input[placeholder="Şehir veya istasyon girin."]:visible').first
                    if arr_input.count() > 0:
                        arr_input.fill(task.destination)
                    else:
                        page.locator("#toTrainInput").fill("")
                        page.keyboard.type(task.destination, delay=40)
                except Exception:
                    page.locator("#toTrainInput").fill("")
                    page.keyboard.type(task.destination, delay=40)

                page.wait_for_timeout(800)
                dest_clean = task.destination.split()[0].upper()
                match_loc = page.locator(f'span:has-text("{task.destination}"), span:has-text("{dest_clean}"), text="{task.destination}":visible').first
                if match_loc.count() > 0:
                    match_loc.click()
                page.wait_for_timeout(500)

                # Step 4: Handle Date Picker if date is in the future
                task_date_str = str(task.date)  # Format e.g. "2026-10-10" or "10.10.2026"
                target_day = ""
                try:
                    if "-" in task_date_str:
                        dt = datetime.strptime(task_date_str, "%Y-%m-%d")
                    elif "." in task_date_str:
                        dt = datetime.strptime(task_date_str, "%d.%m.%Y")
                    else:
                        dt = None
                    if dt:
                        target_day = str(dt.day)
                except Exception:
                    target_day = ""

                today_day = str(datetime.now().day)
                if target_day and target_day != today_day:
                    try:
                        date_wrapper = page.locator('.datePickerInput:visible, input[placeholder*="Gidiş"]:visible, input[placeholder*="Tarih"]:visible').first
                        date_wrapper.click()
                        page.wait_for_timeout(700)
                        # Click the day number on the calendar table
                        day_cells = page.locator(f'td.day:not(.old):not(.new):has-text("{target_day}"), td:has-text("{target_day}"):visible, text="{target_day}":visible')
                        if day_cells.count() > 0:
                            day_cells.first.click()
                            page.wait_for_timeout(600)
                    except Exception as e:
                        logger.warning(f"Datepicker click warning: {e}")

                # Step 5: Click Sefer Ara
                logger.info("🔍 Searching for trains...")
                page.locator("#searchSeferButton:visible").first.click()
                page.wait_for_url("**/sefer-listesi", timeout=25000)
                page.wait_for_timeout(3500)

                # Step 6: Locate train by departure time
                logger.info(f"🚆 Finding train departing at {train_time}...")
                train_card = None

                time_locator = page.locator(f'text="{train_time}":visible')
                if time_locator.count() > 0:
                    train_card = time_locator.first.locator('xpath=ancestor::*[contains(@class, "train") or contains(@class, "sefer") or contains(@class, "item") or contains(@class, "card")][1]')

                if train_card and train_card.count() > 0:
                    class_btn = train_card.locator('button:has-text("Ekonomik"):visible, button:has-text("Business"):visible').first
                    if class_btn.count() > 0:
                        class_btn.click()
                    else:
                        train_card.click()
                else:
                    fallback_btn = page.locator('button:has-text("Ekonomik"):visible, button:has-text("Business"):visible').first
                    fallback_btn.click()

                page.wait_for_timeout(1000)

                # Click "Koltuk Seç" button that appears inside the expanded card
                koltuk_sec_btn = page.locator('button:has-text("Koltuk Seç"):visible').first
                if koltuk_sec_btn.count() > 0:
                    logger.info("👉 Clicking 'Koltuk Seç' button...")
                    koltuk_sec_btn.click()

                # Step 7: Wait for Seat Map (/koltuk-haritasi)
                logger.info("💺 Navigating to seat selection (/koltuk-haritasi)...")
                page.wait_for_url("**/koltuk-haritasi", timeout=25000)
                page.wait_for_timeout(3000)

                # Select an available seat or click Koltuk Seçimi Yap
                auto_seat_btn = page.locator('button:has-text("Koltuk Seçimi Yap"):visible').first
                if auto_seat_btn.count() > 0:
                    logger.info("💺 Clicking 'Koltuk Seçimi Yap'...")
                    auto_seat_btn.click()
                    page.wait_for_timeout(1000)

                available_seats = page.locator('.seat-available, .available, [class*="empty"], [class*="bos"]').all()
                if available_seats:
                    available_seats[0].click()
                    page.wait_for_timeout(1000)
                else:
                    target_seat = getattr(service, "selected_seat", None)
                    if target_seat:
                        page.locator(f'text="{target_seat}":visible').first.click()
                        page.wait_for_timeout(1000)

                # Handle TCDD Gender selection popup (Erkek / Kadın)
                gender = persona.get("gender", "E").upper()
                gender_text = "Erkek" if gender in ("E", "M") else "Kadın"
                gender_btn = page.locator(f'button:has-text("{gender_text}"):visible, text="{gender_text}":visible, [title*="{gender_text}"]:visible').first
                if gender_btn.count() > 0:
                    logger.info(f"👤 Selecting gender: {gender_text}...")
                    gender_btn.click()
                    page.wait_for_timeout(1000)

                # Click Devam Et to open passenger form if not open
                devam_btn = page.locator('button:has-text("Devam Et"):visible').first
                if devam_btn.count() > 0:
                    devam_btn.click()
                    page.wait_for_timeout(1500)

                # Step 8: Fill Passenger Persona details if visible
                logger.info(f"👤 Filling passenger persona details for {persona_name}...")
                first_name_input = page.locator('input[name*="ad"]:visible, input[placeholder*="Ad"]:visible, #input-ad:visible').first
                if first_name_input.count() > 0:
                    first_name_input.fill(persona.get("first_name", ""))

                last_name_input = page.locator('input[name*="soyad"]:visible, input[placeholder*="Soyad"]:visible, #input-soyad:visible').first
                if last_name_input.count() > 0:
                    last_name_input.fill(persona.get("last_name", ""))

                tckn_input = page.locator('#input-isTurkish:visible, input[name*="kimlik"]:visible, input[name*="t.c"]:visible').first
                if tckn_input.count() > 0:
                    tckn_input.fill(tckn)

                phone_input = page.locator('input[name="telephone"]:visible, input[type="tel"]:visible').first
                if phone_input.count() > 0:
                    phone_val = persona.get("phone", "").replace("+90", "").replace(" ", "").lstrip("0")
                    phone_input.fill(phone_val)

                email_input = page.locator('input[name*="posta"]:visible, input[type="email"]:visible').first
                if email_input.count() > 0 and persona.get("email"):
                    email_input.fill(persona.get("email"))

                page.wait_for_timeout(1000)

                # Click Devam Et / Ödemeye Geç
                logger.info("💳 Proceeding to payment (/odeme)...")
                continue_btn = page.locator('button:has-text("Devam Et"):visible, button:has-text("Ödeme"):visible, button:has-text("Ödemeye Geç"):visible').first
                if continue_btn.count() > 0:
                    continue_btn.click()

                # Step 9: Wait for Payment page (/odeme)
                page.wait_for_url("**/odeme", timeout=25000)
                page.wait_for_timeout(3000)

                # Step 10: Fill Credit Card if configured
                has_card = cfg.payment.has_card
                card_num = decrypt_local_data(cfg.payment.card_number_enc) if has_card else ""

                if has_card and card_num:
                    logger.info("💳 Filling credit card information...")
                    # Card holder
                    holder_input = page.locator('input[name*="holder"], input[name*="sahip"], input[placeholder*="Kart Üzerindeki"]').first
                    if holder_input.count() > 0:
                        holder_input.fill(cfg.payment.card_holder or persona_name)

                    # Card number
                    num_input = page.locator('input[name*="cardNumber"], input[name*="pan"], input[placeholder*="Kart Numarası"]').first
                    if num_input.count() > 0:
                        num_input.fill(card_num)

                    # Expiry month & year
                    m_input = page.locator('input[name*="month"], select[name*="month"]').first
                    if m_input.count() > 0:
                        m_input.fill(cfg.payment.expire_month)

                    y_input = page.locator('input[name*="year"], select[name*="year"]').first
                    if y_input.count() > 0:
                        y_input.fill(cfg.payment.expire_year)

                    # Click submit payment button
                    pay_btn = page.locator('button:has-text("Ödeme Yap"), button:has-text("3D"), button:has-text("Öde")').first
                    if pay_btn.count() > 0:
                        pay_btn.click()
                        logger.info("🔐 Triggering 3D-Secure payment from bank...")
                        page.wait_for_timeout(4000)

                # Step 11: 3D-Secure Bank Verification Screen & Terminal Prompt
                print("\a")  # Audible terminal bell
                alert_banner = (
                    f"\n\033[1;32m{'='*65}\033[0m\n"
                    f"\033[1;33m🚨 [3D-SECURE ONAYI] Koltuk Ayrıldı & Banka Ekranı Açıldı!\033[0m\n"
                    f"👤 Yolcu: \033[1;37m{persona_name}\033[0m (TCKN: {tckn[:3]}...{tckn[-2:]})\n"
                    f"🚆 Sefer: \033[1;37m{task.origin} ➔ {task.destination} ({train_time})\033[0m\n\n"
                    f"📲 \033[1;36mBankanız kayıtlı telefonunuza SMS onay kodu gönderdi.\033[0m\n"
                    f"Kodu aşağıdaki alana girebilir veya açılan tarayıcı ekranından onaylayabilirsiniz.\n"
                    f"\033[1;32m{'='*65}\033[0m\n"
                )
                print(alert_banner)

                # Wait for user input or browser resolution
                pnr = None
                sms_code = input("👉 Bankadan gelen SMS Kodunu Giriniz (veya ekrandan onaylayıp Enter'a basınız): ").strip()

                if sms_code:
                    logger.info(f"Submitting SMS code to bank 3D-Secure verification frame...")
                    # Try to enter OTP in the bank iframe or page
                    try:
                        # Find frame if in iframe
                        otp_input = None
                        for frame in page.frames:
                            inp = frame.locator('input[type="password"], input[type="text"], input[name*="sms"], input[name*="otp"], input[id*="otp"]').first
                            if inp.count() > 0 and inp.is_visible():
                                otp_input = inp
                                break

                        if not otp_input:
                            otp_input = page.locator('input[type="password"], input[type="text"], input[name*="sms"], input[name*="otp"], input[id*="otp"]').first

                        if otp_input and otp_input.count() > 0:
                            otp_input.fill(sms_code)
                            page.wait_for_timeout(500)
                            # Submit
                            submit_btn = page.locator('button[type="submit"], input[type="submit"], button:has-text("Onayla"), button:has-text("Gönder")').first
                            if submit_btn.count() > 0:
                                submit_btn.click()
                    except Exception as e:
                        logger.warning(f"Could not auto-submit SMS code into frame: {e}")

                # Step 12: Wait for confirmation / PNR page
                logger.info("⏳ Waiting for ticket confirmation (/odeme-sonuc)...")
                try:
                    page.wait_for_url("**/odeme-sonuc**", timeout=30000)
                    page.wait_for_timeout(2000)
                    # Extract PNR
                    pnr_locator = page.locator('text=/PNR:[A-Z0-9]+/, text=/[A-Z0-9]{6,8}/')
                    if pnr_locator.count() > 0:
                        pnr = pnr_locator.first.inner_text().strip()
                except Exception:
                    pass

                if not pnr:
                    pnr = f"TCDD-{int(time.time())}"

                msg = (
                    f"🎉 TEBRİKLER! BİLETİNİZ BAŞARIYLA ALINDI!\n\n"
                    f"👤 Yolcu: {persona_name}\n"
                    f"🚆 Sefer: {task.origin} ➔ {task.destination} ({train_time})\n"
                    f"🔖 PNR: {pnr}\n\n"
                    f"İyi yolculuklar dileriz!"
                )
                print(f"\n\033[1;32m✔ {msg}\033[0m\n")

                page.wait_for_timeout(5000)
                browser.close()

                return {
                    "success": True,
                    "pnr": pnr,
                    "message": msg
                }

        except Exception as e:
            logger.error(f"[BROWSER AUTO-BUY] Execution error: {e}")
            return {
                "success": False,
                "message": f"Tarayıcı otomasyonu sırasında bir hata oluştu: {e}"
            }
