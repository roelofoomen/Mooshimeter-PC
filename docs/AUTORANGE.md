# Autorange design

Status: **design agreed, revised after a critical review (§9, decisions 10-16), not implemented.** Branch `autorange`,
based on `review-fixes`.

This document designs automatic range selection for the CH1 resistance mode and CH2 voltage. It starts from what the
Mooshimeter firmware offers and what we measured on a real meter. It then compares how five existing implementations
autorange: the two official Mooshim apps, MooshRevolt, and two firmwares for the EEVblog 121GW meter. The 121GW's
official firmware v2.05 descends from UEi, a professional meter maker. It runs on real meters, so it's a fair reference
for thresholds, overload handling and settling, but its *speed* and a few range loops are a known annoyance for owners
(§3). From those it derives rules, and it ends with an algorithm, its parameters, a test plan and the decisions taken.

References are to the clones in `../reference/`, as `repo/path:line`. The 121GW Open Firmware is under a
non-commercial licence that is incompatible with GPL-3, so this document uses **its ideas only, none of its code**.
121GW-Qt is MIT.

One further source: lecture notes "Design of auto ranging digital multimeter" (SJCET, Unit V,
`mycollegevcampus.com/sjcet/notes/UNIT-V-converted.pdf`, pages 1-3). They rework an Intersil application note on an
autoranging 4½-digit multimeter built from the ICL7103A/ICL8052A converter pair, cited below as **"Intersil DMM
note"**. It's discrete hardware, but two of its lessons carry over (principle 3, and `FAST_SEARCH` in 5.7).

And **MooshRevolt** (`moosh-revolt-multimeter/`), a community Flutter client for the Mooshimeter V.1, so the same meter
and protocol as ours. It is **GPL-3 like this project, so its code may be reused with attribution.** Its autoranging is
the Mooshim rule refined: it starts on the top range, goes down straight to the smallest fitting range, and discards
readings for a time after each change. Its overload and continuity rules are also relevant (§3, 5.3, 5.7).

---

## 1. Where autoranging lives on a Mooshimeter

The **ranges are a firmware feature**. The meter's configuration tree (sent as `ADMIN:TREE` at connect) lists every
input with its ranges as child nodes. Each child is named after its full-scale value:

| Input (tree node) | Ranges (full scale) | Used by this app |
|---|---|---|
| `CH1:MAPPING:CURRENT` | 10 A | Current |
| `SHARED:RESISTANCE` | 1 kΩ, 10 kΩ, 100 kΩ, 1 MΩ, 10 MΩ | Resistance |
| `SHARED:DIODE` | 1.2 V | Diode |
| `SHARED:AUX_V` | 0.1 V, 0.3 V, 1.2 V | not used yet |
| `CH2:MAPPING:VOLTAGE` | 60 V, 600 V | Voltage |

`CH1:RANGE_I` and `CH2:RANGE_I` select a range by index. The firmware then configures the hardware (gain, divider,
test current).

**Autoranging is not a firmware feature.** None of the tree's 92 nodes is about it. The meter measures on whatever range
it is given, so the host has to watch the readings and write `RANGE_I`. That is what the official apps do
(`official/Mooshimeter-AndroidApp/.../devices/MooshimeterDevice.java:633-648`,
`official/Mooshimeter-IOSApp/Mooshimeter/MooshimeterDevice.m:634-656`). The 121GW, by contrast, autoranges inside its
firmware.

Only resistance (5 ranges) and CH2 voltage (2 ranges) have a choice to make. Current and diode have one range each.

## 2. What the meter does, as measured

These measurements were made on the user's Mooshimeter V.1, with the scripts in `../live_tests/`.

| Fact | Measurement | Consequence |
|---|---|---|
| A reading is the mean of a sample buffer | period = depth / rate: 32/125 Hz = 0.256 s (measured interval about 0.36 s), 256/125 Hz = 2 s | every decision costs at least one period |
| A settings change restarts the sample window | after a `RANGE_I`, `MAPPING` or `SHARED` write, the first reading arrived **0.30-0.36 s** after the last write was acknowledged, and it was **already from the new settings** (14 of 14 switches) | waiting for the write acknowledgement plus one reading is enough settling at depth 32 |
| Stopping sampling around a change is harmful | with `SAMPLING:TRIGGER 0`/`2` around the change, the first reading took 2-3 s | change settings while sampling, as the official apps do |
| **Clipping, resistance, open probes** | 1 kΩ: 1255.08 (exactly constant); 10 kΩ: −5.6×10¹⁴; 100 kΩ: 157 144 (constant); 1 MΩ: 1 264 230 (constant); 10 MΩ: about 3.3×10⁹ (varies) | a clipped value can sit at 1.255×-1.57× the range. It looks like a reading, is exactly constant, and its sign and size are meaningless |
| Junk values | Current mode sends about 1 in 12 values of exactly −6.164×10⁻³³ (bytes `72 05 00 8a`) | single values must not trigger a switch |
| Write acknowledgement | the meter echoes every write about 60 ms later | the existing `_reconfiguring` guard uses this |

Not yet measured:
- CH2 clipping above 66 V on the 60 V range;
- settling on 1 MΩ/10 MΩ with real resistors and capacitance;
- how nonlinear parts behave across the ranges;
- whether the first reading after a switch **from a clipped range** is already right: the 14 measured switches above
  had no overload before them.

See §9.

## 3. How others do it

"Range" means the nominal full scale (FS).

| | Mooshim Android | Mooshim iOS | MooshRevolt | 121GW v2.05, official (UEi-derived; 121GW-Qt reconstruction) | 121GW Open Firmware (zombu4) |
|---|---|---|---|---|---|
| Runs in | app | app | app | meter | meter |
| On by default | yes `MooshimeterDeviceBase.java:233-247` | no `MooshimeterDeviceBase.m:221` | yes `ble_service.dart:197` | yes | yes |
| Input | last reading + `OFFSET` `MooshimeterDevice.java:637-640` | same | each complete sample (on CH2) + `OFFSET` `ble_service.dart:1278-1290` | smoothed mean `range_select.c:558-562` | each sample, plus the mean `arfast.s:11-14` |
| Up | > 1.1 × FS `:627-632` | same `:632` | > 1.1 × FS `meter_input.dart:73,88-92` | > FS + FS/10 `range_select.c:550-553` | same, **or ADC saturated** |
| Down | < 0.9 × FS of the range below `:620-626` (9 % of a decade range) | same `:625` | < 0.9 × FS of **any** lower range: the smallest that fits `meter_input.dart:76,94-96` | < FS/10 `range_select.c:554` | same |
| OL hysteresis | none | none | none; OL above 1.2 × FS `meter_input.dart:70`, resistance below −5 % FS `meter_reading.dart:124` | set at FS + FS/10, clear at FS + FS/12 `range_select.c:552` | same |
| Debounce | none, checked at most every 500 ms on CH2 readings `DeviceActivity.java:579-588` | none, every CH2 reading `MeterVC.m:310-316` | none; one switch at a time for both channels `ble_service.dart:1279,1297` | none `range_select.c:566-571` | **2 samples in a row** `arfast.s:11-14` |
| Step size | one range `MooshimeterDevice.java:604-619` | one range | up: **always one range**; down: **straight to the target** | one range `range_select.c:571,590` | **straight to the target**, rounded toward the current range `arfast.s:16-24` |
| Settling | **none** | none | **time-based: 2 × sample period + 100 ms** `ble_service.dart:938-942` | 1-5 means discarded per function `range_select.c:118-150,530-535` | conversions discarded, first value = mean of 4 clean samples |
| Down after up | allowed | allowed | allowed | **ohms: blocked for about 1 s** `modes.c:465-477` | same, except a correction after a saturation jump `arfast.s:76-83` |
| Saturation | through the threshold only | same | OL above 1.2 ×, ranged as infinite: one step up | through the threshold only | **ohms: jump to the top range** `arfast.s:79-83` |
| While switching | shows whatever arrives | same | readings discarded `ble_service.dart:1316-1321` | blank `display_update.c:123-130` | blank |
| Hunting | – | – | – (the continuity beep locks 1 kΩ, `device_screen.dart:108-112`) | – | capacitance lock after 2 timeouts, released on > 20 % change or manual action `antihunt.s:5-36` |
| Manual / HOLD / REL | picking a range turns auto off | same | a fixed range turns auto off `ble_service.dart:804`; starts on the top range `:900` | frozen in manual/HOLD/MIN-MAX `range_select.c:564` | the same, restored afterwards |

Paths: Mooshim under `official/`; MooshRevolt under `moosh-revolt-multimeter/` (`packages/mooshimeter_ble/lib/src/`, `lib/`); 121GW-Qt under `121GW/121GW-Qt/firmware/firmware/src/`; zombu4 under
`121GW/121GW-Open-Firmware/firmware/src/ar/` and `.../mres/`.

**Observations:**
- **The thresholds agree.** For decade ranges, Mooshim's "< 0.9 × the range below" is 9 % of FS, close to the 121GW's
  10 %. The 10:1 gap between up (110 %) and down (≈10 %) matches the 10× step between ranges, so a reading never
  satisfies the up rule of one range and the down rule of the next.
- **Mooshim's app rule has three weak spots on this meter.** It decides on a reading that may still be from the old range
  (no settling). It switches on a single value, and this meter sends junk values. And it steps one range per check, so
  open probes go 1 kΩ → 10 MΩ in four steps.
- **The 121GW's official firmware v2.05 is professional practice with known weaknesses.** It descends from UEi and runs
  on real meters, so its thresholds (110 %/10 %), OL hysteresis, settling after a switch and ohms guard are a fair
  reference. zombu4 kept exactly those. **What owners find annoying is the speed and a few range loops,** not the
  rules:
  - an outside developer patched its slowness in 2018 (`121GW/121GW-Qt/research/history.md:111`);
  - later versions fixed a "MΩ autorange loop" and a "DC+AC autoranging loop" (`121GW/121GW-Qt/research/versions.md:158,178`);
  - several releases only made it faster (1.04, 1.05, 2.00; `versions.md:282-283`, `history.md:115`).

  The cause is visible in the table: **one range per smoothed mean, followed by 1-5 discarded means.** Every step costs
  a full settle, so crossing several ranges adds up (DCV 0 → 500 V: 1.15 s; ohms open → 10 Ω: 1.5 s). There are also
  display defects around switches (zeros over Bluetooth, a stale value with the new decimal point: OF-33/OF-34).
- **zombu4's open firmware is the improvement to learn from.** It decides on 2 samples, jumps straight to the target, and
  jumps ohms to the top when saturated, and is about 2× faster, up to 7× for ohms (open → 10 Ω: 0.2 s instead of 1.5 s;
  `121GW/121GW-Open-Firmware/firmware/OPTIMIZATIONS.md:20`). It keeps v2.05's thresholds and OL hysteresis, which were not the
  problem. It does relax v2.05's 1 s ohms guard for the correction after a saturation jump, because the guard otherwise
  holds a low-resolution reading for 1 s (`arfast.s:76-83`).
- **MooshRevolt independently arrives at several of this design's choices,** on the same meter:
  - start on the top range;
  - go down straight to the smallest range where `v < 0.9 × FS` (exactly our `H(v)`, 5.1);
  - discard readings after a change.

  It differs in three ways:
  - **Up is always one step,** also for a clipped reading: "a saturated reading carries no magnitude"
    (`meter_input.dart:83-87`). For 10× ranges a valid over-range reading (1.1-1.2 ×) means one step up anyway, so
    we agree there. We differ only for clipped readings: resistance jumps to the top range (5.3).
  - **Down needs a single reading,** for fast continuity checks. There is no protection against hunting.
  - **Settling is time-based:** 2 × sample period + 100 ms, which scales with the depth by itself.
- **Neither 121GW firmware goes up faster than down.** Up and down are equally eager, apart from the ohms guard.

### 3.1 Established practice (Fluke handhelds, HP/Keysight bench meters, 121GW firmwares)

The Mooshimeter apps aren't necessarily written by measurement specialists, so they don't set the norm. Firmware that
runs on real professional meters does: the 121GW's UEi-derived official firmware and its alternative (§3), and the
meters below. **The table is from the author's knowledge, not checked against manuals here,** with confidence given per
point. **Two reference meters will be measured** (Appendix A): an **HP 3478A** (5½-digit bench meter) and a **Brymen
BM869s** (high-end handheld). Their results take precedence over this table.

| Established practice | Confidence | This design |
|---|---|---|
| Up at about 100-120 % of the range, down at about 10 %, with a wide gap. The Keysight 34401A manual is remembered as "ranges up at > 120 %, down at < 10 % of range" | fairly sure | up 110 %, down ≈ 9 %: follows it |
| A reading rests on the range that holds it with headroom. With no input, a Fluke on voltage sits on its lowest range and jumps up when a voltage is applied | sure | home range `H(v)` plus one-reading acquisition: same end state |
| **One overload indication:** `OL` (Fluke) or `OVLD` (HP 3478A), whatever the cause; the Mooshim iOS app says "OUT OF RANGE". A meter can't tell an open circuit from a value above the range, so it doesn't claim to. In autorange it appears only on the top range; in manual range, on any range | sure | adopted (5.4): **`OVLD`** everywhere: HP's word, short enough for the reading field and unambiguous. Replaces the app's current `OVER`/`OPEN` |
| Range keys follow the panel. **A single RANGE key** (Fluke): the first press freezes the current range, later presses step and wrap, a long press returns to auto. **Separate up/down keys plus AUTO** (HP 3478A, Keysight 34461A): an arrow switches to manual and steps at once, AUTO returns to auto | sure for Fluke; fairly sure for the bench meters | our layout is the bench one (S/s, V/v plus `A`/`W`), so the arrows keep stepping at once (5.7) |
| Longer settling on high resistance ranges: bench meters use a longer default trigger delay there | sure of the principle, not the figures | `SETTLE_READINGS` = 2 on 1 MΩ/10 MΩ |
| REL (and on many meters MIN MAX) freezes the range | fairly sure for REL | yes, when those functions arrive (5.7) |
| **Continuity is its own function** with one low, fixed range and a fast beeper (on better models also a latched beep for brief interruptions), not an autorange case | sure | a separate Continuity mode is the intended solution (5.7). The short fast-path in 5.3 is only a fallback within autoranging |
| More resolution means slower readings, and bench manuals advise a fixed range for fast or repeated measurements | sure | matches the logging decision (5.7) and `FAST_SEARCH` |

**Deliberate additions beyond established practice,** because of this meter's weaknesses:
- **A hunting lock (5.5)** isn't standard on a multimeter: good meters rely on hysteresis, and anti-hunting appears
  mostly for capacitance. It's **deferred**: it's only built if the measurements show that nonlinear parts make this
  meter hunt despite the hysteresis and `DOWN_COUNT`.
- **Treating clipped values separately (5.1 `CLIP`)** is needed because this meter's clipped values look like readings
  (1255 Ω, §2). A professional meter flags overload in hardware.

## 4. Principles

Each principle gives its source.

1. **Up fast, down slow, but acquire at once.** A reading past the range is clipped or nearly so: switch up quickly.
   A measurement that **drifts** down may go back up, which is how hunting starts: require several readings in a row.
   But when there was **no measurement before** (start, `OVLD`/open probes, a clip jump), there is no history to hunt
   on: the first valid reading picks its range at once. *(Up fast, down slow is general DMM practice; the 121GW's ohms
   guard is a form of it. Acquiring at once follows zombu4's correction after a saturation jump and MooshRevolt's
   single-reading down step.)*
2. **Use hysteresis matched to the range ratio.** Up above 1.1 × FS, down only when the reading fits the lower range
   with 10 % headroom (< 0.9 × FS_lower). *(Mooshim; the same thresholds in both 121GW firmwares.)*
3. **Decide only on settled readings.** A reading counts only once it arrives after every range write has been
   acknowledged. *(Android lacks this. The 121GW firmwares discard readings after a switch, but v2.05's 1-5 full means
   per step are what makes it slow. We settle on the measured minimum instead: §2 shows one reading after the
   acknowledgement is enough at depth 32.)*

   **An overload can skew the next reading, and that alone causes hunting.** In the Intersil DMM note, an over-range
   conversion leaves a residual charge in the converter. The next conversion, on the higher range, then reads too low
   and looks like an under-range, so the logic steps back down. It *"continuously rock[s] between two adjacent
   scales"*. Their fix is a longer settling (auto-zero) phase of 250 ms after every over- or under-range.

   Our meter uses a different converter, so this exact effect isn't certain, but the lesson holds: **after a switch
   from a clipped range, the first reading is suspect until measured otherwise.** That matters most where this design
   acts on a single reading: ACQUIRING, which includes the correction after a clip jump (5.3). Hence
   `SETTLE_AFTER_CLIP` (§6).

   MooshRevolt, on the same meter, discards readings for **2 × sample period + 100 ms** after every change
   (`ble_service.dart:938-942`): independent support for discarding at least one reading. Its wait scales with the
   depth by itself. Ours combines both: **the write acknowledgement, then at least `SETTLE_READINGS` readings that
   started after it**. A reading counts only if it arrives at least one sample period (depth / rate) after the
   acknowledgement, so a reading whose window began before the change can't count, at any depth.
4. **Jump to the target, not one step at a time,** whenever the reading is trustworthy. *(zombu4 fast path.)* In
   practice this matters going **down** and when acquiring. Going up, a valid over-range reading on 10× ranges always
   means exactly one step; only a clipped reading jumps further (principle 5).
5. **Treat a suspected clipped reading as "unknown, but large".** On resistance, jump to the top range and correct
   downward from a real reading. *(zombu4 saturation jump; our clip measurements in §2.)*
6. **Show `---` while switching,** never a stale or wrong number. *(The fixes for v2.05 defects OF-33/OF-34 in both 121GW
   projects; already done by `_reconfiguring`.)*
7. **Prevent hunting with hysteresis first; lock only if measured necessary.** The 10:1 hysteresis, `DOWN_COUNT` and
   settling prevent hunting on linear inputs. Nonlinear parts (a diode in resistance mode) might still hunt, because
   test currents differ per range. A lock that holds the higher range (zombu4's anti-hunting, 5.5) is deferred until
   the measurements show it's needed.
8. **Give OL a small hysteresis on the top range,** so the display doesn't flicker between `OVLD` and a value.
   *(Set at 110 %, clear at 108.3 %: v2.05, kept by zombu4. zombu4 also fixed v2.05's defect OF-20, where the OL state
   carried over into the next mode: so reset it on every mode and range change.)*
9. **A manual action always wins.** S/s and V/v turn auto off for that channel. *(All references.)*
10. **A resistance well below zero is not a reading.** Below **−5 % of the range** it means an external voltage drives
    the probes, so show `OVLD`, not a negative value. *(MooshRevolt `meter_reading.dart:120-125`. Small negative values
    such as −1 Ω with shorted probes stay readings. Our −5.6×10¹⁴ on open probes, §2, is caught anyway.)*
11. **Range on what the input sees.** Once the app has a Zero/REL function that writes the meter's `CHx:OFFSET`,
    autorange decides on `value + offset`, because the meter subtracts the offset before reporting. *(Android
    `MooshimeterDevice.java:637-640`, MooshRevolt `ble_service.dart:1285-1288`.)*

## 5. Algorithm

### 5.1 Definitions

Per channel in auto: the ranges `R[0] < R[1] < ... < R[n-1]` (full scale, from the tree), the current index `i`, the
signed `reading` and `v = |reading|` (after the existing plausibility filter, which already drops non-finite values and
junk such as `-6e-33`).

- **Home range** `H(v)` = the lowest `j` with `v < 0.9 × R[j]`, or `n-1` if none.
  This is the range that holds `v` with 10 % headroom.
- **Over:** `v > UP × R[i]`, with `UP = 1.1`. For 10× ranges, a valid over-range reading always has `H(v) = i+1`.
- **Clip suspect:** `v > CLIP × R[i]` with `CLIP = 1.2`, below the lowest measured clip value of 1.255 × FS.
  Such a value may be the clip level, not a measurement.
- **Under:** `H(v) < i`, meaning the reading would fit a lower range with headroom.
- **No measurement:** `OVLD` on the top range, or (resistance) a reading below −5 % of the range, which means an
  external voltage drives the probes (principle 10). No range decision is ever based on it.

`H` makes both directions consistent. After switching to `H(v)`, the up rule isn't met there (`v < 0.9 R[j]`), and the
down rule isn't met either (`j` is the lowest such range). So one reading can never trigger a second switch.
Between `0.9 R[i]` and `1.1 R[i]` the range stays put: that band is the hysteresis.

### 5.2 States

```
     ┌────────┐  A/W, mode entry, connect      ┌───────────┐  first valid reading: H(v)  ┌──────────┐
     │ MANUAL │ ──────── (top range) ────────▶ │ ACQUIRING │ ──────────────────────────▶ │ TRACKING │
     └────────┘                                 └───────────┘                             └────┬─────┘
          ▲                                        ▲     ▲                                     │
          │ S/s, V/v (any state)                   │     │ no measurement (OVLD on top,        │ over / clip /
          │                                        │     │ negative resistance)                │ short / under
          │                                        │     └─────────────────────────────────────┤ (5.3)
          │                                        │ after a clip jump                         ▼
          │                                        │                       ┌──────────┐   ┌──────────┐
          │                                        └───────────────────────│ SETTLING │◀──│SWITCHING │
          │                                                                └──────────┘acks└──────────┘
```

- **ACQUIRING:** the input is unknown: auto has just started (on the top range, 5.6), there was no measurement
  (`OVLD` on the top range or a negative resistance), or a clip jump has just landed on the top range. The first
  settled, valid reading switches straight to `H(v)` (if different), then TRACKING. This is principle 1's "acquire at
  once".
- **SWITCHING:** the `RANGE_I` write is in flight inside `_reconfiguring`. The display shows `---` and readings are dropped.
- **SETTLING:** from the acknowledgement until `SETTLE_READINGS` readings that started after it (principle 3). The
  first is shown. In TRACKING only an **up** decision may act on it.
  - **After a switch away from a clipped reading** (a clip jump), `SETTLE_AFTER_CLIP` more readings are discarded and
    not shown, so the display stays at `---` (principle 3: the reading after an overload may be skewed).
- **TRACKING:** a known measurement; each reading is evaluated as in 5.3.

### 5.3 Decisions

Decisions run in the main loop, not in the BLE callback, and **one switch at a time across both channels** (5.7).

In **ACQUIRING**, the first settled reading:
- is a **no measurement** (`OVLD` on the top range, negative resistance): stay, no switch;
- otherwise: switch to `H(v)` if it differs, then TRACKING.
- **Floor after a clip jump:** if ACQUIRING was entered by a clip jump from range `c`, the target is `max(H(v), c+1)`.
  Whatever clipped on `c` doesn't belong on `c`, so for a linear input this changes nothing. For a nonlinear part it
  prevents a loop without hysteresis: clip on `c` → top → `H(v)` = `c` → clip again (the Intersil note's "rocking").
  If the input really has become smaller, rule 5 brings it down normally from `c+1`.

In **TRACKING**, in this order:
1. **No measurement:** no switch, reset the counters, go to ACQUIRING. The next valid reading acquires at once
   (connecting a resistor after open probes: one reading, not `DOWN_COUNT`).
2. **Clip suspect** (`v > CLIP × R[i]`, `i < n-1`): switch to the **top range** at once, on one reading, then
   ACQUIRING with `SETTLE_AFTER_CLIP`. For resistance this is zombu4's saturation jump. For voltage the top range is
   the next one anyway. A clipped value carries no magnitude, so the top range is the one place that can measure it.
3. **Over, not a clip suspect** (`UP × R[i] < v ≤ CLIP × R[i]`): after `UP_COUNT = 2` consecutive over-readings,
   switch one range up (`i+1`, which equals `H(v)` for 10× ranges). The second reading costs about 0.36 s, but guards
   against a single spurious large value (a misparsed packet); a real overload is caught by rule 2 at once.
4. **Short (resistance only):** `v < SHORT × R[0]` with `SHORT = 0.1` (≈ 100 Ω) and `i > 0`: switch to `R[0]` at
   once, on one reading. A short can't cause hunting: it reads the same on the lowest range, far below its up rule.
   This keeps continuity fast while there is no separate Continuity mode (5.7). It deliberately doesn't apply to
   voltage, which would otherwise lose `DOWN_COUNT` below 54 V.
5. **Under:** after `DOWN_COUNT = 3` consecutive under-readings, switch to `H(v_last)`.
6. **Otherwise:** reset the over and under counters.

A switch goes through `_reconfiguring`: blank, write `RANGE_I`, wait for the acknowledgement, then SETTLING.

*Removed in the review:* the 1 s ohms guard after an up step. With `DOWN_COUNT = 3`, a step down needs at least 1.1 s of
readings after an up step at the smallest depth (32), so the guard never applied. The direct "up to `H(v)`" rule is
also gone: for 10× ranges it always meant one step.

### 5.4 Over-range display

**One indication, `OVLD`, in every mode and range** (§3.1: HP's `OVLD`, Fluke's `OL`; "OUT OF RANGE" as in the iOS app
is too long for the reading field). It replaced the app's earlier `OVER`/`OPEN`: a meter can't tell an open circuit
from a value above the range, and `OPEN` claimed exactly that. In manual range below the top, the status line adds a
hint that S or V selects a higher range. Negative over-range shows as `-OVLD` where the sign means something (voltage,
current). A resistance below −5 % of the range also shows `OVLD` (principle 10). *(Done on `review-fixes`, commit
"Show OVLD for every over-range instead of OVER/OPEN".)*

With auto on and the top range reached, `OVLD` is shown above the display cutoff (resistance 1.1 ×, others 1.32 ×). It
is cleared only below `cutoff × 108.3/110` (principle 8). Below the top range, auto switches up instead, so the
over-range only shows during the switch, as `---`.

### 5.5 Hunting lock (deferred)

Not in the first version (principle 7, decision 14). If the measurements show hunting (Appendix A9, and a diode or LED
on the Mooshimeter itself), the sketch is: when the range reverses direction twice within 10 s (A→B→A→B), hold the
higher range; down steps are refused, up steps still allowed; the label shows `[AUTO 10kΩ, held]`; release on a change
of more than 20 % from the first settled reading after the lock, on `OVLD`, on a manual action or a mode change.
*(After zombu4 `antihunt.s:5-36`.)*

### 5.6 Starting range

When autorange is turned on (A/W key or at startup), when a mode with auto is entered, or when the app reconnects in
auto: start on the **top range**, in ACQUIRING (5.2). The first settled reading goes straight to its home range `H(v)`.

**Why the top range, and why acquire in one reading.** "Start on the highest range and work down" is the classic advice
for *manual* ranging. Autoranging meters don't all do it: the references start **low**. Stock v2.05 and zombu4's firmware
return to auto on range 0, and Mooshim Android resets `RANGE_I` to 0 on every input change (`setInput`,
`MooshimeterDevice.java:858`). They rely on input protection plus a fast step up. On our meter:
- **Starting low** gives a clipped first reading for a high input (230 V on 60 V), then a jump. That costs about 0.7 s,
  only for high inputs, but a clipped reading is the first thing the meter returns.
- **Starting high with the normal down rule** costs `DOWN_COUNT` readings (about 1 s) for the common case of a low input.
- **Starting high and acquiring in one reading** gets every input onto its range after one settled reading on the top
  range (about 0.7 s, see §7), without ever deciding on a clipped value.

So:
- **Voltage:** 600 V gives a valid first reading for any input up to its limit, and then goes to 60 V if `v < 54 V`.
- **Resistance:** open probes show `OVLD` immediately on 10 MΩ, and the meter stays in ACQUIRING. A resistor
  connected later goes straight to its range on its first reading.
- **Safety:** whether the 60 V range is less safe than 600 V at high voltage, or only clips, isn't known. Starting on
  600 V avoids the question.

This changes today's start, which is 60 V and 10 kΩ.

### 5.7 Interaction with other features

- **Manual keys:** S/s and V/v turn auto off for that channel and step from the current range at once, as today. This
  is the bench-meter convention for separate up/down keys (HP 3478A, Keysight 34461A, §3.1). Fluke's "first press only
  freezes" belongs to its single RANGE key, which this app doesn't have. Freezing without stepping is `A`/`W`.
- **Auto keys, one per channel:** `A` toggles CH1, `W` toggles CH2.
  - Turning auto on starts on the top range in ACQUIRING (5.6).
  - Turning it off keeps the current range: that's the "freeze the range" action.
  - The range label shows `[AUTO 10kΩ]` in auto and `[10kΩ]` in manual.
  - The controls line lists `A`/`W`.
- **Default:** auto **on** for both channels at startup, as in Android. `--manual` starts with auto off, on today's
  ranges.
- **Mode change (M/m):** the new mode starts in auto if auto was on for CH1. Modes with a single range (Current, Diode)
  have nothing to range, and keep the setting for the next mode.
- **Logging: autoranging carries on while logging; it is not frozen automatically.**
  - Other meters differ. The 121GW (both firmwares) switches to manual range while logging. The Mooshim apps keep
    autoranging while the meter logs to its card. Bench and logging multimeters usually allow autorange during logging
    but advise a fixed range for even timing *(general knowledge, not from the references)*.
  - Why not freeze: a frozen range can't follow a value that leaves it, so `OVLD` would be logged for the rest of the
    session.
  - Anyone who wants a fixed range sets it with S/s, V/v or `A`/`W` before logging. That's the same freeze, chosen on
    purpose.
  - The CSV gets `CH1_Range` and `CH2_Range` columns (for example `AUTO:10kΩ`, `10kΩ`), so every range change shows in
    the log. Rows aren't logged while a channel is switching, because its value is `None`.
- **Continuity (future): a separate mode, as on a Fluke (§3.1).** One fixed low range, a fast beeper, no autoranging.
  Follow MooshRevolt for the details: beep below 50 Ω
  (comparable to Fluke's 25-70 Ω; `meter_reading.dart:5-15`), on the magnitude, since shorted probes read about
  −1 Ω. While the beep is on, **lock the 1 kΩ range** (`device_screen.dart:108-112`), so the beep doesn't wait for
  autoranging. Until then, rule 4 of 5.3 keeps shorts fast.
- **Concurrency.** Readings arrive in a synchronous BLE callback; switches are asynchronous writes. So:
  - the callback only records the reading; decisions run in the main loop;
  - **one switch at a time across both channels** (as MooshRevolt does): a decision waits while any switch is in
    SWITCHING or SETTLING;
  - a manual key (S/s, V/v, `A`/`W`, M/m) wins: it cancels a pending auto decision for that channel, waits for an
    in-flight write to be acknowledged, and then applies itself.
- **Channel coupling (to measure, §9).** Both channels come from one ADC with one sample buffer, so a `RANGE_I` write
  on one channel probably restarts the other channel's window too, and `SAMPLING:DEPTH` (`FAST_SEARCH`) is global. If
  the measurement confirms it, a switch on either channel also puts the **other** channel through SETTLING, so its
  reading right after the switch isn't used for a decision or logged. `FAST_SEARCH` then also changes the other
  channel's averaging for a moment, which the CSV's depth column shows.
- **Zero/REL (future):** decide on `value + offset` (principle 11).
- **AC measurements (future, not covered).** These rules are for DC (MEAN) readings. With RMS, the waveform's peaks clip
  before the RMS value reaches the range: a sine at 0.8 × the range already peaks at 1.13 ×. AC needs its own up
  threshold (or clip detection on the buffer), so these thresholds must not be reused for AC as they are.
  - The terminal's `_linear_bounds` gives that point, in DC and AC: where the input leaves the ADC's linear range
    (ADS1292 equation 5), e.g. 45.3 V RMS on the 60 V range. Reuse it as the over-range point.
  - In DC too: the 60 V range's negative limit (−64.1 V) lies inside the up threshold (66 V), so a reading between
    −64.1 V and −66 V is unguaranteed and must also count as over range.
- **HOLD/REL/MIN-MAX:** not in the app yet. When they arrive, they freeze autoranging and restore it afterwards (zombu4).
- **Fast search depth (to be tested, see §9):** at a large depth a reading takes long (depth 256 at 125 Hz is 2 s per
  reading), which makes acquiring and switching slow.
  - Option: while ACQUIRING, SWITCHING or SETTLING with a depth above `SEARCH_DEPTH = 32`, temporarily set depth 32, and
    restore the user's depth once TRACKING is reached.
  - It's built behind the `FAST_SEARCH` constant, and stays on only if live tests show it helps and stays stable:
    every depth change also restarts the sample window, and readings right after the restore are averaged
    differently.
  - **Precedent:** the Intersil DMM note's second circuit does exactly this in hardware. While ranging, it switches the
    converter to a 10× faster, coarser mode (3½ instead of 4½ digits, about 33 ms per conversion), and switches back
    once no range change is needed. It needed extra settling around the mode switch to stay stable. Without that, it
    could oscillate between adjacent ranges. So the live test must check both the restore and the first readings after
    it.

## 6. Parameters

| Name | Value | Why |
|---|---|---|
| `UP` | 1.1 | Mooshim and 121GW. Below every measured clip level (≥ 1.255) |
| `DOWN_HEADROOM` | 0.9 | Mooshim. 10 % room in the lower range |
| `CLIP` | 1.2 | between `UP` and the lowest measured clip (1.255): above it, the value may be the clip level |
| `UP_COUNT` | 2 readings (normal over-range only) | a deliberate choice (decision 15): guards against one spurious large value, costs about 0.36 s. Clip suspects act on one reading |
| `DOWN_COUNT` | 3 readings | about 1.1 s at depth 32. Only for a measurement that drifts down; acquiring and shorts don't wait |
| `SHORT` | 0.1 × `R[0]` (≈ 100 Ω), resistance only | well inside the lowest range: a short or near-short, which can't hunt (5.3 rule 4) |
| `SETTLE_READINGS` | 1 (1 MΩ/10 MΩ: 2, until measured); a reading counts only if it arrives ≥ 1 sample period after the acknowledgement | §2 measurement at low ranges. High ohms: small test current, so RC settling is slower |
| `SETTLE_AFTER_CLIP` | 1 extra reading, until measured (0 if the measurement shows no after-effect) | principle 3: Intersil DMM note, a skewed reading after an overload causes rocking between ranges |
| OL clear | `cutoff × 108.3/110` | 121GW |
| Negative resistance | below −0.05 × FS: `OVLD`, no measurement | MooshRevolt (principle 10) |
| `SEARCH_DEPTH` | 32 | the shortest sample buffer: about 0.26 s per reading at 125 Hz |
| `FAST_SEARCH` | on, if the live tests confirm it (§9) | see 5.7 |

*Removed in the review:* `DOWN_GUARD` (never applied, 5.3) and the hunting-lock parameters (deferred, 5.5).

Everything is a module constant, so it can be tuned after the measurements.

## 7. Expected timing (depth 32, about 0.36 s per reading, about 0.4 s per switch)

| Scenario | Mooshim app rule | MooshRevolt | This design |
|---|---|---|---|
| *For comparison, 121GW (emulator, `OPTIMIZATIONS.md:20`)* | *v2.05: open → 10 Ω 1.5 s* | | *zombu4: 0.2 s* |
| Open probes, then connect 4.7 kΩ (the common case) | starts on the lowest range; 3 steps from 10 MΩ: about 2-3 s | one reading plus its settle window: about 0.9 s | ACQUIRING after `OVLD`: one reading, one switch: about 0.7 s |
| Open probes after measuring on 1 kΩ | 4 steps up: about 2.5 s | 4 steps, each with its settle window: about 3.5 s | clip jump to 10 MΩ: about 0.4 s plus 0.4 s `SETTLE_AFTER_CLIP`: `OVLD` after about 0.8 s |
| 900 Ω swapped for 4.7 kΩ while on 1 kΩ (clips) | 1 step: about 0.5-1 s | 1 step: about 0.9 s | clip jump to 10 MΩ, settle, acquire to 10 kΩ: about 1.6 s. Slower here; but for 470 kΩ (3 steps for them, about 2.7 s) it's the same 1.6 s |
| Probes shorted while on 10 MΩ | 4 steps down: about 2 s | about 0.9 s | rule 4: one reading, one switch: about 0.7 s |
| A resistance drifting down (cooling thermistor) across a boundary | steps at once | steps at once | after 3 readings: about 1.1 s + switch. Deliberately slower: this is where hunting starts |
| Start Voltage with 3.3 V connected | starts on 60 V: valid at once | 600 V, then down: about 0.9 s | 600 V, ACQUIRING to 60 V: about 0.7 s |
| Start Voltage with 230 V connected | a clipped value first, then 600 V: about 0.5-1 s | 600 V: valid at once | 600 V: valid at once |
| 230 V connected while tracking on 60 V | 1 step: about 0.5 s, a clipped value shown first | 1 step: about 0.9 s | clip suspect: jump at once, plus `SETTLE_AFTER_CLIP`: about 0.8 s, `---` meanwhile |
| Reading at 1.15 × FS (valid, over) | 1 step on the next check | 1 step | 1 step after 2 readings: about 0.8 s |
| Reading at 1.05 × FS with noise | stays, occasionally up then stays up | same | same (hysteresis) |
| Depth 256: open, then connect 4.7 kΩ | about 18 s | about 4.1 s | about 2.4 s; with `FAST_SEARCH` about 1 s (to be measured) |

## 8. Implementation plan

0. **Measure first** (§9): the reference meters (Appendix A), channel coupling, and the first reading after a clip.
   They can change parameters and 5.7 before any code is written.
1. **`src/autorange.py`:** a pure-logic class `AutoRanger(ranges, params)` with `on_reading(value, now)`,
   `decide() -> target index or None`, `on_switched(now)`, `reset(start_index)` and the state. No BLE, no UI, so it's
   fully unit-testable with synthetic readings and the clip values from §2.
2. **`main.py`:**
   - one `AutoRanger` per channel, fed from the CH1/CH2 callbacks;
   - decisions in the main loop, one switch at a time across both channels (5.7);
   - switches go through `_reconfiguring` (shared with S/s and V/v); manual keys cancel pending auto decisions;
   - the `A`/`W` keys and the `--manual` flag; starting on the top range in ACQUIRING;
   - `FAST_SEARCH` behind its constant;
   - range labels `[AUTO …]`; CSV range columns.
3. **Tests:**
   - unit tests for every rule in 5.3 (acquire, no measurement, clip jump, over with `UP_COUNT`, short, under with
     `DOWN_COUNT`, `H` stability at the edges, negative resistance) and for the one-switch-at-a-time rule;
   - replay tests with recorded reading sequences.
4. **Live tests on the meter** (like `../live_tests/inproc.py`): every scenario in §7, and with the user a real resistor,
   a capacitor in parallel and a diode.

## 9. Decisions and remaining measurements

Agreed with the user on 2026-11-28:

| # | Question | Decision |
|---|---|---|
| 1 | Starting range | **Top range**, with one-reading acquisition (5.6). The references start low; starting high avoids clipped first readings and the safety question |
| 2 | Keys | **One per channel:** `A` = CH1, `W` = CH2 (5.7) |
| 3 | Fast search depth | **Built behind `FAST_SEARCH`, kept only if live tests show it helps and stays stable** (5.7) |
| 4 | Freeze while logging | **No.** Range per row in the CSV; freeze manually if wanted (5.7) |
| 5 | Default | **Auto on**, `--manual` to start without (5.7) |
| 6 | Measurements | **To do together:** see below |
| 7 | Over-range indication | **`OVLD` everywhere** (`-OVLD` for negative), no `OPEN`/`OVER`: a meter can't tell an open circuit from a value above the range. A separate commit on `review-fixes` (5.4) |
| 8 | Range keys | **Keep the bench convention:** S/s and V/v switch to manual and step at once; `A`/`W` freezes or returns to auto (5.7) |
| 9 | Continuity | **A separate future mode** with a fixed range, as on a Fluke. The short fast-path stays as a fallback (5.3, 5.7) |
| 10 | After a critical review (2026-12-02): acquiring | **Acquire at once after no measurement:** start, `OVLD`/open, negative resistance, a clip jump (principle 1, 5.2). Makes "open probes, then a resistor" fast |
| 11 | Short fast-path | **Resistance only, below 0.1 × `R[0]`** (5.3 rule 4), so voltage keeps `DOWN_COUNT` |
| 12 | Channels | **One switch at a time across both channels**; the other channel settles too if coupling is confirmed (5.7) |
| 13 | Negative resistance | **No range decisions** on it: no measurement (5.1) |
| 14 | Hunting lock | **Deferred** until measurements show hunting (5.5). The ohms guard is removed: it never applied (5.3) |
| 15 | Going up | **One step after 2 readings** for a normal over-range; a clip suspect jumps at once (5.3 rules 2-3) |
| 16 | AC | **Not covered** by these rules; AC needs its own thresholds (5.7) |
| 17 | Acquiring after a clip jump | **Never lower than one above the clipped range** (5.3): stops a clip → top → back loop on nonlinear parts, without a hunting lock |

Still to measure, with the user (before building, §8 step 0):
- **channel coupling:** after a `RANGE_I` write on CH2, are CH1's next readings affected (a gap, a restarted window, a
  mixed value)? And after a depth change? Sets 5.7;
- **the reference meters HP 3478A and Brymen BM869s** (Appendix A): their switch points, hysteresis, switch times,
  display while switching, open-probe and overload behaviour, range keys and hunting. They check `UP`,
  `DOWN_HEADROOM`, `DOWN_COUNT`, the hysteresis and 3.1;
- CH2 above 66 V on the 60 V range (clip value and sign), only with a safe source;
- settling on 1 MΩ/10 MΩ with real resistors and some parallel capacitance (sets `SETTLE_READINGS`);
- a diode or LED in resistance mode across the ranges (hunting);
- `FAST_SEARCH` at depth 256: speed and stability with and without, including the first readings after the depth is
  restored (Intersil DMM note precedent, 5.7);
- the first reading after a switch from a clipped range, against the steady readings after it (sets
  `SETTLE_AFTER_CLIP`):
  - resistance, with open probes on 1 kΩ, then a jump to 10 MΩ;
  - resistance, with a resistor that clips 1 kΩ (for example 4.7 kΩ), then a jump to 10 MΩ and the correction to 10 kΩ;
  - voltage, only with a safe source above 66 V.

## Appendix A. Reference meter measurements (HP 3478A, Brymen BM869s)

The goal is to see how two respected meters actually autorange, and to check this design's rules against them. Each
test lists what to record. Write down the meter's own readings: the digits and decimal point show which range it's on
(3478A, DC V: `3.00000` is the 3 V range, `03.0000` the 30 V range).

**Safety: low voltages only.** Use an adjustable bench supply up to about 30 V. No mains, and no overload tests on the
voltage top ranges. Overload behaviour is tested on a low *manual* range instead (A5).

**Equipment:** an adjustable bench supply; resistors of about 4.7 kΩ, 47 kΩ, 470 kΩ and 4.7 MΩ (a decade box is ideal);
a silicon diode or LED; a capacitor of about 10-100 µF; a phone camera with slow motion (240 fps) for timing.

**Optional logging:** the 3478A over HP-IB/GPIB (for example with a USB-GPIB adapter), and the BM869s with Brymen's
optical USB cable (BU-86X). sigrok has a driver for the BM86x series, if I remember correctly. Logged readings with
timestamps make A1 and A2 exact, but everything can also be done by eye and camera.

| # | Test | How | Record | Checks |
|---|---|---|---|---|
| A1 | **Voltage switch points and hysteresis** | DC V, auto. Raise the supply slowly across a range boundary (3478A: about 2.9 → 3.1 V, 3 V → 30 V range; BM869s: across the boundary of its lowest auto range). Then lower slowly back | the last reading before switching up and the first after; the same going down. Repeat at a second boundary (3478A: about 30 V) | `UP`, `DOWN_HEADROOM`, gap between them |
| A2 | **Voltage switch time** | DC V, auto, input shorted. Connect a fixed ~12 V at once (up). Then short the leads at once (down) | camera: time from the step until a stable reading, up and down; how many range steps; anything shown meanwhile | whether up is faster than down (principle 1), `DOWN_COUNT` |
| A3 | **Display while switching** | from A2 | blank, dashes, `OVLD` flash, an old value, digits with a jumping decimal point? | principle 6 |
| A4 | **Starting range** | rotate to DC V (and to Ω) with nothing connected | which range it shows at rest | 5.6 |
| A5 | **Overload in manual range and its hysteresis** | DC V, *manual* lowest range (3478A: 3 V). Raise slowly until `OVLD` (3478A) or `OL` (BM869s), then lower slowly | the value where `OVLD` appears and where it disappears | principle 8 (OL hysteresis) |
| A6 | **Resistance from open** | Ω, auto. Open probes, then connect each resistor in turn (4.7 kΩ ... 4.7 MΩ), then open again | final range, time to a stable reading, steps on the way, what open probes show | 5.3, `OVLD` |
| A7 | **Resistance near a boundary** | Ω, auto, decade box near a range's 10 % and 100 % points, stepping slowly up and down | switch points up and down, any flip-flopping | `UP`, `DOWN_HEADROOM` for Ω |
| A8 | **Short on a high range** | Ω, auto, from open (top range): short the probes | time until the display shows a stable near-0 Ω | 5.3 rule 4 |
| A9 | **Hunting** | Ω, auto: the diode (both ways), the LED, and the capacitor (charging) | does it keep switching? does it settle, how long, on which range? | 5.5 hunting lock |
| A10 | **Range keys** | in auto: press range up/down (3478A) or RANGE (BM869s) once, twice; hold | does the first press freeze or step? wrap? how to return to auto? | 5.7, 3.1 |
| A11 | **Continuity (BM869s)** | continuity function: slowly vary a decade box around the beep point; tap the probes briefly | beep threshold, response time, latched beep for short contacts | 5.7 continuity mode |
| A12 | **Autorange with REL, HOLD, MIN/MAX** | turn each on in auto and change the input across a boundary | is the range frozen? what shows on overload? | 5.7 |

Results go in a table here, per meter, with the date. Where they differ from 3.1 or the parameters, the design follows
the measurements.
