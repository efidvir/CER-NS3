# Microwave network simulator with Magneton, in Docker

One container with a network simulator (`mw-unified` on ns-3.45), 434 synthetic networks, the calibrations, a writer for the
Ceragon Insight export format, the translator, the fault localisation algorithm Magneton and a web dashboard. You choose a network,
place a fault on its map, watch ns-3 play it through, and see what Magneton answers next to the true root cause.

**It runs by itself on the machine that hosts the container.** It needs no other server, and after the build no internet. Address,
port, folders, processors, memory and the base image are settings in one file, so it moves to another machine without a change of
the code ([section 9](#9-another-machine)).

```
git clone https://github.com/efidvir/CER-NS3
cd CER-NS3
docker compose up -d --build        # the first build takes about half an hour
```

Then open <http://127.0.0.1:8090>.

**About the data.** The networks are synthetic. The statistics behind the model come from real microwave networks and are
anonymised: they appear as Network A to E, as rates, shares and quantiles, without names, addresses, positions or dates
([section 11](#11-access-data-and-licences)).

This page is for the user. [DESIGN.md](DESIGN.md) explains how the dashboard works inside, how to change it and how to test it.
Both are also on the page **Help** of the dashboard, with a glossary.

**Contents:** [1 Start](#1-start-stop-update) · [2 Pages](#2-the-dashboard-page-by-page) · [3 One experiment from A to
Z](#3-one-experiment-from-a-to-z) · [4 Results and export](#4-results-and-export) · [5 Own networks](#5-your-own-networks) · [6
Magneton versions](#6-magneton-versions) · [7 ns-3: high fidelity and log](#7-ns-3-high-fidelity-log-and-debug-build) · [8 Build
the image](#8-build-the-image) · [9 Another machine](#9-another-machine) · [10 Verified and
untested](#10-verified-and-untested) · [11 Access, data and licences](#11-access-data-and-licences) · [12
Problems](#12-when-something-goes-wrong)

## 1. Start, stop, update

All commands run in the folder of this repository, in PowerShell or in a Linux shell.

| Do | Command |
|---|---|
| start | `docker compose up -d` |
| open | <http://127.0.0.1:8090> |
| stop, keep everything | `docker compose stop` |
| remove the container, keep the experiments | `docker compose down` |
| **delete all experiments too** | `docker compose down -v` |
| take a newly built image into use | `docker compose up -d` |
| messages of the server | `docker compose logs -f` |
| build or repair the image | `docker compose build`, see section 8 |
| another port, address or folder | copy `.env.example` to `.env`, change it there, `docker compose up -d` |

<http://localhost:8090> works too. Each new connection then takes about 0.2 s longer, because the browser tries IPv6 first and
the port is published on 127.0.0.1 only.

The container starts again by itself with Docker (`restart: unless-stopped`). A restart cuts off running work: the page shows it
as `interrupted`, and **Run** continues with the unfinished cases.

## 2. The dashboard, page by page

On the left: Overview, New run, Networks, Magneton, Help, the experiment opened last, and the switch between dark and light. An
open experiment has four tabs in the order of the work: Check, Live, Analyse, Files. A dot on each tab shows its state. At the top
right: processor, memory, disk and the simulator build. Times of day are UTC. Four windows have live data at a time; a click into
another one brings it back there.

| Page | What it is for |
|---|---|
| **Overview** | All experiments with state, networks, faults, cases and scores, a map with every network, and the trash. The menu of a row copies its settings into a new run, exports everything, or moves it to the trash. |
| **New run** | All settings of an experiment in 11 sections. It opens with an example that is ready to run. The map, the day ruler and the bar at the bottom (cases, time for the case list and for the run, problems) follow every change. Search and "Only changed" find a setting; "Copy from a run" takes over an earlier experiment and names what it cannot take over. |
| **Check** | What will happen and whether it is valid: ready, warnings or blocked. The bar below leads to the checks with their remedies and the map, every setting with value, default and source, every input file, the case list to edit, the simulator command of each case, and the log. The map shows the planned root cause and the affected sites, as the simulator worked them out in 15 simulated minutes. |
| **Live** | The run while it happens: simulated clock and speed, alarms, links out of routing, sites out of reach or without power, traffic and ns-3 events; the map with each new alarm; the parallel cases and their stages. Tabs: Log (all programs), Events in words, Charts, and ns-3 (nodes, devices, scheduler, level and modulation of the faulted links, the simulator's own output). "Traffic" moves dashes on the links. "Slow at the fault" passes the time around a fault at one minute per second. A finished case can be played again. Keys: space plays, comma and full stop jump to the previous and next change, F goes to the fault, L to the live second. |
| **Analyse** | *One case:* the fault, what it caused, Magneton's answer and whether it was right; the map with true root (diamond), affected sites (ring), alarms (halo in the colour of the worst severity) and the ranking (numbered rings); the tabs Magneton, Alarms, Radio, Spread and Data. *All cases:* top 1, 3 and 10 with the 95 % interval, ranks by network and scenario, two Magneton runs compared, times per stage, format check. Details in section 4. |
| **Files** | Every file of the experiment to show and download, with a description; buttons for the dataset, the reports and everything. |
| **Networks** | The 434 networks as sketches with filters; one network large with its facts, sites, links and source file. "Read the values from the simulator" fills in what the topology file leaves open. "Use in a new run" starts with it. |
| **Magneton** | Versions of the algorithm: copy, change, review, test, run, compare, use (section 6). |
| **Help** | Glossary, this guide, every scenario, every realism step, the algorithm, and the inside of the dashboard, each with a search. |

**Names**

| Word | Meaning |
|---|---|
| R-1 to R-29, N-1 to N-6 | the scenarios on the pages. Fault strings and files use the code ids P-1 to P-29; "?" beside a fault opens its description |
| BASE (no fault) | the same network and seed without the fault. An alarm is *fault-caused* when BASE does not have it |
| Input: Window | Magneton reads every alarm of the analysis window, as an operator would |
| Input: Onset | only the 15 minutes after the known start of the fault, which nobody has in the field. It is usually easier, and worse for faults that act later than 15 minutes or whose alarms reach the management system later |
| Symptom model: Standard, With Insight types | the project's alarm types, or with the additional ones of Insight |
| not ranked | Magneton does not name the true root cause |

## 3. One experiment from A to Z

1. **New run.** Choose a network. Under Faults either tick scenarios in "Automatic targets" (the runner picks the place) or use
   "Place on the map": choose a fault, click one of the glowing targets, set strength and times, press "Check this fault". The
   simulator answers within seconds and the map shows the true root and the affected sites. Several faults can form one case.
   "BASE (no fault)" with the switch "run it alone" simulates the network without any fault. Drag the faults and the analysis
   window on the day ruler, or press "Fit into the run" after a change of the length.
2. **Create and check.** The case list is built: a BASE for each network and seed, and the fault cases. Then the check runs. Read
   the verdict; edit, copy or remove cases in the tab Cases, down to the realism steps of one case. After a stop or a failure,
   "Build the list again" goes on with the networks that are finished.
3. **Run.** Set the parallel cases and press Run. Each case goes through simulator, Insight writer, format check, translator,
   archive, Magneton and score. The page Live opens.
4. **Analyse.** The button on Live and Check opens the results. "Run Magneton again" tries another version or other options on
   the same data; the new answer appears on the map beside the old one.
5. **Files.** Build the dataset and the reports, or download everything.

**When you edit a case that has a result,** the result no longer belongs to it. The old folder moves to `replaced/` in the
experiment together with its Magneton answers, its rows leave the score tables, and the case waits for the next Run. Nothing is
deleted. A list that was changed in another window is refused, so no edit gets lost.

**Times** on a PC with 14 processors, low fidelity, 24 simulated hours: about 1 to 3 minutes for a case
on 70 sites, 5 to 6 minutes on 189 sites. A 15-minute probe takes about 1 s on 70 sites and 16 s on 987. New run and Check
estimate from the finished cases of this machine; without similar ones they use the runner's own model.

**Time limit.** The value is in seconds: 7200 is two hours. A case ends after this time or after a multiple of its estimated
time, whichever is longer. The check warns when a case needs more than 70 % of it.

**Calibration Network C.** On networks where it draws IP-10 radios, their names are missing in the profile of the real exports. The
format check then fails and would stop every case before Magneton. Set "Insight format check" to "Write to the log only"; the
check before the run says where this applies.

**The same without the browser** (PowerShell; every button uses such an address, see [DESIGN.md section 4](DESIGN.md#4-http-api)):

```powershell
$b = 'http://127.0.0.1:8090/api'
$c = @{ name = 'cli1'; topos = @('generator_real/real_s001_n70'); scenarios = @('P-1') } | ConvertTo-Json
Invoke-RestMethod "$b/experiments/estimate" -Method Post -ContentType application/json -Body $c     # cost; writes nothing
Invoke-RestMethod "$b/experiments" -Method Post -ContentType application/json -Body $c
Invoke-RestMethod "$b/exp/cli1/check" | select verdict, counts      # after the stages cases and check
Invoke-RestMethod "$b/exp/cli1/run" -Method Post -ContentType application/json -Body '{"jobs": 2}'
(Invoke-RestMethod "$b/exp/cli1").stages                            # state of every stage
```

In a Linux shell the same calls are `curl -s http://127.0.0.1:8090/api/exp/cli1` and, with a body, `curl -s -H "Content-Type:
application/json" -d '{"name": "cli1", "topos": ["generator_real/real_s001_n70"], "scenarios": ["P-1"]}'
http://127.0.0.1:8090/api/experiments`. Where this page says `curl.exe`, write `curl`.

## 4. Results and export

**What the page Analyse adds to the files**

| Part | What it shows |
|---|---|
| the answer | The pages open with the newest automatic Magneton run (`auto_*`) that covers all finished cases, else with the answer of the simulation stage ("built-in, during the run"). They name it, and "Answer of" chooses any other run. An answer given before a case was simulated again is left out and named |
| Magneton's input | "Magneton's input" at the time bar: exactly the alarms that Magneton read, at the time when the management system got them |
| VPN paths | in the card of a site: the VPN paths through it, and which were lost, moved or new since the fault; all or one can be drawn on the map |
| link measures | unavailable and errored seconds, MSE, utilisation, fall of the level, lost traffic |
| link budget | in the tab Radio: designed level, receiver threshold, margin, depth of the fade, and the measured levels |
| Storyboard | fault, first alarms, widest effect and answer as four captions on the map; it plays and saves one PNG |

Experiments live in the Docker volume `cer-ns3_simdata`, inside the container at `/data/experiments/<name>`. Each is a
normal work folder of the runner, so the programs in `unified_sim/runner/` also work on it.

| In the folder | Content |
|---|---|
| `experiment.json`, `cases.csv`, `preflight.json`, `preview/` | settings, case list, check, planned root causes |
| `cases/<set>/<network>/<low or high>/<case>/` | `truth.json` (true root cause), `events.csv.gz` (alarms), `pm_radio.csv.gz`, `pm_eth.csv.gz`, `vpns.csv.gz`, `vpn_paths.csv.gz`, `insight.tgz` (the simulated Insight export), `algorithm_input.json.gz` and `onset/` (what Magneton reads), `results/`, `results_onset/`, `score.json`, `live.jsonl.gz`, logs, `provenance.json` and `sim_build.json` (what ran, with the complete command) |
| `1s_*.csv.gz` beside them | level, MSE, ACM, throughput and reachability of every second, with the setting "Per-second files". About 11 MB for each simulated hour on 70 sites |
| `scores.csv`, `scores_summary.json` | place of the true root cause for each case; shares of top 1, 3 and 10 |
| `magneton_runs/<run>/` | later Magneton runs with their own copy of the code |
| `replaced/` | results of edited and removed cases |
| `dataset/`, `exports/`, `reports/` | made by the buttons |

| Export | Button | From the command line |
|---|---|---|
| everything in one file | Files, "Download everything", or the row menu of the Overview | `curl.exe -o cli1.tar.gz "http://127.0.0.1:8090/api/export?root=exp:cli1"` |
| dataset of all finished cases: tables, inputs, labels, PM, live traces, Insight files, Magneton results. The per-second files stay in the experiment, `LEFT_OUT.txt` names them | Files, "Build the dataset", then download | `curl.exe -o ds.tar.gz "http://127.0.0.1:8090/api/raw?root=exp:cli1&path=exports/cli1_dataset.tar.gz&dl=1"` |
| reports: page, maps, Word documents, with the scores of the simulation stage | Files, "Build the reports" | `curl.exe -o rep.tar.gz "http://127.0.0.1:8090/api/export?root=exp:cli1&path=reports"` |
| all input files of the run | Check, Input files, "Download all input files" | `curl.exe -o in.tar.gz http://127.0.0.1:8090/api/exp/cli1/inputs` |
| any folder or file | beside each line | the first address with another `path` |

From the command line the dataset and the reports are built with `Invoke-RestMethod "$b/exp/cli1/dataset" -Method Post
-ContentType application/json -Body '{}'` and `.../report`.

**Input files with commands.** The archive holds the simulator with its libraries, networks, calibration, alarm catalogue, the
programs of the case, `MD5SUMS.txt` and `commands.sh`. On an x86-64 Linux such as Ubuntu 24.04: `tar xzf in.tar.gz; cd
cli1_inputs; md5sum -c MD5SUMS.txt; sh commands.sh`. The simulator's files of every case come into `out/`.

**All experiments and Magneton versions as a backup:**

```powershell
docker run --rm -u 0 -v cer-ns3_simdata:/data:ro -v "${PWD}:/out" cer-ns3:v8 tar czf /out/simdata.tar.gz -C /data experiments algorithms
```
The volume is called `<MWU_NAME>_simdata`, the image as `MWU_IMAGE` says.

**Trash.** Experiments and Magneton versions that you remove go to the trash and can be put back. The line "Trash" on the Overview
opens it: restore, delete one for good, or empty it. It takes disk space until you empty it. A name that is in use again blocks
the way back: move that experiment to the trash first.

**Results of the v8 corpus.** The release [results-v8](https://github.com/efidvir/CER-NS3/releases/tag/results-v8) holds the
10,865 cases of the three network sets of this repository, run with this code: the runner's scenarios on every network that has a
place for them, 24 hours, background on, with the seeds and fault places of the v8 corpus. Each set comes as one experiment that you load into the volume; it then stands
on the Overview like your own, with scores, maps, alarms, measurements, a second Magneton run, dataset and reports.

| Pack | Cases | Full | Lite |
|---|---|---|---|
| `v8_generator_real` | 1,320 (253 of them high fidelity) | 3.3 GB, 2 parts | 0.25 GB |
| `v8_generator_orig_rf` | 4,955 | 6.4 GB, 4 parts | 0.56 GB |
| `v8_generator_orig` | 4,590 | 6.3 GB, 4 parts | 0.62 GB |

The full packs hold Magneton's input of every case, and the Insight exports of a sample. *Lite* leaves out both. Scores, rank tables, faults, alarms, measurements and maps work;
Magneton's answer on the map of one case and a new Magneton run need the full pack. Unpacked, a full pack takes
little more space than its files. Load a pack with the container running, in the folder with its files (`SHA256SUMS` checks them first):

```powershell
docker run --rm -u 0 -v cer-ns3_simdata:/data -v "${PWD}:/in:ro" cer-ns3:v8 sh -c "cd /in && sha256sum -c --ignore-missing SHA256SUMS && cat cer-ns3-results-v8_generator_real-lite.tgz* | tar xzf - -C /data && chown -R 1000 /data/experiments"
```
Use the name of the pack you downloaded; `...tgz*` joins the parts of a full pack. Loading `v8_generator_real`
took a minute and a half on a PC. Remove a loaded set like any experiment (trash).

## 5. Your own networks

The image holds the sets `generator_orig` and `generator_orig_rf` (197 networks each) and `generator_real` (40 networks).
Your own networks stay outside the image and outside git:

1. Put a set folder into `topologies/` (another place: `MWU_TOPOLOGIES` in `.env`), for example `topologies/my_set/`. It holds an
   `index.csv` (UTF-8) and one JSON file for each network. The column `file` of `index.csv` is required; `n_sites` and `n_links`
   fill the lists and the time estimate.
2. Load the page again. The set appears in New run and Networks; the server looks at the folder every few seconds.

**The JSON file of a network** (look at one in `context/code/unified_sim/topology/sets/generator_real/`):

| Part | Content |
|---|---|
| `meta` | `name`, `set`, `seed`; `core_ids`, the sites where management and traffic enter (`[]`: the simulator chooses) |
| `devices[]` | `id` (whole number), `name`, `lat`, `lon`, `role`; optional `father_id` (management tree), `mgmt_group`, `power_group`, `has_generator`, `device_type` |
| `links[]` | `from`, `to`, `type` (`radio`, `wired`, `leased`), `distance_km`, `freq_mhz`; optional `bandwidth_mhz`, `n_carriers`, `xpic`, `protection`, `designed_rsl_dbm`, `rx_threshold_dbm`, `tx_power_dbm` |

The simulator draws what is missing or `null` from the calibration. The calibration is Network A unless you choose another one on
the form.

The folder is mounted read-only. Networks whose file says that the positions are shifted are drawn on a kilometre grid, and the
OpenStreetMap layer is disabled for them. `topologies/` is in `.gitignore` and `.dockerignore`.

## 6. Magneton versions

A **version** is a folder with a copy of the code that Magneton runs. `builtin` is the code of the image and is read-only. The
page Magneton shows the work as seven steps:

| Step | What happens |
|---|---|
| Copy | "Make a copy" gives the copy a name; it starts equal to its source. |
| Change | Editor with line numbers, search and save. A `.py` or `.json` file with an error stays unsaved, with the line marked. Upload takes `.py`, `.json`, `.md`, `.zip` and `.tar.gz`; a downloaded version can be uploaded again. The text that a save, an upload or "Put back" replaces stays in `<version>/old/<time>/`. |
| Review | Line changes against the version it came from, or against any other. "Put back" restores one file. |
| Test | Import check, the 13 unit tests of `magneton_runner/tests`, and a smoke run on a real finished case. It takes about 10 s, with a limit of 300 s. |
| Run | The version on the finished cases of an experiment, with options such as tau. A crash or an endless loop counts as a miss of that case, and the run goes on. |
| Compare | Place of the true root cause in two runs, case by case, with the difference in options and code. |
| Use | New experiments take this version. "Go back to the built-in version" returns. |

The simulation stage always runs the built-in Magneton with the runner's options (conflict gate threshold, tau 0.5). When an
experiment names another version or other options, a second run named `auto_<version>` follows by itself, and its answer is the
one that the pages show.

**On disk** (`/data/algorithms/`):

| File | Content |
|---|---|
| `active.json` | the version in use |
| `<version>/code/` | `magneton_runner/`, `alg_sfl_based/`, `vendor/`, `real_data_adapters/`, and `magneton_insight.py` with `symptom_model_extra.json` in `unified_sim/translate/` |
| `<version>/base/`, `<version>/old/` | the same files as they were at the copy; replaced texts |
| `<version>/meta.json`, `tests.json`, `tests.log` | source, notes, last test |

**With or without the algorithm.** The method of Magneton lies in a folder of its own, `context/magneton/`, and the build lays it over
`context/code/`. An image that is built with an empty folder holds no Magneton: it simulates, exports, analyses and
builds data sets as usual, the check before a run says so, and every answer counts as a miss. To add the algorithm, put its files
into `context/magneton/` with the same paths as below (`alg_sfl_based/`, `magneton_runner/`, `unified_sim/translate/`, `vendor/`),
then `docker compose build` and `docker compose up -d`.

Each run copies the code into `magneton_runs/<run>/code`, so its result stays reproducible after later edits. Download a version
in its menu or with `curl.exe -o my.tar.gz "http://127.0.0.1:8090/api/export?root=algo:my&path=code"`.

The method "As vendored" is the original port. On today's inputs it stops with an error (`sfl_based.py` line 219), and every such
result counts as a miss.

## 7. ns-3: high fidelity, log and debug build

| Setting | Effect |
|---|---|
| **Low fidelity** (default) | Traffic is computed as fluid flows. ns-3 runs the clock: one event for each simulated second. |
| **High fidelity** | Packets go through ns-3 nodes, devices, queues and TCP connections. Alarms, radio series and root causes equal low fidelity; only the Ethernet counters differ. It takes about 60 times longer on 70 sites. Start with one simulated hour. |
| **Packet rate divider** (`rate_scale`, 1000) | Packet rates and port speeds are divided by it. 100 sends ten times the packets of 1000 and takes about ten times longer. |
| **ns-3 log** | Starts the debug build of the simulator and keeps ns-3's own messages. Results are identical to the release build. The run takes about a third longer at low fidelity and about three times longer at high fidelity. |

**Which part of the log is kept**

- The first 2 MB, then the lines of the log period: from 60 s before the first fault of the case until 300 s after its start. "Log
  from" and "Log until" choose another period. BASE uses the fault times of the experiment.
- Up to 64 MB for each case. The time before the fault fills at most 16 MB, so the log always reaches the fault.
- Lines with `[sim_wrap]` say what is kept and left out, with the simulated time. The simulator's own lines are always there.
- After the run a log above 2 MB becomes `sim.log.gz` (64 MB shrink to about 6 MB); `sim.log` keeps the simulator's own lines.
- Every ns-3 line starts with simulated time and node. On Live, tab ns-3, "ns-3 lines at the shown second" opens the log there.

The ns-3 log is meant for high fidelity; `TcpSocketBase=level_info` is a good start. The levels are error, warn, info, function,
logic, debug, all; each includes the ones before it. At low fidelity ns-3 carries no packets, so the packet components stay
silent. 19 core components (scheduler, simulator, events) know only everything or nothing: choose `DefaultSimulatorImpl=**`. The
form offers them that way.

What happens inside the engine at either fidelity is on the page Live. It comes from the **live trace**, which only reads the
simulator's state: the result files are byte-identical with and without it, and a run takes about 2 to 3 % longer.

## 8. Build the image

```
docker compose build
```

It needs the internet once: for the Ubuntu image (Docker Hub), the Ubuntu packages (apt) and the Python packages
(`requirements.txt`). Everything else is in the repository: the ns-3.45 source (`third_party/ns-3.45-source.tar.bz2`, the
Dockerfile checks its SHA-256), the simulator and the programs (`context/code/`), the patches and the dashboard (`app/`).

| Behind a company network | Do |
|---|---|
| Docker Hub is not reachable | `BASE_IMAGE=<registry>/ubuntu:24.04` in `.env`: an Ubuntu 24.04 image of another registry, or one that `docker load` brought |
| a proxy inspects TLS and pip fails | put the company root certificate (`*.crt`, PEM) into `certs/`; git leaves it out. The finished image holds it, so do not pass that image on |

| Build argument | Default | Meaning |
|---|---|---|
| `BASE_IMAGE` | `ubuntu:24.04` | an Ubuntu 24.04 image; also a line in `.env` |
| `JOBS` | empty | parallel compile jobs; empty uses all processors. `MWU_BUILD_JOBS` in `.env`. Changing it compiles ns-3 again |
| `LIVE_TRACE` | `1` | 1: the simulator gets `patches/live_trace.patch` and writes the live trace. 0: the source exactly as it is; Live then shows the simulated hours only |
| `DEBUG_BUILD` | `1` | 1: a second ns-3 build for the ns-3 log. 0: without it, about half the build time |
| `REPORT_PATCH` | `1` | 1: the reports name the analysis window of the experiment instead of a fixed "6-h window" (`patches/report_window.patch`, wording only) |
| `MODULES` | `core,network,internet,point-to-point,applications,traffic-control` | ns-3 modules that are built |

Example: `docker compose build --build-arg DEBUG_BUILD=0`.

| Build | Time |
|---|---|
| first one, or after a change of the base image, the ns-3 source, `JOBS` or `MODULES` | about 12 to 30 minutes |
| after a change of the simulator source or the patches | a few minutes; ns-3 comes from its cached layers |
| after a change of `app/`, `README.md`, `DESIGN.md` or `requirements.txt` | seconds to a minute or two |

`docker compose up -d` then replaces the container and keeps the volume.

**Another simulator source:** put it into `context/code/unified_sim/cc/mw-unified.cc` and its md5 into
`context/code/BUILD_INFO.json`, then build. The scenario list, the simulator options, the realism steps and the default skip list on
the pages come from that source. [DESIGN.md section 10](DESIGN.md#10-how-to-change-it) has the steps after that.

## 9. Another machine

The other machine needs Docker with Linux containers (Docker Engine with the compose plugin, or Docker Desktop) on an x86-64
processor. Nothing in the container knows where it runs; what depends on the machine is in `.env`.

| Setting in `.env` | Default | Meaning |
|---|---|---|
| `MWU_BIND` | `127.0.0.1` | address the port is published on. `0.0.0.0` opens it to the network: read section 11 first |
| `MWU_PORT` | `8090` | port |
| `MWU_ALLOWED_HOSTS` | empty | names or IP addresses that stand in the browser, besides `localhost` and `127.0.0.1` |
| `MWU_CPUS`, `MWU_MEMORY` | `0` | limits for the container, such as `8` and `16g` |
| `MWU_DATA` | `simdata` | the volume `simdata` or an absolute folder for the experiments. A folder must belong to user 1000 |
| `MWU_TOPOLOGIES` | `./topologies` | folder with your own networks |
| `MWU_NAME`, `MWU_IMAGE` | `cer-ns3`, `cer-ns3:v8` | names, for several installations on one machine |
| `BASE_IMAGE`, `MWU_BUILD_JOBS` | `ubuntu:24.04`, empty | build (section 8) |

**Way 1: build there.**

```
git clone https://github.com/efidvir/CER-NS3 && cd CER-NS3
cp .env.example .env                  # change what is different on that machine
docker compose up -d --build
```

**Way 2: copy the finished image,** for a machine without internet. The archive has about 240 MB.

```
docker save cer-ns3:v8 | gzip > cer-ns3-v8.tar.gz             # here (Git Bash or Linux)
docker load -i cer-ns3-v8.tar.gz                              # there, in a folder with docker-compose.yml, .env and topologies/
docker compose up -d --no-build
```

**Way 3: control the other machine's Docker from here,** over SSH. The folder settings then mean folders of the other machine, so
give `MWU_TOPOLOGIES` an absolute path there.

```
docker context create lab --docker "host=ssh://user@server"
docker --context lab compose up -d --build
```

**Open the page of another machine.** The safe way leaves `MWU_BIND` at 127.0.0.1 and uses a tunnel; then open
<http://127.0.0.1:8090> here:

```
ssh -N -L 8090:127.0.0.1:8090 user@server
```

**Take the experiments along:** make the backup of section 4 and unpack it into the new volume, with the container stopped:

```powershell
docker run --rm -u 0 -v cer-ns3_simdata:/data -v "${PWD}:/out:ro" cer-ns3:v8 sh -c "tar xzf /out/simdata.tar.gz -C /data && chown -R 1000 /data"
```

## 10. Verified and untested

State of 3 December 2026, on one Windows PC with Docker Desktop (14 processors, 16 GB for Docker).

| Verified | Evidence |
|---|---|
| automatic tests | 207 tests: 204 pass, three skip themselves (a three-minute comparison that needs `MWU_SLOW=1`, a case without measurements, an experiment of the dashboard's first version) |
| same results as the internal image this edition was made from | 36 cases of 24 hours, low fidelity, on 70 and 190 sites, with all five calibrations: events, Insight files, inputs and answers of Magneton are identical apart from the names and one rounded sample count in `writer_meta.json`. Made before the radio values were rounded, so levels now differ by up to half a dB |
| last anonymisation steps change no result | 20 cases of 24 hours with all five calibrations (BASE, R-1, R-14 and N-1 on 70 sites), before and after the last steps (new letters, distorted counts, frequency plans): events, Insight files and Magneton's answers are identical with Networks A to D. With Network E only its shifted hours make a difference |
| whole chain | ten cases: case list, check, run, second Magneton run, dataset, reports (`tests/make_e2e.py`) |
| no network | the 36 cases ran in a container with `--network none` |
| fresh clone | cloned, built with the layers of an earlier complete build, started with its own `.env`, one experiment run to its end |
| settings of another installation | a second one with another address, port, host names, data folder, networks folder, processor and memory limit |
| image without Magneton | built, one experiment run to its end |
| live trace and debug build leave the results unchanged | automatic tests compare the files |
| large networks | graph, probe and fault check with 987 sites |

**Untested:** other machines and a Linux host without Docker Desktop; ways 2 and 3 of section 9; 24 hours at high fidelity, high fidelity on larger
networks and runs longer than 24 hours; hundreds of cases in one experiment; Firefox, Safari and screen readers; a really full disk.

**Memory.** The setting "Codes of the original simulator" needs about 2.7 GB for each parallel case with 190 sites and 24 hours. Choose the number
of parallel cases so that they fit into the memory.

## 11. Access, data and licences

**Access.** The port is published on 127.0.0.1 only and there is no login. The server answers to the host names `localhost` and
`127.0.0.1`, plus those in `MWU_ALLOWED_HOSTS`, and refuses requests that come from other web pages. Whoever reaches the page can
start simulations and upload Python code as a Magneton version, which then runs in the container. So keep
`MWU_BIND=127.0.0.1` and use the tunnel of section 9, or let a reverse proxy with a login on the same machine forward to
`127.0.0.1:8090` and put its host name into `MWU_ALLOWED_HOSTS`. `0.0.0.0` opens the page without a login to everyone who reaches the
machine.

**The container makes no connection of its own.** It only answers the browser. The one thing from outside is the OpenStreetMap layer:
the browser loads its tiles after you choose that layer; the map starts with the offline background.

**Data.**

| What | Where it comes from |
|---|---|
| networks `generator_orig` | generated graphs on positions of settlements, drawn at random; no real microwave site. The regions were chosen by hand for the generator; no measured network went into the graphs. The simulator fills in the radio values |
| networks `generator_real`, `generator_orig_rf` | generated graphs too. The radio values of their links (frequency, bandwidth, carriers, power, levels, device type) are anonymised values of real links without any relation to their places, rounded to 100 MHz and 1 dB. `generator_orig_rf` has the same 197 graphs as `generator_orig` |
| calibrations `calib_net_a.json` to `calib_net_e.json` | anonymised statistics of real microwave networks (rates, shares, quantiles). Names are replaced; addresses, positions, dates and records are not in the files. The number of links of a network can be estimated from the shares. Radio frequencies are rounded to 100 MHz; Networks C, D and E have the frequency plan of Network A. The hours of the daily profiles of Network E are shifted |
| `alarm_catalog.json`, `device_conventions.json`, `device_alarm_names.json`, `real_profile_nmdb.json`, `ems_delay.json`, `clear_mask.json` | texts and formats of the Insight export and statistics about them. Counts are distorted at random or rounded: only their order has a meaning |
| the simulated Insight exports | made by the simulator: names `S0001` (`generator_real`) or the settlement names of the network (`generator_orig`, `generator_orig_rf`), addresses 10.x, dates of January 2030 |
| result packs of the release results-v8 | made by this code on the three network sets above, with the calibration Network A |

| Part | Licence and duty |
|---|---|
| ns-3.45 and the simulator linked to it | GPL-2.0. Whoever gets the image must get the source too: this repository holds it (`third_party/ns-3.45-source.tar.bz2`, `context/code/unified_sim/cc/mw-unified.cc`, `patches/`, `Dockerfile`). The archive was packed from the ns-3.45 folder that the simulator was developed with, without `doc/`, most of `scratch/` and one upload script; no file in it was edited for this repository. Its `LICENSE` and `AUTHORS` are also in the image, in `/opt/mwu/ns3/` |
| coast, borders, rivers, lakes (GSHHG 2.3.6) | LGPL-3.0-or-later, texts in `app/static/geo/` |
| places (GeoNames) | CC BY 4.0; the map names the source |
| names and positions of the settlements in the networks | © OpenStreetMap contributors (<https://www.openstreetmap.org/copyright>), ODbL 1.0 (<https://opendatacommons.org/licenses/odbl/1-0/>). This notice also belongs to exports that carry them; it stands beside the data in `context/code/unified_sim/topology/sets/SOURCES.md` |
| OpenStreetMap tiles | ODbL 1.0, loaded by the browser on request |
| Magneton (`context/magneton/`) | `alg_sfl_based/` and `vendor/` come from BGU's magneton-25; the repository holds no licence text for them |

`app/static/geo/SOURCES.md` has the details of the map data.

## 12. When something goes wrong

| You see | Do |
|---|---|
| "The dashboard server does not answer" | `docker compose ps`, then `docker compose up -d`; the page continues by itself |
| `port is already allocated` | choose another port (section 1) |
| verdict "blocked" | open the failed check; it names the remedy. "Run anyway" starts the valid cases |
| the case list stops with `STOP: ...` | the simulator refuses a fault; the line says which and why. "Correct the settings" opens the form again, under the same name |
| the case list was interrupted | "Build the list again" on the page Check |
| a case failed | Live names the stage; its log is in the tab Log and under Files. Run starts the failed cases again |
| "ended by signal 9" | the memory was probably full: use fewer parallel cases |
| "the case list was changed in another window" | load the page again and repeat your change |
| the container restarts and its log says `Permission denied` | the files of this folder are not readable for others (umask 027 or 077): `chmod -R a+rX .` and build again. Or a folder in `MWU_DATA` does not belong to user 1000 |
| a module failed at start | <http://127.0.0.1:8090/api/health> names it |
| the disk is full | empty the trash (Overview), remove experiments; `/data/cache` can be deleted at any time |
