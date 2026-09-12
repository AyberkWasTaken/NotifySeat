"""Task Worker: runs availability check for a single task and processes state changes."""
from datetime import datetime
from typing import Optional, Dict, Any, Callable, List
from notifyseat.core.models import TrackingTask, CheckResult, TaskStatus
from notifyseat.core.database import Database
from notifyseat.core.logger import logger
from notifyseat.notifiers.manager import NotificationManager
from notifyseat.providers.registry import registry


class TaskWorker:
    """Performs checking and notification workflow for a tracking task."""

    def __init__(
        self,
        db: Database,
        notifier_mgr: NotificationManager,
        on_event_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None
    ):
        self.db = db
        self.notifier_mgr = notifier_mgr
        self.on_event_callback = on_event_callback

    def execute_task(self, task: TrackingTask, notify: bool = True) -> CheckResult:
        """Runs check for task, handles seat state changes, and sends alerts only on 0 -> >0 seat transitions."""
        provider = registry.get(task.transport_type)
        
        # Run provider check
        result: CheckResult = provider.check_route(task)
        now_str = datetime.now().isoformat()

        # Build services payload
        services_dict_list = [s.to_dict() for s in result.services]
        last_service_data = {
            "services": services_dict_list,
            "summary": result.message,
            "booking_url": result.services[0].booking_url if result.services else "https://ebilet.tcddtasimacilik.gov.tr"
        } if result.services else None

        # Determine check status for history log
        if result.rate_limited:
            check_status = "RATE_LIMIT"
        elif result.found:
            check_status = "FOUND"
        elif not result.success:
            check_status = "ERROR"
        else:
            check_status = "NO_SEATS"

        # Log check to database
        self.db.log_check(
            task_id=task.id,
            success=result.success,
            seats_found=result.seats_count,
            status=check_status,
            message=result.message,
            details=result.to_dict()
        )

        # Clean, humanized log message format
        if result.rate_limited:
            log_msg = f"{task.origin} -> {task.destination}: TCDD sunucusu yoğunluk bildirdi, güvenlik molası devrede."
        elif result.found and result.seats_count > 0:
            open_desc = []
            for s in result.services:
                if s.total_available_seats > 0:
                    open_desc.append(f"{s.departure_time} ({s.total_available_seats} seats)")
            desc_str = ", ".join(open_desc) if open_desc else f"{result.seats_count} seats available"
            log_msg = f"{task.origin} -> {task.destination} on {task.display_date}: {desc_str}"
        elif not result.success:
            log_msg = f"{task.origin} -> {task.destination} on {task.display_date}: {result.message or 'Check failed'}"
        else:
            log_msg = f"{task.origin} -> {task.destination} on {task.display_date}: All checked routes are sold out."

        logger.info(log_msg)

        prev_seats = task.last_found_seats if task.last_found_seats is not None else 0
        new_seats = result.seats_count

        # Exact cancellation trigger requested by Ayberk:
        # Notify ONLY when:
        # 1. notify is True (background engine mode, not manual CLI check)
        # 2. Previous state was Sold Out (prev_seats == 0) and now seats opened up (new_seats > 0)
        # 3. A baseline check has already been recorded (task.last_checked_at is not None)
        is_opening_from_soldout = (task.last_checked_at is not None) and (prev_seats == 0) and (new_seats > 0)
        should_notify = notify and result.found and is_opening_from_soldout

        if should_notify:
            seat_word = "seat" if new_seats == 1 else "seats"
            logger.info(f"🚨 Cancellation found: {task.origin} -> {task.destination} on {task.display_date} ({new_seats} {seat_word})")
            open_services = [s for s in result.services if s.total_available_seats > 0]
            first_s = open_services[0] if open_services else (result.services[0] if result.services else None)

            summary_lines = []
            if open_services:
                for s in open_services:
                    cls_parts = []
                    if hasattr(s, "car_breakdown") and s.car_breakdown:
                        for item in s.car_breakdown:
                            cls_n = item.get("class", "Ekonomi")
                            car_n = item.get("car", "")
                            c_cnt = item.get("count", 1)
                            if c_cnt > 0:
                                car_str = f" ({car_n})" if car_n else ""
                                cls_parts.append(f"{c_cnt} {cls_n}{car_str}")

                    if not cls_parts:
                        for cls_name, cnt in s.class_breakdown.items():
                            if cnt > 0:
                                cls_parts.append(f"{cnt} {cls_name}")

                    cls_str = ", ".join(cls_parts) if cls_parts else f"{s.total_available_seats} Koltuk"
                    summary_lines.append(f"• {s.departure_time} ➔ {cls_str}")
                details_text = "\n".join(summary_lines)
            else:
                details_text = f"• {new_seats} Koltuk"

            title = f"NotifySeat Bildirimi: {task.origin} ➔ {task.destination}"
            body = (
                f"NotifySeat Bildirimi\n\n"
                f"İptal edilen bilet bulundu!\n\n"
                f"🚆 Güzergah: {task.origin} ➔ {task.destination}\n"
                f"📅 Tarih: {task.display_date}\n\n"
                f"Boş Koltuklar:\n{details_text}\n\n"
                f"🔗 Bilet Al: https://ebilet.tcddtasimacilik.gov.tr"
            )

            # Auto-buy & 2-way SMS (3D Secure) processing
            if getattr(task, "auto_buy", False) and first_s:
                try:
                    from notifyseat.providers.tcdd_booking import TCDDBookingManager
                    booking_mgr = TCDDBookingManager()
                    booking_res = booking_mgr.attempt_auto_buy(task, first_s)

                    if booking_res.requires_2fa:
                        title = f"🚨 [3D-SECURE ONAY] Koltuk Adınıza Kilitlendi: {task.origin} ➔ {task.destination}"
                        body = booking_res.message
                        if booking_res.verification_url:
                            try:
                                from notifyseat.cli.interactive import open_url_quietly
                                open_url_quietly(booking_res.verification_url)
                            except Exception:
                                pass
                    elif booking_res.success:
                        title = f"🎉 [BİLET BAŞARIYLA ALINDI] {task.origin} ➔ {task.destination}"
                        body = booking_res.message
                    else:
                        title = f"NotifySeat: Koltuk Açıldı ({task.origin} ➔ {task.destination})"
                        body = f"{booking_res.message}\n\n" + body
                except Exception as e:
                    logger.error(f"Error in auto_buy execution: {e}")

            notification_data = {
                "seats_count": new_seats,
                "service_name": first_s.service_name if first_s else "Direct Service",
                "departure_time": first_s.departure_time if first_s else "",
                "booking_url": "https://ebilet.tcddtasimacilik.gov.tr",
                "services": services_dict_list
            }

            # Dispatch alerts
            self.notifier_mgr.dispatch(
                title=title,
                message=body,
                task=task,
                data=notification_data
            )

            # Update DB status
            new_status = TaskStatus.FOUND if task.auto_stop_on_found else TaskStatus.ACTIVE
            self.db.update_task_check_state(
                task_id=task.id,
                last_checked=now_str,
                found_seats=new_seats,
                service_info=last_service_data,
                status=new_status
            )
            task.last_checked_at = now_str
            task.last_found_seats = new_seats
            task.status = new_status

            self._emit_event("seats_found", {
                "task_id": task.id,
                "task": task,
                "result": result,
                "name": task.name,
                "seats": new_seats,
                "message": body,
                "services": services_dict_list,
                "service_info": last_service_data
            })

        else:
            # Update check state without notification
            self.db.update_task_check_state(
                task_id=task.id,
                last_checked=now_str,
                found_seats=new_seats,
                service_info=last_service_data
            )
            task.last_checked_at = now_str
            task.last_found_seats = new_seats

            self._emit_event("task_checked", {
                "task_id": task.id,
                "task": task,
                "result": result,
                "name": task.name,
                "seats": new_seats,
                "found": result.found,
                "message": result.message,
                "services": services_dict_list
            })

        return result

    def _emit_event(self, event_type: str, data: Dict[str, Any]):
        if self.on_event_callback:
            try:
                self.on_event_callback(event_type, data)
            except Exception as e:
                logger.warning(f"Error in event callback: {e}")
