#!/usr/bin/env python3
"""Cash Release Workbench solver: prepare | solve | verify.

Usage (Claw runs it as):
    python3 working/<taskId>/cash-release-optimizer/scripts/cash_release.py prepare
    python3 working/<taskId>/cash-release-optimizer/scripts/cash_release.py solve
    python3 working/<taskId>/cash-release-optimizer/scripts/cash_release.py verify --plan-hash <H>

Reads ONE JSON object on stdin, writes ONE JSON object on stdout.
Python 3 standard library only. No file system or network access.
On any input problem prints {"status":"failure","stage":...,"message":...} and exits 1.

Input envelope (all stages):
    {"request": {"bu", "currency", "asOfDate", "horizonStart" (default asOfDate),
                 "horizonEnd" (or "horizonDays", default 30; max 92 days),
                 "budget": number|null, "weeklyBudgets": {"YYYY-Www": amount} (optional)},
     "installments": <raw get_unpaid_installments result>,
     "suppliers":    <raw get_supplier_profile result or null>,
     "policy":       <raw payment_policy result>   (solve and verify only)}
"""

import csv
import hashlib
import io
import json
import math
import sys
from datetime import date, timedelta

LIST_KEYS = ("items", "rows", "records", "data", "result", "decisions")
MAX_DP_STEPS = 5000
DEFAULT_HORIZON_DAYS = 30
MAX_HORIZON_DAYS = 92
PLAN_PRIORITY = 1
EPS = 1e-9

# Reasons (also documented in references/output-rules.md)
R_BELOW_HURDLE = "below hurdle"
R_FEW_DAYS = "too few days early"
R_BLOCKED = "blocked by policy"
R_NO_DECISION = "no policy decision"
R_PASSED = "discount date passed"
R_BEFORE_HORIZON = "discount date before horizon"
R_AFTER_HORIZON = "discount date after horizon"
R_NOT_BEFORE_DUE = "discount date not before due date"
R_NO_DISCOUNT = "no discount offered"
R_INVALID_DISCOUNT = "invalid discount data"
R_NOT_BENEFICIAL = "not beneficial"
R_BUDGET = "budget exhausted"
R_BETTER_TIER = "better tier chosen"
R_FORCED_OTHER = "another tier forced by policy"
R_NOTHING_UNPAID = "nothing left to pay"


class InputError(Exception):
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage
        self.message = message


# --------------------------------------------------------------------------- helpers

def _maybe_json(value):
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("[", "{"):
            try:
                return json.loads(text)
            except ValueError:
                return value
    return value


def check_status(raw, name, stage):
    if isinstance(raw, dict):
        status = raw.get("status")
        if status is not None and str(status).strip().lower() != "success":
            msg = raw.get("message") or raw.get("error") or raw.get("errorMessage") or "no message given"
            raise InputError(stage, "%s returned status '%s': %s" % (name, status, msg))


def unwrap(raw, name, stage):
    """Return the record list from a raw capability result."""
    raw = _maybe_json(raw)
    if raw is None:
        raise InputError(stage, "%s: no result supplied" % name)
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        check_status(raw, name, stage)
        for key in LIST_KEYS:
            value = _maybe_json(raw.get(key))
            if isinstance(value, list):
                return value
            if isinstance(value, dict):  # one more level, e.g. {"result": {"items": [...]}}
                for inner in LIST_KEYS:
                    if isinstance(_maybe_json(value.get(inner)), list):
                        return _maybe_json(value.get(inner))
        raise InputError(stage, "%s: no record list found under any of %s" % (name, ", ".join(LIST_KEYS)))
    raise InputError(stage, "%s: expected a list or an object, got %s" % (name, type(raw).__name__))


def num(value, field, stage, allow_none=False):
    if value is None or value == "":
        if allow_none:
            return None
        raise InputError(stage, "missing number: %s" % field)
    if isinstance(value, bool):
        raise InputError(stage, "not a number: %s" % field)
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        try:
            result = float(str(value).replace(",", "").strip())
        except ValueError:
            raise InputError(stage, "not a number: %s = %r" % (field, value))
    if math.isnan(result) or math.isinf(result):
        raise InputError(stage, "not a finite number: %s" % field)
    return result


def parse_date(value, field, stage, allow_none=False):
    if value is None or value == "":
        if allow_none:
            return None
        raise InputError(stage, "missing date: %s" % field)
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise InputError(stage, "not a YYYY-MM-DD date: %s = %r" % (field, value))


def flag(value):
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value else 0
    if isinstance(value, str):
        return 1 if value.strip().upper() in ("Y", "YES", "TRUE", "1") else 0
    return 0


def money(x):
    return round(x + 0.0, 2)


def to_cents(x):
    return int(round(x * 100))


def sha256_json(obj, sort_keys=False):
    text = json.dumps(obj, sort_keys=sort_keys, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def inst_key(invoice_id, installment_number):
    return "%s|%s" % (invoice_id, installment_number)


# --------------------------------------------------------------------------- prepare

def parse_request(envelope, stage):
    req = envelope.get("request")
    if not isinstance(req, dict):
        raise InputError(stage, "request object missing")
    currency = str(req.get("currency") or "").strip().upper()
    if not currency:
        raise InputError(stage, "request.currency missing")
    bu = str(req.get("bu") or "").strip()
    if not bu:
        raise InputError(stage, "request.bu missing")
    as_of = parse_date(req.get("asOfDate"), "request.asOfDate", stage)
    h_start = parse_date(req.get("horizonStart"), "request.horizonStart", stage, allow_none=True) or as_of
    h_end = parse_date(req.get("horizonEnd"), "request.horizonEnd", stage, allow_none=True)
    if h_end is None:  # the model passes horizonDays instead of doing date arithmetic
        days = num(req.get("horizonDays"), "request.horizonDays", stage, allow_none=True)
        days = DEFAULT_HORIZON_DAYS if days is None else int(days)
        if days < 0:
            raise InputError(stage, "request.horizonDays must not be negative")
        h_end = h_start + timedelta(days=days)
    if h_end < h_start:
        raise InputError(stage, "request.horizonEnd is before horizonStart")
    if (h_end - h_start).days > MAX_HORIZON_DAYS:
        raise InputError(stage, "horizon is longer than %d days" % MAX_HORIZON_DAYS)
    budget = num(req.get("budget"), "request.budget", stage, allow_none=True)
    if budget is not None and budget < 0:
        raise InputError(stage, "request.budget must not be negative")
    weekly = req.get("weeklyBudgets") or {}
    if not isinstance(weekly, dict):
        raise InputError(stage, "request.weeklyBudgets must be an object of {\"YYYY-Www\": amount}")
    weekly = {str(k): num(v, "request.weeklyBudgets[%s]" % k, stage) for k, v in weekly.items()}
    return {
        "bu": bu,
        "currency": currency,
        "asOfDate": as_of,
        "horizonStart": h_start,
        "horizonEnd": h_end,
        "budget": budget,
        "weeklyBudgets": weekly,
    }


def request_echo(req):
    return {
        "bu": req["bu"],
        "currency": req["currency"],
        "asOfDate": req["asOfDate"].isoformat(),
        "horizonStart": req["horizonStart"].isoformat(),
        "horizonEnd": req["horizonEnd"].isoformat(),
        "horizonDays": (req["horizonEnd"] - req["horizonStart"]).days,
        "budget": req["budget"],
        "weeklyBudgets": req["weeklyBudgets"] or None,
    }


def parse_suppliers(raw, stage):
    if raw is None:
        return {}
    records = unwrap(raw, "get_supplier_profile", stage)
    result = {}
    for rec in records:
        if not isinstance(rec, dict) or rec.get("supplierId") in (None, ""):
            continue
        result[str(rec["supplierId"])] = {
            "smallBusiness": flag(rec.get("smallBusiness")),
            "strategic": flag(rec.get("strategic")),
            "paymentTermsName": rec.get("paymentTermsName"),
        }
    return result


def build(envelope, stage):
    """Shared by every stage: validate input, build installments and discount options."""
    if not isinstance(envelope, dict):
        raise InputError(stage, "stdin must be one JSON object")
    req = parse_request(envelope, stage)
    records = unwrap(envelope.get("installments"), "get_unpaid_installments", stage)
    suppliers = parse_suppliers(envelope.get("suppliers"), stage)
    warnings = []

    currencies = sorted({str((r or {}).get("currency") or "").strip().upper() for r in records if isinstance(r, dict)})
    if "" in currencies:
        raise InputError(stage, "an installment has no currency")
    if len(currencies) > 1 or (currencies and currencies[0] != req["currency"]):
        raise InputError(stage, "mixed currencies: installments are in %s but the request is in %s; "
                                "v1 handles one currency per run" % (", ".join(currencies), req["currency"]))

    installments, options, seen = [], [], set()
    missing_profiles = set()
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise InputError(stage, "installment record %d is not an object" % idx)
        where = "installment %d" % idx
        if rec.get("invoiceId") in (None, "") or rec.get("installmentNumber") in (None, ""):
            raise InputError(stage, "%s: invoiceId and installmentNumber are required" % where)
        inv_id = rec["invoiceId"]
        inst_no = int(num(rec["installmentNumber"], where + ".installmentNumber", stage))
        key = inst_key(inv_id, inst_no)
        if key in seen:
            raise InputError(stage, "duplicate installment %s" % key)
        seen.add(key)
        supplier_id = "" if rec.get("supplierId") is None else str(rec.get("supplierId"))
        profile = suppliers.get(supplier_id)
        if profile is None:
            missing_profiles.add(supplier_id or "(blank)")
            profile = {"smallBusiness": 0, "strategic": 0, "paymentTermsName": None}
        prio = rec.get("paymentPriority")
        inst = {
            "key": key,
            "invoiceId": inv_id,
            "invoiceNumber": rec.get("invoiceNumber"),
            "installmentNumber": inst_no,
            "supplierId": supplier_id,
            "supplierName": rec.get("supplierName"),
            "supplierSite": rec.get("supplierSite"),
            "dueDate": parse_date(rec.get("dueDate"), where + ".dueDate", stage),
            "grossAmount": num(rec.get("grossAmount"), where + ".grossAmount", stage),
            "unpaidAmount": num(rec.get("unpaidAmount"), where + ".unpaidAmount", stage),
            "paymentPriority": None if prio in (None, "") else int(num(prio, where + ".paymentPriority", stage)),
            "eligible": rec.get("eligible") is True or flag(rec.get("eligible")) == 1,
            "ineligibleReason": rec.get("ineligibleReason"),
            "smallBusiness": profile["smallBusiness"],
            "strategic": profile["strategic"],
            "tierReasons": [],   # [{tier, reason}] for tiers that never become options
            "options": [],
        }
        installments.append(inst)
        if not inst["eligible"]:
            continue
        if inst["unpaidAmount"] <= 0:
            inst["tierReasons"].append({"tier": None, "reason": R_NOTHING_UNPAID})
            continue
        discounts = rec.get("discounts") or []
        if not isinstance(discounts, list):
            raise InputError(stage, "%s.discounts must be a list" % where)
        if not discounts:
            inst["tierReasons"].append({"tier": None, "reason": R_NO_DISCOUNT})
        for d in sorted(discounts, key=lambda x: num((x or {}).get("tier"), where + ".tier", stage)):
            tier = int(num(d.get("tier"), where + ".discounts.tier", stage))
            if tier not in (1, 2, 3):
                raise InputError(stage, "%s: discount tier must be 1, 2 or 3" % where)
            amount = num(d.get("amount"), where + ".discounts.amount", stage, allow_none=True)
            ddate = parse_date(d.get("date"), where + ".discounts.date", stage, allow_none=True)
            reason = None
            if amount is None or ddate is None or amount <= 0:
                reason = R_NO_DISCOUNT
            elif inst["grossAmount"] <= 0 or amount >= inst["grossAmount"] or amount >= inst["unpaidAmount"]:
                reason = R_INVALID_DISCOUNT
                warnings.append("invoice %s installment %s tier %d: discount amount is not below the amount "
                                "due; tier ignored" % (inst["invoiceNumber"], inst_no, tier))
            elif ddate < req["asOfDate"]:
                reason = R_PASSED
            elif ddate >= inst["dueDate"]:
                reason = R_NOT_BEFORE_DUE
            elif ddate < req["horizonStart"]:
                reason = R_BEFORE_HORIZON
            elif ddate > req["horizonEnd"]:
                reason = R_AFTER_HORIZON
            if reason:
                inst["tierReasons"].append({"tier": tier, "reason": reason})
                continue
            frac = amount / inst["grossAmount"]
            days = (inst["dueDate"] - ddate).days
            yld = round(100.0 * frac / (1.0 - frac) * 365.0 / days, 4)
            opt = {
                "key": "%s|%d" % (key, tier),
                "inst": inst,
                "tier": tier,
                "payDate": ddate,
                "daysEarly": days,
                "discount": amount,
                "cash": inst["unpaidAmount"] - amount,
                "yieldPct": yld,
            }
            inst["options"].append(opt)
            options.append(opt)

    real_missing = sorted(m for m in missing_profiles if m)
    if missing_profiles:
        warnings.append("no supplier profile for %d supplier(s) (%s); treated as not small business and "
                        "not strategic" % (len(missing_profiles), ", ".join(sorted(missing_profiles))))
    counts = {
        "installmentsRead": len(installments),
        "eligible": sum(1 for i in installments if i["eligible"]),
        "ineligible": sum(1 for i in installments if not i["eligible"]),
        "optionsEvaluated": len(options),
        "suppliersWithoutProfile": len(real_missing) + (1 if "(blank)" in missing_profiles else 0),
    }
    return {"request": req, "installments": installments, "options": options,
            "warnings": warnings, "counts": counts}


def stage_prepare(envelope):
    ctx = build(envelope, "prepare")
    requests = [{
        "key": o["key"],
        "smallBusiness": o["inst"]["smallBusiness"],
        "strategic": o["inst"]["strategic"],
        "annualisedYieldPct": o["yieldPct"],
        "daysEarly": o["daysEarly"],
        "amount": money(o["cash"]),
    } for o in ctx["options"]]
    return {
        "status": "success",
        "stage": "prepare",
        "request": request_echo(ctx["request"]),
        "policyRequests": requests,
        "counts": ctx["counts"],
        "warnings": ctx["warnings"],
    }


# --------------------------------------------------------------------------- solve

def parse_policy(raw, stage):
    raw = _maybe_json(raw)
    if not isinstance(raw, dict):
        raise InputError(stage, "payment_policy result must be an object with hurdleRatePct, "
                                "planApprovalThreshold and decisions")
    check_status(raw, "payment_policy", stage)
    decisions = unwrap(raw, "payment_policy", stage)
    pol = {
        "hurdleRatePct": num(raw.get("hurdleRatePct"), "policy.hurdleRatePct", stage),
        "planApprovalThreshold": num(raw.get("planApprovalThreshold"), "policy.planApprovalThreshold", stage),
        "minDaysEarly": num(raw.get("minDaysEarly"), "policy.minDaysEarly", stage, allow_none=True),
        "singlePaymentApprovalLimit": num(raw.get("singlePaymentApprovalLimit"),
                                          "policy.singlePaymentApprovalLimit", stage, allow_none=True),
    }
    codes = {}
    for d in decisions:
        if not isinstance(d, dict) or d.get("key") in (None, ""):
            raise InputError(stage, "payment_policy decision without a key")
        code = num(d.get("code"), "policy decision code for %s" % d.get("key"), stage)
        if code not in (0.0, 1.0, 2.0, 3.0):
            raise InputError(stage, "payment_policy returned unknown code %r for %s" % (d.get("code"), d["key"]))
        k = str(d["key"])
        if k in codes and codes[k] != int(code):
            raise InputError(stage, "payment_policy returned conflicting codes for %s" % k)
        codes[k] = int(code)
    pol["codes"] = codes
    return pol


def apply_policy(ctx, pol):
    r = pol["hurdleRatePct"] / 100.0
    warnings = ctx["warnings"]
    missing, unknown = 0, set(pol["codes"]) - {o["key"] for o in ctx["options"]}
    for o in ctx["options"]:
        o["cost"] = o["cash"] * r * o["daysEarly"] / 365.0
        o["benefit"] = o["discount"] - o["cost"]
        code = pol["codes"].get(o["key"])
        o["code"] = code
        o["reason"] = None
        if code is None:
            missing += 1
            o["reason"] = R_NO_DECISION
        elif code == 0:
            if pol["minDaysEarly"] is not None and o["daysEarly"] < pol["minDaysEarly"]:
                o["reason"] = R_FEW_DAYS
            elif o["yieldPct"] < pol["hurdleRatePct"]:
                o["reason"] = R_BELOW_HURDLE
            else:
                o["reason"] = R_BLOCKED
        elif code in (1, 3) and o["benefit"] <= EPS:
            o["reason"] = R_NOT_BENEFICIAL
        limit = pol["singlePaymentApprovalLimit"]
        o["approvalRequired"] = code == 3 or (code == 2 and limit is not None and o["cash"] > limit)
    if missing:
        warnings.append("payment policy returned no decision for %d option(s); they were treated as blocked"
                        % missing)
    if unknown:
        warnings.append("payment policy returned %d decision(s) for unknown keys; ignored" % len(unknown))

    for inst in ctx["installments"]:
        forced = [o for o in inst["options"] if o["code"] == 2]
        inst["forced"] = min(forced, key=lambda o: o["tier"]) if forced else None
        inst["candidates"] = [] if forced else [o for o in inst["options"] if o["reason"] is None]


def knapsack(groups, budget):
    """Exact multiple-choice knapsack. groups: list of lists of options. Returns chosen options.

    Cash is in integer cents; step g = max(1 currency unit, ceil(budget / 5000)).
    Each option's cash is rounded UP to whole steps, so the true cash of the plan never exceeds budget.
    """
    cap_cents = int(math.floor(budget * 100 + EPS))
    if cap_cents <= 0 or not groups:
        return []
    step = max(100, -(-cap_cents // MAX_DP_STEPS))
    W = cap_cents // step
    items = []
    for opts in groups:
        packed = []
        for o in opts:
            w = -(-to_cents(o["cash"]) // step)
            if w <= W:
                packed.append((w, o["benefit"], o))
        if packed:
            items.append(packed)
    dp = [0.0] * (W + 1)
    choices = []
    for packed in items:
        new = dp[:]
        ch = bytearray(W + 1)
        for j, (w, b, _o) in enumerate(packed, 1):
            c = w
            for prev in dp[: W + 1 - w]:
                v = prev + b
                if v > new[c] + EPS:
                    new[c] = v
                    ch[c] = j
                c += 1
        dp = new
        choices.append(ch)
    chosen, c = [], W
    for packed, ch in zip(reversed(items), reversed(choices)):
        j = ch[c]
        if j:
            w, _b, o = packed[j - 1]
            chosen.append(o)
            c -= w
    return chosen


def run_scenario(ctx, budget, baseline=False):
    """baseline=True: forced options only (B = 0); never flagged as 'forced exceeds budget'."""
    insts = sorted(ctx["installments"], key=lambda i: (str(i["invoiceId"]), i["installmentNumber"]))
    forced = [i["forced"] for i in insts if i["forced"]]
    forced_cash = sum(o["cash"] for o in forced)
    groups = [sorted(i["candidates"], key=lambda o: o["tier"]) for i in insts if i["candidates"]]
    exceeds = False
    if baseline:
        optional = []
    elif budget is None:
        optional = [max(g, key=lambda o: (o["benefit"], -o["tier"])) for g in groups]
    else:
        remaining = budget - forced_cash
        if remaining < -EPS:
            exceeds = True
            optional = []
        else:
            optional = knapsack(groups, remaining)
    chosen = sorted(forced + optional, key=lambda o: (str(o["inst"]["invoiceId"]), o["inst"]["installmentNumber"]))
    return {"budget": budget, "chosen": chosen, "forcedExceedsBudget": exceeds}


def metrics(scn, pol):
    chosen = scn["chosen"]
    cash = sum(o["cash"] for o in chosen)
    budget = scn["budget"]
    util = None
    if budget is not None and budget > 0:
        util = round(100.0 * cash / budget, 2)
    approval_rows = sum(1 for o in chosen if o["approvalRequired"])
    reasons = []
    if approval_rows:
        reasons.append("%d payment(s) need approval under payment policy" % approval_rows)
    if cash > pol["planApprovalThreshold"] + EPS:
        reasons.append("total early cash exceeds the plan approval threshold")
    if scn["forcedExceedsBudget"]:
        reasons.append("forced early payments exceed budget")
    return {
        "budget": None if budget is None else money(budget),
        "discountsCaptured": money(sum(o["discount"] for o in chosen)),
        "costOfEarlyCash": money(sum(o["cost"] for o in chosen)),
        "netBenefit": money(sum(o["benefit"] for o in chosen)),
        "earlyCashUsed": money(cash),
        "budgetUtilisationPct": util,
        "installmentsEarly": len(chosen),
        "forcedCount": sum(1 for o in chosen if o["code"] == 2),
        "approvalCount": approval_rows,
        "amountWeightedDaysEarly": round(sum(o["cash"] * o["daysEarly"] for o in chosen) / cash, 1) if cash > 0 else 0.0,
        "forcedExceedsBudget": scn["forcedExceedsBudget"],
        "planApprovalRequired": bool(reasons),
        "planApprovalReasons": reasons,
    }


def policy_label(o):
    if o["code"] == 2:
        return "Forced by policy" + (" (needs approval)" if o["approvalRequired"] else "")
    if o["code"] == 3:
        return "Allowed, needs approval"
    return "Allowed"


def row_of(o):
    i = o["inst"]
    return {
        "invoiceId": i["invoiceId"],
        "invoiceNumber": i["invoiceNumber"],
        "installmentNumber": i["installmentNumber"],
        "supplierName": i["supplierName"],
        "supplierSite": i["supplierSite"],
        "tier": o["tier"],
        "payDate": o["payDate"].isoformat(),
        "dueDate": i["dueDate"].isoformat(),
        "daysEarly": o["daysEarly"],
        "unpaidAmount": money(i["unpaidAmount"]),
        "discountAmount": money(o["discount"]),
        "cashPaidEarly": money(o["cash"]),
        "annualisedYieldPct": round(o["yieldPct"], 2),
        "costOfEarlyCash": money(o["cost"]),
        "netBenefit": money(o["benefit"]),
        "policyCode": o["code"],
        "policy": policy_label(o),
        "approvalRequired": o["approvalRequired"],
        "currentPriority": i["paymentPriority"],
        "newPriority": PLAN_PRIORITY,
    }


REASON_ORDER = [R_BUDGET, R_NOT_BENEFICIAL, R_BELOW_HURDLE, R_FEW_DAYS, R_BLOCKED, R_NO_DECISION]


def exclusions(ctx, chosen):
    chosen_by_inst = {o["inst"]["key"]: o for o in chosen}
    excluded, rejected = [], []
    for inst in sorted(ctx["installments"], key=lambda i: (str(i["invoiceId"]), i["installmentNumber"])):
        pick = chosen_by_inst.get(inst["key"])
        tier_reasons = list(inst["tierReasons"])
        for o in inst["options"]:
            if o is pick:
                continue
            if o["reason"]:
                reason = o["reason"]
            elif pick is not None:
                reason = R_FORCED_OTHER if pick["code"] == 2 else R_BETTER_TIER
            else:
                reason = R_BUDGET
            tier_reasons.append({"tier": o["tier"], "reason": reason,
                                 "annualisedYieldPct": round(o["yieldPct"], 2),
                                 "netBenefit": money(o["benefit"])})
        tier_reasons.sort(key=lambda t: (t["tier"] is None, t["tier"] or 0))
        base = {
            "invoiceId": inst["invoiceId"],
            "invoiceNumber": inst["invoiceNumber"],
            "installmentNumber": inst["installmentNumber"],
            "supplierName": inst["supplierName"],
            "supplierSite": inst["supplierSite"],
            "dueDate": inst["dueDate"].isoformat(),
            "unpaidAmount": money(inst["unpaidAmount"]),
        }
        if pick is not None:
            for t in tier_reasons:
                rejected.append(dict(base, **t))
            continue
        if not inst["eligible"]:
            reason = "ineligible: %s" % (inst["ineligibleReason"] or "reason not given")
        else:
            reasons = [t["reason"] for t in tier_reasons]
            reason = next((r for r in REASON_ORDER if r in reasons), reasons[0] if reasons else R_NO_DISCOUNT)
        excluded.append(dict(base, reason=reason, tierReasons=tier_reasons))
        for t in tier_reasons:
            rejected.append(dict(base, **t))
    return excluded, rejected


def iso_week(d):
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def weekly_check(chosen, weekly):
    if not weekly:
        return [], []
    totals = {}
    for o in chosen:
        wk = iso_week(o["payDate"])
        totals[wk] = totals.get(wk, 0.0) + o["cash"]
    rows, warns = [], []
    for wk in sorted(set(totals) | set(weekly)):
        cash, cap = totals.get(wk, 0.0), weekly.get(wk)
        over = cap is not None and cash > cap + EPS
        rows.append({"week": wk, "earlyCash": money(cash), "weeklyBudget": None if cap is None else money(cap),
                     "overBudget": over})
        if over:
            warns.append("week %s: early cash %.2f is over its weekly budget %.2f (warning only; not enforced)"
                         % (wk, cash, cap))
    return rows, warns


def plan_hash(chosen):
    keys = sorted([str(o["inst"]["invoiceId"]), int(o["inst"]["installmentNumber"]), int(o["tier"])]
                  for o in chosen)
    return sha256_json(keys)


def fmt(x):
    return "" if x is None else ("%.2f" % x)


def safe_cell(value):
    """Neutralise spreadsheet formulas in text cells (numbers we format ourselves are left alone)."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    text = str(value)
    if text.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def to_csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for row in rows:
        w.writerow([safe_cell(c) for c in row])
    return buf.getvalue()


def plan_csv(cur, rows, excluded):
    header = ["Invoice Number", "Installment", "Supplier", "Site", "Tier", "Pay Date", "Due Date",
              "Days Early", "Unpaid Amount (%s)" % cur, "Discount (%s)" % cur, "Cash Paid Early (%s)" % cur,
              "Annualised Yield %", "Net Benefit (%s)" % cur, "Policy", "Approval Required",
              "New Payment Priority (%d)" % PLAN_PRIORITY]
    out = []
    for r in rows:
        out.append([r["invoiceNumber"], r["installmentNumber"], r["supplierName"], r["supplierSite"], r["tier"],
                    r["payDate"], r["dueDate"], r["daysEarly"], fmt(r["unpaidAmount"]), fmt(r["discountAmount"]),
                    fmt(r["cashPaidEarly"]), fmt(r["annualisedYieldPct"]), fmt(r["netBenefit"]), r["policy"],
                    "Yes" if r["approvalRequired"] else "No", r["newPriority"]])
    for e in excluded:
        out.append([e["invoiceNumber"], e["installmentNumber"], e["supplierName"], e["supplierSite"], "", "",
                    e["dueDate"], "", fmt(e["unpaidAmount"]), "", "", "", "", "Excluded: " + e["reason"], "", ""])
    return to_csv(header, out)


SCENARIO_LABELS = (("baseline", "Baseline (all on due date)"), ("recommended", "Recommended"),
                   ("budgetPlus20", "Budget +20%"))


def scenario_csv(cur, scenarios):
    header = ["Scenario", "Budget (%s)" % cur, "Discounts Captured (%s)" % cur, "Cost of Early Cash (%s)" % cur,
              "Net Benefit (%s)" % cur, "Early Cash Used (%s)" % cur, "Budget Utilisation %",
              "Installments Paid Early", "Forced", "Needing Approval", "Amount-Weighted Days Early",
              "Plan Approval Required"]
    out = []
    for key, label in SCENARIO_LABELS:
        m = scenarios.get(key)
        if m is None:
            continue
        out.append([label, "Unconstrained" if m["budget"] is None else fmt(m["budget"]),
                    fmt(m["discountsCaptured"]), fmt(m["costOfEarlyCash"]), fmt(m["netBenefit"]),
                    fmt(m["earlyCashUsed"]), fmt(m["budgetUtilisationPct"]), m["installmentsEarly"],
                    m["forcedCount"], m["approvalCount"], "%.1f" % m["amountWeightedDaysEarly"],
                    "Yes" if m["planApprovalRequired"] else "No"])
    return to_csv(header, out)


def compute(envelope, stage):
    ctx = build(envelope, stage)
    pol = parse_policy(envelope.get("policy"), stage)
    apply_policy(ctx, pol)
    req = ctx["request"]
    budget = req["budget"]
    scn = {
        "baseline": run_scenario(ctx, 0.0, baseline=True),
        "recommended": run_scenario(ctx, budget),
        "budgetPlus20": None if budget is None else run_scenario(ctx, budget * 1.2),
    }
    rec = scn["recommended"]
    scenarios = {k: (None if v is None else metrics(v, pol)) for k, v in scn.items()}
    warnings = list(ctx["warnings"])
    if rec["forcedExceedsBudget"]:
        warnings.append("forced early payments exceed budget")
    if budget is None:
        warnings.append("no budget given: the recommendation is unconstrained (every beneficial option) and "
                        "shows the cash needed; Budget +20% does not apply")
    weekly_rows, weekly_warns = weekly_check(rec["chosen"], req["weeklyBudgets"])
    warnings.extend(weekly_warns)
    rows = [row_of(o) for o in rec["chosen"]]
    excluded, rejected = exclusions(ctx, rec["chosen"])
    pay_dates = sorted(r["payDate"] for r in rows)
    return ctx, pol, {
        "request": request_echo(req),
        "currency": req["currency"],
        "policy": {k: pol[k] for k in ("hurdleRatePct", "planApprovalThreshold", "minDaysEarly",
                                       "singlePaymentApprovalLimit")},
        "counts": dict(ctx["counts"], recommended=len(rows), excluded=len(excluded)),
        "scenarios": scenarios,
        "recommended": {
            "rows": rows,
            "totalEarlyCash": scenarios["recommended"]["earlyCashUsed"],
            "earliestPayDate": pay_dates[0] if pay_dates else None,
            "latestPayDate": pay_dates[-1] if pay_dates else None,
            "planApprovalRequired": scenarios["recommended"]["planApprovalRequired"],
            "planApprovalReasons": scenarios["recommended"]["planApprovalReasons"],
            "newPriority": PLAN_PRIORITY,
        },
        "excluded": excluded,
        "rejectedOptions": rejected,
        "weeklyCheck": weekly_rows,
        "planHash": plan_hash(rec["chosen"]),
        "inputHash": sha256_json(envelope, sort_keys=True),
        "warnings": warnings,
    }


def stage_solve(envelope):
    _ctx, _pol, report = compute(envelope, "solve")
    cur = report["currency"]
    return {
        "status": "success",
        "stage": "solve",
        "report": report,
        "files": {
            "payment-plan.csv": plan_csv(cur, report["recommended"]["rows"], report["excluded"]),
            "scenario-comparison.csv": scenario_csv(cur, report["scenarios"]),
        },
    }


def stage_verify(envelope, expected):
    if not expected:
        raise InputError("verify", "verify needs --plan-hash <hash>")
    _ctx, _pol, report = compute(envelope, "verify")
    actual = report["planHash"]
    rows = report["recommended"]["rows"]
    out = {
        "status": "success",
        "stage": "verify",
        "matches": actual == expected.strip(),
        "expected": expected.strip(),
        "actual": actual,
        "rows": rows,
        "planApprovalRequired": report["recommended"]["planApprovalRequired"],
        "planApprovalReasons": report["recommended"]["planApprovalReasons"],
        "totalEarlyCash": report["recommended"]["totalEarlyCash"],
        "latestPayDate": report["recommended"]["latestPayDate"],
        "earliestPayDate": report["recommended"]["earliestPayDate"],
    }
    if out["matches"]:
        out["actionInput"] = {
            "planHash": actual,
            "totalEarlyCash": report["recommended"]["totalEarlyCash"],
            "approvalRequired": report["recommended"]["planApprovalRequired"],
            "rows": [{"invoiceId": r["invoiceId"], "installmentNumber": r["installmentNumber"],
                      "newPriority": r["newPriority"], "cashPaidEarly": r["cashPaidEarly"],
                      "approvalRequired": r["approvalRequired"]} for r in rows],
        }
        out["rollbackRows"] = [{"invoiceId": r["invoiceId"], "installmentNumber": r["installmentNumber"],
                                "previousPriority": r["currentPriority"]} for r in rows]
    return out


# --------------------------------------------------------------------------- CLI

def main(argv, stdin):
    stage = argv[0] if argv else ""
    if stage not in ("prepare", "solve", "verify"):
        return 1, {"status": "failure", "stage": stage or "cli",
                   "message": "usage: cash_release.py {prepare|solve|verify} [--plan-hash H]"}
    expected = None
    if "--plan-hash" in argv:
        i = argv.index("--plan-hash")
        expected = argv[i + 1] if i + 1 < len(argv) else ""
    try:
        text = stdin.read()
        try:
            envelope = json.loads(text)
        except ValueError as exc:
            raise InputError(stage, "stdin is not valid JSON: %s" % exc)
        if stage == "prepare":
            return 0, stage_prepare(envelope)
        if stage == "solve":
            return 0, stage_solve(envelope)
        return 0, stage_verify(envelope, expected)
    except InputError as exc:
        return 1, {"status": "failure", "stage": exc.stage, "message": exc.message}


if __name__ == "__main__":
    code, result = main(sys.argv[1:], sys.stdin)
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.exit(code)
