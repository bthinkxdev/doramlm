from celery import shared_task

from tokens import services


@shared_task(name="tokens.tasks.expire_tokens")
def expire_tokens() -> int:
    return services.expire_due()
