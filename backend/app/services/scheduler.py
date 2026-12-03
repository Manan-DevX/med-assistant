import datetime
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.models import Medication, ReminderEvent, ReminderStatus, now_local
from app.services.ws_manager import manager

log = logging.getLogger("app.services.scheduler")

_scheduler = BackgroundScheduler()

# Called (from whatever thread delivered the reminder) with the reminder_due payload. The robot
# controller registers here so it can speak the reminder; listeners must be thread-safe.
_reminder_listeners: list = []


def add_reminder_listener(fn) -> None:
    if fn not in _reminder_listeners:
        _reminder_listeners.append(fn)


def remove_reminder_listener(fn) -> None:
    if fn in _reminder_listeners:
        _reminder_listeners.remove(fn)


def _check_due_medications() -> None:
    now = now_local()
    hhmm = now.strftime("%H:%M")
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    db = SessionLocal()
    try:
        meds = db.execute(select(Medication).where(Medication.active.is_(True))).scalars().all()
        for med in meds:
            if hhmm not in (med.schedule_times or []):
                continue

            # Already delivered this medication for this clock slot today? Timestamps are naive
            # local (see models.now_local), so these comparisons stay in one time base.
            delivered_today = db.execute(
                select(ReminderEvent).where(
                    ReminderEvent.medication_id == med.id,
                    ReminderEvent.scheduled_for >= today_start,
                )
            ).scalars().all()
            if any(ev.scheduled_for.strftime("%H:%M") == hhmm for ev in delivered_today):
                continue

            deliver_reminder(db, med)

        _sweep_missed(db, now)
    finally:
        db.close()


def _sweep_missed(db, now: datetime.datetime) -> None:
    """A delivered reminder the elder never confirmed or snoozed becomes 'missed', so the
    adherence log distinguishes 'no response' from 'still waiting'."""
    cutoff = now - datetime.timedelta(minutes=settings.reminder_missed_after_minutes)
    stale = db.execute(
        select(ReminderEvent).where(
            ReminderEvent.status == ReminderStatus.delivered,
            ReminderEvent.responded_at.is_(None),
            ReminderEvent.delivered_at < cutoff,
        )
    ).scalars().all()
    if not stale:
        return
    for event in stale:
        event.status = ReminderStatus.missed
    db.commit()


def deliver_reminder(db, medication: Medication) -> ReminderEvent:
    now = now_local()
    event = ReminderEvent(
        medication_id=medication.id,
        elder_id=medication.elder_id,
        scheduled_for=now,
        status=ReminderStatus.delivered,
        delivered_at=now,
    )
    db.add(event)
    db.commit()
    db.refresh(event)

    payload = {
        "type": "reminder_due",
        "event_id": event.id,
        "medication_id": medication.id,
        "medication_name": medication.name,
        "dosage": medication.dosage,
    }
    manager.broadcast_threadsafe(payload)
    for listener in list(_reminder_listeners):
        try:
            listener(dict(payload))
        except Exception:  # a robot hiccup must never break reminder delivery
            pass
    return event


def _redeliver_snoozed(medication_id: int) -> None:
    db = SessionLocal()
    try:
        med = db.get(Medication, medication_id)
        if med is not None and med.active:
            deliver_reminder(db, med)
    finally:
        db.close()


def schedule_snooze(medication_id: int) -> None:
    """Re-deliver a snoozed reminder after the snooze window — otherwise 'Snooze' would just be
    a dismiss button."""
    run_at = now_local() + datetime.timedelta(minutes=settings.snooze_minutes)
    _scheduler.add_job(
        _redeliver_snoozed,
        "date",
        run_date=run_at,
        args=[medication_id],
        id=f"snooze_med_{medication_id}_{run_at.timestamp()}",
        replace_existing=True,
    )


def _sync_family_social() -> None:
    if not settings.apify_api_token:
        return
    from app.services.apify_service import sync_family_profiles

    db = SessionLocal()
    try:
        sync_family_profiles(db)
    except Exception as exc:
        log.warning("Instagram family sync failed: %s", exc.__class__.__name__)
    finally:
        db.close()


def start_scheduler() -> None:
    if not _scheduler.running:
        _scheduler.add_job(_check_due_medications, "interval", seconds=20, id="check_due_meds")
        if settings.apify_api_token and settings.apify_sync_interval_minutes > 0:
            _scheduler.add_job(
                _sync_family_social,
                "interval",
                minutes=settings.apify_sync_interval_minutes,
                id="sync_family_social",
            )
        _scheduler.start()


def stop_scheduler() -> None:
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
