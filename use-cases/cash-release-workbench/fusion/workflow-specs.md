# Fusion workflow specifications: Cash Release Workbench

For the Fusion developer (D1). Build these in Oracle AI Agent Studio (release 26D). Nothing here calls Fusion; every
`VERIFY` must be confirmed on your pod before the capability is exposed to Claw.

Conventions used below follow this repo's AI Studio skill (`.agents/skills/aistudio/references/prompts/`):

- A capability is an input of the workflow's single top-level `CAPABILITY` trigger: `name`, `description`,
  `category: "Generic"`, explicit `readOnly`, explicit `requiresCompute`, and `typeSpecification` (a serialized JSON
  Schema of the capability **payload**).
- The handler reads `$context.$triggers.CAPABILITY.$input.capabilityName` and
  `$context.$triggers.CAPABILITY.$input.capabilityPayload`.
- Claw sees each capability as `{{<name>__<fingerprint>}}`, where the fingerprint is the first 3 characters of the
  unpadded Base64URL SHA-256 of the trimmed, upper-case workflow code. Record the exposed names in
  `token-map.<pod>.json` (see README).
- A Code node's value is read downstream as `$context.$nodes.<CODE>.$output.result...`.
- `HUMAN` nodes are never inside `LOOP` / `WHILE` / `PARALLEL` containers.
- Paging with an unknown page count uses `WHILE` over a declared workflow variable (`SET_FIELDS` before and
  inside the loop).
- Fusion REST calls are `BO_FUNCTION` nodes on a business object whose tools hold the REST path.

"Requires Fusion Claw" in the runbook is taken to be `requiresCompute: true` (**VERIFY** the exact flag in the
capability editor of your pod).

## 0. Business objects (create first)

### XX_AP_CASH_RELEASE_INVOICES (objectSource ADF_BC, restResourcePath /fscmRestApi)

| Tool | Method | resourcePath | Tokens |
|---|---|---|---|
| `getUnpaidInvoices` | GET | `/fscmRestApi/resources/11.13.18.05/invoices?q={q}&expand=invoiceInstallments&limit={limit}&offset={offset}&onlyData=true` | `q` (string, query), `limit` (integer), `offset` (integer) |
| `getInstallments` | GET | `/fscmRestApi/resources/11.13.18.05/invoices/{InvoiceId}/child/invoiceInstallments` | `InvoiceId` (integer, path) |
| `getInstallment` | GET | `/fscmRestApi/resources/11.13.18.05/invoices/{InvoiceId}/child/invoiceInstallments/{InstallmentKey}` | `InvoiceId`, `InstallmentKey` (string, path) |
| `patchInstallmentPriority` | PATCH | same as `getInstallment` | `InvoiceId`, `InstallmentKey`, `PaymentPriority` (integer, body) |

`patchInstallmentPriority` bodyTemplate: `{"PaymentPriority": {PaymentPriority}}`. Send **only** this field, never
`HoldFlag`, amounts or dates. **VERIFY** whether the BO body template must quote integers.

`q` for the read (built in a Code node, see 1.3):
`BusinessUnit='<bu>';InvoiceCurrency='<cur>';PaidStatus<>'Paid';CanceledFlag='false'`.
**VERIFY** the attribute names and values your pod accepts in `q` (some pods expose `PaidStatus` values as
`Unpaid` / `Partially paid` / `Paid`).

**VERIFY: InstallmentKey.** The child resource's key is not just `InstallmentNumber`; it is the
`invoiceInstallmentsUniqID` value. Take it from the last path segment of the installment's `links[rel=self].href`
(returned by `getInstallments`) and never build it yourself.

### XX_AP_CASH_RELEASE_SUPPLIERS

| Tool | Method | resourcePath |
|---|---|---|
| `getSuppliers` | GET | `/fscmRestApi/resources/11.13.18.05/suppliers?q={q}&fields={fields}&onlyData=true&limit=500` |

**VERIFY** where "small business" and "strategic" live (business classifications child, supplier type, a DFF, or a
lookup maintained by AP). If neither is in the supplier record, use the fallback lookup in 2.3.

---

## 1. WIP_CASH Read Unpaid Installments → capability `get_unpaid_installments`

### 1.1 Capability trigger

| Setting | Value |
|---|---|
| name | `get_unpaid_installments` |
| description | "Reads unpaid AP invoice installments for one business unit and currency with due dates in a window of at most 92 days, including up to 3 discount tiers and eligibility with reasons." |
| readOnly | `true` |
| requiresCompute | `true` (Requires Fusion Claw; VERIFY) |
| category | `Generic` |

typeSpecification:

```json
{"type": "object",
 "properties": {
   "bu": {"type": "string", "minLength": 1},
   "currency": {"type": "string", "minLength": 3, "maxLength": 3},
   "dueFrom": {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"},
   "dueTo": {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"}},
 "required": ["bu", "currency", "dueFrom"],
 "additionalProperties": false}
```

### 1.2 Workflow variables (`dataPipeline.variables`)

`invoicePages` (array, `[]`), `offset` (number, `0`), `hasMore` (boolean, `true`), `pageCount` (number, `0`).

### 1.3 Nodes in order

1. `START`
2. `IF_CAPABILITY` (IF): `$context.$triggers.isCapabilityCall == true`; false → `RETURN` `{"status":"failure","message":"call through the capability"}`.
3. `BUILD_QUERY` (CODE, returnType object): validate `bu`, `currency` (3 letters) and `dueFrom` (and quote-escape `bu`);
   return `{ q: "BusinessUnit='US1';InvoiceCurrency='USD';PaidStatus<>'Paid';CanceledFlag='false'" }`.
   (The due-date window is applied per installment in step 6; header-level `q` cannot filter child dates.)
4. `INIT_PAGING` (SET_FIELDS): `invoicePages = []`, `offset = 0`, `hasMore = true`, `pageCount = 0`.
5. `PAGE_INVOICES` (WHILE), condition:
   `$context.$variables.hasMore == true && $context.$variables.pageCount < 20`
   - `FETCH_PAGE` (BO_FUNCTION `getUnpaidInvoices`): `q` = `{{$context.$nodes.BUILD_QUERY.$output.result.q}}`,
     `limit` = 250, `offset` = `{{$context.$variables.offset}}`.
   - `NEXT_PAGE` (CODE): returns `{pages: <invoicePages + this response>, offset: offset + 250,
     hasMore: response.hasMore === true, pageCount: pageCount + 1}`.
   - `SAVE_PAGE` (SET_FIELDS): copy those four values into the workflow variables.
   The cap of 20 pages × 250 invoices is a hard read limit (lesson from the scheduling generator). If `hasMore` is
   still true after 20 pages, the Code node in step 6 sees `pageCount == 20` → return failure "too many invoices;
   narrow the window".
6. `FLATTEN_INSTALLMENTS` (CODE, returnType object): **`code-nodes/read_unpaid_installments.js`**. Reads the payload
   and `$context.$variables.invoicePages`; caps the window at 92 days (default `dueTo` = `dueFrom` + 92); derives
   `eligible` and `ineligibleReason`; rejects other currencies; caps at 5,000 installments.
7. `RETURN` (`returnValue` = `{{$context.$nodes.FLATTEN_INSTALLMENTS.$output.result}}`) → `END`.

### 1.4 Output

```json
{"status": "success",
 "items": [{"invoiceId": 300100, "invoiceNumber": "INV-1001", "supplierId": "S10", "supplierName": "Acme",
            "supplierSite": "MAIN", "installmentNumber": 1, "dueDate": "2026-12-31", "grossAmount": 100000,
            "unpaidAmount": 100000, "currency": "USD", "paymentPriority": 99,
            "discounts": [{"tier": 1, "date": "2026-12-11", "amount": 2000}],
            "eligible": true, "ineligibleReason": null}],
 "window": {"dueFrom": "2026-12-01", "dueTo": "2027-03-03"},
 "counts": {"installments": 1, "eligible": 1, "skippedOtherBusinessUnit": 0}}
```

Failure: `{"status": "failure", "message": "...", "items": []}`.

Eligibility order (first match wins): canceled → fully paid → needs revalidation → needs approval → on hold
(`HoldFlag`) → already selected for payment (field VERIFY) → unpaid amount not available.

---

## 2. WIP_CASH Supplier Profile → capability `get_supplier_profile`

### 2.1 Capability trigger

readOnly `true`, requiresCompute `true` (VERIFY). typeSpecification:

```json
{"type": "object",
 "properties": {"supplierIds": {"type": "array", "items": {"type": "string"}, "maxItems": 500}},
 "required": ["supplierIds"], "additionalProperties": false}
```

### 2.2 Nodes

1. `START` → `IF_CAPABILITY` (as 1.3).
2. `BUILD_SUPPLIER_QUERY` (CODE): de-duplicate ids; batch into groups of 50; return
   `{batches: [{q: "SupplierNumber in ('S1','S2')"}]}` (**VERIFY** `in` support; else one call per id).
3. `FOR_EACH_BATCH` (LOOP, SEQUENTIAL, collection = `...BUILD_SUPPLIER_QUERY.$output.result.batches`):
   `FETCH_SUPPLIERS` (BO_FUNCTION `getSuppliers`, `q` = `$currentItem.q`).
4. `MAP_PROFILES` (CODE): for each requested id return
   `{supplierId, smallBusiness: bool, strategic: bool, paymentTermsName}`; ids not found are omitted (the solver
   warns about them).
5. `RETURN` `{status: "success", items: [...]}`.

### 2.3 Fallback if the flags are not on the supplier record

Keep a small AP-owned list in a Code node constant or a lookup:
`{"S10": {"smallBusiness": true, "strategic": false}}`. Record which source was used in the README open questions.

---

## 3. WIP_CASH Payment Policy → capability `payment_policy`

### 3.1 Capability trigger

readOnly `true`, requiresCompute `true` (VERIFY). typeSpecification:

```json
{"type": "object",
 "properties": {"requests": {"type": "array", "maxItems": 1500, "items": {
   "type": "object",
   "properties": {"key": {"type": "string"}, "smallBusiness": {"type": "number"}, "strategic": {"type": "number"},
                  "annualisedYieldPct": {"type": "number"}, "daysEarly": {"type": "number"},
                  "amount": {"type": "number"}},
   "required": ["key", "smallBusiness", "strategic", "annualisedYieldPct", "daysEarly", "amount"]}}},
 "required": ["requests"], "additionalProperties": false}
```

### 3.2 Nodes

1. `START` → `IF_CAPABILITY`.
2. `HURDLE` (POLICY; policy `Payment Policies-WIP`, function `hurdleRatePct`, no inputs).
3. `PLAN_THRESHOLD` (POLICY; function `planApprovalThreshold`).
4. `SINGLE_LIMIT` (POLICY; function `singlePaymentApprovalLimit`).
5. `MIN_DAYS` (POLICY; function `minDaysEarly`). (See `policy/payment-policy.md`. If you keep the runbook's 3
   functions only, replace 4 and 5 with constants in step 7 and record that in the open questions.)
6. `FOR_EACH_REQUEST` (LOOP, **PARALLEL**, collection = `capabilityPayload.requests`):
   `DECIDE` (POLICY; function `earlyPaymentDecision`; inputs mapped from
   `$context.$nodes.FOR_EACH_REQUEST.$currentItem.smallBusiness|strategic|annualisedYieldPct|daysEarly|amount`).
   Use `PARALLEL` only if the Policy node is deterministic and has no rate limit (VERIFY); otherwise `SEQUENTIAL`.
7. `COLLECT_CODES` (CODE): zip loop outputs with the request keys →
   `{status: "success", hurdleRatePct, planApprovalThreshold, minDaysEarly, singlePaymentApprovalLimit,
     decisions: [{key, code}]}`. A code outside 0–3 or a missing output → `{status: "failure", message}`.
   **VERIFY** how a LOOP exposes per-iteration outputs on your pod (`$context.$nodes.FOR_EACH_REQUEST.DECIDE.$output`).
8. `RETURN` → `END`.

Empty `requests` → return the constants with `decisions: []`.

---

## 4. WIP_CASH Set Payment Priority → capability `set_payment_priority` (ACTION)

### 4.1 Capability trigger

| Setting | Value |
|---|---|
| readOnly | **`false`** (action: only in Full Auto) |
| requiresCompute | `true` (VERIFY) |

typeSpecification:

```json
{"type": "object",
 "properties": {
   "planHash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
   "totalEarlyCash": {"type": "number"},
   "approvalRequired": {"type": "boolean"},
   "rows": {"type": "array", "minItems": 1, "maxItems": 500, "items": {
     "type": "object",
     "properties": {"invoiceId": {"type": "integer"}, "installmentNumber": {"type": "integer"},
                    "newPriority": {"type": "integer", "minimum": 1, "maximum": 99},
                    "cashPaidEarly": {"type": "number"}, "approvalRequired": {"type": "boolean"}},
     "required": ["invoiceId", "installmentNumber", "newPriority"]}}},
 "required": ["planHash", "rows"], "additionalProperties": false}
```

The extra fields `totalEarlyCash`, `cashPaidEarly`, `approvalRequired` come from the solver's `verify` output
(`actionInput`). The workflow also checks against Fusion's own amounts (step 6), so understating them cannot
skip approval.

### 4.2 Nodes in order

1. `START` → `IF_CAPABILITY`.
2. `VALIDATE_ROWS` (CODE): **`code-nodes/validate_priority_rows.js`**. If `valid == false` →
   `RETURN {status: "failure", message}` before any Fusion call.
3. `PLAN_THRESHOLD` (POLICY `planApprovalThreshold`) and `SINGLE_LIMIT` (POLICY `singlePaymentApprovalLimit`).
4. `PRE_READ` (LOOP, SEQUENTIAL, collection = `VALIDATE_ROWS.$output.result.rows`):
   - `LIST_INSTALLMENTS` (BO_FUNCTION `getInstallments`, `InvoiceId` = `$currentItem.invoiceId`).
   - `PICK_INSTALLMENT` (CODE): find the item whose `InstallmentNumber` = `$currentItem.installmentNumber`; return
     `{invoiceId, installmentNumber, installmentKey (from links self href), unpaidAmount (VERIFY field),
       currentPriority: PaymentPriority, found: bool}`.
5. `APPROVAL_CHECK` (CODE): `fusionTotal` = sum of `unpaidAmount` over the pre-read rows (an upper bound of cash
   paid early); `needsApproval = claimedApprovalRequired || fusionTotal > planApprovalThreshold ||
   any unpaidAmount > singlePaymentApprovalLimit`; `missing` = rows not found.
   If any row is not found → `RETURN {status: "failure", message: "installment not found", rows: [...]}`.
6. `IF_NEEDS_APPROVAL` (IF on `APPROVAL_CHECK.$output.result.needsApproval`):
   - true → `APPROVE_PLAN` (HUMAN, channel `APPROVAL_PROCESS` or `CHAT`, approvalEnabledFlag true,
     feedbackEnabledFlag false). Message: plan reference, row count, total early cash (claimed and Fusion upper
     bound), reasons. **VERIFY** how the approve/reject outcome is read after resume; if rejected →
     `RETURN {status: "rejected", message: "plan not approved", rows: []}`.
   - false → continue.
7. `APPLY_PRIORITY` (LOOP, **SEQUENTIAL**, collection = pre-read rows):
   - `GET_BEFORE` (BO_FUNCTION `getInstallment`) → `previousPriority = PaymentPriority`.
   - `PATCH_PRIORITY` (BO_FUNCTION `patchInstallmentPriority`, `PaymentPriority` = `newPriority`).
   - `GET_AFTER` (BO_FUNCTION `getInstallment`) → `readBackPriority`.
   - `ROW_RESULT` (CODE): `{invoiceId, installmentNumber, previousPriority, newPriority, readBackPriority,
     status: readBack == new ? "success" : "mismatch", message}`. A failed PATCH/GET must produce
     `status: "failed"` with the error text, not stop the loop (**VERIFY** node error handling; if a BO error
     aborts the loop, wrap each call in an error outcome or a sub-workflow).
8. `SUMMARISE` (CODE): `{status: "success" | "partial", planHash, rows: [...], succeeded, failed}`.
9. `RETURN` → `END`.

Never touch `HoldFlag`, amounts, dates or any other field. Never create payments or payment process requests.

---

## 5. WIP_CASH Restore Payment Priority → capability `restore_payment_priority` (ACTION)

readOnly **`false`**, requiresCompute `true` (VERIFY). typeSpecification as 4.1 but rows carry
`previousPriority` (`integer 1–99` or `null`) instead of `newPriority`, and no amounts.

Nodes: `START` → `IF_CAPABILITY` → `VALIDATE_ROWS` (same JS; null previous priorities become `skippedRows`) →
`APPLY_RESTORE` (LOOP, SEQUENTIAL: `LIST_INSTALLMENTS` → `PICK_INSTALLMENT` → `PATCH_PRIORITY` = previousPriority →
`GET_AFTER` → `ROW_RESULT`) → `SUMMARISE` (include `skippedRows` with status `skipped`) → `RETURN`.
No approval node (restoring is the undo path).

---

## 6. Roles and testing

- Create a custom role for app users with: Payables invoice view (REST `invoices` GET), invoice installment update
  (PATCH on `invoiceInstallments`), supplier view. **Day 0:** prove the PATCH in Postman
  (`postman/priority-patch-test.json`) with this role; watch for 403s.
- Test each capability directly from the workflow tester with the sample payloads in
  `../cash-release-optimizer/references/contracts.md`, then as a non-admin user.
- Action tests: read-back mismatch; one failing row among five (others succeed, failed row reported);
  restore after success; malformed plan reference refused before any PATCH (`VALIDATE_ROWS`).
