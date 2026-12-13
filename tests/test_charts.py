import struct
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

from pace.charts import plan as plan_chart
from pace.charts import recovery, sleep, volume
from pace.load import aggregate
from pace.matching import match

TODAY = date(2026, 11, 18)  # a Wednesday


def _png_size(path: Path) -> tuple[int, int]:
    raw = path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", raw[16:24])


def _act(aid: int, day: str, km: float, elev: float = 0.0, typ: str = "running") -> dict:
    return {"activityId": aid, "startTimeLocal": f"{day} 07:00:00", "activityType": typ,
            "distance": km * 1000, "elevationGain": elev, "movingDuration": km * 360}


def _session(sid: int, day: str, km: float | None, *, status: str = "planned", intensity: str = "easy",
             sport: str = "running", elev: float | None = None) -> dict:
    return {"id": sid, "date": day, "title": f"s{sid}", "sport": sport, "intensity": intensity, "status": status,
            "target": {"duration_s": km * 360 if km else None, "distance_m": km * 1000 if km else None,
                       "elevation_m": elev}}


def _volume_data() -> dict:
    acts = [_act(1, "2026-11-03", 10, 50), _act(2, "2026-11-08", 15, 200), _act(3, "2026-11-12", 8, 30),
            _act(4, "2026-11-17", 12, 100), _act(5, "2026-11-04", 30, 500, typ="cycling")]
    sessions = [_session(10, "2026-11-20", 10, elev=80), _session(11, "2026-11-22", 18, elev=300),
                _session(12, "2026-11-25", 12, elev=100)]
    data = aggregate(acts, sessions, start=date(2026, 11, 2), end=date(2026, 11, 29), today=TODAY, sport="running")
    return {**data, "today": TODAY.isoformat()}


def test_volume_png_size_and_summary(tmp_path) -> None:
    data = _volume_data()
    out = tmp_path / "v.png"
    summary = volume.render(data, out, metric="km")
    assert _png_size(out) == (1200, 675)
    assert summary["metric"] == "km" and summary["sport"] == "running" and summary["empty"] is False
    expected = [{"week": w["week"], "actual": w["actual"]["km"] if w["actual"] else None,
                 "projected": w["projected"]["km"]} for w in data["weeks"]]
    assert summary["weeks"] == expected
    assert summary["weeks"][2] == {"week": "2026-W47", "actual": 12.0, "projected": 40.0}
    assert summary["weeks"][3]["actual"] is None
    today_row = next(d for d in data["days"] if d["date"] == TODAY.isoformat())
    assert summary["rolling7_today"] == today_row["rolling7"]["km"]


def test_volume_metric_switch(tmp_path) -> None:
    data = _volume_data()
    summary = volume.render(data, tmp_path / "e.png", metric="elev")
    assert summary["metric"] == "elev"
    assert [w["projected"] for w in summary["weeks"]] == [w["projected"]["elev_m"] for w in data["weeks"]]
    assert summary["weeks"][0]["actual"] == 250.0


def test_volume_rolling7_today_outside_range(tmp_path) -> None:
    data = {**_volume_data(), "today": "2027-01-10"}
    assert volume.render(data, tmp_path / "v.png", metric="hours")["rolling7_today"] is None


def test_plan_status_counts(tmp_path) -> None:
    sessions = [_session(1, "2026-11-10", 10), _session(2, "2026-11-12", 10), _session(3, "2026-11-14", 10),
                _session(4, "2026-11-15", None, intensity="rest"), _session(5, "2026-11-16", 10, status="skipped"),
                _session(6, "2026-11-13", None, sport="strength"), _session(7, "2026-11-22", 12)]
    acts = [_act(100, "2026-11-10", 10), _act(101, "2026-11-12", 5), _act(102, "2026-11-11", 6)]
    matched = match(sessions, acts, today=TODAY)
    data = {**matched, "range": {"from": "2026-11-04", "to": "2026-12-02"}, "today": TODAY.isoformat()}
    out = tmp_path / "p.png"
    summary = plan_chart.render(data, out)
    assert _png_size(out) == (1200, 675)
    expected: dict[str, int] = {}
    for d in matched["days"]:
        for s in d["sessions"]:
            expected[s["status"]] = expected.get(s["status"], 0) + 1
    assert summary["counts"] == expected
    assert expected == {"done": 1, "modified": 1, "missed": 1, "rest": 1, "skipped": 1, "unconfirmed": 1,
                        "planned": 1}
    assert summary["unplanned"] == 1 and summary["empty"] is False


def test_empty_data_note(tmp_path) -> None:
    data = aggregate([], [], start=date(2026, 11, 2), end=date(2026, 11, 29), today=TODAY, sport="running")
    out = tmp_path / "v.png"
    summary = volume.render({**data, "today": TODAY.isoformat()}, out, metric="km")
    assert _png_size(out) == (1200, 675) and summary["empty"] is True

    out = tmp_path / "p.png"
    data = {**match([], [], today=TODAY), "range": {"from": "2026-11-04", "to": "2026-12-02"},
            "today": TODAY.isoformat()}
    summary = plan_chart.render(data, out)
    assert _png_size(out) == (1200, 675)
    assert summary == {"counts": {}, "unplanned": 0, "empty": True}


def test_import_is_lazy() -> None:
    code = ("import sys, pace.cli, pace.charts, pace.commands.chart, pace.commands.schema; "
            "assert 'matplotlib' not in sys.modules, 'matplotlib imported'")
    subprocess.run([sys.executable, "-c", code], check=True)


def _night(day: date, *, deep=2760, light=18480, rem=9300, awake=180, rhr=45, hrv=None, hrv_7d=None, score=None):
    return {"date": day.isoformat(), "sleep_s": None if deep is None else deep + light + rem, "deep_s": deep,
            "light_s": light, "rem_s": rem, "awake_s": awake, "rhr": rhr, "avg_hr": 52, "hrv": hrv,
            "hrv_7d": hrv_7d, "score": score}


def _sleep_data(**kw) -> dict:
    rows = [_night(date(2026, 11, 4) + timedelta(days=i), rhr=44 + i % 3, **kw) for i in range(14)]
    return {"rows": rows, "range": {"from": "2026-11-04", "to": "2026-11-17"}, "today": TODAY.isoformat()}


def test_recovery_hides_hrv_when_null(tmp_path) -> None:
    out = tmp_path / "r.png"
    summary = recovery.render(_sleep_data(), out)
    assert _png_size(out) == (1200, 675)
    assert summary["hrv_available"] is False and summary["empty"] is False
    assert len(summary["days"]) == 14 and "hrv" not in summary["days"][0]
    assert summary["days"][0]["rhr_7d"] == 44.0
    assert summary["days"][6]["rhr_7d"] == round((44 + 45 + 46 + 44 + 45 + 46 + 44) / 7, 2)
    assert summary["rhr_7d_latest"] == summary["days"][-1]["rhr_7d"]


def test_recovery_shows_hrv_with_values(tmp_path) -> None:
    out = tmp_path / "r.png"
    summary = recovery.render(_sleep_data(hrv=62, hrv_7d=60), out)
    assert summary["hrv_available"] is True
    assert summary["days"][0]["hrv"] == 62 and summary["days"][0]["hrv_7d"] == 60
    assert _png_size(out) == (1200, 675)


def test_recovery_lead_in_rows_feed_mean_but_are_not_shown(tmp_path) -> None:
    data = _sleep_data()
    data["rows"] = [_night(date(2026, 11, 1), rhr=50), *data["rows"]]
    summary = recovery.render(data, tmp_path / "r.png")
    assert summary["days"][0]["date"] == "2026-11-04"
    assert summary["days"][0]["rhr_7d"] == round((50 + 44) / 2, 2)


def test_sleep_chart_summary(tmp_path) -> None:
    out = tmp_path / "s.png"
    data = _sleep_data()
    data["rows"][3] = _night(date(2026, 11, 7), deep=None, light=None, rem=None, awake=None, rhr=None)
    summary = sleep.render(data, out)
    assert _png_size(out) == (1200, 675)
    assert len(summary["nights"]) == 14 and summary["empty"] is False and summary["score_available"] is False
    assert summary["nights"][0] == {"date": "2026-11-04", "sleep_h": 8.48, "deep_h": 0.77, "light_h": 5.13,
                                    "rem_h": 2.58, "awake_h": 0.05, "score": None}
    assert summary["nights"][3]["sleep_h"] is None
    assert summary["sleep_7d_mean_h"] == 8.48
    scored = sleep.render(_sleep_data(score=80), tmp_path / "s2.png")
    assert scored["score_available"] is True and scored["nights"][0]["score"] == 80


def test_recovery_empty_note(tmp_path) -> None:
    data = {"rows": [], "range": {"from": "2026-11-04", "to": "2026-11-17"}, "today": TODAY.isoformat()}
    out = tmp_path / "r.png"
    summary = recovery.render(data, out)
    assert _png_size(out) == (1200, 675)
    assert summary == {"days": [], "rhr_7d_latest": None, "hrv_available": False, "empty": True}
    assert sleep.render(data, tmp_path / "s.png")["empty"] is True


def test_volume_without_plan_stops_line_at_today(tmp_path) -> None:
    acts = [_act(1, "2026-11-03", 10), _act(4, "2026-11-17", 12)]
    data = aggregate(acts, [], start=date(2026, 11, 2), end=date(2026, 11, 29), today=TODAY, sport="running")
    data = {**data, "today": TODAY.isoformat()}
    summary = volume.render(data, tmp_path / "v.png", metric="km")
    assert summary["plan_ahead"] is False and summary["empty"] is False
    assert volume.render(_volume_data(), tmp_path / "v2.png", metric="km")["plan_ahead"] is True


def test_volume_no_dashed_segment_without_plan(tmp_path, monkeypatch) -> None:
    from matplotlib.axes import Axes

    styles = []
    orig = Axes.plot

    def spy(self, *a, **kw):
        styles.append(kw.get("linestyle"))
        return orig(self, *a, **kw)

    monkeypatch.setattr(Axes, "plot", spy)
    acts = [_act(4, "2026-11-17", 12)]
    data = aggregate(acts, [], start=date(2026, 11, 2), end=date(2026, 11, 29), today=TODAY, sport="running")
    volume.render({**data, "today": TODAY.isoformat()}, tmp_path / "v.png", metric="km")
    assert styles == [None]
    styles.clear()
    volume.render(_volume_data(), tmp_path / "v2.png", metric="km")
    assert len(styles) == 2 and styles[1] is not None


def test_volume_current_week_label_hidden_when_zero(tmp_path, monkeypatch) -> None:
    from matplotlib.axes import Axes

    labels = []
    orig = Axes.annotate

    def spy(self, text, *a, **kw):
        labels.append(text)
        return orig(self, text, *a, **kw)

    monkeypatch.setattr(Axes, "annotate", spy)
    data = aggregate([_act(1, "2026-11-03", 10)], [], start=date(2026, 11, 2), end=date(2026, 11, 29), today=TODAY,
                     sport="running")
    volume.render({**data, "today": TODAY.isoformat()}, tmp_path / "v.png", metric="km")
    assert not any("/" in t for t in labels)
    volume.render(_volume_data(), tmp_path / "v2.png", metric="km")
    assert any("/" in t for t in labels)


def test_weight_trailing_mean(tmp_path) -> None:
    from pace.charts import weight

    day = date(2026, 11, 10)
    rows = [{"date": (day - timedelta(days=d)).isoformat(), "kg": kg}
            for d, kg in ((8, 70.0), (6, 69.0), (3, 68.0), (0, 67.0))]
    rows.sort(key=lambda r: r["date"])
    data = {"rows": rows, "range": {"from": (day - timedelta(days=3)).isoformat(), "to": day.isoformat()},
            "today": day.isoformat()}
    out = tmp_path / "w.png"
    summary = weight.render(data, out)
    assert _png_size(out) == (1200, 675)
    # Nov 7 averages the lead-in rows 70, 69 and 68 (Nov 1-7); Nov 10 covers Nov 4-10: 69, 68, 67
    assert [p["kg_7d"] for p in summary["points"]] == [69.0, 68.0]
    assert summary["first"] == 68.0 and summary["last"] == 67.0 and summary["mean"] == 67.5
    assert summary["count"] == 2 and summary["empty"] is False


def test_weight_empty_note(tmp_path) -> None:
    from pace.charts import weight

    day = date(2026, 11, 10)
    out = tmp_path / "w.png"
    summary = weight.render({"rows": [], "range": {"from": "2026-11-01", "to": day.isoformat()},
                             "today": day.isoformat()}, out)
    assert _png_size(out) == (1200, 675)
    assert summary == {"points": [], "first": None, "last": None, "mean": None, "count": 0, "empty": True}


def _zoned(aid: int, day: str, typ: str, zones: tuple[float, ...]) -> dict:
    return {"activityId": aid, "startTimeLocal": f"{day} 07:00:00", "activityType": typ,
            **{f"hrTimeInZone_{i}": s for i, s in enumerate(zones, 1)}}


def test_intensity_zone_sums(tmp_path) -> None:
    from pace.charts import intensity

    data = {"activities": [_zoned(1, "2026-11-10", "running", (600, 1200, 300, 0, 0)),
                           _zoned(2, "2026-11-12", "trail_running", (0, 600, 600, 60, 0)),
                           _zoned(3, "2026-11-11", "cycling", (3600, 0, 0, 0, 0))],
            "sessions": [_session(1, "2026-11-11", None, intensity="easy"),
                         _session(2, "2026-11-13", None, intensity="hard"),
                         _session(3, "2026-11-14", None, intensity="easy", status="skipped")],
            "sport": "running", "range": {"from": "2026-11-09", "to": "2026-11-15"}, "today": "2026-11-12"}
    data["sessions"][0]["target"] = {"duration_s": 3000}
    out = tmp_path / "i.png"
    summary = intensity.render(data, out)
    assert _png_size(out) == (1200, 675)
    [week] = summary["weeks"]
    assert week["week"] == "2026-W46" and week["zones_s"] == [600, 1800, 900, 60, 0]
    assert week["planned_s"] == {"easy": 3000, "moderate": 0, "hard": 0} and week["planned_missing"] == 1
    assert week["low_share"] == round(2400 / 3360, 2)
    everything = intensity.render({**data, "sport": "all"}, out)
    assert everything["weeks"][0]["zones_s"][0] == 4200


def _details(speeds: list[float]) -> dict:
    keys = ("directTimestamp", "directHeartRate", "directSpeed", "sumDistance", "directElevation")
    rows = []
    for i, v in enumerate(speeds):
        rows.append({"metrics": [1_700_000_000_000 + i * 60_000, 140 + i, v, sum(speeds[:i]) * 60.0, 100 + i]})
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(keys)],
            "activityDetailMetrics": rows}


def _activity_data(family_: str, speeds: list[float]) -> dict:
    return {"details": _details(speeds), "family": family_, "id": 9, "range": {"from": "2026-11-10", "to": "2026-11-10"},
            "info": {"summaryDTO": {"distance": 3000.0, "movingDuration": 900.0, "averageSpeed": 3.3333,
                                    "averageHR": 150, "elevationGain": 12.0}}}


def test_activity_chart_running_pace(tmp_path) -> None:
    from pace.charts import activity

    out = tmp_path / "a.png"
    summary = activity.render(_activity_data("running", [3.0, 3.5, 0.2, 3.3, 3.4]), out)
    assert _png_size(out) == (1200, 675)
    assert summary["avg_pace_min_km"] == 5.0 and "avg_speed_kmh" not in summary
    assert summary["distance_km"] == 3.0 and summary["moving_time_s"] == 900
    assert summary["avg_hr"] == 150 and summary["elevation_gain_m"] == 12 and summary["empty"] is False


def test_activity_chart_cycling_speed(tmp_path) -> None:
    from pace.charts import activity

    out = tmp_path / "a.png"
    summary = activity.render(_activity_data("cycling", [6.0, 7.0, 8.0]), out)
    assert _png_size(out) == (1200, 675)
    assert summary["avg_speed_kmh"] == 12.0 and "avg_pace_min_km" not in summary


def test_intensity_accepts_activity_type_dicts(tmp_path) -> None:
    from pace.charts import intensity

    run = _zoned(1, "2026-11-10", "running", (0, 600, 0, 0, 0))
    ride = _zoned(2, "2026-11-11", "cycling", (0, 900, 0, 0, 0))
    data = {"activities": [{**run, "activityType": {"typeKey": "running"}},
                           {**ride, "activityType": {"typeKey": "cycling"}}], "sessions": [], "sport": "running",
            "range": {"from": "2026-11-09", "to": "2026-11-15"}, "today": "2026-11-12"}
    assert intensity.render(data, tmp_path / "i.png")["weeks"][0]["zones_s"] == [0, 600, 0, 0, 0]


def test_volume_summary_missing_for_the_metric(tmp_path) -> None:
    data = aggregate([], [_session(1, "2026-11-20", None, elev=80), _session(2, "2026-11-21", 10)],
                     start=date(2026, 11, 16), end=date(2026, 11, 22), today=TODAY, sport="running")
    data = {**data, "today": TODAY.isoformat()}
    km = volume.render(data, tmp_path / "k.png", metric="km")
    elev = volume.render(data, tmp_path / "e.png", metric="elev")
    assert km["missing"] == 1 and elev["missing"] == 1
    # session 1 has no km target (counted missing for km) and an elevation; session 2 has km but no elevation
    assert km["empty"] is False and elev["empty"] is False
    only = aggregate([], [_session(3, "2026-11-20", None)], start=date(2026, 11, 16), end=date(2026, 11, 22),
                     today=TODAY, sport="running")
    summary = volume.render({**only, "today": TODAY.isoformat()}, tmp_path / "m.png", metric="km")
    assert summary["empty"] is True and summary["missing"] == 1


def _run_details(n: int, step_s: int) -> dict:
    keys = ("directTimestamp", "directHeartRate", "directSpeed", "sumDistance", "directElevation")
    rows = [{"metrics": [1_700_000_000_000 + i * step_s * 1000, 140, 3.0, i * step_s * 3.0, 100.0]} for i in range(n)]
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(keys)],
            "activityDetailMetrics": rows}


def test_activity_bucket_is_finest_under_300_rows() -> None:
    from pace.charts import activity

    short = {"details": _run_details(2100, 1)}  # 35 min at 1 Hz
    table, bucket = activity._table(short)
    assert bucket == "1m" and len(table["rows"]) <= 300 and len(table["rows"]) >= 35
    sparse = {"details": _run_details(210, 10)}  # 35 min at 0.1 Hz: raw samples already fit
    assert activity._table(sparse)[1] == "none"
    long = {"details": _run_details(10800, 1)}  # 3 h at 1 Hz
    table, bucket = activity._table(long)
    assert bucket == "1m" and 120 < len(table["rows"]) <= 300
    ultra = {"details": _run_details(21600, 1)}  # 6 h: 1 min would be 360 rows
    assert activity._table(ultra)[1] == "5m"


def test_activity_table_built_once(tmp_path, monkeypatch) -> None:
    from pace.charts import activity

    calls = []
    orig = activity.details_table
    monkeypatch.setattr(activity, "details_table", lambda *a, **k: (calls.append(a), orig(*a, **k))[1])
    activity.render(_activity_data("running", [3.0, 3.5, 3.3]), tmp_path / "a.png")
    assert len(calls) == 1


def _titles(monkeypatch) -> list[str]:
    from pace.charts import style

    titles: list[str] = []
    orig = style.save

    def spy(fig, path):
        titles.extend(a.get_title(loc='left') for a in fig.axes if a.get_title(loc='left'))
        return orig(fig, path)

    monkeypatch.setattr(style, "save", spy)
    return titles


def test_activity_title_uses_name_and_date(tmp_path, monkeypatch) -> None:
    from pace.charts import activity

    titles = _titles(monkeypatch)
    data = _activity_data("running", [3.0, 3.5, 3.3])
    data["info"]["activityName"] = "Morning Tempo"
    activity.render(data, tmp_path / "a.png")
    assert titles[0].startswith("Morning Tempo (2026-11-10)") and "9" not in titles[0].split(":")[0].split("(")[0]
    titles.clear()
    activity.render(_activity_data("running", [3.0, 3.5, 3.3]), tmp_path / "b.png")
    assert titles[0].startswith("Activity (2026-11-10)")
    titles.clear()
    empty = _activity_data("running", [])
    empty["details"] = {"metricDescriptors": [{"key": "directTimestamp", "metricsIndex": 0}],
                        "activityDetailMetrics": []}
    activity.render(empty, tmp_path / "c.png")
    assert titles == ["Activity (2026-11-10)"]


def _ride(aid: int, day: str, power: float | None = 200.0, **kw) -> dict:
    return {"activityId": aid, "startTimeLocal": f"{day} 07:00:00", "activityType": "road_biking", "avgPower": power,
            "duration": 3600, **kw}


def test_intensity_cycling_draws_three_zone_power_time(tmp_path) -> None:
    from pace.charts import intensity

    acts = [{**_ride(1, "2026-11-10"), "hrTimeInZone_1": 3000, "hrTimeInZone_2": 600}, _ride(2, "2026-11-12"),
            _ride(3, "2026-11-13", power=None), _zoned(4, "2026-11-11", "running", (600, 0, 0, 0, 0))]
    data = {"activities": acts, "sessions": [_session(1, "2026-11-11", 10, sport="cycling")], "sport": "cycling",
            "bands": {"thresholds": {"lt1_w": 178, "cp_w": 254}, "missing": [2],
                      "bands": {1: {"below_lt1": 2700, "lt1_cp": 600, "above_cp": 300}}},
            "range": {"from": "2026-11-09", "to": "2026-11-15"}, "today": TODAY.isoformat()}
    out = tmp_path / "i.png"
    summary = intensity.render(data, out)
    assert _png_size(out) == (1200, 675) and summary["measure"] == "power"
    assert summary["power_thresholds"] == {"lt1_w": 178, "cp_w": 254}
    (week,) = summary["weeks"]
    assert week["power_bands_s"] == {"below_lt1": 2700, "lt1_cp": 600, "above_cp": 300} and week["low_share"] == 0.75
    assert week["power_bands_missing"] == 1 and week["rides_without_power"] == 1 and week["zones_s"][0] == 3000
    assert week["power_bands_share"] == {"below_lt1": 0.75, "lt1_cp": 0.17, "above_cp": 0.08}
    assert week["zones_share"] == [0.83, 0.17, 0.0, 0.0, 0.0]
    hr = intensity.render({**data, "bands": {"thresholds": None, "bands": {}, "missing": [1, 2]}}, out)
    assert hr["measure"] == "hr" and "power_bands_s" not in hr["weeks"][0] and hr["weeks"][0]["low_share"] == 1.0


def test_power_chart_takes_the_best_of_each_duration(tmp_path) -> None:
    from pace.charts import power

    rides = [_ride(1, "2026-11-10", maxAvgPower_5=900.0, maxAvgPower_300=310.4, maxAvgPower_1200=250.0),
             _ride(2, "2026-11-12", maxAvgPower_5=700.0, maxAvgPower_300=320.0)]
    data = {"rides": rides, "record": {"id": 3, "date": "2026-11-15", "source": "estimate", "method": "C1", "confidence": "low",
                                       "cp_w": 254.4, "w_prime_j": 11875},
            "efforts": [{"activity": 2, "date": "2026-11-12", "duration_s": 300, "power_w": 320.0},
                        {"activity": 9, "date": "2026-08-01", "duration_s": 720, "power_w": 280.0}],
            "range": {"from": "2026-11-01", "to": "2026-11-18"}, "today": TODAY.isoformat()}
    out = tmp_path / "p.png"
    summary = power.render(data, out)
    assert _png_size(out) == (1200, 675) and summary["rides"] == 2 and summary["empty"] is False
    assert summary["curve"] == [{"duration_s": 5, "power_w": 900, "activity_id": 1, "date": "2026-11-10"},
                                {"duration_s": 300, "power_w": 320, "activity_id": 2, "date": "2026-11-12"},
                                {"duration_s": 1200, "power_w": 250, "activity_id": 1, "date": "2026-11-10"}]
    assert summary["cp_w"] == 254.4 and summary["record"]["id"] == 3 and len(summary["efforts"]) == 1
    empty = power.render({**data, "rides": [], "record": None, "efforts": []}, out)
    assert empty["empty"] is True and empty["cp_w"] is None and empty["record"] is None


def test_activity_chart_ride_with_power_and_cadence(tmp_path) -> None:
    from pace.charts import activity

    keys = ("directTimestamp", "directHeartRate", "directSpeed", "sumDistance", "directElevation", "directPower", "directBikeCadence")
    rows = [{"metrics": [1_700_000_000_000 + i * 60_000, 140 + i, 8.0, i * 480.0, 100 + i, 200 + 10 * i, 85 + i]} for i in range(6)]
    data = {"details": {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(keys)], "activityDetailMetrics": rows},
            "family": "cycling", "id": 9, "range": {"from": "2026-11-10", "to": "2026-11-10"},
            "info": {"summaryDTO": {"distance": 2400.0, "movingDuration": 300.0, "averageSpeed": 8.0, "averageHR": 142,
                                    "averagePower": 224.6, "normalizedPower": 231.0, "averageBikeCadence": 87.4}}}
    out = tmp_path / "a.png"
    summary = activity.render(data, out)
    assert _png_size(out) == (1200, 675)
    assert (summary["avg_power_w"], summary["norm_power_w"], summary["avg_cadence_rpm"]) == (225, 231, 87)
    assert activity._by_power(data, activity._series(data)) is True
    speed_only = activity.render(_activity_data("cycling", [6.0, 7.0, 8.0]), out)
    assert speed_only["avg_power_w"] is None and "avg_power_w" not in activity.render(_activity_data("running", [3.0, 3.2]), out)
