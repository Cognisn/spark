# Managed plan rates

A SPARK instance hosted by Cognisn can offer one **managed Amazon Bedrock connection**,
sold as a monthly plan in AUD or USD. SPARK works out what each call on that connection
costs in the plan's currency, from the call's token counts and Cognisn's rates. This page
describes the two rate documents, the cost formula, the monthly lock and the settings.

Nothing on this page applies to a self-hosted instance: unless the three `plans.*`
settings are set, SPARK reads no plan document and prices nothing in a plan currency.

Operators: see [Managed Bedrock plans](deployment/managed-plans.md) for the deployment
side; administrators: [Managed plans](managed-plans.md).

Every value on this page is made up. The model ids name no real model, the prices are no
provider's price list, and the account ids are AWS's documentation examples.

## The two documents

Cognisn keeps both documents in Secrets Manager, in its shared account, written by the
spark-plans pipeline. Each is a JSON object. Every amount, price and rate is a **decimal
string** (`"2.5"`), never a JSON number, so no value passes through floating point. A
document with any other `schema_version` than `1`, an unknown field, or a value that is
not a plain decimal string is refused.

The JSON Schema files spark-plans validates against are in [`schemas/`](schemas/):

- [`spark-plans-rates.v1.json`](schemas/spark-plans-rates.v1.json), the shared rate
  document;
- [`spark-plans-client.v1.json`](schemas/spark-plans-client.v1.json), a client document.

A schema cannot say that a price key appears only once; SPARK's own check can, and it
prints a reason code and field names, never a value:

```text
python -m spark.plans.schema check rates.json clients/c01.json
python -m spark.plans.schema export docs/schemas
```

### The shared rate document

```json
{
  "schema_version": 1,
  "kind": "spark-plans-rates",
  "effective_from": "2026-03-01",
  "usd_aud": "1.5",
  "buffer": "0.05",
  "margin": "0.2",
  "prices": [
    {"model": "example.model-a-v1:0", "profile": "in_region", "region": "ap-southeast-2",
     "input": "2.5", "output": "12.5", "cache_read": "0.25", "cache_write": "3.125"},
    {"model": "example.model-a-v1:0", "profile": "geographic", "region": "ap-southeast-2",
     "input": "2.75", "output": "13.75", "cache_read": "0.25", "cache_write": "3.125"}
  ],
  "catalogue": {
    "plans": [{"id": "starter-aud", "name": "Starter", "currency": "AUD", "amount": "500"}],
    "top_ups": [{"id": "topup-100-aud", "currency": "AUD", "amount": "100"}]
  }
}
```

| Field | Meaning |
|---|---|
| `effective_from` | The date (in Sydney) from which the document applies. A document read before its date is held as the **pending** copy until then. |
| `usd_aud` | Australian dollars per US dollar. |
| `buffer` | The exchange buffer, as a fraction (`0.05` is 5%). AUD plans only. |
| `margin` | Cognisn's margin, as a fraction (`0.2` is 20%). |
| `prices` | AWS's USD price per **million** tokens, for each **price key**: the model's base id (no inference profile prefix), the profile type (`in_region`, `geographic` or `global`) and the calling Region. Each key appears once. |
| `catalogue` | The standard plans and top-ups a client administrator may ask for, each with an id unique in the catalogue. |
| `large_changes_confirmed` | Optional. See [Validation](#validation). |

### A client document

```json
{
  "schema_version": 1,
  "kind": "spark-plans-client",
  "client_id": "c01",
  "effective_from": "2026-03-01",
  "plan": {"currency": "AUD", "amount": "500"},
  "top_ups": {"2026-03": [{"amount": "100", "reference": "PR-12"}]},
  "negotiated": [
    {"id": "c01-special", "name": "Special", "kind": "plan", "currency": "AUD", "amount": "750"}
  ],
  "hidden": ["team-aud"],
  "overrides": {"margin": "0.1", "prices": []}
}
```

| Field | Meaning |
|---|---|
| `client_id` | Must equal the instance's `plans.client_id`. |
| `plan` | The plan's monthly amount and currency (`AUD` or `USD`). |
| `top_ups` | Top-ups by plan month (`YYYY-MM`). |
| `negotiated` | Options offered to this client only; their ids may not reuse a catalogue id. |
| `hidden` | Catalogue options this client is not offered. |
| `overrides` | A `margin`, a `buffer` or whole price entries that **replace** the shared values for this client. A price entry replaces the entry with the same key; other keys keep the shared prices. |

## The cost of a call

A call's price key comes from its model id and the managed connection's Region:

| Model id | Profile type | Price key |
|---|---|---|
| `example.model-a-v1:0` | in-Region | (`example.model-a-v1:0`, `in_region`, connection Region) |
| `au.example.model-a-v1:0` (any geographic prefix: `au.`, `apac.`, `us.` and so on) | geographic | (`example.model-a-v1:0`, `geographic`, connection Region) |
| `global.example.model-a-v1:0` | global | (`example.model-a-v1:0`, `global`, connection Region) |

The cost, with the client's overrides applied:

```text
usd_cost  = (input x input price + output x output price
             + cache read x cache read price + cache write x cache write price) / 1,000,000
USD plan:  plan_cost = usd_cost x (1 + margin)
AUD plan:  plan_cost = usd_cost x (1 + margin) x usd_aud x (1 + buffer)
```

The arithmetic is exact decimal arithmetic. The plan cost is rounded **once**, half up,
to six decimal places, and kept as whole millionths of the plan currency. The USD cost is
kept exactly as well.

### A worked example

A call to `au.example.model-a-v1:0` from `ap-southeast-2` with 1,000 input, 500 output,
2,000 cache read and 400 cache write tokens, priced with the shared document above:

```text
usd_cost  = (1,000 x 2.75 + 500 x 13.75 + 2,000 x 0.25 + 400 x 3.125) / 1,000,000
          = (2,750 + 6,875 + 500 + 1,250) / 1,000,000
          = 0.011375 USD
AUD plan:  0.011375 x 1.2 x 1.5 x 1.05 = 0.02149875, rounded to 0.021499 AUD
USD plan:  0.011375 x 1.2             = 0.01365 USD
```

### A call with no price

A call whose price key has no price is **never refused**. It is priced at the highest
price of each token type among the document's entries for the same model, or, for a model
the document does not name, the highest of each type in the whole document. The cost is
marked estimated, and the gap is reported once a day for each price key: a warning in
SPARK's log and a `spark.plans.price_missing` audit event naming the key.

### The inverse: a plan amount's AWS cost

The AWS cost a plan amount stands for (the figure each client's AWS Budget backstop is
built from) is:

```text
USD:  aws_cost = amount / (1 + margin)
AUD:  aws_cost = amount / ((1 + margin) x usd_aud x (1 + buffer))
```

It is truncated to six places, so it never overstates the AWS figure. A Starter AUD plan
of 500 with the rates above stands for 500 / 1.89 = 264.550264 USD.

## The monthly lock

A **plan month** is the calendar month in Australia/Sydney, for every client. It turns
at midnight in Sydney, ten or eleven hours before the UTC month does. (Credit allowances
keep the UTC month; see [Metering](metering.md).)

The rates, the plan amount and the currency in force on the first day of a plan month
apply for the whole month. The first time SPARK needs a month's rates it writes them to
its database (`plan_month_locks`), once; every later call, in any process, uses that
lock, whatever is read afterwards. A document whose `effective_from` is on or before the
first day of the month is in force; a pending copy whose date has come counts.

Top-ups are not locked: a top-up for the current month counts as soon as it is read. A
plan change takes effect from the next month's lock.

## Reading and validation

Only the active worker (`spark worker`) reads the documents (and `spark bootstrap` reads
them once, to set the managed connection's default metering), with the task role's
credentials, by each secret's full ARN, in the ARN's own Region. It reads:

- when it starts, or takes over as the active worker;
- once a day after that;
- every five minutes while SPARK has asked for an early read (a request is pending, or
  the plan is at 100%), until that request ends.

Web replicas never call Secrets Manager. They read the last good copies from the
database, and keep what they read for a minute.

### Validation

Both documents are validated together; if either fails, nothing is replaced and the last
good copies stay in use. A read must:

- match its schema and `kind`, with `schema_version` 1;
- name this instance's client;
- stay within absolute bounds: input and output prices above zero, every price below
  1,000 USD per million tokens, the margin from 0 to 5, the buffer from 0 to 1, and
  `usd_aud` from 0.5 to 5;
- price every model enabled on the managed connection exactly;
- move no rate or price beyond twice or half its last good value. A value that was zero
  may take any value within the bounds; a value that becomes zero is a large change. To
  make a larger change on purpose, set `large_changes_confirmed` to the document's own
  `effective_from`. The plan amount and top-ups are not compared.

A refused read, or Secrets Manager refusing or being unreachable, is logged once and
audited once (`spark.plans.read_failed`, with the document's kind and a reason code)
until a read succeeds. Neither the documents nor any value in them is ever logged or
audited.

## Settings

Three start-up settings, in konfig's start-up configuration (or `SPARK__PLANS__...`
environment variables). They are never stored in the database and never shown on a page;
a hosted instance's deployment sets them, and nobody in Spark can change them.

| Setting | Meaning |
|---|---|
| `plans.rates_secret_arn` | The full ARN of the shared rate secret, for example `arn:aws:secretsmanager:ap-southeast-2:111122223333:secret:example/plans/rates-AbCdEf`. |
| `plans.client_secret_arn` | The full ARN of this client's secret. |
| `plans.client_id` | The client id the client document must carry. |

All three are set, or none. A secret in another account can only be read by its full ARN,
and is read in the ARN's own Region, so there is no Region setting. The task role needs
`secretsmanager:GetSecretValue` on both secrets and `kms:Decrypt` on the customer managed
key they are encrypted with (the AWS managed `aws/secretsmanager` key cannot be used
across accounts).
