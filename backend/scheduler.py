"""Background Scheduler for VidhanAI parliamentary ingestion & maintenance.

Safeguards:
    - Opt-in via VIDHANAI_ENABLE_SCHEDULER=1 (disabled by default until explicitly enabled).
    - Reloader-safe + cross-process lock file prevents duplicate scheduler instances.
    - Non-blocking background execution bound to existing Flask app (no circular create_app loops).
    - Does NOT trigger n8n New Bill & Status Alerts automatically.
"""
from __future__ import annotations

import atexit
import logging
import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent
LOCK_FILE_PATH = BACKEND_DIR / "instance" / ".scheduler.lock"

scheduler = BackgroundScheduler()
_scheduler_lock = threading.Lock()
_bound_app: Any = None
_lock_fh: Any = None


def _get_app():
    global _bound_app
    if _bound_app is not None:
        return _bound_app
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from app import create_app

    _bound_app = create_app()
    return _bound_app


def _acquire_instance_lock() -> bool:
    """Prevent duplicate schedulers across multiple OS processes/workers."""
    global _lock_fh
    if _lock_fh is not None:
        return True
    try:
        os.makedirs(LOCK_FILE_PATH.parent, exist_ok=True)
        fh = open(LOCK_FILE_PATH, "a+")
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:  # pragma: no cover - POSIX path
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.seek(0)
        fh.truncate()
        fh.write(f"pid={os.getpid()} started={datetime.utcnow().isoformat()}\n")
        fh.flush()
        _lock_fh = fh
        return True
    except Exception:
        return False


def _release_instance_lock() -> None:
    global _lock_fh
    if _lock_fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            _lock_fh.seek(0)
            try:
                msvcrt.locking(_lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        _lock_fh.close()
    except Exception:
        pass
    finally:
        _lock_fh = None


def job_ingest_parliamentary_bills():
    """Scheduled ingestion job: Sansad primary with version history and optional vector sync."""
    app = _get_app()
    with app.app_context():
        from services.ingestion_service import run_parliamentary_ingestion

        source = os.environ.get("VIDHANAI_INGEST_SOURCE", "sansad")
        year_env = os.environ.get("VIDHANAI_INGEST_BILL_YEAR", "").strip()
        bill_year = int(year_env) if year_env.isdigit() else datetime.utcnow().year
        limit = int(os.environ.get("VIDHANAI_INGEST_LIMIT", "25"))
        index_vectors = os.environ.get("VIDHANAI_INGEST_INDEX_VECTORS", "1") == "1"

        try:
            result = run_parliamentary_ingestion(
                source=source,
                trigger_type="scheduled",
                bill_year=bill_year,
                limit=limit,
                download_pdfs=True,
                index_vectors=index_vectors,
                use_llm=False,
            )
            logger.info("[scheduler] Ingestion job finished: %s", result.get("status") or result)
            return result
        except Exception as exc:
            logger.exception("[scheduler] Ingestion job failed: %s", exc)
            return {"success": False, "error": str(exc)}


def job_cleanup_old_searches():
    """Clean up anonymous/legacy search history older than 90 days."""
    app = _get_app()
    with app.app_context():
        from models import SearchHistory, db

        try:
            cutoff_date = datetime.utcnow() - timedelta(days=90)
            deleted = SearchHistory.query.filter(SearchHistory.timestamp < cutoff_date).delete()
            db.session.commit()
            logger.info("[scheduler] Deleted %d old search records", deleted)
        except Exception as exc:
            logger.exception("[scheduler] Cleanup job failed: %s", exc)
            db.session.rollback()


def init_scheduler(app=None, *, force: bool = False):
    """Initialize background scheduler safely if enabled and no duplicate instance owns the lock."""
    global _bound_app
    with _scheduler_lock:
        if app is not None:
            _bound_app = app

        if scheduler.running:
            return scheduler

        enabled = force or os.environ.get("VIDHANAI_ENABLE_SCHEDULER", "0") == "1"
        if not enabled:
            logger.info("[scheduler] Disabled (VIDHANAI_ENABLE_SCHEDULER != 1).")
            return None

        # Avoid spawning twice in Flask dev reloader parent process.
        if (
            not force
            and os.environ.get("VIDHANAI_USE_RELOADER", "0") == "1"
            and os.environ.get("WERKZEUG_RUN_MAIN") != "true"
        ):
            return None

        if not _acquire_instance_lock():
            logger.warning("[scheduler] Lock held by another process; skipping duplicate start.")
            return None

        interval_hours = max(1, int(os.environ.get("VIDHANAI_INGEST_INTERVAL_HOURS", "12")))
        scheduler.add_job(
            func=job_ingest_parliamentary_bills,
            trigger=IntervalTrigger(hours=interval_hours),
            id="ingest_parliamentary_bills",
            name=f"Ingest official parliamentary bills (every {interval_hours}h)",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            func=job_cleanup_old_searches,
            trigger=CronTrigger(day_of_week="mon", hour=1, minute=0),
            id="cleanup_searches",
            name="Clean up old search history (Weekly)",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.start()
        atexit.register(shutdown_scheduler)
        logger.info("[scheduler] Started safely (interval=%dh).", interval_hours)
        return scheduler


def get_scheduler_status() -> dict[str, Any]:
    """Return current scheduler state and job metadata."""
    jobs = []
    try:
        for job in scheduler.get_jobs():
            jobs.append({
                "id": job.id,
                "name": job.name,
                "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
            })
    except Exception:
        pass
    return {
        "enabled": os.environ.get("VIDHANAI_ENABLE_SCHEDULER", "0") == "1",
        "running": bool(scheduler.running),
        "jobs": jobs,
    }


def shutdown_scheduler():
    """Gracefully stop scheduler and release singleton lock."""
    with _scheduler_lock:
        if scheduler.running:
            try:
                scheduler.shutdown(wait=False)
            except Exception:
                pass
        _release_instance_lock()
