# Simulator dashboard: design and contracts

This page explains how the dashboard works inside, how to change it and how to test it. It is the contract between its parts:
backend modules, the live trace of the simulator, and the browser modules. [README.md](README.md) is the user's guide; the page
Help shows both. Change this page when you change a contract. Where the two differ, the code is right; correct this page.

| Section | Content |
|---|---|
| [1](#1-what-it-must-do) | What it must do |
| [2](#2-rules) | Rules |
| [3](#3-folders) | Folders, data, environment |
| [4](#4-http-api) | HTTP API: 4.1 catalogue, 4.2 networks, 4.3 experiments, 4.4 planned truth, 4.5 check, 4.6 live, 4.7 analysis, 4.8 files, 4.9 Magneton, 4.10 trash |
| [5](#5-live-trace-and-sim_wrappy) | Live trace, `sim_wrap.py`, image facts |
| [6](#6-browser-modules) | Browser modules |
| [7](#7-look) | Look |
| [8](#8-working-on-it) | Development container |
| [9](#9-pages) | Pages |
| [10](#10-how-to-change-it) | How to change it: recipes |
| [11](#11-how-to-test) | How to test |
| [12](#12-known-limits) | Known limits |

## 1. What it must do

1. Every argument of an experiment can be chosen in the browser.
2. Before a run: is it valid, which settings apply, which of them are defaults, which input files are used. Every input
   file can be shown and downloaded.
3. During a run: verbose, real-time information on what happens inside ns-3.
4. The network on a map when one topology is selected, a sketch of every selected topology otherwise, with the faults that
   are planned and the actual root cause.
5. After the run: analysis of the generated data on top of the map, and the Magneton algorithm, which can be run, changed
   and updated by a click, with its answer on the same map.
6. Clear and detailed pages.

## 2. Rules

- **Real data only.** Every number comes from a file or a running process. A missing value is shown as missing (`null` in JSON,
  a dash on the page).
- **The runner's work folder is the truth.** The dashboard writes `experiment.json`, `stages.json`, `sim.sh`, `cases.csv`,
  `preflight.json`, `preview/`, `magneton_runs/`, `replaced/`, `dataset/`, `exports/` and `logs/stage_*.log`. Simulator output stays
  as the runner wrote it.
- **Nothing of the user is deleted without their word.** Experiments and versions go to the trash, results of edited cases to
  `replaced/`, replaced code to `old/`. Files are written beside the old ones and renamed, so an error leaves the old state.
- **The runner's rules are imported, never copied.** Targets and placement come from `make_cases.py`, fault-caused alarms from
  `gates.py`, ranks from `score.py`, run times from `launch.py`.
- **Simulator results stay byte-identical** to the release build. The live trace only reads state.
- **Security.** The port is local and has no login. `http.py` checks the Host header (`MWU_ALLOWED_HOSTS`), refuses API requests of
  other web pages (`Sec-Fetch-Site`; `raw` and `exp/*/site` are open to the sandboxed reports), and reads the body of every POST,
  which must be exactly `application/json`. Names, paths and command-line values pass `config.NAME`, `config.TOKEN` and
  `config.inside`. Commands are argument lists. Bad input raises `Bad` with a sentence that tells the user what to do. Pages get a
  CSP without inline scripts; files of an experiment open in a sandbox without API access.
- **Words** (the same everywhere): "BASE (no fault)", "Input: Window / Onset", "Symptom model: standard / with Insight types",
  "Rank (window / onset)", "Parallel cases", "out of routing" for links of the trace, "not ranked", "place 13" for a ranked true
  root below ten. Onset "uses the known start of the fault, which nobody has in the field". Times of day are UTC and say so once.
- **Offline first.** The one exception is the OpenStreetMap layer, which the user switches on.
- **Text** is plain, affirmative and short. Pages show R-x; code ids P-x stay in fault strings and in the API.
- Python 3.12, standard library for the server, plus `requirements.txt` (numpy, pandas, pyarrow, networkx, matplotlib,
  python-docx, sympy). Browser code is plain ES modules without a build step and without libraries.

## 3. Folders

```
.
  Dockerfile, docker-compose.yml, .env.example, requirements.txt, certs/, third_party/, topologies/
  context/code/                simulator source, runner, writer, translator, networks, calibrations; becomes /opt/mwu/code
  context/magneton/            the Magneton method, laid over /opt/mwu/code by the build; an empty folder gives an image without it
  patches/live_trace.patch     simulator instrumentation applied at build time (section 5)
  patches/report_window.patch  wording of the report programs: the analysis window instead of "6-h window" (section 5)
  tools/make_geo.py            builds static/geo/*.json (offline map background)
  tools/check_catalog.py       compares catalog/arguments.json with the shipped sources
  tests/test_*.py, make_e2e.py section 11
  app/server.py                imports the modules below, starts the server, GET health
  app/sim_wrap.py              started by every experiment's sim.sh around the simulator (section 5)
  app/prepare_cases.py         stage "cases"
  app/magneton_rerun.py        stage "magneton" and the test button       app/build_dataset.py   stage "dataset"
  app/catalog/arguments.json   every argument, scenario text, realism step, calibration (4.1)
  app/mwdash/config.py         paths, name patterns, small helpers         http.py          routes, JSON, files, archives, SSE
  app/mwdash/catalog.py        meta, sysinfo, docs                         topo.py          graphs, probes, targets, try-fault
  app/mwdash/experiments.py    create, cases, stages, run, stop            preflight.py     stage "check"
  app/mwdash/live.py           event stream                                analysis.py      alarms, PM, truth, ranks
  app/mwdash/algorithms.py     Magneton versions and runs                  files.py         view, download, export
  app/mwdash/trash.py          list, restore, empty
  app/static/index.html, css/  tokens.css (all colours), app.css, pages.css, map.css, charts.css, page-<id>.css
  app/static/js/               core.js, ui.js, map.js, charts.js, app.js, theme.js, parts/, pages/
  app/static/geo/              offline map data with its licences            app/static/dev/  test pages, left out of the image
```

In the image: `/opt/mwu/{app, code, docs, bin, ns3, ns3-debug, patches, venv, image_info.json}`. `code/BUILD_INFO.json` holds
`simulator, source_md5, sets`. The user is 1000; it owns `/data` and the folder `code/unified_sim/topology/sets`, where
attached sets are linked.

| Environment variable | Default in the image | Use |
|---|---|---|
| `MWU_CODE`, `MWU_DATA` | `/opt/mwu/code`, `/data` | code tree, data folder |
| `MWU_BINARY`, `MWU_NS3_DIR` | `/opt/mwu/bin/mw-unified`, `/opt/mwu/ns3` | release simulator and its libraries |
| `MWU_BINARY_DEBUG`, `MWU_NS3_DEBUG_DIR` | `/opt/mwu/bin/mw-unified-debug`, `/opt/mwu/ns3-debug` | build with ns-3 log |
| `MWU_EXTRA_SETS` | `/topologies` | attached topology sets |
| `MWU_ALLOWED_HOSTS` | empty | further host names the server answers to; `docker-compose.yml` passes it on |
| `MWU_DOCS` | empty: `docs/` beside `app/` | folder with README.md and DESIGN.md for the page Help |

Data folder `/data`: `experiments/<name>/`, `algorithms/<version>/`, `trash/`, and `cache/` (`probe/`, `calib/`, `view/`,
`analysis/`, `topologies.json`; safe to delete).

An **experiment folder** is a work folder of the runner (`unified_sim/runner/launch.py`) plus `experiment.json` (4.3), `stages.json`,
`sim.sh`, `code` (link to the code tree), `logs/stage_<stage>.log`, `preview/<set>__<topo>.json` (4.4), `preflight.json` (4.5),
`seeds/s<k>/` (runs of `make_cases.py` for further seeds), `cases.orig.csv` (the list before the first edit), `tmp/parts/`
(finished parts of an unfinished case list), `replaced/` (4.3), `magneton_runs/<run>/` (4.9). `sim_wrap.py` adds to
`cases/<case_id>/`: `pm_radio.csv.gz`, `pm_eth.csv.gz`, `vpns.csv.gz`, `vpn_paths.csv.gz`, `live.jsonl.gz`, `sim_build.json`, and
on request `1s_*.csv.gz` and `sim.log.gz` (section 5). Experiments of version 1 (no `version` in `experiment.json`) have none of
these; every page works without them and says what is missing.

## 4. HTTP API

Addresses start with `/api/`. Errors are `{"error": "sentence"}` with status 400 (input), 403 (host, other web page), 404 or 500.
A POST needs `Content-Type: application/json` and a `Content-Length`, and an object of at most 64 MB without NaN or Infinity; a
request with `Transfer-Encoding` is refused, and a connection whose request body stayed unread is closed. JSON above 20 kB is sent
with gzip. Archives are sent in chunks, so a download that breaks off counts as failed; files that vanish meanwhile are left out. Case ids contain slashes, so they travel as the query value `case`. `t` = seconds from the start of
the simulation, `*_epoch` = Unix seconds, simulated time is UTC. `null` = file or value missing; `[]` = the file has no such row.

`GET health` -> `{ok, failed:{module: error}, modules}`. A module that fails to import is listed here; the others work.

### 4.1 Catalogue (`catalog.py`)

`GET meta` ->
```
{ build: {simulator, source_md5, sets, ns3, profile, trace, debug_binary},
  host: {cpus, mem_total, mem_available, disk_free, disk_total}, binary_ok, default_skip: "7.4,7.6",
  calibrations: [{id, label, writer_style, note, file}],
  scenarios: [Scenario], arguments: [ArgGroup], realism_steps: [{id, title, where, round, switchable, default_on}],
  ns3_log_components: [285 names], ns3_log_all_only: [19 of them that print only with =**], active_algorithm: "builtin",
  fixed: {program: {option: reason}},          // options the form leaves out, with the reason
  catalog_differences: [text] }                // open differences of arguments.json and the sources, computed once per start
Scenario = {id:"P-1", label:"R-1", title, text, targets:["node"|"link"|"carrier"|"group"], needs_realism,
  step: realism step without which the simulator refuses it | null, ends: ["failed unit at","facing"] | null,
  group:"one-element|site|silent|network-wide|traffic/control|no-fault", mechanism, target_rule, root_rule,
  signature:[alarm names], signature_keys:[alarm keys, same order], signature_note,
  params:[{name, label, default, type:"number|enum|bool|text", choices:[{value,label}], unit, min, max, step, help}]}
ArgGroup = {id, title, note, args:[Arg]}
Arg = {key, label, type:"number|int|enum|bool|text|datetime|list", default, min, max, step, choices:[{value,label}], unit, help,
  where:"cases|simulator|runner|translator|algorithm|dashboard", flag, advanced, only_if:{key:[values]},
  path, source, why, format:"epoch"|"clock"|null, on_label, unavailable}
```
- `path` = place in the experiment's config, for example `args.sim_hours`, `sim_flags.vpnShare`, `ns3_log.on`,
  `algorithm.options.tau`, `validate`. `source` = where the default is defined; `dashboard` needs a reason in `why`.
  `only_if` with several keys: all must hold. The choice value "" means "leave the parameter out". `unavailable` = why this image
  cannot do it.
- Ids, target kinds, parameter names and defaults come from `Registry()` of the shipped `mw-unified.cc`; options and defaults from
  `AddValue` and `struct Config`; steps from `kRealismSteps`, `kRealismFixed`, `kRealismDefaultSkip`. `arguments.json` adds texts,
  units, ranges and choices. What only the source knows still appears: a scenario with its own text, a simulator option in the
  group "Further simulator options".
- `format: "clock"`: seconds that the form shows as simulated time (`ns3_log_from`, `ns3_log_to`).
- 0/1 options of the simulator have type `bool` with a numeric default, so the form returns 0 or 1.
- `target_rule` reads "The runner picks ... By hand: ..."; the setup page splits it there.
- `steps` also lists steps of the runner and of the topology sets, with `switchable` false.

`GET sysinfo` -> `host` plus `{cpu: busy share 0..1, load: [1, 5, 15 min]}`.

`GET docs?page=guide|design|scenarios|realism|algorithms[&id=]` -> `{page, id, title, root, file, text,
sections:[{id,title,level}]}`. `id` is R-1 or P-1, a realism step such as 2.4, a section number or a heading id; without it the
whole document comes. `guide` is README.md and `design` this page, with `root` null.

### 4.2 Networks (`topo.py`)

`GET topologies` -> `{sets:[{id, title, note, coords:"real"|"shifted", extra, n, items:[{name, sites, links, where, lat, lon}]}]}`.
`extra` marks an attached set. The folders are looked at again after 5 s.

`GET topology?set=&name=[&probe=1&model=realism|batch2&calib=&seed=&realism_skip=]` -> **Graph**:
```
{ set, name, coords, coords_note, where, bbox:[minLon,minLat,maxLon,maxLat],
  nodes:[{id, name, lat, lon, role, core, father, depth, mgmt_group, power_group, device_type, degree}],
  links:[{id:"a-b" (a < b), a, b, type:"radio"|"leased", km, freq_mhz, bw_mhz, carriers, xpic, protection, rsl_dbm, tx_dbm,
          rx_th_dbm, margin_db, cap_mbps, acm, atpc, tree, bridge, device_a, device_b}],       // device_a belongs to a
  groups:{mgmt:{g1:[ids]}, power:{p1:[ids]}},
  stats:{sites, links, radio, leased, cores, trees_depth, km_total, bands:[{label,n}], devices:[{label,n}], bridges, cycles},
  file:{root, path}, defaults:{seed, calib, calib_why}, probe: null | {seed, calib, model, skip, seconds, cached} }
```
`probe=1` runs the simulator for 15 simulated minutes without a fault, as `make_cases.py` does, and fills in what the topology
file leaves open; the newest 200 results are kept in `cache/probe/<key>`, where the key covers simulator, topology and
calibration. At most three simulator runs started by this module run at once. Without a probe, open fields are null. Every link
that is no radio link has type `leased`, with null radio fields.

`GET topology/targets?set=&name=&scenario=P-1[&p14_kind=&model=&seed=&calib=&realism_skip=]` -> `{scenario, nodes, links, groups,
preferred:{nodes,links,groups}, write_as:{link id: target text}, notes}`. The first lists hold what the simulator accepts;
`preferred` is what `make_cases.py` would choose from (its own `pick_targets()` runs in a private copy of the module), for R-29
without links whose highest profile is 0. Group names come without `g:`. `write_as` gives the order of the two sites where it
matters (P-17 child first; P-4, P-5, P-15, P-29 father first). The first call for a network needs two probes.

`POST topology/try-fault {set, name, faults, model, seed, calib, realism_skip, sim_flags}` -> `{ok, rc, message, seconds,
truth:[Truth]}`: a 15-minute run with the times moved to 100..800 s; the simulator's own parser decides. `faults` is a fault string
or a list `[{id, target, params, t0, t1}]`; `t1` null = to the end of the run. `sim_flags` are the options that change the answer,
such as `vpnShare` for R-27, with the ranges of `arguments.json`.
```
Truth = {id, label, spec, target, params, t0, t1, root_nodes, root_links, affected_nodes, affected_links, notes
         [, seed, calib, error in preview/]
         [, component: text|null, vpn_ids:[ids of R-27 and others] in GET case]}
```
The weather field **R-14 (P-14)** lists the links under its cell as `root_links`. Labels and scores count its centre site alone:
the pages use `rootLinks()` of `netpanel.js`.

### 4.3 Experiments (`experiments.py`)

`GET experiments` -> `[{name, notes, created, stages, n_cases, done, failed, running: number of running cases, topos,
custom_cases: number, version: 1|2, scenarios (own cases included), verdict, answer, scores}]`.

**`answer`** = `{run, version, options, label}` names the Magneton answer that stands for the experiment; `scores` and
`cases[].ranks` come from it. It is the newest finished run `auto_*` that covers every finished case and began after their
simulations ended, else `{run:"built-in", version:"builtin", options:{}, label:"built-in, during the run"}`. `options` holds what
differs from the defaults, `label` is short: "magneton_1", "built-in, tau 0.4". Pages open with this run and name it. `scores` =
`{"window/all": {arm: shares}, "onset/all": ..}`, shares of `score.py summarize()`.

`POST experiments` with the **config** (stored as `experiment.json`, `version: 2`) -> `{ok, name}`; starts the stage `cases`, then
`check`:
```
{ name, notes, topos:["set/name"], scenarios:["P-1"],            // automatic targets; may be empty when custom_cases has faults;
                                                               // ["BASE"] alone = a run without a fault
  custom_cases:[{tag:"MY_1", topo:"set/name", fidelity:"low"|"high", faults:[{id, target, params:{}, t0, t1|null}]}],
  model:"realism"|"batch2", realism_skip:"2.4,6.3", fidelity:"low"|"high"|"both", p14_kind:"rain|temp|storm|mains",
  orig_layer, keep_insight, validate:"fail|warn|off",
  args:{ sim_hours, start_epoch, background, seed, seeds, calib, fault_t0, fault_t1, win_start_utc, win_hours,
         win_baseline_hours, rate_scale },
  sim_flags:{vpnShare:0.2, ..},
  ns3_log:{on:false, components:"TcpSocketBase=level_info", from_s:null, to_s:null},      // simulated seconds; null = automatic (5)
  algorithm:{version:"builtin", options:{}, auto:true},  jobs, timeout_min }
```
- `args` may hold any key of `arguments.json`; `placed()` moves it to its `path`. The keys `ns3_log_on`, `ns3_log_components`,
  `algorithm_version` and `algorithm_auto` have a path that differs from their name.
- `seeds` is a count (1 to 50) or a list. `timeout_min` is the **smallest time limit in seconds** (60 to 2,592,000), handed on as
  `MWU_TIMEOUT_MIN`. `jobs` is limited to the number of processors.
- `target`: `4`, `4-18`, `4-18#1` (carrier 1), `g:p3`. Tags that look like the runner's own (`BASE`, `P-01`, `P-01_s2`) are refused.
- `realism_skip`: empty = the build's own list, a list replaces it, `none` switches every step on.
- `sim_flags` are checked against the ranges and choices of `arguments.json` (`experiments.check_flag`).
- An experiment of that name without a `cases.csv` goes to the trash and is replaced, so a refused fault can be corrected. The new
  one is built as `experiments/.<name>.part` and renamed when it is complete.

`POST experiments/estimate` with the same body (`name` may be missing) -> `{cases, networks, prepare_s, work_s, wall_s, jobs,
disk_mb, basis, notes:[texts]}`. It writes nothing and answers 400 with the sentences of the creation. It is in `preflight.py` and
uses `experiments.clean_config(q)`.

`GET exp/{name}` -> `{config, stages, cases:[Case], progress, topologies, answer, scores, cases_md5, magneton_runs, reports,
exports, preflight:{verdict, counts, created}|null}`
```
Case = the cases.csv row (texts) plus {state:"waiting|running|done|failed|interrupted", stage, error, stages_s, started, finished,
       case_bytes, universe, ranks:{window:{magneton, magneton_insight}, onset:{..}}, preview:[Truth]}
progress = {cases_finished, cases_queued, eta_s, final, elapsed_s, running:{}        from the runner's progress.json
            total, done, failed, n_running, waiting, interrupted}                    counted from the case states
topologies = {"set/name": {n_sites, n_links, n_radio, n_cores, calib_population, seed, error, skipped:{scenario: reason}}}
```

| POST exp/{name}/... | Body | Answer |
|---|---|---|
| `prepare` | `{}` | `{ok}`; stages `cases` and `check` again for an experiment without `cases.csv` (stopped, failed, interrupted) |
| `cases` | `{rows:[{from: template case id, + changed EDITABLE columns}], md5?}`, the complete new list. `md5` = `cases_md5` of the list that the page loaded; another one is refused | `{ok, n}`; the check follows |
| `run` | `{jobs, timeout_min}` | `{ok, jobs, timeout_min, note}`; finished cases are kept. `note` (text or null): the Magneton run after the simulation is left out, because its version is gone |
| `stop` | `{}` | `{ok, stopped, stages}`, when all processes are gone; after a stopped run `score.py` ranks the finished cases |
| `report` | `{skip_case_docs}` | `{ok}` |
| `dataset` | `{}` | `{ok}` |
| `duplicate` | `{name?}` | the config for the form; nothing is created. Edited cases come as `<tag>_edited`; `lost` = texts for the changes of the list that the settings cannot hold |
| `trash` | `{}` | `{ok, moved_to, id}` (4.10) |

**A changed or removed case** that has files: `replace_list()` moves its folder to `replaced/<case with / as __>__<time>/`, with its
answers as `magneton_runs/<run>/` in it, its temporary folder as `unfinished/` and its log as `run_case.log`. Its rows leave
`scores.csv` and `magneton_runs/*/scores.csv`, and `scores_summary.json` goes. All new files are written first; moves are taken back
when one fails. A row counts as changed when a non-empty column differs from the row with the same case id.

`GET exp/{name}/log?stage=` -> `{text}`, the last 20,000 characters of a stage log.

**Stages:** `cases`, `check`, `run`, `magneton`, `dataset`, `report`. A stage is a process group with its log in
`logs/stage_<stage>.log`. One stage runs at a time for each experiment; `start(d, stage, cmd, env, cwd, then=[..])` queues
followers, and a watcher thread writes the result and starts the next one. States: `running`, `queued`, `done`, `failed`,
`stopped`, `interrupted` (cut off by a container restart). A record is `{state, started, finished, seconds, rc, error}`; `t0`,
`cmd`, `env`, `cwd` stay in `stages.json`. All stages get `MWU_BINARY=<experiment>/sim.sh`; `check` gets the simulator itself.
When a stage program is killed by a signal, its cases are ended too and the error names the signal. `tidy()` removes half dataset
archives and left-over temporary folders at each stage start, at stop, and at server start.

While an experiment is being stopped, and while `launch.py` or `run_case.py` works in its folder without a stage (started by hand),
every start is refused with a sentence (`free()`).

**Stage `cases`** (`prepare_cases.py`) imports `make_cases.py` and sets its constants (seed, calibration, times), because these
have no options there. Each network and seed is a part with a process of its own, at most min(8, jobs) at a time; finished parts
stay in `tmp/parts/` until the list is complete, so a stage that was cut off goes on from there. When a `make_cases.py` ignores a
value, the stage stops and names it. Further seeds have tags such as `P-01_s2` and their own `BASE_s2`; a fault keeps the place of
the first seed where the rules allow it. A refused own fault stops the stage with the last line `STOP: ...`; a refused automatic
one is left out, with the reason in `cases_manifest.json`. BASE rows get `fault_t0` when the fault start differs from 50400, so
that their onset slice lies where the faults begin.

**Realism steps of one case:** the column `realism_skip`. `run_case.py` joins it with the experiment's list, and any list replaces
the build's default, so it must name 7.4 and 7.6 to keep them off.

**After `run`** the stage `magneton` follows when `algorithm.auto` is on and version or options differ from what `run_case.py`
already did. The run is called `auto_<version>[_n]`.

### 4.4 Planned truth

`preview/<set>__<topo>.json`: `{case_id: [Truth]}`. One 15-minute run for each topology and seed with all fault strings together,
plus one run for each string with P-14, P-28, P-29, N-6 or `mode=mix`, whose drawn values depend on the place in the string. Root
and affected lists are null when the simulator refused the fault; parameters that the run draws are null. The run follows an R-14
cell for hours, so the true area is larger than the planned one; `notes` says so.

### 4.5 Check before the run (`preflight.py`)

`POST exp/{name}/check` starts the stage; `GET exp/{name}/check` ->
```
{ created, verdict:"ready"|"warnings"|"blocked", counts:{pass,warn,fail,info}, stale: the case list changed since, cases_md5,
  checks:[{group, id, title, status:"pass|warn|fail|info", detail, evidence, fix}],
  settings:[{group, key, label, value, default, changed, unit, source, help}],
  inputs:[{role, title, root, path, size, md5, modified, used_by}],      // root + path open in the viewer (4.8)
  commands:[{case_id, program, args:[..]}], estimate:{cases, seconds_serial, seconds_wall, jobs, basis, disk_mb} }
```
Without a check, every field is null or empty. `POST exp/{name}/try-fault {from: case id, faults}` asks the simulator with this
experiment's options, seed and calibration and answers like `topology/try-fault`, plus `text`, the simulator's own line.

`GET exp/{name}/inputs` -> `<name>_inputs.tar.gz`: every input file as it is now under `experiment/, code/, bin/, ns3/` or
`ns3-debug/, app/, algo_<version>/`, `MD5SUMS.txt`, and `commands.sh` with the command of every case for the paths of the archive.

Groups: Simulator, Networks, Calibration, Cases and faults, Times, This machine, High fidelity, Programs around the simulator,
Estimate. Ids start with `sim.`, `net.`, `cal.`, `case.`, `fault.`, `time.`, `host.`, `high.`, `py.`; the others are `run.time`,
`run.limit` and `error.<function>`. `check.js` links remedies by these prefixes, and it reads the log: keep `== Section`,
`[ ok ]|[info]|[WARN]|[FAIL] title: detail`, 9 spaces before evidence, `       > remedy`, and in the stage `cases`
`[cases] N cases in cases.csv`, `[preview] ...`, `  simulator: <topo>, 15 min, seed N, ...`, `! ... left out`, `STOP: ...`.

| Check | What it does |
|---|---|
| `cal.load.<pop>` | share of the traffic that a fault-free run of 15 minutes delivers: warning below 80 %, note below 95 % |
| `cal.format` | Insight writer and format check on the probe of up to 12 combinations of calibration and network |
| `fault.strength`, `fault.strong` | depth against the margin of the target, ATPC and the backup of R-6 included; faults that do more than their scenario says |
| `run.limit` | warning when a case needs more than 70 % of its time limit |
| `high.log` | components, log period of the cases, components that stay silent |
| `py.magneton.builtin`, `py.magneton.after`, `py.magneton.<version>` | Magneton loads: simulation stage, own options, own version |

### 4.6 Live view (`live.py`)

`GET exp/{name}/stream[?case=<focused case>]` -> server-sent events:
```
snapshot  {t_wall, stages, progress (4.3 plus jobs, updated, topo_jobs),
           sys:{cpu, cpus, mem, mem_total, mem_available, disk_free, disk_total, load},       // cpu and mem are shares 0..1
           cases:[{case_id, state, stage, stage_since, stages_s, sim:{t, sim_s, wall_s, rate}|null, error}]}
trace     {case_id, reset, recs:[..]}             records of the focused case (section 5), in order, at most 2000 per event
log       {src, case_id|null, reset, old, lines}  src: stage:<stage>, sim, writer, validate, orig_alarms, translator,
                                                  translator_orig, case; at most 500 lines per event
```
- A snapshot is sent when something changed (looked at once a second) and every 3 s while a program works. The first one is
  complete; later ones have `partial:true, n_cases` and in `cases` only the changed rows, to be merged by `case_id`. Another case
  list comes complete.
- The first trace event is always `{reset:true, recs:[]}`; then the whole history comes, its first part with `reset:true`.
- `reset` in a log event: the file began again (`lines` may be empty). `old:true`: written before the browser came, so the time of
  a line is unknown. At most 64 kB of history for each log; a line says how much is left out.
- Without a trace, records come from the `[MWU] simulated N h` lines with `"src":"sim.log"`: `init` with `v:0`, ticks with `t` and
  `w`, `end`.
- A `sim.log` that became `sim.log.gz` goes on without a reset; the missing rest is read from the archive.
- `/proc` shows whether a "running" case really has a process. The stream ends 0.4 s after the browser leaves.

### 4.7 Analysis (`analysis.py`)

Nodes are simulator ids; Magneton's sites are mapped through `COMPS[].ne_ips` and `ne_map.csv`, as `score.py` does. The **twin** is
the case without a fault with the same topology, seed, hours, start, background, calibration and realism steps; without one of the
same fidelity the other fidelity serves for alarms and radio PM. **Fault-caused** alarms are the rows the twin does not have
(`gates.py split_rows`). Parsed files stay in memory until they change. Only `cache/analysis/<experiment>.json` is written.

`GET exp/{name}/case?case=` ->
```
{ case: cases.csv row, status: content of status.json with state, twin: case id|null, truth_from:"run"|"preview"|null,
  times:{start_epoch, sim_s, win:[t0,t1], baseline, onset:[t0,t1]|null (the slice begins after the run), fault:[t0,t1]|null},
  truth:[Truth], background:[{kind, target, t0, t1, params}],
  label:{scoreable, root_nodes, sites, unmapped, site_ids (ids in algorithm_input.json)},   // the last three null before the translator
  hops:{node id: hops from the nearest root | null},
  alarms: null | {total, fault_caused|null, suppressed (twin rows this case lacks), by_key:[{key,title,severity,n,fault}],
          by_node:[{id,n,fault,first_fault_t}], timeline:{bin_s, all:[..], fault:[..]}},
  have:{events, events_error: sentence|null, base_twin, live, insight, deviation, vpns, pm, twin_pm},
  orig_symptoms: null | {window_orig, onset_orig},      // alarms with original codes in the input; they are not in events.csv
  outdated:[run names],                                 // runs that answered an earlier simulation of this case; left out
  magneton:[{run, version, options (variant included), protocol, arm, status, rank|null, universe, runtime_s, notes,
             ranking:[{id, node, site, name, rank, score, evidence}], diagnoses:[first 50 {components, names, probability}], n_diagnoses}] }
```
Run `built-in` is the simulation stage's own answer. Protocols: `window`, `onset`, and `window_orig`, `onset_orig` with the
original codes layer. Arms: `magneton`, `magneton_insight`. Extra statuses: `missing`, `unreadable`. A candidate without a node has
`id` and `node` null.

**Outdated answers.** An answer counts when the case is done and its simulation ended before the run began. Others are left out of
`case`, `matrix` and `compare` and named in `outdated` (`algorithms.score_rows`).

**A damaged events file** leaves `alarms` null and `have.events_error` set; truth, map and answers stay. Other damaged contents
give a 400 with a sentence, and the traceback goes into the container log.

| Address | Answer |
|---|---|
| `GET exp/{name}/obs?case=[&proto=window/onset/window_orig/onset_orig]` | Magneton's real input: `{proto, from, to, n, skipped, n_orig, rows:[[t, node, peer, type, name, severity]]}` by the time of the management system, which can be minutes after the equipment time of `events`. `node` and `peer` are site ids or null. `skipped` = alarms of equipment that is no site of the input, `n_orig` = symptoms with original codes |
| `GET exp/{name}/vpns?case=[&t=]` | `{t, vpns:[{id, path:[node ids], changed_at, src, dst, mbps, kind, share}]}`, the last change up to `t`; `path` `[]` = no path. `mbps` is always null, because no file of the simulator holds it; `kind` and `share` (part of the source site's traffic) need `vpns.csv.gz`. R-27 takes the service down and leaves the paths: use `vpn_ids` of the truth |
| `GET exp/{name}/events?case=[&fault=0/1&node=&link=&key= (comma lists)&from=&to=&offset=&limit=]` | `{total, offset, rows:[{t, t_end, node, link, carrier, key, title, severity, state, fault}]}`; `from <= t < to`, limit 500, at most 20,000 |
| `GET exp/{name}/replay?case=` | `{sim_s, keys, key_info:[{title,severity}], links, alarms:[[t, t_end or -1, node, linkIdx, keyIdx, fault]], reach:[[node,t0,t1]], link_state:[[t,linkIdx,up]], power:[[t,node,on]], ticks (at most 2000), tick_step}`; the last four are null without a live trace |
| `GET exp/{name}/pm?case=&link=` | `{bin_s:900, link, type, design:{designed_rsl_dbm, rx_threshold_dbm, rsl_oor_dbm_a, rsl_oor_dbm_z, capacity_mbps, distance_km, freq_mhz, bandwidth_mhz, n_carriers, tx_power_dbm, atpc:0/1, planned_max_profile, acm_mode}, t: bin starts, radio:[{carrier, side, node, rsl_min, rsl_max, tsl_max, mse_max, xpi_min, prof_min, prof_max, es, ses, uas, bbe}], eth:[{side, node, tput_avg, tput_peak, util_avg, util_peak, cap_avg}]}` |
| `GET exp/{name}/linkkpi?case=&metric=uas/es/mse/rsl_drop/util/tput_drop[&from=&to=]` | `{metric, title, unit, better:"low", from, to, basis:"twin"/"before"/null, ref, values:{link: number or null}, worst:{link:{side, carrier, dir, now, ref}}}`; `rsl_drop` adds `signal` (false: at least one interval has -99 dBm, the end of the scale: the far transmitter is off, or the fade is that deep) and `dark_bins`, their number; default range: the fault, or the window without one |
| `GET exp/{name}/nodekpi?case=` | `{metric:"deviation", title, unit:"0..1", better, values, top:{node:[{kpi,z,before,window}]}, window, baseline}` |
| `GET exp/{name}/matrix?run=&protocol=&arm=` | `{run, protocol, arm, runs, protocols, arms, n_cases, outdated:[case ids], overall, topos:[{id:"set/topo/fidelity", sites, ..shares}], scenarios:[{id, label, ..shares}], cells:[{topo, scenario, n, rank (median), universe, found, cases}]}`; shares = `{n, answered, top1, top3, top10 (each {k,n,share,lo,hi}, 95 % Wilson), mrr, median_rank}` |
| `GET exp/{name}/summary` | `{cases:[{case_id, topo, fidelity, tag, scenario, label, sites, state, alarms, fault_caused, fault_nodes, suppressed, twin, validate, stages_s, rows, bytes, sim_s_per_hour}], pending (still counted: ask again), states, validate, rows, stages_s:{stage:{n,sum,mean,max}}, dataset, exports}` |

A case with several faults is a scenario of its own in `matrix` and `summary`: id `P-1 + P-2`, label `R-1 + R-2`; its best root
counts.

Measures: `uas`, `es` = sum of seconds; `mse` = highest value (0 = no lock); `util` = highest 15-minute average; `rsl_drop` = fall
of the mean `rsl_min`; `tput_drop` = fall of the mean throughput. Each link shows its worst carrier and direction.

### 4.8 Files (`files.py`)

Roots: `exp:<name>`, `code` (the image's code tree), `algo:<version>` (`algo:builtin` = the code tree), and the image folders
`app`, `bin`, `ns3`, `ns3-debug`. Links out of a root are refused, except an attached set below `code`.

| Address | Answer |
|---|---|
| `GET ls?root=&path=` | `[{name, dir, size, modified}]`, folders first; `tmp` at the top of an experiment is hidden |
| `GET view?root=&path=[&entry=&offset=&limit=]` | `{name, size, modified, kind, decoded_size?, ..}` by kind: json `data`; csv (also parquet, `source:"parquet"`) `columns, rows, cut, offset, total or null, more`; jsonl `rows, offset, total, more`; text `lines, cut, offset, total, more` (`broken_into_lines` for a large one-line JSON); archive `entries:[{name,size}], total`; image, binary |
| `GET raw?root=&path=[&entry=&dl=1]` | the file; `.gz` and `.tgz` always as a download |
| `GET export?root=&path=` | a folder as `.tar.gz`, named `<experiment>` or `<experiment>__<folder>`; links are left out |
| `GET exp/{name}/site/{path...}` | a report folder with working relative links; `reports/` may be left out |

`.gz` files are opened and `entry` opens one file of an archive. A page has 200 rows, at most 1000; a negative offset counts from
the end of a text; longer cells than 4,000 characters are cut and counted in `cut`. Decoded copies are kept in `cache/view` (16,
at most 3 GB together).

### 4.9 Magneton (`algorithms.py`, `magneton_rerun.py`)

A **version** is `/data/algorithms/<name>/` with `code/`, `base/` (the same files as they were at the copy, for diff and revert),
`old/<time>/` (texts that a save, an upload or a revert has replaced), `meta.json` `{name, base, base_md5, notes, created}`,
`tests.json`, `tests.log`. It holds `magneton_runner/`, `alg_sfl_based/`, `vendor/`, `real_data_adapters/`, and from
`unified_sim/translate/` only `magneton_insight.py` and `symptom_model_extra.json`; the rest of that folder belongs to the
translator, which runs with the simulation. `builtin` is the image's code and is read-only; its test result is in
`/data/algorithms/_builtin/`. `active.json` = `{"version": ..}`. In addresses `active` or an empty version means the active one.
Reserved names for versions and runs: `builtin`, `built-in`, `active`, `runner`.

| Address | Answer |
|---|---|
| `GET algorithms[?version=]` | `{active, versions:[{name, builtin, base, created, notes, files, changed, changed_files, md5, defaults, tests:{state:"none/running/passed/failed", when, summary, stale}}], options:[Arg]}` |
| `GET algorithms/{v}/files` | `{version, readonly, files:[{path, size, kind:"python/json/text", state:"same/changed/added/deleted", used, about}]}` |
| `GET algorithms/{v}/file?path=` | `{version, path, kind, readonly, text, md5, size, state, base_text, about}` |
| `GET algorithms/{v}/diff[?against=<version>]` | `{version, base, changed, files:[{path, state, added, removed, diff}], text}` |
| `GET algorithms/{v}/used` | `{version, experiments:[names]}`: experiments whose settings name this version |
| `GET algorithms/{v}/tests` | `{state, when, summary, stale, seconds, md5, counts, checks:[{name, state, detail, s}], log}` |
| `POST algorithms/{v}/duplicate {name, notes}` | `{ok, name, version}` |
| `POST .../save {path, text[, md5]}` | `{ok, path, md5, added, changed, same, kept, version}`; `md5` = what the editor loaded, so a newer file is kept. `kept` = `old/<time>` or null |
| `POST .../upload {name, data_base64[, path]}` | `{ok, added, changed, same, kept, ignored:[{path, why}], version}`; `.py`, `.json`, `.md`, `.zip`, `.tar.gz`, `.tgz`. An archive adds and replaces files |
| `POST .../revert {path}`, `/activate`, `/test`, `/trash` | `{ok, path, removed, kept, version}`, `{ok, active, warning}`, `{ok, version, state, limit_s}`, `{ok, active, id}` (4.10) |
| `POST exp/{name}/magneton {run, version, options:{}, cases:[ids] or null, protocols?}` | `{ok, run, version, options, cases}` and the stage `magneton`. Send only options the user changed: defaults come from the version's code. Without `protocols`, a case list with the original codes layer runs all four |
| `GET exp/{name}/magneton/compare?a=&b=` | `{a, b:{run, title, version, variant, options, finished, code_md5, outdated:[case ids]}, rows:[{case_id, topo, fidelity, tag, scenario, protocol, arm, a:{status,rank,universe}, b, delta}], summary:[{protocol, arm, n, better, worse, same, a, b}], code: null or {same, files}}`. Default of `a`: `built-in`; of `b`: the newest run |

- Python files are compiled and JSON files parsed in a separate process before anything is written; the error names file and line.
  Version code never runs in the server. The **options** are read from the version's code by parsing it: an option added to the
  signature of class `Magneton` appears by itself.
- **A run** copies the version to `magneton_runs/<run>/code`, puts that first on `sys.path` and stops when an algorithm module
  comes from elsewhere. Each case has its own process with limits for time, memory and file size. A crash is recorded as a miss
  and the run goes on; a run in which every result crashes ends with code 1, a version that cannot be imported with code 2, a stop
  with 143.
- `magneton_runs/<run>/`: `<case id>/<protocol>/<arm>.json`, `output.log` when the algorithm printed something, `scores.csv`,
  `summary.json` (`run, state, version, variant, options, options_set, protocols, arms, code_md5, foreign_modules, started,
  finished, seconds, n_cases, n_scored, n_crashes, crashes, case_seconds, results`). Cases without a fault get result files and no
  score.
- The test button: import check, `magneton_runner/tests`, smoke run on one real case, limit 300 s.

Used by other modules, keep the names: `algorithms.resolve, clean_options, defaults, command, ABOUT`; `topo.probe, targets, graph,
simulate, calibration, options, try_fault`; `experiments.start, running, stages, cases_of, case_state, stage_env, registry,
sim_options, check_flag, clean_config`; `sim_wrap.options, log_period`; `files.IMAGE`. `algorithms.js` reacts to the texts
"nothing was saved", "line N:", "another window", "has no file", "several files".

### 4.10 Trash (`trash.py`)

| Address | Answer |
|---|---|
| `GET trash` | `{items:[{id, kind:"experiment"/"algorithm"/"other", name, when:"YYYY-MM-DD hh:mm:ss" or null, bytes}], bytes}`, newest first |
| `POST trash/restore {id}` | `{ok, kind, name}`; refused while the name is in use, and for the kind `other` |
| `POST trash/empty {ids:[..]}` | `{ok, removed, bytes}`: removes exactly these for good; one wrong id and nothing is removed |

`id` is the folder name in `/data/trash`: `<experiment>__<date>_<time>` or `algorithm_<version>_<date>_<time>_<n>`.

## 5. Live trace and sim_wrap.py

`patches/live_trace.patch` adds `struct LiveTrace` and three hooks marked `[LIVE]` to `mw-unified.cc` at build time; the source in
the repository stays as it is. It fits the simulator source of this repository with `--fuzz=0`. With `MWU_LIVE_TRACE=<file>` the simulator appends
JSON lines and flushes at every tick; it draws no random number and schedules no event. `t` = simulated seconds.
```
{"k":"init","v":1,"sim_s":86400,"start_epoch":..,"fidelity":"low","seed":..,"legacy":0,"nes":70,"links":74,"carriers":122,"bins":96,
 "faults":[{"i":0,"id":"P-1","spec":"..","t0":50400,"t1":61200}],
 "ns3":{"version":"3.45","impl":"..","scheduler":"..","nodes":0,"devices":0,"apps":0,"tcp_flows":0},"flows":260,"vpns":61}
{"k":"tick","t":300,"w":0.61,"ev":123,"on":17,"ld":3,"un":1,"off":0,"offered":812.4,"delivered":811.9,"rc":4,"ns":301
        [,"tx":..,"rx":..,"drop":..,"tcp":..,"q":..,"shed":..]}                       the last six at high fidelity
{"k":"al","t":50472,"i":123,"ne":12[,"l":"11-12"][,"c":1],"key":"radio_lof"[,"inst":1]}   alarm raised ("inst": instant event)
{"k":"cl","t":61200,"i":123}                                            that alarm cleared
{"k":"ln","t":50480,"l":"11-12","up":0}   {"k":"re","t":50480,"ne":12,"up":0}   {"k":"pw","t":..,"ne":..,"on":0}
{"k":"fa","t":50400,"i":0,"on":1}                                       fault i becomes active / inactive
{"k":"rf","t":50700,"l":"11-12","d":0,"rsl":-84.1,"mse":-3.2,"prof":0,"br":0,"tp":0}
{"k":"end","t":86400,"w":49.2,"ev":8248}
```
| Field | Meaning |
|---|---|
| `key` | `alarm_key` of `events.csv`; `i` is a running number of the trace |
| `ev`, `on`, `ld`, `un`, `off` | events so far, alarms active, links out of routing, NEs out of the NMS's reach, NEs without power |
| `offered`, `delivered` | mean Mbit/s since the last tick, core plus VPN traffic |
| `rc`, `ns`, `w` | route changes, ns-3 events executed, wall seconds |
| `tx`, `rx`, `drop`, `tcp`, `q`, `shed` | packets sent, received, dropped by a link (bit errors, a dead link that is still in routing, R-9 to R-11; every hop counts, full queues do not); open TCP connections; packets in queues now; packets never sent |
| `rf` | at most 24 radio links of the faults. `rsl, mse, prof, br` are null when the receiving site has no power; pages show "site without power". `d` 0 = a to b, measured at b. `rsl` and `mse` of the weakest carrier (`mse` 0 = loss of frame), `prof` modulation profile, `br` Mbit/s left in this direction, `tp` Mbit/s carried |

A tick comes every 300 simulated seconds at low fidelity; at high fidelity every 10 simulated seconds or 1 s of wall time, whichever
is later; always at t = 0 and at the end. Order within a second: fault, power, links, reach, alarms, tick. A few alarms are dated
back by the simulator, so `t` can be smaller than in the record before.

**`app/sim_wrap.py`** is what `sim.sh` starts. It runs the simulator with the experiment's `sim_flags`, `--legacy=1` for batch2,
and then the runner's arguments, which win. Case runs get `MWU_LIVE_TRACE=<work>/tmp/<case>/live.jsonl`; after the run the PM
files (success only) and the trace (also after a crash) are saved with gzip into the case folder: the list `SAVE`, and with
`emit1s` the per-second files as `1s_<name>.csv.gz` (about 11 MB for each simulated hour on 70 sites). Probes and fault checks run
the release build without trace and without `emit1s`. Signals and exit code pass through. A damaged `experiment.json` stops the
run. `sim_build.json` = `{binary, md5, debug, options, cmd:[program, options, runner arguments], ns_log, ns_log_period:[from,
to]|null, trace, rc, seconds}`.

**The ns-3 log** (class `NsLog`). With `ns3_log.on` the debug build runs with `NS_LOG=<components>`; every component gets
`|prefix_time|prefix_node` unless it has `**` or no `=`, and a component of `log_all_only` gets `|*`.

| Rule | Value |
|---|---|
| kept in any case | the first 2 MB, the simulator's own lines, every `[sim_wrap]` line |
| automatic period | first fault of the case - 60 s to + 300 s. BASE: the first fault on the same network, else of the experiment; no fault: 0 to 300 s |
| only `from_s` / only `to_s` | the end is at least `from_s` + 300 s / the start is at most `to_s` - 300 s |
| size | 64 MB in all; the time before a fault in the period fills at most 16 MB, then lines are left out until the fault starts |
| messages | one `[sim_wrap] simulated time hh:mm:ss: ...` at each switch, and one every 5 real seconds while lines are left out |
| afterwards | above 2 MB: `sim.log.gz`; `sim.log` keeps the own lines and, after a failure, `[sim_wrap] last lines:`. A stopped run keeps the long file |

Levels of this ns-3: error, warn, info, function, logic, debug, all; each includes the ones before it.

**`patches/report_window.patch`** changes the wording of `common.py`, `make_dashboard.py` and `make_summary_doc.py` in the image:
the analysis window instead of "6-h window" and fixed hours. The numbers stay. The repository and `context/` stay as they are;
`--build-arg REPORT_PATCH=0` leaves it out.

**`/opt/mwu/image_info.json`** is written by the Dockerfile after a test run on two sites: `trace, debug_binary, ns3, profile,
binary_md5, log_components` (285 names) and `log_all_only` (19 core components that ignore level names in `NS_LOG` and print only
with `=**` or `=all`).

## 6. Browser modules

`core.js`
```
api.get(path, params, signal) / api.post(path, body)   -> JSON, throws Error(message);   apiUrl(path, params);   exp(name)
state = {meta, name, exp};  loadExp(name) changes state only for the open experiment;  openExp(name) is for the router
bus.on(event, fn) -> off;  bus.emit(event, data)       events: exp, theme, stages, reload, slow (number of requests that wait
                                                       longer than 20 s), gone (name of an experiment that left),
                                                       yield (another window took the live data: true, back: false)
parseHash() -> {parts, q};  link(parts, query);  go(parts, query, replace);  setQuery(query)
stream(name, caseId, {snapshot, trace, log, open, error}) -> {close}      a hidden window gives the connection back after 5 s and
                                                       opens it again when it is visible; the history then comes again.
                                                       At most four windows hold one (Web Locks mwdash.stream0 to stream3)
fmt.{int, num, pct, bytes, dur, clock(t, sec), utc(epoch, sec), utcClock(ms), scen(id), rank(r, universe), topo}
caseParts(id);  caseFaults(case) "R-1 + R-2" or "BASE (no fault)";  caseLabel(case) "real_s001_n70 · R-1 + R-2 (TWO)"
mem.get(key, default) / mem.set(key, value)            localStorage "mwdash.<key>", works without storage
```
A GET is given up after 10 minutes. `app.js` shows the line "does not answer" (`#lost`) when `sysinfo` fails or takes 12 s, and
reads the experiment again when the server is back.

`ui.js`: `h(tag, props, ...children)` builds DOM nodes and sets text as text; data never goes through `innerHTML`. Components:
`add, fill, icon, plural, pill, btn, linkBtn, kpi, kpis, note, spinner, emptyState, kv, meter, progress, panel, fold, seg, tabs,
table, field, toast, guard, modal, drawer, confirmBox, promptBox, closeLayers, tip, hideTip, help, menu, splitter, fileLink,
codeView, jsonTree, viewer`. `table` draws only the visible rows; with `onRow` it is one tab stop with arrow keys, Page up and
down, Home, End, Enter and Space. `toast(msg, kind, ms, {label, run})` returns a function that takes the message away;
`meter(...).set(share)`; a dialog or drawer keeps the Tab key inside unless `keep` is given. `field(Arg, value, onChange)` draws
any catalogue argument with default mark, check and reset.

`map.js`
```
new NetMap(el, {basemap:"vector", view:"geo", legend:true, controls:true, tooltip})
 .setGraph(graph|null)  .setView("geo"|"tree") -> false when the tree is unknown  .setBasemap("none"|"vector"|"osm")
 .fit(ids?)  .resize()  .destroy()  .redraw() after the data behind the style functions changed
 .style({node(n)->NodeStyle|null, link(l)->LinkStyle|null})     null = default look
 .markers([{id, kind:"root"|"fault"|"affected"|"rank"|"core"|"pin"|"selected", node|link, text, tip}])
 .rings([{node, km, kind, text}])   .pulse({node|link, kind:"alarm"|"clear"|"fault"|"rank"})   .tooltip(fn)
 .pick({nodes, links, preferred, hint, onPick(target), onCancel} | null)   .select({node}|{link}|null)   .highlight(target|null)
 .on("select"|"hover"|"view", fn) -> off   .legend([{kind|color, text} | {ramp:[colours], from, to, text}])
 .toBlob({legend:true}) -> PNG                                  pulse takes a color; legend kind "bare" = dotted link without a value
NodeStyle {r, fill, stroke, width, halo, badge, label, alpha, shape:"circle|square|diamond|hex|triangle", state:"off"|"dark"}
LinkStyle {color, width, dash, alpha, glow, flow, label, down, ab, ba}
export sketch(canvas, graph, {faults, roots})        small static drawing for lists and cards
```
Targets are `{kind:"node"|"link", id, node|link}`. `pick`: ids as Set or array, null = none of this kind, both null = everything;
it ends after one choice. Colours are token names ("--truth") or CSS colours. A rank text in brackets draws a dashed ring (a
compared answer). Positions marked `shifted` switch the background off and refuse OpenStreetMap. The online layer starts by a
click and is never remembered. Four canvases (base, net, glow, fx) keep the work per frame small; nothing is drawn at rest. The
legend starts closed on a map narrower than 430 px or lower than 300 px. "Zoom to the fault" stands in the controls whenever root
or fault markers are shown.

`charts.js`: `timeSeries, gantt, bars, heatmap, scatter, spark, ring, segbar`, each `(el, options) -> {update(patch), destroy(),
setCursor(x), toBlob("png"|"svg"|"csv"), chart}`, and `timeBands(times, truth)`. The comment at the top of the file is the
complete option reference. Charts with the same `group` share the time cursor. Every chart has tooltip, keyboard reading, legend,
table view and saving. Call `destroy()` when the page leaves.

`parts/` (shared by the pages):

| File | Contract |
|---|---|
| `netpanel.js` | `netPanel({title, sub, layers, store, actions, height, minHeight, onSelect(sel), extra(sel, el), basemap})` -> `{el, map, setGraph, setTruth(truths, "true"/"planned"/"target"), setRanks, setAlarms(Map id -> {n, weight?, badge?, sev?}, text), setKpi, setState({down, dark, off}), setCustom, setLayer, layer, select, selected, card, redraw, empty(title, text, action), destroy}`. `sev` = worst severity: CRITICAL, MAJOR, MINOR, WARNING, any other value = none, left out = critical; the legend lists those present. Also `LINK_RAMP`, `truthMarkers`, `truthRings`, `rootLinks`, `nodeFacts`, `linkFacts`. It owns the meaning of shapes and colours. Layers: `truth, ranks, alarms, kpi, tree, names`. `true` shows filled diamonds (a run wrote the truth), `planned` hollow ones, `target` only the text of the fault |
| `timeline.js` | `timeline(el, {simS, startEpoch, faults, bands:{baseline, window, onset}, now, marks, markS, onSeek, onFault})` -> `{update, setNow, destroy}`. Faults with `edit` can be dragged (5 minutes, with Shift 1). `update()` during a drag is drawn at its end, and the keyboard focus stays. With `onSeek` a free line of 14 px above holds the time of the cursor. `setup/time.js` relies on its margins and lanes |
| `console.js` | `logConsole({height, sources, title, name})` -> `{el, push(src, lines, caseId, time), clear(src), setSources, setHeight}`. `time` `''` for lines with `old:true`, else the time of arrival in UTC. It keeps 20,000 lines and draws 400 while following |
| `failure.js` | `failureText(row)` one or two sentences on a failed case and what to do; `failureNote(row, ...more)` with the lines of the runner below (Check, Live, Analyse) |
| `markdown.js` | `markdown(text, {sections, link(href, label)})` -> `{el, heads:[{el, id, slug, title, level}]}`; `slug(text)`; `finder(el)` -> `{find(text) -> n, go(step), clear()}`. The text never becomes HTML; styles `.md-doc` in `page-help.css` |

## 7. Look

A radio operations console: ink-blue surfaces, thin graticule lines, DIN lettering for headings and figures, monospace for logs
and ids. Dark is the default, a light theme is selectable. One accent (signal cyan) marks interaction. Meaning has fixed colours
and shapes on every page; `css/tokens.css` holds every colour for both themes, and everything else uses tokens.

| Meaning | Token | Shape |
|---|---|---|
| planned fault, true root cause | `--truth` (amber) | diamond in a double ring; planned: hollow, dashed |
| affected by the fault | `--affected` | ring |
| Magneton's answer | `--algo` (violet) | numbered ring |
| alarm severity | `--crit --major --minor --sev-warning --sev-none` | halo with count, always with a word |
| state | `--ok --warn --crit --info` | pill with icon and word; `--warn` is lemon like `--minor`, amber belongs to `--truth` alone |
| selection, controls | `--accent` | glow, brackets |
| input fields | `--field`, `--field-line` (edge at least 3:1) | |
| red text | `--crit-ink` | |
| headings and figures | `--f-head` | `Console DIN`: the local Bahnschrift with corrected metrics |

Charts follow these rules: 2 px lines, hairline grids, one axis, tooltips, legends, table view; categorical order `--s1..--s8`
(validated on both surfaces), magnitude `--q0..--q6`, diverging `--dn --d0 --dp`.

## 8. Working on it

In PowerShell or a Linux shell in the folder of the repository; the container reads `app/` from the folder, so nothing is built:

```powershell
docker volume create mwdash_dev_data
docker run -d --name mwdash-dev -p 127.0.0.1:8091:8080 -v "${PWD}/app:/opt/mwu/app:ro" -v "${PWD}/tests:/opt/mwu/tests:ro" -v "${PWD}/tools:/opt/mwu/tools:ro" -v mwdash_dev_data:/data cer-ns3:v8
```
With `-v "${PWD}/README.md:/opt/mwu/docs/README.md:ro"` and the same for `DESIGN.md` the page Help shows the files of the folder.

| Do | How |
|---|---|
| see a changed browser file | reload the page |
| load a changed Python file of the server | `docker restart mwdash-dev` (cuts off running stages) |
| change a stage program (`prepare_cases.py`, `sim_wrap.py`, ..) | it counts from the next stage on |
| look at a component alone | `/dev/ui.html`, `/dev/map.html`, `/dev/charts.html` (with "Run checks") on the same port |
| get real experiments | copy the user's volume, read-only at its side: `docker run --rm -u 0 -v cer-ns3_simdata:/a:ro -v mwdash_dev_data:/b cer-ns3:v8 sh -c "cp -a /a/. /b/ && chown -R 1000 /b"` |

The container on port 8090 (`cer-ns3-simulator-1`, volume `cer-ns3_simdata`) is the normal installation. Python
writes no `__pycache__` in the container; on the PC use `python -B`. All files have LF line endings.

## 9. Pages

`app.js` loads `js/pages/<id>.js` for `#/<id>` and `#/exp/<name>/<id>`. A page exports `default {id, title, async mount(el, {name,
params, state, bus}) -> {update(exp)?, unmount?}}`. `update` comes every 3 s while a stage runs. Styles go to `css/page-<id>.css`,
every rule below `.pg-<id>`.

Every page uses the shared parts and the components of `ui.js`, has a useful state for loading, nothing yet, an experiment of
version 1, a failed stage and a silent server, gives numbers their units, and works with the keyboard. At 1280 px nothing scrolls
sideways; below 760 px the columns stack.

| Page | Address | Files |
|---|---|---|
| Overview | `#/overview` | `overview.js`, with the trash |
| 9.1 New run | `#/setup[?from=<experiment>/&topo=<set/name>]` | `setup.js`, `setup/*` |
| 9.2 Check | `#/exp/<name>/check` | `check.js` |
| 9.3 Live | `#/exp/<name>/live?case=` | `live.js`, `live/*` |
| 9.4 Analyse | `#/exp/<name>/analyse?view=all/case&case=&run=&cmp=&proto=&arm=&t=&tab=` | `analyse.js`, `analyse/*` |
| 9.5 Magneton | `#/algorithms?v=&view=&file=&exp=&a=&b=` | `algorithms.js` |
| 9.6 Networks | `#/library?set=&topo=` | `library.js` |
| 9.7 Files | `#/exp/<name>/files?path=` | `files.js` |
| 9.8 Help | `#/help?page=&id=` | `help.js`, `parts/markdown.js` |

### 9.1 `setup` (New run)

Left the form in 11 sections (`setup/frame.js`; the spine shows changed, warning, wrong), right the map or a grid of sketches
(`stage.js`, `sketches.js`) and the day timeline (`time.js`), below the bar (`bar.js`). State and config: `model.js` (`toConfig`,
`fromConfig`, `plan`, `estimate`, `draft`). Faults: `faults.js`, `pick.js` (target picking on the map), `editor.js` (one own
case), `choose.js` (palette, automatic targets), `guide.js` (drawer with mechanism, alarms, documentation; `check.js` imports it).
The sections from 3 on are built from `GET meta` by one generic function (`args.js`, `fields.js`, `lists.js`). A draft stays in
the browser. The time and disk of the bar come from `POST experiments/estimate`, 0.7 s after the last change; without an answer
`model.js` computes them from the 30 newest finished runs. `time.js fitAll()` fits windows and faults into a run, with undo.
`pick.js sized()` copies the sizing rule of `depth_db` for R-1 and R-14.

### 9.2 `check`

Verdict with counts and Run; below it a bar that stays in view and leads to the parts: checks (failed ones first) with map and
timeline of the selected case, Settings, Input files (with the archive), Cases (edit, copy, remove, realism steps of one case, ask
the simulator; changes collect in a draft with its `cases_md5` and are saved together), Simulator commands, Log. While `cases` and
`check` run, the log is open and the checks appear as they are printed. "Build the list again" posts `prepare`. The text "another
window" of a refusal is read here.

### 9.3 `live`

`live/model.js TraceModel.at(second)` is the single source for live view, replay, reconnect and case change. `player.js` is the
time slider, `head.js` the counters, `jobs.js` lanes and cases, `feed.js` events in words and the panel "Latest events",
`expect.js` the alarms the scenario should raise, `plots.js` charts, `engine.js` the ns-3 tab, `nslog.js` the kept ns-3 log from
the shown second on, `lines.js` thins a flood of simulator lines and says how many are left out. Records are taken in slices of 6
ms for each frame. `at(t, grades)` gives `{n, sev}` for each site. `live.js` merges partial snapshots. The switches "Traffic"
(dashes on links in routing) and "Slow at the fault" are remembered as `live.traffic` and `live.slow`.

### 9.4 `analyse`

`store.js` holds the loaded case and the replay; `one.js` and `all.js` are the two views; `story.js` the four cards, `mapview.js`,
`timebar.js`, and one file for each tab (`magneton.js, alarms.js, radio.js` with the link budget, `spread.js, data.js`);
`board.js` the storyboard (four captions, PNG); `rerun.js` the form "Run Magneton again"; `words.js` all shared wording
(protocols, arms, verdicts). `s.input(proto)` holds the rows of `GET obs`; the fault-caused filter does not apply to them.
`words.js judge(m, label, truth, times)` gives the verdict for every fault. The address always names the run.

### 9.5 `algorithms` (Magneton)

Seven steps from Copy to Use, version list with menu, editor (a text area with its own highlighting, search and undo), review,
test, run, compare. `STAGES` in the file explains the method and links into the code by text search.

### 9.6 `library` (Networks)

Gallery with at most four graph requests at once, and one network with facts, tables, source file and probe.

### 9.7 `files`

Builds and downloads dataset, reports and everything; folder browser with a description of each file (`files.js`).

### 9.8 `help` (Help)

Five documents of `GET docs` with contents and search; the guide starts with a glossary (`WORDS`). Links between the documents and
to sections work as on GitHub; a link to a file of the code opens the viewer, and a file that the image lacks is named as such.
The glossary links to section 7 of README.md, so keep that number.

## 10. How to change it

After each change: run the tests named in section 11, look at the page in both themes and at 1280 px, and correct this file.

**A new argument**

| Kind | Steps |
|---|---|
| option of the simulator | It is already on the form ("Further simulator options") when `mw-unified.cc` has an `AddValue` for it and the form does not hide it. Move it: add an entry to a group in `app/catalog/arguments.json` with `key, label, type, default, help, flag: "--name", path: "sim_flags.name", source: "mw-unified.cc Config.name"` and unit, min, max, choices. `sim_wrap.py` passes every `sim_flags` entry |
| column of `cases.csv` | Entry with `path: "args.<column>"`; type and limits in `CASE_ARGS` of `experiments.py`; `EDITABLE` when the case editor may change it; `prepare_cases.py make()` hands the value to `make_cases.py`; `settings()` of `preflight.py` in `column` |
| choice of the runner | Entry with `path: "<key>"`; allowed values in `CHOICES` and the key in `clean_config()` of `experiments.py`; use it in `prepare_cases.py` or `stage_env()` |
| option of Magneton | Add it to the signature of class `Magneton`; it appears by itself. Words and limits: `OPTION_TEXT` in `algorithms.py`, and an entry in the group `magneton` of `arguments.json` |
| option that stays hidden | Add it to `fixed` in `arguments.json` with the reason |

Then `python -B tools/check_catalog.py` must report 0 differences. In the folder it cannot read the options of Magneton, which lie in
`context/magneton/`; `docker exec mwdash-dev python /opt/mwu/tools/check_catalog.py` checks them too. The setup page and the settings table of the check need no code.

**A new scenario of a newer simulator source.** It appears by itself from `Registry()`, with the code id as label. Then:
1. `arguments.json`, block `scenarios`: title, group, mechanism, `target_rule` ("The runner picks ... By hand: ..."), `root_rule`,
   signature, `signature_note`, `ends`, and label, unit, range and help for each parameter.
2. `LABELS` (and `NEW_IDS` when batch2 lacks it) in `config.py`, for the R-x label.
3. Automatic placement: `make_cases.py` must know it. Realism step: `NEW_STEP` there is read by itself.
4. `topo.py`: `_exclusions()` when the simulator refuses some targets, `HINT` for a remark, `write_as` when the order of the two
   sites matters. `DRAWN` in `prepare_cases.py` when its drawn values depend on the place in the fault string.
5. `docs/SCENARIOS.md` with a heading `### R-x (...)`; the drawer finds it.
6. Tests: `test_catalog.py` (with `MWU_SLOW=1` it simulates every scenario and compares the alarms), `test_topo.py`.

**A new API address.** In the module it belongs to (a new module also goes into `MODULES` of `server.py`):
```python
@route("GET", "exp/{name}/hello")            # {name} one path segment, {path...} the rest
def hello(rq: Req) -> dict:
    d = need(rq.p["name"])                   # the experiment's folder; Bad when there is none
    return {"hi": rq.q.get("who") or "you"}  # dict or list -> JSON; File, Tar, TarFiles, Bytes, Stream for the rest
```
`rq.need("a", "b")` demands query values, `rq.body` is the JSON object of a POST, `raise Bad("sentence")` gives a 400.
`TarFiles(name, members=[(Path, arcname)], texts=[(arcname, str)])` streams chosen files as `.tar.gz` in the folder `<name>/`.
Check paths with `config.inside` and command-line values with `config.TOKEN`. A long job is a stage: `experiments.start(d, stage,
cmd)`, with the name added to `STAGES`. `analysis.py` has its own `@route(pattern)` for GET, which turns a half-written file into
a sentence. Add a test that calls the address over HTTP, and the fields to section 4.

**A new page.**
1. `app/static/js/pages/<id>.js` with the export of section 9, `css/page-<id>.css` below `.pg-<id>`, and its `<link>` in
   `index.html`.
2. `app.js`: an entry in `RAIL` (id, label, icon of `ui.js`) or in `TABS` plus a line in `stageDot()`.
3. Add it to the table of section 9. Scripts must be files: the CSP refuses inline scripts.

**A new check before the run.** In `preflight.py` add `r.add("time.mine", "What is true when it passes",
"pass"|"warn"|"fail"|"info", detail, evidence, fix)` to the fitting `check_*` function, or write a new `check_x(r, e)` with
`r.section("Title")` and list it in `check()`. `e.rows` are the cases, `e.todo` the open ones, `e.cfg` the config, `e.net(row)`
the probe, `e.truth(row)` the planned truth. Keep the id prefixes of 4.5. `fail` blocks, so use it when the run cannot give a
right result. A remedy button: `check.js`, the function that maps id prefixes to links.

**Another map layer.** In `parts/netpanel.js`: name and help in `LAYERS`, its default in `on`, the look in `style.node` or
`style.link` (or markers in `redraw()`), a legend entry in `redraw()`, and a setter such as `setKpi`. A page switches it on with
`layers: [...]`. A new measure of links needs only `METRICS` in `analysis.py` and one entry in the list of
`pages/analyse/mapview.js`.

**A new chart.** Use one of the eight forms of `charts.js` with data from an address; the options are in its header comment. A new
form is a class with the methods of the others plus an export line at the end of the file, an example and a check in
`static/dev/charts_page.js`.

**Another simulator version.**
1. Put the new source into `context/code/unified_sim/cc/mw-unified.cc`, with the runner that belongs to it, and its md5 into
   `source_md5` of `context/code/BUILD_INFO.json` (the check before the run compares them). Keep LF line endings.
2. `docker compose build`. The patches are applied with `--fuzz=0` (`REPORT_PATCH=0` for the reports). When it stops: `--build-arg
   LIVE_TRACE=0` builds without the trace, or adapt the patch: apply it by hand to a copy of the new source, correct the three
   `[LIVE]` hooks (one in `Engine::Step` before the next second is scheduled, two in the run function: `LiveOpen` before the first
   second and `End` after `WriteManifest`) or the engine members that `LiveTrace` reads, and write it again with `diff -u`, paths
   `a/scratch/mw-unified.cc` and `b/scratch/mw-unified.cc`. Bump `"v"` in `init` when the meaning of a record changes.
3. `python -B tools/check_catalog.py` and `catalog_differences` of `GET meta` name every option, parameter, scenario and step
   without text.
4. Prove that the trace changes nothing. In the container (`docker exec -it mwdash-dev sh`), with `manifest.json` left out because
   it holds wall times:
   ```sh
   cd /tmp; export LD_LIBRARY_PATH=/opt/mwu/ns3/build/lib
   A="--topo=/opt/mwu/code/unified_sim/topology/sets/generator_real/real_s001_n70.json --simHours=3 --faults=P-2:20@3600:7200"
   /opt/mwu/bin/mw-unified $A --outDir=a; MWU_LIVE_TRACE=/tmp/t /opt/mwu/bin/mw-unified $A --outDir=b
   diff -r -x manifest.json a b && echo identical
   ```
5. `STAGES`, log names and `status.json` fields of the new runner: `CASE_STAGES` in `experiments.py`, `LOGS` in `live.py`.

**Another file kept for each case.** `SAVE` in `sim_wrap.py` (from the bundle), `FILES` in `build_dataset.py` (into the dataset),
and the description in `files.js`.

**Another algorithm than Magneton.** The arms are `ARMS` in `experiments.py` and `magneton_rerun.py`; the runner's `run_case.py`
starts them and `score.py` scores every result file in the form of `magneton_runner/schema.py`. A method that returns this form
can live inside a version.

**The map background.** `tools/make_geo.py` (command in its docstring, about 2 minutes, needs the internet) rewrites `static/geo/`.

## 11. How to test

The tests use the output of real runs, in the container of section 8. They start servers and data folders of their own; `/data` is only
read.

```powershell
docker exec mwdash-dev python -m unittest discover -s /opt/mwu/tests -p "test_files.py"
```
`-p "test_*.py"`, or no `-p`, runs all of them: 207 tests in about 5 minutes. Times below: one file after
the other on a PC with 14 processors. Two tests skip themselves: the comparison of every scenario's alarms needs
`MWU_SLOW=1`, and one PM test looks for a missing PM interval, which the data did not have.

| File | Tests | Time | Covers | Needs |
|---|---|---|---|---|
| `test_http.py` | 18 | 11 s | who may ask what, damaged requests, archives, trash | nothing |
| `test_files.py` | 20 | 9 s | viewer, paths, archives, export | experiment `e2e` |
| `test_live.py` | 32 | 24 s | `sim_wrap.py`, ns-3 log, trace, stream | `e2e`; an image with trace and debug build, else those tests are skipped |
| `test_catalog.py` | 22 | 45 s | `arguments.json` against sources and simulator, documents | the tool test needs `tools/` mounted; `MWU_SLOW=1` adds 3-hour runs of every scenario |
| `test_topo.py` | 27 | 57 s | graphs, probes, targets, try-fault | `e2e` |
| `test_algorithms.py` | 21 | 63 s | versions, runs, crashes, stop | an experiment with finished, scored cases |
| `test_preflight.py` | 17 | 90 s | commands, inputs, archive, estimate, strength rule, checks, also with the ns-3 log on | finished cases |
| `test_analysis.py` | 26 | 88 s | every number against pandas and networkx | finished experiments with their analysis window inside the run; `MWU_TEST_EXP=e2e,..`, `MWU_TEST_CASES=12` |
| `test_experiments.py` | 24 | 167 s | settings, stages, stop, resume, replaced results, dataset | up to 3 simulations at once, so at least 3 processors |

**The experiment `e2e`.** `python tests/make_e2e.py --url http://127.0.0.1:8091` makes it through the dashboard in about 10 minutes: ten
cases on `generator_real/real_s001_n70` and `generator_orig_rf/resilient__s002_n190` (BASE, R-1, R-17, R-29, N-1), the Magneton run
`tau04`, the dataset and the reports. Tests that need it skip themselves without it. The test of experiments of version 1 skips itself
where no such experiment exists.

| Other check | Command |
|---|---|
| catalogue against the sources | `python -B tools/check_catalog.py [--all]` on the PC, or `docker exec mwdash-dev python /opt/mwu/tools/check_catalog.py` |
| server state | <http://127.0.0.1:8091/api/health> |
| charts | <http://127.0.0.1:8091/dev/charts.html>, button "Run checks": 158 of 158 pass |

**Browser.** Python playwright on the PC drives the installed Edge without a window:
```python
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    page = p.chromium.launch(channel="msedge", headless=True).new_page(viewport={"width": 1500, "height": 950})
    page.on("console", lambda m: print(m.type, m.text) if m.type == "error" else None)
    page.goto("http://127.0.0.1:8091/#/setup"); page.wait_for_timeout(5000); page.screenshot(path="setup.png")
    print(page.evaluate("document.documentElement.scrollWidth"))      # at most the window width
```
Look at each changed page at 1500x950, 1280x800 and 760x900, dark and light (`localStorage['mwdash.theme'] = 'light'`), with
`e2e`, with a running experiment and with a failed one; the console must stay empty.

**A change of `Dockerfile`, patch or simulator** needs `docker compose build` and then `test_live.py`, `test_catalog.py` and
`test_preflight.py` in a container of the new image.

## 12. Known limits

- The planned area of an R-14 cell is what it reaches in 12 minutes; the run reaches more.
- `GET exp/{name}` lists every case, and a summary of 1,000 cases takes about 1 s; `pending` cases are counted in the background.
- A browser opens at most six connections to one server, so four windows have live data at a time (`navigator.locks`); a fifth
  takes the place of the one that was used longest ago, which says so.
- Downloads have no Range support; a broken one starts again.
- The case list is replaced by several renames; a power loss between them can leave an unfinished change. The old results are then
  in `replaced/`.
- `replaced/`, `<version>/old/` and the trash grow until the user removes them.
- `progress.eta_s` comes from `launch.py`, which writes every 30 s after the first finished case.
- With several seeds the reports keep one BASE for each set, network and fidelity (`unified_sim/report/collect.py`).
- No file of the simulator holds the Mbit/s of a VPN (`mbps` of `GET vpns` is null).
- `cal.format` sees 15 minutes without a fault: a format error that only a faulty or longer case causes is not found.
- The constants of the preparation estimate (`RUN_15`, `CHAINS` in `preflight.py`) come from three small runs.
- `markdown.js` and `help.js` have no automatic test; there is no JavaScript test runner.
- `LABELS`, the sizing rule in `setup/pick.js` and the stage names in `experiments.py` and `live.py` are copies of runner
  knowledge; check them with a new runner.
- A Magneton version runs as user 1000 with write access to `/data`. Its own processes protect the server from crashes; code that
  deletes files on purpose can do so.
