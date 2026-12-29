# Dashboard PDF snapshots

A published dashboard can be saved as a PDF, by hand (**Download PDF** in the dashboard's More actions menu) or by email on a schedule (the **Attach a PDF snapshot to emails** option of a schedule). Both are made by the server from the same code, so the file you download is the file your subscribers get. Databricks does the same: email subscribers receive a PDF snapshot, and a published dashboard has **Download as PDF**.

## What is in the file

* **Landscape pages, one section per dashboard page.** Every sheet carries the dashboard name, the time it was published, the time of the snapshot (UTC) and "Page n of m". A dashboard page that is taller than one sheet continues on the next sheet at a widget boundary; the sheet header then says "(continued)". The six column grid is kept: a widget keeps its column span and its row height.
* **The filters.** Each filter keeps the selection you had on screen when you pressed Download PDF, and its saved default when you named none (a schedule uses its saved selections when **Use current filter selections** is on, otherwise the defaults). Global filters are listed under the header; filter widgets print their current value.
* **Text and counters.** Text widgets print as plain text (headings, bullets and paragraphs; links keep their words). Counters print their value and, when set, the change against the comparison field. Image widgets are not fetched (the server makes no network request for a PDF), so they print their alt text.
* **Tables and pivots.** A table prints as many rows as fit in its box, then says "Showing first N of M rows". A pivot prints its rows, column groups and totals. Columns beyond the width of the box are cut with a note.
* **Charts drawn as charts.** Bar (grouped, stacked, percent, horizontal), line, area, combo (with a second axis when the scales are ten times apart), scatter (with color and size), pie, heatmap, histogram, funnel and box plot. They use the same aggregation as the page (the same grouping, date bins, sort and number formats), the dashboard theme's colors on a light page, and small multiples when a chart has a facet field (up to 16).
* **Other chart types as a table.** Treemap, sankey, cohort, sunburst, word cloud, map and any chart type that has no drawing yet print as a titled table of the rows the chart stands for (the encoded fields, grouped and totalled the way the chart groups them), under the line "<Type> chart, shown as a table in PDF snapshots". This is how those types are shown on purpose, not a placeholder: the numbers are all there.
* **Errors and partial data.** A dataset that fails prints its error text in each widget that uses it; the rest of the dashboard still renders. A dataset cut at 10,000 rows (the dashboard row cap) is marked **Partial data** on every widget that uses it.

## Who can download, and whose data it shows

`GET /api/dashboards/{id}/pdf` needs CAN_VIEW on the dashboard, like opening it, and answers for the published version only: an unpublished or trashed dashboard is a 404. The datasets run through the same governed execution as the dataset run endpoint. A dashboard published with **shared data permissions** shows the publisher's data to every viewer; one published with **individual data permissions** runs as the person who asks, so a viewer who may not read a table sees the denial in that widget instead of its rows. A scheduled snapshot runs as the schedule's run-as person, exactly as the schedule's refresh does, and draws the rows of that refresh instead of running the datasets a second time.

Query values: `page` (repeat it to pick dashboard pages by id, printed in that order; none means every page) and `filters` (a JSON object of selections keyed by filter widget id, at most 8,000 characters). Unknown pages and malformed filters are a 400.

## Limits

* At most 60 PDF pages; a dashboard that needs more stops there and says so in the footer of the last sheet.
* A snapshot is made on its own thread within 120 seconds, datasets included. Over that it is stopped (504 for a download; a scheduled run records the failure). Two snapshots are made at once; further requests are answered 503 with `Retry-After` (a schedule waits for a free place instead).
* A subscription email carries at most 9 MB of attachments, as in Databricks. A larger PDF is not attached and the message says so, with the size.

## Scheduled emails

A schedule has **Attach a PDF snapshot to emails** (on by default, as every Databricks email subscription carries one) and **Pages in the PDF** (pick pages in the order you want them; none means every page). The API fields are `attach_pdf` and `pdf_pages` on `POST` and `PATCH /api/dashboards/{id}/schedules`. The email keeps the dashboard link and the row count of every dataset and adds the PDF, named `dashboard-name-YYYY-MM-DD.pdf`. Only email subscribers get the file (Slack, Teams and webhook destinations get the link message: a webhook has no place for a file, and PNG snapshots are not produced).

If the PDF cannot be made, the email still goes out with the link and a line saying why there is no attachment, and the run is recorded as failed with that reason ("Subscribers were notified without the PDF snapshot: ..."). The run log lists the page count, the size and any partial data notes.

## Not in the file

Optional CSV, TSV and Excel data attachments, a PNG image of the dashboard in the email, and the PDF in a Slack or Teams thread are not produced. The workspace has one mail server (a `mailto://` destination), and the PDF goes through it.
