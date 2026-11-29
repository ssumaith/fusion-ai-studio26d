"""Test fixtures: compact builders for envelopes, a payment-policy simulator and a greedy baseline.

Everything here is test-only. The policy simulator mirrors fusion/policy/payment-policy.md:
    daysEarly < 2                 -> 0 (blocked)
    smallBusiness                 -> 2 (forced early)
    annualisedYieldPct < 12       -> 0 (blocked)
    amount > 250,000              -> 3 (allowed, needs approval)
    otherwise                     -> 1 (allowed)
    strategic never blocks an allowed option (no effect on the codes above).
"""

import io
import json
import os
import sys
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import cash_release  # noqa: E402

AS_OF = date(2026, 12, 1)
HURDLE = 12.0
MIN_DAYS = 2
SINGLE_LIMIT = 250000.0
PLAN_THRESHOLD = 500000.0

_counter = [0]


def day(n):
    return (AS_OF + timedelta(days=n)).isoformat()


def inst(amount, terms=((2, 10),), net=30, supplier="S1", eligible=True, reason=None, currency="USD",
         priority=None, inv_id=None, inst_no=1, number=None, supplier_name=None, discount_amounts=None,
         discount_days=None, unpaid=None):
    """One installment. terms: ((pct, day), ...) tiers 1..3; net: due day (relative to AS_OF)."""
    _counter[0] += 1
    inv_id = inv_id if inv_id is not None else 300000 + _counter[0]
    discounts = []
    for tier, (pct, d) in enumerate(terms, 1):
        amt = round(amount * pct / 100.0, 2)
        if discount_amounts:
            amt = discount_amounts[tier - 1]
        dd = day(d) if discount_days is None else discount_days[tier - 1]
        discounts.append({"tier": tier, "date": dd, "amount": amt})
    return {
        "invoiceId": inv_id,
        "invoiceNumber": number or "INV-%d" % inv_id,
        "supplierId": supplier,
        "supplierName": supplier_name or "Supplier %s" % supplier,
        "supplierSite": "MAIN",
        "installmentNumber": inst_no,
        "dueDate": day(net),
        "grossAmount": amount,
        "unpaidAmount": amount if unpaid is None else unpaid,
        "currency": currency,
        "paymentPriority": priority,
        "discounts": discounts,
        "eligible": eligible,
        "ineligibleReason": reason,
    }


def supplier(sid, small=False, strategic=False):
    return {"supplierId": sid, "smallBusiness": small, "strategic": strategic, "paymentTermsName": "2/10 NET 30"}


def envelope(installments, budget, suppliers=None, horizon_days=30, weekly=None, wrap=True):
    if suppliers is None:
        sids = sorted({i["supplierId"] for i in installments})
        suppliers = [supplier(s) for s in sids]
    req = {"bu": "US1", "currency": "USD", "horizonStart": AS_OF.isoformat(), "horizonEnd": day(horizon_days),
           "asOfDate": AS_OF.isoformat(), "budget": budget}
    if weekly:
        req["weeklyBudgets"] = weekly
    return {
        "request": req,
        "installments": {"status": "success", "items": installments} if wrap else installments,
        "suppliers": {"status": "success", "items": suppliers},
    }


def simulate_policy(policy_requests, **overrides):
    decisions = []
    for r in policy_requests:
        if r["daysEarly"] < MIN_DAYS:
            code = 0
        elif r["smallBusiness"] == 1:
            code = 2
        elif r["annualisedYieldPct"] < HURDLE:
            code = 0
        elif r["amount"] > SINGLE_LIMIT:
            code = 3
        else:
            code = 1
        decisions.append({"key": r["key"], "code": code})
    out = {"status": "success", "hurdleRatePct": HURDLE, "planApprovalThreshold": PLAN_THRESHOLD,
           "minDaysEarly": MIN_DAYS, "singlePaymentApprovalLimit": SINGLE_LIMIT, "decisions": decisions}
    out.update(overrides)
    return out


def call(stage, env, plan_hash=None):
    argv = [stage] + (["--plan-hash", plan_hash] if plan_hash is not None else [])
    return cash_release.main(argv, io.StringIO(json.dumps(env)))


def solve(env, policy_fn=simulate_policy):
    """prepare -> simulated policy -> solve. Returns (envelope_with_policy, solve_output)."""
    code, prep = call("prepare", env)
    assert code == 0, prep
    env = dict(env, policy=policy_fn(prep["policyRequests"]))
    code, out = call("solve", env)
    assert code == 0, out
    return env, out


def greedy_by_yield(installments, budget, hurdle=HURDLE):
    """Greedy best-yield-first plan computed independently from raw installments (tests only)."""
    r = hurdle / 100.0
    opts = []
    for i in installments:
        if not i["eligible"]:
            continue
        due = date.fromisoformat(i["dueDate"])
        for d in i["discounts"]:
            dd = date.fromisoformat(d["date"])
            days = (due - dd).days
            if dd < AS_OF or days < MIN_DAYS:
                continue
            frac = d["amount"] / i["grossAmount"]
            yld = 100 * frac / (1 - frac) * 365 / days
            cash = i["unpaidAmount"] - d["amount"]
            benefit = d["amount"] - cash * r * days / 365
            if yld >= hurdle and benefit > 0:
                opts.append((yld, cash, benefit, i["invoiceId"], d["tier"]))
    opts.sort(key=lambda o: -o[0])
    taken, used, total, picks = set(), 0.0, 0.0, []
    for yld, cash, benefit, inv, tier in opts:
        if inv in taken or used + cash > budget:
            continue
        taken.add(inv)
        used += cash
        total += benefit
        picks.append((inv, tier))
    return round(total, 2), picks
