# Cash Release Workbench (Fusion Claw, release 26D)

Recommends which unpaid AP invoice installments to pay early to capture supplier discounts, within an
early-payment cash budget and the payment policy. The only write to Fusion is **Payment Priority** on the
installments of an approved plan; AP's own payment process request (PPR) does the paying. Claw never creates
payments.

Design: *Cash Release Workbench on Fusion Claw: Build Runbook* (Nov 29, 2026). Where this folder differs from the
runbook, the change is listed under [Decisions](#decisions-taken-during-the-build).

```
read (Research) ─► prepare ─► payment_policy ─► solve ─► human review ─► execute (Full Auto) ─► read-back ─► AP runs PPR
```

## Folders

| Path | What it is | Who |
|---|---|---|
| `cash-release-optimizer/` | Pro-code skill uploaded to Claw as a ZIP: `SKILL.md`, the solver `scripts/cash_release.py` (prepare / solve / verify, standard library only), `references/` (contracts, output rules). `tests/` is never shipped. | D2, S |
| `skills-nocode/` | Instruction text for the 4 no-code skills, pasted into the Claw UI (`execute-cash-plan`, `fusion-ap-invoices`, `policy-code-interpreter`, `cfo-cash-brief`). | S |
| `fusion/code-nodes/` | JavaScript for workflow Code nodes: `read_unpaid_installments.js`, `validate_priority_rows.js`. | D1 |
| `fusion/workflow-specs.md` | Node-by-node specs for the 5 workflows (3 read/policy capabilities, 2 action capabilities) and the business objects they call. | D1 |
| `fusion/policy/` | Draft policy text for Oracle Policy Models and the boundary-test table. | S, D1, Finance |
| `fusion/postman/` | Day-0 Postman collection proving GET → PATCH PaymentPriority → read-back → restore. | D1 |
| `evals/` | `check_faithfulness.py`: flags any number in Claw's answer that is not in the solver report. | S |
| `tools/package_skill.py` | Validates, tests, inserts tenant capability tokens and builds the skill ZIP. | D2 |
| `token-map.example.json` | Template for the per-tenant capability token map. | D1 |

## Test

```bash
cd use-cases/cash-release-workbench

# solver: 31 tests including golden scenarios G1-G8, DP vs brute force, timing (500 x 3 tiers)
(cd cash-release-optimizer && python3 -m unittest discover -s tests -v)

# faithfulness checker
(cd evals && python3 -m unittest -v test_check_faithfulness)

# check one answer against one report
python3 evals/check_faithfulness.py answer.txt report.json
```

Python 3.9+ (standard library only). Run the solver by hand:

```bash
python3 cash-release-optimizer/scripts/cash_release.py prepare < envelope.json
python3 cash-release-optimizer/scripts/cash_release.py solve   < envelope-with-policy.json
python3 cash-release-optimizer/scripts/cash_release.py verify --plan-hash <hash> < envelope-with-policy.json
```

## Build the skill ZIP for a tenant

1. After the workflows exist on the pod, copy `token-map.example.json` to `token-map.<pod>.json` (git-ignored).
2. For each capability, set the exposed name `<capability>__<fingerprint>`. Get the fingerprint with
   `python3 tools/package_skill.py --fingerprint "<WORKFLOW CODE>"` and confirm it against the name the capability
   editor shows (the editor wins).
3. Build:

   ```bash
   python3 tools/package_skill.py cash-release-optimizer --token-map token-map.<pod>.json --out dist
   unzip -l dist/cash-release-optimizer.zip      # SKILL.md, scripts/, references/ only
   ```

   A test build without a tenant: `--placeholders-ok` (leaves `{{cap:NAME}}` in place; do not upload it).
4. The no-code skills use the same `{{cap:NAME}}` placeholders: replace each with `{{<exposed name>}}` from the
   same token map before pasting.

## Fusion developer checklist (in order)

**Day 0: gate C0**

1. Confirm with AP that payment priority **1** is free to mean "cash plan selected" (nobody else uses it).
2. Run `fusion/postman/priority-patch-test.json` on a test invoice in the sandbox BU with the intended app-user role.
   All 5 requests must pass (GET invoice → GET installments → PATCH → read-back → restore). A 403 means a role fix.
3. From the printed installment JSON, record: the unpaid-amount field name, discount date/amount fields, whether
   `PaymentPriority` reads back, the installment key (self link), and any "selected for payment" field.
4. Find where small-business and strategic flags live on suppliers (or agree an AP-owned list).
5. Update the `VERIFY` constants at the top of `fusion/code-nodes/read_unpaid_installments.js`.

**Day 1**

6. Seed ~40 invoices across 10 suppliers: mixed terms (2/10 net 30, 1/15 net 45, 3-tier, no discount, and some
   3/10 net 60), 2 small-business and 2 strategic suppliers, 3 on hold, 2 unvalidated, 1 needing approval.
7. Create business objects `XX_AP_CASH_RELEASE_INVOICES` and `XX_AP_CASH_RELEASE_SUPPLIERS`
   (`fusion/workflow-specs.md` §0).
8. Build **WIP_CASH Read Unpaid Installments** (§1; readOnly true). Test it directly; record its exposed name in
   the token map.

**Day 2**

9. Create policy template **Payment Policies-WIP** and the policy from `fusion/policy/payment-policy.md`; run every
   row of `boundary-tests.csv`; publish only when all pass.
10. Build **WIP_CASH Payment Policy** (§3) and **WIP_CASH Supplier Profile** (§2); record exposed names.

**Day 3: gate C1**

11. Custom role for app users; test every read capability as a non-admin user.

**Day 4: gate C2**

12. Build **WIP_CASH Set Payment Priority** (§4; readOnly **false**, HUMAN approval outside loops) and
    **WIP_CASH Restore Payment Priority** (§5).
13. Action tests: read-back mismatch; one failing row among five; restore after success; malformed plan reference
    refused before any PATCH.
14. Dry-run the PPR with AP: priority 1–1, discount-date basis, pay-through = latest selected discount date, run on
    or before the earliest selected discount date.

**Day 5**

15. Data reset script: restore priorities from the rollback file, re-seed.

## Decisions taken during the build

| # | Decision |
|---|---|
| A | Read window is by **due date** (default `dueFrom` + 92 days) but only discount dates inside the horizon are considered, so "3/10 net 60" invoices are not missed by a 30-day horizon. |
| B | `set_payment_priority` input adds `totalEarlyCash`, per-row `cashPaidEarly` and `approvalRequired` (from `verify`'s `actionInput`); the workflow also checks Fusion's own unpaid amounts so the claim cannot skip approval. |
| C | Days early are measured from the discount date; the AP instruction says to run the PPR on or before the earliest selected discount date. |
| D | Policy rule order: too few days → small business forced → below hurdle → above 250k needs approval → allowed. Forced rows above the single limit are flagged for approval by the solver. Policy gains `singlePaymentApprovalLimit()` and `minDaysEarly()`. |
| E | G4 tier-2 net benefit is **674.52** (the prompt said 674.47). |
| F | Extra exclusion reasons: no discount offered, discount date not before due date, discount before/after horizon, invalid discount data, nothing left to pay, no policy decision, another tier forced by policy. |
| G | No budget: unconstrained plan, Budget +20% not reported, utilisation null. |
| H | "Forced exceeds budget" is raised only for the Recommended scenario. |
| I | DP step = max(1 unit, ceil(remaining budget / 5000)) in integer cents. |
| J | A null previous priority is skipped on restore and reported as Needs Action. |
| K | Installments are patched through their self link (`invoiceInstallmentsUniqID`), never a built key. |
| L | The faithfulness checker ignores dates, hashes, ids glued to letters, "tier N" and the scenario name "Budget +20%". |
| M | Postman inputs are only baseUrl, user, password, invoiceNumber; scripts set the rest. |
| N | The model never does date arithmetic: it passes `horizonDays`; the script derives `horizonEnd`; the read capability defaults `dueTo`. |
| O | CSV formula-safety prefixes text cells only; numbers the solver formats (e.g. a negative net benefit) are left numeric. |

## Open questions

| # | Question | Owner | Needed by |
|---|---|---|---|
| 1 | Exact unpaid-amount field name on `invoiceInstallments` (assumed `UnpaidAmount`). | D1 | Day 0 |
| 2 | Where the small-business and strategic flags live (supplier classification, type, DFF, or an AP list), and which supplier id to use (`SupplierNumber` assumed). | AP / Supplier master | Day 0 |
| 3 | The PPR template's date basis: must be discount date for the discounts to be taken; confirm AP's template and that it can filter priority 1–1. | AP | Day 4 |
| 4 | Payment priority value reserved for "plan selected" (draft: 1) and confirmation nobody else uses it. | AP | Day 0 |
| 5 | Is there an installment field for "already selected by a PPR"? (`SELECTED_FIELD` is null until confirmed.) | D1 | Day 0 |
| 6 | `ValidationStatus`, `ApprovalStatus`, `PaidStatus` values on your pod (the eligibility lists in the Code node). | D1 | Day 0 |
| 7 | Is "Requires Fusion Claw" the `requiresCompute: true` flag of the capability definition? | D1 | Day 1 |
| 8 | How a `HUMAN` node's approve/reject is read after resume, and how a failed BO call inside a `LOOP` is caught without stopping the loop. | D1 | Day 4 |
| 9 | Whether a BO body template must quote integers (`{"PaymentPriority": {PaymentPriority}}`), and whether PATCH accepts `null` to restore an empty priority. | D1 | Day 0 |
| 10 | Whether the `invoices` resource accepts the `q` filter on `BusinessUnit`, `InvoiceCurrency`, `PaidStatus`, `CanceledFlag` as written. | D1 | Day 1 |
| 11 | How LOOP iteration outputs are addressed for the policy batch (`$context.$nodes.FOR_EACH_REQUEST.DECIDE.$output`). | D1 | Day 2 |
| 12 | Whether the no-code `execute-cash-plan` skill can run the pro-code skill's script (`working/<taskId>/cash-release-optimizer/scripts/...`) when only it was matched; if not, make `execute-cash-plan` a second pro-code skill bundling the same script. | S | Day 3 |
| 13 | Hurdle rate and approval thresholds (draft 12%, 250k, 500k). | Finance | Day 1 |
| 14 | Default budget when the user gives none (now: unconstrained). | S | Day 2 |
| 15 | Partially paid installments: is the discount amount returned for the remaining balance or the original? | D1 | Day 1 |
