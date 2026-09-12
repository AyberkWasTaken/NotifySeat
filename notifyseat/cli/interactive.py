"""Interactive Terminal Wizard for NotifySeat."""
import os
import sys
import calendar
import time
import getpass
import threading
import itertools
from datetime import datetime, timedelta, date
from typing import Optional, List, Any, Dict

try:
    import readline
except ImportError:
    try:
        import pyreadline3 as readline
    except ImportError:
        readline = None

try:
    from rich.console import Console
    console = Console()
    HAS_RICH = True
except ImportError:
    console = None
    HAS_RICH = False

from notifyseat.core.models import TrackingTask, TransportType, TaskStatus
from notifyseat.core.config import ConfigManager
from notifyseat.providers.registry import registry
from notifyseat.providers.tcdd import TCDD_STATIONS, normalize_tr
from notifyseat.providers.tcdd_auth import TCDDAuthManager
from notifyseat.core.security import mask_card_number, encrypt_local_data


def run_with_spinner(message: str, func, *args, **kwargs):
    """Executes a function in the background while displaying a smooth 'Please wait...' animation."""
    if HAS_RICH and console:
        with console.status(f"[bold cyan]{message}[/bold cyan]", spinner="dots"):
            return func(*args, **kwargs)
    else:
        done = False
        result = [None]
        exc = [None]

        def worker():
            try:
                result[0] = func(*args, **kwargs)
            except Exception as e:
                exc[0] = e
            finally:
                nonlocal done
                done = True

        t = threading.Thread(target=worker, daemon=True)
        t.start()

        chars = itertools.cycle(["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"])
        while not done:
            sys.stdout.write(f"\r\033[1;36m{next(chars)} {message}\033[0m")
            sys.stdout.flush()
            time.sleep(0.08)
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()

        if exc[0]:
            raise exc[0]
        return result[0]


class StationTabCompleter:
    """Provides smart prefix-prioritized TAB autocompletion for train stations."""
    def __init__(self, candidates: List[Any]):
        self.station_names = []
        for c in candidates:
            if isinstance(c, dict):
                name = c.get("name", "")
                if name:
                    self.station_names.append(name)
            elif isinstance(c, str):
                self.station_names.append(c)
        self.matches = []

    def complete(self, text: str, state: int):
        if state == 0:
            if text:
                q_norm = normalize_tr(text)
                starts_with = []
                word_starts = []
                contains = []
                for name in self.station_names:
                    n_norm = normalize_tr(name)
                    if n_norm.startswith(q_norm):
                        starts_with.append(name)
                    elif any(normalize_tr(w).startswith(q_norm) for w in name.replace("(", " ").replace(")", " ").split()):
                        word_starts.append(name)
                    elif q_norm in n_norm:
                        contains.append(name)
                
                # Combine distinct matches in ranked order
                seen = set()
                self.matches = []
                for item in starts_with + word_starts + contains:
                    if item not in seen:
                        seen.add(item)
                        self.matches.append(item)
            else:
                self.matches = self.station_names[:]
        try:
            return self.matches[state]
        except IndexError:
            return None


def prompt_choice(prompt: str, choices: List[str], default_idx: int = 0) -> int:
    print(f"\n\033[1;36m? {prompt}\033[0m")
    for i, choice in enumerate(choices):
        prefix = "➔" if i == default_idx else " "
        print(f"  {prefix} \033[1;33m[{i+1}]\033[0m {choice}")
    
    while True:
        try:
            val = input("\nSeçiminiz: ").strip()
            if not val:
                return default_idx
            idx = int(val) - 1
            if 0 <= idx < len(choices):
                return idx
        except EOFError:
            return default_idx
        except KeyboardInterrupt:
            raise KeyboardInterrupt
        print("Geçersiz seçim, lütfen tekrar deneyin.")


def prompt_text(prompt: str, default: str = "") -> str:
    C_CYAN = "\001\033[1;36m\002"
    C_RESET = "\001\033[0m\002"
    try:
        val = input(f"{C_CYAN}? {prompt}:{C_RESET} ").strip()
        return val if val else default
    except EOFError:
        return default
    except KeyboardInterrupt:
        raise KeyboardInterrupt


def prompt_station(prompt: str) -> str:
    C_CYAN = "\001\033[1;36m\002"
    C_RESET = "\001\033[0m\002"
    if readline is not None:
        try:
            completer = StationTabCompleter(TCDD_STATIONS)
            readline.set_completer(completer.complete)
            readline.set_completer_delims("")
            readline.parse_and_bind("set completion-ignore-case on")
            readline.parse_and_bind("set show-all-if-ambiguous on")
            readline.parse_and_bind("tab: complete")
        except Exception:
            pass
    while True:
        try:
            val = input(f"{C_CYAN}? {prompt}:{C_RESET} ").strip()
            if val:
                return val
        except EOFError:
            return ""
        except KeyboardInterrupt:
            raise KeyboardInterrupt


def _read_key_cross_platform() -> str:
    """Reads a single keypress or arrow key cross-platform across Windows, Linux, and macOS."""
    if os.name == 'nt':  # Windows
        import msvcrt
        ch = msvcrt.getch()
        if ch in (b'\x00', b'\xe0'):
            ch2 = msvcrt.getch()
            if ch2 == b'H':  # Up
                return 'UP'
            elif ch2 == b'P':  # Down
                return 'DOWN'
            elif ch2 == b'K':  # Left
                return 'LEFT'
            elif ch2 == b'M':  # Right
                return 'RIGHT'
        elif ch in (b'\r', b'\n'):
            return 'ENTER'
        elif ch == b' ':
            return 'SPACE'
        elif ch in (b'a', b'A'):
            return 'ALL'
        elif ch in (b'k', b'K'):
            return 'UP'
        elif ch in (b'j', b'J'):
            return 'DOWN'
        elif ch == b'\x03':  # Ctrl+C
            raise KeyboardInterrupt
        return ch.decode(errors='ignore')
    else:  # Unix (Linux / macOS)
        char = sys.stdin.read(1)
        if char == '\x1b':
            seq = sys.stdin.read(2)
            if seq == '[A':
                return 'UP'
            elif seq == '[B':
                return 'DOWN'
            elif seq == '[C':
                return 'RIGHT'
            elif seq == '[D':
                return 'LEFT'
        elif char in ('\r', '\n'):
            return 'ENTER'
        elif char == ' ':
            return 'SPACE'
        elif char in ('a', 'A'):
            return 'ALL'
        elif char in ('k', 'K'):
            return 'UP'
        elif char in ('j', 'J'):
            return 'DOWN'
        elif char == '\x03':
            raise KeyboardInterrupt
        return char


def prompt_multi_checkbox(title: str, options: List[str], initial_selected: Optional[List[bool]] = None) -> List[int]:
    """
    Renders a flicker-free, scrollable terminal multi-select menu with checkbox toggles.
    Cross-platform support for Windows, Linux, and macOS.
    Controls: Up/Down arrows (or j/k) to navigate, Space to toggle, 'a' for all/none, Enter to submit.
    """
    if not sys.stdin.isatty() or len(options) == 0:
        return list(range(len(options)))

    selected = list(initial_selected) if initial_selected else [True] * len(options)
    cursor = 0
    num_opts = len(options)

    # Window size: show up to 8 items at a time to strictly prevent terminal scrolling/duplication
    window_size = min(8, num_opts)
    total_render_lines = window_size + 2  # hint line + items + scroll status line

    # Hide cursor
    sys.stdout.write("\033[?25l")
    sys.stdout.flush()

    def render(first_render=False):
        if not first_render:
            sys.stdout.write(f"\033[{total_render_lines}A")

        # Determine visible window based on cursor position
        if cursor < window_size // 2:
            start_idx = 0
        elif cursor >= num_opts - window_size // 2:
            start_idx = max(0, num_opts - window_size)
        else:
            start_idx = cursor - window_size // 2
        end_idx = min(start_idx + window_size, num_opts)

        # Header status line
        selected_count = sum(selected)
        sys.stdout.write(f"\r\033[K\033[1;30m  (↑/↓: navigate, Space: toggle, 'a': all, Enter: confirm | {selected_count}/{num_opts} selected)\033[0m\n")

        for idx in range(start_idx, end_idx):
            is_active = (idx == cursor)
            is_checked = selected[idx]

            ptr = "\033[1;36m❯\033[0m " if is_active else "  "
            chk = "\033[1;32m[✔]\033[0m" if is_checked else "\033[1;30m[ ]\033[0m"
            text = options[idx]

            sys.stdout.write(f"\r\033[K{ptr}{chk} {text}\n")

        # Scroll indicator line
        more_up = "▲ " if start_idx > 0 else "  "
        more_down = "▼ " if end_idx < num_opts else "  "
        sys.stdout.write(f"\r\033[K\033[1;30m  {more_up}Showing {start_idx + 1}-{end_idx} of {num_opts} trains {more_down}\033[0m\n")
        sys.stdout.flush()

    print(f"\n\033[1;36m{title}\033[0m")
    render(first_render=True)

    if os.name == 'nt':
        os.system('')  # Enable ANSI in Windows terminal
        fd = None
        old_settings = None
    else:
        import tty
        import termios
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        tty.setraw(fd)

    try:
        while True:
            key = _read_key_cross_platform()
            if key == 'UP':
                cursor = (cursor - 1) % num_opts
                render()
            elif key == 'DOWN':
                cursor = (cursor + 1) % num_opts
                render()
            elif key == 'SPACE':
                selected[cursor] = not selected[cursor]
                render()
            elif key == 'ALL':
                all_checked = all(selected)
                selected = [not all_checked] * num_opts
                render()
            elif key == 'ENTER':
                break
    finally:
        if old_settings is not None and fd is not None:
            import termios
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        # Restore cursor
        sys.stdout.write("\033[?25h\n")
        sys.stdout.flush()

    return [i for i, s in enumerate(selected) if s]


def prompt_calendar_date(title: str = "Select Travel Date", default_date: Optional[date] = None) -> str:
    """
    Renders an interactive terminal visual calendar picker with arrow key navigation.
    Controls:
      ← / → : previous / next day
      ↑ / ↓ : previous / next week (+- 7 days)
      [ / ] or < / > : previous / next month
      Enter : confirm selected date
      t / T : jump to tomorrow
    """
    today = datetime.now().date()
    max_date = today + timedelta(days=120)

    if default_date:
        curr_date = default_date if isinstance(default_date, date) else default_date.date()
    else:
        curr_date = today + timedelta(days=1)

    if not sys.stdin.isatty():
        return curr_date.strftime("%d-%m-%Y")

    TURKISH_MONTHS = ["", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
    TURKISH_DAY_NAMES = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

    def _add_month(d: date, delta: int) -> date:
        year = d.year
        month = d.month + delta
        while month > 12:
            month -= 12
            year += 1
        while month < 1:
            month += 12
            year -= 1
        max_days = calendar.monthrange(year, month)[1]
        day = min(d.day, max_days)
        new_d = date(year, month, day)
        if new_d < today:
            return today
        if new_d > max_date:
            return max_date
        return new_d

    # Total fixed lines rendered: 10
    total_render_lines = 10

    sys.stdout.write("\033[?25l")
    sys.stdout.flush()

    def render(first_render=False):
        if not first_render:
            sys.stdout.write(f"\033[{total_render_lines}A")

        weeks = calendar.monthcalendar(curr_date.year, curr_date.month)
        while len(weeks) < 6:
            weeks.append([0] * 7)

        lines = []
        lines.append("\033[1;30m  (←/→: Day, ↑/↓: Week, [/]: Month, Enter: Confirm)\033[0m")
        m_str = f"{TURKISH_MONTHS[curr_date.month]} {curr_date.year}"
        lines.append(f"        \033[1;36m◀   {m_str:^14}   ▶\033[0m")
        lines.append("  \033[1;34m Pzt   Sal   Çar   Per   Cum   Cmt   Paz\033[0m")

        for w in weeks:
            w_strs = []
            for day_num in w:
                if day_num == 0:
                    w_strs.append("    ")
                else:
                    d = date(curr_date.year, curr_date.month, day_num)
                    if d == curr_date:
                        w_strs.append(f"\033[1;30;46m {day_num:02d} \033[0m")
                    elif d < today:
                        w_strs.append(f"\033[1;30m {day_num:02d} \033[0m")
                    elif d == today:
                        w_strs.append(f"\033[1;33m {day_num:02d} \033[0m")
                    else:
                        w_strs.append(f"\033[1;37m {day_num:02d} \033[0m")
            lines.append("  " + "  ".join(w_strs))

        day_name = TURKISH_DAY_NAMES[curr_date.weekday()]
        diff = (curr_date - today).days
        diff_str = "Bugün" if diff == 0 else ("Yarın" if diff == 1 else f"{diff} gün sonra")
        formatted_d = curr_date.strftime("%d-%m-%Y")
        lines.append(f"  ❯ \033[1;32mSeçilen Tarih:\033[0m \033[1;37m{formatted_d}\033[0m \033[1;30m({day_name} - {diff_str})\033[0m")

        output = "\n".join(["\r\033[K" + line for line in lines]) + "\n"
        sys.stdout.write(output)
        sys.stdout.flush()

    print(f"\n\033[1;36m📅 {title}:\033[0m")
    render(first_render=True)

    if os.name == 'nt':
        os.system('')
        fd = None
        old_settings = None
    else:
        import tty
        import termios
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        tty.setraw(fd)

    try:
        while True:
            key = _read_key_cross_platform()
            if key == 'LEFT':
                new_d = curr_date - timedelta(days=1)
                if new_d >= today:
                    curr_date = new_d
                    render()
            elif key == 'RIGHT':
                new_d = curr_date + timedelta(days=1)
                if new_d <= max_date:
                    curr_date = new_d
                    render()
            elif key == 'UP':
                new_d = curr_date - timedelta(days=7)
                if new_d >= today:
                    curr_date = new_d
                    render()
            elif key == 'DOWN':
                new_d = curr_date + timedelta(days=7)
                if new_d <= max_date:
                    curr_date = new_d
                    render()
            elif key in ('[', '<', 'p', 'P'):
                curr_date = _add_month(curr_date, -1)
                render()
            elif key in (']', '>', 'n', 'N'):
                curr_date = _add_month(curr_date, 1)
                render()
            elif key in ('t', 'T'):
                curr_date = today + timedelta(days=1)
                render()
            elif key == 'ENTER':
                break
    finally:
        if old_settings is not None and fd is not None:
            import termios
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()

    formatted_result = curr_date.strftime("%d-%m-%Y")
    day_name = TURKISH_DAY_NAMES[curr_date.weekday()]
    print(f"\r\033[K✔ Selected Travel Date: \033[1;32m{formatted_result}\033[0m \033[1;30m({day_name})\033[0m")
    return formatted_result


def print_wizard_header():
    print("\n" + "=" * 55)
    print("       🚀 \033[1;32mNOTIFYSEAT - NEW TCDD TRAIN TRACKER\033[0m")
    print("=" * 55)


def interactive_create_task() -> Optional[TrackingTask]:
    """Guides the user through an interactive setup wizard to configure a route tracker."""
    print_wizard_header()

    print("\n\033[1;36m📌 Major Stations & YHT Corridors:\033[0m")
    print("  • \033[1;37mİstanbul\033[0m (Söğütlüçeşme, Halkalı, Pendik, Bostancı, Bakırköy)")
    print("  • \033[1;37mAnkara\033[0m (Ankara Gar, Eryaman YHT, Polatlı YHT)")
    print("  • \033[1;37mEskişehir, Konya, Karaman, Sivas, Yozgat, Kırıkkale\033[0m")
    print("  • \033[1;37mKocaeli / Sakarya / Bilecik\033[0m (İzmit YHT, Gebze, Arifiye, Bilecik YHT, Bozüyük YHT)")
    print("  • \033[1;37mİzmir (Basmane), Kütahya\033[0m\n")

    provider = registry.get(TransportType.TCDD)

    raw_origin = prompt_station("Enter Departure Station")
    raw_dest = prompt_station("Enter Arrival Station")

    # Intelligent fuzzy matching (e.g. 'ankaragar' -> 'Ankara Gar', 'sogutlucesme' -> 'İstanbul(Söğütlüçeşme)', 'basmane' -> 'İzmir (Basmane)')
    res_orig = provider.get_station_by_name(raw_origin)
    res_dest = provider.get_station_by_name(raw_dest)
    origin = res_orig["name"] if res_orig else raw_origin
    destination = res_dest["name"] if res_dest else raw_dest

    print(f"\n✔ Selected Route: \033[1;32m{origin} ➔ {destination}\033[0m")

    # Interactive Visual Calendar Date Picker
    date_str = prompt_calendar_date("Select Travel Date")

    # Live Train Fetching & Interactive Checkbox Selection
    print(f"\n🔍 Querying scheduled train services for {date_str} from TCDD...")
    scheduled_trains = provider.get_scheduled_trains(origin, destination, date_str)

    time_filter = None
    if scheduled_trains:
        option_labels = []
        for train in scheduled_trains:
            dep = train.departure_time or "??"
            arr = train.arrival_time or ""
            route_times = f"{dep} ➔ {arr}" if arr else dep
            train_num = train.service_id or train.service_name.split()[0]
            train_label = f"YHT {train_num}" if "yht" not in train_num.lower() and train_num.isdigit() else train_num

            if train.total_available_seats > 0:
                short_classes = []
                for cls_k, cnt in train.class_breakdown.items():
                    if cnt > 0:
                        c_lower = cls_k.lower()
                        if "business" in c_lower:
                            abbr = "Bus"
                        elif "ekonom" in c_lower or "pulman" in c_lower:
                            abbr = "Eko"
                        elif "yatak" in c_lower:
                            abbr = "Yatak"
                        elif "kuşet" in c_lower or "kuset" in c_lower:
                            abbr = "Kuşet"
                        else:
                            abbr = cls_k[:4]
                        short_classes.append(f"{cnt} {abbr}")
                bd_summary = f"({', '.join(short_classes)})" if short_classes else ""
                seat_str = f"\033[1;32m🟢 {train.total_available_seats} Seats {bd_summary}\033[0m"
            else:
                seat_str = "\033[1;31m🔴 Sold Out\033[0m"

            price_str = f" - {train.price:.0f} {train.currency}" if train.price else ""
            option_labels.append(f"\033[1m{route_times:<14}\033[0m | {train_label:<10} | {seat_str}{price_str}")

        title = f"🚆 Select Trains to Track on {date_str} ({origin} ➔ {destination}):"
        chosen_indices = prompt_multi_checkbox(title, option_labels)

        if not chosen_indices or len(chosen_indices) == len(scheduled_trains):
            time_filter = None
            selected_summary = "All Scheduled Trains"
            initial_seats = sum(t.total_available_seats for t in scheduled_trains)
        else:
            chosen_trains = [scheduled_trains[i] for i in chosen_indices]
            time_filter = ", ".join([t.departure_time for t in chosen_trains if t.departure_time])
            selected_summary = f"{len(chosen_trains)} Train(s) ({time_filter})"
            initial_seats = sum(t.total_available_seats for t in chosen_trains)
    else:
        initial_seats = 0
        print("\n\033[1;33m⚠️ Could not retrieve live timetable. Fallback to manual window:\033[0m")
        time_choices = [
            "Any Time (Check all journeys of the day)",
            "Morning (05:00 - 12:00)",
            "Afternoon (12:00 - 18:00)",
            "Evening (18:00 - 24:00)",
            "Specific Time"
        ]
        tm_idx = prompt_choice("Preferred Departure Time Window:", time_choices, default_idx=0)
        if tm_idx == 1:
            time_filter = "morning"
        elif tm_idx == 2:
            time_filter = "afternoon"
        elif tm_idx == 3:
            time_filter = "evening"
        elif tm_idx == 4:
            time_filter = prompt_text("Enter departure hour (HH:MM)")
        selected_summary = time_filter.title() if time_filter else "All Day"

    # Auto-Buy vs Notification Choice
    action_choices = [
        "⚡ Otomatik Satın Al / Kilitle (Koltuk açıldığı an doğrudan adıma bilet al/rezerve et)",
        "🔔 Yalnızca Bildirim Gönder (Masaüstü sesi, WhatsApp veya E-posta ile haber ver)"
    ]
    act_idx = prompt_choice("Koltuk Açıldığında Yapılacak İşlem:", action_choices, default_idx=0)
    auto_buy = (act_idx == 0)
    selected_persona = None

    if auto_buy:
        auth_mgr = TCDDAuthManager(ConfigManager())
        cfg = auth_mgr.config_mgr.get()
        if not cfg.tcdd_user.logged_in:
            print("\n\033[1;33mℹ️ Otomatik bilet alabilmek için TCDD hesabınıza giriş yapılması gerekmektedir.\033[0m")
            login_ok = interactive_tcdd_login(auth_mgr.config_mgr)
            if not login_ok:
                print("\n⚠️ Giriş yapılmadığı için takip standart bildirim modunda kaydedilecektir.")
                auto_buy = False
            else:
                cfg = auth_mgr.config_mgr.get()

        if auto_buy:
            personas = auth_mgr.get_personas()
            if not personas:
                print("\n\033[1;33mℹ️ Kayıtlı yolcu profili (Persona) bulunamadı. Lütfen bir profil tanımlayın:\033[0m")
                selected_persona = interactive_add_persona_wizard(auth_mgr)
            else:
                p_choices = [p["label"] for p in personas] + ["➕ Yeni Yolcu Profili Tanımla..."]
                p_idx = prompt_choice("Bilet Hangi Yolcu Adına Satın Alınsın? (Persona Seçimi):", p_choices, default_idx=0)
                if p_idx == len(personas):
                    selected_persona = interactive_add_persona_wizard(auth_mgr)
                else:
                    selected_persona = personas[p_idx]

            persona_display = selected_persona.get("full_name") if selected_persona else "Seçildi"
            print(f"\n✔ Seçilen Yolcu: \033[1;32m{persona_display}\033[0m")

            # Check card setup
            cfg = auth_mgr.config_mgr.get()
            if not cfg.payment.has_card:
                print("\n\033[1;33m💳 Otomatik satın alma için kayıtlı ödeme kartı bulunamadı.\033[0m")
                wants_card = prompt_text("Kredi kartı bilgisi tanımlamak ister misiniz? (E/h)", default="e").lower().startswith("e")
                if wants_card:
                    interactive_credit_card_setup(auth_mgr.config_mgr)

    mode_label = f"\033[1;32m⚡ OTOMATİK SATIN AL (Yolcu: {selected_persona.get('full_name') if selected_persona else 'Kayıtlı Profil'})\033[0m" if auto_buy else "\033[1;36m🔔 Yalnızca Bildirim\033[0m"

    task = TrackingTask(
        transport_type=TransportType.TCDD,
        origin=origin,
        destination=destination,
        origin_id=int(res_orig["id"]) if res_orig and str(res_orig.get("id", "")).isdigit() else None,
        destination_id=int(res_dest["id"]) if res_dest and str(res_dest.get("id", "")).isdigit() else None,
        date=date_str,
        time_filter=time_filter,
        check_interval_seconds=90,
        notification_channels=["desktop"],
        status=TaskStatus.ACTIVE,
        last_found_seats=initial_seats,
        last_checked_at=datetime.now().isoformat(),
        auto_stop_on_found=auto_buy,
        auto_buy=auto_buy,
        passenger_persona=selected_persona
    )

    print("\n\033[1;32m✔ Route tracker configured successfully!\033[0m")
    print(f"  • Route: {task.origin} ➔ {task.destination}")
    print(f"  • Date: {task.display_date}")
    print(f"  • Window / Trains: {selected_summary}")
    print(f"  • Mod: {mode_label}")
    print(f"  • Radar: Checks every ~1.5 minutes with anti-ban protection\n")
    return task


def open_url_quietly(url: str):
    """Opens a URL in default browser without letting subprocess stderr leak into the terminal."""
    import subprocess
    import shutil
    import sys
    try:
        if sys.platform.startswith("linux") and shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
        elif sys.platform == "darwin":
            subprocess.Popen(
                ["open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
        else:
            import webbrowser
            webbrowser.open(url)
    except Exception:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass


def interactive_config(config_mgr):
    """Interactive wizard to configure Email and WhatsApp notifications with auto-browser opening."""
    from notifyseat.notifiers.whatsapp import normalize_phone_number
    cfg = config_mgr.get()

    print("\n\033[1;36m==================================================\033[0m")
    print("\033[1;36m        🔔 NotifySeat Notification Setup          \033[0m")
    print("\033[1;36m==================================================\033[0m")
    print("Receive instant seat cancellation alerts on your phone or inbox.\n")

    wa_status = f"🟢 ENABLED ({cfg.whatsapp.phone_number})" if cfg.whatsapp.enabled and cfg.whatsapp.phone_number else "⚪ DISABLED"
    em_status = f"🟢 ENABLED ({cfg.email.recipient_email})" if cfg.email.enabled and cfg.email.recipient_email else "⚪ DISABLED"

    options = [
        f"📱 Configure WhatsApp (Direct WhatsApp alerts to your phone) [{wa_status}]",
        f"📧 Configure Email (Gmail / Outlook / Custom SMTP) [{em_status}]",
        "⚡ Test All Configured Notification Channels",
        "🚪 Exit Setup"
    ]

    choice = prompt_choice("Select an option:", options, default_idx=0)

    if choice == 0:
        # WhatsApp Setup
        print("\n\033[1;32m--- 📱 WhatsApp Direct Alert Setup (CallMeBot) ---\033[0m\n")
        print("To allow NotifySeat to send WhatsApp alerts to your phone, CallMeBot needs 1 verification message:")
        print("  • Message to send: \033[1;33mI allow callmebot to send me messages\033[0m")
        print("  • Bot Phone Number: \033[1;36m+34 623 78 95 80\033[0m\n")

        wa_choices = [
            "🌐 Open WhatsApp Web / Desktop app automatically on this computer",
            "📲 I will send the message manually from my mobile phone WhatsApp"
        ]
        w_mode = prompt_choice("How would you like to authorize WhatsApp?", wa_choices, default_idx=0)

        if w_mode == 0:
            open_url_quietly("https://wa.me/34623789580?text=I+allow+callmebot+to+send+me+messages")
            print("\n🌐 Opened WhatsApp link with pre-filled message.")
        else:
            print("\n📲 Please open WhatsApp on your phone:")
            print("  1. Message \033[1;36m+34 623 78 95 80\033[0m")
            print("  2. Send: \033[1;33mI allow callmebot to send me messages\033[0m")
            print("  3. CallMeBot will reply with your API Key (e.g. 123456).\n")

        phone_raw = prompt_text("Enter your WhatsApp Phone Number (e.g. 05051234567 or +905051234567):", default=cfg.whatsapp.phone_number or "")
        phone = normalize_phone_number(phone_raw)
        apikey = prompt_text("Enter the API Key sent to you by CallMeBot (e.g. 1234567):", default=cfg.whatsapp.apikey)

        if phone and apikey:
            cfg.whatsapp.phone_number = phone
            cfg.whatsapp.apikey = apikey.strip()
            cfg.whatsapp.enabled = True
            config_mgr.save(cfg)
            print(f"\n\033[1;32m✔ WhatsApp configuration saved for {phone}!\033[0m")

            test_now = prompt_text("Send an instant test WhatsApp alert to your phone? (Y/n):", default="y").lower().startswith("y")
            if test_now:
                from notifyseat.notifiers.whatsapp import WhatsAppNotifier
                wn = WhatsAppNotifier(cfg.whatsapp)
                print("⏳ Sending test WhatsApp alert...")
                if wn.test():
                    print(f"\033[1;32m✔ Test WhatsApp message SENT successfully to {phone}!\033[0m\n")
                else:
                    print("\033[1;31m✖ WhatsApp delivery failed. Please verify your phone number and API key.\033[0m\n")

    elif choice == 1:
        # Email Setup
        print("\n\033[1;32m--- 📧 Email (SMTP) Alert Setup ---\033[0m")
        providers = ["Gmail (smtp.gmail.com)", "Outlook / Hotmail (smtp.office365.com)", "Custom SMTP Server"]
        p_idx = prompt_choice("Choose Email Provider:", providers, default_idx=0)

        if p_idx == 0:
            # Gmail
            print("\n👉 For Gmail, Google requires a 16-character 'App Password'.")
            print("We will open your Google Account App Passwords page in your browser.")
            open_g = prompt_text("Open Google App Passwords page now? (Y/n):", default="y").lower().startswith("y")
            if open_g:
                open_url_quietly("https://myaccount.google.com/apppasswords")
                print("🌐 Opened Google App Passwords in your browser.")

            email_addr = prompt_text("Enter your Gmail address (e.g. user@gmail.com):", default=cfg.email.username or "")
            app_pass = prompt_text("Enter your 16-character Google App Password:", default=cfg.email.password or "")
            recipient = prompt_text("Enter recipient email (where alerts will arrive):", default=email_addr)

            if email_addr and app_pass:
                cfg.email.smtp_host = "smtp.gmail.com"
                cfg.email.smtp_port = 587
                cfg.email.use_tls = True
                cfg.email.username = email_addr.strip()
                cfg.email.password = app_pass.strip().replace(" ", "")
                cfg.email.sender_email = email_addr.strip()
                cfg.email.recipient_email = recipient.strip()
                cfg.email.enabled = True
                config_mgr.save(cfg)
                print("\n\033[1;32m✔ Gmail configuration saved!\033[0m")

                test_e = prompt_text("Send an instant test email right now? (Y/n):", default="y").lower().startswith("y")
                if test_e:
                    from notifyseat.notifiers.email import EmailNotifier
                    en = EmailNotifier(cfg.email)
                    print("⏳ Sending test email...")
                    if en.test():
                        print(f"\033[1;32m✔ Test email SENT successfully to {recipient}!\033[0m\n")
                    else:
                        print("\033[1;31m✖ Email delivery failed. Please check your address and App Password.\033[0m\n")

        elif p_idx == 1:
            # Outlook
            email_addr = prompt_text("Enter your Outlook / Hotmail address:", default=cfg.email.username or "")
            pass_val = prompt_text("Enter your Outlook password / app password:", default=cfg.email.password or "")
            recipient = prompt_text("Enter recipient email:", default=email_addr)

            if email_addr and pass_val:
                cfg.email.smtp_host = "smtp.office365.com"
                cfg.email.smtp_port = 587
                cfg.email.use_tls = True
                cfg.email.username = email_addr.strip()
                cfg.email.password = pass_val.strip()
                cfg.email.sender_email = email_addr.strip()
                cfg.email.recipient_email = recipient.strip()
                cfg.email.enabled = True
                config_mgr.save(cfg)
                print("\n\033[1;32m✔ Outlook configuration saved!\033[0m")

        elif p_idx == 2:
            # Custom SMTP
            host = prompt_text("SMTP Host (e.g. mail.domain.com):", default=cfg.email.smtp_host)
            port = int(prompt_text("SMTP Port (e.g. 587 or 465):", default=str(cfg.email.smtp_port)))
            user = prompt_text("Username / Email:", default=cfg.email.username)
            password = prompt_text("Password:", default=cfg.email.password)
            recip = prompt_text("Recipient Email:", default=cfg.email.recipient_email or user)

            cfg.email.smtp_host = host
            cfg.email.smtp_port = port
            cfg.email.username = user
            cfg.email.password = password
            cfg.email.sender_email = user
            cfg.email.recipient_email = recip
            cfg.email.enabled = True
            config_mgr.save(cfg)
            print("\n\033[1;32m✔ Custom SMTP configuration saved!\033[0m")

    elif choice == 2:
        from notifyseat.notifiers.manager import NotificationManager
        mgr = NotificationManager(cfg)
        print("\n⏳ Testing all active notification channels...")
        res = mgr.test_all()
        for ch, ok in res.items():
            if ok:
                print(f"  \033[1;32m✔ [{ch.upper()}] Notification SUCCESSFUL!\033[0m")
            else:
                print(f"  \033[1;31m✖ [{ch.upper()}] Notification FAILED.\033[0m")
        print()


def interactive_tcdd_login(config_mgr: Optional[ConfigManager] = None) -> bool:
    """Guides user through TCDD credentials login with background auth spinner."""
    config_mgr = config_mgr or ConfigManager()
    auth_mgr = TCDDAuthManager(config_mgr)

    print("\n" + "=" * 55)
    print("       🔐 \033[1;32mNOTIFYSEAT - TCDD HESAP GİRİŞİ\033[0m")
    print("=" * 55)
    print("TCDD biletleme hesabınıza bağlanarak otomatik bilet alımını aktifleştirin.")
    print("\033[1;33mNot: TCDD giriş sistemi T.C. Kimlik No değil, kayıtlı e-posta adresinizi kullanmaktadır.\033[0m\n")

    while True:
        username = prompt_text("TCDD Kayıtlı E-posta Adresi")
        if not username:
            print("✖ E-posta adresi girilmedi, işlem iptal edildi.")
            return False
        if "@" not in username:
            print("\n\033[1;31m✖ TCDD sistemi yalnızca e-posta adresiyle girişi destekler. Lütfen e-posta adresinizi giriniz.\033[0m\n")
            continue
        break

    try:
        password = getpass.getpass("\033[1;36m? TCDD Şifresi:\033[0m ")
    except Exception:
        password = prompt_text("TCDD Şifresi")

    if not password:
        print("✖ Şifre girilmedi, işlem iptal edildi.")
        return False

    print()
    # Call auth token in background with please wait animation
    success, msg, data = run_with_spinner(
        "TCDD sunucularına bağlanılıyor ve yolcu profilleri eşitleniyor... Lütfen bekleyin...",
        auth_mgr.login,
        username,
        password
    )

    if success:
        print(f"\n\033[1;32m✔ {msg}\033[0m")
        cfg = config_mgr.get()
        if cfg.tcdd_user.first_name or cfg.tcdd_user.tckn:
            print(f"  • Hesap Sahibi: {cfg.tcdd_user.first_name} {cfg.tcdd_user.last_name}")
            if cfg.tcdd_user.tckn:
                tckn_str = cfg.tcdd_user.tckn
                tckn_masked = f"{tckn_str[:3]}...{tckn_str[-2:]}" if len(tckn_str) >= 5 else tckn_str
                print(f"  • T.C. Kimlik No: {tckn_masked}")
        print(f"  • Kayıtlı Yolcular: {len(cfg.tcdd_user.saved_personas)} yolcu profili TCDD sunucusundan yüklendi.")
        print("  • Oturum: Güvenli token kaydedildi ve arka planda otomatik yenilenecek.\n")
        return True
    else:
        print(f"\n\033[1;31m✖ Giriş başarısız: {msg}\033[0m\n")
        return False


def interactive_add_persona_wizard(auth_mgr: TCDDAuthManager) -> Dict[str, Any]:
    """Wizard to input and save a passenger persona."""
    print("\n\033[1;36m--- 👤 Yeni Yolcu Profili (Persona) Ekle ---\033[0m")
    first_name = prompt_text("Yolcunun Adı")
    last_name = prompt_text("Yolcunun Soyadı")
    tckn = prompt_text("T.C. Kimlik No")
    gender_choices = ["Erkek", "Kadın"]
    g_idx = prompt_choice("Cinsiyet:", gender_choices, default_idx=0)
    gender = "E" if g_idx == 0 else "K"
    birth_date = prompt_text("Doğum Tarihi (GG/AA/YYYY)")
    phone = prompt_text("İletişim Telefonu (05xx)")
    email = prompt_text("E-posta Adresi")

    persona = auth_mgr.add_persona(
        first_name=first_name,
        last_name=last_name,
        tckn=tckn,
        gender=gender,
        birth_date=birth_date,
        phone=phone,
        email=email
    )
    cfg = auth_mgr.config_mgr.get()
    sync_note = " ve TCDD sunucusuna eşitlendi" if cfg.tcdd_user.logged_in else ""
    print(f"\n\033[1;32m✔ Yolcu profili kaydedildi{sync_note}: {persona['label']}\033[0m\n")
    return persona


def interactive_manage_personas(config_mgr: Optional[ConfigManager] = None):
    """Interactive manager to list, add, sync, or delete personas."""
    config_mgr = config_mgr or ConfigManager()
    auth_mgr = TCDDAuthManager(config_mgr)

    while True:
        personas = auth_mgr.get_personas()
        print("\n" + "=" * 55)
        print("       👥 \033[1;32mNOTIFYSEAT - KAYITLI YOLCULAR (PERSONAS)\033[0m")
        print("=" * 55)
        if not personas:
            print("Henüz kayıtlı bir yolcu profili bulunmuyor.\n")
        else:
            print("Kayıtlı Yolcu Profilleri:")
            for i, p in enumerate(personas, 1):
                star = " ★ (Hesap Sahibi)" if p.get("is_self") else ""
                tckn_str = p.get('tckn', '')
                tckn_masked = f"{tckn_str[:3]}...{tckn_str[-2:]}" if len(tckn_str) >= 5 else tckn_str
                print(f"  \033[1;33m[{i}]\033[0m {p.get('full_name')} (TC: {tckn_masked}){star}")
            print()

        options = [
            "➕ Yeni Yolcu Profili (Persona) Ekle",
            "🔄 TCDD Hesabındaki Yolcuları Yenile (Sunucudan Eşitle)",
            "🗑️ Yolcu Profili Sil",
            "🚪 Çıkış"
        ]
        ch = prompt_choice("İşlem seçin:", options, default_idx=0)

        if ch == 0:
            interactive_add_persona_wizard(auth_mgr)
        elif ch == 1:
            ok, cnt, msg = auth_mgr.sync_personas_from_tcdd()
            if ok:
                print(f"\n\033[1;32m✔ {msg}\033[0m\n")
            else:
                print(f"\n\033[1;31m✖ Eşitleme başarısız: {msg}\033[0m\n")
        elif ch == 2:
            if not personas:
                print("Silinebilecek kayıtlı yolcu yok.")
                continue
            del_choices = [p["label"] for p in personas] + ["İptal"]
            d_idx = prompt_choice("Silinecek yolcuyu seçin:", del_choices, default_idx=len(personas))
            if d_idx < len(personas):
                target = personas[d_idx]
                if auth_mgr.delete_persona(target.get("id")):
                    print(f"\n✔ {target.get('full_name')} silindi.\n")
        else:
            break


def interactive_credit_card_setup(config_mgr: Optional[ConfigManager] = None):
    """Interactive wizard to configure payment card for auto-purchase."""
    config_mgr = config_mgr or ConfigManager()
    cfg = config_mgr.get()

    print("\n" + "=" * 55)
    print("       💳 \033[1;32mNOTIFYSEAT - ÖDEME & KREDİ KARTI TANIMI\033[0m")
    print("=" * 55)
    print(
        "\033[1;33mℹ️ GÜVENLİK & YASAL BİLGİLENDİRME (PCI-DSS):\033[0m\n"
        "  • Kredi kartı numaranız bu bilgisayarda yalnızca yerel olarak şifrelenir.\n"
        "  • PCI-DSS standartları ve bankacılık kuralları gereği CVV kodu ASLA diske kaydedilmez.\n"
        "  • Türkiye'deki tüm banka kartlarında biletleme 2 Aşamalı SMS (3D-Secure) onayına tabidir.\n"
        "  • Koltuk yakalandığında bankanız telefonunuza onay SMS'i gönderir.\n"
    )

    if cfg.payment.has_card:
        print(f"Mevcut Kayıtlı Kart: \033[1;32m{cfg.payment.card_number_masked}\033[0m ({cfg.payment.card_holder})")
        card_opts = ["Mevcut kartı güncelle", "Kayıtlı kartı sil", "Geri dön"]
        c_idx = prompt_choice("İşlem seçin:", card_opts, default_idx=0)
        if c_idx == 1:
            cfg.payment.has_card = False
            cfg.payment.card_holder = ""
            cfg.payment.card_number_masked = ""
            cfg.payment.card_number_enc = ""
            cfg.payment.expire_month = ""
            cfg.payment.expire_year = ""
            config_mgr.save(cfg)
            print("\n✔ Kayıtlı kart bilgisi silindi.\n")
            return
        elif c_idx == 2:
            return

    holder = prompt_text("Kart Üzerindeki İsim ve Soyisim")
    raw_num = prompt_text("16 Haneli Kart Numarası")
    clean_num = "".join(c for c in raw_num if c.isdigit())
    if len(clean_num) != 16:
        print("\n\033[1;31m✖ Geçersiz kart numarası (16 hane olmalıdır).\033[0m\n")
        return

    exp_m = prompt_text("Son Kullanma Ayı (AA)")
    exp_y = prompt_text("Son Kullanma Yılı (YY)")

    masked = mask_card_number(clean_num)
    enc = encrypt_local_data(clean_num)

    cfg.payment.has_card = True
    cfg.payment.card_holder = holder.strip().upper()
    cfg.payment.card_number_masked = masked
    cfg.payment.card_number_enc = enc
    cfg.payment.expire_month = exp_m.strip().zfill(2)
    cfg.payment.expire_year = exp_y.strip()
    config_mgr.save(cfg)

    print(f"\n\033[1;32m✔ Kredi kartı bilgileri yerel şifrelenerek kaydedildi! ({masked})\033[0m\n")
