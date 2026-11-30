from celery import shared_task

from events import services


@shared_task(name="events.tasks.process_event", ignore_result=True)
def process_event_task(event_id: int) -> bool:
    return services.process_event(event_id)


@shared_task(name="events.tasks.process_pending")
def process_pending() -> int:
    return services.process_pending()
