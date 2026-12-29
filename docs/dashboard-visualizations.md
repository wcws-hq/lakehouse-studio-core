# Dashboard visualizations

A dashboard widget draws one of these chart types: area, bar, box plot, **cohort**, combo, counter, funnel, heatmap, histogram, line, **map**, pie, pivot, sankey, scatter, **sunburst**, table, treemap and **word cloud**. Pick the type in the Visualization box of the settings panel; the panel then shows the fields that type needs. The same charts draw in the editor, in the published view and in the embedded view.

The four newer types are described below. Every one of them has a **View as table** button under the chart (the data the picture is drawn from, as a table, for people who cannot read the picture and for checking numbers), a summary for screen readers (type, how many items, the top value) and the usual chart menu with Download PNG and Download CSV.

## Cohort

Retention of groups over time.

| Field | Meaning |
| --- | --- |
| Cohort | The group, for example the month people signed up. A date field can be grouped by day, week, month, quarter or year. |
| Period | The stage after the start: 0, 1, 2 or a week or month label. Periods are ordered ascending. |
| Value | The number counted in that cohort and period, aggregated with Sum unless you pick another. |
| Cohort size (optional) | A field holding the size of the cohort (the largest value in the cohort's rows is used). Without it, the value of the cohort's first period is the size. |

Each cell shows the value as a percent of the cohort size, so the first period reads 100%. A cohort with no positive size is left out. The color scheme and the label switch work as in the heatmap.

## Sunburst

Rings of a hierarchy. Choose one to three **Levels** (center ring first) and a **Size** field. Each ring is split by its field and sized by the sum of the size field below it. Click a slice to zoom into it and click the center to go back. Groups whose total is zero or negative are left out. Labels are hidden on very small tiles; hover for the full path, value and share of the total.

## Word cloud

Choose a **Word** field and a **Frequency** field. Words are sized by frequency and laid out on a spiral from the center, without overlaps; the layout is the same every time for the same data and follows the tile when it is resized. At most 150 words are drawn, largest first. When some do not fit, the line under the chart says how many are shown ("Showing 37 of 62 words") and View as table lists all of them. Hover a word for its value.

## Map

Two kinds, chosen under **Map type**.

**Choropleth** shades regions by a value. Choose the regions (**World countries** or **US states**), a **Region** field and a **Value** field.

* Countries match by ISO 3166 two letter code (`DE`), three letter code (`DEU`), English name (`Germany`) or a common alias (`USA`, `UK`, `Ivory Coast`, `South Korea`, `Burma`). Case, accents and punctuation do not matter.
* US states match by name (`California`), USPS code (`CA`), `US-CA` or `Washington DC`.
* Rows that resolve to the same region are added together. A region with a null value is drawn as having no data.
* Rows that match no region are **never dropped silently**: a line under the chart says "3 rows could not be placed on the map" and names the first ones (the full list is in the tooltip of that line), and the table view marks them in an "On the map" column.

**Point map** draws one marker per row on the world map. Choose **Latitude** and **Longitude** fields, an optional **Label** (shown in the tooltip) and an optional **Size** field (marker area follows the value). Rows without a number in either field, or outside the range of -90 to 90 and -180 to 180, are listed in the same line under the chart. With thousands of points the markers shrink so the map stays readable.

### Offline, built-in geometry

Maps never contact a tile service or any other site. The outlines are Natural Earth data (110m scale, public domain, <https://www.naturalearthdata.com/about/terms-of-use/>) simplified to two decimals and shipped with the web app: `frontend/src/components/charts/geo/world.json` (176 countries, 134 KB) and `us-states.json` (50 states and the District of Columbia, 22 KB, with Alaska and Hawaii drawn as insets below the mainland). Each file is a separate chunk that loads only when a map is first shown; if the load fails the chart says "The map could not be loaded" with a Retry button. The source and license are recorded in `THIRD_PARTY_LICENSES.md` and `NOTICE`. Rebuild the files with `python frontend/scripts/build_geo.py` (standard library only, downloads the two source files from the nvkelso/natural-earth-vector mirror, or reads them from `--cache DIR`).

Antarctica is left out of the world map, and the 110m scale has no very small countries or islands; a key for one of those is reported as not placed.

## Insights

On a published dashboard, **Insights** in a chart's menu (or in the dashboard's More actions menu, for the whole page) asks the workspace's AI model to describe what stands out as cards: a trend, an outlier, a comparison or a note, each with the figures behind it. It is not offered in the editor or in an embedded dashboard, and it is disabled with a reason when no AI model is set up.

What happens: the server runs the page's datasets again as the dashboard's credentials with the filter selections you have now, applies the AI data rules of the workspace policy (columns tagged `pii.*` or masked for you are never sent, and a chart that shows one is left out), computes the trend, percent change and outliers itself, and gives the model those figures with a short sample of each chart so it only puts them into words. Selections you made by clicking a chart are not included. Cards the server cannot validate are dropped; if the answer cannot be read the panel says nothing stands out and you can run it again. Check the figures against the charts: the text is written by a model.

Needs CAN_VIEW on the dashboard (`POST /api/dashboards/{id}/insights`). Answers: 400 when no model is set up, 403 when the AI governance policy refuses, 502 when the model call fails. Every call is audited as `dashboard.insights`.

## Themes and sizes

The charts follow the app theme (Light, Dark, OLED) and the dashboard theme and palette. On a tile narrower than about 300 pixels the sunburst hides its labels and the map shortens its color bar.

## Saved format

A widget's `viz.chart` is one of `cohort`, `sunburst`, `wordcloud`, `map` (the server accepts exactly the types in `CHART_TYPES` of `backend/app/stores/dashboards.py`). Sunburst levels are `viz.levels`; maps use `viz.map_mode` (`choropleth` or `points`), `viz.map_geometry` (`world` or `us-states`), `viz.region`, `viz.lat` and `viz.lon`; cohort uses `x` (cohort), `color` (period), `y` (value) and `size`; the word cloud uses `x` and `y`. Dashboards saved before these types existed open unchanged.
