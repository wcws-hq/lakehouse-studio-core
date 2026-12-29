---
title: Decide what happens next
section: Extract and decide
summary: Write a policy of rules and actions, see which rule fired and why, and try it on facts before it touches a real document.
minutes: 10
quiz:
  - question: "A rule fires and has stop set to true. What happens?"
    choices:
      - "The document is deleted"
      - "Later rules are not evaluated"
      - "The rule runs twice"
      - "The policy is saved as a new version"
    answer: [1]
    explanation: "stop ends the evaluation at that rule. Without it, every matching rule contributes its actions."
  - question: "You want to see what a policy would do without sending anything to a queue. What do you use?"
    choices:
      - "A dry run: decide without executing, or process with dry-run"
      - "Delete the queue"
      - "Turn off the policy"
      - "Nothing, policies always run for real"
    answer: [0]
    explanation: "A dry run reports the planned actions and the rules that fired, and executes nothing. ai_decide in SQL is always a dry run."
  - question: "What are the actions a policy can plan? Select all that apply."
    choices:
      - "Approve automatically"
      - "Flag for review in a queue"
      - "Route to a team or a user"
      - "Rewrite the document"
    answer: [0, 1, 2]
    explanation: "Policies approve, flag for review, route, reject, start a job, call a webhook, append a row to a table, notify and tag. They never change the document."
---
Extraction gives you values and confidences. A **policy** decides what to do with them: approve, ask a person, send somewhere, start a job.

## Rules and actions

A policy is an ordered list of rules. Each has a `when` expression, the actions to plan when it is true, and optionally `stop`. `default` actions apply when no rule fired.

```yaml
kind: policy
name: invoice-routing
body:
  name: invoice-routing
  rules:
    - id: large-or-unsure
      when: has_label("invoice") and (to_number(field("total", 0)) > 1000 or confidence < 0.8)
      then:
        - {type: flag_review, params: {queue: manual-review, reason: Large or unsure invoice}}
      stop: true
    - id: approve-the-rest
      when: has_label("invoice")
      then:
        - {type: auto_approve}
  default:
    - {type: flag_review, params: {queue: manual-review, reason: Not an invoice}}
```

Expressions use a small safe language: comparisons, `and`, `or`, `not`, `in`, arithmetic and a fixed set of pure functions such as `field("total", 0)`, `has_label("invoice")`, `conf("total")`, `contains`, `matches` and `today`. No code is ever executed.

## Try a policy on facts

`ai_decide` applies a policy to facts you give it and always runs as a dry run, so you can repeat it freely. This policy flags any invoice over 1,000:

```sql run
select ai_decide(
  '{"label": "invoice", "fields": {"total": 1344.7}, "confidence": 0.93}',
  '{"name": "routing", "rules": [
      {"id": "large", "when": "field(\"total\", 0) > 1000", "then": [{"type": "flag_review", "params": {"reason": "Large invoice"}}], "stop": true},
      {"id": "rest", "when": "true", "then": [{"type": "auto_approve"}]}
  ]}'
) as decision
```

Look at the result: the `outcome`, the rules that `fired` with a plain sentence saying why (and the values the expression read), and the planned `actions`. Change the total to 450 and run it again: the other rule fires and the outcome becomes approved.

```sql run
select j->>'$.outcome' as outcome,
       j->>'$.fired[0].rule_id' as rule,
       j->>'$.explanation' as why
from (select ai_decide(
  '{"label": "invoice", "fields": {"total": 450}, "confidence": 0.93}',
  '{"name": "routing", "rules": [
      {"id": "large", "when": "field(\"total\", 0) > 1000", "then": [{"type": "flag_review", "params": {"reason": "Large invoice"}}], "stop": true},
      {"id": "rest", "when": "true", "then": [{"type": "auto_approve"}]}
  ]}') as j)
```

## Safe by design

* **Dry runs.** `process --dry-run`, `decide` and the policy simulator in the app plan actions without carrying any out and without creating review items.
* **Explanations.** Every decision lists which rules fired and why, so you can answer "why did this invoice go to review?" later.
* **Versions.** A policy is versioned like a schema; every decision records the version it used.
* **Audit.** Actions run as the person who ran the document and are written to the audit log, each with its own result.
* **A model may advise, never decide alone.** The optional model step is off by default, only runs when no rule fired or confidence is low, is limited to the action types you allow, and never starts jobs or writes tables.
