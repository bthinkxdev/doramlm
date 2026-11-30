from django.apps import AppConfig


class IndiaPostConfig(AppConfig):
    name = "indiapost"
    verbose_name = "India Post"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from indiapost.tasks import create_indiapost_shipment_for_order
        from orders.plugins import order_confirmed_registry

        def book_with_india_post(order):
            """Queued after the confirmation commits, so the courier call holds no transaction."""
            if order.get_delivery_partner() == "indiapost":
                create_indiapost_shipment_for_order.delay(order_id=order.pk)

        order_confirmed_registry.register(book_with_india_post)
