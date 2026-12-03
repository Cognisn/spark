# Managed plans (administrator guide)

If your organisation's Spark server is hosted by a provider, it may come with one
**managed Amazon Bedrock connection**: your provider sets it up, and you pay for it as a
monthly plan in Australian or US dollars. This page is for your Spark administrators. It
explains what the plan is, how to see where you stand, what happens when it is used up,
and what stays in your hands. Operators who deploy such a server want the [operator
guide](deployment/managed-plans.md).

A self-hosted Spark has no managed connection and none of this applies. Personal mode
never has one.

## What you get

- A connection to Amazon Bedrock, marked **Managed by your provider** on **Administration
  > Connections**. Its credentials, Region, residency and processing are set by your
  provider. You cannot edit, re-Region or delete it, and neither can anyone else in
  Spark.
- A monthly **plan** in AUD or USD for that connection only. Each call on it is priced in
  the plan's currency from the call's token counts and your provider's rates, and counted
  against the plan.
- Other connections (your own keys, other services) are not part of the plan and are never
  stopped by it.

The plan month is the **calendar month in Sydney**: it turns at 00:00 Sydney time on the
1st, whatever time zone you are in. Credit allowances keep the UTC month (see
[Metering](metering.md)), so the two can turn at different moments.

## What stays yours

Your administrators keep, on the managed connection:

- its name and whether it is enabled;
- which of its models are enabled;
- its [metering](metering.md): weights, tier multipliers and the credit allowances of
  roles and users, and its assignments to roles.

Your provider sets default metering once, from the rates, so a credit tracks what the
plan is charged; change it as you like, it is never overwritten.

The plan and your credit allowances are **independent**. A credit allowance limits what a
person may use; the plan limits what your organisation may use on the connection. The
allowances may add up to more than the plan, and either can stop a request.

## Seeing the plan

On **Administration > Connections**, the managed connection has a **Plan** button
(administrators only). It opens a dialog showing:

| Row | Meaning |
|---|---|
| Plan month | The month, for example `2026-03` |
| Plan | The plan amount and currency |
| Top-up | One row for each top-up for this month, by its reference |
| Total | The plan plus top-ups |
| Used | What has been used, in the plan's currency, and as a percentage of the total |
| Remaining | What is left |
| Calls not yet priced | Shown only if some calls could not be priced yet; they are priced when the plan can be read |
| Resets | The date of the next 00:00 Sydney time |
| Rates locked | When this month's rates were fixed |
| Plan last read | When Spark last read your provider's plan documents |
| Last refused read | Shown when the last read was refused, with the reason code |

Rates are fixed for the whole month, from the first day: a rate change your provider makes
mid-month starts next month. A top-up for the current month counts as soon as Spark reads
it. A plan change starts next month.

The same information is available to administrators at `GET /api/connections/{id}/plan`.

If the dialog says your provider's plan has not been read yet, new requests on the
connection are refused until it has been (Spark fails closed). Ask your provider if it
persists.

## When the plan is used up

At 100% of the plan and top-ups, **new requests on the managed connection are
refused**. A turn that is already running finishes, so you can go a little over. The person
asking sees:

> Your organisation's plan for Bedrock is used up for March 2026 (500 of 500 AUD). New
> requests on Bedrock are refused until it resets at 00:00 Sydney time on 1 April 2026, or
> until your administrator arranges a top-up.

Each refusal is audited (`spark.usage.refused`). Anyone with another connection assigned
can carry on with it.

If your provider's backstop on the AWS account cuts Bedrock off, people see "Bedrock has
been suspended by your provider. Ask your administrator to contact your provider." Contact
your provider; it is not something to change in Spark.

## Alerts

> Stub: completed once the alerts work has merged.

## Asking for a top-up or a plan change

> Stub: completed once the plan requests work has merged.

## What you cannot change

The deployment can also take other settings out of your hands (for example mail
delivery). Those settings are left out of the Administration pages and show "Managed by
your provider", and an attempt to change one through the API is refused with
`403 {"detail": "managed by your provider"}` and audited. Your provider can change them
for you.
