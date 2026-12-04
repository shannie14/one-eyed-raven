# One-Eyed Raven

Polls **public** news feeds and sends an email when a **large-scale incident**
(multi-alarm or multi-building fire, gunman or active shooter, explosion,
collapse, hazmat or evacuation, mass casualty, tornado) is reported in one of your regions
by **at least two different trusted outlets**.

Regions: Port Austin MI, Lake Orion MI, Auburn Hills MI, Brooklyn NY, Queens NY, Manhattan NY.

## How it works

1. **Fetch** (all public, no API keys):
   - Google News RSS search, one query per region. It aggregates hundreds of outlets and reports each article's original publisher.
   - Direct RSS from NYC and Detroit outlets (Gothamist, NBC NY, ABC7, PIX11, NY Post, amNY, Brooklyn Paper, QNS, FOX 2, WDIV, WXYZ, MLive).
   - National Weather Service active alerts for each region's coordinates. Besides weather, NWS relays civil-authority messages such as Shelter In Place, Evacuation Immediate and Law Enforcement Warning.
2. **Classify** each headline: does it name a region (or a neighbourhood alias), does it match a *large-scale* incident pattern, and is it not noise (court coverage, anniversaries, drills, sports teams such as "Brooklyn Nets", and so on)?
3. **Cluster** matching reports in the same region within 6 hours when their incident types overlap or their headlines are similar.
4. **Corroborate**: count distinct trusted domains in the cluster. At 2 or more, send **one** email. If 3 or more additional sources pick it up later, send a follow-up.
5. **Remember** everything in SQLite (`incident_watch.db`), so you never get the same alert twice.

Routine incidents ("one person shot", "2-alarm fire") are deliberately **not** matched.

## Setup

```bash
cd ~/Downloads/one-eyed-raven
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'

cp .env.example .env        # EMAIL_HOST / EMAIL_PORT / EMAIL_USER / EMAIL_PASS / EMAIL_TO
$EDITOR config.yaml         # optional: regions, sources, thresholds
```

Gmail: turn on 2-Step Verification, then create an App Password at
https://myaccount.google.com/apppasswords and use it as `EMAIL_PASS` in `.env`.

## Commands

```bash
.venv/bin/one-eyed-raven test-email              # verify SMTP works
.venv/bin/one-eyed-raven check-feeds             # every source reachable?
.venv/bin/one-eyed-raven run --dry-run -v        # one pass, print alerts, save nothing
.venv/bin/one-eyed-raven run                     # one pass for real
.venv/bin/one-eyed-raven watch --interval 300    # poll forever in a terminal
.venv/bin/one-eyed-raven recent --hours 24       # incident candidates and their source counts
.venv/bin/one-eyed-raven test-match "5-alarm fire in Bushwick"   # debug the classifier
.venv/bin/pytest                                 # tests
```

## Run automatically (macOS launchd, every 5 minutes)

```bash
cp launchd/com.incidentwatch.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.incidentwatch.plist
tail -f logs/incident-watch.log
# stop:  launchctl unload ~/Library/LaunchAgents/com.incidentwatch.plist
```

> **macOS privacy note:** background jobs can't read `~/Downloads` without
> Full Disk Access. If the log shows `Operation not permitted`, either move the
> project (for example to `~/incident-watch`, then recreate the venv and update the
> paths in the plist) or grant Full Disk Access to `.venv/bin/python`.

Cron alternative: `*/5 * * * * cd /path/to/incident-watch && .venv/bin/one-eyed-raven run >> logs/incident-watch.log 2>&1`

## Run on Vercel with Neon

The Vercel function checks once at **6:00 AM, 9:00 AM, 2:00 PM, 4:30 PM,
7:00 PM, and 11:30 PM fixed EST (UTC−5)**. Vercel cron schedules use UTC;
these times do not shift for daylight saving time. The schedule is in
`vercel.json` and requires a Vercel plan that supports multiple daily runs
(Pro supports minute-level scheduling).

1. Create a Neon Postgres database and copy its connection string.
2. Import this project into Vercel with `one-eyed-raven` as the project root.
3. Add these environment variables to the Vercel Production environment:
   - `DATABASE_URL`: the Neon Postgres connection string
   - `CRON_SECRET`: a random secret of at least 16 characters
   - `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USER`, `EMAIL_PASS`, `EMAIL_TO`
4. Deploy the project. Vercel invokes the protected `/api/cron` endpoint on
   the configured schedule; the endpoint creates its tables in Neon on first
   run and keeps incident history there.

The Vercel cron endpoint and Neon database are separate from the local CLI:
without `DATABASE_URL`, local commands continue using SQLite.

## Tuning (all in `config.yaml`)

| Want | Change |
|---|---|
| Fewer false alarms | raise `alerting.min_distinct_sources` to 3 |
| Faster or more sensitive alerts | set it to 1 (any single trusted outlet triggers an email) |
| Add a nearby town (e.g. Oxford, MI) | add a region with `aliases`, `search_terms`, `lat`/`lon` |
| Stop a recurring false positive | add a phrase to the region's `exclude`, or a regex to `exclusions` |
| Count another outlet | add `{name, domain}` to `trusted_sources` |
| Add an outlet's RSS directly | add `{name, url}` to `feeds` |

## Limitations

- It is keyword-based, so it can still mis-classify a headline. Corroboration by two outlets is the main safeguard. Run `recent` to see what is accumulating.
- News sites lag real events by minutes to tens of minutes. This is not an emergency alerting system. For official alerts, also enable Wireless Emergency Alerts, Notify NYC and your county's alert sign-up.
- Google News RSS is public but unofficial, so its format could change. `check-feeds` will show you if it does.
