"""Administrative permissions and the roles that bundle them. Enforced server side everywhere."""

PERMISSIONS: dict[str, str] = {
    "store_manage": "Manage products, content and marketing",
    "orders_manage": "Manage orders, fulfilment and returns",
    "refunds_create": "Create and record refunds",
    "payments_view": "View payments and webhooks",
    "customers_view": "View customers and enquiries",
    "reports_view": "View business reports",
    "settings_manage": "Change store settings",
    "members_view": "View members and the network",
    "members_manage": "Register, activate and suspend members",
    "network_manage": "Correct binary placement",
    "kyc_review": "Review identity documents and bank accounts",
    "compensation_view": "View plans and commissions",
    "compensation_manage": "Edit draft compensation plans",
    "compensation_approve": "Approve and activate compensation plans",
    "wallets_view": "View wallets and ledgers",
    "wallets_adjust": "Adjust wallet balances",
    "payouts_review": "Review withdrawals",
    "payouts_settle": "Record withdrawal settlements",
    "support_manage": "Answer support requests and send announcements",
    "audit_view": "View audit trail and system events",
    "system_manage": "Run reconciliation and retry background work",
    "staff_manage": "Manage staff accounts and roles",
}

_STORE = {
    "store_manage",
    "orders_manage",
    "refunds_create",
    "payments_view",
    "customers_view",
    "reports_view",
    "settings_manage",
    "support_manage",
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "SuperAdmin": set(PERMISSIONS),
    "StoreAdmin": _STORE,
    "FinanceAdmin": {
        "payments_view",
        "refunds_create",
        "reports_view",
        "members_view",
        "compensation_view",
        "wallets_view",
        "wallets_adjust",
        "payouts_review",
        "payouts_settle",
        "audit_view",
        "system_manage",
    },
    "ComplianceOfficer": {"members_view", "kyc_review", "compensation_view", "wallets_view", "audit_view"},
    "NetworkAdmin": {
        "members_view",
        "members_manage",
        "network_manage",
        "compensation_view",
        "compensation_manage",
    },
    "SupportAgent": {"members_view", "customers_view", "support_manage"},
}
