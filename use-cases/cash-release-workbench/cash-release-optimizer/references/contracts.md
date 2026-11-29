# Contracts: Cash Release Workbench

Read this only when you need field-level detail. The SKILL.md method is authoritative for the order of steps.

## Raw capability results

A capability result may be a bare list, or an object with `status` and a list under one of `items`, `rows`,
`records`, `data`, `result`, `decisions`. A `status` other than `success` means stop; the script reports the
capability's `message`. Pass results to the script unchanged.

### get_unpaid_installments (Read Only)

Input: `{"bu": "US1", "currency": "USD", "dueFrom": "2026-12-01", "dueTo": "2027-03-02"}`
(`dueTo` optional; the capability defaults it to `dueFrom` + 92 days and rejects longer windows.)

Record:

| Field | Type | Meaning |
|---|---|---|
| invoiceId | number | Fusion InvoiceId |
| invoiceNumber | string | Invoice number shown to users |
| supplierId, supplierName, supplierSite | string | Supplier and site |
| installmentNumber | number | Installment on the invoice |
| dueDate | YYYY-MM-DD | Installment due date |
| grossAmount | number | Installment gross amount |
| unpaidAmount | number | Amount still to pay |
| currency | string | Invoice currency |
| paymentPriority | 1-99 or null | Current payment priority |
| discounts | list | `[{"tier": 1, "date": "2026-12-11", "amount": 2000.00}]`, up to 3 tiers |
| eligible | bool | Fusion says the installment can be selected for payment |
| ineligibleReason | string or null | e.g. on hold, needs revalidation, needs approval, already selected for payment, canceled, fully paid |

Sample:

```json
{"status": "success", "items": [
  {"invoiceId": 300100, "invoiceNumber": "INV-1001", "supplierId": "S10", "supplierName": "Acme Metals",
   "supplierSite": "MAIN", "installmentNumber": 1, "dueDate": "2026-12-31", "grossAmount": 100000,
   "unpaidAmount": 100000, "currency": "USD", "paymentPriority": 99,
   "discounts": [{"tier": 1, "date": "2026-12-11", "amount": 2000}], "eligible": true, "ineligibleReason": null}]}
```

### get_supplier_profile (Read Only)

Input `{"supplierIds": ["S10"]}`. Record: `supplierId`, `smallBusiness` (bool), `strategic` (bool),
`paymentTermsName`. A supplier with no profile is treated as not small business and not strategic, with a
warning.

### payment_policy (Read Only; Policy node in a loop)

Input `{"requests": [...]}` exactly as `prepare` emits them:

```json
{"key": "300100|1|1", "smallBusiness": 0, "strategic": 0, "annualisedYieldPct": 37.2449,
 "daysEarly": 20, "amount": 98000.0}
```

Output:

```json
{"status": "success", "hurdleRatePct": 12, "planApprovalThreshold": 500000, "minDaysEarly": 2,
 "singlePaymentApprovalLimit": 250000, "decisions": [{"key": "300100|1|1", "code": 1}]}
```

| Code | Meaning | Solver treatment |
|---|---|---|
| 0 | blocked | option removed; reason derived: too few days early / below hurdle / blocked by policy |
| 1 | allowed | candidate if net benefit > 0 |
| 2 | forced early | taken first (lowest forced tier per installment); its cash comes off the budget |
| 3 | allowed, needs approval | candidate; row flagged for approval |
| (missing) | — | treated as blocked, with a warning |

### set_payment_priority (Action, Full Auto only)

Input (verify's `actionInput`, passed unchanged):

```json
{"planHash": "<64 hex>", "totalEarlyCash": 97000.0, "approvalRequired": false,
 "rows": [{"invoiceId": 300101, "installmentNumber": 1, "newPriority": 1, "cashPaidEarly": 48500.0,
           "approvalRequired": false}]}
```

Output per row: `invoiceId`, `installmentNumber`, `previousPriority`, `newPriority`, `readBackPriority`,
`status` (`success` | `failed` | `mismatch`), `message`.

### restore_payment_priority (Action, Full Auto only)

Input `{"planHash": "...", "rows": [{"invoiceId", "installmentNumber", "previousPriority"}]}`. Output per-row
`status`. A null `previousPriority` cannot be restored automatically: the row comes back `skipped`.

## Script stages

| Stage | stdin | stdout |
|---|---|---|
| prepare | envelope (request, installments, suppliers) | `policyRequests`, `counts`, `warnings`, `request` echo |
| solve | envelope + `policy` | `report` + `files` (payment-plan.csv, scenario-comparison.csv) |
| verify `--plan-hash H` | same envelope as solve | `matches`, `expected`, `actual`, `rows`; when matching also `actionInput` and `rollbackRows` |

Failure: `{"status": "failure", "stage": "...", "message": "..."}` with exit code 1.

### Report keys

`request`, `currency`, `policy`, `counts`, `scenarios.{baseline,recommended,budgetPlus20}`,
`recommended.{rows,totalEarlyCash,earliestPayDate,latestPayDate,planApprovalRequired,planApprovalReasons}`,
`excluded`, `rejectedOptions`, `weeklyCheck`, `planHash`, `inputHash`, `warnings`.

Scenario metrics: `budget`, `discountsCaptured`, `costOfEarlyCash`, `netBenefit`, `earlyCashUsed`,
`budgetUtilisationPct`, `installmentsEarly`, `forcedCount`, `approvalCount`, `amountWeightedDaysEarly`,
`forcedExceedsBudget`, `planApprovalRequired`, `planApprovalReasons`.

## Model

For installment i and discount tier k (d = discount / gross amount; t = days paid early = due date − discount
date; r = hurdle rate):

- annualised yield = 100 × d / (1 − d) × 365 / t
- cash paid early A = unpaid amount − discount amount
- cost of early cash = A × r × t / 365
- net benefit b = discount − cost of early cash

Maximise Σ b over at most one option per installment with Σ A ≤ budget remaining after forced options. Exact
multiple-choice knapsack by dynamic programming; cash is rounded up to steps of max(1, budget/5000) currency
units, so the plan never exceeds the budget. Budget null = every option with b > 0.

Scenarios: Baseline (forced only), Recommended (budget B), Budget +20% (1.2 × B; not shown when unconstrained).

Plan approval is required when any row needs approval, total early cash exceeds `planApprovalThreshold`, or
forced payments exceed the budget.

`planHash` = SHA-256 of the compact JSON of the sorted list `[str(invoiceId), installmentNumber, tier]` of the
recommended rows. `inputHash` = SHA-256 of the sorted-key envelope.

## v1 limits

- One BU and one currency per run; no FX, no AR, no intercompany.
- Never recommends paying after the due date.
- Days early are measured from the discount date. AP's payment process request pays on its run date, so it
  must run on or before the earliest selected discount date; paying earlier costs slightly more than modelled.
- Weekly budgets only warn; they are not enforced.
- Partially paid installments: the discount amount is used as Fusion returns it.
- Payment priority 1 marks "plan selected" (confirm with AP that nothing else uses it).
