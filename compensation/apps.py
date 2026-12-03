from django.apps import AppConfig


class CompensationConfig(AppConfig):
    name = "compensation"
    verbose_name = "Compensation"

    def ready(self) -> None:
        from compensation import handlers  # noqa: F401  registers outbox subscribers
        from compensation.models import BinaryVolumeEntry
        from compensation.services.pairs import pair_move_guard
        from network.services import register_move_guard

        def volume_guard(member_ids: list[int]) -> str | None:
            if BinaryVolumeEntry.objects.filter(source_member_id__in=member_ids).exists():
                return "Business volume has already been booked from this branch, so it cannot be moved."
            return None

        register_move_guard(volume_guard)
        register_move_guard(pair_move_guard)
