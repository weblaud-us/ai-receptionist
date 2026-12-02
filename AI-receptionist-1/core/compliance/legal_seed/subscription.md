# Subscription and billing policy

> Seed text for the platform's Legal documents editor. Edit it there, not here. Values in double
> braces are filled in from the server's settings when the document is first created.

This policy explains how subscriptions to LaudLine work: what you pay, when you are charged, and how
to cancel. It forms part of our [Terms of Service](/legal/terms). LaudLine is provided by
**{{LEGAL_ENTITY_NAME}}** to dental practices (businesses), not to consumers.

## 1. Plans

| Plan | Australia (AUD, per month) | United Kingdom (GBP, per month) | Ireland (EUR, per month) | Included call minutes | One-time onboarding fee |
|---|---|---|---|---|---|
{{PLAN_ROWS}}

Prices exclude GST or VAT, which we add where we are required to. Minutes above your plan's included
minutes are charged at {{OVERAGE}} per minute, billed in arrears at the end of each billing period.
Call minutes are measured per call.

You can pay monthly, or yearly for the price of {{ANNUAL_MONTHS}} months. The plan, price and
included minutes that apply to you are the ones shown when you subscribe.

## 2. The {{TRIAL_DAYS}}-day pilot

- A new practice can start with a **{{TRIAL_DAYS}}-day pilot**, including its first **{{TRIAL_MINUTES}} minutes** of calls,
  whichever runs out first. One pilot per practice.
- A payment card is required to start. The monthly plan starts on day {{TRIAL_DAYS_PLUS_ONE}} unless you cancel before then.
- If you cancel during the pilot, the monthly fee is never charged.
- The one-time onboarding fee is charged when you subscribe, including at the start of a pilot.
  [Decide and state whether the onboarding fee is refunded if a practice cancels during the pilot.]

## 3. Billing

- Subscriptions are billed in advance through Stripe, monthly or yearly, on the same date each period.
  Card details are held by Stripe, not by us.
- Invoices and receipts are e-mailed to the billing contact and are available from **Plan & billing** in your dashboard.
- If a payment fails we retry it and tell you. If an invoice stays unpaid for {{PAST_DUE_SUSPEND_DAYS}} days we may pause
  the service. While it is paused, calls are forwarded to your practice's own number when one is set,
  or callers are asked to call back. Callers are never left in silence.

## 4. Changing plan

You can move to another plan from **Plan & billing** at any time.
[Check how the Stripe billing portal is set up for plan changes (charged pro rata straight away, or from the next period) and say so here.]

## 5. Price changes

We give you at least 30 days' notice by e-mail before a price change affects your subscription. If
you don't want the new price you can cancel before it takes effect.

## 6. Cancelling

- Cancel at any time from **Plan & billing** in your dashboard. The cancellation takes effect at the end of
  the period you have already paid for, and the assistant keeps answering until then.
- After cancellation we keep your data for {{CANCEL_RETENTION_DAYS}} days, so you can export it or come back, and then delete it.
- Remember to switch call forwarding on your phone line back to your front desk.

## 7. Refunds

Fees already paid are not refunded, except where these terms or the law say otherwise. Nothing in this
policy limits rights you have under the law that applies to your practice, including the Australian
Consumer Law in Australia.

## 8. Contact

Questions about billing: {{SUPPORT_EMAIL}}.
