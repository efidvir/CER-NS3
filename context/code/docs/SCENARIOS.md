# Scenarios

The fault scenarios of the unified simulator (`unified_sim/cc/mw-unified.cc`): what each one does, its parameters and defaults,
the alarms and measurements it changes, and the root cause that the scorer expects.

| If you want to | Go to |
|---|---|
| know how to read an id like R-15 or P-15 | [section 1](#1-labels) |
| see every scenario in one table | [section 2](#2-the-catalogue-at-a-glance) |
| write a `--faults` string | [section 3](#3-how-to-write-a-scenario) |
| read the details of one scenario | [section 4](#4-scenario-reference) |
| know which scenarios raise no alarm | [section 5](#5-groups-and-the-silent-scenarios) |
| add a scenario | [section 6](#6-adding-a-scenario) |

---

## 1. Labels

- The pages of the dashboard and the reports call the scenarios **R-1 .. R-29**. R-8 and R-20 .. R-25 are unused.
- N-1, N-2, N-4, N-5 and N-6 keep the letter N.
- **The code uses P.** Fault strings, `truth.json` and file names call the same scenarios P-1 .. P-29: R-x is code id P-x. Case
  ids pad the number with a zero (`P-01`, `N-01`).
- **BASE** is the same network with the same seed and background and without a fault. **BG** marks background episodes in
  `truth.json`; they are never a root cause.

---

## 2. The catalogue at a glance

### 2.1 Definitions

Ids, target kinds, parameters and defaults are those of `Registry()` in `mw-unified.cc`. Target kinds are `n` (node), `a-b` (link), `a-b#k` (carrier k) and `g:<group>`.

| Label (code) | Mechanism | Targets | Parameters (default) |
|---|---|---|---|
| R-1 (P-1) | extra attenuation ramped in on a hop, both directions | `a-b`, `a-b#k` | `depth_db` (40), `ramp_s` (120) |
| R-2 (P-2) | the NE is powered off | `n` | `silent` (true) = true \| false |
| R-3 (P-3) | extra core-to-site demand toward the site | `n` | `rate_mbps` (500) |
| R-4 (P-4) | capacity of the a→b direction limited | `a-b` | `rate_mbps` (1) |
| R-5 (P-5) | forced errored seconds on the receiver at b | `a-b`, `a-b#k` | `es_share` (0.3) |
| R-6 (P-6) | backup degraded from t0, primary cut at mid-window | `a-b` (the primary) | `backup_extra_db` (20) |
| R-7 (P-7) | the NE and its direct management-tree children powered off | `n` | none |
| R-9 (P-9) | data-plane loss at the node | `n` | `loss` (0.05) |
| R-10 (P-10) | the node drops all data, management stays up | `n` | none |
| R-11 (P-11) | the hop black-holes traffic, routes are not withdrawn | `a-b` | none |
| R-12 (P-12) | static extra attenuation on a hop that stays up | `a-b` | `extra_db` (12) |
| R-13 (P-13) | sync lost at the NE; after holdover its transmitters drift | `n` | `holdover_s` (600) |
| R-14 (P-14) | environmental field centred on a node | `n` | `kind` (rain) = rain \| storm \| temp \| mains; `radius_km` (10); `depth_db` (25); `speed_kmh` (30) |
| R-15 (P-15) | MSE rise at the receiver, level unchanged | `a-b`, `a-b#k` | `mode` (cochannel) = cochannel \| crosspol \| self; `mse_rise_db` (15); `dir` (ab) = ab \| ba \| both |
| R-16 (P-16) | persistent extra attenuation, both directions | `a-b`, `a-b#k` | `extra_db` (10.8); `drift` (step) = step \| ramp |
| R-17 (P-17) | the radio unit at a facing b fails | `a-b`, `a-b#k` | `mode` (dead) = dead \| reboot \| pa_off \| one_carrier |
| R-18 (P-18) | management of the NE or of a management group lost; PM backfilled; traffic up | `n`, `g:<mgmt_group>` | `scope` (ne) = ne \| subnet; `group` (empty) |
| R-19 (P-19) | wired port failure: a site port, or the port on a link | `n`, `a-b` | `kind` (optical) = electrical \| optical |
| N-1 | management-tree hop cut; management lost downstream | `a-b` (a tree edge) | none |
| N-2 | flows of the subtree below a tree edge dropped | `a-b` (a tree edge) | none |
| N-4 | every NE of a power (father) group powered off | `g:<power_group>`, `n` (its group) | none |
| N-5 | hop cut plus sync holdover spreading down the tree | `a-b` | none |
| N-6 | wall-clock-locked configuration-backup bursts, no fault | `g:<group>`, `g:all` | `period_s` (3600), `phase_s` (420), `share` (0.1), `jitter_s` (12) |
| R-26 (P-26) | the routing adjacency of a radio hop goes down `dead_s` after t0 while the radio stays up (realism v2, C1) | `a-b` (radio) | `dead_s` (40) |
| R-27 (P-27) | the VPN service plane (BGP/VRF) of an aggregation site fails: its VPNs are black-holed, then withdrawn (realism v2, C2) | `n` | `share` (1.0); `detect_s` (144) |
| R-28 (P-28) | the E1 attachment circuit at a of the TDM circuit a-b fails: AIS (or LOS) on a's E1 port, loss of frames at the service end (realism v2, C3) | `a-b` (both ends IP-20N / IP-20G) | `kind` (ais) = ais \| los; `mode` (auto) = auto \| hit \| hold; `hits`, `lag_s`, `fanout`, `dur_s` (drawn from `model.c3.*`) |
| R-29 (P-29) | ACM switching storm on the receiving end(s) of an Adaptive hop, no fade or outage (realism v2, C4) | `a-b`, `a-b#k` | `dir` (ab) = ab \| ba \| both; `mech` (config) = config \| burst; `rate`, `dwell_s`, `overshoot_db`, `es_p`, `margin_db`, `hyst_db` (from `model.c4.*`) |
| BG | background fades, chronic hops, PM gaps, nuisance and scheduled alarms | not in `--faults` | `--background=1` |

### 2.2 Alarms and report groups

"Fault-caused alarms" are the Insight `DESCRIPTION` strings that the scenario adds over its BASE case.

| Label (code) | Report group | Fault-caused alarms (Insight DESCRIPTION) |
|---|---|---|
| R-1 (P-1) | one-element | Radio loss of frame, RFU RX level out of range (only where the link's threshold allows), Radio interface is down/up, Remote communication failure (Multi Carrier ABC LOF on multi-carrier hops); LOST CONTACT below a tree hop |
| R-2 (P-2) | site | at the neighbours: Radio loss of frame, Radio interface is down/up, RFU RX level out of range, Remote communication failure; LOST CONTACT on the site and its subtree |
| R-3 (P-3) | silent | none |
| R-4 (P-4) | silent | none |
| R-5 (P-5) | silent | none |
| R-6 (P-6) | one-element | RFU RX level out of range on the backup (only where the link's threshold allows), then the R-1 radio set on the primary; Radio protection switchover - reason on 1+1 links |
| R-7 (P-7) | site | the R-2 set for the mast and its children; Unit Performed Power up on return |
| R-9 (P-9) | silent | none |
| R-10 (P-10) | silent | none |
| R-11 (P-11) | silent | none |
| R-12 (P-12) | one-element | RFU RX level out of range (only where the link's threshold allows); Radio signal degrade when the MSE crosses its threshold |
| R-13 (P-13) | one-element | System Synchronization Reference in Holdover Mode |
| R-14 (P-14) | network-wide | rain: RFU RX level out of range on the hops under the cell (only where the link's threshold allows); storm adds the outage set and Unit Performed Power up; temp: Extreme Temperature; mains: Under voltage |
| R-15 (P-15) | one-element, or silent when it raised no alarm | Radio signal degrade, when the MSE crosses the link's threshold |
| R-16 (P-16) | one-element | RFU RX level out of range (only where the link's threshold allows) |
| R-17 (P-17) | one-element | RFU communication failure at the unit; the R-1 radio set at the far end; LOST CONTACT below a tree hop |
| R-18 (P-18) | traffic/control | LOST CONTACT only |
| R-19 (P-19) | one-element | Loss of Carrier |
| R-26 (P-26) | traffic/control, or silent when it raised no alarm | LOST CONTACT below a management-tree hop, no radio or port alarm |
| R-27 (P-27) | silent | none |
| R-28 (P-28) | one-element | Alarm Indication Signal (AIS) on TDM-LIC TDM port, or Loss Of Signal (LOS) on TDM-LIC TDM port; Loss-of-frames alarm on TDM service at the service end |
| R-29 (P-29) | silent | none |
| N-1 | network-wide | the R-1 radio set at both ends; LOST CONTACT cascading down the subtree |
| N-2 | silent | none |
| N-4 | network-wide | neighbour radio alarms; LOST CONTACT; Unit Performed Power up on return |
| N-5 | network-wide | the N-1 set plus System Synchronization Reference in Holdover Mode down the tree |
| N-6 | no-fault (not scored) | Configuration file backup generation started, Configuration file backup created |
| BG / BASE | no-fault (not scored) | background only |

RFU RX level out of range (1727): each receiving link end has its own threshold, drawn once per run from `model.rsl_oor_threshold` (realism step 0.1). Where the threshold is out of reach of the fault, the fault shows in the measurements only.

---

## 3. How to write a scenario

**Syntax.** Use the code ids in the string:

```
--faults="ID:target[:param=value[;param=value...]]@t0[:t1],ID:..."
```

- **Times.** `t0` and `t1` are seconds from the start of the run. `t1` defaults to the end of the run. `t0` must lie inside the run and `t1` must be after `t0`.
- **Targets.**
  - `n`: an NE id.
  - `a-b`: a link. The written order sets the direction, so the R-4 string `P-4:12-33` limits 12→33, and for R-17 (code P-17) the failed unit sits at `a`.
  - `a-b#k`: carrier k of the link, counted from 1.
  - `g:<group>`: `g:all`, a `mgmt_group` or a `power_group` from `nodes.csv`.
- **Strictness.** The simulator stops with exit code 2 on any of these:
  - an unknown id or parameter, a non-numeric value, or a value outside an enum;
  - a target kind the scenario does not allow;
  - an unknown NE or link, or a carrier out of range;
  - an N-1 or N-2 target that is not a management-tree edge (see `father_id` in `nodes.csv`);
  - an R-6 (code P-6) target that is a bridge, with no alternative path;
  - BG in `--faults`. Background is switched on with `--background=1`.
- **Several faults** can be given in one string; each gets its own random stream.

**Examples** (the numbers are site ids of one network):

```
P-1:30-43:depth_db=40@50400:61200          R-1  fade on hop 30-43
P-2:18@50400:61200                          R-2  site 18 dark (silent)
P-6:1-2@50400:61200                         R-6  primary 1-2, backup chosen by the simulator
P-14:55:kind=rain@50400:61200               R-14 rain cell centred on site 55
P-15:13-38:mode=cochannel@50400:61200       R-15 interference at the receiver of 13->38
P-17:18-4:mode=dead@50400:61200             R-17 radio unit at 18 facing 4 dead
P-18:26:scope=ne@50400:61200                R-18 management of site 26 lost
N-1:58-62@50400:61200                       N-1  management-tree hop 58-62 cut
N-4:g:p20@50400:61200                       N-4  power group p20 dark
N-6:g:all:share=0.1@50400:61200             N-6  hourly backup storm on 10 % of NEs
```

**Truth.** For every fault, `truth.json` records `id`, `spec`, `target`, the parameters with defaults, `t0`, `t1` and their epochs, and four lists: `affected_ne_ids`, `affected_link_ids`, `root_ne_ids` and `root_link_ids`. Background episodes are listed with `id: "BG"`.

**Scoring label.** `unified_sim/runner/score.py` builds the true root sites as `root_ne_ids` plus both ends of every `root_link_ids` entry. For R-14 (code P-14) only the cell centre counts. N-6 and BASE have no root and are not scored. Section 4 gives each scenario's roots.

**Defaults of the runner.** Every case simulates 24 h from 2030-01-06 00:00 UTC with background on. The fault is active `@50400:61200` (14:00-17:00). Targets are picked per topology by `unified_sim/runner/make_cases.py` from the management tree of a 15-minute probe run. The rule for each scenario is given in section 4.

---

## 4. Scenario reference

Each entry lists:

- **Mechanism.** What the simulator changes. Every scenario writes state only (`Engine::ApplyFault`), and the NE and NMS logic raises the alarms. The only exceptions are the one-shot events of R-6 (the protection switchover) and N-6 (the configuration backups).
- **Signature.** The expected signature.
- **Truth roots.** What the scorer counts.
- **Real world.** The situation that it stands for.
- **Automatic target.** How `make_cases.py` chooses the place.

### R-1 (code P-1): RF fade on a hop

- **Mechanism.** Adds `depth_db` of attenuation to every carrier of the hop (or carrier k) in both directions. The fade is ramped in over `ramp_s` and, when `t1` is given, ramped out over `ramp_s` before `t1`.
- **Signature.** The level drops by the depth. When the depth exceeds the fade margin:
  - LOF, MSE 0, ACM profile 0 and UAS;
  - Radio loss of frame, RFU RX level out of range, Radio interface is down / is up and Remote communication failure at both ends (Multi Carrier ABC LOF on multi-carrier hops);
  - on a management-tree hop, LOST CONTACT on the subtree below it;
  - traffic fails over when the mesh allows.
- **Truth roots.** The hop: both end sites.
- **Real world.** Heavy rain or multipath fading on one hop; any deep fade.
- **Automatic target.** A radio tree hop with a subtree of 2 to N/4 sites, else any radio tree hop, else any radio hop; `depth_db=40`.

### R-2 (code P-2): site outage, NE dark

- **Mechanism.** The NE is powered off. With `silent=true` (the default) it says nothing. With `silent=false` it raises "Unit Performed Power up" when it returns.
- **Signature.** The NE's PM rows are missing for every bin it was off for all 900 s. Its neighbours see LOF and UAS and raise Radio loss of frame. LOST CONTACT is raised on the NE and its management subtree.
- **Truth roots.** The dark site.
- **Real world.** A site loses power or its equipment fails, and the site itself reports nothing.
- **Automatic target.** A transit site (one with management children), else any non-core site; default parameters.

### R-3 (code P-3): aggregation congestion

- **Mechanism.** Adds `rate_mbps` of extra core-to-site demand toward the target site.
- **Signature.** Throughput rises along the core-to-site path, with utilisation up and saturation where capacity is short. There is no RF change and no alarm.
- **Truth roots.** The target site. The signal shows on the upstream path rather than at the labelled leaf.
- **Real world.** A traffic peak saturates an aggregation path.
- **Automatic target.** A non-core site at depth 2 or more; `rate_mbps=500`.

### R-4 (code P-4): back-pressure, one direction

- **Mechanism.** Caps the capacity of the a→b direction at `rate_mbps`. The written order of the target sets the direction.
- **Signature.** a→b throughput collapses downstream, with no RF or alarm change.
- **Truth roots.** The hop: both end sites.
- **Real world.** A misconfigured policer, or back-pressure on one direction.
- **Automatic target.** A radio tree hop with a subtree, written father→child; `rate_mbps=1`.

### R-5 (code P-5): asymmetric errors, one direction

- **Mechanism.** Forces errored seconds with probability `es_share` on the receiver of the a→b direction. The packet error rate is 0.01 in an errored second.
- **Signature.** ES on side b of that link only, at nominal RSL and MSE, with small packet loss. No alarm.
- **Truth roots.** The hop: both end sites.
- **Real world.** A failing receiver or a damaged connector on one side.
- **Automatic target.** A radio tree hop (errors received at the child), else a radio hop; `es_share=0.3`.

### R-6 (code P-6): protection or backup degraded, then switch

- **Mechanism.** From `t0` the backup is degraded by `backup_extra_db`. On a 1+1 link with 2 or more carriers the backup is the standby carrier 2; otherwise it is the first hop of the alternative path. At the switch time the primary is cut. The switch time is the middle of the fault window when `t1` is given, otherwise `t0` + 900 s. On a 1+1 link, carrier 1's transmitters go off and "Radio protection switchover - reason" is raised at both ends at the switch instant.
- **Signature.** Before the switch, the backup shows an RSL drop, RFU RX level out of range and Radio signal degrade. After the switch, the primary shows LOF and UAS, and traffic moves onto the degraded backup. 1+1 links also show the protection switchover.
- **Truth roots.** Two root links, the primary and the backup, and their end sites.
- **Real world.** An unnoticed degraded standby path that is exposed when the primary fails.
- **Automatic target.** A 1+1 radio link, else a radio link on a cycle (not a bridge); skipped on trees.

### R-7 (code P-7): mast power, NE and its direct children dark

- **Mechanism.** The NE and its direct management-tree children are powered off, each with a dying gasp, so each raises a power-up event on return.
- **Signature.** The R-2 signature on the mast and on each child, plus "Unit Performed Power up" once per NE on return.
- **Truth roots.** The mast only; the children are affected, not roots.
- **Real world.** One power supply or battery feeding several co-located or chained sites.
- **Automatic target.** A transit site.

### R-8: unused

There is no scenario with the number 8.

### R-9 (code P-9): middle-box drop at a node

- **Mechanism.** Data-plane loss `loss` at the node, applied to the flows that pass it.
- **Signature.** Throughput on the paths through the node drops by the loss. RF stays clean and no alarm is raised.
- **Truth roots.** The node.
- **Real world.** A middle-box or firewall dropping packets.
- **Automatic target.** A transit site; `loss=0.05`.

### R-10 (code P-10): data plane dropped, control plane up

- **Mechanism.** The node drops all data. Its management stays up.
- **Signature.** Throughput through or to the node falls to 0. There is no alarm, and the node stays reachable.
- **Truth roots.** The node.
- **Real world.** An ACL or data-plane fault while the control plane is up.
- **Automatic target.** A transit site.

### R-11 (code P-11): routing black-hole on a hop

- **Mechanism.** The hop black-holes traffic: flows consume the hop and then die, and the routes are not withdrawn.
- **Signature.** Throughput beyond the hop falls to 0 while the hop itself still carries load. RF stays clean and no alarm is raised.
- **Truth roots.** The hop: both end sites.
- **Real world.** A routing loop or black-hole.
- **Automatic target.** A tree hop with a subtree.

### R-12 (code P-12): unequal parallel paths, one degraded but up

- **Mechanism.** Static extra attenuation `extra_db` on every carrier of the hop, both directions. The hop stays up.
- **Signature.** The level drops by `extra_db`, the ACM profile steps down, and RFU RX level out of range and Radio signal degrade are raised. No UAS.
- **Truth roots.** The hop: both end sites.
- **Real world.** A partial obstruction or degradation on one of two parallel paths.
- **Automatic target.** A radio link on a cycle, else a multi-carrier radio link; `extra_db=12`.

### R-13 (code P-13): clock or GPS loss at one NE

- **Mechanism.** Sync is lost at the NE. After `holdover_s` its transmitters drift, and the far ends of its links see 2 % forced errored seconds. The 2 % is a model assumption.
- **Signature.** "System Synchronization Reference in Holdover Mode" at the NE, then ES at the far ends after the holdover expires.
- **Truth roots.** The NE.
- **Real world.** A GPS antenna or timing-source failure.
- **Automatic target.** A transit site, else a non-core site; `holdover_s=600`.

### R-14 (code P-14): environmental field

- **Mechanism.** The field is centred on the target node.
  - `kind=rain`: moving Gaussian rain cells of radius `radius_km` and depth `depth_db`. The centre moves at `speed_kmh` on a heading drawn from the fault's random stream. Attenuation scales as (f / 18 GHz), and the field ramps over 10 minutes at both ends.
  - `kind=storm`: 3 cells of 1.5 × the radius, plus mains dips on NEs without a generator (an assumed probability of 0.3).
  - `kind=temp`: a temperature field, which raises Extreme Temperature only.
  - `kind=mains`: mains loss. NEs with a generator raise Under voltage; the others go dark and raise "Unit Performed Power up" on return.
- **Signature.** Rain gives a correlated RSL drop, with ACM and MSE degradation over many hops. A storm adds LOF, UAS, LOST CONTACT and power-up events.
- **Truth roots.** The cell centre only. The sites under the cell are kept as `label.sites_wide` and are not scored.
- **Real world.** A heavy rain front, a storm, heat, or a regional mains failure over several sites.
- **Automatic target.** One of the highest-degree non-core sites; `kind=rain`.

### R-15 (code P-15): interference

- **Mechanism.** Raises the MSE by `mse_rise_db` at the receiver of the chosen direction(s): `ab` is the written direction, `ba` the reverse, `both` both. The level is unchanged.
  - `mode=crosspol` on an XPIC link also loses XPIC, so the XPI reads the Insight sentinel 0.
  - `mode=self` adds 10 % forced errored seconds (a model assumption).
- **Signature.** The MSE rises and the ACM profile drops at a nominal level, with Radio signal degrade. With `crosspol`, the XPI sentinel.
- **Truth roots.** The hop: both end sites.
- **Real world.** Another radio on the same frequency, cross-polar interference, or self-interference.
- **Automatic target.** A radio tree hop, else a radio hop; `mode=cochannel`.

### R-16 (code P-16): persistent extra attenuation

- **Mechanism.** Adds `extra_db` to every carrier (or carrier k) in both directions from `t0`. `drift=step` applies it at once. `drift=ramp` grows it linearly to `extra_db` at `t1` and holds it to the end of the run; `t1` in `truth.json` is then the end of the run.
- **Signature.** An RSL offset against the design level, with RFU RX level out of range.
- **Truth roots.** The hop: both end sites.
- **Real world.** An antenna knocked out of alignment, a new obstruction, or water in the waveguide. Unlike a fade, it stays until someone repairs it.
- **Automatic target.** A radio tree hop, else a radio hop; `extra_db=10.8`.

### R-17 (code P-17): radio unit failure

- **Mechanism.** The radio unit at `a` facing `b` fails.
  - `mode=dead`: no transmit, no receive.
  - `mode=reboot`: 90 s off and 600 s on, in cycles.
  - `mode=pa_off`: the transmitter is muted.
  - `mode=one_carrier`: one carrier dies (the last carrier when no `#k` is given).
- **Signature.**
  - dead: RFU communication failure at a; LOF and UAS at b; TSL −99 at a.
  - reboot: periodic RFU communication failure and short UAS.
  - pa_off: far-end LOF, no unit alarm.
  - one_carrier: one carrier down, plus the XPI sentinel on its XPIC partner.
- **Truth roots.** The hop, so both end sites; the unit's NE is also listed as a root NE.
- **Real world.** A hardware failure of an outdoor radio unit, power amplifier or traffic board while the site stays up.
- **Automatic target.** A radio tree hop with a subtree, with the unit at the child; `mode=dead`.

### R-18 (code P-18): management-plane loss

- **Mechanism.** The NE's own management is lost; forwarding through it is unaffected.
  - `scope=ne`: one NE.
  - `scope=subnet`: every NE of a management group. Give the group as the target `g:<mgmt_group>`, or as a node target (its group is used), or through the `group` parameter.
  - The NE keeps writing PM rows (backfill), and traffic is unchanged.
- **Signature.** LOST CONTACT only; the PM rows are complete and traffic is unchanged. With `scope=subnet` the onsets spread over one poll cycle.
- **Truth roots.** The NE, or with `scope=subnet` every NE of the group.
- **Real world.** A DCN or NMS-side outage: the NMS loses the NE while traffic flows. The subnet scope is a management gateway, VPN, firewall or poller outage behind which a whole group of NEs disappears.
- **Automatic target.** A non-core site; `scope=ne`. The automatic lists do not use the subnet scope.

### R-19 (code P-19): wired port failure

- **Mechanism.**
  - Node target: the site's own port goes down, and the site's flows stop.
  - Link target on a wired or leased link: the cable is cut.
  - Link target on a radio link: the Ethernet port at `a` goes down and routing excludes the hop, while the radio stays up.
  - In each case "Loss of Carrier" is raised on the port's NE. The `kind` parameter is recorded in `truth.json` but does not change the behaviour.
- **Signature.**
  - Node: Loss of Carrier, and the site's flows drop to 0.
  - Link: routing fails over around the hop, management below it is lost, and the radio PM stays clean.
- **Truth roots.** Node target: the site. Link target: the link, so both end sites (the `a` end is also listed as a root NE).
- **Real world.** A fibre cut, a failed SFP or a failed Ethernet port between a radio and a router or a co-located radio.
- **Automatic target.** A leased or wired link (cable cut), else a site port; `kind=optical`.

### N-1: DCN tree cut

- **Mechanism.** The management-tree hop is cut: both transmitters go off. In-band management below it is lost.
- **Signature.**
  - LOF and UAS at both ends.
  - LOST CONTACT on the subtree, in polling order: each NE is polled every 150 s at its own phase, and LOST CONTACT follows its first failed poll by h × the per-hop delay.
  - Data fails over when the mesh allows.
- **Per-hop delay.** 73 s with the Network A calibration, the slope of the measured per-hop delays; 33 s without a measured value.
- **Truth roots.** The hop: both end sites.
- **Real world.** A link failure cuts the in-band management path to everything behind it.
- **Automatic target.** A radio management-tree hop with a subtree.

### N-2: overlay or flow cut along a tree edge

- **Mechanism.** The flows of every site in the subtree below a management-tree edge are dropped (a pinned overlay). RF and management are untouched.
- **Signature.** The subtree's throughput falls to 0, RF and management stay clean, and no alarm is raised. TDM, LDP and BGP service alarms are not modelled.
- **Truth roots.** The tree edge: both end sites.
- **Real world.** A VPN, pseudowire or service-overlay cut that leaves the radios and the management up.
- **Automatic target.** A management-tree edge with a subtree of 2 to N/4 sites.

### N-4: power father group dark

- **Mechanism.** Every NE of a power group is powered off with a dying gasp. The group is given as `g:<power_group>`, or as a node target, whose power group is used. The default power group of an NE is `pf<father id>`: sites fed by the same father form a group. Members need not be radio-adjacent.
- **Signature.** Every member goes dark and raises "Unit Performed Power up" on return. The neighbours see LOF, and LOST CONTACT is raised.
- **Truth roots.** Every member of the group.
- **Real world.** A common power feed, battery or shared-site power failure that takes non-adjacent sites down together.
- **Automatic target.** A power group with 2 to N/4 members, none of them a core.

### N-5: timing-tree cascade

- **Mechanism.** The hop is cut, as in N-1. Sync is then lost down the tree: each NE of the subtree enters holdover after 83 s × its hop count. 83 s per hop is a measured median.
- **Signature.** The N-1 signature, plus a depth-ordered cascade of "System Synchronization Reference in Holdover Mode".
- **Truth roots.** The hop: both end sites.
- **Real world.** A link failure cuts the SyncE or 1588 timing distribution, so downstream NEs change source or enter holdover.
- **Automatic target.** A radio management-tree hop with a subtree of 3 or more sites.

### N-6: scheduled-operation storm (no root cause)

- **Mechanism.** At every `period_s`, `phase_s` past the period on the wall clock, each NE of the group takes part with probability `share`. A participant emits "Configuration file backup generation started" after up to `jitter_s` of delay, and "Configuration file backup created" 20 s later. Nothing fails.
- **Signature.** Configuration-backup EVENT bursts at minute :07 every hour. The root lists of `truth.json` are empty.
- **Truth roots.** None; the case is not scored. It shows what each algorithm reports under a periodic storm that has no fault behind it.
- **Real world.** An hourly configuration backup or another scheduled management job.
- **Automatic target.** `g:all`; `share=0.1`.

### R-26 (code P-26): L3 adjacency loss with the radio up (realism v2, C1)

- **Mechanism.** From t0 + `dead_s` to t1 the hop leaves routing (the routing adjacency of both end NEs is down); the radio, its PM, power and units stay up. Traffic reroutes where the mesh allows and is lost otherwise; in-band management below a management-tree hop is lost (LOST CONTACT in polling order). After t1 the hop re-enters routing after `model.route_hold_s`.
- **Signature.** Insight: LOST CONTACT below a management-tree hop, no radio or port alarm at the hop's ends, the hop's Ethernet traffic at 0 with clean radio PM; a hop with nothing managed below it is silent (report group per case). Original codes: `ospf_neighbor_down` at both ends at t0 + `dead_s`, `ospf_neighbor_up` after the hold.
- **Truth roots.** `root_link_ids` = [the hop]; `component` = `l3_adjacency`.
- **Targets** (`make_cases.py --realism`): a radio DCN-tree bridge hop with a subtree, else a radio hop on a cycle that is not a DCN-tree edge.
- **Switch.** Realism step C1 (`--realismSkip=C1` and `--legacy=1` reject the id).

### R-27 (code P-27): VPN service loss at an aggregation PE (realism v2, C2)

- **Mechanism.** The VPNs whose path runs through the site (`share` of them) are black-holed from t0 and withdrawn after `detect_s`; radio, management, sync and core traffic stay clean.
- **Signature.** Silent in Insight (no L3 key) and in the original codes (they read core flows only); the VPN throughput of the affected paths drops (PM only).
- **Truth roots.** `root_ne_ids` = [the site]; `component` = `vpn_service`; the affected VPN ids are listed.
- **Targets.** A non-core site of radio degree >= 3 on the most VPN paths (>= 2) of the probe's `vpn_paths.csv`.
- **Switch.** Realism step C2.

### R-28 (code P-28): TDM circuit endpoint fault (realism v2, C3)

- **Mechanism.** The E1 attachment circuit at NE a of the TDM circuit carried by the radio link a-b fails (`kind=ais`: AIS from the upstream equipment; `kind=los`: loss of signal at a's E1 port). a raises the port alarm, the service end raises loss of frames `lag_s` later; `mode` hit (short repeated hits) or hold, `fanout` extra circuits of a. Radio, routing, flows and PM are untouched.
- **Signature.** `tdm_ais` (2012) or 2016 LOS on a's E1 port, `tdm_lof` (2009) at the far end; only these keys. The writer puts them on the circuit's E1 port (`E1-<slot>.<port>`, realism step C3).
- **Truth roots.** `root_ne_ids` = [a]; the circuits are listed in `tdm_circuits`.
- **Targets.** A radio link with both ends IP-20N / IP-20G, the failing end drawn by seed, `kind=los` on 4.3 %; skipped with a calibration whose network writes no TDM alarms (Network B).
- **Switch.** Realism step C3.

### R-29 (code P-29): modulation instability (realism v2, C4)

- **Mechanism.** `mech=config` (default): the storming receiver's ACM thresholds sit `margin_db` above its calm MSE with no hysteresis, and short MSE excursions (at most 9 s) switch the profile about 130 times per 15 min at nominal level; `mech=burst` uses the hop's own thresholds.
- **Signature.** Silent in Insight (the 10-s Radio signal degrade debounce never completes); PM only: MIN_PR below MAX_PR at nominal RSL, MSE spread, a few ES.
- **Truth roots.** `root_link_ids` = [the hop].
- **Targets.** An Adaptive radio hop (tree hop first); `dir=both` on 36 % of the cases.
- **Switch.** Realism step C4.

### BG: background (not a fault)

- **Mechanism.** `--background=1` turns on:
  - calibrated fades, with rate per link-day, depth and duration from the calibration;
  - chronic hops: 5.4 % of links carry a static 6.4-21.4 dB extra attenuation;
  - NE-level PM-gap runs and rare network-wide gaps;
  - a weekend demand factor;
  - Poisson nuisance alarms for the keys the model does not raise itself;
  - wall-clock-locked scheduled operations.
- **Truth.** The episodes are listed in `truth.json` with `id: "BG"`. They are never part of the label.

## 5. Groups and the silent scenarios

### 5.1 Report groups

The reports group the scenarios as `GROUPS` and `SCEN` in `unified_sim/report/common.py` define them:

| Group | Meaning (`common.py`) | Members |
|---|---|---|
| one-element | one hop, one radio unit, one port or one NE function is the root | R-1, R-6, R-12, R-13, R-15 (when it alarms), R-16, R-17, R-19, R-28 (codes P-1, P-6, P-12, P-13, P-15, P-16, P-17, P-19, P-28) |
| site | a whole site, and for R-7 its direct children, goes dark | R-2, R-7 (codes P-2, P-7) |
| network-wide | one root with many dependents tied by a field, a tree or a group | R-14 (code P-14), N-1, N-4, N-5 |
| traffic/control | a data-, control- or management-plane fault with clean RF | R-18 (code P-18), R-26 (code P-26) when it alarms |
| silent (KPI-only) | the fault raises no alarm; only PM and KPIs carry it | R-3, R-4, R-5, R-9, R-10, R-11, R-27, R-29 (codes P-3, P-4, P-5, P-9, P-10, P-11, P-27, P-29), N-2 always; R-15 and R-26 (codes P-15, P-26) per case when they raised no alarm |
| no-fault | not scored | BASE, N-6 |

### 5.2 The silent scenarios

| Scenario | Where it shows |
|---|---|
| R-3 (code P-3) | throughput and utilisation along the core-to-site path |
| R-4 (code P-4) | throughput of one direction |
| R-5 (code P-5) | errored seconds at one receiver |
| R-9 (code P-9) | a small throughput loss through the node |
| R-10 (code P-10) | zero throughput through the node |
| R-11 (code P-11) | zero throughput beyond the hop |
| N-2 | zero throughput in the subtree |
| R-15 (code P-15) | MSE and ACM profile; "Radio signal degrade" when it crosses the threshold |

R-26 without a management-tree hop, R-27 and R-29 are silent too. These faults are visible only in the 15-minute measurements; the alarms of such a case are all background.

---

## 6. Adding a scenario

1. Simulator: a row in `Registry()`, the truth footprint, a state-only effect in `Engine::ApplyFault`, and alarm keys from `unified_sim/writer/alarm_catalog.json` only. Compare with the BASE case of the same seed.
2. `unified_sim/runner/make_cases.py`: a target rule, so that the automatic case lists include it.
3. `unified_sim/runner/expected_popups.json`: the alarms that a case must show.
4. `unified_sim/report/common.py`: report group and text.
5. `app/catalog/arguments.json` of the dashboard: label, parameters, ranges and help; `python tools/check_catalog.py` names what is missing.
6. An entry in sections 2 and 4 of this page.
