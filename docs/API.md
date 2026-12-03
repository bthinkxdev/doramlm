# API (`/api/v1/`)

JSON over HTTPS, authenticated by the Django session cookie. Every `POST` and `DELETE` needs the
`X-CSRFToken` header, including sign-in and registration. The API serves the portal's own pages;
there are no API keys or tokens for third parties.

## Conventions

**Errors** always look like this:

```json
{"error": {"code": "below_minimum", "message": "The minimum withdrawal is ₹100.00.",
           "request_id": "…", "fields": {"amount": ["…"]}}}
```

| Status | Meaning |
|---|---|
| 400 | Invalid input or a business rule refused it |
| 401 | Wrong sign-in details |
| 403 | Not signed in, not permitted, or CSRF failure |
| 404 | Not found, or not yours |
| 409 | Conflict: `insufficient_funds`, `insufficient_tokens`, `position_taken`, `invalid_transition`, `key_reused` |
| 429 | Rate limit |
| 500 | Unexpected error (no internal detail is returned) |

**Pagination:** `?page=2&page_size=50` (default 20, maximum 100). Response:
`{"count": 0, "next": null, "previous": null, "results": []}`.

**Money:** network amounts are `{"paise": 12345, "display": "₹123.45"}`. Order and product prices
are rupee strings. Amounts you send are rupees with at most two decimals.

**Rate limits:** anonymous 60 per minute, signed in 240, sensitive endpoints (marked †) 20.

## Sign-in and registration

| Method and path | Who | Body / notes |
|---|---|---|
| `POST auth/login/` † | Anyone | `identifier`, `password`. |
| `POST auth/logout/` | Signed in | 204 |
| `GET auth/me/` | Signed in | Username, staff flag, member profile or null |
| `POST members/register/` † | Anyone | `sponsor_code`, `full_name`, `mobile`, `accept_agreement`, `preference` (auto, left, right); new visitors also `email`, `username`, `password`. A signed-in shopper is upgraded. 201. |

## Member (signed in member whose membership is not terminated)

| Method and path | Notes |
|---|---|
| `GET members/me/` | Profile, sponsor (id and short name), team counts |
| `POST members/me/add/` † | Add a member to your own team: `full_name`, `mobile`, `email`, `username`, `password`, `accept_agreement`, optional `sponsor_code` (default: you; must be you or in your team), `parent_code` and `side` (L or R). A single free side is chosen automatically; both free needs `side`. A position outside your team is refused. |
| `GET members/me/placement-slots/` | Vacant positions you may choose from: `?sponsor=` (default you; must be in your team) and `?q=` (name or member ID). At most 20, nearest first, with `free` sides and short names. |
| `POST members/me/kyc/` † | Multipart: `document_type` (pan, aadhaar, passport, voter_id, driving_licence), `number`, `document` (PDF, JPG, PNG, 5 MB) |
| `POST members/me/verify-email/` † | Sends the verification link |
| `GET referrals/` | Direct referrals |
| `GET genealogy/sponsor/` | Sponsor team. Filters `level`, `activated=yes|no`, `member_id` |
| `GET binary/tree/` | `member` (yourself or someone below you), `depth` 1 to 7 (at most 127 members); the reply also gives `height`, the real number of levels below that member |
| `GET binary/descendants/` | Paged placement team. Filters `row`, `side=L|R` |
| `GET qualifications/rows/` | Progress and rewards under the active plan |
| `GET compensation/commissions/` | Filter `kind=referral|binary|row|joining|pair` |
| `GET wallets/cash/` | Available, pending, reserved, recoverable and totals |
| `GET wallets/cash/statement/` | Ledger lines with running balance |
| `GET wallets/tokens/`, `GET wallets/tokens/statement/` | Token balance and history |
| `GET payouts/` | Your withdrawals |
| `POST payouts/` † | `amount`, `bank_account`, `idempotency_key` (any unique string up to 64 characters; repeating it returns the same request) |
| `GET payouts/quote/?amount=500` | Fee, tax withheld and net |
| `POST payouts/{id}/cancel/` | Only while status is `requested` |
| `GET`, `POST payouts/bank-accounts/` † | `holder_name`, `bank_name`, `account_number`, `ifsc`. Responses are masked. |
| `POST` or `DELETE payouts/bank-accounts/{id}/remove/` | Refused while a withdrawal uses it |

## Store, notices and support

| Method and path | Who | Notes |
|---|---|---|
| `GET products/` | Anyone | `q`, `category` (slug). Purchase prices are never returned. |
| `GET orders/`, `GET orders/{id}/` | Signed in | Own orders only |
| `GET notifications/`, `POST notifications/read/` | Signed in | `id` optional; without it all are marked read |
| `GET`, `POST support/tickets/` † | Signed in | `subject`, `category` (order, payment, wallet, network, grievance, other), `body` |
| `GET support/tickets/{id}/` | Owner | With messages |
| `POST support/tickets/{id}/reply/` † | Owner | `body` |

## Administration (staff with the permission)

| Method and path | Permission |
|---|---|
| `GET admin/members/?q=` | `members_view` |
| `GET admin/binary/tree/?member=&depth=` | `members_view` |
| `GET admin/reports/summary/` | `reports_view` |
| `GET admin/audit/?action=` | `audit_view` |

Changes by staff are made in the administrator portal, not through the API.

## Payment webhook (outside `/api/v1/`)

`POST /payments/webhooks/razorpay/`, authenticated only by `X-Razorpay-Signature`. See
[PAYMENTS.md](PAYMENTS.md).
