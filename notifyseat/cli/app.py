"""CLI entrypoint and command handlers for NotifySeat."""
import argparse
import sys
import time
from datetime import datetime, timedelta
from typing import Optional
from notifyseat.core.models import TrackingTask, TransportType, TaskStatus
from notifyseat.core.database import Database
from notifyseat.core.config import ConfigManager
from notifyseat.core.logger import logger
from notifyseat.notifiers.manager import NotificationManager
from notifyseat.engine.scheduler import EngineScheduler
from notifyseat.cli.interactive import (
    interactive_create_task,
    interactive_config,
    interactive_tcdd_login,
    interactive_manage_personas,
    interactive_credit_card_setup
)

try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    HAS_RICH = True
    console = Console()
except ImportError:
    HAS_RICH = False
    console = None


def print_banner():
    if HAS_RICH:
        banner = r"""[bold cyan]
  _   _       _   _  __       ____             _   
 | \ | | ___ | |_(_)/ _|_   _/ ___|  ___  __ _| |_ 
 |  \| |/ _ \| __| | |_| | | \___ \ / _ \/ _` | __|
 | |\  | (_) | |_| |  _| |_| |___) |  __/ (_| | |_ 
 |_| \_|\___/ \__|_|_|  \__, |____/ \___|\__,_|\__|
                        |___/                      
[/bold cyan][dim]Local-First Transport Seat & Cancellation Notifier[/dim]
"""
        console.print(banner)
    else:
        print("\n=== NotifySeat - Local Seat Availability Notifier ===\n")


def cmd_list(db: Database):
    cleaned = db.clean_expired_tasks()
    if cleaned:
        if HAS_RICH and console:
            console.print(f"\n[dim]ℹ Tarihi geçmiş {len(cleaned)} takip görevi ({', '.join(cleaned)}) otomatik olarak temizlendi.[/dim]")
        else:
            print(f"\nℹ Tarihi geçmiş {len(cleaned)} takip görevi ({', '.join(cleaned)}) otomatik temizlendi.")

    tasks = db.list_tasks(auto_clean=False)
    if not tasks:
        print("\nNo tracking routes found. Create one with: python3 main.py track\n")
        return

    if HAS_RICH and console:
        console.print()
        console.print(Panel("[bold cyan]🚆 Monitored Transport Routes[/bold cyan]", expand=True, border_style="cyan"))
        table = Table(show_header=True, header_style="bold magenta", border_style="dim white")
        table.add_column("ID", justify="center", style="bold cyan", width=6)
        table.add_column("Route", justify="left", style="bold white")
        table.add_column("Date", justify="center", style="bold yellow")
        table.add_column("Window", justify="center", style="green")
        table.add_column("Action / Mode", justify="center")
        table.add_column("Radar Status", justify="center")
        table.add_column("Seats Available", justify="center")
        table.add_column("Last Check", justify="center", style="dim")

        for t in tasks:
            status_badge = {
                TaskStatus.ACTIVE: "[bold green]🟢 ACTIVE[/bold green]",
                TaskStatus.PAUSED: "[bold yellow]⏸ PAUSED[/bold yellow]",
                TaskStatus.FOUND: "[bold green]✔ FOUND[/bold green]",
                TaskStatus.ERROR: "[bold red]✖ ERROR[/bold red]"
            }.get(t.status, str(t.status))

            seats_display = f"[bold green]🟢 {t.last_found_seats} Seat{'s' if t.last_found_seats > 1 else ''}[/bold green]" if t.last_found_seats > 0 else "[bold yellow]🔍 Radar İzliyor (0 Koltuk)[/bold yellow]"
            window_label = t.time_filter.title() if t.time_filter else "All Day"
            last_checked = t.last_checked_at.split("T")[-1][:8] if t.last_checked_at else "Pending"

            if getattr(t, "auto_buy", False):
                persona_n = (t.passenger_persona or {}).get("full_name") or "Kayıtlı Profil"
                mode_badge = f"[bold green]⚡ AUTO-BUY ({persona_n})[/bold green]"
            else:
                mode_badge = "[dim]🔔 NOTIFY[/dim]"

            table.add_row(
                str(t.id),
                f"{t.origin} ➔ {t.destination}",
                t.display_date,
                window_label,
                mode_badge,
                status_badge,
                seats_display,
                last_checked
            )
        console.print(table)
        console.print("[dim]Commands: 'notifyseat check <id>' | 'notifyseat delete <id>' | 'notifyseat pause <id>'[/dim]\n")
    else:
        print("\n--- Monitored Routes ---")
        for t in tasks:
            mode_str = f" [AUTO-BUY: {(t.passenger_persona or {}).get('full_name', 'Persona')}]" if getattr(t, "auto_buy", False) else ""
            print(f"[{t.id}] {t.origin} -> {t.destination} ({t.display_date}){mode_str} | Status: {t.status} | Seats: {t.last_found_seats}")
        print()


def cmd_track(db: Database, args: argparse.Namespace):
    if args.interactive or not (args.origin and args.destination):
        task = interactive_create_task()
        if task:
            db.create_task(task)
            print(f"✔ Task [{task.id}] saved to database! Run 'notifyseat run' or launch 'notifyseat gui' to monitor.")
    else:
        channels = args.channels.split(",") if args.channels else ["desktop"]
        auto_buy = getattr(args, "auto_buy", False)
        persona = None
        if auto_buy and getattr(args, "persona", None):
            persona = {"full_name": args.persona, "first_name": args.persona, "tckn": ""}

        task = TrackingTask(
            transport_type=TransportType.from_str(args.transport),
            origin=args.origin,
            destination=args.destination,
            date=args.date or (datetime.now() + timedelta(days=1)).strftime("%d-%m-%Y"),
            time_filter=args.time,
            check_interval_seconds=args.interval or 90,
            notification_channels=channels,
            status=TaskStatus.ACTIVE,
            auto_buy=auto_buy,
            auto_stop_on_found=auto_buy,
            passenger_persona=persona
        )
        db.create_task(task)
        mode_str = f" [Auto-Buy for {persona['full_name']}]" if auto_buy else ""
        print(f"✔ Created tracking task [{task.id}]: {task.name}{mode_str}")


def render_track_check_table(task: TrackingTask, result):
    window_label = task.time_filter.title() if task.time_filter else "All Day"
    time_stamp = datetime.now().strftime("%H:%M:%S")
    title_text = (
        f"[bold cyan]🚆 Route:[/bold cyan] [bold white]{task.origin} ➔ {task.destination}[/bold white]   "
        f"[bold cyan]📅 Date:[/bold cyan] [bold yellow]{task.display_date}[/bold yellow]   "
        f"[bold cyan]🕒 Window:[/bold cyan] [bold green]{window_label}[/bold green]   "
        f"[bold cyan]🆔 ID:[/bold cyan] [dim]{task.id}[/dim]"
    )
    if HAS_RICH and console:
        console.print(f"\n[bold yellow][{time_stamp}][/bold yellow]")
        console.print(Panel(title_text, expand=True, border_style="cyan"))

        if result.services:
            table = Table(show_header=True, header_style="bold magenta", border_style="dim white")
            table.add_column("Departure", justify="center", style="bold yellow")
            table.add_column("Train No", justify="center", style="bold cyan")
            table.add_column("Status", justify="center")
            table.add_column("Business", justify="center")
            table.add_column("Ekonomi", justify="center")
            table.add_column("Min Price", justify="center", style="bold green")

            for s in result.services:
                dep = s.departure_time or "??"
                arr = s.arrival_time or ""
                dep_str = f"{dep} ➔ {arr}" if arr else dep
                train_no = s.service_id or s.service_name.split()[0]

                seats = s.total_available_seats
                bd = s.class_breakdown
                price = s.price
                curr = s.currency or "TRY"

                bus_cnt = bd.get("Business", 0)
                eko_cnt = bd.get("Ekonomi", 0)

                price_str = f"{price:.0f} {curr}" if price else "-"
                if seats > 0:
                    status_cell = f"[bold green]🟢 {seats} Seat{'s' if seats > 1 else ''}[/bold green]"
                    bus_cell = f"[green]{bus_cnt}[/green]" if bus_cnt > 0 else "[dim]0[/dim]"
                    eko_cell = f"[bold green]{eko_cnt}[/bold green]" if eko_cnt > 0 else "[dim]0[/dim]"
                    price_cell = f"[bold green]{price_str}[/bold green]" if price else "[dim]-[/dim]"
                else:
                    status_cell = "[bold yellow]🔍 Radar İzliyor (0 Koltuk)[/bold yellow]"
                    bus_cell = "[dim red]0[/dim red]"
                    eko_cell = "[dim red]0[/dim red]"
                    price_cell = f"[cyan]{price_str}[/cyan]" if price else "[dim]-[/dim]"

                table.add_row(dep_str, train_no, status_cell, bus_cell, eko_cell, price_cell)

            console.print(table)
            if result.found:
                console.print(f"[bold green]✔ Status: {result.seats_count} total available seat(s) detected across routes.[/bold green]\n")
            else:
                console.print(f"[yellow]● Status: Seferler radarda izleniyor. Koltuk açıldığında anında bildirilecek...[/yellow]\n")
        else:
            if result.message:
                console.print(f"[yellow]● {result.message}[/yellow]\n")
            elif result.found:
                console.print(f"[bold green]✔ Status: {result.seats_count} seat(s) available.[/bold green]\n")
            else:
                console.print(f"[yellow]● Status: Seferler radarda izleniyor...[/yellow]\n")
    else:
        print(f"\n[{time_stamp}] --- [{task.origin} -> {task.destination} ({task.display_date})] ---")
        print(f"Seats: {result.seats_count} | Found: {result.found}")


def cmd_check_now(db: Database, config_mgr: ConfigManager, task_id: Optional[str] = None):
    if task_id:
        target_task = db.get_task(task_id)
        if not target_task:
            print(f"✖ Task [{task_id}] not found in database.")
            return
        if target_task.is_expired():
            print(f"\n⚠️ Task [{target_task.id}] ({target_task.origin} ➔ {target_task.destination} on {target_task.display_date}) has expired because the travel date has already passed.")
            print("ℹ Auto-removing expired task from database...\n")
            db.delete_task(target_task.id)
            return
        tasks = [target_task]
    else:
        tasks = db.list_tasks(status=TaskStatus.ACTIVE) or db.list_tasks()
        if not tasks:
            print("✖ No tasks found in database. Create one with: python3 main.py track")
            return

    cfg = config_mgr.get()
    notifier_mgr = NotificationManager(cfg, db)
    scheduler = EngineScheduler(db, cfg, notifier_mgr)

    for task in tasks:
        # Manual CLI check: notify=False (never send external notifications on manual check)
        result = scheduler.worker.execute_task(task, notify=False)
        render_track_check_table(task, result)


def cmd_run(db: Database, config_mgr: ConfigManager, args: argparse.Namespace):
    print_banner()
    cfg = config_mgr.get()
    notifier_mgr = NotificationManager(cfg, db)
    scheduler = EngineScheduler(db, cfg, notifier_mgr)

    tasks = db.list_tasks(status=TaskStatus.ACTIVE)
    if not tasks:
        print("⚠️ No active tasks in database! Adding a default tracker for you...")
        demo_task = TrackingTask(
            name="İstanbul -> Eskişehir Tracker",
            transport_type=TransportType.TCDD,
            origin="İstanbul(Söğütlüçeşme)",
            destination="Eskişehir",
            date=(datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d"),
            time_filter="evening",
            check_interval_seconds=60,
            notification_channels=["desktop"]
        )
        db.create_task(demo_task)
        tasks = [demo_task]

    if HAS_RICH and console:
        console.print(f"\n[bold green]Starting NotifySeat Engine... Monitoring {len(tasks)} active route(s) (~1.5-minute smart cycle with anti-ban jitter)[/bold green]")
    else:
        print(f"\nStarting NotifySeat Engine... Monitoring {len(tasks)} active route(s)...")
    print("Press Ctrl+C at any time to exit gracefully.\n")

    def on_event(event_type: str, data: dict):
        # Ignore lifecycle and pre-check events to avoid premature/misleading terminal logs
        if event_type in ("engine_started", "engine_stopped", "task_checking"):
            return

        if event_type == "rate_limit_backoff":
            mins = data.get("minutes", 3)
            if HAS_RICH and console:
                console.print(Panel(
                    f"[bold yellow]TCDD sunucuları geçici bir yoğunluk bildirdi.[/bold yellow]\n\n"
                    f"IP adresinizi güvende tutmak ve sorgulamayı korumak adına yaklaşık [bold yellow]{mins} dakika[/bold yellow] dinlenme molası verildi.\n"
                    f"[dim]Süre tamamlandığında kontroller otomatik olarak kaldığı yerden devam edecektir.[/dim]",
                    title="🌱 Güvenlik Dinlenmesi",
                    border_style="yellow"
                ))
            else:
                print(f"\n🌱 TCDD Güvenlik Dinlenmesi: IP adresinizi korumak için {mins} dakika mola verildi. Kontroller otomatik devam edecek.\n")
            return

        if event_type == "rate_limit_recovered":
            if HAS_RICH and console:
                console.print("[bold green]✔ Güvenlik molası tamamlandı. Bilet kontrolleri normal hızında yeniden başladı.[/bold green]\n")
            else:
                print("\n✔ Güvenlik molası tamamlandı. Kontroller devam ediyor.\n")
            return

        task_obj = data.get("task")
        result_obj = data.get("result")
        
        if task_obj and result_obj:
            render_track_check_table(task_obj, result_obj)
        elif data.get("name") and event_type in ("task_checked", "seats_found"):
            ts = datetime.now().strftime("%H:%M:%S")
            msg = data.get("message") or f"Checked {data.get('name')}: {data.get('seats', 0)} seats."
            print(f"[{ts}] {msg}")

        if event_type == "seats_found":
            if HAS_RICH and console:
                console.print(Panel(
                    f"[bold green]🚨 CANCELLATION OPENING DETECTED![/bold green]\n\n"
                    f"Route: [bold white]{data.get('name')}[/bold white]\n"
                    f"Seats Available: [bold yellow]{data.get('seats')}[/bold yellow]\n\n"
                    f"[dim]Notification dispatched via desktop chime & active channels.[/dim]",
                    title="🎉 INSTANT ALERT",
                    border_style="green"
                ))

    scheduler.subscribe_events(on_event)
    scheduler.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping scheduler...")
        scheduler.stop()
        print("✔ NotifySeat stopped.")


def cmd_logs(db: Database, limit: int = 30, show_file_path: bool = False):
    from notifyseat.core.logger import LOG_FILE

    print_banner()
    logs = db.list_logs(limit=limit)
    stats = db.get_stats()

    if HAS_RICH and console:
        console.print(f"[bold cyan]📋 Tarama & Kontrol Geçmişi[/bold cyan] [dim]({LOG_FILE})[/dim]\n")
        console.print(f"[dim]Toplam Tarama: {stats.get('total_checks', 0)} | İptal/Boş Koltuk Tespiti: {stats.get('seats_found_count', 0)} | Aktif Takipler: {stats.get('active_tasks', 0)}[/dim]\n")

        if not logs:
            console.print("[yellow]Henüz kayıtlı bir tarama geçmişi bulunmuyor. 'notifyseat run' ile takibe başlayabilirsiniz.[/yellow]\n")
            return

        table = Table(show_header=True, header_style="bold magenta", border_style="dim white")
        table.add_column("Time", justify="center", style="bold yellow")
        table.add_column("Task ID", justify="center", style="bold cyan")
        table.add_column("Status", justify="center")
        table.add_column("Seats", justify="center")
        table.add_column("Message / Summary", justify="left")

        for entry in logs:
            ts_raw = entry.get("timestamp", "")
            try:
                dt = datetime.fromisoformat(ts_raw)
                ts_str = dt.strftime("%d-%m %H:%M:%S")
            except Exception:
                ts_str = ts_raw[:19]

            t_id = str(entry.get("task_id", ""))
            seats = entry.get("seats_found", 0)
            status_raw = entry.get("status", "")
            msg = entry.get("message", "")

            if seats > 0:
                status_cell = f"[bold green]🟢 FOUND[/bold green]"
                seats_cell = f"[bold green]{seats}[/bold green]"
            elif status_raw == "RATE_LIMIT":
                status_cell = f"[bold yellow]🟡 MOLA[/bold yellow]"
                seats_cell = "[dim]-[/dim]"
            elif status_raw == "ERROR":
                status_cell = f"[bold red]⚠️ ERROR[/bold red]"
                seats_cell = "[dim]0[/dim]"
            else:
                status_cell = f"[dim red]🔴 SOLD OUT[/dim red]"
                seats_cell = "[dim]0[/dim]"

            table.add_row(ts_str, t_id, status_cell, seats_cell, msg[:85] + ("..." if len(msg) > 85 else ""))

        console.print(table)
        console.print(f"\n[dim]💡 İpucu: Canlı log akışını izlemek için: tail -f {LOG_FILE}[/dim]\n")
    else:
        print(f"--- Tarama Geçmişi (Son {len(logs)}) ---")
        for entry in logs:
            print(f"[{entry.get('timestamp')}] Task {entry.get('task_id')}: {entry.get('status')} ({entry.get('seats_found')} seats) - {entry.get('message')}")
        print(f"Log dosyası: {LOG_FILE}\n")


def cmd_config(config_mgr: ConfigManager):
    interactive_config(config_mgr)


def cmd_test_notify(config_mgr: ConfigManager, channel: Optional[str] = None):
    cfg = config_mgr.get()
    mgr = NotificationManager(cfg)
    
    if channel:
        print(f"\nTesting notification channel: '{channel}'...")
        success = mgr.test_channel(channel)
        if success:
            print(f"\033[1;32m✔ [{channel.upper()}] Test notification was SUCCESSFUL!\033[0m\n")
        else:
            print(f"\033[1;31m✖ [{channel.upper()}] Test notification failed. Check credentials with 'python3 main.py config'.\033[0m\n")
    else:
        print("\n\033[1;36m==================================================\033[0m")
        print("\033[1;36m        ⚡ Testing Notification Channels          \033[0m")
        print("\033[1;36m==================================================\033[0m\n")
        results = mgr.test_all()
        for ch, data in results.items():
            label = data["label"]
            if data["enabled"]:
                if data["success"]:
                    print(f"  \033[1;32m✔ [{ch.upper()}]\033[0m {label}: \033[1;32mSUCCESSFUL (Delivered!)\033[0m")
                else:
                    print(f"  \033[1;31m✖ [{ch.upper()}]\033[0m {label}: \033[1;31mFAILED (Check credentials via 'python3 main.py config')\033[0m")
            else:
                print(f"  \033[1;30m⚪ [{ch.upper()}]\033[0m {label}: \033[2mDisabled (Run 'python3 main.py config' to enable)\033[0m")
        print()


def cmd_buy(db: Database, config_mgr: ConfigManager, task_id: Optional[str] = None, headless: bool = False):
    """Executes live auto-purchase and 3D-Secure browser flow for a tracking task."""
    print_banner()
    cfg = config_mgr.get()

    from notifyseat.providers.tcdd_auth import TCDDAuthManager
    from notifyseat.providers.tcdd import TCDDProvider
    from notifyseat.providers.tcdd_browser_buyer import TCDDBrowserBuyer

    # 1. Resolve task
    target_task = None
    if task_id:
        target_task = db.get_task(task_id)
        if not target_task:
            print(f"\033[1;31m✖ [{task_id}] numaralı görev veritabanında bulunamadı.\033[0m\n")
            return
    else:
        tasks = db.list_tasks(status=TaskStatus.ACTIVE) or db.list_tasks()
        if not tasks:
            print("\033[1;31m✖ Kayıtlı takip görevi bulunamadı. 'notifyseat track' ile bir görev ekleyin.\033[0m\n")
            return
        if len(tasks) == 1:
            target_task = tasks[0]
        else:
            print("Lütfen satın alma işlemi başlatılacak görevi seçin:")
            for idx, t in enumerate(tasks, 1):
                print(f"  [{idx}] {t.name} (Tarih: {t.display_date}, Saat: {t.time_filter or 'Tümü'})")
            try:
                choice = input("\nSeçiminiz [1]: ").strip() or "1"
                sel_idx = int(choice) - 1
                if 0 <= sel_idx < len(tasks):
                    target_task = tasks[sel_idx]
                else:
                    target_task = tasks[0]
            except Exception:
                target_task = tasks[0]

    # 2. Resolve Persona
    persona = target_task.passenger_persona
    if not persona:
        auth_mgr = TCDDAuthManager(config_mgr)
        personas = auth_mgr.get_personas()
        if personas:
            persona = personas[0]

    if not persona:
        print("\033[1;31m✖ Biletlenecek yolcu profili (Persona) bulunamadı. Lütfen 'notifyseat personas' ile profil ekleyin.\033[0m\n")
        return

    persona_name = persona.get("full_name") or f"{persona.get('first_name', '')} {persona.get('last_name', '')}".strip()
    tckn = persona.get("tckn", "")

    # 3. Check Payment Card
    if not cfg.payment.has_card:
        print("\033[1;33m⚠️ Uyarı: Tanımlı kredi kartı bulunamadı. Kart bilgilerinizi 'notifyseat payment' ile kaydedebilirsiniz.\033[0m")
        print("\033[1;33m   İşlem tarayıcıda açılacak ancak kart bilgilerini manuel girmeniz gerekebilir.\033[0m\n")

    if HAS_RICH and console:
        console.print(Panel(
            f"[bold cyan]⚡ Canlı Otomatik Satın Alma & 3D-Secure İşlemi[/bold cyan]\n\n"
            f"🎯 [bold white]Hedef Görev:[/bold white] #{target_task.id} - {target_task.name}\n"
            f"🚆 [bold white]Güzergah:[/bold white] {target_task.origin} ➔ {target_task.destination} (Saat: {target_task.time_filter or 'İlk Boş Sefer'})\n"
            f"📅 [bold white]Tarih:[/bold white] {target_task.display_date}\n"
            f"👤 [bold white]Yolcu:[/bold white] {persona_name} (TCKN: {tckn[:3]}...{tckn[-2:]})\n"
            f"💳 [bold white]Ödeme Kartı:[/bold white] {'Tanımlı' if cfg.payment.has_card else 'Tanımsız'} ({cfg.payment.card_holder or 'Yok'})\n\n"
            f"[dim]Bu işlem tarayıcıyı başlatıp koltuğu seçecek ve banka 3D-Secure SMS ekranına kadar ilerleyecektir.[/dim]",
            title="🚀 CANLI BİLET ALMA SİSTEMİ",
            border_style="cyan"
        ))
    else:
        print("\n=== Canlı Otomatik Satın Alma & 3D-Secure İşlemi ===")
        print(f"🎯 Görev: #{target_task.id} - {target_task.name}")
        print(f"🚆 Güzergah: {target_task.origin} ➔ {target_task.destination} ({target_task.time_filter or 'İlk Sefer'})")
        print(f"📅 Tarih: {target_task.display_date}")
        print(f"👤 Yolcu: {persona_name}")
        print(f"💳 Kart: {'Tanımlı' if cfg.payment.has_card else 'Tanımsız'}\n")

    # 4. Check live train availability
    print(f"🔍 Canlı TCDD seferleri taranıyor: {target_task.origin} ➔ {target_task.destination} ({target_task.display_date})...")
    provider = TCDDProvider()
    p_date = target_task.display_date
    trains = provider.get_scheduled_trains(target_task.origin, target_task.destination, p_date)

    selected_train = None
    if target_task.time_filter:
        tf = target_task.time_filter.strip()
        for t in trains:
            if t.departure_time == tf or tf in t.departure_time:
                selected_train = t
                break

    if not selected_train:
        open_trains = [t for t in trains if t.total_available_seats > 0]
        if open_trains:
            selected_train = open_trains[0]
        elif trains:
            selected_train = trains[0]

    if not selected_train:
        print(f"\033[1;31m✖ Bu tarihte ({target_task.display_date}) sefer bulunamadı.\033[0m\n")
        return

    print(f"\n✔ Seçilen Sefer: \033[1;32m{selected_train.service_name or selected_train.service_id} ({selected_train.departure_time} ➔ {selected_train.arrival_time})\033[0m")
    print(f"   Mevcut Boş Koltuk: \033[1;32m{selected_train.total_available_seats}\033[0m")

    print("\n🌐 Tarayıcı açılıyor ve otomatik alım başlatılıyor...")
    buyer = TCDDBrowserBuyer(config_mgr)
    result = buyer.execute_auto_buy(target_task, selected_train, persona, headless=headless)

    if result.get("success"):
        print(f"\n\033[1;32m✔ Satın alma süreci tamamlandı! PNR: {result.get('pnr', 'N/A')}\033[0m\n")
    else:
        print(f"\n\033[1;31m✖ İşlem tamamlanamadı: {result.get('message', 'Bilinmeyen hata')}\033[0m\n")


def main():
    parser = argparse.ArgumentParser(
        prog="notifyseat",
        description="NotifySeat: Local-First Transport Seat & Cancellation Notifier"
    )
    subparsers = parser.add_subparsers(dest="command", help="Subcommand to run")

    # list
    subparsers.add_parser("list", help="List all monitored routes")

    # track
    track_p = subparsers.add_parser("track", help="Add or configure a new route to monitor")
    track_p.add_argument("-i", "--interactive", action="store_true", help="Launch interactive wizard")
    track_p.add_argument("-t", "--transport", default="tcdd", choices=["tcdd", "flight", "bus"], help="Transport type")
    track_p.add_argument("--from", dest="origin", help="Departure station/airport/city")
    track_p.add_argument("--to", dest="destination", help="Arrival station/airport/city")
    track_p.add_argument("--date", help="Travel date (YYYY-MM-DD)")
    track_p.add_argument("--time", help="Time filter (e.g. morning, afternoon, evening, all)")
    track_p.add_argument("--channels", default="desktop", help="Comma-separated channels: desktop,email,whatsapp")
    track_p.add_argument("--auto-buy", action="store_true", help="Automatically buy/lock seat when available")
    track_p.add_argument("--persona", help="Passenger persona name for auto-buy")

    # login
    subparsers.add_parser("login", help="Log in to your TCDD account (with live please-wait animation)")

    # personas
    subparsers.add_parser("personas", help="Manage passenger profiles (personas)")

    # payment
    subparsers.add_parser("payment", help="Configure payment card details for auto-purchase")

    # check
    chk_p = subparsers.add_parser("check", help="Trigger an immediate live check for a task (or all active tasks)")
    chk_p.add_argument("task_id", nargs="?", default=None, help="Task ID to check (optional, checks all active if omitted)")

    # logs / history
    logs_p = subparsers.add_parser("logs", help="View route check & scan history")
    logs_p.add_argument("-n", "--limit", type=int, default=30, help="Number of recent logs to show (default 30)")
    subparsers.add_parser("history", help="Alias for logs")

    # run
    subparsers.add_parser("run", help="Start monitoring engine in foreground")
    subparsers.add_parser("start", help="Alias for run")

    # config / notify-setup
    subparsers.add_parser("config", help="Configure Email and WhatsApp alerts (auto-opens browser)")
    subparsers.add_parser("notify-setup", help="Alias for config")

    # gui
    gui_p = subparsers.add_parser("gui", help="Launch the local Web GUI dashboard")
    gui_p.add_argument("--host", default="127.0.0.1", help="Host address (default 127.0.0.1)")
    gui_p.add_argument("--port", type=int, default=8080, help="Port number (default 8080)")

    # test-notify
    test_p = subparsers.add_parser("test-notify", help="Test active notification channels")
    test_p.add_argument("channel", nargs="?", default=None, choices=["desktop", "email", "whatsapp", "sms"], help="Optional specific channel to test")


    # buy / test-buy
    buy_p = subparsers.add_parser("buy", help="Execute live auto-buy & 3D-Secure browser workflow on a task")
    buy_p.add_argument("task_id", nargs="?", default=None, help="Task ID to buy (optional, selects active task if omitted)")
    buy_p.add_argument("--headless", action="store_true", help="Run browser in headless mode (default: headed)")

    test_buy_p = subparsers.add_parser("test-buy", help="Alias for buy")
    test_buy_p.add_argument("task_id", nargs="?", default=None, help="Task ID to buy")
    test_buy_p.add_argument("--headless", action="store_true", help="Run browser in headless mode")

    # delete
    del_p = subparsers.add_parser("delete", help="Delete a tracking task")
    del_p.add_argument("task_id", help="Task ID to delete")

    # pause / resume
    p_p = subparsers.add_parser("pause", help="Pause a tracking task")
    p_p.add_argument("task_id", help="Task ID")
    r_p = subparsers.add_parser("resume", help="Resume a tracking task")
    r_p.add_argument("task_id", help="Task ID")

    args = parser.parse_args()

    db = Database()
    config_mgr = ConfigManager()

    if not args.command or args.command in ("help", "-h", "--help"):
        print_banner()
        cmd_list(db)
        print("\nCommands available:")
        print("  notifyseat track         ➔ Add a new route to monitor")
        print("  notifyseat run           ➔ Start the background monitoring engine")
        print("  notifyseat check [id]    ➔ Trigger immediate live check (or check all)")
        print("  notifyseat buy [id]      ➔ Test live auto-buy & 3D-Secure purchase for a task")
        print("  notifyseat logs          ➔ View route check & scan history")
        print("  notifyseat login         ➔ Connect your TCDD account (with live please-wait animation)")
        print("  notifyseat personas      ➔ Manage passenger profiles for auto-buy")
        print("  notifyseat payment       ➔ Configure credit card for auto-purchase")
        print("  notifyseat config        ➔ Setup WhatsApp & Email alerts (auto-opens browser)")
        print("  notifyseat test-notify   ➔ Test WhatsApp, Email, Desktop alerts")
        print("  notifyseat gui           ➔ Launch the local Web GUI dashboard")
        print("  notifyseat delete <id>   ➔ Delete a task")
        print("  notifyseat pause <id>    ➔ Pause monitoring for a task")
        print("  notifyseat resume <id>   ➔ Resume monitoring for a task\n")
        return

    try:
        if args.command == "list":
            cmd_list(db)
        elif args.command == "track":
            cmd_track(db, args)
        elif args.command == "check":
            cmd_check_now(db, config_mgr, args.task_id)
        elif args.command in ("buy", "test-buy"):
            cmd_buy(db, config_mgr, getattr(args, "task_id", None), headless=getattr(args, "headless", False))
        elif args.command in ("logs", "history"):
            cmd_logs(db, limit=getattr(args, "limit", 30))
        elif args.command in ("run", "start"):
            cmd_run(db, config_mgr, args)
        elif args.command == "login":
            interactive_tcdd_login(config_mgr)
        elif args.command == "personas":
            interactive_manage_personas(config_mgr)
        elif args.command == "payment":
            interactive_credit_card_setup(config_mgr)
        elif args.command in ("config", "notify-setup"):
            cmd_config(config_mgr)
        elif args.command == "test-notify":
            cmd_test_notify(config_mgr, args.channel)
        elif args.command == "delete":
            if db.delete_task(args.task_id):
                print(f"✔ Task [{args.task_id}] deleted.")
            else:
                print(f"✖ Task [{args.task_id}] not found.")
        elif args.command == "pause":
            if db.update_task_status(args.task_id, TaskStatus.PAUSED):
                print(f"✔ Task [{args.task_id}] paused.")
            else:
                print(f"✖ Task [{args.task_id}] not found.")
        elif args.command == "resume":
            if db.update_task_status(args.task_id, TaskStatus.ACTIVE):
                print(f"✔ Task [{args.task_id}] resumed.")
            else:
                print(f"✖ Task [{args.task_id}] not found.")
        elif args.command == "gui":
            from notifyseat.web.server import run_web_server
            run_web_server(host=args.host, port=args.port)
    except KeyboardInterrupt:
        print("\n\n\033[2mOperation cancelled.\033[0m\n")
        sys.exit(0)


if __name__ == "__main__":
    main()
