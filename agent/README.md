# Solar Agent

A local-LLM agent that plans generator use for the off-grid system in
Rosarito. It runs on the KAMRUI, reads the Pi5's Flask dashboard, adjusts the
dashboard's generator thresholds through its existing `/config` endpoint, and
talks to the owner over Telegram and Alexa.

**The LLM decides, a deterministic guard vetoes, and the Pi5 executes.** The
agent has exactly one lever: the four generator threshold voltages. It never
starts or stops a generator itself.

Two of those four numbers have absolute limits: a start is never written
below 52.0 V and a stop never above 57.0 V. They live in `guard.py` as
constants, are checked before every other rule on every write, and are not
reachable from `config.json`, a POLICY rule or the owner's own baseline.
`config.py` clamps its configured bounds to them at load, and
`pi5/agent_watchdog.sh` carries its own copy so a reset cannot land outside
them either.

## Claude, with the local model as the backup

Since 2026-12 the model is Claude (`claude-haiku-5-5`, Anthropic's Messages
API) for ticks and questions alike. llama-server is the backup: stopped while
Claude answers, started by the agent when Claude does not, stopped again when
Claude is back. Nothing else about the agent changes: the guard, the policy
arithmetic and the Python answers are where they were, and `llm.py` translates
between the OpenAI message shape the agent speaks and Anthropic's, so a
conversation one model started can be finished by the other.

It is switched on by a key. In `agent/config.json`:

```json
"claude": {"api_key": "sk-ant-..."}
```

With no key the agent uses the local model alone, exactly as before, and
leaves the unit alone.

**What counts as down.** Any failure on Claude's side: no internet, an
outage, a refused key, no credit. The agent then starts
`llama-server.service`, waits for its `/health` (up to
`llm_backup.start_wait_seconds`, 90), and answers from it. Claude is left
alone for `claude.retry_seconds` (300) and tried again on the first call
after that; the first call it answers stops the unit. The owner gets one
Telegram when the agent goes onto the backup, with Claude's own reason in it,
and one when it comes off. With the internet down that first message cannot
arrive, and the journal has it.

**The first answer on the backup is slow.** The unit has to load the model
and build its prompt cache, which is the 100 s or so described under "The
first question after a restart". A tick does not mind. A question asked in
that first minute or two may outlast the dashboard's 150 s.

**Starting a root unit from the agent's user.** The agent does not: it
asks. It writes `start` or `stop` to `agent/data/llama_backup.request`, the
one directory its own unit lets it write, and two small root units do the
rest: `llama-backup.path` watches for the file and `llama-backup.service`
takes it, reads it, and runs `systemctl start` or `stop` on
`llama-server.service`. Any other word in the file does nothing. The agent's
user is granted nothing, `NoNewPrivileges` stays on, and it does not depend on
the polkit version (the KAMRUI has 0.105, which cannot scope a rule to one
unit). By hand:

```bash
echo start > ~/mercalde-solar/agent/data/llama_backup.request
```

**Nothing starts the local model at boot any more.** `llama-server.service`
is disabled, and `llama-gpu-check.service` is wanted by `llama-server.service`
instead of by `multi-user.target`: it `Requires=` the server, so left on boot
it would start the model every boot. It now runs whenever the backup starts,
which is when the GPU check matters.

**Cost.** Each call logs `claude: 6912 in (5480 cached), 140 out`. The
tools and the system text are about 5,500 tokens and are marked for caching,
so the later rounds of one tick read them at a tenth of the price. At $0.10
per million tokens in and $0.50 out, 96 ticks a day come to a few dollars a
month at most.

`model_eval.py` still scores `llm_url` as the incumbent, which is now the
backup. `--exam --candidate` examines the candidate it is given and never
Claude.

## How a tick works

Every 15 minutes, day and night:

1. Python gathers the facts — live status, thresholds, the last 24 hours,
   the load forecast to sunrise, the weather, today's peak voltage. On the
   first gather of a run the live thresholds are settled against what this
   agent last wrote: the same values are its own and the stored baseline
   stands; different ones were moved while it was away and are the owner's.
   Stored intent is never re-asserted over the dashboard either way.
2. `policy.py` computes every POLICY rule whose condition is arithmetic and
   says, with the numbers, whether it fires. What the pack holds is watt-hours
   between two voltages, learned from overnight discharges, and never the
   Battery Monitor's state of charge. Whether a target is reachable is
   `loadmodel.py`'s answer, from each generator's learned gross delivery less
   the load the run window expects — never in volts per hour or in the shunt
   alone, both of which measure the generator minus the house. The curve is the charge-side one, learned from
   the minute samples inside real runs, because the Pi5 stops on the terminal
   voltage during a charge and not on the settled resting voltage. Where no
   run has ever reached the target the answer is an estimate and says so —
   both ends of the state-of-charge delta come off one curve, carried above
   its top on the slope fitted across its last volt, because reading the
   target off the settled curve while the starting point comes from the
   shunt during a charge is how "reachable in 0.0 h" got written three times
   on 2026-08-30 for a voltage the Kubota had never seen.
3. The model sees those facts and that evaluation, may call up to 4 tools, and
   finishes with a one-line recommendation. A rule that fires must be either
   set or overruled in writing; anything else is logged as a policy miss.
4. If it proposes a change, `guard.py` checks it against the hard rules.
   A refusal goes back to the model as the tool result, with the reason.
   Every write that is executed sends the owner a Telegram with the values
   the dashboard read back, the reason given, and the arithmetic the rule
   fired on — deficit, margin, target, band, net kW into the pack, expected
   run minutes, and which curve priced it. The same numbers as the POLICY
   line, so the message and the plan record cannot give two accounts of one
   decision.
5. The plan record is written to the `plans` table. Every line but the
   recommendation is computed in Python, including whether anything was
   applied — the model cannot claim a change it did not make.
6. Nothing is re-sent. Every write the agent makes goes through the guard and
   the audit log; `apply_thresholds` refuses to send anything the guard has
   not approved. The Pi5 watchdog reads liveness from `GET /plan`, so there is
   nothing for a heartbeat to prove.

The tick does not read the gateway's energy counters. Those are 72 Modbus
reads, each its own TCP connection, aimed at the gateway the Pi5 already
polls every 5 seconds, and on the tick they collided with that poll: all
eight of the "Incomplete response header: got 0" drops the Pi5 logged
between 2026-08-28 and 2026-09-01 landed 2.2-3.4 s after a tick, each one
costing the Pi5 a register and the owner a "Modbus Poll Errors" Telegram.
Seven of these reads came back empty over the same days, so it went both
ways. They now run hourly at :37, spaced 150 ms apart, and stand down
entirely if `/data` or the last two minutes of samples show the Pi5 losing
reads of its own — see `counters.py` and `Agent.record_counters`.

That is mitigation, not a fix. Two Modbus masters on one Conext gateway is
the actual problem, and spacing the second one only makes the collision
rarer. The clean fix is for the Pi5 to read the energy counters in its own
poll loop and publish them in `/data`, the way it already publishes every
other register: then there is one Modbus master, the agent reads counters
over HTTP like it reads everything else, and `counters.py` becomes a parser
instead of a second poller.

## Layout

| File | What it does |
|---|---|
| `agent.py` | the tick loop, plan record, digests, Telegram inbound, anomalies |
| `policy.py` | the numeric POLICY rules, computed rather than left to the model |
| `topup.py` | the per-generator top-up state machine POLICY 4 runs on |
| `fuel.py` | what a run cost in diesel, and whose watts they were |
| `health.py` | throughput, measured fade and the ageing projection |
| `monthly.py` | every calendar month, and the months that stand out |
| `guard.py` | the hard rules; every write passes through it |
| `tools.py` | the eight read tools and the single write, as OpenAI schemas |
| `eval_cases.py` | Q&A cases and their graders, for `model_eval.py --exam` |
| `system.yaml` | the system manifest: hardware, network, policy constants |
| `system.py` | reads the manifest; generates SYSTEM; checks the guard's limits |
| `prompts.py` | MISSION and POLICY by hand; SYSTEM generated from the manifest |
| `history.py` | SQLite store, the 60 s sampler, rollups, generator-run derivation |
| `loadmodel.py` | load profile, solar yield, charge rates, projections, learning gate |
| `counters.py` | Gateway energy registers over Modbus 503 |
| `scrape_gateway.py` | InsightLocal history backfill |
| `sun.py` | sunrise and sunset, computed from lat/lon; no network |
| `weather.py` | Open-Meteo cloud and irradiance, forecast and archive |
| `telegram.py` | send and long-poll |
| `ask_server.py` | `POST /ask` and `GET /plan` for Alexa |
| `llm.py`, `llm_probe.py` | Claude and llama-server clients, the failover between them, and a probe for the local one |
| `model_eval.py` | replay recorded ticks against a candidate model and score it |
| `replay_topup.py` | replay a night's samples through the state machine and the guard |
| `config.py` | config loading |
| `schneider_modbus.py` | copied from `pi5/` |

Documentation: `docs/gateway_api.md`, `docs/energy_registers.md`,
`docs/alexa.md`, `docs/kamrui_stability.md`.

## Install

On the KAMRUI:

```bash
git clone https://github.com/mmercalde/mercalde-solar.git
cd mercalde-solar && git checkout agent
./agent/install.sh
```

Then fill in `agent/config.json` (gitignored, mode 600):

- `claude.api_key` — the Anthropic API key; without it the local model
  answers alone
- `telegram.token` / `telegram.chat_id` — the same bot the dashboard uses;
  both appear in the dashboard's own `config.json` and in `GET /config`
- `gateway.password` — the InsightLocal Admin password, needed only for the
  history backfill

Backfill history, then try a tick that writes nothing:

```bash
agent/venv/bin/python agent/scrape_gateway.py --discover
agent/venv/bin/python agent/scrape_gateway.py --backfill
agent/venv/bin/python agent/agent.py --dry-run
```

Start it:

```bash
sudo systemctl enable --now solar-agent
journalctl -u solar-agent -f
```

## The manifest

`agent/system.yaml` is the one description of the site: inverters, generators,
battery, arrays, network, and the policy constants. Three things read it.

The SYSTEM section of the model's prompt is generated from it, so the prompt
cannot drift from the hardware. `config.json` keeps only what is secret or
per-install — the Telegram token, the gateway password, the model endpoint —
and every key the manifest also names is taken from the manifest, with a
warning if `config.json` still sets it. And `guard.py` keeps its hard floor
and ceiling as code constants, because a number that can be edited in a data
file is not a hard limit, but checks them against `battery.floor_v` and
`battery.ceiling_v` at import: a manifest that disagreed would be describing a
system that does not exist.

Where the repository disagreed with itself the manifest records the
disagreement rather than resolving it by guesswork. The array table in the
top-level README gives slave IDs that contradict the mapping in
`docs/energy_registers.md`, which was established by reading each slave with
both MPPT register tables and seeing which one gave a possible answer; the
manifest carries the verified mapping and marks the physical array behind each
controller as unverified.

## The learning phase

The guard refuses **every** write until two conditions hold (rule 6):

- `hourly` holds the current calendar month from at least one prior year —
  this is what `scrape_gateway.py --backfill` is for
- `samples` covers at least `learning_live_days` (7) consecutive days

The gateway's `years` endpoint lists 2025 and 2026, so a full backfill reaches
far enough back to satisfy the first condition. `--backfill` takes its hourly
energy from the gateway's own per-hour accounting and uses the minute export
for per-hour peak and minimum voltage and for the voltage-to-SOC curve; see
`docs/gateway_api.md`.

### The voltage-to-SOC curve

The 52 V projection needs to know what state of charge the start threshold
corresponds to. Live sampling passes through that voltage rarely, so on live
data alone the plan record says "no observed SOC at 52.0 V yet" for weeks.
The backfill learns it instead, from years of minute-resolution SOC:

```bash
agent/venv/bin/python agent/scrape_gateway.py --soc-only
```

`--backfill` fills the curve too; `--soc-only` refills just the curve without
re-reading energy already stored, which halves the requests to a gateway that
caps concurrent sessions. Check what it learned:

```bash
agent/venv/bin/python -c "import sys; sys.path.insert(0,'agent'); \
  import config, history, loadmodel, json; c = config.load(); \
  print(json.dumps(loadmodel.LoadModel(history.connect(), c).soc_curve_status(), indent=1))"
```

Everything else runs meanwhile: the agent samples, forecasts, plans, and says
what it would have done. The plan record ends `applied: no (learning phase)`.

Check where it stands:

```bash
agent/venv/bin/python -c "import sys; sys.path.insert(0,'agent'); \
  import config, history, loadmodel, json; c = config.load(); \
  print(json.dumps(loadmodel.LoadModel(history.connect(), c).learning_status(), indent=1))"
```

## What the pack holds

The deficit asks one question: how many watt-hours are in the pack above
52.0 V. It used to answer with the Battery Monitor's state of charge times a
capacity — and that capacity is itself derived from the same shunt's
amp-hours, so the measurement was its own only check. A shunt that had
drifted would have been believed twice.

`loadmodel.py` learns the answer from the record instead. For every hour the
pack was doing nothing but supplying the house — between sunset and sunrise,
no generator producing, no solar, voltage falling — the hour's watt-hours are
spread across the quarter-volt bins between its high and low reading, in
proportion to how much of each bin it crossed. Each night contributes a
watt-hours-per-volt to every bin it passes through; the curve is the median
across nights, bin by bin, walked through the same recency tiers as the
overnight profile: last 14 nights, last 60 days, this month in prior years,
all history. The first tier that can answer the range asked for wins.

Those watt-hours are the **pack's**, not the house's: `hourly` device
`battery`, column `wh_out`, which is `/SYS/BATT_INV/ENERGY_HOUR` from the
gateway on backfilled hours and the integral of negative battery power on
live ones. Inverter tare and conversion losses are inside it, which is
right — the pack pays them, and the question is how much has to leave the
battery to move it from one voltage to another. The same series answers what
the night needs: `_drain_wh` and `overnight_drawdown` both walk the pack's
profile, so the deficit nets one shunt-side figure against another instead of
setting what the pack holds against what the house will receive.

The plan record says which:

```
deficit 7,144 Wh to sunrise above 52.0 V
  (needs 17,511, holds 21,232 Wh above 52.0 V (learned Wh-vs-V, 25 nights))
```

### System overhead

The AC load counter is still read, for one purpose: the ratio between them.
Per night, over the same clean overnight discharge hours, the pack's
watt-hours out divided by the house's watt-hours in — everything between the
battery terminals and a socket, and the plan record shows it:

```
overnight Wh out of the pack: 16,640 — from last 14 nights (9 nights)
system overhead: 1.023x (pack out ÷ house in, 1.015-1.037 over 8 nights, last 14 nights)
```

Nothing computes with it. Both the curve and the drawdown are measured on the
pack's side already, so there is nothing left for a ratio to correct; it is
there so the owner can see what the house never receives, and so a change in
it — an inverter left in a different mode, a new standby load on the DC bus —
shows up as a number rather than as a slow drift in everything else.

A stretch of voltage no night crossed is a gap, not a guess: the curve says
`no night crossed 52.00-52.25 V` and the deficit reports that it cannot be
computed, rather than adding up the parts that are there. The same curve
answers the 52 V projection, so the two cannot disagree about the night.

### How long the pack has got

`health.py` answers that, behind the `battery_health` tool, and every field
says how it was arrived at. **throughput** is counted: 184,810 Ah out over
488 days, 103 equivalent full cycles, 77 a year, a mean daily depth of 21%,
resting at 54.62 V. **measured_fade** is the pack's own capacity as
watt-hours per volt across a fixed 53.5–57.0 V window, one figure a month.
**projection** is a parametric NMC model — cycle fade charged per equivalent
full cycle and scaled by depth, calendar fade moved by temperature on
Arrhenius and by how full the pack sits — whose coefficients are in
`system.yaml` under `battery.aging` with the reasoning beside each one, and
whose every choice comes back as a sentence in `assumptions`.

`measured_fade` reads the **day's charge**, not the night's discharge. A
night gives up a little of the curve at whatever the evening's load happens
to be, and a pack's voltage under load moves with current as much as with
charge: measured that way the months scattered 68% of their own mean. A sunny
day walks the pack from its pre-dawn low to its afternoon peak in one
monotone climb of three or four volts, driven by something that does not care
what the house is doing. Same history, same window: **35%**.

It still shows no fade, and says so. Twelve months, a straight line accounts
for 13% of the variation, and the fitted slope is **positive** — a pack
gaining capacity, which is not a thing. Look at the months and the reason is
plain: they are seasonal, low in early summer and high in autumn. So the tool
also compares the same month a year apart, which is the only honest way to
read a series with a season in it, and that does not show fade either
(+11.6% mean across four pairs). Any real fade is smaller than the method can
resolve, `confidence` says so in a sentence, and `usable_for_projection` is
what keeps that slope away from the model. The projection stays on the
literature coefficients until a real trend appears.

The projection's headline is `years_to_80pct_combined`, the two mechanisms
added. Adding them overstates the rate — both eat the same lithium — so the
combined figure is a floor, and `years_to_80pct_cycle` and
`years_to_80pct_calendar` are given behind it with `dominant_mechanism`
naming the shorter leg. On this pack: **8.0 years combined, calendar
dominant** at 11.1 against 28.4 for cycling.

### The Battery Monitor's SOC

Not reported at all any more. It used to be display-only — labelled, in the
plan record and in `get_status`, reaching no rule. But a number on a screen
gets quoted, and this one has read 100% at 56.2 V and 98% at 55.6 V, which
cannot both be full. The read tools now return `soc_pct_note` in its place,
saying why there is no number there. It still reaches no rule, no guard check
and no threshold. The model's decision methods do not accept one: `reach`,
`best_reachable_target`, `hours_to_target` and `topup_target` take a pack
voltage and read where it stands off a learned curve, because a shunt reading
high makes every target look nearer than it is at exactly the moment a run is
being decided on.

Which is why it is worth watching. Once nothing believes a number, nobody
notices when it goes wrong, so every five minutes the agent asks both sides
the same question — how much energy is above 52.0 V — and if the shunt claims
more than 25% over the learned curve the owner is told, once a day:

> Battery Monitor SOC 92% implies 24,800 Wh above 52.0 V at 55.40 V; the
> learned Wh-vs-V curve says 18,900 Wh (last 60 days, 12 nights) — 31% more
> than the pack has been seen to hold. The shunt may need re-syncing. No
> decision uses SOC, so nothing has moved because of it.

Not asked while a generator is running: both the voltage and the shunt read
high under charge, and the curve is a discharge curve.

## When the stop rules are allowed to decide

POLICY 3 sets what tonight's run should stop at, and both its cases now
evaluate only between sunset and the following sunrise — the same window
discipline POLICY 4 keeps, with the window POLICY 3 needs. Outside it the
plan record says `held until sunset 7:12 pm` and shows the number it would
have been looking at.

It was not always so. At 10:36 am on 2026-09-01 the pre-dawn case fired for
a 52 V crossing projected at 3:57 the *following* morning — seventeen hours
away, with the whole day's solar still to come — and dropped both stops to
54.5, where they stood until the evening. The guard's daylight hold did not
catch it, because that rule forbids raising a *start* in daylight and this
was lowering a stop. The projection it fired on had said 3:06 half an hour
earlier and said 4:59 half an hour later; a figure that unsettled is not one
to set a threshold from half a day early.

Inside the window, the crossing has to be tonight's: anything at or past the
coming sunrise belongs to a later night and is ignored, with the reason
printed.

And the stop comes back. A stop below the owner's baseline is POLICY 3's
pre-dawn case borrowing tonight, and `agent.py` returns it the same way a
raised start is returned — raising only, exempt from the rate limit, one
Telegram — as soon as the reason has passed. That is when the sun is up,
whatever happened overnight, or earlier if the crossing stops being
projected at all. A rule that is only "not firing" because the stops are
already where it wants them still means it, so the housekeeping checks
`satisfied` and leaves those alone; without that the two would take turns
all night.

The return is driven by the state, not only by the ledger: any stop sitting
below the owner's baseline with no live reason comes back, whether or not
this bookkeeping recorded putting it there.

### One check, one decision

Since 2026-12-23 both POLICY 3 cases wait for the evening check as well
(`topup_earliest`, 9:00 pm), are decided at the first tick at or after it,
and then stand until sunrise: the plan record reads `held until the 9:00 pm
check` before it and `decided at the 9:03 pm check; stands until sunrise`
after. The decision is kept in `data/stop_decision.json`, named by the night
it is for. A stop that fired but could not be written (the guard's hour, the
model not answering) is tried again for an hour past the check and then left.
A lowered stop still comes back at sunrise. With `topup_earliest` set to
`sunset` there is no check to wait for and the rules run all night with
their hysteresis, as before.

That evening the pre-dawn stop had been set at 6:36 pm, put back, refused at
8:07 and 8:22, set again at 8:36, put back at 8:52, and proposed on every
tick after that, while the owner was expecting one decision at 9:00. Two
other things were in it, both fixed with this:

- **The 8:52 write was the model's own.** With the stops at 54.5 the rule
  read "already 54.5", so the tick said "No rule fires", and the model put
  them back to 56.0 with a reason it composed. The guard let it through
  unmetered as a move toward the baseline, the rule fired again on the next
  tick, and the two took turns. On a tick `set_gen_thresholds` now accepts
  only the values of a rule that fires; anything else is refused before the
  guard, and nothing is sent. Returning a threshold is Python's
  housekeeping. Questions are not ticks and are unchanged.
- **Every refusal for the guard's hour went to Telegram.** "refused: last
  write was 44 minutes ago" is not news. Those, and the refusal above, are
  now logged and not sent; any other refusal is sent as before.

### Which day the forecast is about

The day a stop voltage is set for is the day the sun next comes up on, and
the plan record names it: `next daylight (Fri Sep 4): 38% cloud`. Before
midnight that is tomorrow, after midnight it is today, and once the sun is up
it is tomorrow again — one rule, stated against the sun, with none of those
cases written out anywhere.

It used to be the calendar day after the instant of the tick, and the two
part company at midnight. At 6:59 pm on 2026-09-03 POLICY 3 read the 4th at
38% cloud and held. At 00:13, fourteen minutes into the same night, the
calendar had turned and the rule read the 5th at 99% — a storm a day and a
night away — and raised both stops to 57.0 for it.

### How bad a day is: sun, not cloud

POLICY 3's storm stop goes by the forecast's sun, as a percentage of what a
cloudless day would deliver here (`sun.clear_sky`, Haurwitz, from the sun's
position alone), and raises both stops to 57.0 when the coming daylight is at
or under `storm_sun_pct` (50) of it. The plan record carries the figure
beside the cloud: `next daylight (Sun Nov 22): forecast sun 42% of a clear
day`.

It used to go by cloud cover, at 70%. Cloud cover is how much of the sky has
cloud in it at any height, and mid and high cloud lets nearly all the sun
through. At 4:12 am on 2026-11-21 the rule raised both stops for 89% cloud
before a day the same forecast gave 3,908 Wh/m² — a full clear day. The next
day was 82% cloud, all of it low, and 1,619 Wh/m². A few points apart in
cloud, a whole day apart in sun.

`storm_cloud_pct` is still read, as the fallback where a forecast carries no
sun figure (a replay, a forecast that does not reach sunset). The pre-dawn
54.5 case still reads `clear_cloud_pct`.

Everything anchored on the sun rather than on the calendar now: the coming
daylight's cloud (`weather.py`), the solar estimate and the month whose
clear-day fit prices it, what is left of today's sun (to sunset, not to
midnight), and the pre-dawn case's sunrise, which was already the next one.
`next_daylight_date` is in the facts and in every stored plan record, so a
record read back a week later still says which day it acted on. The old
`tomorrow` key survives as an alias on the same dict for one release.

## Which month was the worst

`get_monthly_summary` answers that, and answers it in Python. Every calendar
month of the record gets a row — solar, load and net kWh, generator hours and
gallons per generator, the voltage extremes, the best and worst solar day,
and how many days of data stand behind it — and then a `superlatives` block
that has already done the ranking: `worst_solar_month`, `best_solar_month`,
`highest_load_month`, `lowest_load_month` and `most_fuel_month`, each a month and
a value. Each comes twice: `_all_time` over the whole record, and `_this_year`
over this calendar year's complete months.

The block is the point. Handed seventeen rows and asked which month was
worst, the model will rank them itself, and ranking rows is exactly the
arithmetic it does confidently and wrongly. The prompt tells it to read the
superlative and forbids deriving a monthly ranking from any other tool's
series.

Generator activity comes from two sources that **tile rather than overlap**,
and saying which is which is most of the work. `gen_runs` — and
`daily.mep_minutes`, which `rollup_daily` computes from it and which
therefore inherits exactly the same gap — begins when the agent did, on
2026-08-28. Before that the only record is the scraped `/SYS/GEN/ENERGY_HOUR`
counter: metered energy rather than run times, silent about which engine
produced it, and counted in whole-hour buckets.

Read off the runs alone, December 2025 was 554 kWh in deficit with zero
generator hours, which cannot happen. It was 673 kWh of generator energy over
141 buckets. So fuel is reported both ways — `fuel_gal_modelled` from the
runs where there are any, `fuel_gal_estimated` from metered energy at
full-load gallons per kilowatt-hour everywhere else — added, because August
2026 is scraped to the 27th and has runs from the 28th. `fuel_basis` says
what a month rests on, and `most_fuel_month` ranks on the complete series.

Pricing the *hour buckets* instead is reported as
`fuel_gal_estimated_from_hours` and not used: a twenty-minute run fills a
bucket, so it runs about 1.8× high. And `gen_kwh_implied` — load less solar
less what the pack gave up — is the check that makes a gap look like a gap: a
month deep in deficit beside no generator hours is then visibly inconsistent
rather than quietly wrong.

**The default answer is small.** The full form ran to 17,630 characters over
seventeen months — about 4,400 tokens — and on the KAMRUI's integrated GPU an
answer carrying it went past the 180 s model timeout: the owner asked which
month was worst and got "the agent is not answering". So the default is the
superlatives plus a twelve-row table of integers under a `columns` header —
month, solar, load, generator, shortfall, gallons, and the voltage extremes —
**under 2,000 characters**, and `detail=true` brings back the day names,
per-generator dicts and provenance sentences for a question about one
particular month. The superlatives rank the whole record whatever the table
is, because an answer that depended on how much of it was printed would be a
different bug.

A month is asked for **by name**: `month="December 2025"`, or `"2025-12"`, or
`"12-2025"`, or `"Dec 2025"` — parsed leniently, and `months` is ignored when
it is set. That argument exists because the model asked about December 2025,
called `months=1`, got September 2026 — the most recent month — and answered
about December out of September's row. `months=1` reads like "one month" and
says nothing about which end of the record it comes from. A month that is not
on the record comes back with `not_on_record` saying so and naming the span
that is, because an empty table is a question the model will answer anyway.

Every tool result is now journaled at INFO with its size —
`tool get_monthly_summary() -> 1837 chars` — and warned above 6,000. Tool
calls were not in the journal at all before, so a tick could only be
reconstructed from what the model said afterwards.

Two filters, both because a partial period is not a bad one. A day can only
be the best or worst if it has 20 of its 24 hourly rows: without that the
worst solar day on this record is 2026-08-28 at 0.0 kWh — the afternoon live
sampling started — rather than 2025-11-15 at 2.7, which was actually a dark
November day. And a month can only be a superlative if it has 20 days:
September 2026 is two days old and would otherwise be the worst month for
solar by a factor of eight. Both exclusions are counted and returned, and the
short month stays in the series — the owner may well be asking about it.

## The top-up state machine

POLICY 4 used to be re-derived from the pack's voltage on every tick, with no
memory of what it had already done. On the night of 2026-08-30 that produced
three separate Kubota top-ups between 7:20 and 8:55 pm — 54.1/56.1, then
54.0/56.0, then 54.6/56.6 — the last of them written while the Kubota was
already running.

So the decision is a state now, one per generator, in `topup.py` and
persisted to `data/topup_state.json`:

```
idle → requested → running → done
                 ↘         ↘ stopped_by_owner
                   failed_to_start
```

`idle` is the only state rule 4 evaluates in, and a generator leaves it once
per night. A night is named by the sunset that opened it, so what a run
settles at eleven at night still holds at ten the next morning.

| state | how it is entered | what follows |
|---|---|---|
| `requested` | the agent raised that generator's start | the 2 V spread is fixed here and never re-applied |
| `running` | `*Action == 9` seen | its start goes straight back to the owner's baseline, and nothing more is proposed for it |
| `done` | the run ended on its stop voltage or its runtime cap | held until the next sunset |
| `stopped_by_owner` | the run ended short of both, or the AGS mode went Off, or the owner edited `/config` | held until the next sunset, one Telegram |
| `failed_to_start` | asked, pack under the start, nothing running five minutes later | start returned, one Telegram naming the AGS state, and the top-up is re-evaluated with the other generator |

The rule also holds while `autoGenEnabled` is false. A start threshold written
into a disabled auto-gen starts nothing, and five minutes later the machine
would report a generator that "didn't start" and a controller that may need a
reset — neither of which would be true. The owner turned auto-gen off at
7:26 pm on 2026-08-30 and the agent went on setting start thresholds for the
next hour and a half.

## The guard

Nine rules, none of them model-editable. Every decision, pass or refuse, is
written to `data/audit.log` and the `actions` table.

1. **Bounds** — each start 52.0–56.0, each stop 54.5–57.0, stop at least
   2.0 V above start.
2. **No-op** — refuse if all four values already match `/config`.
3. **Running generator** — its stop may be raised, never lowered. Its start
   is irrelevant mid-run. And while a generator's top-up is in flight —
   `requested` or `running` — neither its start nor its stop may be raised
   past what that top-up asked for. A top-up is decided once, and the lift
   that clears the start by the 2.0 V separation is computed with it. Once
   the run is over the ceiling lifts and POLICY 3 can raise a stop before a
   storm like any other night.
4. **Reachability** — a generator that will fire now must be able to reach
   its stop at its own observed charge rate, inside
   `min(Pi5 maxRuntime, ags_max_run_hours)`. No observed rate means refuse.
5. **Rate** — at most one write per hour, unless it only moves values back
   toward the owner's baseline.
6. **Learning gate** — as above.
7. **Stale data** — refuse if the dashboard poll is over 5 minutes old or the
   Battery Monitor is offline.
8. **Owner override** — if `/config` no longer matches what the agent last
   wrote, adopt the owner's values, stand down for 6 hours, and end that
   generator's top-up night. The comparison is against the agent's own last
   write and never against the baseline: an owner who puts a raised start
   back to 52.0 has restored the baseline and overruled the agent at the same
   time, and measured against the baseline that reads as nothing having
   happened. The same test settles what is in force at startup — thresholds
   that match the agent's last write are the agent's own and the stored
   baseline stands; thresholds that differ were moved while the agent was
   away, and are the owner's.
9. **Audit** — every check is recorded.

### One deliberate deviation

SPEC section 7 rule 7 keys staleness off `/data`'s `lastUpdate`. That key is
**uptime**, not a timestamp — `pi5/app.py:868` says so outright:

> `lastUpdate is really uptime; kept as-is for the ESP32 display and Alexa webhook. clockTime is the actual wall clock of this poll.`

Keying staleness off uptime would never fire, so the rule uses `clockTime`,
which carries the meaning the rule intends. `lastUpdate` is still recorded in
`samples`.

## The first question after a restart

The model server caches the prompt by prefix. The first call after
`solar-agent` restarts rebuilds that cache — about 50 s on the KAMRUI's
integrated GPU — and a question landing in that window paid it, plus a tool
call, plus a second turn: 80 to 100 s against a dashboard that gave up at 90.
The answer arrived and the owner was told the agent was not answering.

So the agent pays instead. On startup a thread sends one throwaway question
with the system text `ask_prompt` produces and the tool schemas every turn
sends — a cache is a prefix, and a prefix that differs anywhere is a cache
that misses — and logs `prompt cache warmed in 47.3 s`. It is a daemon
thread, it never blocks startup, and a missing llama-server is survived
quietly: the agent still starts, samples, plans, and refuses to answer.

The clock line moved to the end of the prompt for the same reason. Sitting
between POLICY and HOW TO ANSWER it was the only part that changed between
questions, so it put the cache break 60% of the way in and left the last
3,900 characters to be reprocessed on *every* call, not just the first. Last,
the shared prefix is over 99%.

Both timeouts moved up with it: the dashboard allows 150 s (was 90) and nginx
170 s (was 120), the latter having to outlast the former or the owner sees a
failure that did not happen.

## Talking to it

**Telegram** — message the bot from the configured chat; anything else is
ignored. Send `plan` to get the latest plan record verbatim. Otherwise the
question goes to the model with the same tools, and the reply follows the
language you asked in.

**Alexa** — "Alexa, ask solar system what the plan is tonight". See
`docs/alexa.md`.

**HTTP**, from the KAMRUI only:

```bash
curl -s -X POST http://192.168.3.152:8090/ask \
     -H 'Content-Type: application/json' \
     -d '{"text": "what is the battery voltage", "lang": "en"}'

curl -s http://192.168.3.152:8090/plan
```

### Answers are grounded

The model will sometimes answer a question about live state without calling a
tool, and then invent the number — asked in Spanish during testing, Qwen3-8B replied
"55.2 V" while the pack sat at 54.09 V. POLICY 7 forbids exactly that, so an
ungrounded reply is retried once, and if the model still will not look,
Python answers from `/data` instead. A made-up voltage never reaches the
owner or Alexa.

### Why a generator is running

The AGS keeps a Generator On Reason in register 0x0044 and it had never been
read. On 2026-09-03 the Kubota ran an AGS exercise at 6:49 PM, and asked why
it was running the agent answered "voltage dropped below 52.0 V" — at 59.4 V,
with no field anywhere carrying a reason. It was reasoning from the start
threshold because that was the only generator-shaped number in front of it.

The dashboard now reads 0x0044 and 0x0045 every poll and puts them in `/data`
as text: `exercise`, `dc_voltage_low`, `manual_on` and the rest. Samples
record the on-reason, `get_status` reports it as `run_reason` beside
`started_at` and `running_minutes`, and the ask prompt sends "why is X
running" to that field and nowhere else. When it is missing the tool says so
and the answer is "the reason is not recorded", which is a worse answer than
a cause and a much better one than a wrong cause.

The same register fixes the classification. A run's `kind` used to be
inferred from when it started: within five minutes of 09:00 and short enough
made it an exercise. Both generators were written down at 09:00 and the
Kubota exercises in the evening, so that 6:49 PM run was filed as `auto` and
went into the charge-rate learning and the fuel figures. Now `kind` comes
from the reason — `exercise` is an exercise whatever the clock says — and the
clock heuristic is the fallback for runs whose reason never arrived, which
logs a line when it fires. The exercise schedule it measures against is read
from AGS registers 0x006F–0x0071 hourly into `mepExercise` /
`kubotaExercise`; `system.yaml` keeps a value only as a fallback, and the
plan record says when each generator is next due.

### Fields that are not measurements

`load_w` is null while a generator feeds the inverters, because their AC
output is then the generator's and the house's draw cannot be read. It also
reads zero for a few seconds during an AC transfer. Both were once reported
as "no load is being drawn". Every one of those cases now carries a
`load_w_note` saying which it is, and the prompt requires the note to be read
out rather than the number.

## Running it by hand

```bash
agent/venv/bin/python agent/agent.py --dry-run          # one tick, writes nothing
agent/venv/bin/python agent/agent.py --once             # one real tick
agent/venv/bin/python agent/agent.py --ask "..."        # one question
agent/venv/bin/python agent/agent.py --digest evening   # send a digest now
agent/venv/bin/python agent/llm_probe.py                # check llama-server
agent/venv/bin/python agent/counters.py                 # dump energy counters
agent/venv/bin/python agent/model_eval.py -n 20         # score the live model
```

## Replaying a night

`model_eval.py` replays what the *model* said. `replay_topup.py` replays what
Python decided: it walks a night's minute samples, moves the top-up state
machine on what the generators actually did, evaluates POLICY 4 at the same
moments the live agent evaluated it, puts anything that fires through the
guard, and prints every transition and every write it would have made.

```bash
agent/venv/bin/python agent/replay_topup.py \
    --from "2026-08-30 19:00" --to "2026-08-31 00:00"
```

No model, no network, no writes. The database is copied first and the load
model is built with `as_of`, so what the pack holds and what the charging
curves know are read at the tick being replayed rather than from the rest of
the night. Tomorrow's cloud comes from each tick's own plan record, because
today's forecast has nothing to say about a night in the past.

Two flags matter for a faithful answer. `--config` takes the `config.json`
the night actually ran under: a replay under a different `learning_live_days`
is answering a different question. `--owner-writes` takes a JSON list of
`/config` writes the agent did not make —
`{"at": "2026-08-30 21:12", "mep_stop": 56.6}` — applied to the simulated
dashboard at that minute; without it the replay shows what the agent alone
would have done.

It says where it stopped being the night that ran. Once the replay writes
something different from what was really in force, the recorded generator
actions are evidence about the real thresholds and not about these, so a
generator the replay asked for and the night never started reads as
`failed_to_start` for that reason alone. The report prints the time that
happened.

## Comparing models

`model_eval.py` replays recorded ticks against a model and marks it on the
four things that have actually gone wrong in production:

| check | what it catches |
|---|---|
| tool calls | a call naming no tool, or arguments that will not bind |
| numbers | a figure in the answer that was in neither the prompt nor any tool result — POLICY 9, and the failure that put an invented voltage in front of Alexa |
| rules | a POLICY rule that fired and was answered with "no change" instead of being set or overruled |
| narration | telling the owner a write happened. Only the write path may say that; at 12:17 am a model said it after the guard had refused |

The prompt and the answer are stored with every plan, so a candidate is asked
exactly what the live model was asked, on nights that have already happened.
Ticks whose prompt has been pruned are skipped rather than reconstructed — a
replay of a rebuilt prompt scores a model on a question nobody put to it.
`eval_retention_days` (14 by default) decides how long the prompts are kept;
the plan records themselves are never pruned.

Nothing is written and nothing is sent. The tools are read-only and pinned to
the tick being replayed: `get_status` comes from the sample recorded that
minute, the history and forecast tools compute from the database as of then,
and `set_gen_thresholds` and `send_telegram` are captured for scoring. The
one exception is `get_weather`, which has no stored history and answers for
now rather than for then, which is why replays are worth keeping recent.

### A second llama-server for A/B

Run the candidate on another port. It does not touch the agent, which keeps
talking to whatever `llm_url` in `config.json` points at:

```bash
# on the KAMRUI, alongside the live server on 8080
llama-server -m ~/models/qwen3-14b-q4_k_m.gguf \
  --host 127.0.0.1 --port 8082 --jinja -c 8192 -ngl 99 &

agent/venv/bin/python agent/model_eval.py -n 20 \
  --candidate http://127.0.0.1:8082/v1/chat/completions=qwen3-14b
```

The configured endpoint is scored as the incumbent alongside it; `--candidate`
is repeatable, and `--only-candidates` leaves the live model out. Give a model
name after `=` when the second server serves a different one.

```
model                        ticks  clean  calls  invalid  unsourced  fired  missed  narrated
---------------------------------------------------------------------------------------------
qwen3 (live)                    20    75%     47        0          3     11       2         0
qwen3-14b @ 127.0.0.1:8082      20    95%     51        1          0     11       0         0
```

`clean` is the share of ticks with no fault of any kind. Every fault is
printed underneath the table with its timestamp, so a number in it can be
chased back to the tick that produced it. `--json` emits the rows instead.

### The exam

`--exam` is the other half: it puts the questions in `eval_cases.py` to the
running agent over `POST /ask` and marks each answer against the database.

```bash
agent/venv/bin/python agent/model_eval.py --exam
agent/venv/bin/python agent/model_eval.py --exam --case voltage_at_247
```

Every case is a question the agent has answered wrongly at least once, so the
file is also the regression record for the ask path: a raised start threshold
mistaken for a flat battery, a window minimum offered as the reading at a
named minute, the plan record paraphrased instead of quoted. The ground truth
is computed from the database each run rather than written down, so a case
does not quietly stop testing anything when the pack moves.

`--exam --candidate URL[=MODEL]` asks the same questions of a model the agent
is not using. It runs the agent's own `answer()` in-process, in dry-run, and
never touches the running agent:

```bash
agent/venv/bin/python agent/model_eval.py --exam --repeat 3 --pause 30 \
    --candidate http://127.0.0.1:8082/v1/chat/completions=gemma4 \
    --questions agent/docs/exam_questions_2026-11.txt --json
```

The first run freezes the database to `/tmp/abexam/history.sqlite`, and later
runs reuse it so every model is graded on the same data; `--fresh-snapshot`
replaces it. Live tools such as `get_status` still read the dashboard, so those
answers reflect the moment they were asked. Past midnight it warns, because
"last night" no longer means what it did when the snapshot was taken.

Each candidate gets its own copy of the database and of the guard and top-up
state, under `/tmp/abexam/<candidate>/`. Dry-run alone is not enough:
`Guard.check` runs ahead of the dry-run test, appends to `data/audit.log`, and
can save `guard_state.json`.

Each answer records its wall time, tool calls, unsourced numbers, and whether
the ungrounded retry or the fallback to `/data` fired. `tonight_plan` is answered
by Python without reaching the model, so it is counted separately. `--questions`
answers are not graded; they are printed for a person to judge.

Both servers want their own weights in RAM. The KAMRUI has enough for an 8B
and a 14B at Q4 at the same time, but not much else; stop the candidate when
the comparison is done.

## Tests

```bash
cd agent && venv/bin/python -E -m pytest -q
```

`-E` makes the interpreter ignore `PYTHONPATH`. It matters on a machine with
ROS installed, whose pytest plugins are otherwise autoloaded into the venv
and fail on a missing `yaml`.

## The Pi5 watchdog

`pi5/agent_watchdog.sh` resets the thresholds to `default_start` /
`default_stop` and sends one Telegram if the agent goes silent for 6 hours.
It takes those values from the agent itself, over `/plan`, so they stay in
step with `config.json`. It measures silence from the last time the agent
actually answered, and never resets while the learning gate is closed —
during the learning phase the guard permits no writes, so thresholds off the
defaults are the owner's, not the agent's.

It resets only thresholds the agent itself put there. `/plan` reports the
four values the agent last wrote and the watchdog caches them with the rest
of its state; if the live `/config` differs from that, the owner moved them,
and it logs `owner-set, leaving alone` and does nothing — no reset, no
Telegram. A silent agent is a reason to undo the agent, never a reason to
undo a person. The owner set Kubota 54.6/56.6 by hand at 9:24 pm on
2026-08-30; a watchdog comparing only against the defaults would have written
52.0/56.0 over it six hours later and announced that the agent had gone
quiet. The owner installs it by hand;
the crontab line is in the script header. It detects liveness through the
agent's own `GET /plan`, because gunicorn on the Pi5 runs without
`--access-logfile` and so writes no HTTP access log to search.

## Memory on the KAMRUI

Two 8B models resident is about 20 GB of 22. `llm_probe.py` reports swap use
on the host it runs on. If the agent's tests show swap pressure, the fix is
stopping `llama-server-abliterated.service`, not shrinking the model.
