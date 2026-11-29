// Code node: VALIDATE_ROWS   (workflows: WIP_CASH Set Payment Priority, WIP_CASH Restore Payment Priority)
// returnType: object
// Validates the action payload before any Fusion call. Nothing is changed by this node.
//
// INPUTS (VERIFY the path on your pod):
//   payload : $context.$triggers.CAPABILITY.$input.capabilityPayload
//     set:     { planHash, totalEarlyCash?, approvalRequired?,
//                rows: [ { invoiceId, installmentNumber, newPriority, cashPaidEarly?, approvalRequired? } ] }
//     restore: { planHash, rows: [ { invoiceId, installmentNumber, previousPriority } ] }
//   The mode is detected from the rows: newPriority -> "set", previousPriority -> "restore".
//
// OUTPUT ($output.result):
//   { valid, message, mode, planHash, rowCount, rows, skippedRows, claimedTotalEarlyCash, claimedApprovalRequired }
//   restore rows with previousPriority null are moved to skippedRows (cannot be restored automatically).
//
// Rules: plain JavaScript statements, no require/import/exports, no globalThis, no Intl.

var MAX_ROWS = 500;
var payload = $context.$triggers.CAPABILITY.$input.capabilityPayload;   // VERIFY

if (typeof payload === "string") {
  try { payload = JSON.parse(payload); } catch (e) { payload = null; }
}

function invalid(message) {
  return { valid: false, message: message, mode: null, planHash: null, rowCount: 0, rows: [], skippedRows: [],
           claimedTotalEarlyCash: null, claimedApprovalRequired: true };
}

function isInt(v) {
  return typeof v === "number" && isFinite(v) && Math.floor(v) === v;
}

function asInt(v) {
  if (typeof v === "string" && /^\s*-?\d+\s*$/.test(v)) return Number(v);
  return v;
}

if (!payload || typeof payload !== "object") return invalid("payload missing");
var planHash = payload.planHash === undefined || payload.planHash === null ? "" : String(payload.planHash).trim();
if (!/^[0-9a-f]{64}$/.test(planHash)) return invalid("planHash must be a 64-character lowercase hex plan reference");
var rows = payload.rows;
if (!Array.isArray(rows) || rows.length === 0) return invalid("rows must be a non-empty list");
if (rows.length > MAX_ROWS) return invalid("too many rows: " + rows.length + " (maximum " + MAX_ROWS + ")");

var first = rows[0] || {};
var mode = Object.prototype.hasOwnProperty.call(first, "newPriority") ? "set"
         : (Object.prototype.hasOwnProperty.call(first, "previousPriority") ? "restore" : null);
if (!mode) return invalid("rows must carry newPriority (set) or previousPriority (restore)");
var field = mode === "set" ? "newPriority" : "previousPriority";

var clean = [];
var skipped = [];
var seen = {};
var claimedApproval = payload.approvalRequired === true;

for (var i = 0; i < rows.length; i++) {
  var r = rows[i] || {};
  var where = "row " + (i + 1);
  var invoiceId = asInt(r.invoiceId);
  var installmentNumber = asInt(r.installmentNumber);
  var priority = r[field] === null || r[field] === undefined ? null : asInt(r[field]);
  if (!isInt(invoiceId) || invoiceId <= 0) return invalid(where + ": invoiceId must be a positive integer");
  if (!isInt(installmentNumber) || installmentNumber <= 0) return invalid(where + ": installmentNumber must be a positive integer");
  if (!Object.prototype.hasOwnProperty.call(r, field)) return invalid(where + ": " + field + " is missing");
  var key = invoiceId + "|" + installmentNumber;
  if (seen[key]) return invalid(where + ": duplicate installment " + key);
  seen[key] = true;
  if (priority === null) {
    if (mode === "set") return invalid(where + ": newPriority is required");
    skipped.push({ invoiceId: invoiceId, installmentNumber: installmentNumber, status: "skipped",
                   message: "no previous priority recorded; set it manually" });
    continue;
  }
  if (!isInt(priority) || priority < 1 || priority > 99) return invalid(where + ": " + field + " must be an integer from 1 to 99");
  if (r.approvalRequired === true) claimedApproval = true;
  var row = { invoiceId: invoiceId, installmentNumber: installmentNumber };
  row[field] = priority;
  if (mode === "set") row.cashPaidEarly = typeof r.cashPaidEarly === "number" ? r.cashPaidEarly : null;
  clean.push(row);
}

var claimedTotal = typeof payload.totalEarlyCash === "number" && isFinite(payload.totalEarlyCash) ? payload.totalEarlyCash : null;
if (mode === "set" && claimedTotal === null) claimedApproval = true;   // no total given: be conservative

return {
  valid: true,
  message: "ok",
  mode: mode,
  planHash: planHash,
  rowCount: clean.length,
  rows: clean,
  skippedRows: skipped,
  claimedTotalEarlyCash: claimedTotal,
  claimedApprovalRequired: claimedApproval
};
