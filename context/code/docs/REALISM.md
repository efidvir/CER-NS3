# Realism steps

The simulator has two models. The **realism model** is the default. The **earlier model** (`--legacy=1`, called batch2 or first model in the code)
is the first version of the unified simulator and stays byte-identical. The difference between them is a list of steps. Each step
changes one thing: the radio statistics, the alarms, the devices, the management system, the traffic or the routing.

The parameters of the steps come from anonymised measurements of real networks, which appear here only as Network A to E.
The calibration files `unified_sim/calib/calib_net_*.json` hold statistics (quantiles, rates, shares) and no
records, names, addresses, positions or dates. The comments in the source say where a value comes from:

| Tag | Meaning |
|---|---|
| `[DATA]` | fitted to measurements |
| `[INF]` | derived from measurements by a stated rule |
| `[ASM]` | an assumption, where no measurement exists |
| `[RPM]`, `[INS]`, `[ALM]` | measured: radio series, Insight measurements, Insight alarms |
| `[DES]` | an example value of the design |

Some comments name development notes and decisions (such as D5 or track TD) that are not part of this repository. The fault syntax is in
[SCENARIOS.md](SCENARIOS.md), section 3, and the network format in the README, section 5.

## 1. Rules

- Alarms come only from `unified_sim/writer/alarm_catalog.json`. Insight has no L3 alarm types, so an L3 fault shows through its
  consequences.
- `--legacy=1` stays byte-identical, and low and high fidelity write the same files; only the Ethernet counters differ.
- Each step draws from its own random stream (`enum RngKind`), so that a new step does not shift the others. Explicit values are
  used in ranges of 100; the next free range is 1900-1999.

## 2. The steps

### 2.1 Fault categories

They run only with the realism model. Under `--legacy=1`, or with their step switched off, the simulator refuses them.

| Category (step id) | Code id | Label | What |
|---|---|---|---|
| C1 | P-26 | R-26 | L3 adjacency loss with the radio still up |
| C2 | P-27 | R-27 | VPN service loss at an aggregation PE |
| C3 | P-28 | R-28 | TDM circuit endpoint fault; needs IP-20N/G at both ends; skipped with a calibration whose network writes no TDM alarms |
| C4 | P-29 | R-29 | Modulation (ACM) instability on an adaptive hop |

### 2.2 Step ids

"Where" says which part implements the step: the simulator (sim), the writer, the runner (`make_cases.py`) or a topology set.
"Switch" says how to turn it off: `skip` = one by one with `--realismSkip`; `legacy` = only all together with `--legacy=1` (the
simulator's `kRealismFixed` list); `runner` = only by leaving out `make_cases.py --realism`. Every run lists the switchable ids in
`manifest.json` under `realism.switchable`. 7.4 and 7.6 are off by default. "Round" is the group in which the step was developed.

| Id | What | Where | Switch | Round |
|---|---|---|---|---|
| 0.1 | RX-level out-of-range (1727) threshold per receiving link end | sim | legacy | P0 |
| 0.2 | R-1 depth = max(40 dB, link margin + 5 dB) | runner | runner | P0 |
| 0.3, 0.5 | Original-code layer: VPN flows at both fidelities; congestion rule counts VPN load | sim | legacy | P0 |
| 0.4 | High-fidelity TCP reconnects after an outage | sim | legacy | P0 |
| 0.6 | Ethernet clamp per 15-minute bin at high fidelity | sim | legacy | P0 |
| 0.7 | Background states and durations, scheduled cycles, NE-scope events, alarm ids per network, ACM/ATPC columns | sim, writer | legacy | P0 |
| 1.1 | LOST CONTACT: fast detection, slow clear | sim | skip | TD |
| 1.2 | NMS (EMS) delivery delay per network | writer | skip (writer follows the manifest) | P1 |
| 1.3 | Clear masking per network (NE clear = NE raise for RF types, as the real export) | writer | skip | TW |
| 2.1 | Shared slow wander per link | sim | skip | TA |
| 2.2 | In-bin RSL spread and scintillation | sim | skip | TB |
| 2.3 | Short link breaks (background flaps) | sim | skip | TG |
| 2.4 | Background asymmetry between link ends | sim | skip | TA |
| 2.5 | Background fades: no 15-minute floor, rate by hop length and band, clustering | sim | skip | TC |
| 2.6 | MSE and XPI noise per population | sim | skip | TB |
| 2.7 | Per-link clear-air variability | sim | skip | TA |
| 2.8 (2.8u) | G.826 BBE/SES/UAS from data (UAS part) | sim | skip | TB |
| 2.9 | A small class of links with persistent one-sided degradation (never a target) | sim, runner | skip | TA |
| 2.10 | Hour-of-day profile of fade starts | sim | skip | TC |
| 3.1 | ACM mode per carrier (Fixed / Adaptive) | sim, runner | skip | TC |
| 3.2 | ATPC per network and device | sim, runner | skip | TC |
| 3.3 | Degrade and MSE thresholds split from the ACM ladder (mechanism only) | sim | skip | TB |
| 3.4 | Threshold counters stuck at 900 s on a population of carrier ends | sim | skip | TB |
| 4.1-4.4, 4.8 | Device inventory: mix per network, joint draw of device/band/bandwidth/TX/profile, carriers within ports, capacity rules, devices of another vendor shown as Ceragon devices | sim | legacy | P1 |
| 4.5 | Device- and operator-aware alarm names | writer | skip (writer follows the manifest) | P1 |
| 4.6 | Placement: R-17 on split-mount NEs, R-14 temperature on IP-20G/GX/N sites (`--p14-kind temp`) | runner | runner | P1 |
| 4.7 | Network B style: dual-radio hops as two 1+0 links | writer | skip | TW |
| 4.9 | XPIC capacity penalty | sim | skip | TC |
| 5.1 | Spontaneous background events (unit faults, port flaps, sync events, ...) | sim | skip | TD |
| 5.2 | Chronic emitters (never a target) | sim, runner | skip | TD |
| 5.3, 5.4, 5.6 | Nuisance keys by device, config-backup sequence, holdover companions | sim | legacy | P1 |
| 5.5 | Physically triggered keys (excessive BER with `--realism55ForcedBer=1`, early warning, Ethernet down/up) | sim | skip | TD |
| 5.7 | Hour-of-day profiles of nuisance keys | sim | skip | TD |
| 6.1 | Routing adjacency state machine (dead interval, hold, black hole) | sim | skip | TG |
| 6.2 | Management targets on bridge hops; out-of-band DCN gateways | runner, sim | legacy / runner | P1 |
| 6.3 | Remote comm failure on multi-carrier links | sim | skip | TA |
| 6.4, 6.5 | Power cycles with a boot phase; battery hold-up for mains loss | sim | skip | TE |
| 6.6-6.9 | Companions of R-17, R-19, R-6; R-3/R-4 sizing | sim | skip | TE |
| 6.10 | Traffic demand sized on the routed paths | sim | skip | TF |
| 6.11 | VPN hub policy option (only with `--vpnPolicy=hub`) | sim | skip | TG |
| 7.1 | RSL_T2 and PM-count keys | writer | skip (writer follows the manifest) | P1 |
| 7.2, 7.3 | Incomplete-bin flag; network-wide PM gaps | sim | legacy | P1 |
| 7.4, 7.5, 7.6 | Ethernet level and idle ports; peak/mean by rate; switchable artefact classes | sim | skip | TF |
| 8.2 | `generator_orig_rf` (band mix from measured statistics) | topology set | - | P1 |
| 8.3-8.5 | Topology generators: fibre-fed tails, band by length, father trees (not in this repository) | topology sets | - | TT |
| 9.1, 9.2 | Same byte definition at both fidelities; high-fidelity TCP queues | sim | skip | TF |
| 10.10 | Network E calibration | calib, translator | calibration choice (`MWU_NO_NET_E_CALIB=1` keeps Network A) | TM |
| C1-C4, C4b | New categories (2.1) and a background ACM instability | sim, writer | skip | TG, TH |

## 3. How the switches work

1. **`--legacy=1`** (simulator) runs the earlier model: every realism step is off. On the page: setting "Model".
2. **`--realismSkip=<ids>`** (simulator, separated by commas) turns off single steps. An id that is unknown or fixed stops the
   simulator with exit code 2. Without the flag the program uses its own list `kRealismDefaultSkip` (`7.4,7.6`: their background
   classes spared every fault target for the whole run, which made the fault visible in the Ethernet counters from the start). A
   given list **replaces** that default; `--realismSkip=none` turns every step on. The runner passes the flag from
   `MWU_REALISM_SKIP` (all cases) and from the column `realism_skip` of `cases.csv` (one case). On the page: "Realism steps".
3. **`manifest.json`, `realism`.** The simulator writes `steps` (on), `skipped` (off) and `switchable`. The writer uses its own steps
   (1.2, 1.3, 4.5, 4.7, 7.1 and its part of C3) only when their id is in `steps`.

**Calibration keys.** The simulator has a built-in default for almost every key and lists those it used in `manifest.json` under
`calib.used_fallbacks`. Runs use the re-keyed file `calib_<network>.runner.json` (`unified_sim/runner/calib_keys.py`);
`make_cases.py` makes it.

## 4. How to change a step or add one

1. **Find it.** `grep -n 'RealismOn("2.4")' unified_sim/cc/mw-unified.cc`, or the step id in a comment; a writer step: `grep -n '"4.5"'
   unified_sim/writer/insight_writer.py`. The full list is `kRealismSteps`.
2. **Code it.** Put new behaviour in one block behind `if (RealismOn("<new id>"))` and append the id to `kRealismSteps`. New random
   draws get a new `RngKind` from the next free range.
3. **Keep the twins equal.** Draw nothing that depends on fidelity or packets. Draw link and device configuration at load time, so
   that the 15-minute probe sees the same values as the case. Never change configuration only on a fault target.
4. **Background steps** trigger without memory (hashes of seed, stream, element and second) and keep no state that a fault can shift.
   Every silent scenario must add no row against its BASE.
5. **Parameters** get a built-in default, a calibration key and a tag `[DATA]`, `[INF]` or `[ASM]`.
6. **Alarms.** If the step changes what a scenario raises, update `unified_sim/runner/expected_popups.json`.
7. **Check.** `unified_sim/runner/gates.py` compares two runs (`legacy`, `twin`, low against high fidelity). Then build the image and run
   the tests (README section 8, DESIGN section 10).
