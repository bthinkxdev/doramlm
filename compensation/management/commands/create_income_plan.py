"""Create the joining bonus, pair income and repurchase referral plan as a draft."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from compensation.models import CompensationPlan, ReferralSettlement
from compensation.services import plans
from core.exceptions import BusinessError

CODE = "income-plan"

# Percent of the purchase, by how many levels the buyer is below the earner.
REPURCHASE_LEVELS = [(1, 500), (2, 400), (3, 300), (4, 200), (5, 100)]


class Command(BaseCommand):
    help = (
        "Create the income plan as a DRAFT: Rs 100 joining bonus, Rs 100 per pair (50 pairs a Monday), and "
        "5/4/3/2/1% repurchase referral paid monthly. It is not activated: that needs written legal approval."
    )

    def add_arguments(self, parser):
        parser.add_argument("username", help="The staff account that will own the draft.")

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(username=options["username"], is_staff=True).first()
        if actor is None:
            raise CommandError("No staff account with that username.")
        if CompensationPlan.objects.filter(code=CODE).exists():
            raise CommandError(f"The plan '{CODE}' already exists. Copy its latest version into a new draft instead.")
        try:
            version = plans.create_plan(
                code=CODE,
                name="Income plan",
                description="Joining bonus, row-based pair income and repurchase referral commission.",
                actor=actor,
            )
            plans.update_settings(
                version,
                {
                    "commission_holding_days": 0,
                    "referral_enabled": True,
                    "referral_max_total_bps": sum(rate for _, rate in REPURCHASE_LEVELS),
                    "referral_repurchase_only": True,
                    "referral_settlement": ReferralSettlement.MONTHLY,
                    "retail_referrer_is_level_one": False,
                    "joining_enabled": True,
                    "joining_bonus_paise": 10_000,
                    "pair_enabled": True,
                    "pair_rate_paise": 10_000,
                    "pair_weekly_cap": 50,
                },
                actor=actor,
            )
            plans.replace_rules(
                version,
                referral=[{"level": level, "rate_bps": rate} for level, rate in REPURCHASE_LEVELS],
                actor=actor,
            )
        except BusinessError as exc:
            raise CommandError(exc.message) from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"Created {version} as a draft. Review it in the administrator portal under Compensation, "
                "then submit, approve and activate it once the written legal approval is recorded."
            )
        )
