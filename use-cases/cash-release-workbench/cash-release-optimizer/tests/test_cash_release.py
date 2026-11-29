"""Unit and golden tests for cash_release.py.

Run:  cd cash-release-optimizer && python3 -m unittest discover -s tests -v
"""

import csv
import io
import itertools
import json
import os
import random
import subprocess
import sys
import time
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as fx  # noqa: E402
from fixtures import inst, supplier, envelope, solve, call, day  # noqa: E402

SCRIPT = os.path.join(fx.SCRIPTS, "cash_release.py")


def rows(out):
    return out["report"]["recommended"]["rows"]


def excluded_by_number(out):
    return {e["invoiceNumber"]: e for e in out["report"]["excluded"]}


class GoldenScenarios(unittest.TestCase):

    def test_G1_basic_capture(self):
        env, out = solve(envelope([inst(100000, number="A")], 200000))
        r = rows(out)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["tier"], 1)
        self.assertEqual(r[0]["daysEarly"], 20)
        self.assertAlmostEqual(r[0]["netBenefit"], 1355.62, delta=0.01)
        self.assertAlmostEqual(r[0]["annualisedYieldPct"], 37.24, delta=0.01)
        rec = out["report"]["scenarios"]["recommended"]
        self.assertAlmostEqual(rec["netBenefit"], 1355.62, delta=0.01)
        self.assertEqual(rec["earlyCashUsed"], 98000.0)
        self.assertEqual(rec["discountsCaptured"], 2000.0)
        self.assertEqual(rec["budgetUtilisationPct"], 49.0)
        self.assertEqual(out["report"]["scenarios"]["baseline"]["installmentsEarly"], 0)
        self.assertEqual(out["report"]["scenarios"]["budgetPlus20"]["budget"], 240000.0)

    def test_G2_below_hurdle(self):
        env, out = solve(envelope([inst(100000, terms=((0.5, 10),), number="B")], 200000))
        self.assertEqual(rows(out), [])
        e = excluded_by_number(out)["B"]
        self.assertEqual(e["reason"], "below hurdle")
        self.assertAlmostEqual(e["tierReasons"][0]["annualisedYieldPct"], 9.17, delta=0.01)

    def test_G3_dp_beats_greedy(self):
        insts = [inst(100000, terms=((2, 10),), net=30, number="A"),
                 inst(50000, terms=((3, 10),), net=60, number="B"),
                 inst(50000, terms=((3, 10),), net=60, number="C")]
        env, out = solve(envelope(insts, 100000))
        chosen = sorted(r["invoiceNumber"] for r in rows(out))
        self.assertEqual(chosen, ["B", "C"])
        for r in rows(out):
            self.assertAlmostEqual(r["netBenefit"], 702.74, delta=0.01)
            self.assertEqual(r["cashPaidEarly"], 48500.0)
            self.assertAlmostEqual(r["annualisedYieldPct"], 22.58, delta=0.01)
        dp_total = out["report"]["scenarios"]["recommended"]["netBenefit"]
        self.assertAlmostEqual(dp_total, 1405.48, delta=0.01)
        greedy_total, picks = fx.greedy_by_yield(insts, 100000)
        self.assertEqual([p[0] for p in picks], [insts[0]["invoiceId"]])
        self.assertAlmostEqual(greedy_total, 1355.62, delta=0.01)
        self.assertGreaterEqual(dp_total, greedy_total)
        self.assertEqual(excluded_by_number(out)["A"]["reason"], "budget exhausted")

    def test_G4_best_of_tiers(self):
        i = inst(100000, terms=((2, 10), (1, 20)), net=30, number="T")
        env, out = solve(envelope([i], 200000))
        self.assertEqual(rows(out)[0]["tier"], 1)
        rej = [x for x in out["report"]["rejectedOptions"] if x["invoiceNumber"] == "T"]
        self.assertEqual(len(rej), 1)
        self.assertEqual(rej[0]["tier"], 2)
        self.assertEqual(rej[0]["reason"], "better tier chosen")
        # Hand check: 1,000 - 99,000 x 0.12 x 10/365 = 674.52 (the prompt's 674.47 is a typo)
        self.assertAlmostEqual(rej[0]["netBenefit"], 674.52, delta=0.01)

    def test_G5_forced_small_business(self):
        insts = [inst(100000, terms=((0.5, 10),), supplier="SB", number="SB1")]
        env, out = solve(envelope(insts, 200000, suppliers=[supplier("SB", small=True)]))
        r = rows(out)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["tier"], 1)
        self.assertEqual(r[0]["policyCode"], 2)
        self.assertEqual(r[0]["policy"], "Forced by policy")
        self.assertAlmostEqual(r[0]["netBenefit"], -154.25, delta=0.01)  # below hurdle, still forced
        self.assertEqual(out["report"]["scenarios"]["baseline"]["forcedCount"], 1)
        self.assertFalse(out["report"]["scenarios"]["baseline"]["planApprovalRequired"])

    def test_G5_forced_cash_comes_off_budget_first(self):
        insts = [inst(100000, terms=((0.5, 10),), supplier="SB", number="SB1"),
                 inst(100000, terms=((2, 10),), supplier="N", number="N1")]
        sups = [supplier("SB", small=True), supplier("N")]
        env, out = solve(envelope(insts, 150000, suppliers=sups))
        # forced uses 99,500; 50,500 left is not enough for N1 (98,000)
        self.assertEqual([r["invoiceNumber"] for r in rows(out)], ["SB1"])
        self.assertEqual(excluded_by_number(out)["N1"]["reason"], "budget exhausted")
        env, out = solve(envelope(insts, 197500, suppliers=sups))
        self.assertEqual(sorted(r["invoiceNumber"] for r in rows(out)), ["N1", "SB1"])

    def test_G5_lowest_forced_tier_taken(self):
        i = inst(100000, terms=((0.5, 10), (0.25, 20)), supplier="SB", number="SB2")
        env, out = solve(envelope([i], 200000, suppliers=[supplier("SB", small=True)]))
        self.assertEqual(rows(out)[0]["tier"], 1)
        rej = out["report"]["rejectedOptions"][0]
        self.assertEqual(rej["reason"], "another tier forced by policy")

    def test_G6_forced_exceeds_budget(self):
        insts = [inst(100000, terms=((0.5, 10),), supplier="SB", number="F1"),
                 inst(100000, terms=((0.5, 10),), supplier="SB", number="F2"),
                 inst(100000, terms=((2, 10),), supplier="N", number="OPT")]
        sups = [supplier("SB", small=True), supplier("N")]
        env, out = solve(envelope(insts, 150000, suppliers=sups))
        self.assertEqual(sorted(r["invoiceNumber"] for r in rows(out)), ["F1", "F2"])
        self.assertIn("forced early payments exceed budget", out["report"]["warnings"])
        self.assertTrue(out["report"]["recommended"]["planApprovalRequired"])
        self.assertIn("forced early payments exceed budget", out["report"]["recommended"]["planApprovalReasons"])
        self.assertEqual(excluded_by_number(out)["OPT"]["reason"], "budget exhausted")
        self.assertFalse(out["report"]["scenarios"]["baseline"]["forcedExceedsBudget"])

    def test_G7_ineligible_never_proposed(self):
        insts = [inst(100000, eligible=False, reason="on hold", number="H"),
                 inst(100000, eligible=False, reason="needs revalidation", number="V"),
                 inst(100000, eligible=False, reason="needs approval", number="P"),
                 inst(100000, discount_days=[day(-2)], number="X"),
                 inst(100000, number="OK")]
        env, out = solve(envelope(insts, 10000000))
        self.assertEqual([r["invoiceNumber"] for r in rows(out)], ["OK"])
        ex = excluded_by_number(out)
        self.assertEqual(ex["H"]["reason"], "ineligible: on hold")
        self.assertEqual(ex["V"]["reason"], "ineligible: needs revalidation")
        self.assertEqual(ex["P"]["reason"], "ineligible: needs approval")
        self.assertEqual(ex["X"]["reason"], "discount date passed")
        code, prep = call("prepare", envelope(insts, 10000000))
        self.assertEqual(len(prep["policyRequests"]), 1)  # ineligible ones never reach policy

    def test_G8_single_payment_approval(self):
        big = inst(255001, terms=((2, 10),), discount_amounts=[5000], number="BIG")      # cash 250,001
        edge = inst(255000, terms=((2, 10),), discount_amounts=[5000], number="EDGE")    # cash 250,000
        env, out = solve(envelope([big, edge], 10000000))
        by = {r["invoiceNumber"]: r for r in rows(out)}
        self.assertEqual(by["BIG"]["cashPaidEarly"], 250001.0)
        self.assertEqual(by["BIG"]["policyCode"], 3)
        self.assertTrue(by["BIG"]["approvalRequired"])
        self.assertEqual(by["EDGE"]["policyCode"], 1)
        self.assertFalse(by["EDGE"]["approvalRequired"])
        self.assertEqual(out["report"]["scenarios"]["recommended"]["approvalCount"], 1)
        self.assertTrue(out["report"]["recommended"]["planApprovalRequired"])

    def test_G8_plan_total_approval(self):
        insts = [inst(100000, number="P%d" % k) for k in range(6)]      # 6 x 98,000 = 588,000
        env, out = solve(envelope(insts, 1000000))
        self.assertEqual(len(rows(out)), 6)
        self.assertEqual(out["report"]["scenarios"]["recommended"]["approvalCount"], 0)
        self.assertTrue(out["report"]["recommended"]["planApprovalRequired"])
        self.assertIn("total early cash exceeds the plan approval threshold",
                      out["report"]["recommended"]["planApprovalReasons"])
        env, out = solve(envelope(insts[:5], 1000000))                  # 490,000
        self.assertFalse(out["report"]["recommended"]["planApprovalRequired"])

    def test_G8_forced_over_single_limit_needs_approval(self):
        i = inst(300000, terms=((0.5, 10),), supplier="SB", number="SBBIG")
        env, out = solve(envelope([i], 1000000, suppliers=[supplier("SB", small=True)]))
        r = rows(out)[0]
        self.assertEqual(r["policyCode"], 2)
        self.assertTrue(r["approvalRequired"])
        self.assertEqual(r["policy"], "Forced by policy (needs approval)")


class SolverBehaviour(unittest.TestCase):

    def test_budget_rounding_never_exceeds_budget(self):
        rnd = random.Random(7)
        for trial in range(40):
            insts = [inst(rnd.randint(1000, 400000) + rnd.random(), terms=((rnd.choice([1, 2, 3]), 10),),
                          net=rnd.choice([30, 45, 60])) for _ in range(25)]
            budget = round(rnd.uniform(50000, 2000000), 2)
            env, out = solve(envelope(insts, budget))
            used = sum(r["cashPaidEarly"] for r in rows(out))
            self.assertLessEqual(used, budget + 1e-6, "trial %d" % trial)
            self.assertLessEqual(out["report"]["scenarios"]["budgetPlus20"]["earlyCashUsed"], budget * 1.2 + 1e-6)

    def test_dp_is_exact_against_brute_force(self):
        rnd = random.Random(11)
        for trial in range(30):
            insts = []
            for _ in range(5):
                amt = rnd.randint(500, 2000)
                n_tiers = rnd.randint(1, 3)
                days = sorted(rnd.sample(range(3, 25), n_tiers))
                amounts = sorted((rnd.randint(1, 40) for _ in range(n_tiers)), reverse=True)
                insts.append(inst(amt, terms=tuple((0, d) for d in days), discount_amounts=amounts, net=30))
            budget = rnd.randint(500, 4000)   # step = 1 unit, integer cash -> DP has no rounding loss
            env, out = solve(envelope(insts, budget))
            # independent brute force
            per_inst = []
            for i in insts:
                due = date.fromisoformat(i["dueDate"])
                opts = [(0.0, 0.0)]
                for d in i["discounts"]:
                    days_early = (due - date.fromisoformat(d["date"])).days
                    frac = d["amount"] / i["grossAmount"]
                    yld = round(100 * frac / (1 - frac) * 365 / days_early, 4)
                    cash = i["unpaidAmount"] - d["amount"]
                    b = d["amount"] - cash * 0.12 * days_early / 365
                    if yld >= 12 and b > 0:
                        opts.append((cash, b))
                per_inst.append(opts)
            best = 0.0
            for combo in itertools.product(*per_inst):
                if sum(c for c, _ in combo) <= budget:
                    best = max(best, sum(b for _, b in combo))
            self.assertAlmostEqual(out["report"]["scenarios"]["recommended"]["netBenefit"], round(best, 2),
                                   delta=0.011, msg="trial %d" % trial)

    def test_unconstrained_mode(self):
        insts = [inst(100000, number="A"), inst(50000, terms=((3, 10),), net=60, number="B"),
                 inst(100000, terms=((0.5, 10),), number="LOW")]
        env, out = solve(envelope(insts, None))
        self.assertEqual(sorted(r["invoiceNumber"] for r in rows(out)), ["A", "B"])
        sc = out["report"]["scenarios"]
        self.assertIsNone(sc["budgetPlus20"])
        self.assertIsNone(sc["recommended"]["budget"])
        self.assertIsNone(sc["recommended"]["budgetUtilisationPct"])
        self.assertEqual(sc["recommended"]["earlyCashUsed"], 146500.0)
        self.assertTrue(any("no budget given" in w for w in out["report"]["warnings"]))
        self.assertIn("Unconstrained", out["files"]["scenario-comparison.csv"])
        self.assertNotIn("Budget +20%", out["files"]["scenario-comparison.csv"])

    def test_plan_hash_independent_of_input_order(self):
        insts = [inst(rnd_amt, terms=((2, 10),), net=30) for rnd_amt in (90000, 120000, 70000, 150000, 50000)]
        e1, o1 = solve(envelope(insts, 300000))
        shuffled = list(reversed(insts))
        e2, o2 = solve(envelope(shuffled, 300000))
        self.assertEqual(o1["report"]["planHash"], o2["report"]["planHash"])
        self.assertNotEqual(o1["report"]["inputHash"], o2["report"]["inputHash"])
        e3, o3 = solve(envelope(insts, 300000))
        self.assertEqual(o1["report"]["inputHash"], o3["report"]["inputHash"])

    def test_capability_failure_propagates(self):
        env = envelope([inst(100000)], 100000)
        env["installments"] = {"status": "error", "message": "REST 503 from invoices"}
        code, out = call("prepare", env)
        self.assertEqual(code, 1)
        self.assertEqual(out["status"], "failure")
        self.assertIn("REST 503 from invoices", out["message"])
        env = envelope([inst(100000)], 100000)
        env["policy"] = {"status": "failure", "message": "policy model not published"}
        code, out = call("solve", env)
        self.assertEqual(code, 1)
        self.assertIn("policy model not published", out["message"])

    def test_bare_list_and_string_results_accepted(self):
        env = envelope([inst(100000)], 200000, wrap=False)
        env["installments"] = json.dumps(env["installments"])
        env2, out = solve(env)
        self.assertEqual(len(rows(out)), 1)

    def test_mixed_currency_rejected_in_prepare(self):
        env = envelope([inst(100000), inst(100000, currency="EUR")], 100000)
        code, out = call("prepare", env)
        self.assertEqual(code, 1)
        self.assertIn("mixed currencies", out["message"])
        env = envelope([inst(100000, currency="EUR")], 100000)
        code, out = call("prepare", env)
        self.assertEqual(code, 1)

    def test_missing_policy_decision_is_blocked_with_warning(self):
        env = envelope([inst(100000, number="M")], 200000)
        env2, out = solve(env, policy_fn=lambda reqs: fx.simulate_policy([]))
        self.assertEqual(rows(out), [])
        self.assertEqual(excluded_by_number(out)["M"]["reason"], "no policy decision")
        self.assertTrue(any("no decision" in w for w in out["report"]["warnings"]))

    def test_too_few_days_reason(self):
        env, out = solve(envelope([inst(100000, terms=((1, 29),), number="D")], 200000))
        self.assertEqual(excluded_by_number(out)["D"]["reason"], "too few days early")

    def test_missing_supplier_profile_warns(self):
        env, out = solve(envelope([inst(100000)], 200000, suppliers=[]))
        self.assertTrue(any("no supplier profile" in w for w in out["report"]["warnings"]))

    def test_discount_after_horizon_and_no_discount(self):
        insts = [inst(100000, terms=((2, 40),), net=60, number="LATE"), inst(100000, terms=(), number="NONE")]
        env, out = solve(envelope(insts, 200000))
        ex = excluded_by_number(out)
        self.assertEqual(ex["LATE"]["reason"], "discount date after horizon")
        self.assertEqual(ex["NONE"]["reason"], "no discount offered")

    def test_weekly_check_warns_only(self):
        insts = [inst(100000, number="W1"), inst(100000, number="W2")]
        wk = fx.cash_release.iso_week(date.fromisoformat(day(10)))
        env, out = solve(envelope(insts, 500000, weekly={wk: 100000}))
        self.assertEqual(len(rows(out)), 2)  # not enforced
        self.assertTrue(any(wk in w and "weekly budget" in w for w in out["report"]["warnings"]))
        self.assertTrue(out["report"]["weeklyCheck"][0]["overBudget"])

    def test_csv_formula_safety(self):
        evil = "=HYPERLINK(\"http://x\",\"click\")"
        insts = [inst(100000, supplier_name=evil, number="  @SUM(A1)"),
                 inst(100000, supplier_name="+cmd", number="-1", eligible=False, reason="on hold")]
        env, out = solve(envelope(insts, 200000))
        cells = [c for row in csv.reader(io.StringIO(out["files"]["payment-plan.csv"])) for c in row]
        for c in cells:
            if c.lstrip()[:1] in ("=", "+", "@") or (c.lstrip()[:1] == "-" and not _is_number(c)):
                self.fail("unsafe cell: %r" % c)
        self.assertIn("'" + evil, cells)
        self.assertIn("'  @SUM(A1)", cells)
        self.assertIn("Excluded: ineligible: on hold", cells)
        self.assertNotIn("\r", out["files"]["payment-plan.csv"])

    def test_csv_headers(self):
        env, out = solve(envelope([inst(100000)], 200000))
        header = out["files"]["payment-plan.csv"].splitlines()[0]
        self.assertEqual(header, "Invoice Number,Installment,Supplier,Site,Tier,Pay Date,Due Date,Days Early,"
                                 "Unpaid Amount (USD),Discount (USD),Cash Paid Early (USD),Annualised Yield %,"
                                 "Net Benefit (USD),Policy,Approval Required,New Payment Priority (1)")
        sc = out["files"]["scenario-comparison.csv"].splitlines()
        self.assertEqual(len(sc), 4)

    def test_request_echo(self):
        env, out = solve(envelope([inst(100000)], 200000))
        self.assertEqual(out["report"]["request"]["bu"], "US1")
        self.assertEqual(out["report"]["request"]["horizonEnd"], day(30))

    def test_horizon_days_default_and_limit(self):
        env = envelope([inst(100000)], 200000)
        del env["request"]["horizonEnd"]
        env2, out = solve(env)                              # default 30 days
        self.assertEqual(out["report"]["request"]["horizonEnd"], day(30))
        env["request"]["horizonDays"] = 5                   # discount on day 10 is now after the horizon
        env2, out = solve(env)
        self.assertEqual(out["report"]["excluded"][0]["reason"], "discount date after horizon")
        env["request"]["horizonDays"] = 93
        code, out = call("prepare", env)
        self.assertEqual(code, 1)
        self.assertIn("92", out["message"])

    def test_cli_round_trip(self):
        env, _ = solve(envelope([inst(100000), inst(60000, terms=((3, 10),), net=60)], 150000))
        text = json.dumps(env)
        p = subprocess.run([sys.executable, SCRIPT, "solve"], input=text, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        h = json.loads(p.stdout)["report"]["planHash"]
        p = subprocess.run([sys.executable, SCRIPT, "verify", "--plan-hash", h], input=text,
                           capture_output=True, text=True)
        v = json.loads(p.stdout)
        self.assertEqual(p.returncode, 0)
        self.assertTrue(v["matches"])
        self.assertEqual(v["actionInput"]["planHash"], h)
        self.assertEqual(len(v["actionInput"]["rows"]), len(v["rows"]))
        self.assertEqual(len(v["rollbackRows"]), len(v["rows"]))
        p = subprocess.run([sys.executable, SCRIPT, "verify", "--plan-hash", "0" * 64], input=text,
                           capture_output=True, text=True)
        v = json.loads(p.stdout)
        self.assertFalse(v["matches"])
        self.assertNotIn("actionInput", v)
        p = subprocess.run([sys.executable, SCRIPT, "solve"], input="not json", capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["status"], "failure")
        p = subprocess.run([sys.executable, SCRIPT, "verify"], input=text, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)

    def test_timing_500_installments_3_tiers(self):
        rnd = random.Random(3)
        insts = []
        for k in range(500):
            amt = rnd.randint(5000, 300000)
            insts.append(inst(amt, terms=((rnd.choice([2, 2.5, 3]), 5), (rnd.choice([1, 1.5]), 12),
                                          (rnd.choice([0.5, 0.75]), 20)), net=rnd.choice([30, 45, 60])))
        total = sum(i["grossAmount"] for i in insts)
        env, _ = solve(envelope(insts, None))
        env["request"]["budget"] = round(total * 0.4, 2)
        start = time.perf_counter()
        code, out = call("solve", env)
        elapsed = time.perf_counter() - start
        print("\n    timing: 500 installments x 3 tiers solved in %.2f s (3 scenarios)" % elapsed)
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 20.0)


BOUNDARY_CSV = os.path.join(os.path.dirname(fx.HERE), "..", "fusion", "policy", "boundary-tests.csv")


class PolicySimulatorMatchesBoundaryTests(unittest.TestCase):
    """Keeps the test policy simulator identical to the published policy's boundary table."""

    @unittest.skipUnless(os.path.exists(BOUNDARY_CSV), "boundary-tests.csv not next to the skill")
    def test_simulator_matches_boundary_table(self):
        constants = {"hurdleRatePct": fx.HURDLE, "planApprovalThreshold": fx.PLAN_THRESHOLD,
                     "singlePaymentApprovalLimit": fx.SINGLE_LIMIT, "minDaysEarly": fx.MIN_DAYS}
        with open(BOUNDARY_CSV, newline="") as fh:
            rows_ = list(csv.DictReader(fh))
        self.assertGreaterEqual(len(rows_), 14)
        for row in rows_:
            if row["function"] == "earlyPaymentDecision":
                req = {"key": row["case"], "smallBusiness": int(row["smallBusiness"]),
                       "strategic": int(row["strategic"]), "annualisedYieldPct": float(row["annualisedYieldPct"]),
                       "daysEarly": float(row["daysEarly"]), "amount": float(row["amount"])}
                code = fx.simulate_policy([req])["decisions"][0]["code"]
                self.assertEqual(code, int(row["expected"]), row["case"])
            else:
                self.assertEqual(constants[row["function"]], float(row["expected"]), row["case"])


def _is_number(text):
    try:
        float(text)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    unittest.main()
