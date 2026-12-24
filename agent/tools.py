"""Tools exposed to the model (SPEC section 6).

Read tools are always allowed. The single write tool, set_gen_thresholds,
goes through the guard; a refusal comes back to the model as the tool result
so it can adjust or explain instead of failing silently.

The write is the only one the agent has, and it is exactly:

    GET /config?mep.startVoltage=&mep.stopVoltage=&kub.startVoltage=&kub.stopVoltage=

It never sends chargeRate, maxRuntime or cooldown, and it never calls
/setgen, /stopgen, /writereg, /setmpptmode or /autogen.
"""

import json
import logging
import re
import time
from datetime import datetime, timedelta

import requests

import counters
import fuel as fuelmod
import guard as guardmod
import health as healthmod
import history
import loadmodel
import monthly as monthlymod
import policy as policymod
import sun as sunmod
import system as systemmod
import telegram
import usable as usablemod
import weather

log = logging.getLogger(__name__)

# The four threshold parameters, in the order SPEC section 4 writes them.
THRESHOLD_PARAMS = ("mep.startVoltage", "mep.stopVoltage",
                    "kub.startVoltage", "kub.stopVoltage")

# Marks the agent's own writes in the Pi5 access log so agent_watchdog.sh can
# find them without app.py changing (SPEC section 9). app.py ignores unknown
# query parameters, and the header costs nothing if logging is ever extended.
AGENT_MARKER = ("src", "agent")
AGENT_HEADER = {"X-Agent": "solar-agent"}

# Parameters the agent must never send, asserted on every write.
FORBIDDEN_PARAMS = ("mep.chargeRate", "mep.maxRuntime", "mep.cooldown",
                    "kub.chargeRate", "kub.maxRuntime", "kub.cooldown",
                    "autoGenEnabled", "tg.token", "tg.chatId", "tg.enabled",
                    "ramp.stepDelay", "ramp.zeroHoldTime")


class WriteNotApproved(RuntimeError):
    """A write was attempted that the guard had not permitted."""


def apply_thresholds(cfg, mep_start, mep_stop, kub_start, kub_stop, *,
                     approval, timeout=15, session=None):
    """Issue the one write the agent is allowed. Returns the live config back.

    `approval` is the guard's record of the decision that permitted exactly
    these four values, from Guard.approval(). It is required and it is
    checked: the heartbeat used to reach the dashboard without passing
    check(), which is how a stale stored intent was written over the owner's
    thresholds twice in full sun without the daylight hold or the audit log
    ever seeing it. There is no unguarded path now.
    """
    want = {"mep_start": float(mep_start), "mep_stop": float(mep_stop),
            "kub_start": float(kub_start), "kub_stop": float(kub_stop)}
    ok = approval.get("values") if isinstance(approval, dict) else None
    if not ok or any(abs(ok.get(k, -999) - v) > 0.05 for k, v in want.items()):
        raise WriteNotApproved(
            f"the guard has not approved {want}; it approved {ok}")
    params = {
        "mep.startVoltage": f"{float(mep_start):.1f}",
        "mep.stopVoltage": f"{float(mep_stop):.1f}",
        "kub.startVoltage": f"{float(kub_start):.1f}",
        "kub.stopVoltage": f"{float(kub_stop):.1f}",
        AGENT_MARKER[0]: AGENT_MARKER[1],
    }
    assert not set(params) & set(FORBIDDEN_PARAMS), "forbidden parameter in write"
    get = (session or requests).get
    r = get(cfg["dashboard_url"] + "/config", params=params,
            headers=AGENT_HEADER, timeout=timeout)
    r.raise_for_status()
    return r.json()["config"]


GEN_LABELS = (("MEP", "mep_start", "mep_stop"), ("Kubota", "kub_start", "kub_stop"))


def describe_write(before, applied, voltage):
    """The change, as cause and effect, in one line each.

    "Thresholds set" with four numbers reads like the Pi5's own 52 V
    auto-start once it is on a phone screen at three in the morning. The
    owner needs to know the agent did this, what it did, and what will happen
    next.
    """
    def moved(was, now, label, what):
        if was is not None and abs(was - now) < 0.05:
            return None
        verb = "raised" if was is None or now > was else "lowered"
        return (f"{verb} {label} {what} {was} → {now}" if was is not None
                else f"set {label} {what} to {now}")

    changes, effects = [], []
    for label, skey, pkey in GEN_LABELS:
        change = moved((before or {}).get(skey), applied[skey], label, "start")
        if change:
            changes.append(change)
            if voltage is not None:
                effects.append(f"{label} will start now" if applied[skey] > voltage
                               else f"{label} will start when the pack falls to "
                                    f"{applied[skey]}")
        change = moved((before or {}).get(pkey), applied[pkey], label, "stop")
        if change:
            changes.append(change)
    return changes, effects


def write_message(applied, reason, before=None, voltage=None,
                  default_start=None, refused=None, numbers=None):
    """What the owner is told about a threshold write.

    "Thresholds set" with four numbers reads like the Pi5's own low-voltage
    auto-start once it is on a phone at three in the morning, so the message
    leads with who did what and says what will happen because of it.
    """
    changes, effects = describe_write(before, applied, voltage)
    head = ("Agent " + ", ".join(changes)) if changes else "Agent set the thresholds"
    lines = [f"⚙️ <b>{telegram.escape(head)}</b>", telegram.escape(reason)]
    # The arithmetic the rule fired on, so the message and the plan record
    # cannot give the owner two different accounts of one decision.
    if numbers:
        lines.append(telegram.escape(numbers))
    if effects:
        tail = "; ".join(effects) + ". This is the agent"
        if default_start is not None:
            tail += f", not the Pi5's {default_start} V auto-start"
        lines.append(telegram.escape(tail + "."))
    for part in (refused or []):
        lines.append(telegram.escape(f"Not done: {part}"))
    lines.append(f"Now MEP {applied['mep_start']} / {applied['mep_stop']}, "
                 f"Kubota {applied['kub_start']} / {applied['kub_stop']}"
                 + (f"; pack {voltage} V" if voltage is not None else ""))
    return "\n".join(lines)


def refusal_message(refusals):
    """What the owner is told when the agent proposed something and was told no."""
    lines = []
    for r in refusals:
        v = r["values"]
        lines.append(f"proposed MEP {v['mep_start']}/{v['mep_stop']}, "
                     f"Kubota {v['kub_start']}/{v['kub_stop']} — "
                     f"refused: {r['reason']}")
    return "\n".join(lines)


# How a point-in-time question is allowed to name its moment. A bare clock
# time means the most recent time it was: "2:47 am" asked at lunchtime is this
# morning, not tomorrow.
WHEN_FORMATS_DATED = ("%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M%p", "%Y-%m-%d %H:%M",
                      "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S")
# A month and day with no year: the model reaches for these when the owner
# named a night without one. The year is the most recent that puts the moment
# in the past.
WHEN_FORMATS_MONTHDAY = ("%m-%d %I:%M %p", "%m-%d %I:%M%p", "%m-%d %H:%M",
                         "%m/%d %I:%M %p", "%m/%d %I:%M%p", "%m/%d %H:%M",
                         "%b %d %I:%M %p", "%d %b %I:%M %p")
WHEN_FORMATS_TIME = ("%I:%M %p", "%I:%M%p", "%H:%M")
# A sample further from the moment asked about than this is not an answer to
# the question; the pack can move a long way in five minutes under load.
SAMPLE_WINDOW_SECONDS = 300


# Day words the owner and the model both use around a clock time, and how far
# back each one puts it. "last night" needs no shift: 2:47 am asked about in
# the afternoon is already the most recent 2:47 am there was.
DAY_WORDS = (
    ("the day before yesterday", 2), ("day before yesterday", 2),
    ("yesterday morning", 1), ("yesterday evening", 1),
    ("yesterday night", 1), ("yesterday", 1),
    ("last night", 0), ("overnight", 0), ("tonight", 0),
    ("this morning", 0), ("this afternoon", 0), ("this evening", 0),
    ("early this morning", 0), ("today", 0), ("at", 0), ("around", 0),
    ("exactly", 0), ("about", 0), ("on", 0),
)


def parse_when(text, cfg, now=None):
    """(timestamp, None) for a moment the owner named, or (None, why not).

    Tolerant of the way the question was actually asked. The model relays the
    owner's own words - "2:47 am last night" - and a parser that took only a
    bare clock time turned a question with an answer in the database into an
    apology about timestamp formats.
    """
    now = int(now or time.time())
    raw = str(text or "").strip()
    if not raw:
        return None, "no time was given"
    if raw.isdigit():
        return int(raw), None
    tz = history.tzinfo(cfg)
    try:
        parsed = datetime.fromisoformat(raw)
        return int((parsed if parsed.tzinfo else parsed.replace(tzinfo=tz))
                   .timestamp()), None
    except ValueError:
        pass

    cleaned = " ".join(raw.lower().replace(",", " ").replace("(", " ")
                       .replace(")", " ").replace("a.m.", "am")
                       .replace("p.m.", "pm").replace("o'clock", "").split())
    days_back = 0
    for word, back in DAY_WORDS:
        if word in cleaned:
            cleaned = " ".join(cleaned.replace(word, " ").split())
            days_back = max(days_back, back)
    if not cleaned:
        return None, f"no clock time in {raw!r}"
    for fmt in WHEN_FORMATS_DATED:
        try:
            when = datetime.strptime(cleaned, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
        return int((when - timedelta(days=days_back)).timestamp()), None
    for fmt in WHEN_FORMATS_MONTHDAY:
        try:
            t = datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
        here = history.local(now, cfg)
        when = t.replace(year=here.year, tzinfo=tz)
        if when.timestamp() > now:          # never a date still to come
            when = when.replace(year=here.year - 1)
        return int((when - timedelta(days=days_back)).timestamp()), None
    for fmt in WHEN_FORMATS_TIME:
        try:
            t = datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
        local = history.local(now, cfg).replace(hour=t.hour, minute=t.minute,
                                                second=0, microsecond=0)
        # The most recent time it was that o'clock, never a future one.
        if local.timestamp() > now:
            local -= timedelta(days=1)
        return int((local - timedelta(days=days_back)).timestamp()), None
    return None, (f"could not read {raw!r} as a time; use 'HH:MM', "
                  f"'H:MM am' or 'YYYY-MM-DD H:MM am'")


def thresholds_from_config(live):
    """Pull the four values the agent owns out of a /config response."""
    return {
        "mep_start": live["mep803a"]["startVoltage"],
        "mep_stop": live["mep803a"]["stopVoltage"],
        "kub_start": live["kubota"]["startVoltage"],
        "kub_stop": live["kubota"]["stopVoltage"],
    }


SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_status",
        "description": "Current battery, solar, load and generator state, plus "
                       "the live generator thresholds. Each generator carries "
                       "run_reason - the AGS's own reason it is running, e.g. "
                       "\"exercise\", \"dc_voltage_low\", "
                       "\"low_voltage_auto_start\", \"manual_on\" - and "
                       "started_at and running_minutes while it runs. This is "
                       "the only source for why a generator started.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_history",
        "description": "Answers how much solar or load today or yesterday, and "
                       "how many kWh: get_history(window=\"yesterday\"). "
                       "Voltage, solar, load and battery energy out (each *_wh "
                       "with a *_kwh beside it; quote the kWh) and generator "
                       "minutes over a span. For last night use "
                       "window=\"last_night\"; for tonight or since sunset use "
                       "window=\"overnight\"; for today or yesterday use "
                       "window=\"today\" or window=\"yesterday\". hours=N is "
                       "a trailing window ending now and is NOT overnight. "
                       "Example: get_history(window=\"last_night\") for last "
                       "night; get_history(hours=72) for the last three days.",
        "parameters": {"type": "object", "properties": {
            "hours": {"type": "integer", "description": "Trailing hours ending "
                      "now, 1 to 720. Ignored when window is given."},
            "window": {"type": "string",
                       "enum": ["overnight", "last_night", "today", "yesterday"],
                       "description": "A named span. last_night is the most "
                       "recent finished night, sunset to sunrise, at any hour; "
                       "it answers \"last night\". overnight is sunset to now, "
                       "or the night just ended once the sun is up; it answers "
                       "\"tonight\". today is "
                       "since local midnight; yesterday is the previous local "
                       "day. Preferred whenever the question uses one of these "
                       "words."}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "get_load_forecast",
        "description": "Expected house consumption in Wh for the next N hours, "
                       "the projected time the pack reaches 52.0 V, and "
                       "`tonight`: what the pack holds against what the night "
                       "will take, with shortfall_wh and a plain verdict already "
                       "worked out. Read a shortfall from there, and quote "
                       "tonight.verdict in full, including any \"Not final\" "
                       "sentence.",
        "parameters": {"type": "object", "properties": {
            "hours": {"type": "integer", "description": "How many hours ahead, 1 to 48."}},
            "required": ["hours"]}}},
    {"type": "function", "function": {
        "name": "get_gen_runtime",
        "description": "Generator runs over the last N days, exercise runs "
                       "included and labelled by kind, with observed charge "
                       "rates in amps into the pack, per generator totals, and "
                       "solo vs paired rates. `fuel_window`: hours and modelled "
                       "gallons per generator and in total for those N days. "
                       "`fuel`: the same for today and month to date. All "
                       "already summed. Quote those figures; never add up the "
                       "run rows yourself.",
        "parameters": {"type": "object", "properties": {
            "days": {"type": "integer", "description": "How many days back, 1 to 365."}},
            "required": ["days"]}}},
    {"type": "function", "function": {
        "name": "get_monthly_summary",
        "description": "Whole calendar months only. Never for today, yesterday, "
                       "last night or any single day, in kWh or otherwise: "
                       "get_history answers those. Every calendar month of the "
                       "record: solar kWh, load "
                       "kWh, net kWh, generator hours and gallons per "
                       "generator, minimum and maximum pack voltage, the best "
                       "and worst solar day, and how many days of data the "
                       "month has. Plus `superlatives`: worst_solar_month, "
                       "best_solar_month, highest_load_month, "
                       "lowest_load_month and most_fuel_month, each already "
                       "worked out twice: with _all_time for the whole record "
                       "and _this_year for this calendar year's complete "
                       "months. If the question says this year, read "
                       "_this_year. Call this "
                       "for any question about which month was best, worst, "
                       "highest or used the most fuel, and read the answer "
                       "out of the superlative field. Do not rank the months "
                       "yourself. By default it returns the superlatives and "
                       "a compact table of recent months, which is what those "
                       "questions need; ask for detail only when the question "
                       "is about one particular month's days. "
                       "For a question about a specific month, pass month=. "
                       "months=N means the most recent N months and is for "
                       "trends; never use months=1 to get a named month - it "
                       "returns the latest month, not the one you meant. "
                       "For December 2025: {\"month\": \"2025-12\"}. "
                       "For the last six months: {\"months\": 6}.",
        "parameters": {"type": "object", "properties": {
            "month": {"type": "string",
                      "description": "One month by name, and the table is "
                                     "that month alone. \"2025-12\", "
                                     "\"12-2025\", \"Dec 2025\" and "
                                     "\"December 2025\" all work. Use this "
                                     "whenever the question names a month. "
                                     "`months` is ignored when it is set."},
            "months": {"type": "integer",
                       "description": "How many of the MOST RECENT months to "
                                      "table, for looking at a trend. Default "
                                      "12; a large number gives all of them. "
                                      "This cannot reach a named month: "
                                      "months=1 is the latest month, not the "
                                      "one asked about. The superlatives "
                                      "do not depend on this."},
            "detail": {"type": "boolean",
                       "description": "Default false. True adds each month's "
                                      "best and worst solar day, "
                                      "per-generator hours and gallons, and "
                                      "its provenance notes - several times "
                                      "the size. Use it only when asked "
                                      "about a specific month's days."}}}}},
    {"type": "function", "function": {
        "name": "battery_health",
        "description": "Battery longevity and ageing, all computed: amp-hours "
                       "out, equivalent full cycles, cycles a year, mean daily "
                       "depth of discharge, mean resting voltage; a measured "
                       "capacity series by month with a confidence note; and a "
                       "projection of years to 80% by cycling and by calendar "
                       "with its assumptions listed. Call this for any question "
                       "about battery life, health, capacity, wear or ageing, "
                       "and answer from these fields. There is no state of "
                       "charge in it, deliberately.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_voltage_at",
        "description": "Battery voltage, state of charge, house load and "
                       "generator state at one moment in the past, from the "
                       "minute sample nearest it. The ONLY way to answer a "
                       "question about a specific time. get_history returns a "
                       "window's minimum, maximum and average, none of which "
                       "is the reading at a moment.",
        "parameters": {"type": "object", "properties": {
            "timestamp": {"type": "string",
                          "description": "The moment asked about: 'HH:MM', "
                                         "'H:MM am' for the most recent time "
                                         "it was that, or 'YYYY-MM-DD H:MM am'."}},
            "required": ["timestamp"]}}},
    {"type": "function", "function": {
        "name": "get_system_specs",
        "description": "The system manifest: inverters, generators, battery, "
                       "arrays, network and the policy constants, as recorded "
                       "in system.yaml. Use it for what the hardware is.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_mppt_detail",
        "description": "Per-controller solar: live watts, volts and amps, plus "
                       "today's and this month's kWh from the energy counters.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_battery_detail",
        "description": "The Battery Monitor in full: amp-hours remaining, "
                       "minutes to discharge, net current, and the learned "
                       "capacity and voltage/SOC curve.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_guard_state",
        "description": "What the guard will and will not permit right now: the "
                       "owner's baseline, the rate-limit clock, the daylight "
                       "hold, the learning gate and the hard limits.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_recent_actions",
        "description": "The last N entries from the audit log: every write "
                       "attempted, whether it was allowed or refused, and why.",
        "parameters": {"type": "object", "properties": {
            "n": {"type": "integer", "description": "How many, 1 to 20."}},
            "required": ["n"]}}},
    {"type": "function", "function": {
        "name": "get_weather",
        "description": "Cloud cover, solar radiation, temperature and sunrise/sunset "
                       "for the next 48 hours, with the estimated solar yield. "
                       "sun_pct is the forecast sun as a percentage of a "
                       "cloudless day's and is what the storm stop goes by; "
                       "cloud_pct is how much of the sky has cloud in it, "
                       "which is not the same thing. "
                       "next_daylight is the day the sun next comes up on, "
                       "named by next_daylight_date; that is the day a stop "
                       "voltage set tonight is charging for.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_ac_diag",
        "description": "Per-inverter AC voltage, frequency, power and current. "
                       "Use when investigating an AC anomaly.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "send_telegram",
        "description": "Send a message to the owner. Use this instead of acting "
                       "when you are unsure.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The message."}},
            "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "set_gen_thresholds",
        "description": "Set both generators' start and stop voltages. This is the "
                       "only change you can make. The guard may refuse; if it does, "
                       "the refusal explains why.",
        "parameters": {"type": "object", "properties": {
            "mep_start": {"type": "number", "description": "MEP-803A start voltage."},
            "mep_stop": {"type": "number", "description": "MEP-803A stop voltage."},
            "kub_start": {"type": "number", "description": "Kubota start voltage."},
            "kub_stop": {"type": "number", "description": "Kubota stop voltage."},
            "reason": {"type": "string", "description": "One line saying why."}},
            "required": ["mep_start", "mep_stop", "kub_start", "kub_stop", "reason"]}}},
]

READ_TOOLS = {"get_status", "get_history", "get_load_forecast",
              "get_gen_runtime", "get_voltage_at", "get_weather", "get_ac_diag",
              "battery_health", "get_monthly_summary",
              "get_system_specs", "get_mppt_detail", "get_battery_detail",
              "get_guard_state", "get_recent_actions", "send_telegram"}
WRITE_TOOLS = {"set_gen_thresholds"}

# What a tool result may cost before it is worth saying so out loud. Roughly
# 1,500 tokens: enough for any answer here, and well inside what the KAMRUI
# can read and reason over inside the model timeout.
TOOL_RESULT_WARN_CHARS = 6000

# What a single result may be and still be sent. llama-server has 16,384 tokens
# for the whole prompt and the reply. A question's prompt without a result is
# about 5,800 of them and the reply allowance is 1,024, leaving about 9,500. The
# densest JSON measured on Gemma's tokenizer is 1.74 characters a token, so
# 15,000 characters is at most about 8,600 tokens, and usually under 7,000.
# Results in one question add up, and this limits only each one.
TOOL_RESULT_MAX_CHARS = 15000

# Above this many runs get_gen_runtime gives period totals and the latest runs,
# not every row: a run is about 160 tokens, and 81 of them took a 90-day answer
# to 14,333. These keep the whole result near 3,000 for any span: eight rows with
# the full `fuel`, or seven with the period totals, which cost more than it saves.
RUN_ROW_BUDGET = 8
RECENT_RUNS_KEPT = 7

# 50 entries were 8,670 tokens; asked by the owner's "check the log" on 2026-11-05.
RECENT_ACTIONS_MAX = 20
THRESHOLD_FIELDS = ("mep_start", "mep_stop", "kub_start", "kub_stop")


# What get_status calls a start by the Pi5's voltage loop, which the AGS itself
# reports as manual_on.
AUTO_START_REASON = "low_voltage_auto_start"


def _kwh(wh):
    """Watt-hours as the kilowatt-hours a person says, to one decimal."""
    return None if wh is None else round(wh / 1000.0, 1)


def relabel_projection(projection):
    """project_voltage's result, with the field named for what it holds.

    `available_wh` is what the pack holds above the start voltage. On
    2026-11-04 both models read 26,164 of it out as tonight's shortfall. The
    load model and policy.py keep the old name; only what the model reads
    changes.
    """
    out = dict(projection)
    if "available_wh" in out:
        wh = out.pop("available_wh")
        out["available_above_start_wh"] = wh
        out["available_above_start_kwh"] = _kwh(wh)
    return out


def dated_clock(ts, cfg):
    """A time with its day, "6:47 pm Sat Nov 7", for one that is not tonight."""
    t = history.local(ts, cfg)
    return f"{history.fmt_clock(t)} {t.strftime('%a %b')} {t.day}"


def tonight_crossing(cfg, projection, ref_ts):
    """project_voltage's crossing, cut at the first sunrise after `ref_ts`.

    A crossing is tonight only if it comes before that sunrise. The walk runs
    24 h and credits no solar surplus back into the pack, so past sunrise it
    ignores the whole day's recharge; asked at 7:29 pm on 2026-11-06 it found
    6:47 pm the next evening, which went to the model as a bare "6:47 pm" and
    came back as a generator run tonight. Past sunrise there is no prediction
    here at all - the time is dropped, as if the walk had stopped at sunrise,
    which is the same answer because the walk returns its first crossing.

    `ref_ts` is when the projection was made: a stored plan is judged against
    the sunrise that followed it, not the one after the moment it is read.
    """
    p = projection or {}
    reached, reason = p.get("reached"), p.get("reason") or ""
    sunrise = sunmod.next_sunrise(cfg, now=ref_ts)
    # Made in daylight, the walk runs over the rest of today's sun without
    # crediting its surplus, so even a crossing before the next sunrise is
    # not a prediction. Kept apart from before_sunrise: the overnight report
    # scores a 7:00 pm plan from late summer, made before sunset, and that
    # is a different question.
    out = {"sunrise_ts": sunrise,
           "sunrise": dated_clock(sunrise, cfg) if sunrise else None,
           "daylight": bool(sunmod.daylight(cfg, ref_ts))}
    if not reached:
        return dict(out, reached=None, before_sunrise=False, already=False,
                    at=None, reason=reason or "unknown")
    if reason.startswith("already"):
        return dict(out, reached=reached, before_sunrise=True, already=True,
                    at="now", reason=reason)
    # No sunrise to measure against is the overnight report's old answer:
    # the time stands.
    if not sunrise or reached <= sunrise:
        return dict(out, reached=reached, before_sunrise=True, already=False,
                    at=history.clock(reached, cfg), reason=reason or None)
    return dict(out, reached=None, before_sunrise=False, already=False, at=None,
                after_sunrise_ts=reached,
                reason=f"not reached before sunrise ({out['sunrise']})")


def tonight_projection(cfg, projection, ref_ts):
    """What the model is handed as `projected_52v`: tonight's crossing only.

    The walk's own fields, relabelled, with `reached`/`at` replaced by the
    sunrise-bounded answer and `before_sunrise` saying which it was. In
    daylight there is no crossing to hand over at all (`before_sunrise` None),
    unless the pack is already at the target.
    """
    out = relabel_projection(projection or {})
    c = tonight_crossing(cfg, projection, ref_ts)
    for key in ("reached", "at", "hours"):
        out.pop(key, None)
    out["before_sunrise"] = c["before_sunrise"]
    out["next_sunrise"] = c["sunrise"]
    if c["daylight"] and not c["already"]:
        out["before_sunrise"] = None
        out["reason"] = ("not projected in daylight: the walk credits no solar "
                         "surplus, so it cannot say where today's sun leaves "
                         "the pack; see tonight.verdict")
    elif c["before_sunrise"]:
        out["reached"] = c["reached"]
        out["at"] = c["at"]
        out["hours"] = round(max(0, c["reached"] - ref_ts) / 3600.0, 2)
    else:
        out["reason"] = c["reason"]
    return out


def _not_final(cfg, now, left, shortfall):
    """What the verdict adds while the top-up rule has yet to decide, or "".

    Before dawn tonight's window has been and gone, even though today's still
    lies ahead on the clock. `left` of None is a forecast or solar model that
    cannot say, not an absence of sun. With no shortfall there is nothing for the
    sun to shrink, so only the rule is left to mention.
    """
    st = sunmod.times(cfg, history.local_day(now, cfg))
    if not st or now < st[0]:
        return ""
    opens = policymod.window_opens(cfg, {"now": now, "sunset_ts": st[1]})
    if not opens or now >= opens:
        return ""
    decides = f"the top-up rule decides at {history.clock(opens, cfg)}."
    if shortfall and now <= st[1] and left != 0:
        return (" Not final: solar still to come will cover load and charge the "
                f"pack, so this will likely shrink; {decides}")
    return f" Not final: {decides}"


# Whether a reply already carries the verdict's "Not final" sentence, in the words
# it might put it in. A time on its own is not enough: "a generator starts at 9 pm"
# is not that caveat.
NOT_FINAL_RE = re.compile(
    r"\bnot\s+(?:yet\s+)?(?:the\s+)?final\b|\bshrink|\bstill\s+to\s+come\b|"
    r"\bdecid(?:es?|ed)\b[^.]{0,40}\b\d{1,2}(?::\d\d)?\s*[ap]\.?m\b|"
    r"\bno\s+es\s+(?:\w+\s+)?definitiv|\bprovisional|"
    r"\bdecide\b[^.]{0,40}\b\d{1,2}(?::\d\d)?\s*[ap]\.?\s?m\b", re.IGNORECASE)
NOT_FINAL_ES = "No es definitivo: la regla de recarga decide a las {when}."
NOT_FINAL_SOLAR_ES = ("No es definitivo: la energía solar que aún falta cubrirá el "
                      "consumo y cargará la batería, así que esto probablemente se "
                      "reducirá; la regla de recarga decide a las {when}.")


def _not_final_sentence(verdict, lang):
    """The verdict's "Not final" sentence, in the language of the reply."""
    sentence = verdict[verdict.index("Not final"):]
    if lang != "es":
        return sentence
    when = re.search(r"decides at (.+?)\.?$", sentence).group(1)
    template = NOT_FINAL_SOLAR_ES if "shrink" in sentence else NOT_FINAL_ES
    return template.format(when=when)


def with_not_final(reply, calls, lang=None):
    """The reply, with the verdict's "Not final" sentence if it left that out.

    Telling the model to quote the verdict in full did not work: on the morning
    of 2026-11-06 it gave a 4.4 kWh shortfall as settled, with the sun up and the
    sentence in the result it had just read. So the sentence is Python's to add.
    The last forecast is the one the reply was written from.
    """
    forecasts = [r for name, _, r in calls if name == "get_load_forecast"]
    night = forecasts[-1].get("tonight") if forecasts and isinstance(forecasts[-1], dict) else None
    verdict = (night or {}).get("verdict") or ""
    if "Not final" not in verdict or NOT_FINAL_RE.search(reply):
        return reply
    log.info("the reply left out the verdict's caveat; adding it")
    return f"{reply} {_not_final_sentence(verdict, lang)}"


def tonight_energy(model, cfg, now, floor_v=52.0):
    """What the pack holds against what the night will take, already compared.

    overnight_deficit is the one the top-up rule decides on, so this and the
    plan cannot disagree. The subtraction is here so the model never does it.

    In daylight expected_draw already nets each hour's solar against the load,
    but gives no credit for the surplus that charges the pack, so the figure
    can shrink as the day goes on. The verdict says so and does not quote the
    remaining solar: added to the pack and set against that draw, it would
    count the same sun twice. Before dawn remaining_solar_wh counts the coming
    day, which is past the sunrise this figure runs to, so the field is 0.
    """
    left = model.remaining_solar_wh(now=now) if sunmod.daylight(cfg, now) else 0
    solar = {"remaining_solar_today_wh": left, "remaining_solar_today_kwh": _kwh(left)}
    until = sunmod.next_sunrise(cfg, now=now)
    d = model.overnight_deficit(until, floor_v=floor_v, now=now)
    if d.get("deficit_wh") is None:
        reason = d.get("reason") or "unknown"
        return {"shortfall_wh": None, "shortfall_kwh": None, "reason": reason, **solar,
                "verdict": f"Cannot say whether there is a shortfall: {reason}."}
    available, draw = d["available_wh"], d["needed_wh"]
    shortfall = max(0, round(draw - available))
    holds = (f"the pack holds {_kwh(available):.1f} kWh above {floor_v:.1f} V and "
             f"about {_kwh(draw):.1f} kWh is expected out of it by sunrise")
    verdict = (f"Shortfall of {_kwh(shortfall):.1f} kWh: {holds}."
               if shortfall else f"No shortfall: {holds}.")
    return {"until_sunrise_hours": d.get("hours"),
            "available_above_start_wh": available,
            "available_above_start_kwh": _kwh(available),
            "expected_draw_wh": draw, "expected_draw_kwh": _kwh(draw),
            "shortfall_wh": shortfall, "shortfall_kwh": _kwh(shortfall),
            **solar, "verdict": verdict + _not_final(cfg, now, left, shortfall)}


class Tools:
    """Dispatch table for the model.

    `guard` must expose check(**kwargs) -> (allowed: bool, reason: str).
    Passing None refuses every write, which is the safe default.
    """

    def __init__(self, conn, cfg, guard=None, dry_run=False, policy=None):
        self._conn = conn
        self.cfg = cfg
        self.guard = guard
        self.dry_run = dry_run
        # This tick's POLICY evaluation, so the guard can tell a rule-driven
        # change from a drift back to config defaults. None outside a tick.
        self.policy = policy
        self.model = loadmodel.LoadModel(conn, cfg)
        self.calls = []
        # Writes the guard turned down this tick. A refusal makes anything the
        # model then says about changing the thresholds untrue.
        self.refusals = []

    @property
    def conn(self):
        return history.resolve(self._conn)

    # --- read ---------------------------------------------------------------

    @staticmethod
    def _house_load(data, gen_running):
        """(watts, note). The note is the point.

        `load_w` has three ways of not being the house's draw and they all
        used to look alike. On 2026-09-03 the agent reported "no load is
        being drawn" while the Kubota was running and the field was None.
        None is not zero, zero is not always the house, and neither is a
        reading nobody should quote without the sentence beside it.
        """
        ac1, ac2 = data.get("acPower1"), data.get("acPower2")
        if gen_running:
            return None, ("not measurable right now: a generator is feeding "
                          "the inverters, so their AC output is the "
                          "generator's, not the house's. This is not zero "
                          "load - say the house draw cannot be read while a "
                          "generator is running.")
        if ac1 is None and ac2 is None:
            return None, ("not reported in this poll. Say it is not "
                          "reported; do not read it as no load.")
        total = (ac1 or 0) + (ac2 or 0)
        if total == 0:
            return 0, ("the inverters reported 0 W. They read zero for a few "
                       "seconds during an AC transfer, so this is as likely "
                       "to be the reading as the house. Do not state that "
                       "nothing is being drawn on one poll of it.")
        return total, None

    def _usable(self, data):
        try:
            return usablemod.current(self.conn, self.cfg,
                                     monitor_soc=data.get("battSocBM"))
        except Exception as e:                       # noqa: BLE001
            log.warning("could not compute the usable battery figure: %s", e)
            return None

    @staticmethod
    def _usable_fields(u):
        """The battery percentage as the owner reads it, in both languages."""
        u = u or {}
        return {
            "battery_line": usablemod.phrase(u, "en"),
            "battery_line_es": usablemod.phrase(u, "es"),
            "usable_pct": u.get("usable_pct"),
            "usable_uncertain": u.get("uncertain"),
            "usable_uncertain_reason": u.get("uncertain_reason"),
            "ah_above_floor": u.get("ah_above_floor"),
            "window_ah": u.get("window_ah"),
            "monitor_soc_pct": u.get("monitor_soc_pct"),
            "battery_pct_note": (
                "Quote battery_line (battery_line_es in Spanish) exactly when "
                "asked how full the battery is. usable_pct is the agent's own "
                "amp-hour count from 0 % at 52.0 V to 100 % at the tapered "
                "top; monitor_soc_pct is the Battery Monitor's 1800 Ah scale. "
                "Both are display only: what the pack holds for a decision is "
                "watt-hours between two voltages."),
        }

    def get_status(self):
        data = history.fetch_data(self.cfg)
        live = history.fetch_config(self.cfg)
        solar = sum(data.get(k) or 0 for k in
                    ("mppt80PVPower", "southArrayPVPower", "westArrayPVPower"))
        gen_running = (data.get("mep803aAction") == history.GEN_RUNNING
                       or data.get("kubotaAction") == history.GEN_RUNNING)
        load_w, load_note = self._house_load(data, gen_running)
        gen_status = {}
        for gen, act_key, reason_key, origin_key in (
                ("mep", "mep803aAction", "mepOnReason", "mep803aStartOrigin"),
                ("kubota", "kubotaAction", "kubotaOnReason", "kubotaStartOrigin")):
            running = data.get(act_key) == history.GEN_RUNNING
            # The AGS's answer, and the only answer. Where the register did
            # not reach /data the field says so rather than going quiet: a
            # missing reason is a fact, and it is not the same fact as a
            # generator nobody started.
            gen_status[gen] = {
                "run_reason": data.get(reason_key),
                "run_reason_note": (
                    None if data.get(reason_key) else
                    "not recorded: the AGS's Generator On Reason did not "
                    "reach this poll. Say the reason is not recorded. Never "
                    "infer one from voltage or from the thresholds.")}
            if running:
                run = history.current_run(self.conn, gen)
                if run:
                    gen_status[gen]["started_at"] = history.stamp(
                        run["started_at"], self.cfg)
                    gen_status[gen]["running_minutes"] = run["running_minutes"]
                    if run["truncated"]:
                        gen_status[gen]["running_minutes_note"] = (
                            "at least: the run began before the samples "
                            "this looked back through")
                    if run["on_reason"] and not gen_status[gen]["run_reason"]:
                        gen_status[gen]["run_reason"] = run["on_reason"]
                        gen_status[gen]["run_reason_note"] = (
                            "from the sample at the minute it started, not "
                            "from this poll")
            # Mode=On reads manual_on whoever wrote it, and the Pi5's voltage
            # loop writes it too. A dashboard restart loses /data's origin, so
            # the samples from this run can still supply it.
            origin = data.get(origin_key) or (run.get("start_origin") if running and run else None)
            if origin:
                gen_status[gen]["start_origin"] = origin
            if origin == "auto" and gen_status[gen]["run_reason"] == history.REASON_MANUAL:
                gen_status[gen]["run_reason"] = AUTO_START_REASON
                gen_status[gen]["run_reason_note"] = (
                    "the dashboard started it because the pack reached the start "
                    "voltage. The AGS reports manual_on for this kind of start. "
                    "Nobody turned it on.")
        u = self._usable(data)
        return {
            "voltage": data.get("batteryVoltage"),
            **self._usable_fields(u),
            "battery_w": data.get("battPower"),
            "battery_a": data.get("battCurrent"),
            "battery_monitor_online": data.get("battMonitorOnline"),
            "ah_remaining": data.get("battAhRemaining"),
            "minutes_to_discharge": data.get("battMinToDischarge"),
            "solar_w": solar,
            "solar_by_array_w": {
                "mppt80": data.get("mppt80PVPower"),
                "south": data.get("southArrayPVPower"),
                "west": data.get("westArrayPVPower")},
            # AC output is house load only when no generator is feeding the inverters.
            "load_w": load_w,
            "load_w_note": load_note,
            "generator_running": gen_running,
            "mep": {"running": data.get("mep803aAction") == history.GEN_RUNNING,
                    "mode": data.get("mep803aMode"),
                    "ags_online": data.get("mepAgsOnline"),
                    "start_v": live["mep803a"]["startVoltage"],
                    "stop_v": live["mep803a"]["stopVoltage"],
                    "max_runtime_min": live["mep803a"]["maxRuntime"],
                    **gen_status["mep"]},
            "kubota": {"running": data.get("kubotaAction") == history.GEN_RUNNING,
                       "mode": data.get("kubotaMode"),
                       "ags_online": data.get("kubotaAgsOnline"),
                       "start_v": live["kubota"]["startVoltage"],
                       "stop_v": live["kubota"]["stopVoltage"],
                       "max_runtime_min": live["kubota"]["maxRuntime"],
                       **gen_status["kubota"]},
            "auto_gen_enabled": data.get("autoGenEnabled"),
            "poll_errors": data.get("pollErrors"),
            "last_update": data.get("lastUpdate"),
        }

    def get_history(self, hours=24, window=None):
        """A trailing window of `hours`, or a window the owner named.

        `window` wins when both arrive: "overnight" is a span with a sunset
        at one end, and no number of trailing hours is that span.
        """
        if window:
            since, until, label = sunmod.window_span(self.cfg, window,
                                                     int(time.time()))
            if since is None:
                return {"error": label, "windows": list(sunmod.WINDOWS)}
            out = history.summary(self.conn, since=since, until=until,
                                  cfg=self.cfg)
            out["window"] = window
            out["window_label"] = label
            out["window_note"] = (
                f"This is {label} - state that span in the answer. It is not "
                f"the last {out['hours']:.0f} hours and must not be called "
                f"a day's figure.")
            if label.startswith("overnight"):
                out["window_note"] += (" This night so far, not last night; "
                                       "for last night use window='last_night'.")
            hours = out["hours"]
        else:
            hours = max(1, min(int(hours), 720))
            out = history.summary(self.conn, hours, cfg=self.cfg)
            out["window"] = None
            out["window_note"] = (
                f"A trailing {hours}-hour window ending now. This is NOT "
                f"overnight and NOT a calendar day; for those pass "
                f"window='overnight', 'last_night', 'today' or 'yesterday'.")
        today = history.local_day(int(time.time()), self.cfg)
        row = self.conn.execute("SELECT * FROM daily WHERE day=?", (today,)).fetchone()
        if row:
            out["today"] = {"solar_wh": row["solar_wh"], "load_wh": row["load_wh"],
                            "solar_kwh": _kwh(row["solar_wh"]),
                            "load_kwh": _kwh(row["load_wh"]),
                            "peak_v": row["peak_v"], "min_v": row["min_v"],
                            "mep_minutes": row["mep_minutes"],
                            "kub_minutes": row["kub_minutes"]}
        check = counters.cross_check(self.conn, self.cfg)
        if check:
            out["counter_cross_check"] = check
        return out

    def get_load_forecast(self, hours):
        hours = max(1, min(int(hours), 48))
        out = self.model.load_forecast(hours)
        out["total_kwh"] = _kwh(out.get("total_wh"))
        now = int(time.time())
        out["projected_52v"] = tonight_projection(
            self.cfg, self.model.project_voltage(52.0, now=now), now)
        out["tonight"] = tonight_energy(self.model, self.cfg, now)
        drawdown = self.model.overnight_drawdown()
        if drawdown:
            out["overnight_drawdown"] = dict(drawdown, kwh=_kwh(drawdown.get("wh")))
        return out

    def fuel_totals(self, now=None):
        """Hours and gallons per generator, today and month to date.

        Summed here and handed over as named numbers. The model is never
        asked to add up a list of rows: it has invented a voltage from a
        prompt before now, and arithmetic over twenty rows is exactly the
        kind of thing it will do confidently and wrongly. Every figure below
        is Python's.

        `fuel_*_unpriced_runs` is how many runs in that window had no fuel
        figure, so a total that is short says so instead of reading as the
        whole truth.
        """
        now = int(now or time.time())
        tz = history.tzinfo(self.cfg)
        t = datetime.fromtimestamp(now, tz)
        day_start = int(t.replace(hour=0, minute=0, second=0,
                                  microsecond=0).timestamp())
        month_start = int(t.replace(day=1, hour=0, minute=0, second=0,
                                    microsecond=0).timestamp())
        prev_end = month_start - 1
        prev_start = int(datetime.fromtimestamp(prev_end, tz).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
        windows = (("today", day_start, now), ("mtd", month_start, now),
                   ("last_month", prev_start, prev_end))
        out = {}
        for gen in history.GENS:
            row = {}
            for label, since, until in windows:
                r = self.conn.execute(
                    "SELECT COUNT(*) runs, COALESCE(SUM(duration_min), 0) mins, "
                    "       SUM(fuel_gal) gal, "
                    "       SUM(fuel_gal IS NULL) unpriced, "
                    "       COALESCE(SUM(CASE WHEN kind='exercise' "
                    "                    THEN duration_min END), 0) ex_mins, "
                    "       COALESCE(SUM(CASE WHEN kind='exercise' "
                    "                    THEN fuel_gal END), 0) ex_gal "
                    "FROM gen_runs WHERE gen=? "
                    "AND start_ts >= ? AND start_ts <= ?",
                    (gen, since, until)).fetchone()
                runs, gal = int(r["runs"] or 0), r["gal"]
                # A window with no runs burned nothing, and nothing is 0.0.
                # None is reserved for the one case where it means something:
                # runs happened and not one of them could be priced.
                if runs == 0:
                    gal = 0.0
                row[f"runs_{label}"] = runs
                row[f"hours_{label}"] = round((r["mins"] or 0) / 60.0, 2)
                row[f"fuel_{label}_gal"] = (round(gal, 2)
                                            if gal is not None else None)
                row[f"fuel_{label}_unpriced_runs"] = int(r["unpriced"] or 0)
                if r["ex_mins"]:
                    row[f"exercise_hours_{label}"] = round(r["ex_mins"] / 60.0, 2)
                    row[f"exercise_fuel_{label}_gal"] = round(r["ex_gal"], 2)
                c = fuelmod.cost(self.cfg, gal)
                if c is not None:
                    row[f"fuel_{label}_cost"] = c
            out[gen] = row
        out["summary"] = self._fuel_summary(out, t, tz, prev_end)
        out["note"] = ("Gallons are modelled from published consumption "
                       "curves, not metered: each generator's curve read at "
                       "the gross output the run actually delivered, with a "
                       "minute both engines were running split between them "
                       "by their learned solo rates. Hours and gallons count "
                       "every run, exercise included; any exercise_ field is "
                       "that share. Quote the summary as it stands and say "
                       "modelled.")
        return out

    def fuel_window(self, runs, days):
        """Hours and gallons for the days asked about, per generator and in all.

        `fuel` is today and month to date. Asked about this week on 2026-11-04,
        both models quoted the month's gallons as the week's, because no week's
        figure existed to quote.
        """
        def tally(rows):
            priced = [r["fuel_gal"] for r in rows if r["fuel_gal"] is not None]
            drill = [r for r in rows if r["kind"] == "exercise"]
            return {"runs": len(rows),
                    "hours": round(sum(r["duration_min"] or 0 for r in rows) / 60.0, 1),
                    # None only when runs happened and none could be priced.
                    "fuel_gal": (round(sum(priced), 2) if priced or not rows else None),
                    "unpriced_runs": len(rows) - len(priced),
                    "exercise_runs": len(drill),
                    "exercise_hours": round(sum(r["duration_min"] or 0 for r in drill) / 60.0, 1),
                    "exercise_fuel_gal": round(sum(r["fuel_gal"] or 0 for r in drill), 2)}

        def clause(label, row):
            gal = row["fuel_gal"]
            return (f"{label} {row['hours']:.1f} h / "
                    + (f"{gal:.2f} gal" if gal is not None else "no fuel figure"))

        out = {g: tally([r for r in runs if r["gen"] == g]) for g in history.GENS}
        out["total"] = tally(runs)
        short = out["total"]["unpriced_runs"]
        whole = out["total"]
        drill = (f", of which exercise {whole['exercise_hours']:.1f} h / "
                 f"{whole['exercise_fuel_gal']:.2f} gal" if whole["exercise_runs"] else "")
        out["summary"] = (
            f"Last {days} day{'s' if days != 1 else ''}: "
            + ", ".join(clause(g, out[g]) for g in sorted(history.GENS))
            + f"; {clause('total', whole)}{drill}. Gallons are modelled, not metered"
            + (f"; {short} run{'s' if short != 1 else ''} had no fuel figure."
               if short else "."))
        return out

    def _fuel_summary(self, per_gen, t, tz, prev_end):
        """One sentence a person can read, built here rather than by the model.

        Early in a month "no runs this month" is true and useless on its own,
        so the month before is in the same breath.
        """
        def clause(label):
            parts = []
            for gen in sorted(g for g in per_gen if g in history.GENS):
                row = per_gen[gen]
                if not row[f"runs_{label}"]:
                    continue
                gal = row[f"fuel_{label}_gal"]
                parts.append(f"{gen} {row[f'hours_{label}']:.1f} h"
                             + (f" / {gal:.2f} gal" if gal is not None
                                else " / no fuel figure"))
            return ", ".join(parts) if parts else "no generator runs"

        this_month = t.strftime("%B")
        last_month = datetime.fromtimestamp(prev_end, tz).strftime("%B")
        return (f"{this_month} so far: {clause('mtd')}. "
                f"{last_month}: {clause('last_month')}.")

    def get_monthly_summary(self, months=monthlymod.COMPACT_MONTHS,
                            detail=False, month=None):
        """Every calendar month, and which months stand out. All in Python."""
        return monthlymod.monthly_summary(self.conn, self.cfg,
                                          months=int(months),
                                          detail=bool(detail),
                                          month=month)

    def battery_health(self):
        """Longevity, from what the pack has done. All computed in Python."""
        return healthmod.battery_health(self.conn, self.cfg)

    def _run_periods(self, runs, monthly):
        """Hours per generator and gallons for each week or month that had runs."""
        periods = {}
        for r in runs:
            t = history.local(r["start_ts"], self.cfg)
            label = (t.strftime("%Y-%m") if monthly
                     else (t.date() - timedelta(days=t.weekday())).isoformat())
            periods.setdefault(label, []).append(r)
        out = []
        for label, rows in periods.items():
            row = {"period": label}
            for gen in sorted(history.GENS):
                row[f"{gen}_hours"] = round(sum(r["duration_min"] or 0 for r in rows
                                                if r["gen"] == gen) / 60.0, 1)
            row["gal"] = round(sum(r["fuel_gal"] or 0 for r in rows), 1)
            out.append(row)
        return out

    def get_gen_runtime(self, days):
        days = max(1, min(int(days), 365))
        runs = history.gen_runs(self.conn, days, include_exercise=True)
        totals = {}
        for r in runs:
            t = totals.setdefault(r["gen"], {"minutes": 0.0, "runs": 0,
                                             "exercise_minutes": 0.0, "exercise_runs": 0})
            t["minutes"] += r["duration_min"] or 0
            t["runs"] += 1
            if r["kind"] == "exercise":
                t["exercise_minutes"] += r["duration_min"] or 0
                t["exercise_runs"] += 1
        now = int(time.time())
        today = history.local_day(now, self.cfg)
        yesterday = history.local_day(now - 86400, self.cfg)

        def day_of(ts):
            day = history.local_day(ts, self.cfg)
            return ("today" if day == today else
                    "yesterday" if day == yesterday else day)

        def row(r):
            return {"gen": r["gen"],
                    "day": day_of(r["start_ts"]),
                    "start": history.stamp(r["start_ts"], self.cfg),
                    "minutes": r["duration_min"],
                    "start_v": r["start_v"], "stop_v": r["stop_v"],
                    "amps_into_pack": (round(r["rate_a"], 1)
                                       if r["rate_a"] is not None else None),
                    "house_load_w": (round(r["load_w"])
                                     if r["load_w"] is not None else None),
                    "fuel_gal": r["fuel_gal"],
                    "gross_w": (round(r["gross_w"])
                                if r["gross_w"] is not None else None),
                    "gross_attributed_w": (round(r["gross_attr_w"])
                                           if r["gross_attr_w"] is not None
                                           else None),
                    "observed_v_per_h": (round(r["rate_v_per_h"], 2)
                                         if r["rate_v_per_h"] is not None
                                         else None),
                    "solo": bool(r["solo"]), "kind": r["kind"]}

        fuel = self.fuel_totals(now=now)
        listing = {"runs": [row(r) for r in runs]}
        if len(runs) > RUN_ROW_BUDGET:
            # The totals above cover every run whichever way the rows go. The
            # per-generator fuel rows go too: their sentence says the same.
            monthly = days > 90
            kept = runs[-RECENT_RUNS_KEPT:]
            listing = {
                "runs": [row(r) for r in kept],
                "runs_summarised": (
                    f"Only the latest {len(kept)} of {len(runs)} runs are listed, "
                    "because every row would not fit the model's context; an "
                    "older day missing from them may still have had a run. "
                    f"run_periods has hours and modelled gallons per "
                    f"{'month' if monthly else 'week'}, for all the runs. Totals "
                    "and fuel_window cover all the runs."),
                "run_periods": self._run_periods(runs, monthly)}
            fuel = {"summary": fuel["summary"]}
        return {
            "days": days,
            "as_of": history.stamp(now, self.cfg),
            "today": today, "yesterday": yesterday,
            "totals": {g: {**t, "minutes": round(t["minutes"], 1),
                           "exercise_minutes": round(t["exercise_minutes"], 1)}
                       for g, t in totals.items()},
            "fuel_window": self.fuel_window(runs, days),
            "fuel": fuel,
            "generators_with_no_runs": sorted(set(history.GENS) - set(totals)),
            "charge_rates": self.model.charge_rates(),
            **listing,
            "note": "Every run carries the day it began on. If the question "
                    "assumes a run on a day these rows do not show, say so and "
                    "give the days the runs were on; do not answer as though "
                    "the assumption were true. Exercise runs have kind "
                    "\"exercise\": `minutes`, `runs` and fuel count them, the "
                    "exercise_ fields are their share, and charge_rates leave "
                    "them out. A charge rate is amps into the pack; "
                    "observed_v_per_h is the terminal voltage under that house "
                    "load, not a generator's rate. Do not plan from it.",
        }

    def get_voltage_at(self, timestamp):
        """What the pack was doing at one moment, from the nearest sample.

        A window's minimum is not a reading at a time. Asked what the voltage
        was at 2:47 am, a model with only get_history reached for the
        24-hour minimum and presented it as the answer, 1.4 V out and six
        hours adrift. This is the only tool that answers the question, and it
        says no rather than approximating when it cannot.
        """
        when, why = parse_when(timestamp, self.cfg)
        if when is None:
            # Worth seeing: a timestamp the parser cannot read is a question
            # the owner asked and did not get an answer to.
            log.warning("get_voltage_at could not read timestamp %r: %s",
                        timestamp, why)
            return {"error": why}
        row = self.conn.execute(
            "SELECT * FROM samples "
            "WHERE ts BETWEEN ? AND ? ORDER BY ABS(ts - ?) LIMIT 1",
            (when - SAMPLE_WINDOW_SECONDS, when + SAMPLE_WINDOW_SECONDS,
             when)).fetchone()
        asked = history.stamp(when, self.cfg)
        if row is None:
            near = self.conn.execute(
                "SELECT ts FROM samples ORDER BY ABS(ts - ?) LIMIT 1",
                (when,)).fetchone()
            return {"error": f"no sample within "
                             f"{SAMPLE_WINDOW_SECONDS // 60} minutes of {asked}",
                    "asked_for": asked,
                    "nearest_sample": (history.stamp(near["ts"], self.cfg)
                                       if near else None)}
        running = (row["mep_action"] == history.GEN_RUNNING
                   or row["kub_action"] == history.GEN_RUNNING)
        return {
            "asked_for": asked,
            "sample_at": history.stamp(row["ts"], self.cfg),
            "seconds_from_asked": abs(row["ts"] - when),
            "voltage": row["battery_v"],
            "soc_pct_note": "not reported: the Battery Monitor's state of charge scale is unreliable and nothing may be quoted from it. What the pack holds is watt-hours between two voltages; how it is ageing is the battery_health tool.",
            "battery_w": row["batt_power"], "battery_a": row["batt_current"],
            "load_w": (None if running
                       else (row["ac_power1"] or 0) + (row["ac_power2"] or 0)),
            "generator_running": running,
            "mep_running": row["mep_action"] == history.GEN_RUNNING,
            "kubota_running": row["kub_action"] == history.GEN_RUNNING,
        }

    def get_weather(self):
        """The forecast, with the coming daylight named by its date.

        `next_daylight` is the day the sun next comes up on: tomorrow in the
        evening, today between midnight and sunrise, tomorrow again once the
        sun is up. `tomorrow` is the same dict under its old name, for one
        release. The calendar day after now is not always the day the night
        in progress is charging for.
        """
        out = weather.summary(self.cfg)
        for key in ("today", "next_daylight"):
            w = out.get(key)
            if not w:
                continue
            day = (out.get("next_daylight_date") if key == "next_daylight"
                   else out.get("today_date"))
            est = self.model.estimate_solar_wh(weather.cloud_of(w), day=day)
            w["estimated_solar_wh"] = est["wh"] if est else None
            w["clear_day_wh"] = est["clear_day_wh"] if est else None
            w["estimated_solar_kwh"] = _kwh(w["estimated_solar_wh"])
            w["clear_day_kwh"] = _kwh(w["clear_day_wh"])
        return out

    def get_system_specs(self):
        """The manifest. What the hardware is, from the one file that says so."""
        return systemmod.load()

    def get_mppt_detail(self):
        """Each controller on its own: what it is making now, and today."""
        data = history.fetch_data(self.cfg)
        manifest = systemmod.load()
        today = history.local_day(int(time.time()), self.cfg)
        out = []
        for a in manifest["arrays"]["controllers"]:
            key = a["data_key"].replace("PVPower", "")
            row = {"name": a["name"], "slave": a["slave"],
                   "controller": a["controller"],
                   "watts": data.get(a["data_key"]),
                   "pv_volts": data.get(key + "PVVoltage"),
                   "pv_amps": data.get(key + "PVCurrent"),
                   "charge_status": data.get(key + "ChargeStatus"),
                   "observed_peak_w": a.get("observed_peak_w")}
            for period in ("today", "month"):
                c = self.conn.execute(
                    "SELECT kwh FROM counters WHERE device=? AND counter=? "
                    "AND period=? ORDER BY ts DESC LIMIT 1",
                    (a["name"], "energy_from_pv", period)).fetchone()
                row[f"kwh_{period}"] = c["kwh"] if c else None
            out.append(row)
        return {"as_of": history.stamp(int(time.time()), self.cfg),
                "day": today, "controllers": out,
                "total_w": sum(r["watts"] or 0 for r in out),
                "total_kwh_today": round(sum(r["kwh_today"] or 0 for r in out), 3),
                "note": "kWh come from the controllers' own energy counters, "
                        "read over Modbus; watts are the live reading."}

    def get_battery_detail(self):
        """The Battery Monitor in full, and what the agent has learned of the pack."""
        data = history.fetch_data(self.cfg)
        b = systemmod.load()["battery"]
        curve = self.model.soc_curve_status()
        return {
            "as_of": history.stamp(int(time.time()), self.cfg),
            "monitor": {"model": b["monitor"]["model"],
                        "slave": b["monitor"]["slave"],
                        "online": data.get("battMonitorOnline")},
            "voltage": data.get("batteryVoltage"),
            **self._usable_fields(self._usable(data)),
            "usable_detail": self._usable(data),
            "ah_remaining": data.get("battAhRemaining"),
            "minutes_to_discharge": data.get("battMinToDischarge"),
            "net_current_a": data.get("battCurrent"),
            "net_power_w": data.get("battPower"),
            "temperature_c": None,
            "temperature_note": "the Battery Monitor publishes no temperature "
                                "over Modbus; there is no cell or pack "
                                "temperature to report",
            "nominal": {"capacity_kwh": b["capacity_kwh_nominal"],
                        "capacity_ah": b["capacity_ah_nominal"],
                        "chemistry": b["chemistry"],
                        "configuration": b["configuration"]},
            "learned": {"capacity_wh": self.model.capacity_wh(),
                        "capacity_kwh": _kwh(self.model.capacity_wh()),
                        "capacity_ah": self.model.capacity_ah(),
                        "curve_points": curve["points"],
                        "curve_volts": [curve["volts_low"], curve["volts_high"]],
                        "soc_at_start_threshold": curve["soc_at_start_threshold"]},
            "limits": {"floor_v": b["floor_v"], "ceiling_v": b["ceiling_v"],
                       "full_v": b["full_v"]},
        }

    def get_guard_state(self):
        """What the guard will permit right now, and what it will not."""
        if self.guard is None:
            return {"error": "no guard is attached"}
        now = int(time.time())
        g = self.guard
        gate = self.model.learning_status(now=now)
        last_write = g.state.get("last_write_ts") or 0
        since = now - last_write if last_write else None
        daylight = g._daylight(now)
        return {
            "as_of": history.stamp(now, self.cfg),
            "hard_limits": {"start_floor_v": guardmod.HARD_START_FLOOR,
                            "stop_ceiling_v": guardmod.HARD_STOP_CEILING,
                            "note": "code constants; no rule or config widens them"},
            "baseline": g.baseline(),
            "owner_baseline": g.owner_baseline(),
            "intended": g.intended(),
            "raised_starts": g.raised_starts(),
            "rate_limit": {
                "seconds": guardmod.RATE_LIMIT_SECONDS,
                "last_write": (history.stamp(last_write, self.cfg)
                               if last_write else None),
                "minutes_since": round(since / 60) if since is not None else None,
                "in_force": bool(last_write and since < guardmod.RATE_LIMIT_SECONDS),
                "note": "a write that only moves values back toward the "
                        "baseline is exempt"},
            "daylight_hold": {
                "in_daylight": bool(daylight),
                "sunrise": history.clock(daylight[0], self.cfg) if daylight else None,
                "sunset": history.clock(daylight[1], self.cfg) if daylight else None,
                "note": "while the sun is up no write may raise a start above "
                        "the baseline"},
            "owner_stand_down": {
                "until": (history.stamp(g.state["override_until"], self.cfg)
                          if now < g.state.get("override_until", 0) else None)},
            "learning_gate": gate,
        }

    def get_recent_actions(self, n):
        """The audit log: every write attempted, and what the guard said."""
        n = max(1, min(int(n), RECENT_ACTIONS_MAX))
        rows = history.recent_actions(self.conn, limit=n)
        return {"count": len(rows),
                "actions": [self._action_entry(r) for r in rows]}

    def _action_entry(self, r):
        """One audit row, in what an answer needs.

        `args` was half of every entry, as JSON inside JSON. Its reason stays:
        the guard's on a permitted write is the one word "permitted", so the
        proposal's is the only account of why. A policy miss files its values
        under `proposal`, and its own reason already says what the rule was.
        """
        try:
            args = json.loads(r["args"] or "{}")
        except ValueError:
            args = {}
        source = args.get("proposal") or args
        entry = {"at": history.stamp(r["ts"], self.cfg), "tool": r["tool"],
                 "result": r["result"], "reason": r["reason"]}
        values = {k: source[k] for k in THRESHOLD_FIELDS if k in source}
        if values:
            entry["values"] = values
        if args.get("reason"):
            entry["proposed_because"] = args["reason"]
        return entry

    def get_ac_diag(self):
        r = requests.get(self.cfg["dashboard_url"] + "/acdiag", timeout=15)
        r.raise_for_status()
        return r.json()

    def send_telegram(self, text):
        """Send the model's message - unless it would be narrating a write.

        At 12:17 am the model told the owner "Adjusted generator thresholds to
        52.0/54.5" after the guard had refused exactly that write. Nothing had
        been adjusted. A message is the model's to compose only while it is
        not describing a change: what changed is announced by the write
        itself, and what did not is announced here, in Python's words.
        """
        if self.refusals:
            loud = [r for r in self.refusals if not r.get("quiet")]
            if not loud:
                # Four of these in forty minutes on 2026-12-23, each saying
                # only how long ago the last write was.
                log.info("a write was refused this tick for a reason the "
                         "owner need not hear; nothing sent")
                return {"sent": False,
                        "reason": "nothing changed, so nothing was sent"}
            text = refusal_message(loud)
            log.warning("a write was refused this tick; sending the refusal "
                        "rather than the model's message")
        # The model's words are text, not markup.
        if self.dry_run:
            return {"sent": False, "dry_run": True, "text": text}
        return {"sent": telegram.send(self.cfg, telegram.escape(text))}

    # --- write --------------------------------------------------------------

    def set_gen_thresholds(self, mep_start, mep_stop, kub_start, kub_stop, reason):
        args = {"mep_start": float(mep_start), "mep_stop": float(mep_stop),
                "kub_start": float(kub_start), "kub_stop": float(kub_stop),
                "reason": reason}
        if self.guard is None:
            return {"applied": False,
                    "reason": "no guard is attached, so no write is permitted"}
        values = {k: v for k, v in args.items() if k != "reason"}
        if self.policy is not None and not any(
                r.get("proposal") and policymod._same(values, r["proposal"])
                for r in policymod.firing(self.policy)):
            # A tick, and these are not the values of a rule that fires. At
            # 8:52 pm on 2026-12-23 the model put both stops back to 56.0
            # sixteen minutes after POLICY 3 had set them to 54.5: the rule
            # read "already 54.5" and so "not firing", the model took that
            # for the reason having passed, and the guard let a move toward
            # the baseline through unmetered. The rule fired again on the
            # next tick and the two took turns. Returning a threshold is
            # Python's housekeeping, which knows a satisfied rule from a
            # finished one; on a tick the model sets what a rule calls for.
            why = ("no rule that fires on this tick calls for these values; "
                   "thresholds return to the baseline by the agent's own "
                   "housekeeping, not by the model")
            log.warning("tick write refused: %s (%s)", why, values)
            self.refusals.append({"values": values, "reason": why,
                                  "quiet": True})
            return {"applied": False, "refused_by": "policy",
                    "would_set": values, "reason": why}
        allowed, why = self.guard.check(policy=self.policy, **args)
        decided = getattr(self.guard, "last_check", None) or {}
        # The guard may have kept part of the proposal and dropped the rest.
        write = decided.get("values") or values
        refused = decided.get("refused") or []
        if not allowed:
            # The values go back too: a refusal is the guard's decision, not a
            # failure to propose, and the plan record scores those separately.
            # Waiting out the hour is not news: the write is tried again
            # on the next tick and announces itself when it is made.
            self.refusals.append({"values": values, "reason": why,
                                  "quiet": "at most one write per" in why})
            return {"applied": False, "refused_by": "guard",
                    "would_set": values, "reason": why}
        if self.dry_run:
            return {"applied": False, "dry_run": True,
                    "would_set": values, "reason": why}
        live = apply_thresholds(self.cfg, write["mep_start"], write["mep_stop"],
                                write["kub_start"], write["kub_stop"],
                                approval=self.guard.approval())
        applied = thresholds_from_config(live)
        self.guard.note_write(applied)
        # Every executed write tells the owner, in Python, with the values the
        # dashboard read back rather than the ones that were asked for. The
        # 04:10 write on the first live night sent nothing, because the model
        # was trusted to call send_telegram itself and did not.
        seen = getattr(self.guard, "last_seen", None) or {}
        notified = telegram.send(self.cfg, write_message(
            applied, reason, before=seen.get("thresholds"),
            voltage=seen.get("voltage"), refused=refused,
            default_start=self.cfg["default_start"],
            numbers=policymod.numbers_line(self.policy)))
        return {"applied": True, "now": applied, "reason": reason,
                "requested": values, "refused_parts": refused,
                "notified": notified}

    # --- dispatch -----------------------------------------------------------

    def call(self, name, args):
        """Run one tool. Returns a JSON string for the model.

        Every call is journaled with the size of what it returned. Two
        reasons. Tool calls were not in the journal at all, so a tick could
        only be reconstructed from what the model said afterwards. And the
        size is the thing that broke: get_monthly_summary answered with
        17,630 characters, about 4,400 tokens, and on the KAMRUI's integrated
        GPU the answer carrying it went past the 180 s model timeout and the
        owner got "the agent is not answering". A payload has a cost and the
        cost belongs in the log where it can be seen growing.
        """
        fn = getattr(self, name, None)
        if fn is None or name not in READ_TOOLS | WRITE_TOOLS:
            return json.dumps({"error": f"no such tool: {name}"})
        try:
            result = fn(**args)
        except TypeError as e:
            result = {"error": f"bad arguments for {name}: {e}"}
        except requests.RequestException as e:
            result = {"error": f"{name} could not reach the dashboard: {e}"}
        except Exception as e:                      # noqa: BLE001 - never kill the tick
            log.exception("tool %s failed", name)
            result = {"error": f"{name} failed: {e}"}
        payload = json.dumps(result, default=str)
        self._journal(name, args, len(payload))
        if len(payload) > TOOL_RESULT_MAX_CHARS:
            log.warning("tool %s(%r) -> %d chars, over the %d limit; not sent to "
                        "the model", name, args, len(payload), TOOL_RESULT_MAX_CHARS)
            result = {"error": f"result too large ({len(payload)} chars); ask for "
                               "a shorter span or fewer entries",
                      "hint": f"{name} would not fit the model's context. Call it "
                              "again with narrower arguments, such as fewer days, "
                              "fewer months, one named month, or no detail."}
            payload = json.dumps(result)
        # What the model was shown, so nothing it never saw can source a figure.
        self.calls.append((name, args, result))
        return payload

    @staticmethod
    def _journal(name, args, size):
        shown = ", ".join(f"{k}={v!r}" for k, v in sorted((args or {}).items()))
        if size > TOOL_RESULT_WARN_CHARS:
            log.warning("tool %s(%s) -> %d chars, over the %d a slow model "
                        "should be asked to read", name, shown, size,
                        TOOL_RESULT_WARN_CHARS)
        else:
            log.info("tool %s(%s) -> %d chars", name, shown, size)
