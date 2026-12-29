---
title: Schedule a job
section: Run and schedule
summary: Run a job automatically with a cron schedule, check the next run times and pause the schedule.
minutes: 10
quiz:
  - question: "What does the cron expression 30 8 * * 1-5 mean?"
    choices:
      - "At 08:30 from Monday to Friday"
      - "At 08:30 on the first five days of the month"
      - "At 30 seconds past 8 every day"
      - "Every 30 minutes on weekdays"
    answer: [0]
    explanation: "The fields are minute, hour, day of month, month and day of week. 30 and 8 give 08:30, and 1-5 is Monday to Friday."
  - question: "Which expression runs a job every 15 minutes?"
    choices:
      - "15 * * * *"
      - "*/15 * * * *"
      - "0 */15 * * *"
      - "* 15 * * *"
    answer: [1]
    explanation: "*/15 in the minute field means every 15 minutes. 15 * * * * means at minute 15 of every hour."
  - question: "You pause a schedule. What happens?"
    choices:
      - "The schedule keeps running"
      - "The job is deleted"
      - "No scheduled runs start until you resume, but you can still use Run now"
      - "All earlier runs are deleted"
    answer: [2]
    explanation: "A paused schedule is kept but does not launch runs. Manual runs are unaffected."
  - question: "The server was down when a run was due and it comes back 10 minutes later. What does the scheduler do?"
    choices:
      - "Deletes the job"
      - "Runs the job ten times"
      - "Starts the missed run immediately"
      - "Skips the stale run and waits for the next scheduled time"
    answer: [3]
    explanation: "A due run more than two minutes late is not started, so a restart never causes a burst of stale runs."
---
A scheduled job starts a run on its own at the times you choose.

## Add a schedule

1. Open the job and click the **Settings** tab.
2. Under **Schedule & trigger**, switch from **Manual** to **Scheduled**.
3. Pick a **Frequency**: Every minute, Hourly, Daily, Weekly, Monthly or Custom cron. The builder fills in the cron expression.
4. Choose the **Timezone**. The schedule fires in that timezone.
5. Check **Next 5 runs**. The list shows exactly when the next runs will start.
6. Click **Save changes**.

The jobs list now shows **Scheduled** with the cron expression in the Trigger column.

## Cron in one minute

A cron expression has five fields:

```
minute  hour  day-of-month  month  day-of-week
```

| Expression | Meaning |
| --- | --- |
| `* * * * *` | Every minute |
| `*/15 * * * *` | Every 15 minutes |
| `0 6 * * *` | Every day at 06:00 |
| `30 8 * * 1-5` | 08:30 on weekdays |
| `0 9 * * 1` | Mondays at 09:00 |
| `0 0 1 * *` | Midnight on the first day of each month |

Day of week counts Sunday as 0 (or 7) and Monday as 1. You can use lists (`1,3,5`), ranges (`1-5`) and steps (`*/10`), and names such as `mon` and `jan`.

The preview validates the expression as you type. If it is wrong, it shows the reason instead of a list of times.

## Pick a schedule for the sales job

Orders in the sample data arrive over several days, so a daily refresh at 06:00 is enough. Set Frequency to **Daily** and the time to 06:00, or enter `0 6 * * *`. The preview then lists the next five mornings.

A quick way to think about how often is enough: how much data arrives, and how fresh a dashboard needs to be.

```sql run
select cast(ordered_at as date) as day, count(*) as orders
from raw_orders
group by day
order by day
```

## Pause and resume

Tick **Pause schedule** to keep the schedule but stop launching runs. Untick it to resume. While paused you can still use **Run now**.

## How the scheduler behaves

- It checks every second and launches runs that are due.
- A due run that is more than two minutes late, for example after the server was stopped, is skipped. The next run is then scheduled normally.
- If a run is still active and the job's **Max concurrent runs** is reached, the new scheduled run is recorded as **Skipped**.
- Runs started by the scheduler are labelled **Scheduled** on the run list. Manual ones are labelled **Manual**.

Scheduling a job unlocks the **Job Scheduler** achievement.

## Try it

Set a job to run every minute, save, wait for the first scheduled run on the **Runs** tab, then switch back to Manual. Do not leave a minute schedule on a job that builds large tables.
