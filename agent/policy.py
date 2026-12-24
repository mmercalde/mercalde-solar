"""The numeric POLICY rules, evaluated in Python.

The model reads POLICY as prose and decides. That leaves it free to read
"today's peak stayed below 57.0" and answer "no change" without ever doing the
comparison, which is what happened on the first live night: the plan record
projected 52 V at 03:08 with a peak of 55.0, and every tick still said "no
change".

So every rule whose condition is arithmetic is computed here, printed into the
plan record with its numbers, and handed to the model as a finding it must
either act on or overrule in writing. Three rules qualify:

  POLICY 3  raise both stops to 57.0 before a day forecast to deliver half
            a clear day's sun or less (a storm, a day under low cloud)
  POLICY 3  drop both stops to 54.5 when the run lands shortly before a clear
            sunrise (superseded by POLICY 4, whose 57.0 target is the point)
  POLICY 4  solo top-up to 57.0 when today's peak fell short and the pack is
            projected to 52 V before sunrise

Nothing here writes anything. A firing rule is a proposal with a reason;
guard.py still decides whether it may be applied.
"""

import math
import re
from datetime import timedelta

import fuel as fuelmod
import history
import sun as sunmod
import topup as topupmod

# Guard rule 1's separation lives in the manifest and reaches here through
# config, so a proposal is never born invalid and there is only one copy of
# the number.
# Thresholds are written to one decimal.
EPS = 0.05

# How the model says it has considered a rule and decided against it.
OVERRULE_RE = re.compile(r"overrul\w*\s*:?\s*policy\s*(\d+)", re.IGNORECASE)


def next_daylight(f):
    """(cloud %, the phrase that names the day it belongs to).

    The day a forecast for "tomorrow" is about depends on when you ask. At
    6:59 pm on 2026-09-03 tomorrow was the 4th; at 12:13 am, fourteen minutes
    later in the same night, the calendar said the 5th, and POLICY 3 raised
    both stops to 57.0 on the 5th's 99% cloud for a storm that was a day and
    a night away. The day the rules mean is the one the sun next comes up on,
    and every line that quotes it says which day that is.
    """
    cloud = f.get("next_daylight_cloud")
    if cloud is None:
        # The alias, for one release: a fact dict built before the rename.
        cloud = f.get("tomorrow_cloud")
    day = f.get("next_daylight_date")
    label = f.get("next_daylight_label") or (history.day_label(day) if day
                                             else None)
    return cloud, (f"next daylight ({label})" if label else "next daylight")


def next_daylight_phrase(f):
    return next_daylight(f)[1]


# Where the manifest does not say: half a clear day's sun or less is a bad day.
STORM_SUN_PCT = 50


def _sky(sun_pct, cloud):
    """The coming day's sky as the storm rule quotes it."""
    if sun_pct is None:
        return f"{cloud}% daylight cloud"
    tail = f" ({cloud}% cloud)" if cloud is not None else ""
    return f"forecast sun {sun_pct}% of a clear day{tail}"


def window_opens(cfg, f):
    """When today's top-up window opens, from `topup_earliest`.

    "sunset", "sunset-30" for half an hour before it, or a clock time like
    "20:00". The point of the window is that the day's solar goes into the
    pack first: a top-up is decided once production is finished and the
    shortfall is known, not at half past nine in the morning with eight hours
    of sun still to come.
    """
    spec = str(cfg.get("topup_earliest") or "sunset").strip().lower()
    if ":" in spec:
        try:
            hour, minute = (int(x) for x in spec.split(":", 1))
        except ValueError:
            return f.get("sunset_ts")
        now = f.get("now")
        if not now:
            return None
        return int(history.local(now, cfg).replace(
            hour=hour, minute=minute, second=0, microsecond=0).timestamp())
    base, _, offset = spec.partition("-")
    if base.strip() != "sunset":
        return None
    ts = f.get("sunset_ts")
    if not ts:
        return None
    try:
        return ts - int(offset) * 60 if offset else ts
    except ValueError:
        return ts


def _held_for_daylight(cfg, f):
    """The reason a top-up is held, or None if the window is open.

    The window runs from sunset to midnight. Before it the sun is still
    filling the pack; after midnight the evening's decision has been made.
    """
    now, opens = f.get("now"), window_opens(cfg, f)
    if not now or not opens:
        return None
    if now >= opens:
        return None
    left = f.get("remaining_solar_wh")
    solar = (f"{left / 1000.0:.1f} kWh" if left is not None
             else "not learned yet")
    return (f"held until {_clock(opens, cfg)}; remaining solar today {solar}")


def _held_until_sunset(cfg, f):
    """Why a stop change is held, or None once the night is open.

    POLICY 3's two cases both decide what tonight's run should stop at, and
    both were free to decide it at any hour of the day. At 10:36 am on
    2026-09-01 the pre-dawn case fired for a 52 V crossing projected at 3:57
    the following morning - seventeen hours away, with the whole day's solar
    still to come - and dropped both stops to 54.5, where they stood until
    the evening. The projection it fired on had moved by 3:14 the same
    morning and again by 4:59; a number that unsettled is not one to set a
    threshold from half a day early.

    So a stop for tonight is decided tonight, on the projection the evening
    actually has: between sunset and the following sunrise, and nowhere else.
    The same discipline POLICY 4 keeps, with the window POLICY 3 needs.
    """
    now = f.get("now")
    if not now:
        return None
    day = sunmod.daylight(cfg, now)
    if not day:
        return None
    return f"held until sunset {_clock(day[1], cfg)}"


def stop_check_ts(cfg, f):
    """When the evening check falls for the night `now` is in, or None.

    None when `topup_earliest` is not a clock time ("sunset", "sunset-30"):
    there is then no evening check to wait for, and the stop rules are
    evaluated all night as they always were. After midnight the check that
    counts is yesterday evening's, so an evening time read before noon is the
    one already behind us.
    """
    spec = str(cfg.get("topup_earliest") or "").strip()
    now = f.get("now")
    if ":" not in spec or not now:
        return None
    try:
        hour, minute = (int(x) for x in spec.split(":", 1))
    except ValueError:
        return None
    here = history.local(now, cfg)
    at = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if hour >= 12 and here.hour < 12:
        at -= timedelta(days=1)
    return int(at.timestamp())


def _held_for_evening(cfg, f):
    """Why a stop change is held, or None when tonight's is being decided.

    One check, one decision. On 2026-12-23 the pre-dawn stop was set at
    6:36 pm, put back, refused at 8:07 and 8:22, set again at 8:36, put back
    at 8:52 and proposed on every tick after that: the rule was being decided
    afresh every fifteen minutes from sunset, on a projection that moves, and
    the owner had been watching for one decision at 9:00 pm. The top-up has
    waited for that check since it was written. The stop rules now wait for
    it too, are decided at it, and then stand until the sun is up:
    `stop_decided` is the time the agent recorded that decision for tonight.
    """
    held = _held_until_sunset(cfg, f)
    if held:
        return held
    check = stop_check_ts(cfg, f)
    if check is None:
        return None
    decided = f.get("stop_decided")
    if decided:
        return (f"decided at the {_clock(decided, cfg)} check; stands until "
                f"sunrise")
    if f["now"] < check:
        return f"held until the {_clock(check, cfg)} check"
    return None


def stops_open(cfg, f):
    """Is this the tick tonight's stop is decided on?"""
    return (stop_check_ts(cfg, f) is not None
            and _held_for_evening(cfg, f) is None)


def _clock(ts, cfg):
    return history.clock(ts, cfg) if ts else "?"


def _hours(x):
    """One decimal, rounding a decimal half up.

    (57.0 - 54.2) / 1.6 is 1.75 in decimal but 1.7499999... in binary, and
    would print as 1.7. These numbers are checked by hand against the owner's
    own arithmetic, so the decimal answer is the one to show: settle the
    binary noise at six places first, then round the half up.
    """
    return f"{math.floor(round(x, 6) * 10 + 0.5) / 10:.1f}"


def _rule(number, name, fires, detail, proposal=None, **extra):
    r = {"rule": number, "name": name, "fires": bool(fires),
         "detail": detail, "proposal": proposal}
    r.update(extra)
    return r


def _same(a, b):
    return all(abs(a[k] - b[k]) < EPS for k in
               ("mep_start", "mep_stop", "kub_start", "kub_stop"))


def line(r):
    """One rule as a plan-record line."""
    verdict = "FIRES" if r["fires"] else ("held" if r.get("held") else "no")
    return f"POLICY {r['rule']} {r['name']}: {verdict} ({r['detail']})"


def lines(evaluation):
    return [line(r) for r in evaluation]


def call_to_action(rules):
    """What a firing rule asks for, in the values it wants written."""
    out = []
    for r in rules:
        p = r["proposal"]
        # A stop raised for a forecast says which day's forecast, so the
        # Telegram line the model writes can say it too.
        day = f" for {r['day']}" if r.get("day") else ""
        out.append(f"POLICY {r['rule']} {r['name']} FIRES{day}" + (
            f" → set MEP {p['mep_start']:.1f}/{p['mep_stop']:.1f}, "
            f"Kubota {p['kub_start']:.1f}/{p['kub_stop']:.1f}" if p else ""))
    return out


# --- POLICY 4: solo top-up --------------------------------------------------

# How far above the pack's voltage a start is set so the Pi5 acts on it at
# once. Thresholds are written to one decimal, and the reading wanders a
# little, so a tenth would be a coin toss.
START_ABOVE_PACK_V = 0.2


def _proposal(cfg, gens, target, start, baseline):
    """The chosen generators raised, the rest left at the owner's baseline."""
    values = dict(baseline)
    for gen in gens:
        skey, pkey = ("mep_start", "mep_stop") if gen == "mep" else \
                     ("kub_start", "kub_stop")
        values[skey], values[pkey] = start, target
    return values


def _bands(cfg, available=None):
    """[(name, generators, ceiling Wh)] smallest first, ending open-ended.

    A generator that has already had its turn tonight - it ran, the owner
    took it, or it was asked and never started - is not in `available`, and
    every band that needs it is dropped. Whatever band is left on top becomes
    the open-ended one, because it is then the most that can be asked for.
    """
    conf = cfg.get("topup_bands") or {}
    kub, mep = conf.get("kubota"), conf.get("mep")
    bands = [("Kubota", ("kubota",), kub),
             ("MEP", ("mep",), mep),
             ("both", ("mep", "kubota"), None)]
    if available is None:
        return bands
    have = set(available)
    kept = [b for b in bands if set(b[1]) <= have]
    if kept:
        name, gens, _ = kept[-1]
        kept[-1] = (name, gens, None)
    return kept


def _band_for(cfg, deficit_wh, available=None):
    """The band the deficit lands in, and the ones above it to step through."""
    bands = _bands(cfg, available)
    for i, (name, gens, ceiling) in enumerate(bands):
        if ceiling is None or deficit_wh <= ceiling:
            return i, bands
    return len(bands) - 1, bands


def _held_by_state(cfg, f):
    """Why the top-up state says tonight's decision is already made, or None.

    Rule 4 evaluates in `idle` and nowhere else. Re-deriving it from the
    voltage on every tick is what produced three different Kubota top-ups
    between 7:20 and 8:55 pm on 2026-08-30, the last of them written while
    the Kubota was already running.
    """
    gens = ((f.get("topup") or {}).get("gens") or {})

    def state(gen):
        return (gens.get(gen) or {}).get("state", topupmod.IDLE)

    def when(gen):
        ts = (gens.get(gen) or {}).get("since")
        return f" at {_clock(ts, cfg)}" if ts else ""

    flight = [g for g in topupmod.GENS if state(g) in topupmod.IN_FLIGHT]
    if flight:
        return "; ".join(f"{g} is {state(g)}{when(g)}" for g in flight) + \
               ", so tonight's top-up is already decided"
    over = [g for g in topupmod.GENS
            if state(g) in (topupmod.DONE, topupmod.STOPPED_BY_OWNER)]
    if over:
        return "; ".join(f"{g} is {state(g)}{when(g)}" for g in over) + \
               ", and a top-up is once per night"
    if not [g for g in topupmod.GENS if state(g) == topupmod.IDLE]:
        return ("both generators were asked tonight and neither started, so "
                "there is nothing left to ask")
    return None


def _held_for_autogen(f):
    """Auto-gen off on the dashboard: a threshold cannot start anything.

    Raising a start into a disabled auto-gen writes a number the Pi5 will not
    act on, and five minutes later the state machine would report a generator
    that "didn't start" and a controller that may need a reset. Neither is
    true. The owner turned it off at 7:26 pm on 2026-08-30 and the agent went
    on setting start thresholds for the next hour and a half.
    """
    if (f.get("data") or {}).get("autoGenEnabled") is False:
        return ("auto-gen is disabled on the dashboard, so a start threshold "
                "starts nothing")
    return None


def _window_for(f, gens):
    windows = f.get("run_window_h") or {}
    chosen = [windows[g] for g in gens if g in windows]
    return min(chosen) if chosen else None


def _fuel(cfg, model, f, gens, reach, solo):
    """Diesel a planned run would burn, as a phrase and as a number.

    An estimate twice over - the hours come from a learned charge rate and
    the gallons from a published curve read at a shunt-measured fraction -
    so it is labelled as one wherever it is printed. It informs nobody's
    decision: the band that runs was chosen on watt-hours before this was
    computed, and POLICY says nothing about cost.
    """
    hours = (reach or {}).get("hours")
    if hours is None:
        return {}
    est = fuelmod.estimate(cfg, model, gens, hours, solo=solo, now=f.get("now"))
    if est["gal"] is None:
        return {}
    return {"fuel_gal": est["gal"], "fuel_estimate": est,
            "fuel_note": "est. " + fuelmod.phrase(cfg, est["gal"],
                                                  noun="gal of diesel")}


def _numbers(margin, want, band, reach):
    """The figures a firing top-up carries, for the message the owner reads.

    The POLICY line has always had them; the Telegram that followed a write
    had four voltages and a sentence from the model. These are the same
    numbers, so the two cannot say different things about one decision.
    """
    r = reach or {}
    return {"margin_pct": margin,
            "padded_wh": (want or {}).get("padded_wh"),
            "band": band,
            "net_w": r.get("net_w"),
            "run_minutes": (round(r["hours"] * 60) if r.get("hours") is not None
                            else None),
            "reach_basis": r.get("basis")}


def solo_top_up(cfg, f, model):
    """POLICY 4, the top-up. What the night is short of, and what will cover it.

    Not "did today's peak reach 57" but "how many watt-hours is the pack short
    of sunrise", which is the question the run is actually for. The shortfall
    sets the stop voltage and picks the generators; 57.0 is now the ceiling of
    that calculation rather than its purpose.
    """
    name = "top-up"
    held = _held_for_daylight(cfg, f) or _held_by_state(cfg, f)
    if held:
        d = f.get("deficit") or {}
        seen = (f"deficit {d['deficit_wh']:,} Wh; "
                if d.get("deficit_wh") is not None else "")
        return _rule(4, name, False, seen + held, held=True)
    available = [g for g in topupmod.GENS
                 if ((f.get("topup") or {}).get("gens", {}).get(g) or {})
                 .get("state", topupmod.IDLE) == topupmod.IDLE]

    # The pack's voltage, and nothing from the Battery Monitor's state of
    # charge: every figure below comes from a curve learned against volts.
    v = f.get("voltage")
    baseline = f.get("baseline") or {}
    d = f.get("deficit") or {}
    if v is None or not baseline:
        return _rule(4, name, False, "battery voltage or baseline unknown")
    if d.get("deficit_wh") is None:
        return _rule(4, name, False,
                     f"the deficit is not known ({d.get('reason', 'unknown')})")

    deficit = d["deficit_wh"]
    floor_v = d.get("floor_v", 52.0)
    if deficit <= 0:
        return _rule(4, name, False,
                     f"the pack holds {abs(deficit):,} Wh more than the night "
                     f"needs above {floor_v:.1f} V, so nothing is short")
    minimum = cfg["min_topup_wh"]
    if deficit < minimum:
        return _rule(4, name, False,
                     f"deficit {deficit:,} Wh is under the {minimum:,} Wh a run "
                     f"is worth; POLICY 3's pre-dawn stop covers a night this "
                     f"close")

    margin = cfg["topup_margin_pct"]
    parts = [f"deficit {deficit:,} Wh to sunrise above {floor_v:.1f} V "
             f"(needs {d.get('needed_wh', 0):,}, holds "
             f"{d.get('available_wh', 0):,} Wh above {floor_v:.1f} V "
             f"({d.get('available_source', 'unknown')}))"]

    # Asked only once a run is known to be wanted. A night with charge to
    # spare is not "held because auto-gen is off"; it is simply not short.
    autogen = _held_for_autogen(f)
    if autogen:
        return _rule(4, name, False, "; ".join(parts + [autogen]), held=True)

    # The run has to begin now, so the start goes above the pack - and the
    # stop has to clear that start by the separation the guard requires,
    # whatever the deficit alone would have asked for.
    start = round(min(cfg["start_voltage_max"],
                      max(cfg["start_voltage_min"],
                          round(v + START_ABOVE_PACK_V, 1))), 1)
    ceiling = cfg["solo_target"]
    if start <= v + EPS:
        return _rule(4, name, False, "; ".join(parts + [
            f"but a start above {v:.1f} V would be over the "
            f"{cfg['start_voltage_max']:.1f} V limit, so no run can be started "
            f"now"]))
    least_stop = round(start + cfg["min_stop_minus_start"], 1)
    if least_stop > ceiling + EPS:
        return _rule(4, name, False, "; ".join(parts + [
            f"but a start above {v:.1f} V would need a stop of "
            f"{least_stop:.1f}, over the {ceiling:.1f} ceiling, so no run can "
            f"be started now"]))

    index, bands = _band_for(cfg, deficit, available)
    if not bands:
        return _rule(4, name, False, "; ".join(parts + [
            "no generator is still available tonight"]), held=True)
    tried = []
    while index < len(bands):
        label, gens, band_max = bands[index]
        gen = None if len(gens) > 1 else gens[0]
        solo = len(gens) == 1
        want = model.topup_target(deficit, margin, v, d.get("capacity_wh"),
                                  low=cfg["solo_target_floor"], high=ceiling,
                                  gen=gen, solo=solo)
        if want is None:
            return _rule(4, name, False, "; ".join(parts + [
                "no curve reaches the state of charge the deficit asks for"]))
        target = max(want["volts"], least_stop)
        note = [f"+{margin}% is {want['padded_wh']:,} Wh → stop "
                f"{want['volts']:.1f} ({want['basis']})"]
        if target > want["volts"] + EPS:
            note.append(f"raised to {target:.1f} to clear a start above "
                        f"{v:.1f} V by {cfg['min_stop_minus_start']:.1f} V")
        reach = model.reach(gen, v, target, _window_for(f, gens), solo=solo)
        band = (f"{label} band (deficit ≤ {band_max:,} Wh)" if band_max
                else f"{label} band (above every other)")
        if reach["ok"]:
            parts += note
            if tried:
                parts.append("stepped up past " + "; ".join(tried))
            parts.append(f"{band}: {reach['why']}")

            parts.append(f"start {start:.1f} is above the pack's {v:.1f} V, so "
                         f"the run begins now")
            burn = _fuel(cfg, model, f, gens, reach, solo)
            if burn:
                parts.append(burn["fuel_note"])
            return _rule(4, name, True, "; ".join(parts),
                         _proposal(cfg, gens, target, start, baseline),
                         gen="+".join(gens), target=target, mode=label.lower(),
                         deficit_wh=deficit, start=start,
                         **_numbers(margin, want, band, reach), **burn)
        tried.append(f"{band} {reach['why']}")
        index += 1

    # Every band falls short of the target. Running both for as long as they
    # are allowed still beats letting the pack fall through the floor, so the
    # top band takes the most it can reach.
    label, gens, _ = bands[-1]
    solo = len(gens) == 1
    gen = gens[0] if solo else None
    who = label if solo else "both together"
    parts.append("no band reaches it: " + "; ".join(tried))
    lower = model.best_reachable_target(gen, v, _window_for(f, gens),
                                        ceiling=ceiling,
                                        floor=max(cfg["solo_target_floor"],
                                                  least_stop),
                                        solo=solo)
    if lower is None:
        return _rule(4, name, False, "; ".join(parts + [
            f"and {who} cannot reach {least_stop:.1f}"]))
    parts.append(f"{who} to {lower:.1f}, the most "
                 f"{'it' if solo else 'they'} can reach")
    parts.append(f"start {start:.1f} is above the pack's {v:.1f} V, so the run "
                 f"begins now")
    window = _window_for(f, gens)
    burn = _fuel(cfg, model, f, gens, {"hours": window}, solo)
    if burn:
        # This band runs to its cap rather than to a computed target, so the
        # hours are the whole window and the figure is the most it can cost.
        burn["fuel_note"] = "at most " + burn["fuel_note"]
        parts.append(burn["fuel_note"])
    return _rule(4, name, True, "; ".join(parts),
                 _proposal(cfg, gens, lower, start, baseline),
                 gen="+".join(gens), target=lower, mode=label.lower(),
                 deficit_wh=deficit, start=start,
                 **_numbers(margin, None, f"{label} band, the most "
                            f"{'it' if solo else 'they'} reach", None), **burn)


# --- POLICY 3: the two stop-voltage cases -----------------------------------

def storm_stop(cfg, f):
    """Little sun on the coming daylight: carry more charge into it.

    Judged by the forecast's sun as a share of a clear day's, not by its
    cloud percentage. Cloud cover is how much of the sky has cloud in it at
    any height, and a sky of mid and high cloud lets nearly all the sun
    through: at 4:12 am on 2026-11-21 the rule raised both stops to 57.0 on
    89% cloud, for a day the same forecast gave 3,908 Wh/m2 - 101% of a
    clear one. The day after it, 82% cloud, all of it low, was 1,619 Wh/m2
    and 42%. Those two days are a few points apart in cloud and a whole day
    apart in sun, and the sun is what the stop is for.

    The cloud figure is still what decides when the forecast carries no sun
    figure - a fact dict from before this, a replay, a forecast that does
    not reach sunset - so the rule is never without something to read.
    """
    name = f"storm stop {cfg['stop_voltage_max']:.1f}"
    # The day the sun next comes up on, named, so the record says which day
    # the stop was raised for and cannot be read as the wrong one.
    cloud, day = next_daylight(f)
    sun_pct = f.get("next_daylight_sun_pct")
    target = cfg["stop_voltage_max"]
    th = f.get("thresholds") or {}

    held = _held_for_evening(cfg, f)
    if held:
        seen = (f"{day} {_sky(sun_pct, cloud)}; "
                if sun_pct is not None or cloud is not None else "")
        return _rule(3, name, False, seen + held, held=True, day=day)
    if sun_pct is not None:
        limit = cfg.get("storm_sun_pct", STORM_SUN_PCT)
        if sun_pct > limit:
            return _rule(3, name, False,
                         f"{day} {_sky(sun_pct, cloud)} > {limit}%", day=day)
        detail = f"{day} {_sky(sun_pct, cloud)} ≤ {limit}%"
    else:
        limit = cfg["storm_cloud_pct"]
        if cloud is None:
            return _rule(3, name, False, f"{day}: cloud cover unknown",
                         day=day)
        if cloud < limit:
            return _rule(3, name, False,
                         f"{day} {cloud}% daylight cloud < {limit}%", day=day)
        detail = f"{day} {cloud}% daylight cloud ≥ {limit}%"
    stops = (th.get("mep_stop"), th.get("kub_stop"))
    if all(s is not None and abs(s - target) < EPS for s in stops):
        return _rule(3, name, False,
                     f"{detail}, but both stops are already {target:.1f}",
                     satisfied=True, day=day)
    proposal = {"mep_start": cfg["default_start"], "mep_stop": target,
                "kub_start": cfg["default_start"], "kub_stop": target}
    return _rule(3, name, True,
                 f"{detail} → stop {target:.1f} (live stops MEP "
                 f"{stops[0]} / Kubota {stops[1]})", proposal, day=day)


def predawn_stop(cfg, f, superseded=False):
    """A run landing shortly before a clear sunrise: let solar finish it."""
    name = f"pre-dawn stop {cfg['stop_voltage_min']:.1f}"
    limit = cfg["clear_cloud_pct"]
    window = cfg["predawn_hours"]
    target = cfg["stop_voltage_min"]
    cloud, day = next_daylight(f)
    proj = f.get("projection") or {}
    sunrise, reached = f.get("sunrise_ts"), proj.get("reached")
    th = f.get("thresholds") or {}

    held = _held_for_evening(cfg, f)
    if held:
        seen = (f"52 V projected {_clock(reached, cfg)}; " if reached else "")
        return _rule(3, name, False, seen + held, held=True)
    if not reached:
        return _rule(3, name, False,
                     f"52 V not projected ({proj.get('reason', 'unknown')})")
    if not sunrise:
        return _rule(3, name, False, "next sunrise unknown")
    lead = (sunrise - reached) / 3600.0
    margin = cfg.get("predawn_hysteresis_min", 20) / 60.0
    # Hysteresis, not a latch. On 2026-10-02 the projected crossing sat on
    # the sunrise edge - 7:01, then just before 6:43, then 7:19 - and the
    # stop was released at 9:51 pm, dropped at 10:51 and released again at
    # 11:06. Turning on needs the crossing clearly inside the window, turning
    # off needs it clearly outside, and in between the state stands. "On"
    # is the agent's own: both live stops at the target, and both what this
    # agent last wrote.
    iv = f.get("intended") or {}
    on = all(s is not None and abs(s - target) < EPS
             for s in (th.get("mep_stop"), th.get("kub_stop"),
                       iv.get("mep_stop"), iv.get("kub_stop")))
    inside = margin <= lead <= window
    outside = lead <= -margin or lead > window + margin
    # A sunrise that is no longer clear is a reason of its own, and the band
    # does not hold a stop against it.
    clear = cloud is not None and cloud <= limit
    if not inside and not outside and (clear or not on):
        state = f"stops stay {target:.1f}" if on else "stops stay as they are"
        return _rule(3, name, False,
                     f"52 V projected {_clock(reached, cfg)}, lead "
                     f"{round(lead * 60)} min to sunrise {_clock(sunrise, cfg)},"
                     f" margin {round(margin * 60)} min: held by hysteresis, "
                     f"{state}", satisfied=on, day=day)
    # The crossing has to be tonight's. `sunrise` is the coming one, so
    # anything at or past it belongs to a later night, and tonight's stop is
    # not set for a night that has not started.
    if lead <= 0:
        return _rule(3, name, False,
                     f"52 V projected {_clock(reached, cfg)}, not before the "
                     f"coming sunrise {_clock(sunrise, cfg)}: that crossing "
                     f"belongs to a later night")
    if lead > window:
        return _rule(3, name, False,
                     f"52 V projected {_clock(reached, cfg)}, {_hours(lead)} h "
                     f"before sunrise {_clock(sunrise, cfg)} "
                     f"(window {window:.1f} h)")
    detail = (f"52 V projected {_clock(reached, cfg)}, {_hours(lead)} h before "
              f"sunrise {_clock(sunrise, cfg)} ≤ {window:.1f} h")
    if cloud is None:
        return _rule(3, name, False,
                     f"{detail}, but {day}'s cloud cover is unknown", day=day)
    if cloud > limit:
        return _rule(3, name, False,
                     f"{detail}, but {day} {cloud}% daylight cloud > {limit}% "
                     f"is not a clear sunrise", day=day)
    detail += f"; {day} {cloud}% daylight cloud ≤ {limit}%"
    if superseded:
        return _rule(3, name, False, f"{detail}, but POLICY 4 fires and its "
                     f"{cfg['solo_target']:.1f} target supersedes", held=True,
                     day=day)
    stops = (th.get("mep_stop"), th.get("kub_stop"))
    if all(s is not None and abs(s - target) < EPS for s in stops):
        return _rule(3, name, False,
                     f"{detail}, but both stops are already {target:.1f}",
                     satisfied=True, day=day)
    return _rule(3, name, True, f"{detail} → stop {target:.1f}",
                 {"mep_start": cfg["default_start"], "mep_stop": target,
                  "kub_start": cfg["default_start"], "kub_stop": target},
                 day=day)


# --- the whole evaluation ---------------------------------------------------

def evaluate(cfg, facts, model):
    """Every numeric rule, in rule order, against one tick's facts.

    `model` is the LoadModel: the rules decide, it does the physics, and the
    guard asks it the same questions so the two cannot disagree.

    POLICY 4 is computed first because it settles the pre-dawn clause of
    POLICY 3: both want the stop moved, and a top-up to 57.0 is not served by
    stopping at 54.5.
    """
    four = solo_top_up(cfg, facts, model)
    return [storm_stop(cfg, facts),
            predawn_stop(cfg, facts, superseded=four["fires"]),
            four]


def firing(evaluation):
    return [r for r in evaluation if r["fires"]]


def numbers_line(evaluation):
    """The figures behind a firing top-up, in one line, or None.

    The plan record has always carried them. The Telegram that followed a
    write carried four voltages and a sentence the model composed, so the two
    accounts of one decision could differ and on 2026-08-30 they did. These
    are the same numbers the POLICY line is built from.
    """
    for r in firing(evaluation or []):
        if r["rule"] != 4:
            continue
        bits = []
        if r.get("deficit_wh") is not None:
            bits.append(f"deficit {r['deficit_wh']:,} Wh")
        if r.get("margin_pct") is not None:
            bits.append(f"+{r['margin_pct']}%"
                        + (f" = {r['padded_wh']:,} Wh"
                           if r.get("padded_wh") is not None else ""))
        if r.get("target") is not None:
            bits.append(f"target {r['target']:.1f} V")
        if r.get("band"):
            bits.append(str(r["band"]))
        if r.get("net_w") is not None:
            bits.append(f"{r['net_w'] / 1000.0:.1f} kW into the pack")
        if r.get("run_minutes") is not None:
            bits.append(f"about {r['run_minutes']} min of running")
        if r.get("fuel_note"):
            bits.append(str(r["fuel_note"]))
        if r.get("reach_basis"):
            bits.append(str(r["reach_basis"]))
        return "; ".join(bits) or None
    return None


def overruled(text):
    """Rule numbers the model said, in writing, that it is overruling."""
    return {int(n) for n in OVERRULE_RE.findall(text or "")}


def misses(evaluation, text, write_result):
    """Firing rules the model neither proposed nor overruled.

    A guard refusal is not a miss: the model did its part by proposing the
    values. What counts is whether the rule was addressed at all.
    """
    wr = write_result or {}
    proposed = wr.get("now") or wr.get("would_set")
    seen = overruled(text)
    out = []
    for r in firing(evaluation):
        if r["rule"] in seen:
            continue
        if proposed and r["proposal"] and _same(proposed, r["proposal"]):
            continue
        out.append(r)
    return out
