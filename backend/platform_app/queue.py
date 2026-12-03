import os

from celery import Celery

from .worker import tick_once

app = Celery("workspace", broker=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"))
app.conf.update(
    broker_connection_timeout=2,
    task_acks_late=True,
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    beat_schedule={"workspace-poll": {"task": "workspace.tick", "schedule": 1.0}},
)


@app.task(name="workspace.tick")
def tick():
    # Pick up work unlocked by a completed step without waiting for the next beat.
    for completed in range(4):
        if not tick_once():
            return completed > 0
    return True
