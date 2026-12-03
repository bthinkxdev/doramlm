from django.urls import path

from portal import views as v

app_name = "portal"

urlpatterns = [
    path("", v.home, name="home"),
    path("join/", v.join, name="join"),
    path("network/", v.network_view, name="network"),
    path("network/export/", v.network_export, name="network-export"),
    path("referrals/", v.referrals, name="referrals"),
    path("tree/", v.tree, name="tree"),
    path("rows/", v.rows_view, name="rows"),
    path("pairs/", v.pairs, name="pairs"),
    path("earnings/", v.earnings, name="earnings"),
    path("earnings/export/", v.earnings_export, name="earnings-export"),
    path("wallet/", v.wallet, name="wallet"),
    path("withdrawals/", v.payout_history, name="payouts"),
    path("profile/", v.profile, name="profile"),
    path("notifications/", v.notifications, name="notifications"),
    path("support/", v.support_list, name="support"),
    path("support/<int:ticket_id>/", v.ticket, name="ticket"),
]
