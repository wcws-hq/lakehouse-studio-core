# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The industry preset data: what the setup companion recommends for an industry, a data sensitivity and the compliance regimes the organization works under.

A bundle is the merge of four layers: a baseline, the industry, the sensitivity level and one overlay per compliance regime. Where two layers disagree the stricter value
wins (longer audit retention, shorter sessions, a true switch over a false one, the stricter AI template). Lists are united.

This is data, not legal advice. The notes cite the rule a setting is meant to support so a reviewer can check it, and say plainly when a number is guidance. The disclaimer is part
of every bundle. The keys are documented at the end of docs/onboarding-contract.md; items/*.py turn the ones the platform can set into preset items, and the rest are shown as
suggestions.
"""
from __future__ import annotations

from typing import Any

DISCLAIMER = ("Presets are starting points chosen to be a sensible first setup for your industry. They are not legal advice and do not make you compliant on their own. "
              "Ask your compliance or legal team to review the final configuration.")

AI_ORDER = ("Open", "Internal", "Confidential", "Regulated")
MASK_ORDER = ("partial", "hash", "redact", "nullify")

# ------------------------------------------------------------------------------------------------------------------------------------ layers

BASELINE: dict[str, Any] = {
    "ai_template": "Internal", "ai_allow_external_models": True, "ai_protection": {"enabled": True, "seal_query_history": False},
    "audit_retention_days": 365, "password_min_length": 12, "password_require_complexity": False, "password_history": 5, "password_breach_check": True,
    "mfa_required": True, "session_idle_hours": 8, "session_absolute_days": 7, "trusted_device_days": 14, "table_access_mode": "grants", "token_max_lifetime_days": 180,
    "docintel": {"retention_days": 0, "encrypt_at_rest": False, "allow_external_models": True},
}

SENSITIVITY: dict[str, dict[str, Any]] = {
    "public": {
        "ai_template": "Open", "mfa_required": False, "password_history": 3, "password_breach_check": False, "session_idle_hours": 12, "session_absolute_days": 14,
        "trusted_device_days": 30, "table_access_mode": "open", "token_max_lifetime_days": 365,
        "text": "Open data with light controls: sign-in stays simple, tables are open to signed-in people and AI may use any enabled model.",
    },
    "internal": {
        "ai_template": "Internal", "workspace_items_visibility": "private",
        "text": "Company-internal data: a second factor for everyone, access by grants, private notebooks, queries and dashboards, and sensible session and token limits.",
    },
    "confidential": {
        "ai_template": "Confidential", "workspace_items_visibility": "private", "ai_allow_external_models": False, "ai_protection": {"enabled": True, "seal_query_history": True}, "audit_retention_days": 730,
        "password_min_length": 14, "password_require_complexity": True, "password_history": 8, "session_idle_hours": 4, "session_absolute_days": 3, "trusted_device_days": 7,
        "token_max_lifetime_days": 90, "docintel": {"retention_days": 0, "encrypt_at_rest": True, "allow_external_models": False},
        "masking": {"categories": ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN"], "style": "partial"},
        "text": "Confidential data: personal data is redacted before any external model sees a prompt, AI content is sealed, sessions are short and tables are masked by default.",
    },
    "regulated": {
        "ai_template": "Regulated", "workspace_items_visibility": "private", "ai_allow_external_models": False, "ai_protection": {"enabled": True, "seal_query_history": True}, "audit_retention_days": 1095,
        "password_min_length": 14, "password_require_complexity": True, "password_history": 12, "session_idle_hours": 1, "session_absolute_days": 1, "trusted_device_days": 0,
        "token_max_lifetime_days": 30, "docintel": {"retention_days": 0, "encrypt_at_rest": True, "allow_external_models": False},
        "masking": {"categories": ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "US_BANK_NUMBER", "US_PASSPORT", "US_DRIVER_LICENSE"], "style": "redact"},
        "text": "Regulated data: nothing leaves this host for AI, sessions are as short as the platform allows, trusted devices are off and sensitive columns are masked.",
    },
}

COMPLIANCE: dict[str, dict[str, Any]] = {
    "hipaa": {
        "label": "HIPAA", "ai_template": "Regulated", "ai_allow_external_models": False, "audit_retention_days": 2190, "mfa_required": True, "password_min_length": 14,
        "session_idle_hours": 1, "session_absolute_days": 1, "trusted_device_days": 0, "ai_protection": {"enabled": True, "seal_query_history": True},
        "docintel": {"retention_days": 0, "encrypt_at_rest": True, "allow_external_models": False},
        "pii_categories": ["PERSON", "US_SSN", "PHONE_NUMBER", "EMAIL_ADDRESS", "LOCATION", "IP_ADDRESS", "MEDICAL_LICENSE", "US_DRIVER_LICENSE", "UK_NHS"],
        "masking": {"categories": ["PERSON", "US_SSN", "PHONE_NUMBER", "EMAIL_ADDRESS", "US_DRIVER_LICENSE", "MEDICAL_LICENSE"], "style": "redact"},
        "groups": [{"name": "Privacy Officers", "description": "Review disclosures of protected health information and handle patient requests."}],
        "glossary": [{"term": "PHI", "definition": "Protected health information: individually identifiable health information held or sent by a covered entity or its business associate, in any form.", "domain": "Privacy"}],
        "notes": ["Audit retention of 6 years follows the HIPAA documentation retention period (45 CFR 164.316(b)(2)(i)). It is guidance for your policy records, not a statement that every audit log must be kept 6 years.",
                  "Tag columns that hold PHI and mask them for everyone who does not need them: this supports the minimum necessary standard (45 CFR 164.502(b)).",
                  "Each person signs in with their own account and a second factor, which supports unique user identification (45 CFR 164.312(a)(2)(i)). Do not share logins.",
                  "Automatic logoff is an addressable specification (45 CFR 164.312(a)(2)(iii)). The platform's idle limit is whole hours, so the shortest setting is 1 hour.",
                  "AI runs on the Regulated template with no external models, so no PHI reaches a provider you have no business associate agreement with. If you do sign one, review the AI governance template before relaxing it."],
    },
    "pci": {
        "label": "PCI DSS", "ai_template": "Regulated", "ai_allow_external_models": False, "audit_retention_days": 365, "mfa_required": True, "password_min_length": 12,
        "password_require_complexity": True, "session_idle_hours": 1, "trusted_device_days": 0, "ai_protection": {"enabled": True, "seal_query_history": True},
        "docintel": {"retention_days": 90, "encrypt_at_rest": True, "allow_external_models": False},
        "pii_categories": ["CREDIT_CARD", "IBAN_CODE", "US_BANK_NUMBER", "PERSON", "EMAIL_ADDRESS"],
        "masking": {"categories": ["CREDIT_CARD", "IBAN_CODE", "US_BANK_NUMBER"], "style": "partial"},
        "glossary": [{"term": "Cardholder data", "definition": "The primary account number (PAN), with the cardholder name, expiration date or service code when stored with it.", "domain": "Payments"}],
        "notes": ["Mask the primary account number whenever it is shown: PCI DSS 4.0 requirement 3.4.1 allows at most the first six and last four digits. The partial mask keeps less than that.",
                  "A second factor and a password of at least 12 characters with letters and digits support requirements 8.3.6 and 8.4.2.",
                  "Audit history is kept for 365 days, matching requirement 10.5.1 (at least 12 months, the latest 3 months immediately available).",
                  "Requirement 8.2.8 asks for re-authentication after 15 idle minutes. The platform's idle limit is whole hours, so the shortest setting is 1 hour. Use a shorter limit at your gateway if you need it.",
                  "Card data never goes to an external model: the Regulated AI template blocks prompts that carry card numbers and allows local models only.",
                  "Best practice is to avoid storing card numbers here at all. Keep the cardholder data environment outside the platform where you can."],
    },
    "gdpr": {
        "label": "GDPR", "ai_template": "Confidential", "ai_allow_external_models": False, "audit_retention_days": 365, "mfa_required": True,
        "ai_protection": {"enabled": True, "seal_query_history": True}, "docintel": {"retention_days": 365, "encrypt_at_rest": True, "allow_external_models": False},
        "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "IP_ADDRESS", "LOCATION", "IBAN_CODE", "NRP"],
        "masking": {"categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "IBAN_CODE"], "style": "hash"},
        "groups": [{"name": "Data Protection", "description": "Handle data subject requests and review how personal data is used."}],
        "glossary": [{"term": "Personal data", "definition": "Any information relating to an identified or identifiable natural person (GDPR Article 4(1)).", "domain": "Privacy"},
                     {"term": "Data subject", "definition": "The person that personal data is about.", "domain": "Privacy"}],
        "notes": ["Storage limitation (Article 5(1)(e)): documents processed by Document Intelligence are purged after 365 days. Set the period your records schedule requires.",
                  "Erasure (Article 17): use the data subject erasure tool on the PII page. It deletes the person's rows and issues a certificate.",
                  "Audit logs hold personal data too, so the preset keeps them 365 days instead of longer. Raise it if another law requires more.",
                  "AI answers for personal data run on the Confidential template: personal data is replaced with placeholders and external models are off. Sending personal data outside the EU needs its own legal basis.",
                  "Security of processing (Article 32): sealed AI content, a second factor, short sessions and grants-based access are on."],
    },
    "soc2": {
        "label": "SOC 2", "audit_retention_days": 365, "mfa_required": True, "password_min_length": 12, "password_history": 5, "session_idle_hours": 8, "token_max_lifetime_days": 90,
        "ai_template": "Internal", "ai_protection": {"enabled": True, "seal_query_history": False},
        "groups": [{"name": "Access Reviewers", "description": "Review who holds which role every quarter and record the result."}],
        "notes": ["Logical access (criteria CC6): a second factor, access by grants, short-lived tokens and quarterly access reviews are the usual evidence.",
                  "Monitoring (CC7): audit logs are kept at least 365 days so a 12 month audit window is covered. Turn on diagnostics alerts as well.",
                  "Change management (CC8): keep dbt and notebooks in Git folders so every change has an author and a history.",
                  "SOC 2 is an audit of your own controls. These settings help you meet them, they do not replace the audit."],
    },
    "iso27001": {
        "label": "ISO 27001", "audit_retention_days": 365, "mfa_required": True, "password_min_length": 12, "password_history": 8, "token_max_lifetime_days": 90, "ai_template": "Internal",
        "groups": [{"name": "Information Security", "description": "Own the risk register and review access and logging."}],
        "notes": ["Annex A 5.15 and 8.5 (access control and secure authentication): second factor, access by grants and a password policy are on.",
                  "Annex A 8.15 (logging): audit logs are kept 365 days. Your risk assessment decides the period you really need.",
                  "Annex A 8.24 (cryptography): AI content is sealed and Document Intelligence storage is encrypted for confidential and regulated data. Configure the AI key ring and a KMS for key custody.",
                  "ISO 27001 certifies a management system. These settings support controls, they are not the certification."],
    },
    "ccpa": {
        "label": "CCPA", "audit_retention_days": 730, "ai_template": "Internal",
        "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "IP_ADDRESS", "LOCATION"],
        "groups": [{"name": "Privacy Requests", "description": "Handle requests to know, delete and opt out."}],
        "glossary": [{"term": "Consumer", "definition": "A California resident whose personal information a business collects.", "domain": "Privacy"}],
        "notes": ["Records of consumer requests are kept 24 months under the California regulations (11 CCR 7101). Audit logs are kept 730 days so the trail of how requests were handled is there.",
                  "Deletion requests: use the data subject erasure tool on the PII page and keep its certificate.",
                  "Selling or sharing personal information needs an opt-out. Delta Sharing and the marketplace are the places to review for that."],
    },
}

# ------------------------------------------------------------------------------------------------------------------------------------ industries


def _g(name: str, description: str) -> dict[str, str]:
    return {"name": name, "description": description}


def _t(term: str, definition: str, domain: str) -> dict[str, str]:
    return {"term": term, "definition": definition, "domain": domain}


def _d(name: str, description: str) -> dict[str, str]:
    return {"name": name, "description": description}


def _q(kind: str, column_hint: str, description: str) -> dict[str, str]:
    return {"kind": kind, "column_hint": column_hint, "description": description}


COMMON_GROUPS = [_g("Data Stewards", "Own definitions, certify tables and decide who gets access."), _g("Analysts", "Explore data and build dashboards."),
                 _g("Data Engineers", "Build and run pipelines and jobs.")]

INDUSTRIES: dict[str, dict[str, Any]] = {
    "finance": {
        "label": "Finance and banking", "sample_dataset": "finance", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "IBAN_CODE", "CREDIT_CARD", "US_BANK_NUMBER", "US_SSN"],
        "audit_retention_days": 2555, "roles": [("Analyst", "Explore transactions without changing the catalog."), ("Auditor", "Read the audit trail and AI activity for reviews."),
                                                ("Data Engineer", "Build and run the pipelines.")],
        "groups": [*COMMON_GROUPS, _g("Risk and Compliance", "Review controls, model risk and regulatory reports.")],
        "domains": [_d("Payments", "Transactions, settlements and card activity."), _d("Customers", "Customer profiles and KYC records."), _d("Risk", "Credit, market and fraud risk.")],
        "glossary": [_t("KYC", "Know your customer: the checks a bank does to verify who a customer is.", "Customers"), _t("AML", "Anti-money laundering: the controls that detect and report suspicious activity.", "Risk"),
                     _t("Settlement", "The final transfer of money or securities that completes a trade or payment.", "Payments"), _t("Counterparty", "The other party in a transaction.", "Risk"),
                     _t("Ledger", "The book of record that holds every posted entry.", "Payments")],
        "dq_rules": [_q("not_null", "account_id", "Every transaction belongs to an account."), _q("unique", "transaction_id", "A transaction id appears once."),
                     _q("range", "amount", "Amounts are within a plausible range."), _q("freshness", "posted_at", "New transactions arrive every day.")],
        "integrations": ["sso", "mail_server", "backups", "git", "kms"],
        "notes": ["Audit retention of 7 years is a common guidance period for financial records. Check the rule that applies to you, for example SEC Rule 17a-4 or your local regulator."],
    },
    "insurance": {
        "label": "Insurance", "sample_dataset": "finance", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "US_SSN", "IBAN_CODE", "LOCATION", "US_DRIVER_LICENSE"],
        "audit_retention_days": 2190, "roles": [("Analyst", "Analyze policies and claims."), ("Auditor", "Review access and AI activity."), ("Data Engineer", "Build claims and policy pipelines.")],
        "groups": [*COMMON_GROUPS, _g("Claims Analytics", "Analyze claims, reserves and fraud signals.")],
        "domains": [_d("Policies", "Policies, coverages and premiums."), _d("Claims", "Claims, reserves and payouts."), _d("Underwriting", "Risk assessment and pricing.")],
        "glossary": [_t("Premium", "The amount a policyholder pays for coverage.", "Policies"), _t("Claim", "A request by a policyholder for payment under a policy.", "Claims"),
                     _t("Loss ratio", "Claims paid plus expenses divided by premiums earned.", "Underwriting"), _t("Reserve", "Money set aside to pay claims that are expected but not yet paid.", "Claims")],
        "dq_rules": [_q("not_null", "policy_id", "Every claim points to a policy."), _q("unique", "claim_id", "A claim id appears once."), _q("range", "claim_amount", "Claim amounts are not negative."),
                     _q("freshness", "updated_at", "Claims data is refreshed daily.")],
        "integrations": ["sso", "mail_server", "backups", "docintel", "kms"],
        "notes": ["Insurers keep records for periods set by each state or country. 6 years of audit logs is a guidance starting point."],
    },
    "healthcare": {
        "label": "Healthcare and life sciences", "sample_dataset": "healthcare", "pii_categories": ["PERSON", "US_SSN", "PHONE_NUMBER", "EMAIL_ADDRESS", "LOCATION", "MEDICAL_LICENSE", "UK_NHS", "IP_ADDRESS"],
        "audit_retention_days": 2190, "roles": [("Analyst", "Analyze de-identified clinical and operational data."), ("Auditor", "Review who opened patient data."), ("Security Admin", "Manage access and the audit trail.")],
        "groups": [*COMMON_GROUPS, _g("Clinical Data", "Work with clinical data under the minimum necessary rule.")],
        "domains": [_d("Clinical", "Encounters, diagnoses and orders."), _d("Operations", "Scheduling, capacity and staffing."), _d("Research", "De-identified datasets for studies.")],
        "glossary": [_t("PHI", "Protected health information: individually identifiable health information held or sent by a covered entity or its business associate.", "Clinical"),
                     _t("Covered entity", "A health plan, clearinghouse or provider that sends health information electronically.", "Clinical"),
                     _t("Minimum necessary", "Use or share only the least PHI needed for the purpose.", "Clinical"),
                     _t("De-identification", "Removing identifiers so health data no longer identifies a person, by Safe Harbor or Expert Determination.", "Research"),
                     _t("Encounter", "One interaction between a patient and a provider.", "Clinical")],
        "dq_rules": [_q("not_null", "patient_id", "Every encounter belongs to a patient."), _q("unique", "encounter_id", "An encounter id appears once."), _q("valid_values", "sex", "Coded values come from the allowed list."),
                     _q("freshness", "encounter_date", "Encounters load daily.")],
        "integrations": ["sso", "mail_server", "backups", "kms", "ai_local"],
        "notes": ["Use the healthcare sample data to try the setup. It is synthetic: no real patients."],
    },
    "retail": {
        "label": "Retail and e-commerce", "sample_dataset": "retail", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "LOCATION", "IP_ADDRESS"], "audit_retention_days": 365,
        "roles": [("Analyst", "Analyze sales and customers."), ("Data Engineer", "Build the order and catalog pipelines."), ("Viewer", "Read dashboards.")],
        "groups": [*COMMON_GROUPS, _g("Merchandising", "Use sales and stock data to plan ranges and pricing.")],
        "domains": [_d("Sales", "Orders, returns and revenue."), _d("Customers", "Customer profiles and loyalty."), _d("Inventory", "Stock levels and suppliers.")],
        "glossary": [_t("AOV", "Average order value: revenue divided by the number of orders.", "Sales"), _t("SKU", "Stock keeping unit: the code for one sellable product variant.", "Inventory"),
                     _t("Conversion rate", "Share of visits that end in an order.", "Sales"), _t("Churn", "Customers who stop buying in a period.", "Customers")],
        "dq_rules": [_q("not_null", "order_id", "Every order line belongs to an order."), _q("unique", "order_id", "An order id appears once per order table."), _q("range", "quantity", "Quantities are positive."),
                     _q("freshness", "order_date", "Orders arrive every day.")],
        "integrations": ["mail_server", "backups", "dbt", "webhooks"],
        "notes": [],
    },
    "manufacturing": {
        "label": "Manufacturing", "sample_dataset": "operations", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER"], "audit_retention_days": 365,
        "roles": [("Analyst", "Analyze production and quality."), ("Data Engineer", "Build sensor and ERP pipelines."), ("ML Engineer", "Build maintenance and quality models.")],
        "groups": [*COMMON_GROUPS, _g("Plant Operations", "Use line and machine data to run the plant.")],
        "domains": [_d("Production", "Lines, shifts and output."), _d("Quality", "Inspections, defects and scrap."), _d("Maintenance", "Machines, downtime and work orders.")],
        "glossary": [_t("OEE", "Overall equipment effectiveness: availability times performance times quality.", "Production"), _t("Scrap rate", "Share of produced units that cannot be sold.", "Quality"),
                     _t("MTBF", "Mean time between failures of a machine.", "Maintenance"), _t("Work order", "A task to repair or service equipment.", "Maintenance")],
        "dq_rules": [_q("not_null", "machine_id", "Every reading belongs to a machine."), _q("range", "temperature", "Sensor values are in the physical range."), _q("freshness", "reading_time", "Sensors report continuously.")],
        "integrations": ["backups", "dbt", "serving", "webhooks"],
        "notes": [],
    },
    "telecom": {
        "label": "Telecom", "sample_dataset": "operations", "pii_categories": ["PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "IP_ADDRESS", "LOCATION", "MAC_ADDRESS"], "audit_retention_days": 730,
        "roles": [("Analyst", "Analyze usage and churn."), ("Data Engineer", "Build call record and network pipelines."), ("Auditor", "Review access to subscriber data.")],
        "groups": [*COMMON_GROUPS, _g("Network Analytics", "Analyze traffic, quality and outages.")],
        "domains": [_d("Subscribers", "Customers, plans and billing."), _d("Network", "Cells, traffic and outages."), _d("Usage", "Call and data records.")],
        "glossary": [_t("CDR", "Call detail record: one row per call, text or data session.", "Usage"), _t("ARPU", "Average revenue per user over a period.", "Subscribers"),
                     _t("Churn", "Subscribers who leave in a period.", "Subscribers"), _t("QoS", "Quality of service measures such as latency and drop rate.", "Network")],
        "dq_rules": [_q("not_null", "subscriber_id", "Every record belongs to a subscriber."), _q("range", "duration_seconds", "Durations are not negative."), _q("freshness", "event_time", "Records arrive within the hour.")],
        "integrations": ["sso", "backups", "dbt", "webhooks"],
        "notes": ["Call records and location data are personal data in most countries. Check retention limits set by your telecom regulator."],
    },
    "energy": {
        "label": "Energy and utilities", "sample_dataset": "operations", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "LOCATION"], "audit_retention_days": 365,
        "roles": [("Analyst", "Analyze consumption and grid data."), ("Data Engineer", "Build meter and sensor pipelines."), ("ML Engineer", "Build forecasting models.")],
        "groups": [*COMMON_GROUPS, _g("Grid Operations", "Use telemetry to operate and plan the grid.")],
        "domains": [_d("Metering", "Smart meter readings and billing."), _d("Grid", "Substations, feeders and outages."), _d("Assets", "Equipment and maintenance.")],
        "glossary": [_t("Smart meter", "A meter that reports consumption at short intervals.", "Metering"), _t("Load", "Electric power demanded at a point in time.", "Grid"),
                     _t("SAIDI", "System average interruption duration index: average outage minutes per customer.", "Grid"), _t("Asset", "A piece of equipment such as a transformer.", "Assets")],
        "dq_rules": [_q("not_null", "meter_id", "Every reading belongs to a meter."), _q("range", "kwh", "Readings are not negative."), _q("freshness", "reading_time", "Meters report on schedule.")],
        "integrations": ["backups", "dbt", "serving", "webhooks"],
        "notes": ["Operators of critical infrastructure often have their own log retention rules (for example NERC CIP in North America). Check the rule that applies to you."],
    },
    "public_sector": {
        "label": "Public sector", "sample_dataset": "operations", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "LOCATION", "US_SSN", "US_PASSPORT", "US_DRIVER_LICENSE"], "audit_retention_days": 1095,
        "roles": [("Analyst", "Analyze service and program data."), ("Auditor", "Review access for oversight."), ("Security Admin", "Manage access and logs.")],
        "groups": [*COMMON_GROUPS, _g("Records Management", "Apply the records schedule and handle public records requests.")],
        "domains": [_d("Services", "Citizen services and cases."), _d("Finance", "Budgets and procurement."), _d("Open Data", "Datasets published to the public.")],
        "glossary": [_t("Open data", "Data an agency chooses to publish for anyone to use.", "Open Data"), _t("Case", "One request or matter handled by an agency.", "Services"),
                     _t("Records schedule", "The rule that says how long each type of record is kept.", "Services"), _t("Program", "A funded set of services with a goal.", "Finance")],
        "dq_rules": [_q("not_null", "case_id", "Every record belongs to a case."), _q("unique", "case_id", "A case id appears once."), _q("freshness", "updated_at", "Case data is refreshed daily.")],
        "integrations": ["sso", "mail_server", "backups", "delta_sharing"],
        "notes": ["Public bodies follow a records schedule. Replace the audit retention period with the one that applies to you."],
    },
    "education": {
        "label": "Education", "sample_dataset": "operations", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "LOCATION", "US_SSN"], "audit_retention_days": 1095,
        "roles": [("Analyst", "Analyze enrollment and outcomes."), ("Data Engineer", "Build student information pipelines."), ("Viewer", "Read dashboards.")],
        "groups": [*COMMON_GROUPS, _g("Institutional Research", "Study enrollment, retention and outcomes.")],
        "domains": [_d("Students", "Enrollment and progress."), _d("Courses", "Courses, sections and grades."), _d("Finance", "Tuition and aid.")],
        "glossary": [_t("Enrollment", "The number of students registered in a term.", "Students"), _t("Retention rate", "Share of students who continue from one term or year to the next.", "Students"),
                     _t("Cohort", "A group of students who start together.", "Students"), _t("Education record", "A record directly related to a student and kept by the institution.", "Students")],
        "dq_rules": [_q("not_null", "student_id", "Every enrollment belongs to a student."), _q("unique", "enrollment_id", "An enrollment id appears once."), _q("range", "grade", "Grades are in the allowed scale.")],
        "integrations": ["sso", "mail_server", "backups", "dashboards"],
        "notes": ["Student records are protected by laws such as FERPA in the United States. Keep access limited to people with a legitimate educational interest."],
    },
    "media": {
        "label": "Media", "sample_dataset": "saas", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "IP_ADDRESS", "URL", "PHONE_NUMBER"], "audit_retention_days": 365,
        "roles": [("Analyst", "Analyze audience and content."), ("Data Engineer", "Build event and content pipelines."), ("ML Engineer", "Build recommendation models.")],
        "groups": [*COMMON_GROUPS, _g("Audience Insights", "Study reach, engagement and subscriptions.")],
        "domains": [_d("Audience", "Visitors, sessions and subscribers."), _d("Content", "Articles, video and metadata."), _d("Revenue", "Advertising and subscriptions.")],
        "glossary": [_t("MAU", "Monthly active users: distinct users active in a month.", "Audience"), _t("Session", "A group of visits by one user in a short time.", "Audience"),
                     _t("CPM", "Cost per thousand ad impressions.", "Revenue"), _t("Engagement", "How much people read, watch or interact.", "Audience")],
        "dq_rules": [_q("not_null", "user_id", "Every event has a user or a visitor id."), _q("freshness", "event_time", "Events arrive within the hour."), _q("range", "duration_seconds", "Durations are not negative.")],
        "integrations": ["mail_server", "dbt", "serving", "webhooks"],
        "notes": [],
    },
    "logistics": {
        "label": "Logistics", "sample_dataset": "operations", "pii_categories": ["PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "LOCATION"], "audit_retention_days": 365,
        "roles": [("Analyst", "Analyze shipments and routes."), ("Data Engineer", "Build tracking and ERP pipelines."), ("ML Engineer", "Build ETA and routing models.")],
        "groups": [*COMMON_GROUPS, _g("Network Planning", "Plan routes, hubs and capacity.")],
        "domains": [_d("Shipments", "Orders, parcels and deliveries."), _d("Fleet", "Vehicles, drivers and maintenance."), _d("Warehouses", "Stock and handling.")],
        "glossary": [_t("ETA", "Estimated time of arrival of a shipment.", "Shipments"), _t("On-time delivery", "Share of shipments delivered by the promised time.", "Shipments"),
                     _t("Dwell time", "How long a shipment waits at a location.", "Warehouses"), _t("Last mile", "The final leg of a delivery to the customer.", "Shipments")],
        "dq_rules": [_q("not_null", "shipment_id", "Every event belongs to a shipment."), _q("freshness", "scan_time", "Scans arrive within minutes."), _q("range", "weight_kg", "Weights are positive.")],
        "integrations": ["backups", "dbt", "serving", "webhooks"],
        "notes": [],
    },
    "saas": {
        "label": "SaaS and tech", "sample_dataset": "saas", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "IP_ADDRESS", "PHONE_NUMBER", "URL"], "audit_retention_days": 365,
        "roles": [("Analyst", "Analyze product usage and revenue."), ("Data Engineer", "Build event and billing pipelines."), ("ML Engineer", "Build product models.")],
        "groups": [*COMMON_GROUPS, _g("Product Analytics", "Study adoption, retention and experiments.")],
        "domains": [_d("Product", "Events, features and experiments."), _d("Revenue", "Subscriptions, invoices and usage."), _d("Customers", "Accounts and support.")],
        "glossary": [_t("MRR", "Monthly recurring revenue: the subscription revenue expected each month.", "Revenue"), _t("Churn", "Customers or revenue lost in a period.", "Revenue"),
                     _t("DAU", "Daily active users: distinct users active in a day.", "Product"), _t("Activation", "The point where a new user first gets value.", "Product")],
        "dq_rules": [_q("not_null", "account_id", "Every event belongs to an account."), _q("unique", "event_id", "An event id appears once."), _q("freshness", "event_time", "Events arrive within the hour.")],
        "integrations": ["sso", "mail_server", "dbt", "git", "service_principal", "webhooks"],
        "notes": [],
    },
    "other": {
        "label": "Other", "sample_dataset": "operations", "pii_categories": ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER"], "audit_retention_days": 365,
        "roles": [("Analyst", "Explore data and build dashboards."), ("Data Engineer", "Build pipelines and jobs."), ("Viewer", "Read dashboards and tables.")],
        "groups": list(COMMON_GROUPS),
        "domains": [_d("Operations", "How the organization runs day to day."), _d("Finance", "Budgets, revenue and costs."), _d("People", "Employees and teams.")],
        "glossary": [_t("KPI", "Key performance indicator: a number the organization tracks to know how it is doing.", "Operations"), _t("Data steward", "The person who owns a dataset's definition and quality.", "Operations"),
                     _t("Source of truth", "The one dataset that wins when numbers disagree.", "Operations")],
        "dq_rules": [_q("not_null", "id", "Every row has an id."), _q("unique", "id", "An id appears once."), _q("freshness", "updated_at", "Data is refreshed on schedule.")],
        "integrations": ["mail_server", "backups", "git"],
        "notes": [],
    },
}

INTEGRATIONS: dict[str, str] = {
    "sso": "Single sign-on with your identity provider, so access follows your directory.",
    "mail_server": "A mail server for invitations, password resets and alert emails.",
    "apprise": "Chat and paging destinations for alerts through Apprise.",
    "backups": "Scheduled backups with a tested restore.",
    "kms": "A key management service to hold the AI encryption key outside this host.",
    "git": "Git folders so notebooks and dbt changes have an author and a history.",
    "dbt": "A dbt project for tested, documented transformations.",
    "delta_sharing": "Delta Sharing to give partners read access without copying data.",
    "docintel": "Document Intelligence to turn forms and PDFs into structured data.",
    "ai_local": "A local model for AI features, so nothing leaves this host.",
    "serving": "Model serving for predictions your applications call.",
    "webhooks": "Outbound webhooks to send events to other systems.",
    "service_principal": "A service principal and token for automation and CI.",
    "dashboards": "Dashboards with scheduled refresh for the teams that read numbers.",
}

SAMPLE_TITLES = {"retail": "Retail orders", "finance": "Payments and accounts", "healthcare": "Synthetic encounters (no real patients)", "saas": "Product events and subscriptions",
                 "operations": "Operations records"}

# ------------------------------------------------------------------------------------------------------------------------------------ merging

_MAX = ("audit_retention_days", "password_min_length", "password_history")
_MIN = ("session_idle_hours", "session_absolute_days", "trusted_device_days", "token_max_lifetime_days")
_OR = ("mfa_required", "password_require_complexity", "password_breach_check")


def _merge_dict(base: dict[str, Any], over: dict[str, Any], mode: str) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if k not in out:
            out[k] = v
        elif isinstance(v, bool):
            out[k] = (out[k] or v) if mode == "or" else (out[k] and v)
        elif isinstance(v, int):
            cur = out[k]
            out[k] = (min(cur, v) if (cur and v) else (cur or v)) if mode == "min_nonzero" else max(cur, v)
    return out


def _fold(bundle: dict[str, Any], layer: dict[str, Any]) -> dict[str, Any]:
    """Fold one layer into the bundle, stricter value wins."""
    out = dict(bundle)
    for k in _MAX:
        if k in layer:
            out[k] = max(out.get(k, 0), layer[k])
    for k in _MIN:
        if k in layer:
            out[k] = layer[k] if k not in out else min(out[k], layer[k])
    for k in _OR:
        if k in layer:
            out[k] = bool(out.get(k)) or bool(layer[k])
    if "ai_allow_external_models" in layer:
        out["ai_allow_external_models"] = bool(out.get("ai_allow_external_models", True)) and bool(layer["ai_allow_external_models"])
    if "ai_template" in layer:
        cur = out.get("ai_template", "Open")
        out["ai_template"] = layer["ai_template"] if AI_ORDER.index(layer["ai_template"]) > AI_ORDER.index(cur) else cur
    if "table_access_mode" in layer and (layer["table_access_mode"] == "grants" or "table_access_mode" not in out):
        out["table_access_mode"] = layer["table_access_mode"]
    if layer.get("workspace_items_visibility") == "private":
        out["workspace_items_visibility"] = "private"
    if "ai_protection" in layer:
        out["ai_protection"] = _merge_dict(out.get("ai_protection", {}), layer["ai_protection"], "or")
    if "docintel" in layer:
        cur = dict(out.get("docintel", {}))
        new = layer["docintel"]
        merged = {"retention_days": cur.get("retention_days", 0), "encrypt_at_rest": bool(cur.get("encrypt_at_rest")) or bool(new.get("encrypt_at_rest")),
                  "allow_external_models": bool(cur.get("allow_external_models", True)) and bool(new.get("allow_external_models", True))}
        a, b = cur.get("retention_days", 0), new.get("retention_days", 0)
        merged["retention_days"] = min(a, b) if (a and b) else (a or b)  # 0 keeps documents forever, so any real period is stricter
        out["docintel"] = merged
    if "masking" in layer:
        cur = out.get("masking") or {"categories": [], "style": layer["masking"]["style"]}
        style = layer["masking"]["style"] if MASK_ORDER.index(layer["masking"]["style"]) > MASK_ORDER.index(cur["style"]) else cur["style"]
        out["masking"] = {"categories": sorted({*cur["categories"], *layer["masking"]["categories"]}), "style": style}
    for k in ("pii_categories",):
        if k in layer:
            out[k] = sorted({*out.get(k, []), *layer[k]})
    for k, ident in (("groups", "name"), ("glossary", "term"), ("domains", "name"), ("dq_rules", "column_hint"), ("roles", "name")):
        if k in layer:
            have = {e[ident] for e in out.get(k, [])}
            out[k] = [*out.get(k, []), *(e for e in layer[k] if e[ident] not in have)]
    if "sample_dataset" in layer:
        out["sample_dataset"] = layer["sample_dataset"]
    if layer.get("notes"):
        out["notes"] = [*out.get("notes", []), *layer["notes"]]
    return out


def bundle(industry: str, sensitivity: str, compliance: list[str]) -> dict[str, Any]:
    """The merged bundle for an industry, a sensitivity and the compliance regimes (`none` or an empty list means no regime overlay)."""
    ind = INDUSTRIES.get(industry) or INDUSTRIES["other"]
    sens = SENSITIVITY.get(sensitivity) or SENSITIVITY["internal"]
    regimes = [c for c in compliance if c in COMPLIANCE]
    # The sensitivity level is the primary setting and replaces the baseline (public data may relax it); the industry and the regimes can only make it stricter.
    out: dict[str, Any] = {**BASELINE}
    for k, v in sens.items():
        if k != "text":
            out[k] = {**out.get(k, {}), **v} if isinstance(v, dict) else v
    for layer in ({k: v for k, v in ind.items() if k not in ("label", "roles", "integrations")}, *({k: v for k, v in COMPLIANCE[c].items() if k != "label"} for c in regimes)):
        out = _fold(out, layer)
    out["roles"] = [{"name": n, "why": w} for n, w in ind["roles"]]
    out["integrations"] = sorted(set(ind["integrations"]) | ({"kms"} if sensitivity in ("confidential", "regulated") else set()) | ({"sso"} if regimes else set()))
    # Sensitive data that sits behind a prompt needs a local model to be useful, so say so.
    if out["ai_template"] == "Regulated":
        out["integrations"] = sorted({*out["integrations"], "ai_local"})
    ind_label, sens_label = ind["label"], dict(SENSITIVITY_LABELS)[sensitivity if sensitivity in SENSITIVITY else "internal"]
    reg_labels = [COMPLIANCE[c]["label"] for c in regimes]
    out["industry"], out["sensitivity"], out["compliance"] = industry, sensitivity, regimes
    out["id"] = f"{industry}.{sensitivity}.{'+'.join(regimes) or 'none'}"
    out["name"] = f"{ind_label}, {sens_label.lower()} data" + (", " + ", ".join(reg_labels) if reg_labels else "")
    out["text"] = sens["text"] + (" Rules covered: " + ", ".join(reg_labels) + "." if reg_labels else "")
    out["notes"] = [*dict.fromkeys(out.get("notes", []))]
    out["disclaimer"] = DISCLAIMER
    return out


SENSITIVITY_LABELS = (("public", "Public"), ("internal", "Internal"), ("confidential", "Confidential"), ("regulated", "Regulated"))


def suggestions(b: dict[str, Any]) -> dict[str, Any]:
    ds = b.get("sample_dataset") or "operations"
    return {"roles": b.get("roles", []), "groups": b.get("groups", []), "glossary": b.get("glossary", []), "domains": b.get("domains", []), "pii_categories": b.get("pii_categories", []),
            "dq_rules": b.get("dq_rules", []), "sample_dataset": {"id": ds, "title": SAMPLE_TITLES.get(ds, ds)},
            "integrations": [{"id": i, "why": INTEGRATIONS[i]} for i in b.get("integrations", []) if i in INTEGRATIONS]}

for _regime in COMPLIANCE.values():
    _regime.setdefault("table_access_mode", "grants")  # every regime needs access by explicit grants, whatever the data's sensitivity level says
    _regime.setdefault("workspace_items_visibility", "private")  # and keeps notebooks, queries and dashboards private to their makers until shared
