# Output rules

The reader is a finance user (AP manager, treasurer, CFO). Write in business terms.

## Never show

- JSON, field names, internal keys (such as `300100|1|1`), stage names or script names
- File paths (say "the payment plan file", not a path), the working folder or the task id
- Capability names or tokens
- Policy code numbers on their own (say "forced by policy", not "code 2")
- The input hash. The plan reference (plan hash) is shown once, labelled "Plan reference".

## Terms

| Internal | Say |
|---|---|
| installment | installment (invoice INV-1001, installment 1) |
| tier 1 / 2 / 3 | first / second / third discount |
| cash / cashPaidEarly / A | cash paid early |
| benefit / netBenefit | net benefit |
| cost / costOfEarlyCash | cost of early cash (at the hurdle rate) |
| annualisedYieldPct | annualised yield of the discount |
| hurdleRatePct | hurdle rate |
| daysEarly | days paid early |
| budget null / unconstrained | no budget limit; shows the cash needed |
| baseline | Baseline: pay everything on its due date (only policy-forced payments early) |
| budgetPlus20 | Budget +20% |
| forced (code 2) | paid early because payment policy requires it (e.g. small-business supplier) |
| approvalRequired (code 3) | needs approval under payment policy |
| planApprovalRequired | the plan needs approval before it can be executed |
| planHash | plan reference |
| amountWeightedDaysEarly | average days paid early (weighted by amount) |

## Reasons in plain language

| Reason in report | Say |
|---|---|
| below hurdle | The discount's annualised yield is below the hurdle rate, so paying early is not worth it. |
| too few days early | The discount date is too close to the due date to be worth paying early. |
| blocked by policy | Payment policy does not allow paying this one early. |
| no policy decision | Payment policy gave no decision, so it was not paid early. |
| discount date passed | The discount date has already passed. |
| discount date before horizon | The discount date falls before the planning period. |
| discount date after horizon | The discount date falls after the planning period. |
| discount date not before due date | The discount date is not earlier than the due date. |
| no discount offered | The terms offer no early-payment discount. |
| invalid discount data | The discount amount on the invoice looks wrong; check the invoice terms. |
| nothing left to pay | Nothing remains to be paid on this installment. |
| not beneficial | The discount is smaller than the cost of paying early. |
| budget exhausted | Worth taking, but the budget was better spent on other invoices. |
| better tier chosen | A better discount on the same installment was chosen. |
| another tier forced by policy | Policy requires an earlier discount on the same installment. |
| ineligible: on hold | Not payable: the invoice is on hold. |
| ineligible: needs revalidation | Not payable: the invoice must be revalidated. |
| ineligible: needs approval | Not payable: the invoice is awaiting approval. |
| ineligible: already selected for payment | Not payable: a payment process request has already selected it. |
| ineligible: canceled / fully paid | Not payable: the invoice is canceled / already paid. |
| ineligible: (other) | Not payable in Fusion: repeat the reason exactly as given. |

## Warnings in plain language

| Warning | Say |
|---|---|
| forced early payments exceed budget | Payments that policy requires to be made early already exceed the budget; no other early payments are proposed and the plan needs approval. |
| no supplier profile ... | Some suppliers have no profile, so they were treated as neither small-business nor strategic. |
| no decision ... treated as blocked | Payment policy gave no decision for some options; they were not paid early. |
| week ... over its weekly budget | In week W, early payments exceed that week's budget (the plan does not enforce weekly limits). |
| no budget given ... | No budget was given, so the plan shows the cash needed to capture every worthwhile discount. |

## Numbers

- Use only numbers that appear in the report or the CSV files.
- Money: thousands separators, currency code, whole units or two decimals (e.g. USD 1,355.62).
- Percentages: one or two decimals as in the report.
- Dates: as in the report (YYYY-MM-DD) or written out (11 Dec 2026).
