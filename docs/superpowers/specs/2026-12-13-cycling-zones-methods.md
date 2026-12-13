# Cycling threshold and zone methods

Date: 2026-12-13.
Scope: how `pace` estimates LT1 and LT2 (HR and power) for one rider with a power meter, analyzes the cycling field tests, accepts lab values, and derives three zones, five Garmin HR zone floors and seven Garmin power zone floors.
This file is the reference for the cycling parts of `pace/thresholds.py` and `pace/zones.py` and for the cycling sections of the coaching skill.
It follows `2026-11-17-zones-methods.md` (the running methods doc, "running doc" below); a rule not restated here is the running doc's.
Plan: `docs/superpowers/plans/2026-12-13-cycling.md` (its Task 0 results are the live observations cited as "Task 0").

## 0. Terms, data and evidence grades

LT1 is the boundary between the moderate and heavy intensity domains (VT1, GET, aerobic threshold).
LT2 is the boundary between the heavy and severe domains; in cycling the best supported marker is critical power (CP), with MLSS as a related but not identical marker.
CP is the asymptote of the power-duration relation; W' (joules) is the work that can be done above CP.
MMP_T is the mean-maximal power for T seconds: the highest mean power over any window of T seconds.
FTP is 0.95 x the best 20-minute power (Allen and Coggan), a performance number.

Data and where it comes from (one Garmin call per item unless stated):
- activity list rows (one read for the whole range): type, start, duration, `averageHR`, `maxHR`, `avgPower`, `normPower`, elevation gain, `eventType`, `manufacturer`, and the best mean power per duration `maxAvgPower_N` for N in 1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 18000 s;
- `get_activity` per ride: the sensors (`metadataDTO.sensors`, one entry per ANT+ or BLE sensor, with `antplusDeviceType` or `bleDeviceType` `HEART_RATE`, `BIKE_POWER`), RPE and feel;
- `get_activity_details` per ride: per-sample `directPower` (W), `directBikeCadence` (rpm), `directHeartRate`, `directSpeed`, `directElevation`, and `directAirTemperature` when the device records it;
- `get_activity_splits` per ride: laps (field tests only);
- Garmin's stored FTP (`get_cycling_ftp`) and power zones (`GET /biometric-service/powerZones/sports/all`), for comparison only.
The list rows have no 180, 420 or 720 s key, so the efforts of section 3 are computed from the samples (Task 0, step 1).
No FIT file is read: this version uses no RR intervals (section 9).

A ride is a list row whose type is in the cycling family (`pace/sports.py`).
A power ride is a ride whose list row has `avgPower`.
A virtual ride is a ride of type `virtual_ride` or `indoor_cycling`; every other ride is outdoor.

Evidence grades and "pace heuristic" are used as in the running doc (section 0).

## 1. Common data rules

Power is required: only power rides are examined; a ride without power counts for volume and HR intensity, never for a threshold (user decision 2026-12-13).
Power source: the power of a virtual ride usually comes from the trainer and that of an outdoor ride from the bike's power meter, two devices that can read a few percent apart.
`pace` does not correct for this; every evidence row carries `env` (`indoor` for a virtual ride, else `outdoor`), and a result built on both is flagged `mixed_power_sources`.
HR source: HR is used when `metadataDTO.sensors` lists a `HEART_RATE` sensor (`hr_source: "strap"`, as in the running doc), and on a virtual ride, whose file names no sensors (Task 0), with `hr_source: "unknown"`.
An outdoor ride without a listed HR sensor (a watch's wrist HR) needs `--include-wrist` and lowers the confidence to low.
Sample resolution, the 1 s grid, HR artefacts, rounding R(x) = floor(x + 0.5): as in the running doc, section 1; power is interpolated like HR, only inside gaps of at most 5 s.
Pauses: a timestamp gap of more than 5 s is a pause, and no window, segment or half spans one.
There is no speed rule: on a trainer the recorded speed is virtual, and outdoors a rider coasts without stopping.
Zeros count: a sample with power 0 (coasting) is a real sample and stays in every mean; dropping zeros would overstate the effort.
Power artefacts: a sample above 2500 W is dropped (pace heuristic, a spike guard).
Warm-up: the first 600 s of every ride are excluded from the history methods of sections 4 and 5; section 3 uses the whole ride.
Terrain: power already contains the effect of grade and wind, so no flatness rule applies.
Max HR: a running maximum kept in the cycling store, found as in the running doc from the rides examined; it is never copied from or to the running store (section 2).
Temperature: `directAirTemperature`, when the samples carry it, is the device's own sensor (it reads warm in the sun); it is reported, and used only by the heat rule of section 5.

## 2. What the evidence says

- CP marks the heavy-severe boundary; it sits on average 12 W above MLSS, with individual limits of agreement of about -19 to +44 W, and which of the two marks the boundary better is unresolved (Micheli et al. 2025).
- CP is fitted from 3-5 maximal efforts of 2-15 min, the shortest 2-5 min and the longest 12-15 min, with a 2-parameter model; efforts under 2 min may not reach VO2max and efforts over 15 min are affected by glycogen and motivation; the target standard error of CP is 2-5 % (Leo et al. 2022).
- From ride files: CP from the best 3-, 7- and 12-minute powers in training and racing data had a standard error of the estimate of 5.2 % against laboratory CP, limits of agreement -34 to +44 W (Karsten et al. 2015).
  In 27 professionals, MMP and CP from 60 days that included races matched time-trial values for efforts of 5 and 20 min, while those from 60 days of training alone differed considerably; 1-min MMP and W' were inaccurate in both (Pallares et al. 2022).
  So a CP from files is trustworthy only when the files hold deliberate maximal efforts; otherwise it underestimates.
- W' from field data is not reliable (Leo et al. 2022; Pallares et al. 2022); with 30 min between efforts on one day, CP error was 3.7 % but W' error 32.9 % (Karsten et al. 2017).
- FTP is close to a lactate threshold on average but off by up to about 40-60 W for one rider, and it is not a one-hour power (Borszcz et al. 2018; Wong et al. 2022; Sitko et al. 2023).
- The 3-min all-out test is reliable but overestimates CP on average (Quittmann and Piehl 2026).
- Threshold HR does not transfer between running and cycling: no correlation in 371 people, and an individual error of about 12 bpm in triathletes (Roecker et al. 2003; Carey et al. 2009).
- A fixed %HRmax or lactate value does not place one rider's LT1; VT1 is the reference (Meixner et al. 2025).
- No fixed fraction of CP places one rider's LT1: in a meta-analysis of 9 studies (104 participants) VT1 was on average 30 % below CP, r = 0.76 with a 95 % interval of 0.31 to 1.21; the abstract gives no individual agreement, and four comments on the paper were published (Galan-Rioja et al. 2020).
  The fraction is a group mean, usable only as a provisional fallback (section 5a).
- HR drift at constant power: in 51 trained cyclists the rise in HR at a fixed power over about 2.5 h tracked the fall in power at VT1 (r = -0.76) (Rothschild et al. 2025).
  The 5 % first-half versus second-half rule is practitioner guidance with no validation (Friel; House 2026, written for running and uphill sports).
- HR drifts up at steady power, so mean HR in a 30-min cycling time trial was higher than HR at the ramp-test threshold (159 vs 154 bpm) while power did not differ (Carey et al. 2009): power is the primary measure on the bike and HR the secondary one.
- DFA alpha1 on the bike agrees with VT1 at group level only; in 56 sub-elite cyclists the individual limits were -39 to +27 bpm and -118 to +83 W (Cassirame et al. 2025; Tanner et al. 2024).

## 3. Method C1: critical power from best efforts in ride history (LT2 power)

Protocol: no test; `pace` finds the highest mean power over 180, 420 and 720 s (Karsten et al. 2015) in the power rides of the last 8 weeks (`--weeks 8`).
```
P_T = max over the examined rides and over all pause-free windows of T s of mean(power)     for T in (180, 420, 720)
W_T = P_T * T                                   # joules
fit W = CP * T + W' by ordinary least squares on the 3 points      # linear work-time model
CP in W (slope), W' in J (intercept)
LT2 power = R(CP)
```
The linear work-time model is the 2-parameter model in the form the running doc uses for critical speed (distance = CS x time + D'); Leo et al. 2022 recommend the non-linear form P = W'/t + CP, and with three points in 3-12 min the two give close values (pace heuristic; the choice keeps one fitting routine for both sports).
Which rides are examined, without missing a best effort: MMP falls as the window grows, so a ride's `maxAvgPower_120` is an upper bound for its P_180, `maxAvgPower_300` for its P_420 and `maxAvgPower_600` for its P_720 (a missing key, on a ride shorter than N, means that ride has no such window).
```
for T, key in ((180, maxAvgPower_120), (420, maxAvgPower_300), (720, maxAvgPower_600)):
    order the rides by key, highest first; best = none
    for each ride in that order: stop when 1.02 * key(ride) <= best
        examine the ride (one details call, cached); best = max(best, its P_T)
```
The 2 % slack is there because Garmin's curve read up to about 1 % under the power computed from the samples (seen live 2026-12-13); on the same rides the 300 and 600 s powers from the samples equalled Garmin's.
The three loops share the examined rides; the call cap of section 12 can end them early, and the estimate is then `partial`.
Declared efforts: a stored effort (section 8, a CP-test effort or a race effort) inside the window is a point `(duration, mean power)` the rider declared maximal.
A stored effort of 120-900 s joins the fit as its own point, and its ride gives no windows (as in the running doc, section 3).
Lower bound: the fit is flagged `lower_bound` unless at least 3 points of 120-900 s, the shortest at most 300 s and the longest at least 600 s, are declared efforts (section 2: files without deliberate maximal efforts underestimate).
With such a set the fit uses the declared efforts alone (training windows below the model would pull it down), and a training window above the fitted curve is reported as `exceeded`: the rider beat the model and a new test is due.
If that fit fails the gates below, the three windows plus the declared efforts are fitted instead (a `lower_bound`, with a note), so a poor test never blocks the estimate.
Otherwise the fit uses the three windows plus any declared efforts.
Validity gates (pace heuristic):
- reject the fit if W' is outside 3,000..50,000 J or CP is not below the power of the longest point;
- confidence medium only when the fit is not a `lower_bound`; otherwise low;
- never high: a field CP has a standard error of about 5 %.
W' is reported in joules (`w_prime_j`) and flagged `rough` always.
Evidence grade: moderate for CP from files that hold maximal efforts; weak for a `lower_bound` fit.
Worked example (unit test): P_180 = 330, P_420 = 290, P_720 = 275 W -> W = 59,400, 121,800, 198,000 J; slope 256.56 -> LT2 power 257 W; W' = 13,515 J -> 13.5 kJ; CP < 275 and W' in range -> accepted, `lower_bound`, confidence low.

## 4. Method C2: HR-power regression from steady segments (HR at CP and at LT1 power)

Protocol: no test; steady segments from the examined rides give the rider's submaximal HR-power line, which converts threshold powers into threshold HRs and back.
```
segments: non-overlapping 360 s windows, each starting at t >= 600 s and ending at t <= 3600 s, pause-free
steady:   mean power of each 60 s sub-window within +/-10% of the window mean; zero-power samples <= 5% of the window
          (on/off intervals of 30 s or less pass this check; HR responds too slowly to follow them)
p_i  = window mean power (W)
hr_i = mean HR over the last 240 s of the window
fit hr = a + b * p by ordinary least squares
require: n >= 8 segments, from >= 3 rides, max(p) - min(p) >= 50 W, b > 0
HR at power p: hr(p) = a + b * p, rounded
LT2 HR = hr(CP)      only if max(p_i) >= 0.90 * CP
LT1 HR = hr(LT1 power) when a method gives LT1 as a power
power at HR h: p(h) = (h - a) / b
SEE = sqrt(sum((hr_i - a - b*p_i)^2) / (n - 2))
```
The +/-10 % band is wider than the running doc's +/-5 % on speed because power varies more from second to second than speed (pace heuristic).
Indoor and outdoor rides go into one line; the result reports the mean residual of the indoor segments (`indoor_offset_bpm`), since HR at a given power is often higher on a trainer with little cooling (pace heuristic; shown, not corrected).
Evidence grade: weak/expert opinion for reading threshold HR off the line (no study validates it), as for H2 in running.
Worked example (unit test): segments on the line hr = 80 + 0.30 x p from 120 to 240 W, CP = 257 -> max p 240 >= 231.3 -> LT2 HR = R(157.1) = 157.

## 5. Method C5: LT1 bounds from HR drift at steady power in normal rides

Protocol: no test; `pace` looks in the power rides of the last 12 weeks for long steady segments and reads each as a bound on LT1, as H5 does for runs (running doc, section 7).
```
candidate ride: power ride with usable HR (section 1), 60-300 min, in the last 12 weeks;
                not starting within 24 h after the start of a race or of a ride or run with
                list-row aerobicTrainingEffect >= 4.0 or trainingStressScore >= 150 (pace heuristic; list rows only)
for each start s = 900, 960, ... s:
    extend the segment in 300 s steps while all hold:
      pause-free; mean power of each 300 s sub-window within +/-10% of the segment mean,
      and of each 60 s sub-window within +/-15% (intervals that a 300 s mean averages out);
      zero-power samples <= 10% of each 300 s sub-window; length <= 5400 s
keep the longest segment (tie: earliest); need length >= 2700 s; recheck the +/-10% rule on the final mean
reject if mean temperature >= 24 C, only when the samples carry directAirTemperature
halves H1, H2 of equal time; EF_k = power_k / HR_k; drift % = (EF_1 / EF_2 - 1) * 100
h = R(mean HR of H1); p = R(mean power of H1); label = "below" if drift <= 5.0 else "above"
```
The training-load rule uses both list fields because a bike computer sends no `aerobicTrainingEffect` (Task 0, step 1).
Bounds, estimate and confidence on HR: exactly the combination of the running doc, section 7, on the rows `(h, label)`.
LT1 power: the same combination on the rows `(p, label)` in watts, with gap limits 25 W for medium and 45 W for low (pace heuristic).
When only one of the two gives an estimate and C2 exists, the other is read off the C2 line at it; C5 gives an estimate when either does, with confidence medium only when every set of bounds that gave one is medium.
A virtual ride is a candidate like any other and its row carries `env: "indoor"`; a trainer holds power constant, which suits the method, but heat builds up indoors and can turn a "below" ride into an "above" one, so the coach is told how many rows are indoor.
Evidence grade: weak/expert opinion (the measure is supported as a durability marker, section 2; its use as an LT1 bound is not validated).

## 5a. Method C3: LT1 power as a fraction of CP (fallback)

```
LT1 power = R(0.70 * CP)                  # VT1 on average 30 % below CP (Galan-Rioja et al. 2020)
LT1 HR    = hr(LT1 power) from C2; null when C2 failed or 0.70 * CP < 0.9 * min(p_i)
```
Used only when C5 gives no estimate, and never averaged with it (as H3 in the running doc, 14.2).
Always confidence low and flagged `proxy`; with a `lower_bound` CP the proxy is a lower bound too, which errs toward easier easy rides.
It is a fraction of CP, not of FTP: FTP is itself a proxy for the threshold (section 2), so a fraction of it would stack two errors.
Evidence grade: weak (a group mean from one contested meta-analysis; individual scatter unknown).
Worked example (unit test): CP = 257 -> LT1 power = R(179.9) = 180 W.

## 6. LT1 and LT2 from history: combination

```
LT2: power = C1 (lower_bound and confidence as in section 3);
     HR = C2's hr(CP), null when C2 failed or would extrapolate
LT1: HR and power = C5 when it gives an estimate; else C3 (confidence low, flagged proxy; C5's one-sided bounds are reported)
```
A C3 result makes an LT1 field test due at once (section 13), and `pace` suggests the drift test (section 7) starting at the proxy power.
Record `method`: `C1`, `C1+C2`, `C5`, `C3`; details carry the efforts with their ride ids, the C2 line, and the C5 rows.

## 7. Method CF1: HR drift at constant power (LT1 field test)

Protocol (the F1 protocol of the running doc, section 8, on the bike):
- on a trainer in ERG mode when possible (constant power, no coasting), else a flat or steadily rising road without stops;
- warm-up 15 min building to the target power, lap; 60 min (at least 40) at constant power, lap; cool-down;
- target: the current LT1 power, or for a first test a power at which the rider speaks in full sentences;
- hold power constant, not HR; use a fan indoors; avoid heat, a fasted state and the day after a hard session.
```
steady part = lap to lap (or 900 s .. 900 s + duration without laps)
              a longest lap under 2400 s is no test lap (bike auto-laps of 5 km or 10 min): the 900 s rule is used
reject if: steady duration < 2400 s; paused time > 60 s in total; zero-power samples > 5%
halves H1, H2 of equal time; drift % = ((P_1 / HR_1) / (P_2 / HR_2) - 1) * 100
verdict:   drift < 3.5       -> "below LT1": retest 10 W higher
           3.5 <= drift <= 5 -> "at LT1": LT1 power = R(P_1), LT1 HR = R(HR_1)
           drift > 5         -> "above LT1": retest 10 W lower
also report the power CV across 60 s sub-windows; above 5% the verdict carries "uneven power"
```
The 10 W step replaces the 5 bpm step of F1 because the target is a power (pace heuristic).
Read as +/-5 bpm and +/-10 W; confidence medium for "at LT1" with even power, else low.
Evidence grade: weak/expert opinion.

## 8. Methods CF2 and CR: maximal efforts (LT2 field tests)

CF2, CP test (Karsten et al. 2015; Leo et al. 2022): three maximal efforts of 3, 7 and 12 min (180, 420, 720 s), each ridden as a lap, on one day with at least 30 min of easy riding between them (longest first), or on separate days.
```
each effort: the lap within 15% of 180, 420 or 720 s with the highest mean power (so a warm-up lap of similar
             length does not count); a lap with a pause inside it is not an effort
fit as in section 3 on the efforts of the test (>= 3, shortest <= 300 s, longest >= 600 s)
LT2 power = R(CP); W' flagged rough (30 min between efforts is valid for CP, not for W', section 2)
LT2 HR = C2's hr(CP) when a C2 line is stored with the current records or found by the last estimate
         and its segments reach 0.90 x CP (section 6); else null
confidence medium; not a lower bound
```
Each effort is also stored (date, duration, mean power, ride id) so later estimates use it (section 3).
A test with fewer than three valid efforts stores those it has and gives no record.
A test with three valid efforts whose fit is rejected stores none of them: a full set carries later estimates (section 3).

CR, race or time-trial effort (`--test race`): one all-out effort chosen by lap or by `--from/--to` seconds.
```
120-900 s:    stored as an effort (a point for section 3); no record from one effort
1200-3600 s:  record "tt": LT2 HR = R(mean HR of the last 1200 s), flagged as a time-trial HR;
              LT2 power is not set from it; the result reports mean power, 0.95 x the best 1200 s power
              ("FTP by the 20-minute rule") and the current CP for comparison
else:         check only (900-1200 s is neither: too long for a point of the fit, too short for the HR)
```
A long time trial gives an HR and no threshold power because FTP is not the heavy-severe boundary (section 2), while the HR of a hard steady effort is the one HR measure taken at the real effort (Carey et al. 2009).
Evidence grade: moderate for CF2 power; weak for the time-trial HR.

## 9. Not in this version

- DFA alpha1 (H4, F3): individual errors up to about 40 bpm on the bike, and virtual-ride files carry no RR (Task 0); bike-computer files do, so it can be added.
- Ramp tests (75 % of the best minute) and the 3-min all-out test: no validation, or a known overestimate (section 2).
- FTP from a 20-minute test as the threshold or as the anchor of the power zones, a fraction of FTP as LT1, %HRmax zones, running thresholds on the bike: section 2.
  Coggan's percentages are used for the seven power floors, on CP (section 11).
- W' balance during a ride.

## 10. Lab tests

As in the running doc, section 10, with power in place of pace: a lab record holds LT1 and LT2 as HR and power, and may raise the cycling max HR.

## 11. Zones

Inputs: the current LT1 record (HR, power) and the current LT2 record (HR, power, CP, W'), which may be different records.
Three zones: Z1 below LT1, Z2 from LT1 to below LT2, Z3 at or above LT2, by power first and by HR second (section 2).
Five Garmin HR floors: rule `lt-5z-v1` of the running doc (14.5) on the cycling LT1 HR, LT2 HR and cycling max HR.
Seven Garmin power floors, rule `coggan-7z-v1`: Coggan's power levels with FTP set to CP.
```
functionalThresholdPower = FTP = R(CP)     # what Garmin calls FTP is set to pace's LT2 power
zone1Floor = 0                             # level 1, active recovery
zone2Floor = R(0.55 * FTP)                 # level 2, endurance
zone3Floor = R(0.75 * FTP)                 # level 3, tempo
zone4Floor = R(0.90 * FTP)                 # level 4, lactate threshold
zone5Floor = R(1.05 * FTP)                 # level 5, VO2max
zone6Floor = R(1.20 * FTP)                 # level 6, anaerobic capacity
zone7Floor = R(1.50 * FTP)                 # level 7, neuromuscular power
```
The floors are the ones Garmin fills in by default from its FTP (Task 0), and what most training platforms derive from an FTP, so entering pace's CP as the FTP elsewhere gives the same zones.
Chosen by the user (2026-12-13) over a rule with LT1 and CP as floors, for that compatibility.
The levels are a convention on a performance number, not measured boundaries (Coggan defines them on FTP, about one-hour power; pace anchors them on CP, section 2).
The floors need CP only: LT1 power, W' and the HR-power line do not enter.
The three-zone model does not map onto these floors: LT1 (about 0.70 x CP by C3) falls inside level 2 and CP inside level 4, so time below LT1, from LT1 to CP and at or above CP is counted from the power samples (section 1) against the current LT1 power and CP, never summed from zone seconds.
Validation: floors strictly increasing; otherwise no power floors and no push.
HR floors need LT1 and LT2 HR; power floors need LT2 power (CP); each set is derived and pushed on its own.
Setting Garmin's FTP to CP changes Garmin's TSS and intensity factor for later rides (they are computed against it), and a push stamps the FTP with the day of the push even when the value is unchanged (Task 0, step 8).
Worked example (unit test): CP = 256.56 W -> FTP 257, floors 0, 141, 193, 231, 270, 308, 386.

## 12. Ride selection and the call budget

One list read gives every ride of the window; `get_activity` (sensors) and `get_activity_details` are one call each per examined ride, cached as for runs.
Order of work under `--max-calls` (default 40): C1's rides by the loops of section 3 (on 2 x `--weeks` when the first window gives no fit); then C5's candidates, longest first, at most 8; C2 uses the rides already examined and, if it still fails, up to 6 further power rides of 45 min or more with HR, newest first (pace heuristic: the counts bound the calls).
C1 needs no sensor check (no HR); C2 and C5 do.
When the cap ends the work early the estimate is `partial`, as in the running doc.

## 13. When a new estimate or test is due

As the running doc, 14.6, with these changes:
- "a race or a run with `aerobicTrainingEffect` >= 4.0" becomes "a race, or a ride whose list row beats the stored best efforts": a `maxAvgPower_300` above the current P_420 or a `maxAvgPower_600` above the current P_720 (the bounds of section 3, read from list rows at no extra call);
- an LT2 field test is CF2, or a set of stored efforts of the last 8 weeks that can carry the fit (at least 3, section 3), dated by its newest effort; a time-trial HR record (`tt`) is not one, since it holds no threshold power; an LT1 field test is CF1; a current LT1 record from C3 counts as an estimate with no field test;
- "differ by >= 3 % in pace" becomes "by >= 3 % in power" (above the power meter's own 1-3 % noise).

## 14. Source log

Read labels as in `coaching.md`: "(abstract)" means only the abstract was read, "(full text)" the paper.
- Micheli L, Lucertini F, Grossi T, Pogliaghi S, Keir DA, Ferri Marini C. 2025. Analysis of the factors influencing the proximity and agreement between critical power and maximal lactate steady state: a systematic review and meta-analyses. PeerJ 13:e19060. https://doi.org/10.7717/peerj.19060 (full text)
- Leo P, Spragg J, Podlogar T, Lawley JS, Mujika I. 2022. Power profiling and the power-duration relationship in cycling: a narrative review. Eur J Appl Physiol 122(2):301-316. https://doi.org/10.1007/s00421-021-04833-y (full text)
- Karsten B, Jobson SA, Hopker J, Stevens L, Beedie C. 2015. Validity and reliability of critical power field testing. Eur J Appl Physiol 115(1):197-204. https://doi.org/10.1007/s00421-014-3001-z (full text)
- Karsten B, Hopker J, Jobson SA, Baker J, Petrigna L, Klose A, Beedie C. 2017. Comparison of inter-trial recovery times for the determination of critical power and W' in cycling. J Sports Sci 35(14):1420-1425. https://doi.org/10.1080/02640414.2016.1215500 (abstract)
- Pallares JG, Hernandez-Belmonte A, Valenzuela PL, Muriel X, Mateo-March M, Barranco-Gil D, Lucia A. 2022. Field-Derived Maximal Power Output in Cycling: An Accurate Indicator of Maximal Performance Capacity? Int J Sports Physiol Perform 17(11):1558-1564. https://doi.org/10.1123/ijspp.2022-0208 (abstract)
- Galan-Rioja MA, Gonzalez-Mohino F, Poole DC, Gonzalez-Rave JM. 2020. Relative Proximity of Critical Power and Metabolic/Ventilatory Thresholds: Systematic Review and Meta-Analysis. Sports Med 50(10):1771-1783. https://doi.org/10.1007/s40279-020-01314-8 (abstract)
- Borszcz FK, Tramontin AF, Bossi AH, Carminatti LJ, Costa VP. 2018. Functional Threshold Power in Cyclists: Validity of the Concept and Physiological Responses. Int J Sports Med 39(10):737-742. https://doi.org/10.1055/s-0044-101546 (full text)
- Wong S, Burnley M, Mauger A, Fenghua S, Hopker J. 2022. Functional threshold power is not a valid marker of the maximal metabolic steady state. J Sports Sci 40(23):2578-2584. https://doi.org/10.1080/02640414.2023.2176045 (full text)
- Sitko S, Cirer-Sastre R, Lopez-Laval I. 2023. An Update Of The Allen & Coggan Equation To Predict 60-Min Power Output In Cyclists Of Different Performance Levels. Int J Sports Med 44(13):983-987. https://doi.org/10.1055/a-2079-1363 (abstract)
- Quittmann OJ, Piehl MA. 2026. The 3-min all-out test in cycling: a systematic review and meta-analysis on its reliability and validity. Eur J Appl Physiol 126(9):4673-4691. https://doi.org/10.1007/s00421-026-06356-w (full text)
- Roecker K, Striegel H, Dickhuth HH. 2003. Heart-rate recommendations: transfer between running and cycling exercise? Int J Sports Med 24(3):173-178. https://doi.org/10.1055/s-2003-39087 (abstract)
- Carey DG, Tofte C, Pliego GJ, Raymond RL. 2009. Transferability of running and cycling training zones in triathletes: implications for steady-state exercise. J Strength Cond Res 23(1):251-258. https://doi.org/10.1519/JSC.0b013e31818767e7 (abstract)
- Meixner B, Filipas L, Holmberg HC, Sperlich B. 2025. Zone 2 Intensity: A Critical Comparison of Individual Variability in Different Submaximal Exercise Intensity Boundaries. Transl Sports Med 2025:2008291. https://doi.org/10.1155/tsm2/2008291 (full text)
- Rothschild JA, Gallo G, Hamilton K, Stevenson JD, Dudley-Rode H, Charoensap T, Plews DJ, Kilding AE, et al. 2025. Durability of the moderate-to-heavy intensity transition can be predicted using readily available markers of physiological decoupling. Eur J Appl Physiol 125(10):2911-2920. https://doi.org/10.1007/s00421-025-05815-0 (full text)
- Tanner V, Millet GP, Bourdillon N. 2024. Agreement Between Heart Rate Variability - Derived vs. Ventilatory and Lactate Thresholds: A Systematic Review with Meta-Analyses. Sports Med Open 10(1):109. https://doi.org/10.1186/s40798-024-00768-8 (full text)
- Cassirame J, Eustache E, Garbellotto L, Chevrolat S, Gimenez P, Lepretre PM. 2025. Detrended fluctuation analysis to determine physiologic thresholds, investigation and evidence from incremental cycling test. Eur J Appl Physiol 125(2):523-533. https://doi.org/10.1007/s00421-024-05614-z (abstract)
- House S. 2026. Understanding the Heart Rate Drift Test: A Practical Guide for Endurance Athletes. Uphill Athlete. https://uphillathlete.com/heart-rate-drift/ (full text)
- Friel J. 2008, updated 2026. Aerobic Endurance and Decoupling. TrainingPeaks. https://www.trainingpeaks.com/learn/articles/aerobic-endurance-and-decoupling/ (full text)
