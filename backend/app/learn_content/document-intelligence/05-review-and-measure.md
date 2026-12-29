---
title: Review, measure and ship
section: In the app
summary: Work the review queue, let corrections improve the system, measure quality against known answers, gate a change in CI and promote it to production.
minutes: 15
quiz:
  - question: "Two reviewers open the same item. One saves a correction, then the other tries to save. What happens to the second save?"
    choices:
      - "It silently overwrites the first"
      - "It is refused with a version conflict, and nothing is overwritten"
      - "Both are merged"
      - "The item is deleted"
    answer: [1]
    explanation: "Every update carries the item's version number. A stale version answers 409 version_conflict, so reload and retry."
  - question: "What does a reviewer's correction feed? Select all that apply."
    choices:
      - "Training examples for the taxonomy"
      - "Confidence calibration for the fields"
      - "The reviewed evaluation set"
      - "The billing system"
    answer: [0, 1, 2]
    explanation: "Corrected labels become training examples, accepted and corrected fields become calibration feedback, and corrected values join the reviewed evaluation set."
  - question: "In CI you run eval with --fail-under 0.9 and the field F1 is 0.86. What is the exit code?"
    choices:
      - "0"
      - "1"
      - "2"
      - "4"
    answer: [3]
    explanation: "Exit code 4 means the evaluation ran fine but missed its quality gate. Exit 1 is for errors, such as a run that failed."
  - question: "You promote a schema from dev to prod, but prod has a version that dev lacks. What does the promotion do for that schema?"
    choices:
      - "Overwrites prod's history"
      - "Deletes the extra version"
      - "Refuses that schema with a message, because a version is never rewritten"
      - "Creates a duplicate schema"
    answer: [2]
    explanation: "Prod's history must be a prefix of dev's. The missing versions are appended; a version that exists only in prod makes the item fail with a clear message instead of being overwritten."
---
A workflow is only as good as its worst day. This lesson closes the loop: people fix what is wrong, the fixes make the system better, and you can prove that a change is an improvement before it reaches production.

## The review queue

Anything the policy flags becomes an item in a queue: the document, what the run proposed with confidences, why it was flagged, a priority, a due time when the queue has an SLA.

1. Open **Review** and choose the next item. The document is shown with each value outlined on the page.
2. Click a value to see its quote and confidence. Change it if it is wrong.
3. Choose **Accept** (the proposal was right) or **Correct** (you changed something). **Reject** drops the document; **Escalate** moves it to another queue or person.

From a terminal:

```bash
lakehouse docintel review next Invoices --claim
lakehouse docintel review correct rev_0123456789ab --set total=1344.70
lakehouse docintel review accept rev_0123456789ab
```

Every action is kept in the item's history. If a colleague changed the item while you worked, the save is refused with a version conflict and nothing is overwritten.

## Corrections make the system better

* A corrected **label** becomes a training example for the taxonomy. Once there are enough, you can train a model on this machine; it is validated, versioned, and used only when it is not worse than the current one.
* Each accepted or corrected **field** becomes calibration feedback: after about thirty reviewed values for a field, its confidence number is adjusted to match how often it is right.
* Corrected values join the project's `reviewed` **evaluation set**, so the measure of quality is made of the cases people actually had to fix.

## Measure it

An **evaluation set** is a list of documents with the answers you expect. A run processes each document without any cache and reports, per field, accuracy and F1; for labels, accuracy and a confusion matrix; how well confidence predicts correctness; how often citations are really in the document; and latency.

```bash
lakehouse docintel eval run golden --project Invoices
lakehouse docintel eval run golden --project Invoices --schema invoice@1.3.0 --fail-under 0.92
```

The set stays the same and only what you evaluate changes, so the same documents compare a rules-only schema with a model, two models, or two versions of the schema.

## Gate a change in CI

`eval run` returns an exit code you can use directly:

| Exit code | Meaning |
| --- | --- |
| 0 | Every threshold was met |
| 4 | A threshold was missed; the failing checks are printed |
| 1 | The run itself failed |

Put it after `schemas push --dry-run` in your pipeline, and a schema change that lowers quality cannot be merged.

## Ship it

Schemas, taxonomies, policies and project settings are promoted between environments like queries and jobs, with a diff in the preview and a rollback copy.

```bash
lakehouse promote --from dev --to prod --kinds docintel_schemas,docintel_taxonomies,docintel_policies --preview
lakehouse promote --from dev --to prod --kinds docintel_schemas,docintel_taxonomies,docintel_policies --confirm prod --note "invoice schema 1.3.0"
```

Version numbers travel with the content, queues and jobs are matched by name, and documents and results are never copied. Backups and clones of an environment include everything Document Intelligence keeps.

## What you have built

A pipeline where each result has a confidence and a citation, doubtful cases reach a person, corrections improve the next run, a number says whether a change helped, and the same configuration lives in git and moves between environments.
