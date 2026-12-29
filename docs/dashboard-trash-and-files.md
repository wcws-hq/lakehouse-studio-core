# Dashboard Trash and files

Deleting a dashboard moves it to the workspace **Trash**, as in Databricks, and a dashboard can be exported to and imported from a Databricks `.lvdash.json` file.

## The Trash

**Move to trash** is in a dashboard's row menu on the Dashboards page, in the editor under **File actions**, and in the workspace browser. It needs the **CAN MANAGE** level on the dashboard (the owner and administrators hold it). People with less do not see the action, and the server refuses it with 403.

While a dashboard is in the Trash:

* It is gone from the dashboard list, search, favorites, Home and Recents, and from Discover.
* Nobody can open, edit, publish, refresh, clone, export or subscribe to it. People who could see it get a 404 that says **Dashboard is in the Trash**. Someone who never had access still gets 403.
* Its **refresh schedules are paused**, not deleted. Moving it to the Trash a second time answers 404 and changes nothing.
* The embed page and the published page answer the same 404.

**Restore**, **Delete permanently** and **Empty Trash** are in the workspace **Trash** (Dashboards page, **Trash** button, or Workspace, Trash). They need CAN MANAGE as well, and the Trash only offers them on rows where you hold it. Empty Trash deletes what you can manage and leaves the rest.

**Restore** puts the dashboard back in the folder it came from (in the owner's home when that folder is gone or in the Trash itself) with its sharing, favorites, viewer list and published version. The schedules that were running when it went to the Trash run again, with their next run counted from the restore. A schedule you had paused yourself stays paused. Restoring a dashboard that is not in the Trash answers 404.

**Delete permanently**, **Empty Trash** and the automatic **30 day sweep** (the same one that empties the Trash of notebooks, queries and alerts) remove the dashboard for good, together with its schedules, viewer list and access list.

## Export

**File actions, Export** saves the draft as `<name>.lvdash.json`, in the shape Databricks reads: `datasets` (name, display name, `queryLines`, parameters), `pages` (a canvas page per page, plus a global filters page for the filters on every page) with a `layout` of widgets and positions on the 6 column grid, each visualization with its `queries` and `spec`, and the chart colors of a custom theme.

Some things have no place in a Databricks file. They are left out, and the export tells you which in a message under the **Dashboard exported** notice: a histogram (here you set a number of bins, Databricks sets a bin width), a treemap, sunburst, word cloud, cohort or map (no Databricks widget of that kind is written), series colors, axis titles and ranges, a dataset's default catalog and schema, and the built in theme names. Export needs CAN EDIT.

A draft still in the oldest format (never opened since the pages were added) cannot be exported. Open it once in the editor, then export it.

## Import and Replace

**Import dashboard from file** (the caret next to **Create dashboard**) accepts:

* a Databricks `.lvdash.json`, including older files with a `query` string instead of `queryLines` and pages without a `pageType`;
* the Lakeview API object (the one with `serialized_dashboard` and `display_name`);
* an export from this application made before it wrote Databricks files.

The dialog reads the file first and lists what it found. **Not imported** are the things this application has no equivalent for; **Imported with changes** are things that came across in another form. Nothing is dropped without being named. Choose **Import dashboard** to create it as a draft in your home folder, in your name. You can also give a **default catalog and schema** for the datasets, because a Databricks file does not carry them.

**File actions, Replace** reads a file the same way and, on **Overwrite**, replaces the draft you are editing. Sharing, schedules and the published version stay as they are.

### What is mapped

Datasets, their SQL and parameters (single and multiple value; range parameters are not supported). Pages, text boxes, and filters of every kind: single and multiple select, date, date range, text entry and range slider, bound to fields or parameters. Visualizations: counter, table, bar (also horizontal, grouped and stacked), line, area, pie, scatter, heatmap, combo, funnel, box, sankey, histogram and pivot, with their title, description, labels and the aggregates (`SUM`, `AVG`, `MIN`, `MAX`, `MEDIAN`, `COUNT`, `COUNT DISTINCT`), date truncation and column titles they use. A page on Databricks' newer 12 column grid is scaled to 6 columns.

### What is named instead

Choropleth, point and path maps, waterfall, Gantt, forecast and custom (Vega) widgets; expressions such as `MEASURE(...)`; dataset measure columns; range parameters; relative dates such as `now-7d/d` (the default is left empty); the sparkline of a counter; annotations; color ramps and value mappings; conditional cell styles; the third stage of a sankey; the bin width of a histogram (10 bins are used); `COUNT(*)` (it counts the values of another column of the same chart); the fonts, backgrounds and selection color of a theme (the chart colors are kept).

### Limits

A file can be up to 5 MB. A dashboard keeps the Databricks limits: 15 pages, 100 datasets and 100 widgets per page. A file that is not JSON, is not a dashboard, is too large, is nested too deeply or goes over a limit is refused with a message and nothing is created.
