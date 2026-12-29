// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ConfigTemplate } from "../ConfigList";
import { newField } from "../starters";
import type { ExtractionSchema, FieldSpec, RuleSpec } from "../types";

const regex = (pattern: string, extra: Partial<RuleSpec> = {}): RuleSpec => ({ kind: "regex", pattern, group: null, flags: "i", occurrence: 1, confidence: 0.85, ...extra });
const anchor = (labels: string[], take: RuleSpec["take"] = "rest_of_line", extra: Partial<RuleSpec> = {}): RuleSpec => ({ kind: "anchor", labels, take, occurrence: 1, confidence: 0.9, ...extra });
const keyValue = (labels: string[]): RuleSpec => ({ kind: "key_value", labels, occurrence: 1, confidence: 0.92 });
const table = (columns: Record<string, string[]>): RuleSpec => ({ kind: "table_column", columns, min_match: 0.6, confidence: 0.9 });

const text = (name: string, description: string, patch: Partial<FieldSpec> = {}): FieldSpec => newField(name, { type: "string", description, ...patch });
const money = (name: string, description: string, patch: Partial<FieldSpec> = {}): FieldSpec => newField(name, { type: "currency", description, minimum: 0, ...patch });
const date = (name: string, description: string, patch: Partial<FieldSpec> = {}): FieldSpec => newField(name, { type: "date", description, ...patch });
const column = (name: string, type: FieldSpec["type"], description: string): FieldSpec => newField(name, { type, description });

function schema(name: string, description: string, instructions: string, fields: FieldSpec[]): ExtractionSchema {
  return { name, description, instructions, strict: true, fields };
}

const invoice = schema("invoice", "Header, totals and line items of a supplier invoice.",
  "Amounts are in the invoice currency. Return dates as they are written; they are normalized afterwards. Ignore remittance slips and terms and conditions pages.", [
    text("invoice_number", "The identifier the supplier gave this invoice.", {
      required: true, aliases: ["Invoice No", "Invoice #", "Inv. no", "Document number"], examples: ["INV-2026-0142"],
      rules: [keyValue(["Invoice number", "Invoice no", "Invoice #", "Inv no"]), regex("invoice\\s*(?:no\\.?|number|#)\\s*[:#]?\\s*([A-Z0-9][A-Z0-9\\-/]{2,})", { group: 1 })],
    }),
    date("invoice_date", "The date the invoice was issued.", { required: true, aliases: ["Date of issue", "Issue date"], rules: [anchor(["Invoice date", "Date of issue", "Issued", "Date"], "date")] }),
    date("due_date", "The date payment is due.", { aliases: ["Payment due", "Pay by"], rules: [anchor(["Due date", "Payment due", "Pay by", "Due"], "date")] }),
    text("purchase_order", "The buyer's purchase order number this invoice refers to, when there is one.", { aliases: ["PO number", "P.O.", "Your reference"], rules: [keyValue(["PO number", "PO no", "Purchase order", "P.O."])] }),
    text("vendor_name", "The company that issued the invoice, usually in the letterhead.", { required: true, instructions: "Use the legal name, not a brand or a person's name." }),
    text("vendor_tax_id", "The supplier's tax or VAT registration number.", { aliases: ["VAT number", "Tax ID", "EIN", "GST number"], rules: [regex("\\b(?:VAT|Tax\\s*ID|EIN|GST)\\s*(?:no\\.?|number|#)?\\s*[:#]?\\s*([A-Z]{0,2}[0-9][A-Z0-9\\-. ]{5,})", { group: 1 })] }),
    text("bill_to", "The name of the customer the invoice is addressed to.", { aliases: ["Customer", "Sold to", "Billed to"] }),
    text("currency", "ISO 4217 code of the invoice currency.", { pattern: "^[A-Z]{3}$", examples: ["USD", "EUR"], instructions: "Convert symbols to a code: $ is USD unless the document says otherwise.", rules: [regex("\\b(USD|EUR|GBP|CAD|AUD|CHF|JPY|INR|SEK|NOK|DKK)\\b", { flags: "", group: 1 })] }),
    money("subtotal", "The total before tax and discounts.", { aliases: ["Net amount", "Amount before tax"], rules: [anchor(["Subtotal", "Sub-total", "Net total", "Net amount"], "amount")] }),
    money("tax_amount", "The total tax charged.", { aliases: ["VAT", "Sales tax", "GST"], rules: [anchor(["Tax", "VAT", "Sales tax", "GST"], "amount")] }),
    money("total_amount", "The amount the customer has to pay.", { required: true, aliases: ["Amount due", "Grand total", "Total due"], rules: [anchor(["Total due", "Amount due", "Grand total", "Balance due", "Total"], "amount", { occurrence: "last" })] }),
    text("payment_terms", "Terms of payment, such as Net 30.", { aliases: ["Terms"], rules: [keyValue(["Payment terms", "Terms"])] }),
    newField("line_items", {
      type: "array", description: "The goods or services billed, one entry per row of the invoice table.", item_type: null,
      fields: [column("description", "string", "What was sold."), column("quantity", "number", "How many units."), column("unit_price", "currency", "The price of one unit."), column("amount", "currency", "The line total.")],
      rules: [table({ description: ["Description", "Item", "Details", "Service"], quantity: ["Qty", "Quantity", "Units"], unit_price: ["Unit price", "Price", "Rate"], amount: ["Amount", "Line total", "Total"] })],
    }),
  ]);

const receipt = schema("receipt", "A point of sale receipt: merchant, time, items and what was paid.",
  "Receipts are often photographed or scanned at an angle; prefer the printed total over a handwritten one.", [
    text("merchant_name", "The shop or restaurant that issued the receipt, usually at the top.", { required: true }),
    text("merchant_address", "Street address of the merchant."),
    date("transaction_date", "The day of the purchase.", { required: true, rules: [anchor(["Date"], "date"), regex("\\b(\\d{1,2}[/.-]\\d{1,2}[/.-]\\d{2,4})\\b", { group: 1 })] }),
    text("transaction_time", "The time of the purchase, 24 hour or with am/pm.", { pattern: "^\\d{1,2}:\\d{2}", rules: [regex("\\b(\\d{1,2}:\\d{2}(?::\\d{2})?\\s*(?:am|pm)?)\\b", { group: 1 })] }),
    text("receipt_number", "The receipt, order or transaction number.", { aliases: ["Receipt no", "Order #", "Trans #"], rules: [keyValue(["Receipt", "Receipt no", "Order", "Trans", "Transaction"])] }),
    newField("payment_method", { type: "enum", description: "How the customer paid.", enum: ["cash", "credit_card", "debit_card", "mobile", "other"] }),
    text("card_last4", "The last four digits of the card used, when printed.", { pattern: "^\\d{4}$", rules: [regex("(?:\\*{2,}|x{2,}|ending in|ends in)\\s*(\\d{4})", { group: 1 })] }),
    money("subtotal", "The total before tax and tip.", { rules: [anchor(["Subtotal", "Sub total"], "amount")] }),
    money("tax", "The total tax charged.", { rules: [anchor(["Tax", "VAT", "GST"], "amount")] }),
    money("tip", "The gratuity added, when there is one.", { rules: [anchor(["Tip", "Gratuity"], "amount")] }),
    money("total", "The amount charged.", { required: true, rules: [anchor(["Total", "Amount due", "Balance due", "Grand total"], "amount", { occurrence: "last" })] }),
    newField("items", {
      type: "array", description: "The purchased items, one entry per printed line.", item_type: null,
      fields: [column("name", "string", "The item as printed."), column("quantity", "number", "How many."), column("price", "currency", "The price of the line.")],
      rules: [table({ name: ["Item", "Description", "Name"], quantity: ["Qty", "Quantity"], price: ["Price", "Amount", "Total"] })],
    }),
  ]);

const purchaseOrder = schema("purchase_order", "A purchase order sent to a supplier.",
  "Use the delivery date requested for the whole order. When items have their own dates, leave delivery_date empty.", [
    text("po_number", "The purchase order number.", { required: true, aliases: ["PO number", "PO no", "Order number"], rules: [keyValue(["PO number", "PO no", "Purchase order", "Order number"]), regex("\\bP\\.?O\\.?\\s*(?:no\\.?|number|#)?\\s*[:#]?\\s*([A-Z0-9][A-Z0-9\\-/]{2,})", { group: 1 })] }),
    date("order_date", "The day the order was placed.", { required: true, rules: [anchor(["Order date", "PO date", "Date"], "date")] }),
    date("delivery_date", "The day the goods are requested.", { aliases: ["Required by", "Ship date"], rules: [anchor(["Delivery date", "Required by", "Expected delivery", "Ship date"], "date")] }),
    text("buyer_name", "The company placing the order.", { required: true }),
    text("supplier_name", "The company the order is addressed to.", { required: true, aliases: ["Vendor", "Supplier"] }),
    text("ship_to", "The delivery address.", { aliases: ["Deliver to", "Ship to"], rules: [keyValue(["Ship to", "Deliver to", "Delivery address"])] }),
    text("bill_to", "The invoicing address.", { rules: [keyValue(["Bill to", "Invoice to"])] }),
    text("payment_terms", "Terms of payment.", { rules: [keyValue(["Payment terms", "Terms"])] }),
    text("currency", "ISO 4217 code of the order currency.", { pattern: "^[A-Z]{3}$", rules: [regex("\\b(USD|EUR|GBP|CAD|AUD|CHF|JPY|INR)\\b", { flags: "", group: 1 })] }),
    money("total_amount", "The order total.", { required: true, rules: [anchor(["Order total", "Total amount", "Total"], "amount", { occurrence: "last" })] }),
    newField("items", {
      type: "array", description: "The ordered items, one entry per row.", item_type: null,
      fields: [column("sku", "string", "The supplier's or buyer's item code."), column("description", "string", "What is ordered."), column("quantity", "integer", "How many units."),
        column("unit_price", "currency", "The price of one unit."), column("amount", "currency", "The line total.")],
      rules: [table({ sku: ["SKU", "Item no", "Part number", "Code"], description: ["Description", "Item", "Product"], quantity: ["Qty", "Quantity", "Ordered"], unit_price: ["Unit price", "Price", "Rate"], amount: ["Amount", "Line total", "Total"] })],
    }),
  ]);

const contract = schema("contract_summary", "The key terms of a contract, for a quick review.",
  "Summarize what the document states; never infer a term that is not written. Dates are those in the agreement, not the date it was scanned.", [
    text("title", "The title of the agreement.", { required: true }),
    newField("contract_type", { type: "enum", description: "The kind of agreement.", enum: ["services", "employment", "nda", "lease", "sales", "license", "partnership", "other"], required: true }),
    newField("parties", { type: "array", item_type: "string", description: "Legal names of everyone bound by the agreement.", required: true }),
    date("effective_date", "The day the agreement starts.", { required: true, rules: [anchor(["Effective date", "Effective as of", "Commencement date"], "date")] }),
    date("expiration_date", "The day the agreement ends, when stated.", { aliases: ["End date", "Expiry"], rules: [anchor(["Expiration date", "Expiry date", "End date"], "date")] }),
    newField("term_months", { type: "integer", description: "Length of the initial term in months.", minimum: 0 }),
    newField("auto_renewal", { type: "boolean", description: "True when the agreement renews by itself unless someone ends it." }),
    newField("termination_notice_days", { type: "integer", description: "Days of notice needed to terminate.", minimum: 0, rules: [regex("(\\d{1,3})\\s*(?:\\(\\d+\\)\\s*)?(?:calendar\\s+|business\\s+)?days'?\\s+(?:prior\\s+)?(?:written\\s+)?notice", { group: 1 })] }),
    money("contract_value", "The total value or the recurring fee, when stated."),
    text("payment_terms", "When and how the parties pay.", { instructions: "Quote the clause in one sentence." }),
    text("governing_law", "The jurisdiction whose law governs the agreement.", { rules: [regex("governed by (?:and construed in accordance with )?the laws? of ([A-Z][A-Za-z ,]+?)[.,;]", { flags: "", group: 1 })] }),
    newField("signatories", {
      type: "array", item_type: null, description: "The people who signed.",
      fields: [column("name", "string", "Full name."), column("title", "string", "Job title."), column("signed_date", "date", "The day of the signature.")],
    }),
    newField("key_obligations", { type: "array", item_type: "string", description: "The main duties of each party, one short sentence each.", instructions: "At most eight entries." }),
  ]);

const resume = schema("resume", "A candidate's resume or CV.",
  "The document may be in any language. Keep names and job titles as written. Experience is listed newest first.", [
    text("full_name", "The candidate's name, usually the largest text at the top.", { required: true }),
    text("email", "The e-mail address.", { pattern: "^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", rules: [regex("([\\w.+-]+@[\\w-]+(?:\\.[\\w-]+)+)", { flags: "", group: 1 })] }),
    text("phone", "The phone number as written.", { rules: [regex("(\\+?\\d[\\d\\s().-]{7,}\\d)", { flags: "", group: 1 })] }),
    text("location", "City and country the candidate lives in."),
    text("linkedin_url", "The LinkedIn profile address.", { rules: [regex("((?:https?://)?(?:[a-z]{2,3}\\.)?linkedin\\.com/in/[\\w-]+/?)", { group: 1 })] }),
    text("summary", "The profile or objective paragraph, when there is one."),
    newField("skills", { type: "array", item_type: "string", description: "Skills and technologies listed, one per entry." }),
    newField("total_experience_years", { type: "number", description: "Total years of professional experience.", minimum: 0, maximum: 60, instructions: "Use the number the resume states; otherwise add up the dated positions." }),
    newField("education", {
      type: "array", item_type: null, description: "Schools and degrees.",
      fields: [column("institution", "string", "The school."), column("degree", "string", "The degree or certificate."), column("field_of_study", "string", "The major."), column("graduation_year", "integer", "The year of graduation.")],
    }),
    newField("experience", {
      type: "array", item_type: null, description: "Positions held, newest first.",
      fields: [column("company", "string", "The employer."), column("title", "string", "The job title."), column("start_date", "date", "When the position began."), column("end_date", "date", "When it ended; empty for the current position."), column("description", "string", "What the candidate did.")],
    }),
    newField("languages", { type: "array", item_type: "string", description: "Spoken languages." }),
  ]);

export const SCHEMA_TEMPLATES: ConfigTemplate[] = [
  { id: "invoice", label: "Invoice", description: "Number, dates, vendor, totals with tax and the line item table. Rules read the common layouts without a model.", body: invoice },
  { id: "receipt", label: "Receipt", description: "Merchant, time, payment method, totals and purchased items.", body: receipt },
  { id: "purchase_order", label: "Purchase order", description: "Order and delivery dates, parties, addresses and the ordered items.", body: purchaseOrder },
  { id: "contract_summary", label: "Contract summary", description: "Parties, term, renewal, notice period, governing law and signatories. Best with a model.", body: contract },
  { id: "resume", label: "Resume", description: "Contact details, skills, education and work history.", body: resume },
];
