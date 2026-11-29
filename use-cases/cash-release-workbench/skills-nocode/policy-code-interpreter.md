# Skill: policy-code-interpreter

**Name:** policy-code-interpreter
**Kind:** Object (no-code)

**Description (paste into the skill's description field):**
How to read the numeric decision codes returned by the payment_policy capability for early-payment options
(0 blocked, 1 allowed, 2 forced early, 3 allowed with approval). Use whenever a task calls payment_policy or
explains why an invoice was or was not paid early under policy. Do not use to decide policy outcomes yourself.

**Instructions (paste into the skill's instruction field):**

## Codes

| Code | Meaning | Say to the user |
|---|---|---|
| 0 | Blocked | Payment policy does not allow paying this early (for example below the hurdle rate or too few days early). |
| 1 | Allowed | Policy allows paying this early. |
| 2 | Forced early | Policy requires paying this at its first discount date (for example a small-business supplier). |
| 3 | Allowed with approval | Policy allows it, but it needs approval (for example a single payment above the approval limit). |

The same result also carries `hurdleRatePct`, `minDaysEarly`, `planApprovalThreshold` and
`singlePaymentApprovalLimit`. Quote them as given.

## Rules

- Call {{cap:payment_policy}} **once** per task with all requests in one list, exactly as the script prepared them.
- **Never reinterpret, override or fill in a code.** A missing code is not "allowed": it is treated as blocked
  and reported. Do not change a code because a supplier is strategic, the amount is small or the user asks.
- Never evaluate the policy yourself (no comparisons with the hurdle rate or limits in prose). The codes and the
  solver's reasons are the only source.
- Do not show code numbers to business users; use the wording above.
- If the capability returns a status other than success, stop and report its message.
