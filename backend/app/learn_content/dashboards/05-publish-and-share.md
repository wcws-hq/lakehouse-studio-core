---
title: Publish and share
section: Share
summary: Publish a dashboard, keep editing the draft safely and manage favorites, copies and deletion.
minutes: 8
quiz:
  - question: "What does Publish do?"
    choices:
      - "Runs the datasets on a schedule"
      - "Deletes the draft"
      - "Saves a snapshot of the draft that the published view shows"
      - "Emails the dashboard"
    answer: [2]
    explanation: "Publishing copies the current draft into an immutable snapshot. The published view renders the datasets of that snapshot."
  - question: "After publishing you edit a widget. What does the header show?"
    choices:
      - "Nothing, the change is live"
      - "An error"
      - "The dashboard becomes a draft again and loses its snapshot"
      - "Unpublished changes, and the button changes to Publish changes"
    answer: [3]
    explanation: "The editor compares the draft with the published snapshot. When they differ it shows Unpublished changes and enables Publish changes."
  - question: "Which actions are available from the dashboards list menu? Select all that apply."
    choices:
      - "Duplicate"
      - "View published"
      - "Add to favorites"
      - "Delete"
    answer: [0, 1, 2, 3]
    explanation: "The row menu offers Edit draft, View published (when published), favorites, Duplicate and Delete."
---
## Publish

When the dashboard looks right:

1. Click **Publish** in the header. Any pending edits are saved first.
2. The state badge changes from **Draft** to **Published**.
3. Click **View published** to open the published view at its own address. It renders the saved snapshot, shows the publish time and has an **Edit draft** button to go back.

Anyone who opens the published view sees the same layout and queries, and the data is read fresh from the warehouse each time. Use **Refresh** in the header to reload the data on screen.

Publishing a dashboard unlocks the **Dashboard Publisher** achievement.

## Keep editing safely

The draft and the published snapshot are separate. After you edit a published dashboard the header shows **Unpublished changes** and the button becomes **Publish changes**. Viewers keep seeing the old snapshot until you click it. That lets you rework a dashboard without breaking the version people rely on.

To take a dashboard down, open the **...** menu in the header and choose **Unpublish**. The draft stays.

## A final check before publishing

The datasets of the published version run exactly as saved. Run each one once on the Data tab to confirm it succeeds. This one is a good smoke test, it should return one row:

```sql run
select count(*) as completed_orders, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
```

## Organise your dashboards

From the **Dashboards** page you can:

- **Add to favorites** and then use the **Favorited** chip to find them again.
- **Duplicate** a dashboard to start a variation. The copy starts as a draft.
- **Delete** a dashboard you no longer need. This cannot be undone.
- Filter by **Published** to see what others can view.

The star in the dashboard header toggles the favorite too.

## You finished the dashboards course

You built datasets, visualizations, a filter and a text note and published the result. Continue with **Run your first job** to refresh the data behind your dashboard on a schedule.
