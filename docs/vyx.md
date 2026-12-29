# Vyx

**Vyx** is the built-in AI assistant for data. It answers questions in plain language by writing SQL, running it for you under your permissions and showing the result with a chart when one fits. It also writes, explains, optimizes, comments and fixes SQL inside the SQL editor and notebooks.

## Needs configuration: a model

Vyx talks to a language model through the **AI Gateway** (a LiteLLM proxy managed by the workspace). Until a model is configured, Vyx pages show *No model is configured yet* with the steps and a link to the AI Gateway. Add a provider and at least one model endpoint under **AI Gateway** (navigation, AI/ML group), then Vyx works. The Playground (navigation, AI/ML group) is a plain chat with the same models, useful to try an endpoint first.

Which model Vyx uses, and who may query it, is controlled by the gateway's endpoint settings. See the AI Gateway page for providers, routing, keys and usage.

## Spaces

A **space** is a Vyx assistant for one topic: a set of tables plus the knowledge needed to answer well. Open **Vyx** in the navigation to see the spaces you can use. Spaces can be certified, filtered and cloned.

Open a space to ask questions. The page has three sections:

| Section | What it is |
| --- | --- |
| Chat | Ask in plain language. Each answer shows the SQL that ran, the result, a suggested chart and follow-up questions. Rate answers with thumbs up or down and add a comment. |
| Monitor | Questions asked in the space, with the asker, rating, comment and status. Filter by date range, conversation type, rating, request, user and status. Totals are shown with a comparison to the period before. |
| Benchmark | A set of questions, each with an optional ground truth SQL statement and an evaluation note. Run them to get an evaluation: Vyx's answer is compared with the result of the ground truth SQL and each question gets a verdict (correct, incorrect, needs review or error). Needs edit access to the space. |

### Configure a space

Editors configure a space with four tabs:

* **About**: name, description, domain, sample questions and certification (none, certified or deprecated).
* **Sources**: connect tables from any engine with *Connect data*. Only the tables you add are shown to the model.
* **Instructions**: free text guidance, **SQL expressions** (named measures, filters and dimensions with synonyms), and **join instructions** that say how tables relate.
* **Examples**: example questions with their SQL. An example can have `:name` parameters with a type, a default and a description. When a question matches an example closely, Vyx answers with the example's SQL directly, ahead of anything the model would write. Answers you rate with a thumbs up are used as further examples, and thumbs-down answers with a comment are used as things to avoid.

The **Share** button sets who can use or edit the space (users, groups and service principals). The menu on the space also has Clone, Assign certification, Delete and Send feedback.

## How an answer is produced

For each question Vyx builds a compact context from the space's tables, instructions and examples, asks the model for SQL, validates the SQL, runs it **read-only** and, if it fails, retries once with the error. It then suggests a chart and follow-up questions.

**Fast and Deep.** The composer has a Fast and a Deep switch, chosen per question. Deep is the full pipeline above, with knowledge graph hints, a written summary and follow-up questions. Fast makes one model call that writes the SQL, runs it once and returns the result: no graph hints, no summary, no follow-up questions and no retry, so it answers sooner and costs fewer tokens. The step list shows "Fast mode" when it was used. Fast mode asks the model route called *Vyx fast mode* on the Model routing page. Without a route there it uses the Vyx route, so nothing needs configuring. A space that pins its own model keeps that model in both modes. Agents have the same idea as a **Speed** setting: Fast caps an agent at 4 model requests per run and uses the Vyx fast mode route when the workspace has one, otherwise the Agents route.

**Groups.** A space can tell the model which groups the person asking belongs to (nested groups included), so its instructions can say "for the finance group, use net revenue". The names go in a short block before the space instructions. This is a space setting, **Tell the model which groups the person asking belongs to**, and it is **off by default**: group names go to the model provider along with the question, and the model otherwise sees nothing that says who is asking. Turning it on needs Can Manage on the space. Agents have the same switch (**Share groups**), also off by default. The AI governance scan reads this block like the rest of the prompt.

Safety properties you can rely on:

* The SQL runs through the governed engine as **you**, so row filters and column masks apply. The rows that are sampled to give the model context are masked the same way, and the schema context is cached per person.
* The validator rejects statements that are not read-only and tables written as a file path, URL or glob.
* Every answer records one MLflow trace and one audit entry. Traces of other people are not visible to you unless you hold the `audit.read` permission, administer the experiment, or are an administrator, and even then their prompts and answers are sealed: you see the trace metadata only, unless a legal access grant is active.
* Your chats and Playground conversations are private to you. Deleting all chats deletes only yours.

The model still sees the question, table and column names and masked sample rows (and the group names of the person asking when the space shares them). Choose providers accordingly.

## Vyx in the editors

* **SQL editor.** Press Cmd+I (Ctrl+I) or **Generate** to describe a query. The proposal appears as an inline diff to accept (Enter) or cancel (Esc). The menu next to Generate explains, optimizes, comments or fixes the query, and opens the Vyx chat panel on the right. The chat panel has `@` to mention tables and `/` for commands. Up and Down walk through earlier messages.
* **Notebooks.** Press Cmd+I in a cell to generate with Vyx. The cell's right-click menu has explain, fix, optimize and comment actions.
* **Catalog.** A table page can start a Vyx space from the table.

## Vyx and documents

Document Intelligence writes every result to a table, one per project (default `<catalog>.docintel.<project>`, with a `_latest` view that keeps the newest row per document). Add it to a space under **Sources** like any other table and people can ask about their documents in plain language: which vendors had invoices over 5,000 in March, how many documents wait for review, which field is missing most often. The same row filters and column masks apply as for every other table. Vyx mostly reads results that already exist. On DuckDB it can also call the document SQL functions (`ai_extract`, `ai_classify`, and the others in [SQL functions for documents](/help/docintel-sql)) on a document id or a volume path when a question is about the content of one document; they run as you and spend model tokens, and a file path is never read as a table. To process documents in bulk, use the Document Intelligence page, the SQL functions or an agent (see the [Document Intelligence guide](/help/docintel-guide#vyx-and-agents)).

## Governance policies and privacy of your history

An administrator can assign an AI governance template to the workspace or to a space ([AI governance and data protection](/help/ai-governance)). What changes for you:

* **Policy messages.** If a policy stops a question, Vyx shows a plain message that names the policy and says what to do, for example that the policy allows local models only, that the prompt contains sensitive data, or that Vyx does not run statements that change data. Rephrase, remove the data, choose another model, or ask an administrator.
* **Confirmations for writes.** A statement that changes data (INSERT, UPDATE, DELETE, MERGE, DDL) is not run by Vyx. It appears in the chat as a card with the SQL, and nothing happens until you press **Confirm and run**. Under the Confidential and Regulated templates writes are blocked and you run them yourself in the SQL editor. A space that does not allow writes keeps refusing them whatever the policy says.
* **Sensitive columns.** Columns tagged `pii.*` or masked for you are left out of what the model sees, and the answer shows a data policy step saying so. Large results sent as context may be cut to a row and cell limit.
* **Redaction.** Under a redacting policy, personal data in your question is replaced with placeholders such as `<PERSON_1>` before it goes to the model, and put back in the answer you read.
* **Downloads.** Some policies switch off the download of a conversation. The export then answers that the policy does not allow it.
* **Your history is encrypted.** Chats, space conversations and your AI query history are sealed for you. Administrators and auditors see that a question was asked, by whom and when, but not its text. The Monitor tab shows the same metadata for other people's questions. Only a recorded, time-limited legal access grant can open someone's history, and you are told when that happens.
* **Exact word search.** Searching your history finds whole words only (`invoice` finds `invoice`, not `invoic`). This is the price of searching text that is stored encrypted.
* **Few-shot examples.** Answers you rate with a thumbs up are reused as examples only from your own ratings, because other people's answers are sealed.
* **Your earlier answers.** When a question looks like one you asked before in the same space, up to two of your own earlier successful answers (the question and its SQL, never the rows) go to the model as examples under "Your earlier answers", and the step list says so. The SQL is run again, so your current grants, row filters and masks apply to the new result. Answers of other people are never used, and answers that failed are never used.

## Permissions and privacy summary

* Using a space needs access to it (a share entry), and the model endpoint must allow you to query it.
* Edit access to a space is needed to configure it and to use benchmarks.
* Vyx does not bypass data policies. Anything it shows you, you could have queried yourself.
