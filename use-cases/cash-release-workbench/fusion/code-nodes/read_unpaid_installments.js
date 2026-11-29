// Code node: FLATTEN_INSTALLMENTS   (workflow: WIP_CASH Read Unpaid Installments)
// returnType: object
// Flattens Payables invoices REST pages (GET /fscmRestApi/resources/11.13.18.05/invoices
// ?expand=invoiceInstallments) into the get_unpaid_installments capability contract.
//
// INPUTS (bound from workflow context; VERIFY every path on your pod):
//   payload : $context.$triggers.CAPABILITY.$input.capabilityPayload
//             { bu, currency, dueFrom: "YYYY-MM-DD", dueTo?: "YYYY-MM-DD" }      (VERIFY)
//   pages   : $context.$variables.invoicePages
//             array of REST responses, one per page, appended inside the paging WHILE loop.
//             Each response: { items: [ { InvoiceId, ..., invoiceInstallments: [...] | {items:[...]} } ],
//                              hasMore, offset, count }                                   (VERIFY)
//
// CONFIG (VERIFY on your pod, then edit the constants below):
//   UNPAID_FIELD      installment field holding the unpaid amount              (VERIFY: name)
//   SUPPLIER_ID_FIELD invoice header field used as supplierId                  (VERIFY)
//   SELECTED_FIELD    installment field showing "already selected by a PPR"; null = not checked (VERIFY)
//   APPROVED_VALUES   ApprovalStatus values that mean "no approval needed"     (VERIFY)
//   VALIDATED_VALUES  ValidationStatus values that mean "validated"            (VERIFY)
//   PAID_VALUES       PaidStatus values that mean "fully paid"                 (VERIFY)
//
// Rules: plain JavaScript statements, no require/import/exports, no globalThis, no Intl.

var UNPAID_FIELD = "UnpaidAmount";                // VERIFY
var SUPPLIER_ID_FIELD = "SupplierNumber";         // VERIFY
var SELECTED_FIELD = null;                        // VERIFY, e.g. "SelectedForPaymentFlag"
var APPROVED_VALUES = ["approved", "not required", "manually approved", "workflow approved"];  // VERIFY
var VALIDATED_VALUES = ["validated"];             // VERIFY
var PAID_VALUES = ["paid", "fully paid"];         // VERIFY
var MAX_WINDOW_DAYS = 92;
var MAX_RECORDS = 5000;
var DAY_MS = 86400000;

var payload = $context.$triggers.CAPABILITY.$input.capabilityPayload;   // VERIFY
var pages = $context.$variables.invoicePages;                           // VERIFY

if (typeof payload === "string") {
  try { payload = JSON.parse(payload); } catch (e) { payload = null; }
}
if (typeof pages === "string") {
  try { pages = JSON.parse(pages); } catch (e) { pages = null; }
}

function fail(message) {
  return { status: "failure", message: message, items: [] };
}

function parseDay(text) {
  if (text === null || text === undefined || text === "") return null;
  var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(text));
  if (!m) return null;
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function formatDay(ms) {
  var d = new Date(ms);
  var mm = String(d.getUTCMonth() + 1);
  var dd = String(d.getUTCDate());
  return d.getUTCFullYear() + "-" + (mm.length < 2 ? "0" + mm : mm) + "-" + (dd.length < 2 ? "0" + dd : dd);
}

function toNumber(v) {
  if (v === null || v === undefined || v === "") return null;
  var n = Number(v);
  return isFinite(n) ? n : null;
}

function isYes(v) {
  if (v === true) return true;
  if (v === null || v === undefined) return false;
  var s = String(v).trim().toUpperCase();
  return s === "Y" || s === "YES" || s === "TRUE" || s === "1";
}

function norm(v) {
  return v === null || v === undefined ? "" : String(v).trim().toLowerCase();
}

function contains(list, v) {
  return list.indexOf(norm(v)) >= 0;
}

function childItems(v) {
  if (!v) return [];
  if (Array.isArray(v)) return v;
  if (Array.isArray(v.items)) return v.items;
  return [];
}

if (!payload || typeof payload !== "object") return fail("capability payload missing");
var bu = payload.bu ? String(payload.bu).trim() : "";
var currency = payload.currency ? String(payload.currency).trim().toUpperCase() : "";
if (!bu) return fail("bu is required");
if (!currency) return fail("currency is required");
var dueFrom = parseDay(payload.dueFrom);
if (dueFrom === null) return fail("dueFrom must be YYYY-MM-DD");
var dueTo = payload.dueTo ? parseDay(payload.dueTo) : dueFrom + MAX_WINDOW_DAYS * DAY_MS;
if (dueTo === null) return fail("dueTo must be YYYY-MM-DD");
if (dueTo < dueFrom) return fail("dueTo is before dueFrom");
if ((dueTo - dueFrom) / DAY_MS > MAX_WINDOW_DAYS) {
  return fail("window longer than " + MAX_WINDOW_DAYS + " days is not allowed");
}
if (!Array.isArray(pages)) pages = pages ? [pages] : [];

var items = [];
var seen = {};
var skippedOtherBu = 0;
var truncated = false;

for (var p = 0; p < pages.length; p++) {
  var invoices = childItems(pages[p]);
  for (var i = 0; i < invoices.length; i++) {
    var inv = invoices[i] || {};
    if (inv.BusinessUnit && String(inv.BusinessUnit).trim() !== bu) { skippedOtherBu++; continue; }
    var installments = childItems(inv.invoiceInstallments);
    for (var k = 0; k < installments.length; k++) {
      var ins = installments[k] || {};
      var due = parseDay(ins.DueDate);
      if (due === null || due < dueFrom || due > dueTo) continue;
      var key = String(inv.InvoiceId) + "|" + String(ins.InstallmentNumber);
      if (seen[key]) continue;           // the same invoice can appear on two pages if data moves
      seen[key] = true;
      if (items.length >= MAX_RECORDS) { truncated = true; break; }

      var unpaid = toNumber(ins[UNPAID_FIELD]);
      var reason = null;
      if (isYes(inv.CanceledFlag)) reason = "canceled";
      else if (contains(PAID_VALUES, inv.PaidStatus) || (unpaid !== null && unpaid <= 0)) reason = "fully paid";
      else if (!contains(VALIDATED_VALUES, inv.ValidationStatus)) reason = "needs revalidation";
      else if (!contains(APPROVED_VALUES, inv.ApprovalStatus)) reason = "needs approval";
      else if (isYes(ins.HoldFlag)) reason = "on hold" + (ins.HoldReason ? ": " + String(ins.HoldReason) : "");
      else if (SELECTED_FIELD && isYes(ins[SELECTED_FIELD])) reason = "already selected for payment";
      else if (unpaid === null) reason = "unpaid amount not available";

      var discounts = [];
      var tiers = [["First", 1], ["Second", 2], ["Third", 3]];
      for (var t = 0; t < tiers.length; t++) {
        var dDate = parseDay(ins[tiers[t][0] + "DiscountDate"]);
        var dAmt = toNumber(ins[tiers[t][0] + "DiscountAmount"]);
        if (dDate !== null && dAmt !== null && dAmt > 0) {
          discounts.push({ tier: tiers[t][1], date: formatDay(dDate), amount: dAmt });
        }
      }

      var prio = toNumber(ins.PaymentPriority);
      items.push({
        invoiceId: inv.InvoiceId,
        invoiceNumber: inv.InvoiceNumber,
        supplierId: inv[SUPPLIER_ID_FIELD] === undefined || inv[SUPPLIER_ID_FIELD] === null ? null : String(inv[SUPPLIER_ID_FIELD]),
        supplierName: inv.Supplier,
        supplierSite: inv.SupplierSite,
        installmentNumber: toNumber(ins.InstallmentNumber),
        dueDate: formatDay(due),
        grossAmount: toNumber(ins.GrossAmount),
        unpaidAmount: unpaid,
        currency: inv.InvoiceCurrency ? String(inv.InvoiceCurrency).toUpperCase() : null,
        paymentPriority: prio,
        discounts: discounts,
        eligible: reason === null,
        ineligibleReason: reason
      });
    }
    if (truncated) break;
  }
  if (truncated) break;
}

for (var c = 0; c < items.length; c++) {
  if (items[c].currency !== currency) {
    return fail("invoice " + items[c].invoiceNumber + " is in " + items[c].currency + ", not " + currency);
  }
}
if (truncated) {
  return fail("more than " + MAX_RECORDS + " installments in the window; narrow the window or the business unit");
}

return {
  status: "success",
  items: items,
  window: { dueFrom: formatDay(dueFrom), dueTo: formatDay(dueTo) },
  counts: {
    installments: items.length,
    eligible: items.filter(function (x) { return x.eligible; }).length,
    skippedOtherBusinessUnit: skippedOtherBu
  }
};
