"""'Why did you set the threshold to 57 V?': the record answers, not the model.

On 2026-12-10 at 9:04 pm the top-up rule raised both starts to 53.6 for a run
to 57.0, sized from a 9,869 Wh padded deficit. Asked why at 9:08 pm, the model
said the stop was 57.0 "because the forecast shows 94% sun for Friday, which is
not low enough to warrant dropping the stop voltage to 54.5" - the two POLICY 3
lines, both of which had said no.
"""

from datetime import datetime

import pytest

import agent as agentmod
import history


def ts_at(cfg, day, hour, minute=0):
    return int(datetime.strptime(f"{day} {hour}:{minute}", "%Y-%m-%d %H:%M")
               .replace(tzinfo=history.tzinfo(cfg)).timestamp())


STORM = {"rule": 3, "name": "storm stop 57.0", "fires": False,
         "detail": "next daylight (Fri Dec 11) forecast sun 94% of a clear day "
                   "(20% cloud) > 50%"}
PREDAWN = {"rule": 3, "name": "pre-dawn stop 54.5", "fires": False,
           "detail": "52 V projected 12:51 am, 5.8 h before sunrise 6:39 am "
                     "(window 3.0 h)"}
TOPUP = {"rule": 4, "name": "top-up", "fires": True,
         "detail": "deficit 8,582 Wh to sunrise above 52.0 V; +15% is 9,869 Wh "
                   "→ stop 57.0; stepped up past MEP band (deficit ≤ 15,000 Wh) "
                   "56.0 needs 3.3 h but the run window is 2.0 h; both band "
                   "(above every other): 57.0 reachable in 1.5 h",
         "gen": "mep+kubota", "target": 57.0, "mode": "both",
         "deficit_wh": 8582, "start": 53.6, "margin_pct": 15,
         "padded_wh": 9869}
WROTE = {"mep_start": 53.6, "mep_stop": 57.0, "kub_start": 53.6, "kub_stop": 57.0}


def record(conn, ts, policy, write=None):
    history.record_plan(conn, "plan", {"policy": list(policy), "write": write},
                        ts=ts)


@pytest.fixture
def dec10(a, conn, cfg, monkeypatch):
    now = ts_at(cfg, "2026-12-10", 21, 8)
    monkeypatch.setattr(agentmod.time, "time", lambda: now)
    monkeypatch.setattr(a, "run_model", lambda *x, **k: (_ for _ in ()).throw(
        AssertionError("the model must not be called")))
    monkeypatch.setattr(a.guard, "intended", lambda: dict(WROTE))
    monkeypatch.setattr(a.guard, "baseline", lambda: dict(
        WROTE, mep_start=52.0, kub_start=52.0))
    record(conn, ts_at(cfg, "2026-12-10", 21, 4), (STORM, PREDAWN, TOPUP),
           write={"applied": True, "now": dict(WROTE)})
    return now


def test_the_owners_question_gets_the_top_up_and_not_the_forecast(a, dec10):
    reply = a.answer("Why did you set the threshold to 57v? "
                     "Double check your calculations")
    assert reply.startswith("In force: MEP 53.6/57.0 V, Kubota 53.6/57.0 V")
    assert "at 9:04 pm" in reply and "top-up rule (POLICY 4)" in reply
    assert "8,582 Wh short of sunrise" in reply and "9,869 Wh" in reply
    assert "MEP and Kubota" in reply and "charging to 57.0 V" in reply
    assert "stepped up" in reply and "raised to 53.6 V" in reply
    assert "The forecast did not set it" in reply
    assert "94%" not in reply and "54.5" not in reply


def test_in_spanish(a, dec10):
    reply = a.answer("¿Por qué pusiste el umbral en 57?")
    assert reply.startswith("En vigor: MEP 53.6/57.0 V")
    assert "regla de recarga (POLICY 4)" in reply and "8,582 Wh" in reply
    assert "El pronóstico no lo fijó" in reply


def test_a_later_plan_that_changed_nothing_does_not_hide_the_change(a, conn, cfg,
                                                                    dec10):
    held = dict(TOPUP, fires=False, held=True, detail="already decided")
    record(conn, ts_at(cfg, "2026-12-10", 21, 7), (STORM, PREDAWN, held))
    assert "at 9:04 pm" in a.threshold_why_answer("en", now=dec10)


def test_a_storm_stop_is_blamed_on_the_forecast(a, conn, cfg, dec10):
    storm = dict(STORM, fires=True, detail="Fri Dec 11 forecast sun 30% of a "
                                           "clear day → stop 57.0")
    record(conn, ts_at(cfg, "2026-12-10", 21, 6), (storm, PREDAWN),
           write={"applied": True, "now": dict(WROTE)})
    reply = a.threshold_why_answer("en", now=dec10)
    assert "storm stop 57.0 rule (POLICY 3)" in reply and "30%" in reply
    assert "The forecast did not set it" not in reply


def test_no_change_on_record_says_so(a, cfg, monkeypatch):
    base = {"mep_start": 52.0, "mep_stop": 57.0, "kub_start": 52.0,
            "kub_stop": 57.0}
    monkeypatch.setattr(a.guard, "intended", lambda: dict(base))
    monkeypatch.setattr(a.guard, "baseline", lambda: dict(base))
    reply = a.threshold_why_answer("en", now=ts_at(cfg, "2026-12-10", 12))
    assert "That is the baseline" in reply
    assert "applied no change in the last 24 hours" in reply


@pytest.mark.parametrize("q", [
    "why is the stop 57", "Why is the stop voltage 57.0?",
    "why did the start go up", "Why were the thresholds changed?",
    "why did you raise the start threshold",
    "por que el voltaje de paro es 57", "¿Por qué subió el arranque?"])
def test_questions_that_route(q):
    assert agentmod.threshold_why_language(q)


@pytest.mark.parametrize("q", [
    "why did the generator start", "why did the kubota stop",
    "what is the stop voltage", "why is the battery low",
    "will a generator run tonight", "por que arranco el generador"])
def test_questions_that_stay_with_the_model(q):
    assert agentmod.threshold_why_language(q) is None
