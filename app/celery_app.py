"""Celery application factory with Beat schedule for QR rotation, expiry, birthday/haircut & monthly jobs."""
from celery import Celery
from celery.schedules import crontab
from flask import Flask


def make_celery(app: Flask) -> Celery:
    celery = Celery(
        app.import_name,
        broker=app.config["CELERY_BROKER_URL"],
        backend=app.config["CELERY_RESULT_BACKEND"],
        include=["app.tasks"],
    )
    celery.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        beat_schedule_filename=app.config.get("CELERY_BEAT_SCHEDULE_FILENAME", "/tmp/celerybeat-schedule"),
        beat_schedule={
            "ensure-salon-daily-qrs": {"task": "app.tasks.rotate_daily_qrs", "schedule": 60.0},
            "expire-rewards": {"task": "app.tasks.expire_rewards", "schedule": 300.0},
            "salon-campaigns": {"task": "app.growth.send_campaigns", "schedule": 3600.0},
            "monthly-salon-digest": {
                "task": "app.tasks.send_monthly_digest",
                "schedule": crontab(day_of_month="1", hour="4", minute="0"),
            },
            "cleanup-idempotency-keys": {"task": "app.tasks.cleanup_idempotency_keys", "schedule": 86400.0},
        },
    )

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = ContextTask
    return celery
