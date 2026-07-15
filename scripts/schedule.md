# Scheduling — 7am & 4pm IST, weekdays only

Two scheduled runs only: **7:00 IST pre-market** and **16:00 IST post-close**.
No intraday, no on-demand. NSE trades Mon–Fri, so restrict to weekdays (`1-5`).

Edit `crontab -e` and add the lines for your server's timezone. Replace
`/path/to/portfolio-doctor` with the absolute project path.

## If your machine/server clock is IST

```cron
# m h  dom mon dow  command
0 7  * * 1-5  cd /path/to/portfolio-doctor && .venv/bin/python -m src.runner morning >> run.log 2>&1
0 16 * * 1-5  cd /path/to/portfolio-doctor && .venv/bin/python -m src.runner evening >> run.log 2>&1
```

## If your server clock is UTC (e.g. most cloud VMs)

IST = UTC + 5:30, so 07:00 IST = 01:30 UTC and 16:00 IST = 10:30 UTC.

```cron
30 1  * * 1-5  cd /path/to/portfolio-doctor && .venv/bin/python -m src.runner morning >> run.log 2>&1
30 10 * * 1-5  cd /path/to/portfolio-doctor && .venv/bin/python -m src.runner evening >> run.log 2>&1
```

Notes
- cron has a minimal environment; secrets come from the project `.env`, which the
  app loads itself — you don't need to export them in cron.
- `>> run.log 2>&1` captures the one-line run summary and any source-degradation
  warnings for later inspection.
- To dry-run a scheduled invocation without sending: prefix with `DRY_RUN=1`.
