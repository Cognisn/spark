# Managed Bedrock plans (operator guide)

A provider that hosts Spark for clients can offer each client one **managed Amazon
Bedrock connection**, sold as a monthly plan in AUD or USD. Spark prices every call on
that connection in the plan's currency, shows the client its standing, stops new
requests when the plan is used up, and refuses to let anyone in Spark change the
connection's credentials or Region. This page is for the operator who deploys such an
instance. The client's administrators have their own guide: [Managed
plans](../managed-plans.md). The rate and plan documents are described in [Managed plan
rates](../managed-plans-rates.md).

Nothing here applies to a self-hosted instance. Unless `bootstrap.bedrock.managed` is
set, Spark prices nothing in a plan currency, locks nothing and stops nothing.

Every account id, ARN and name on this page is made up (AWS's documentation account
`111122223333`, example ARNs and the generic task role name `COG-SparkTask`).

## What the deployment provides

Server mode only. A managed instance is the [AWS deployment](aws.md) plus:

| Piece | Set by | Described in |
|---|---|---|
| The keys the deployment owns, hidden from every page | `deployment.locked_keys` | [Deployment-locked settings](#deployment-locked-settings) |
| Where the plan documents are | `plans.rates_secret_arn`, `plans.client_secret_arn`, `plans.client_id` | [The plan settings](#the-plan-settings) |
| The managed connection | `bootstrap.bedrock.managed` and the Bedrock bootstrap settings | [The managed connection](#the-managed-connection) |
| System mail through Amazon SES | `mail.transport` and `mail.ses.*` | [The SES sending role](#the-ses-sending-role) |
| What the AWS accounts must allow | IAM, a key policy, a secret policy, a budget action | [What the AWS side provides](#what-the-aws-side-provides) |

These are all start-up values in konfig's start-up configuration (`config.yaml`, the AWS
settings document, or `SPARK__...` environment variables). None is stored in the
database.

## Deployment-locked settings

A managed instance lists the instance settings it owns in `deployment.locked_keys`, so
that nobody in Spark, administrators included, can see or change them. Each entry is an
exact instance setting key or a group prefix ending in `.*`. The full rules (where locked
values come from, the start-up checks, what people see and the 403 answer) are in
[Configuration](../configuration.md#settings-managed-by-the-deployment-server-mode).

For a managed instance, lock the mail transport:

```yaml
deployment:
  locked_keys:
    - mail.transport
    - mail.ses.*
```

or `SPARK__DEPLOYMENT__LOCKED_KEYS=mail.transport,mail.ses.*`.

Things to know:

- Each locked key must have a value in the start-up configuration (a locked secret, such
  as `mail.ses.external_id`, in the konfig store under `mail_ses_external_id`). Spark
  refuses to start, naming the key and never a value, when one has none.
- `mail.ses.*` matches the seven `mail.ses` keys. A prefix that matches no setting stops
  start-up, so a typing mistake cannot lock nothing quietly.
- Do not list the `plans.*` keys (the three above and `plans.requests.to_address`). They are start-up settings, which the lock cannot
  name (listing one stops start-up with "cannot be locked"); they need no lock, because a
  start-up setting is never stored in the database and never shown or changed on any page.
- `mcp.servers`, `skills.disabled_builtin`, `buttons.tool_classes` and
  `buttons.disabled_tools` cannot be locked.
- `spark bootstrap` skips a locked mail key when it seeds mail from the start-up values,
  and logs the key's name only.

## The plan settings

| Setting | Environment variable | Meaning |
|---|---|---|
| `plans.rates_secret_arn` | `SPARK__PLANS__RATES_SECRET_ARN` | Full ARN of the shared rate secret |
| `plans.client_secret_arn` | `SPARK__PLANS__CLIENT_SECRET_ARN` | Full ARN of this client's secret |
| `plans.client_id` | `SPARK__PLANS__CLIENT_ID` | The client id the client document must carry |
| `plans.requests.to_address` | `SPARK__PLANS__REQUESTS__TO_ADDRESS` | The provider's address that plan requests are emailed to (see [Alerts and plan requests](#alerts-and-plan-requests)); optional |

Set the first three, all or none; `plans.requests.to_address` is separate. Spark reads each secret by its **full ARN, in the ARN's own
Region**, so a secret in another account works and there is no Region setting. An
example: `arn:aws:secretsmanager:ap-southeast-2:111122223333:secret:example/plans/rates-AbCdEf`.
The documents themselves, their validation and the monthly lock are in [Managed plan
rates](../managed-plans-rates.md).

## The managed connection

`bootstrap.bedrock.managed` is read by `spark bootstrap` (the one-off task that runs
after `spark migrate`). Set it to `true`, together with the ordinary Bedrock bootstrap
settings (see [Identity](identity.md#bootstrap)):

| Setting | Environment variable | Needed |
|---|---|---|
| `bootstrap.bedrock.managed` | `SPARK__BOOTSTRAP__BEDROCK__MANAGED` | `true` to make the connection managed |
| `bootstrap.bedrock.region` | `SPARK__BOOTSTRAP__BEDROCK__REGION` | Yes, with managed |
| `bootstrap.bedrock.residency_regions` | `SPARK__BOOTSTRAP__BEDROCK__RESIDENCY_REGIONS` | Normally; the Regions its processing may use |
| `bootstrap.bedrock.models` | `SPARK__BOOTSTRAP__BEDROCK__MODELS` | Normally; the models the plan prices |
| `bootstrap.bedrock.name` | `SPARK__BOOTSTRAP__BEDROCK__NAME` | No |

Bootstrap **fails closed** (it stops and names the setting) when `managed` is set
without a Region or without a valid set of `plans.*` settings, or when `managed` is not
true or false.

What a bootstrap run does with `managed` on, every run:

- **Creates or re-applies the connection.** It uses the task role's credentials
  (`credential_chain`). If it is missing, even because an administrator deleted it, it is
  created again; if it exists, its settings and residency are set to match the seed.
- **Marks it managed** (`connections.managed`). Its service, credentials, Region,
  residency and processing are then locked for everyone, and it cannot be deleted. In
  the web interface `PUT /api/connections/{id}`, `PUT /api/connections/{id}/regions` and
  `DELETE /api/connections/{id}` answer **409** with "This connection is managed by your
  provider." The Connections page shows a "Managed by your provider" badge and offers a
  Plan button instead of Edit, Regions and Delete. Its name, whether it is enabled, its
  models, its metering and its assignments stay with the client's administrators.
- **Sets default metering once.** If the plan documents can be read and the client has no
  saved metering for the connection, bootstrap sets the credit weights from the prices
  (output, cache read and cache write weights are the median price ratios to input) and
  each curated model's tier from its input price against the median (at least 1.5 times
  is higher, at most two thirds is lower). It runs once, and never overwrites metering an
  administrator saved. If the documents cannot be read the defaults stay and the next run
  tries again.

A bootstrap run **without** `managed` clears the flag and leaves the connection as it
is. Setting it is how an instance becomes managed, and clearing it is how it stops.

The plan meter and its stop are described in the client guide. In short: every call on
the managed connection is priced and written to a ledger (`plan_usage`) in the same
transaction as its usage row, the plan month is the calendar month in Australia/Sydney,
and at 100% of the plan and top-ups new requests on that connection are refused. A turn
already running finishes and other connections are never stopped. If the plan documents
cannot be read, new requests on the managed connection are refused too.

## The SES sending role

A managed instance sends system mail (invitations, password resets, share notices and,
from this release, plan alerts and requests) through Amazon SES, by assuming a sending
role in the provider's shared account with the task role's credentials. There is no SMTP
password.

| Setting | Meaning |
|---|---|
| `mail.transport` | `ses_role` (the default is `smtp`) |
| `mail.ses.role_arn` | The sending role, `arn:aws:iam::111122223333:role/example-spark-mail` |
| `mail.ses.region` | The SES Region, for example `ap-southeast-2` |
| `mail.ses.sender_address` | The verified sender address, one address such as `noreply@example.com` |
| `mail.ses.sender_name` | Optional display name (no line breaks) |
| `mail.ses.configuration_set` | Optional SES configuration set (letters, digits, hyphens and underscores, up to 64) |
| `mail.ses.instance_id` | This instance's short name; the session is named `spark-<instance id>` |
| `mail.ses.external_id` | Optional external id, a **secret** (konfig name `mail_ses_external_id`; 2 to 1224 letters, digits or `_+=,.@:/-`) |

All of these are instance settings that the deployment locks, as above. When the
transport is `ses_role`, the role ARN, Region, sender address and instance id are
required, and the combination is checked at start-up and on the Mail settings page.
Bootstrap seeds them from the start-up values while the database holds no transport, so
the first administrator's invitation can be sent.

How it works: STS `AssumeRole` in `mail.ses.region` for an hour, with the session name
`spark-<instance id>` and the external id when set; the credentials are held in memory
only and renewed five minutes before they expire; mail goes through the SES v2
`SendEmail` call, tagged with its kind, each recipient getting their own copy. Every copy
is audited as `spark.mail.sent` with the kind, the transport and the outcome, and never an
address or any content. A failure carries a fixed reason, never a value.

## What the AWS side provides

This is what the provider's AWS accounts must allow. Spark never creates any of it.

### The task role's policy

The role is the generic `COG-SparkTask` on a managed instance. On top of the [AWS
guide's](aws.md#iam-one-role-per-task) Bedrock and bundle permissions it needs:

```json
[
  {
    "Sid": "PlanDocumentsRead",
    "Effect": "Allow",
    "Action": "secretsmanager:GetSecretValue",
    "Resource": [
      "arn:aws:secretsmanager:ap-southeast-2:111122223333:secret:example/plans/rates-AbCdEf",
      "arn:aws:secretsmanager:ap-southeast-2:111122223333:secret:example/plans/clients/c01-GhIjKl"
    ]
  },
  {
    "Sid": "PlanDocumentsDecrypt",
    "Effect": "Allow",
    "Action": "kms:Decrypt",
    "Resource": "arn:aws:kms:ap-southeast-2:111122223333:key/11111111-2222-3333-4444-555555555555"
  },
  {
    "Sid": "AssumeSendingRole",
    "Effect": "Allow",
    "Action": "sts:AssumeRole",
    "Resource": "arn:aws:iam::111122223333:role/example-spark-mail"
  }
]
```

- The **worker** reads the plan documents (one active worker; web replicas read the last
  good copy from the database and never call Secrets Manager). The **bootstrap** task
  reads them once to set default metering, so it needs the two secret reads and the key
  decrypt as well.
- Both the **web** and the **worker** send mail, so both need `sts:AssumeRole` on the
  sending role. Bedrock invoke permissions are as in the AWS guide. The same
  `bedrock:InvokeModel` permission lets Spark tell a suspension from other refusals (see
  [the backstop](#the-budgets-action-backstop)).
- Enforce each plan's models in the task role's Bedrock statement (narrow
  `foundation-model/*` and the inference profiles to the models the plan prices).

### The cross-account secret and its customer managed key

The shared rate secret and each client's secret live in the provider's shared account and
are read from the client's account, so:

- Encrypt both with a **customer managed KMS key**. The AWS managed `aws/secretsmanager`
  key cannot be used across accounts. Keep it separate from any image-signing key.
- The **secret's resource policy** allows `secretsmanager:GetSecretValue` to the task
  role. Write the shared secret's policy against the organisation path of the client
  accounts and the fixed role name, so one policy serves every client:

```json
{
  "Sid": "ClientTaskRolesRead",
  "Effect": "Allow",
  "Principal": {"AWS": "*"},
  "Action": "secretsmanager:GetSecretValue",
  "Resource": "*",
  "Condition": {
    "ForAnyValue:StringLike": {"aws:PrincipalOrgPaths": "o-exampleorg/r-ex01/ou-ex01-clients/*"},
    "ArnLike": {"aws:PrincipalArn": "arn:aws:iam::*:role/COG-SparkTask"}
  }
}
```

  Each client's own secret names only that client's task role, so a client cannot read
  another's. Deleting a client's role ends its access.
- The **key policy** allows `kms:Decrypt` to the same principals under the same
  conditions, and `kms:ViaService` for Secrets Manager.
- Spark reads by full ARN in the ARN's Region, with the task role's credentials, over
  the default boto3 chain. It sets no Region and holds no key of its own.

### The sending role

In the shared account: a role the task role may assume (trust policy on the same
organisation path and role name, with the external id condition when `mail.ses.external_id`
is used), allowed `ses:SendEmail` from the verified sender identity only.

### The Budgets action backstop

Spark's stop is the first line. The second is an **AWS Budgets action** on each client's
account, which denies Bedrock to the task role at a high percentage of the plan's AWS-cost
equivalent (for example 150%, including top-ups), recalculated whenever the plan
changes. The AWS-cost equivalent of a plan amount is given in [Managed plan
rates](../managed-plans-rates.md#the-inverse-a-plan-amounts-aws-cost). The action
attaches an explicit deny on `bedrock:InvokeModel*` to the task role.

When Bedrock then refuses a call on the managed connection, Spark sends it one empty
`InvokeModel` request as a probe. Only an `AccessDeniedException` counts as suspended;
any other failure is reported as it is. For a connection named Bedrock the user sees
"Bedrock has been suspended by your provider. Ask your administrator to contact your
provider." The probe's answer is kept for five minutes per connection and model, the
suspension is audited as `spark.plans.suspended`, and the plan documents are read soon
(at most once every five minutes).

### How the plan and rate documents are kept

The provider keeps the shared rate document and each client's plan in a private
repository. Merging to its main branch runs a pipeline that validates the documents
against Spark's exported JSON Schemas ([`docs/schemas/`](../schemas/)), writes them to
Secrets Manager and recalculates each client's Budget and deny action. The validation
Spark runs on every read, the last good copy it keeps and the schedule it reads on are in
[Managed plan rates](../managed-plans-rates.md#reading-and-validation). Validate a
change before merging it with:

```text
python -m spark.plans.schema check rates.json clients/c01.json
```

## Alerts and plan requests

Both use the system mail interface, so they need a working transport (the [SES sending
role](#the-ses-sending-role) on a managed instance). Neither sends any conversation
content.

### Alerts

The active worker checks the managed connection's standing every minute and emails an
alert when the month's use (plan plus top-ups) passes 50, 75, 90 or 100%. These are
instance settings:

| Setting | Default | Meaning |
|---|---|---|
| `plans.alerts.50.enabled` | off | Alert at 50% |
| `plans.alerts.75.enabled` | on | Alert at 75% |
| `plans.alerts.90.enabled` | on | Alert at 90% |
| `plans.alerts.100.enabled` | on | Alert at 100% |
| `plans.alerts.recipients` | `all_admins` | Every administrator, or the guid of one named user |

Each threshold is sent **once per plan month**: it is claimed in the database before it is
sent, so a second worker, a second tick or a restart never repeats it. When one check finds
several thresholds crossed, only the highest enabled one is sent, and the rest are recorded
as covered, so a threshold that was off is never sent late once switched on. A send that
fails (no mail transport, or no recipient with an address) is audited as
`spark.plans.alert_failed` and tried again after 15 minutes; a sent alert is audited as
`spark.plans.alert_sent`. The message names the connection, the percentage, what has been
used and what is left, and the reset in Sydney time, with a link to the plan view when
`server.public_base_url` is set.

The alert settings are administrator settings, not deployment-owned: a provider may change
the defaults through the instance settings API or the start-up configuration, and the
client's administrators may do the same.

### Plan requests

A client administrator asks for a top-up (this plan month) or a plan change (from next
month) from the Plan dialog. The request is emailed to `plans.requests.to_address` with
the client id, a reference (`SPK-` and eight hex digits), the option, the amount, the plan
month, the use so far, the requester's name and address (also the reply-to) and the
instance address. It is recorded as pending only if the email was accepted. Approval
happens outside Spark: the provider changes the client's plan document and the pipeline
writes it.

- With no `plans.requests.to_address`, or no mail transport, a request fails visibly (409)
  and nothing is recorded. The Plan dialog says requests are not set up.
- One request may be pending per connection. At most three may be made per connection in
  24 hours, cancelled ones included (429).
- While a request is pending, the plan documents are read every few minutes. A request is
  recognised as applied when the client document shows a top-up carrying its reference or
  raising the month's total by its amount, or the new plan from its effective month. It is
  then cleared and the requester is told by email (every administrator, if the requester
  has gone). A request still pending after 30 days, or a top-up request whose month has
  ended, expires.
- Routes (administrators only, server mode): `GET`, `POST` and `DELETE`
  `/api/connections/{id}/plan/requests`. Audited as `spark.plans.request_sent`,
  `spark.plans.request_cancelled` and `spark.plans.request_applied`.

## Checking an instance

1. `spark bootstrap` logs no problem for `managed`, the Region, the `plans.*` settings or
   the locked keys, and Spark starts.
2. On Administration > Connections the Bedrock connection shows "Managed by your
   provider", and **Plan** opens the plan view with the plan month, the amounts and the
   last read of the plan documents.
3. On Administration > Mail the SES group is absent (it is locked), and a plain
   invitation reaches a test address.
4. The audit trail shows `spark.plans.read_failed` only when a read has failed, and
   `spark.settings.instance.changed` failures for any attempt to change a locked key.

## Not covered

Creating the AWS accounts, the shared secrets, the pipeline and the Budgets actions; the
operator's own onboarding checks. This page says what Spark needs from them, not how to
build them.
