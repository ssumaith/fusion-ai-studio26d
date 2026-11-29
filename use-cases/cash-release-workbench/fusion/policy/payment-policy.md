# Early Payment Discount Policy (DRAFT for Finance confirmation)

Policy template: **Payment Policies-WIP**. Policy owner: Finance (Treasury / AP). All numbers are draft values to
be confirmed by Finance before publishing. This text is the policy document uploaded to Oracle Policy Models; the
functions below are generated from it and must pass `boundary-tests.csv` before the policy is published.

## 1. Purpose

Decide, for each early-payment option on an Accounts Payable installment, whether the company may pay early to
take the supplier's discount. An option is one discount tier of one installment: a discount amount available if
the installment is paid by the discount date.

## 2. Definitions

- **Annualised yield (%)**: the return of taking the discount, expressed per year, as supplied in the request.
- **Days early**: the number of days between the discount date and the due date, as supplied in the request.
- **Amount**: the cash that would be paid early (the unpaid amount minus the discount), as supplied.
- **Small-business supplier**: a supplier flagged as small business (input `smallBusiness` = 1).
- **Strategic supplier**: a supplier flagged as strategic (input `strategic` = 1).

The policy uses these inputs as given and never recalculates them.

## 3. Rules (apply in this order; the first rule that applies decides)

1. **Too few days.** If days early is less than **2**, the option is **blocked** (0). This applies to every
   supplier, including small-business suppliers.
2. **Small-business suppliers.** Otherwise, if the supplier is a small-business supplier, the option is
   **forced early** (2): the company always pays small-business suppliers at their discount date, whatever the
   yield.
3. **Hurdle rate.** Otherwise, if the annualised yield is **less than 12%**, the option is **blocked** (0). A yield
   of exactly 12% meets the hurdle.
4. **Large single payment.** Otherwise, if the amount is **greater than USD 250,000**, the option is
   **allowed with approval** (3). An amount of exactly 250,000 does not need approval.
5. **Otherwise** the option is **allowed** (1).
6. **Strategic suppliers.** Being strategic never blocks an option that rules 1–5 allow, and never allows an
   option that rules 1–5 block. (Rule 6 does not change any outcome; it is stated so the generator does not invent
   one.)

Plan-level rule (applied by the solver and the action workflow, not per option):

7. A plan whose total early payment is **greater than USD 500,000** needs approval as a whole.
8. A forced small-business payment above the single-payment limit also needs approval (the solver flags it,
   because rule 2 returns 2 before rule 4 is reached).

## 4. Functions (template Payment Policies-WIP)

All inputs and outputs are **Number**.

| Function | Inputs | Returns |
|---|---|---|
| `earlyPaymentDecision` | `smallBusiness` (0/1), `strategic` (0/1), `annualisedYieldPct`, `daysEarly`, `amount` | 0 = blocked, 1 = allowed, 2 = forced early, 3 = allowed with approval (rules 1–6) |
| `hurdleRatePct` | none | 12 |
| `planApprovalThreshold` | none | 500000 |
| `singlePaymentApprovalLimit` | none | 250000 |
| `minDaysEarly` | none | 2 |

The runbook lists the first three functions. `singlePaymentApprovalLimit` and `minDaysEarly` are added so the
workflow returns these values from the policy instead of hard-coding them (decision D in the build log). If you
keep three functions, hard-code 250000 and 2 in the `COLLECT_CODES` node and note it.

## 5. Publishing checklist

1. Upload this document; generate the functions.
2. Run every row of `boundary-tests.csv` (`run-policy-test-cases`); all must match.
3. Watch rule 3 in particular: "less than 12%" must block 11.99 and allow 12.0.
4. Publish through CI/CD; record the policy code in the workflow specs.
