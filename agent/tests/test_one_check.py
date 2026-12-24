"""One check, one decision.

On 2026-12-23 the owner watched the pre-dawn stop set at 6:36 pm, put back,
refused at 8:07 and 8:22, set again at 8:36, put back at 8:52 and proposed on
every tick after it, and had been expecting one decision at 9:00 pm. Three
things were behind it, and each has its tests here: the stop rules were
decided afresh on every tick from sunset; the model was free to write values
no rule called for, and undid the rule's own write; and every refusal for the
guard's hour was sent to the owner.
"""

import json

import pytest

import agent as agentmod
import policy
import tools as toolsmod
from test_policy import ts_at

BASE = {"mep_start": 52.0, "mep_stop": 56.0, "kub_start": 52.0, "kub_stop": 56.0}
PREDAWN = {"mep_start": 52.0, "mep_stop": 54.5, "kub_start": 52.0, "kub_stop": 54.5}


@pytest.fixture
def cfg(cfg):
    return dict(cfg, topup_earliest="21:00", predawn_hours=3.0)


def facts(cfg, hour, minute=0, day="2026-12-23", **extra):
    """A December night whose 52 V crossing is 1.3 h before a clear sunrise,
    which is the pre-dawn case firing whenever it is asked."""
    f = {"now": ts_at(cfg, day, hour, minute),
         "sunrise_ts": ts_at(cfg, "2026-12-24", 6, 45),
         "sunset_ts": ts_at(cfg, "2026-12-23", 16, 50),
         "projection": {"reached": ts_at(cfg, "2026-12-24", 5, 27)},
         "next_daylight_cloud": 7, "next_daylight_date": "2026-12-24",
         "next_daylight_sun_pct": 113,
         "thresholds": dict(BASE), "intended": dict(BASE)}
    f.update(extra)
    return f


# --- the stop rules wait for the evening check --------------------------------

def test_after_sunset_and_before_the_check_the_stop_is_held(cfg):
    r = policy.predawn_stop(cfg, facts(cfg, 18, 36))
    assert not r["fires"] and r["held"]
    assert "held until the 9:00 pm check" in r["detail"]


def test_at_the_check_the_stop_is_decided(cfg):
    r = policy.predawn_stop(cfg, facts(cfg, 21, 3))
    assert r["fires"] and r["proposal"] == PREDAWN


def test_once_decided_it_stands_and_is_not_asked_again(cfg):
    decided = ts_at(cfg, "2026-12-23", 21, 3)
    for hour, day in ((21, "2026-12-23"), (23, "2026-12-23"), (2, "2026-12-24")):
        r = policy.predawn_stop(cfg, facts(cfg, hour, 18, day,
                                           stop_decided=decided))
        assert not r["fires"] and r["held"]
        assert "decided at the 9:03 pm check; stands until sunrise" in r["detail"]


def test_the_storm_stop_waits_for_the_same_check(cfg):
    stormy = dict(next_daylight_sun_pct=30, next_daylight_cloud=95)
    early = policy.storm_stop(cfg, facts(cfg, 18, 36, **stormy))
    assert not early["fires"] and "held until the 9:00 pm check" in early["detail"]
    assert policy.storm_stop(cfg, facts(cfg, 21, 3, **stormy))["fires"]
    late = policy.storm_stop(cfg, facts(
        cfg, 23, 0, stop_decided=ts_at(cfg, "2026-12-23", 21, 3), **stormy))
    assert not late["fires"] and late["held"]


def test_a_check_missed_before_midnight_is_still_last_evenings_after_it(cfg):
    """The agent was down from eight to one. At 1 am the 9:00 pm that counts
    is the one behind it, not the one twenty hours ahead."""
    f = facts(cfg, 1, 0, "2026-12-24")
    assert policy.stop_check_ts(cfg, f) == ts_at(cfg, "2026-12-23", 21)
    assert policy.predawn_stop(cfg, f)["fires"]


def test_daylight_still_holds_before_anything_else(cfg):
    r = policy.predawn_stop(cfg, facts(cfg, 10, 36))
    assert r["held"] and "held until sunset" in r["detail"]


@pytest.mark.parametrize("spec", ["sunset", "sunset-30"])
def test_with_no_clock_time_the_stop_rules_run_all_night_as_before(cfg, spec):
    cfg = dict(cfg, topup_earliest=spec)
    f = facts(cfg, 18, 36, stop_decided=ts_at(cfg, "2026-12-23", 18, 0))
    assert policy.stop_check_ts(cfg, f) is None
    assert not policy.stops_open(cfg, f)
    assert policy.predawn_stop(cfg, f)["fires"]


# --- the decision is remembered -----------------------------------------------

@pytest.fixture
def live(a, cfg):
    """The dry-run agent of conftest, allowed to keep its own notes."""
    a.cfg, a.dry_run = cfg, False
    return a


def rules(cfg, f):
    f["policy"] = [policy.storm_stop(cfg, f), policy.predawn_stop(cfg, f)]
    return f


def test_a_stop_that_fired_and_was_written_is_decided(live, cfg):
    f = rules(cfg, facts(cfg, 21, 3))
    live.note_stop_decision(f, {"applied": True, "now": PREDAWN})
    assert live.stop_decided(f["now"]) == f["now"]
    assert live.stop_decided(ts_at(cfg, "2026-12-24", 3)) == f["now"]


def test_no_rule_firing_at_the_check_is_a_decision_too(live, cfg):
    f = rules(cfg, facts(cfg, 21, 3, projection={"reached": None}))
    live.note_stop_decision(f, None)
    assert live.stop_decided(f["now"]) == f["now"]


def test_a_stop_that_fired_and_was_refused_is_tried_again(live, cfg):
    f = rules(cfg, facts(cfg, 21, 3))
    live.note_stop_decision(f, {"applied": False, "refused_by": "guard"})
    assert live.stop_decided(f["now"]) is None


def test_but_only_for_an_hour_past_the_check(live, cfg):
    f = rules(cfg, facts(cfg, 22, 3))
    live.note_stop_decision(f, {"applied": False, "refused_by": "guard"})
    assert live.stop_decided(f["now"]) == f["now"]


def test_nothing_is_decided_before_the_check(live, cfg):
    f = rules(cfg, facts(cfg, 18, 36))
    live.note_stop_decision(f, None)
    assert live.stop_decided(f["now"]) is None


def test_last_nights_decision_is_not_tonights(live, cfg):
    f = rules(cfg, facts(cfg, 21, 3))
    live.note_stop_decision(f, {"applied": True})
    assert live.stop_decided(ts_at(cfg, "2026-12-24", 21, 3)) is None


def test_a_dry_run_records_nothing(a, cfg):
    a.cfg = cfg
    f = rules(cfg, facts(cfg, 21, 3))
    a.note_stop_decision(f, {"applied": True})
    assert a.stop_decided(f["now"]) is None


# --- on a tick the model sets what a rule calls for ---------------------------

class Guard:
    def __init__(self, allow=True, why="ok"):
        self.allow, self.why, self.checked = allow, why, []
        self.last_check, self.last_seen = {}, {}

    def check(self, **kw):
        self.checked.append(kw)
        return self.allow, self.why

    def approval(self):
        return "token"

    def note_write(self, applied, **kw):
        pass


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(toolsmod.telegram, "send",
                        lambda cfg, text, **k: out.append(text) or True)
    monkeypatch.setattr(toolsmod, "apply_thresholds", lambda cfg, a, b, c, d, **k: {
        "mep803aStartVoltage": a, "mep803aStopVoltage": b,
        "kubotaStartVoltage": c, "kubotaStopVoltage": d})
    monkeypatch.setattr(toolsmod, "thresholds_from_config", lambda live: {
        "mep_start": live["mep803aStartVoltage"], "mep_stop": live["mep803aStopVoltage"],
        "kub_start": live["kubotaStartVoltage"], "kub_stop": live["kubotaStopVoltage"]})
    return out


def tick_tools(conn, cfg, guard, fired=None):
    evaluation = [{"rule": 3, "name": "pre-dawn stop 54.5", "fires": bool(fired),
                   "detail": "", "proposal": fired}]
    return toolsmod.Tools(lambda: conn, cfg, guard=guard, policy=evaluation)


def test_putting_the_stops_back_with_no_rule_firing_is_refused(conn, cfg, sent):
    """8:52 pm: stops at 54.5 by POLICY 3, "No rule fires", and the model set
    52.0/56.0 with a reason of its own."""
    g = Guard()
    t = tick_tools(conn, cfg, g)
    r = t.set_gen_thresholds(reason="no rule fires tonight", **BASE)
    assert r["applied"] is False and r["refused_by"] == "policy"
    assert g.checked == [] and sent == []


def test_values_other_than_the_rules_own_are_refused(conn, cfg, sent):
    g = Guard()
    t = tick_tools(conn, cfg, g, fired=PREDAWN)
    r = t.set_gen_thresholds(reason="a bit lower", **dict(PREDAWN, mep_stop=55.0))
    assert r["refused_by"] == "policy" and g.checked == []


def test_the_values_a_firing_rule_calls_for_go_to_the_guard_and_are_written(
        conn, cfg, sent):
    g = Guard()
    t = tick_tools(conn, cfg, g, fired=PREDAWN)
    r = t.set_gen_thresholds(reason="POLICY 3 pre-dawn", **PREDAWN)
    assert r["applied"] is True and len(g.checked) == 1 and len(sent) == 1


def test_a_question_is_not_a_tick_and_still_reaches_the_guard(conn, cfg, sent):
    g = Guard()
    t = toolsmod.Tools(lambda: conn, cfg, guard=g)
    assert t.set_gen_thresholds(reason="owner asked", **BASE)["applied"] is True


# --- what the owner is told ---------------------------------------------------

def test_waiting_out_the_guards_hour_sends_nothing(conn, cfg, sent):
    g = Guard(False, "last write was 44 minutes ago; at most one write per 60 minutes")
    t = tick_tools(conn, cfg, g, fired=PREDAWN)
    t.set_gen_thresholds(reason="POLICY 3 pre-dawn", **PREDAWN)
    assert t.send_telegram("Adjusted thresholds to 52.0/54.5")["sent"] is False
    assert sent == []


def test_a_refused_improvisation_sends_nothing_either(conn, cfg, sent):
    t = tick_tools(conn, cfg, Guard())
    t.set_gen_thresholds(reason="back to baseline", **BASE)
    assert t.send_telegram("Returned thresholds to baseline")["sent"] is False
    assert sent == []


def test_any_other_refusal_is_still_sent_in_pythons_words(conn, cfg, sent):
    g = Guard(False, "stop 54.5 is not reachable")
    t = tick_tools(conn, cfg, g, fired=PREDAWN)
    t.set_gen_thresholds(reason="POLICY 3 pre-dawn", **PREDAWN)
    t.send_telegram("Adjusted thresholds to 52.0/54.5")
    assert len(sent) == 1 and "refused: stop 54.5 is not reachable" in sent[0]


# --- what the model is told ---------------------------------------------------

def test_a_tick_with_no_rule_firing_says_not_to_write():
    import inspect
    assert "Do not call set_gen_thresholds on this tick" in inspect.getsource(
        agentmod.Agent.tick_prompt)
