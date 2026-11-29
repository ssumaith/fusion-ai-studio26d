"""Tests for check_faithfulness.py.  Run:  cd evals && python3 -m unittest -v test_check_faithfulness"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "cash-release-optimizer", "tests"))

import check_faithfulness as cf  # noqa: E402

REPORT = {
    "request": {"bu": "US1", "currency": "USD", "asOfDate": "2026-12-01", "horizonEnd": "2026-12-31",
                "horizonDays": 30, "budget": 100000.0},
    "policy": {"hurdleRatePct": 12.0, "planApprovalThreshold": 500000.0},
    "scenarios": {"recommended": {"netBenefit": 1405.48, "earlyCashUsed": 97000.0, "installmentsEarly": 2,
                                  "budgetUtilisationPct": 97.0, "discountsCaptured": 3000.0},
                  "budgetPlus20": {"netBenefit": 2761.1, "earlyCashUsed": 1412000.0}},
    "recommended": {"rows": [{"invoiceNumber": "INV-1001", "tier": 1, "annualisedYieldPct": 22.58,
                              "netBenefit": -154.25, "payDate": "2026-12-11"}]},
    "planHash": "9f2c4be0a1d3c5e7f9a1b3c5d7e9f1a3b5c7d9e1f3a5b7c9d1e3f5a7b9c1d3e5",
    "warnings": ["week 2026-W50: early cash 150000.00 is over its weekly budget 100000.00"],
}


def flagged_texts(answer, report=REPORT):
    return [f["text"] for f in cf.check(answer, report)]


class ExtractAndMatch(unittest.TestCase):

    def test_faithful_answer_passes(self):
        answer = ("For BU US1 over the next 30 days, pay 2 installments early using USD 97,000 of the "
                  "USD 100,000 budget (97.0% used). Net benefit is USD 1,405.48 from discounts of $3,000. "
                  "The hurdle rate is 12%. Plan reference: 9f2c4be0a1d3c5e7f9a1b3c5d7e9f1a3b5c7d9e1f3a5b7c9d1e3f5a7b9c1d3e5.")
        self.assertEqual(flagged_texts(answer), [])

    def test_invented_number_flagged(self):
        self.assertEqual(flagged_texts("This saves USD 2,500 a year."), ["2,500"])

    def test_money_rounds_to_whole_units(self):
        self.assertEqual(flagged_texts("Net benefit about USD 1,405."), [])
        self.assertEqual(flagged_texts("Net benefit about USD 1,407."), ["1,407"])

    def test_suffixes_and_currency_symbols(self):
        self.assertEqual(flagged_texts("Budget $100k; the Budget +20% scenario uses USD 1.4M."), [])
        self.assertEqual(flagged_texts("Add 25% more budget."), ["25%"])
        self.assertEqual(flagged_texts("Budget €100K and USD 1.41M."), [])
        self.assertEqual(flagged_texts("Budget USD 250k."), ["250k"])

    def test_percent_one_decimal(self):
        self.assertEqual(flagged_texts("Yield 22.6%."), [])
        self.assertEqual(flagged_texts("Yield 22.58 %."), [])
        self.assertEqual(flagged_texts("Yield 22.7%."), ["22.7%"])

    def test_counts_are_exact(self):
        self.assertEqual(flagged_texts("Pay 2 installments early."), [])
        self.assertEqual(flagged_texts("Pay 3 installments early."), ["3"])

    def test_ignored_tokens(self):
        answer = ("Invoice INV-1001 (tier 1, tiers 1 and 2) for supplier S10 in FY2026 pays on 2026-12-11, "
                  "11 Dec 2026 or Dec 11, 2026, week 2026-W50, 1st and 2nd discount, in 2026.")
        self.assertEqual(flagged_texts(answer), [])

    def test_negative_and_absolute_values(self):
        self.assertEqual(flagged_texts("A forced payment costs 154.25 more than it saves (-154.25)."), [])

    def test_numbers_inside_report_strings_count(self):
        self.assertEqual(flagged_texts("Week 2026-W50 has USD 150,000.00 against 100,000.00."), [])

    def test_long_numeric_id_is_checked(self):
        self.assertEqual(flagged_texts("Invoice id 300100662272584."), ["300100662272584"])


class CommandLine(unittest.TestCase):

    def run_cli(self, answer, report):
        with tempfile.TemporaryDirectory() as tmp:
            a, r = os.path.join(tmp, "answer.txt"), os.path.join(tmp, "report.json")
            with open(a, "w") as fh:
                fh.write(answer)
            with open(r, "w") as fh:
                json.dump(report, fh)
            return subprocess.run([sys.executable, os.path.join(HERE, "check_faithfulness.py"), a, r, "--json"],
                                  capture_output=True, text=True)

    def test_exit_codes(self):
        ok = self.run_cli("Net benefit USD 1,405.48.", REPORT)
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertTrue(json.loads(ok.stdout)["faithful"])
        bad = self.run_cli("Net benefit USD 9,999.", REPORT)
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(json.loads(bad.stdout)["flagged"][0]["text"], "9,999")
        usage = subprocess.run([sys.executable, os.path.join(HERE, "check_faithfulness.py")],
                               capture_output=True, text=True)
        self.assertEqual(usage.returncode, 2)

    def test_end_to_end_with_real_solver_output(self):
        import fixtures as fx
        insts = [fx.inst(100000, number="A"), fx.inst(50000, terms=((3, 10),), net=60, number="B"),
                 fx.inst(50000, terms=((3, 10),), net=60, number="C")]
        env, out = fx.solve(fx.envelope(insts, 100000))
        rec = out["report"]["scenarios"]["recommended"]
        answer = ("Pay invoices B and C early (2 installments) at their first discount on %s, using USD %s of the "
                  "USD 100,000 budget, for a net benefit of USD %s. Invoice A is not paid early: the budget was "
                  "better spent elsewhere. With 20%% more budget the net benefit is USD %s."
                  % (out["report"]["recommended"]["earliestPayDate"], format(rec["earlyCashUsed"], ",.0f"),
                     format(rec["netBenefit"], ",.2f"),
                     format(out["report"]["scenarios"]["budgetPlus20"]["netBenefit"], ",.2f")))
        self.assertEqual(cf.check(answer, out), [], answer)
        self.assertNotEqual(cf.check(answer + " That is USD 4,321 better than greedy.", out), [])


if __name__ == "__main__":
    unittest.main()
