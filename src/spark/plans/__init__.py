"""Managed Bedrock plans: rates, the monthly lock and the cost of a call (MP5 to MP8).

A Cognisn-hosted instance's managed Bedrock connection is sold as a monthly plan in
AUD or USD. Cognisn keeps one shared rate document and one document per client in
Secrets Manager (:mod:`spark.plans.schema`); the active worker reads them
(:mod:`spark.plans.reader`, :mod:`spark.plans.polling`) and keeps the last good
copies in SPARK's database; :class:`spark.plans.service.Plans` gives the rest of
SPARK the month's locked rates, its plan and the cost of a call in plan currency
(:mod:`spark.plans.pricing`). The plan month is the calendar month in
Australia/Sydney (:mod:`spark.plans.months`). Nothing here runs unless the three
``plans.*`` start-up settings are set (:mod:`spark.plans.settings`).
"""

from spark.plans.months import month_bounds, plan_month
from spark.plans.pricing import (
    EffectiveRates,
    PlanCost,
    PriceKey,
    aws_equivalent,
    price_call,
    price_key,
)
from spark.plans.service import MonthPlan, Option, Plans, PlansUnavailable

__all__ = [
    "EffectiveRates",
    "MonthPlan",
    "Option",
    "PlanCost",
    "Plans",
    "PlansUnavailable",
    "PriceKey",
    "aws_equivalent",
    "month_bounds",
    "plan_month",
    "price_call",
    "price_key",
]
