# Payments

Two methods: **Razorpay** (online) and **cash on delivery**. Online payment appears at checkout only
when the three Razorpay variables are set.

> Razorpay behaviour has been tested only with substituted provider responses. It has **not** been
> run against a Razorpay account. Complete the checklist below in test mode before going live.

## Setup

1. In the Razorpay dashboard (test mode first) create API keys.
2. Add a webhook to `https://<your-domain>/payments/webhooks/razorpay/` with its own secret and
   these events: `payment.authorized`, `payment.captured`, `payment.failed`, `order.paid`,
   `refund.processed`, `refund.failed`.
3. Put `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET` in the server
   environment file and restart the web and worker services.
4. **Replace the old keys.** The earlier application stored the key secret in its database, so
   generate new keys and revoke the old ones.

## Online payment flow

1. Checkout creates the order and reserves stock. The server creates the Razorpay order for the
   server calculated amount.
2. The customer pays in Razorpay Checkout.
3. The browser return is accepted only if the signature over `order_id|payment_id` verifies. The
   platform then asks Razorpay for the payment and compares order id, amount and currency, and
   captures it if only authorised. Nothing else the browser sends is used.
4. The signed webhook does the same independently. It is verified over the raw body, de-duplicated
   by `X-Razorpay-Event-Id`, and checks amount, currency and capture status.
5. Every 15 minutes pending attempts are checked with Razorpay.

All three paths end in one function that locks the transaction, so a payment is applied once.

## Money that does not fit the order

Recorded and flagged **needs refund**, and it earns no commission: a second successful payment, an
amount different from the order total, a payment for a closed order, or lost token reservation.
Staff see the flag under the order's **Payments and refunds** screen. A captured payment whose
stock has gone leaves the order "paid, unfulfilled" for staff to restock or refund.

## Cash on delivery

The order is unpaid until staff choose **Record cash collected on delivery** (available once the
order is delivered) and enter the courier remittance or receipt reference. Commission is calculated
then. Delivery status comes from India Post; an order that gets no courier updates cannot currently
be marked delivered in the portal.

## Refunds

Order, **Payments and refunds**, **Refund**.

| Method | Behaviour |
|---|---|
| Back through Razorpay | Sent to Razorpay; counts once Razorpay reports it processed. If sending fails it can be retried; an earlier submission with the same reference is reused. |
| Already paid by bank, UPI or cash | Needs the reference; counts immediately. |

The total can never exceed the money captured. A processed refund updates payment state, returns
stock if asked and returns tokens. Earnings are never reversed: all sales are final, and refunds exist
only for payment errors.

## Test mode checklist

- [ ] Successful card and UPI payments confirm the order once
- [ ] Closing the browser after paying: webhook confirms it
- [ ] Failed payment releases stock
- [ ] Webhook replay from the Razorpay dashboard changes nothing
- [ ] Wrong webhook secret is rejected with status 400
- [ ] Full and partial refunds reach "processed" and leave earnings unchanged
- [ ] Auto capture setting behaves as expected
- [ ] `python manage.py reconcile` passes and Razorpay settlement totals match the order totals

## Reconciliation with the bank

The platform reconciles its own ledgers. Matching Razorpay settlements and bank statements against
orders is a manual finance task.
