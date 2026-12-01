import os

from celery import Celery
from celery.schedules import crontab

app = Celery(
    "market_service",
    broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
    include=["market_service.tasks"],
)

app.conf.update(
    timezone="Asia/Shanghai",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
    beat_scheduler="redbeat.RedBeatScheduler",
    redbeat_redis_url=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
    redbeat_lock_key="tzagent:market:celery-beat-lock",
    redbeat_lock_timeout=30,
    beat_max_loop_interval=5,
    beat_schedule={
        "collect-stock-universe": {
            "task": "market_service.tasks.collect_stock_universe",
            "schedule": float(os.getenv("MARKET_STOCK_REFRESH_SECONDS", "60")),
        },
        "collect-fund-nav-universe": {
            "task": "market_service.tasks.collect_fund_nav_universe",
            "schedule": crontab(
                hour=int(os.getenv("MARKET_FUND_REFRESH_HOUR", "20")),
                minute=int(os.getenv("MARKET_FUND_REFRESH_MINUTE", "0")),
                day_of_week="1-5",
            ),
        },
    },
)
