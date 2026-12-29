// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ConfigTemplate } from "../ConfigList";
import { blankTaxonomy, newLabel } from "../starters";
import type { LabelSpec, Taxonomy } from "../types";

const leaf = (name: string, description: string, examples: string[], aliases: string[] = []): LabelSpec => newLabel(name, { description, examples, aliases });
const group = (name: string, description: string, children: LabelSpec[]): LabelSpec => newLabel(name, { description, children });

function taxonomy(patch: Partial<Taxonomy>): Taxonomy {
  return { ...blankTaxonomy(), ...patch };
}

const DOCUMENT_TYPE = taxonomy({
  name: "Document type",
  description: "What kind of document a file is, as a first routing step for an inbox of mixed paperwork.",
  instructions: "Decide from the document as a whole, not from a single line. A purchase receipt that lists items and a total paid is a receipt even when it mentions an invoice number.",
  labels: [
    leaf("invoice", "A request for payment from a supplier: invoice number, due date, line items and a total to pay.",
      ["Invoice No. 10492. Payment due within 30 days. Subtotal 1,200.00, VAT 240.00, total due 1,440.00.", "Please remit payment to the account below, quoting the invoice number."], ["bill"]),
    leaf("receipt", "Proof that a purchase was already paid: store name, items, amount paid and payment method.",
      ["Thank you for shopping with us. Visa ending 4242. Total paid 23.80. Keep this receipt for returns."], ["till receipt"]),
    leaf("contract", "A legally binding agreement between named parties with terms, obligations and signatures.",
      ["This Agreement is entered into between the Supplier and the Customer. The parties agree to the following terms and conditions.", "IN WITNESS WHEREOF the parties have signed this agreement on the dates below."], ["agreement"]),
    leaf("letter", "A personal or business letter: sender and recipient address, a salutation, a body of text and a sign-off.",
      ["Dear Ms. Alvarez, I am writing to confirm the details of our meeting on Tuesday. Kind regards, J. Okafor."], ["correspondence"]),
    leaf("form", "A form with labelled blanks or checkboxes to be filled in, such as an application or a claim.",
      ["Applicant name: ________  Date of birth: ____/____/______  [ ] I confirm that the information given is correct."], ["application"]),
    leaf("report", "A structured analysis or summary with headings, findings and often figures or tables.",
      ["Quarterly operations report. Executive summary. Findings. Appendix A: Detailed figures."], ["analysis"]),
    leaf("other", "Anything that fits none of the labels above.", []),
  ],
  unknown: { mode: "label", label: "unknown", min_confidence: 0.5 },
});

const SUPPORT_TICKET = taxonomy({
  name: "Support ticket category",
  description: "Routes an incoming customer message to the team that can answer it, with a finer reason below each team.",
  instructions: "Pick the most specific label. When a message touches several topics, choose the one the customer needs resolved first.",
  labels: [
    group("billing", "Questions about charges, payments and invoices.", [
      leaf("refund", "The customer asks for money back.", ["I was charged twice for the same order, please refund the duplicate."]),
      leaf("invoice_question", "The customer asks about an invoice, a tax line or a billing address.", ["Can you resend the invoice for March? It needs our VAT number."]),
      leaf("payment_failed", "A payment was declined or did not go through.", ["My card was declined at checkout but my bank says there is no problem."]),
    ]),
    group("technical", "Something does not work as expected or the customer needs help using the product.", [
      leaf("outage", "The service is down or very slow for the customer.", ["Nothing loads for our whole office since this morning."]),
      leaf("bug_report", "A specific feature misbehaves in a repeatable way.", ["When I export to CSV the last column is always empty."]),
      leaf("how_to", "The customer asks how to do something.", ["How do I add a second user to our account?"]),
    ]),
    group("account", "Access to and settings of the customer's account.", [
      leaf("login_problem", "The customer cannot sign in or reset a password.", ["The password reset email never arrives."]),
      leaf("profile_change", "The customer wants to change contact details, plan or ownership.", ["Please change the account email to the address in my signature."]),
      leaf("cancellation", "The customer wants to close the account or stop a subscription.", ["I would like to cancel my subscription at the end of this month."]),
    ]),
  ],
  unknown: { mode: "review", label: "unknown", min_confidence: 0.55 },
});

const CONTRACT_TYPE = taxonomy({
  name: "Contract type",
  description: "A two level taxonomy of contracts: the family first, then the specific kind. Results carry a confidence for each level.",
  instructions: "Classify the contract by its main purpose. A services agreement that includes a confidentiality clause is still a service agreement; use the confidentiality labels only for stand-alone non-disclosure agreements.",
  labels: [
    group("commercial", "Agreements about buying, selling or providing goods, services or rights.", [
      leaf("sales_agreement", "Sale of goods between a seller and a buyer.", ["The Seller agrees to sell and the Buyer agrees to purchase the goods listed in Schedule A."]),
      leaf("service_agreement", "A provider performs services for a client for a fee.", ["The Provider shall perform the Services described in the Statement of Work and the Client shall pay the fees set out below."]),
      leaf("license_agreement", "Permission to use software, a brand or other intellectual property.", ["The Licensor grants the Licensee a non-exclusive, non-transferable license to use the Software."]),
    ]),
    group("employment", "Agreements between a person and the organization they work for.", [
      leaf("employment_contract", "A contract of employment with salary, hours and notice period.", ["The Employee will be employed as Analyst at a gross annual salary of 52,000. The probation period is six months."]),
      leaf("contractor_agreement", "An independent contractor engaged for a defined piece of work.", ["The Contractor is an independent contractor and not an employee of the Company."]),
    ]),
    group("confidentiality", "Stand-alone agreements to keep information secret.", [
      leaf("mutual_nda", "Both parties disclose and protect confidential information.", ["Each party may disclose Confidential Information to the other and agrees to protect it."]),
      leaf("one_way_nda", "Only one party discloses confidential information.", ["The Discloser will share Confidential Information with the Recipient solely for evaluating the proposed transaction."]),
    ]),
    group("real_estate", "Agreements about land and buildings.", [
      leaf("lease", "Renting a property for a period against rent.", ["The Landlord lets the Premises to the Tenant for a term of twelve months at a monthly rent of 1,850."]),
      leaf("purchase_agreement", "Buying a property.", ["The Seller agrees to sell the Property to the Buyer for a purchase price of 410,000, with completion on the closing date."]),
    ]),
  ],
  unknown: { mode: "review", label: "unknown", min_confidence: 0.5 },
});

export const TAXONOMY_TEMPLATES: ConfigTemplate[] = [
  { id: "document-type", label: "Document type", description: "Invoice, receipt, contract, letter, form and report, with an Other label for the rest. A good first taxonomy for a mixed inbox.", body: DOCUMENT_TYPE },
  { id: "support-ticket", label: "Support ticket category", description: "Billing, technical and account teams, each with sub-labels for the reason (refund, outage, login problem...).", body: SUPPORT_TICKET },
  { id: "contract-type", label: "Contract type (hierarchical)", description: "Commercial, employment, confidentiality and real estate families with the specific contract kinds below them.", body: CONTRACT_TYPE },
];
