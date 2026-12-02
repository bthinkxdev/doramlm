from django.urls import path

from api import views as v

app_name = "api"

urlpatterns = [
    path("auth/login/", v.auth_login, name="login"),
    path("auth/logout/", v.auth_logout, name="logout"),
    path("auth/me/", v.auth_me, name="me"),
    path("members/register/", v.member_register, name="register"),
    path("members/me/", v.member_me, name="member"),
    path("members/me/kyc/", v.member_kyc, name="kyc"),
    path("members/me/photo/", v.member_photo, name="photo"),
    path("members/me/photo/remove/", v.member_photo_remove, name="photo-remove"),
    path("members/me/verify-email/", v.member_send_verification, name="send-verification"),
    path("referrals/", v.referrals, name="referrals"),
    path("genealogy/sponsor/", v.sponsor_genealogy, name="sponsor-genealogy"),
    path("binary/tree/", v.binary_tree, name="binary-tree"),
    path("binary/descendants/", v.binary_descendants, name="binary-descendants"),
    path("qualifications/rows/", v.row_progress, name="rows"),
    path("compensation/commissions/", v.commission_list, name="commissions"),
    path("wallets/cash/", v.cash_wallet, name="cash-wallet"),
    path("wallets/cash/statement/", v.cash_statement, name="cash-statement"),
    path("wallets/tokens/", v.token_wallet, name="token-wallet"),
    path("wallets/tokens/statement/", v.token_statement, name="token-statement"),
    path("payouts/", v.payout_list, name="payouts"),
    path("payouts/quote/", v.payout_quote, name="payout-quote"),
    path("payouts/<int:payout_id>/cancel/", v.payout_cancel, name="payout-cancel"),
    path("payouts/bank-accounts/", v.bank_accounts, name="bank-accounts"),
    path("payouts/bank-accounts/<int:account_id>/remove/", v.bank_account_remove, name="bank-account-remove"),
    path("products/", v.product_list, name="products"),
    path("orders/", v.order_list, name="orders"),
    path("orders/<int:order_id>/", v.order_detail, name="order"),
    path("notifications/", v.notification_list, name="notifications"),
    path("notifications/read/", v.notification_read, name="notifications-read"),
    path("support/tickets/", v.ticket_list, name="tickets"),
    path("support/tickets/<int:ticket_id>/", v.ticket_detail, name="ticket"),
    path("support/tickets/<int:ticket_id>/reply/", v.ticket_reply, name="ticket-reply"),
    path("admin/members/", v.admin_members, name="admin-members"),
    path("admin/binary/tree/", v.admin_binary_tree, name="admin-binary-tree"),
    path("admin/reports/summary/", v.admin_summary, name="admin-summary"),
    path("admin/audit/", v.admin_audit, name="admin-audit"),
]
