"""Cycling threshold methods (docs/superpowers/specs/2026-12-13-cycling-zones-methods.md)."""

import pytest

from pace import cycling as cy


def table(*parts, hr=None, start=0):
    """Rows at 1 s from (seconds, power) parts; hr: a constant, None, or f(t) -> bpm."""
    rows, t = [], start
    for seconds, power in parts:
        for _ in range(seconds):
            h = hr(t) if callable(hr) else hr
            rows.append({"t": t, "power": power(t) if callable(power) else power, "hr": h, "cadence": 85, "temp": None})
            t += 1
    return rows


def ride(id_, tbl, env="outdoor", source="strap", day="2026-12-01"):
    return {"id": id_, "date": day, "env": env, "hr_source": source, "table": tbl}


def details(rows):
    keys = ["directTimestamp", "directPower", "directHeartRate", "directBikeCadence", "directAirTemperature"]
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(keys)],
            "activityDetailMetrics": [{"metrics": r} for r in rows]}


# --- samples and blocks ---

def test_samples_read_power_cadence_and_drop_spikes() -> None:
    rows = cy.samples(details([[1000, 200, 140, 85, 12.0], [2000, 3000, 250, 86, None], [3000, 0, 141, 0, 12.5]]))
    assert rows[0] == {"t": 0, "hr": 140, "power": 200, "cadence": 85, "temp": 12.0}
    assert rows[1]["power"] is None and rows[1]["hr"] is None      # spike guards
    assert rows[2]["power"] == 0 and rows[2]["t"] == 2             # a zero is a sample
    assert cy.samples({}) == []


def test_mmp_counts_zeros_and_never_spans_a_pause() -> None:
    assert cy.mmp(table((60, 300), (60, 0), (60, 300)), 180) == pytest.approx(200.0)
    paused = table((100, 300)) + table((100, 300), start=200)     # a 100 s timestamp gap
    assert cy.mmp(paused, 100) == pytest.approx(300.0)
    assert cy.mmp(paused, 180) is None


def test_env_and_hr_source() -> None:
    assert cy.env_of({"activityType": {"typeKey": "virtual_ride"}}) == "indoor"
    assert cy.env_of({"activityType": "road_biking"}) == "outdoor"
    strap = {"metadataDTO": {"sensors": [{"antplusDeviceType": "HEART_RATE"}, {"antplusDeviceType": "BIKE_POWER"}]}}
    assert cy.hr_source(strap, {"activityType": "road_biking"}) == "strap"
    assert cy.hr_source({"metadataDTO": {"sensors": None}}, {"activityType": "virtual_ride"}) == "unknown"
    assert cy.hr_source({}, {"activityType": "road_biking"}) == "wrist"


# --- C1 ---

def row(id_, p120=None, p300=None, p600=None):
    r = {"activityId": id_}
    for k, v in (("maxAvgPower_120", p120), ("maxAvgPower_300", p300), ("maxAvgPower_600", p600)):
        if v is not None:
            r[k] = v
    return r


def test_next_ride_stops_when_no_bound_can_beat_the_best() -> None:
    rows = [row(1, 320, 280, 260), row(2, 350, 300, 270), row(3, 250, 240, 230), row(4)]
    none = {180: None, 420: None, 720: None}
    assert cy.next_ride(rows, none, set())["activityId"] == 2          # highest bound first
    best = {180: 340.0, 420: 290.0, 720: 266.0}                         # found in ride 2
    assert cy.next_ride(rows, best, {2}) is None                        # no bound x 1.02 is above its best
    assert cy.next_ride(rows, {**best, 720: 264.9}, {2})["activityId"] == 1   # within the 2 % slack: 260 x 1.02 = 265.2
    best[720] = 255.0
    assert cy.next_ride(rows, best, {2})["activityId"] == 1             # ride 1's 600 s bound 260 > 255
    assert cy.next_ride([row(4)], none, set()) is None                  # a ride with no curve cannot hold an effort


def effort_ride(id_, p180, p420, p720, **kw):
    """Easy riding with one best effort per length, each alone in its pause-free block."""
    tbl, t = [], 0
    for seconds, p in ((720, p720), (420, p420), (180, p180)):
        tbl += table((seconds, p), start=t)
        t += seconds + 60
    return ride(id_, tbl, **kw)


def test_critical_power_worked_example() -> None:
    out = cy.critical_power([effort_ride(1, 330, 290, 275)])
    assert out["status"] == "ok"
    assert out["cp_w"] == pytest.approx(256.6, abs=0.05) and out["power_w"] == 257
    assert out["w_prime_j"] == 13515
    assert out["lower_bound"] is True and out["confidence"] == "low" and out["w_prime_rough"] is True
    assert [w["duration_s"] for w in out["windows"]] == [180, 420, 720] and out["flags"] == []


def test_critical_power_takes_each_best_from_any_ride_and_flags_mixed_sources() -> None:
    out = cy.critical_power([effort_ride(1, 330, 250, 240), effort_ride(2, 300, 290, 275, env="indoor")])
    assert [w["activity"] for w in out["windows"]] == [1, 2, 2]
    assert out["flags"] == [cy.MIXED_FLAG] and out["power_w"] == 257


def test_critical_power_gates() -> None:
    flat = cy.critical_power([effort_ride(1, 250, 250, 250)])       # W' = 0
    assert flat["status"] == "insufficient_data" and "W'" in flat["reasons"][0]
    assert flat["rejected_fit"]["w_prime_j"] == 0
    short = cy.critical_power([ride(1, table((400, 250)))])
    assert short["status"] == "insufficient_data" and short["reasons"] == ["no 420 s window", "no 720 s window"]


def test_declared_efforts_make_it_not_a_lower_bound() -> None:
    efforts = [{"activity": 9, "date": "2026-12-01", "duration_s": d, "power_w": p}
               for d, p in ((180, 330.0), (420, 290.0), (720, 275.0))]
    training = effort_ride(1, 300, 270, 262)        # below the model
    out = cy.critical_power([training], efforts=efforts)
    assert out["lower_bound"] is False and out["confidence"] == "medium" and out["power_w"] == 257
    assert out["points"] == 3 and out["exceeded"] == [] and out["reasons"] == []
    strong = cy.critical_power([effort_ride(2, 300, 270, 280)], efforts=efforts)
    assert [w["duration_s"] for w in strong["exceeded"]] == [720]       # 280 > 256.6 + 13515 / 720
    # two declared efforts do not span the range: they join the windows and the fit stays a lower bound
    two = cy.critical_power([training], efforts=efforts[:2])
    assert two["lower_bound"] is True and two["points"] == 5
    # the ride of a stored effort gives no windows
    own = cy.critical_power([effort_ride(9, 400, 400, 400)], efforts=efforts)
    assert own["rides"] == [{"id": 9, "used": False, "reason": "counts through its stored effort"}]


# --- C2 ---

def steady_ride(id_, powers, line=lambda p: 80 + 0.30 * p, **kw):
    """600 s warm-up, then 360 s at each power with HR on the line."""
    parts = [(600, 100)] + [(360, p) for p in powers]
    bounds, t = [], 600
    for p in powers:
        bounds.append((t, t + 360, p))
        t += 360
    hr = lambda t: next((line(p) for a, b, p in bounds if a <= t < b), 100)   # noqa: E731
    return ride(id_, table(*parts, hr=hr), **kw)


def test_hr_power_worked_example() -> None:
    rides = [steady_ride(1, [120, 150, 180]), steady_ride(2, [200, 220, 240]), steady_ride(3, [130, 170, 210])]
    c2 = cy.hr_power(rides)
    assert c2["status"] == "ok" and c2["n"] == 9 and c2["n_rides"] == 3
    assert c2["a"] == pytest.approx(80) and c2["b"] == pytest.approx(0.30) and c2["see"] == pytest.approx(0, abs=1e-6)
    assert (c2["p_min"], c2["p_max"]) == (120, 240)
    assert cy.hr_at(c2, 257) == 157 and cy.power_at(c2, 137) == 190
    assert cy.hr_at(c2, 100) is None                                    # below 0.9 x the lowest segment
    out = cy.lt2({"status": "ok", "cp_w": 256.56, "power_w": 257, "confidence": "low", "lower_bound": True}, c2)
    assert out["hr"] == 157 and out["method"] == "C1+C2"
    far = cy.lt2({"status": "ok", "cp_w": 300.0, "power_w": 300, "confidence": "low", "lower_bound": True}, c2)
    assert far["hr"] is None and far["method"] == "C1" and "below 0.9 x CP" in far["notes"][0]


def test_hr_power_requirements_and_wrist() -> None:
    few = cy.hr_power([steady_ride(1, [120, 150, 180])])
    assert few["status"] == "insufficient_data"
    assert few["reasons"] == ["3 steady segments, need 8", "segments from 1 different rides, need 3"]
    narrow = cy.hr_power([steady_ride(i, [200, 210, 220]) for i in (1, 2, 3)])
    assert narrow["reasons"] == ["power range below 50 W"]
    wrist = cy.hr_power([steady_ride(1, [120, 150, 180], source="wrist")])
    assert wrist["rides"] == [{"id": 1, "used": False, "reason": cy.WRIST_REASON}]
    assert cy.hr_power([steady_ride(1, [120, 150, 180], source="unknown")])["n"] == 3   # a virtual ride counts


def test_hr_power_rejects_surging_and_coasting_segments() -> None:
    surge = lambda t: 300 if (t // 120) % 2 else 100      # noqa: E731  2 min on, 2 min off
    assert cy.hr_power([ride(1, table((600, 100), (720, surge), hr=140))])["n"] == 0
    coast = lambda t: 0 if t % 10 == 0 else 220           # noqa: E731  10 % zeros
    assert cy.hr_power([ride(1, table((600, 100), (720, coast), hr=140))])["n"] == 0


def test_indoor_offset_is_the_mean_residual_of_indoor_segments() -> None:
    rides = [steady_ride(1, [120, 150, 180, 210, 240]), steady_ride(2, [130, 160, 190, 220]),
             steady_ride(3, [140, 170, 200], line=lambda p: 86 + 0.30 * p, env="indoor")]
    c2 = cy.hr_power(rides)
    assert c2["indoor_offset_bpm"] > 3 and cy.hr_power(rides[:2] + [steady_ride(4, [140, 170, 200])])["indoor_offset_bpm"] is None


# --- C5 ---

def long_ride(id_, power, hr1, hr2, seconds=3600, **kw):
    """900 s warm-up, then `seconds` at constant power; HR steps from hr1 to hr2 at half time."""
    half = 900 + seconds // 2
    return ride(id_, table((900, 100), (seconds, power), hr=lambda t: hr1 if t < half else hr2), **kw)


def test_drift_segment_evidence_row() -> None:
    low = cy.drift_segment(long_ride(1, 180, 130, 133))
    assert low["h"] == 130 and low["p"] == 180 and low["label"] == "below"
    assert low["drift"] == pytest.approx(2.31, abs=0.01) and low["bounds"] == [900, 4500] and low["length_s"] == 3600
    assert low["temperature"] == "unknown" and low["env"] == "outdoor"
    high = cy.drift_segment(long_ride(2, 210, 140, 150))
    assert high["label"] == "above" and high["drift"] == pytest.approx(7.14, abs=0.01)


def test_drift_segment_rejections() -> None:
    assert cy.drift_segment(long_ride(1, 180, 130, 133, seconds=2400))["rejected"] == "segment shorter than 2700 s"
    assert cy.drift_segment(long_ride(1, 180, 130, 133, source="wrist"))["rejected"] == cy.WRIST_REASON
    assert cy.drift_segment(ride(1, table((900, 100), (3600, 180))))["rejected"] == "HR or power missing in the segment"
    hot = long_ride(1, 180, 130, 133)
    for r in hot["table"]:
        r["temp"] = 26.0
    assert cy.drift_segment(hot)["rejected"] == "mean temperature >= 24 C"
    uneven = lambda t: 150 if (t // 300) % 2 else 220     # noqa: E731
    # 5 min on, 5 min off: only the 300 s inside one block is steady
    assert cy.drift_segment(ride(1, table((900, 100), (3600, uneven), hr=130)))["rejected"] == "segment shorter than 2700 s"
    assert cy.drift_segment(ride(1, table((1000, 100), hr=130)))["rejected"] == "no steady segment"


def test_drift_segment_ends_at_a_pause() -> None:
    r = long_ride(1, 180, 130, 133, seconds=3000)
    r["table"] += table((1200, 180), hr=133, start=3900 + 30)       # 30 s pause, then more riding
    assert cy.drift_segment(r)["bounds"] == [900, 3900]


def cand(id_, start, duration=7200, **kw):
    return {"activityId": id_, "activityType": "road_biking", "avgPower": 180.0, "averageHR": 135.0,
            "startTimeLocal": start, "duration": duration, **kw}


def test_drift_candidate() -> None:
    a = cand(1, "2026-12-02 09:00:00")
    assert cy.drift_candidate(a, [a]) is True
    assert cy.drift_candidate(cand(2, "2026-12-02 09:00:00", duration=3000), []) is False
    assert cy.drift_candidate({**a, "avgPower": None}, []) is False and cy.drift_candidate({**a, "averageHR": None}, []) is False
    hard = cand(3, "2026-12-01 10:00:00", trainingStressScore=160.0)
    assert cy.drift_candidate(a, [a, hard]) is False                   # 23 h after a hard ride
    assert cy.drift_candidate(cand(4, "2026-12-02 11:00:00"), [hard]) is True
    race = {"activityId": 5, "activityType": "running", "startTimeLocal": "2026-12-01 12:00:00", "eventType": {"typeKey": "race"}}
    assert cy.drift_candidate(a, [a, race]) is False
    assert cy.drift_candidate(hard, [hard]) is True                    # a row never excludes itself


def ev(h, p, label, **kw):
    return {"id": h, "h": h, "p": p, "drift": 2.0 if label == "below" else 7.0, "label": label, "length_s": 3600,
            "env": "outdoor", "hr_source": "strap", **kw}


def test_lt1_bounds_hr_and_power() -> None:
    rows = [ev(132, 170, "below"), ev(136, 180, "below"), ev(138, 185, "below"),
            ev(146, 200, "above"), ev(149, 210, "above"), ev(152, 220, "above")]
    out = cy.lt1_bounds(rows)
    assert out["status"] == "ok" and out["hr"] == 142 and out["confidence"] == "medium"
    assert out["hr_bounds"]["bounds"] == {"lower": 138, "upper": 146} and out["hr_bounds"]["gap"] == 8
    assert out["power_bounds"]["bounds"] == {"lower": 185, "upper": 200} and out["power_w"] == 193
    assert out["n"] == 6 and out["indoor"] == 0


def test_lt1_bounds_one_sided_and_line_fallbacks() -> None:
    one = cy.lt1_bounds([ev(132, 170, "below"), ev(138, 185, "below")])
    assert one["status"] == "insufficient_data" and one["hr"] is None and one["power_w"] is None
    assert one["hr_bounds"]["bounds"]["lower"] == 138 and "LT1 >= 138 bpm" in one["notes"] and "LT1 >= 185 W" in one["notes"]
    # HR bounds fine, power bounds too wide: power comes from the line
    wide = [ev(136, 150, "below"), ev(138, 160, "below"), ev(146, 230, "above"), ev(149, 240, "above")]
    c2 = {"status": "ok", "a": 80.0, "b": 0.30, "p_min": 120.0, "p_max": 240.0}
    out = cy.lt1_bounds(wide, c2)
    assert out["hr"] == 142 and out["power_bounds"]["status"] == "insufficient_data" and out["power_w"] == 207
    assert out["confidence"] == "medium" and "read off the HR-power line" in out["notes"][-1]
    assert cy.lt1_bounds(wide)["power_w"] is None
    assert cy.lt1_bounds([{**e, "hr_source": "wrist"} for e in wide])["confidence"] == "low"
    assert cy.lt1_bounds([])["reasons"] == ["no accepted rides"]


# --- C3 and the LT1 choice ---

C1 = {"status": "ok", "cp_w": 256.56, "power_w": 257, "confidence": "low", "lower_bound": True}
LINE = {"status": "ok", "a": 80.0, "b": 0.30, "p_min": 120.0, "p_max": 240.0}


def test_lt1_proxy_worked_example() -> None:
    c3 = cy.lt1_proxy(C1, LINE)
    assert c3["power_w"] == 180 and c3["hr"] == 134 and c3["confidence"] == "low"
    assert c3["proxy"] is True and c3["lower_bound"] is True
    assert cy.lt1_proxy(C1, None)["hr"] is None
    assert cy.lt1_proxy({"status": "insufficient_data"}, LINE)["status"] == "insufficient_data"


def test_lt1_prefers_drift_evidence_over_the_proxy() -> None:
    c3 = cy.lt1_proxy(C1, LINE)
    c5 = {"status": "ok", "hr": 142, "power_w": 193, "confidence": "medium", "notes": []}
    assert cy.lt1(c5, c3) == {"status": "ok", "hr": 142, "power_w": 193, "method": "C5", "confidence": "medium",
                              "proxy": False, "notes": [], "reasons": []}
    none = {"status": "insufficient_data", "notes": ["LT1 >= 138 bpm"], "reasons": ["one-sided evidence: only below rides"]}
    out = cy.lt1(none, c3)
    assert out["method"] == "C3" and out["proxy"] is True and out["power_w"] == 180 and out["confidence"] == "low"
    assert out["notes"] == ["LT1 >= 138 bpm", "LT1 is a proxy (0.7 x CP): ride the drift test at 180 W"]
    assert cy.lt1(none, None)["status"] == "insufficient_data"


# --- field tests ---

def laps_at(*lengths):
    out, t = [], 0
    for n in lengths:
        out.append({"startTimeGMT": f"2026-12-01T07:{t // 60:02d}:{t % 60:02d}" if t < 3600 else
                    f"2026-12-01T{7 + t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}", "duration": float(n)})
        t += n
    return out


def test_drift_test_verdicts() -> None:
    laps = laps_at(900, 3600, 600)
    half = 900 + 1800
    make = lambda p, h1, h2: table((900, 120), (3600, p), (600, 100), hr=lambda t: h1 if t < half else h2)   # noqa: E731
    at = cy.drift_test(make(190, 134, 140), laps=laps)
    assert at["status"] == "ok" and at["verdict"] == "at LT1" and at["drift_pct"] == pytest.approx(4.48, abs=0.01)
    assert at["lt1"] == {"hr": 134, "power_w": 190} and at["saveable"] is True and at["confidence"] == "medium"
    assert at["bounds"] == [900.0, 4500.0] and at["retest_power_w"] is None and at["temperature"] == "unknown"
    below = cy.drift_test(make(170, 126, 128), laps=laps)
    assert below["verdict"] == "below LT1" and below["retest_power_w"] == 180 and below["lt1"] is None and not below["saveable"]
    above = cy.drift_test(make(215, 146, 157), laps=laps)
    assert above["verdict"] == "above LT1" and above["retest_power_w"] == 205
    nolaps = cy.drift_test(make(190, 134, 140), laps=[])
    assert nolaps["bounds"] == [900, 4500] and nolaps["verdict"] == "at LT1"


def test_drift_test_rejections_and_uneven_power() -> None:
    laps = laps_at(900, 3600)
    assert cy.drift_test(table((900, 120), (1800, 190), hr=134), laps=laps_at(900, 1800))["reasons"] == ["steady part shorter than 2400 s"]
    coast = lambda t: 0 if t % 10 == 0 else 200       # noqa: E731
    assert "coasting" in cy.drift_test(table((900, 120), (3600, coast), hr=134), laps=laps)["reasons"][0]
    assert cy.drift_test(table((900, 120), (3600, 190)), laps=laps)["reasons"] == ["HR or power missing in the steady part"]
    paused = table((900, 120), (1500, 190), hr=134) + table((2000, 190), hr=138, start=2500)
    assert "paused time above 60 s" in cy.drift_test(paused, laps=laps)["reasons"]
    half = 900 + 1800
    surge = lambda t: 240 if (t // 300) % 2 else 140  # noqa: E731
    uneven = cy.drift_test(table((900, 120), (3600, surge), hr=lambda t: 134 if t < half else 140), laps=laps)
    assert uneven["verdict"] == "at LT1" and uneven["uneven_power"] is True and uneven["saveable"] is False
    assert uneven["reasons"] == ["uneven power"] and uneven["confidence"] is None


def cp_ride(p720=275, p420=290, p180=330):
    """Warm-up 1200 s, then the efforts with 1800 s easy between them."""
    return (table((1200, 120), (720, p720), (1800, 100), (420, p420), (1800, 100), (180, p180), (600, 100), hr=150),
            laps_at(1200, 720, 1800, 420, 1800, 180, 600))


def test_cp_test_worked_example() -> None:
    tbl, laps = cp_ride()
    out = cy.cp_test(tbl, laps=laps)
    assert out["status"] == "ok" and out["power_w"] == 257 and out["w_prime_j"] == 13515 and out["saveable"] is True
    assert [(e["target_s"], e["duration_s"], e["power_w"]) for e in out["efforts"]] == [(180, 180, 330.0), (420, 420, 290.0), (720, 720, 275.0)]
    assert out["confidence"] == "medium" and out["w_prime_rough"] is True


def test_cp_test_needs_three_lap_efforts() -> None:
    tbl, laps = cp_ride()
    two = cy.cp_test(tbl, laps=laps[:5])
    assert two["status"] == "rejected" and two["reasons"] == ["no pause-free lap of about 180 s"]
    assert [e["target_s"] for e in two["efforts"]] == [420, 720]                 # the valid efforts are still reported
    assert cy.cp_test(tbl, laps=[])["reasons"] == [f"no pause-free lap of about {T} s" for T in (180, 420, 720)]
    flat_tbl, flat_laps = cp_ride(250, 250, 250)
    assert "W'" in cy.cp_test(flat_tbl, laps=flat_laps)["reasons"][0]
    # the hardest matching lap counts: a 700 s warm-up lap at 150 W does not replace the 720 s effort
    tbl2 = table((700, 150), (720, 275), (1800, 100), (420, 290), (1800, 100), (180, 330), hr=150)
    assert cy.cp_test(tbl2, laps=laps_at(700, 720, 1800, 420, 1800, 180))["power_w"] == 257


def test_race_effort_classes() -> None:
    tbl, laps = cp_ride()
    short = cy.race_effort(tbl, laps=laps, lap_range=(4, 4))
    assert short["class"] == "effort" and short["effort_point"] is True and short["saveable"] is False
    assert (short["duration_s"], short["power_w"]) == (420, 290.0)
    half = 600 + 900
    tt_tbl = table((600, 120), (1800, 250), (300, 100), hr=lambda t: 160 if t < half else 166)
    tt = cy.race_effort(tt_tbl, laps=laps_at(600, 1800, 300), lap_range=(2, 2))
    assert tt["class"] == "tt" and tt["lt2"] == {"hr": 165, "power_w": None} and tt["saveable"] is True
    assert tt["ftp_20min_rule_w"] == 238 and tt["confidence"] == "low" and tt["power_w"] == 250.0
    whole = cy.race_effort(table((5000, 200), hr=150), laps=[], lap_range=None)
    assert whole["class"] == "check" and whole["saveable"] is False and "check only" in whole["reasons"][0]
    assert cy.race_effort(tbl, laps=laps, lap_range=(7, 9))["status"] == "rejected"
    paused = table((200, 300)) + table((200, 300), start=300)
    assert "paused inside the effort" in cy.race_effort(paused, laps=[], lap_range=None)["reasons"][0]


def test_test_workouts_build() -> None:
    from pace.workout import build_workout
    drift = cy.test_workout("drift", lt1_power=190, from_record=True)
    assert drift["sport"] == "cycling" and drift["steps"][2]["target"] == {"power": "185-195"}
    feel = cy.test_workout("drift", lt1_power=None, from_record=False)
    assert "target" not in feel["steps"][2]
    cp = cy.test_workout("cp", lt1_power=None, from_record=False)
    assert [s["duration"] for s in cp["steps"] if s["type"] == "interval"] == ["12m", "7m", "3m"]
    for dsl in (drift, feel, cp):
        assert build_workout(dsl)["sportType"]["sportTypeKey"] == "cycling"
    with pytest.raises(ValueError):
        cy.test_workout("ramp", lt1_power=None, from_record=False)


# --- three-zone time and work ---

def test_power_bands_count_seconds_by_power_and_skip_pauses() -> None:
    rows = table((600, 150), (300, 200), (120, 254), (60, 0))
    rows += table((300, 300), start=rows[-1]["t"] + 600)          # a 10-minute pause, then 5 min hard
    rows[10]["power"] = None                                      # a dropout is not counted, nor the second before it
    assert cy.power_bands(rows, 178, 254) == {"below_lt1": 600 - 2 + 60, "lt1_cp": 300, "above_cp": 120 + 300}
    assert cy.power_bands(table((60, None)), 178, 254) is None and cy.power_bands([], 178, 254) is None


def test_work_kj_is_average_power_times_timer_time() -> None:
    row = {"activityType": {"typeKey": "road_biking"}, "avgPower": 189.0, "duration": 6305.5}
    assert cy.work_kj(row) == pytest.approx(1191.7, abs=0.1)
    assert cy.work_kj({**row, "avgPower": None}) is None and cy.work_kj({**row, "duration": None}) is None
    assert cy.work_kj({**row, "activityType": "running"}) is None          # running power is another measure


# --- review fixes ---

def test_hr_at_cp_needs_the_line_to_reach_cp() -> None:
    line = {"a": 80.0, "b": 0.30, "p_min": 120.0, "p_max": 180.0}
    assert cy.hr_at_cp(line, 300) is None and cy.hr_at(line, 300) == 170      # the plain read would extrapolate
    assert cy.hr_at_cp({**line, "p_max": 270.0}, 300) == 170
    assert cy.hr_at_cp(None, 300) is None and cy.hr_at_cp({"a": 80.0, "b": 0.3, "p_min": 120.0}, 300) is None


def test_declared_efforts_that_give_no_fit_fall_back_to_the_ride_windows() -> None:
    flat = [{"activity": 9, "date": "2026-12-01", "duration_s": d, "power_w": p}
            for d, p in ((180, 280.0), (420, 275.0), (720, 270.0))]           # W' about 2,800 J: below the gate
    out = cy.critical_power([effort_ride(1, 330, 290, 275)], efforts=flat)
    assert out["status"] == "ok" and out["lower_bound"] is True and out["confidence"] == "low"
    assert any("declared efforts alone gave no valid fit" in n for n in out["reasons"])
    alone = cy.critical_power([ride(1, table((400, 250)))], efforts=flat)     # no full set of windows to fall back on
    assert alone["status"] == "insufficient_data" and "W'" in alone["reasons"][0] and alone["rejected_fit"]


def test_drift_test_ignores_bike_auto_laps() -> None:
    half = 900 + 1800
    tbl = table((900, 120), (3600, 190), (600, 100), hr=lambda t: 134 if t < half else 140)
    out = cy.drift_test(tbl, laps=laps_at(*[600] * 8, 300))                   # 10-minute auto-laps: none is the test lap
    assert out["status"] == "ok" and out["bounds"] == [900, 4500] and out["verdict"] == "at LT1"
