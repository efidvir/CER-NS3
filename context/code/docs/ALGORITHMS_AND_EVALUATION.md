# Magneton: input, method, scoring

The question behind every number: **to which site should the operator send somebody?** A result is good when the true failed site is
first in the ranking, or near the top.

## 1. What Magneton reads

Magneton reads one file for each case, `algorithm_input.json`. Its main sections:

| Section | Content |
|---|---|
| `SD.links`, `SD.vpns` | links and service paths |
| `COMPS` | nodes: id, name, position, ports. Port ids are `node_id * 1000 + k` |
| `OBS` | symptoms with type, device, time, peer and parameters |
| `DEVICE_KPIS`, `DEVICE_DEVIATIONS`, `KPI_CORRELATIONS`, `CORRELATED_NEIGHBOURS`, `KPI_TEMPORAL_EVENTS` | 15-minute measurements and what follows from them |
| `WINDOW` | the analysis window |

`root_causes` is always empty: `truth.json` is read for scoring, reports and the map only, and no truth reaches the algorithm. The
translator `unified_sim/translate/insight_to_algorithm_input.py` writes the file from the Insight export alone.

## 2. The method

### 2.1 Where the code lives

The method lies in `context/magneton/` of the repository; the image holds it in the same tree as the rest. An image can be built without it
(README section 6).

| Path | Content |
|---|---|
| `magneton_runner/adapters/magneton.py` | the diagnoser as the runner calls it |
| `magneton_runner/hitting_sets.py`, `symptom_model.py`, `symptom_model.json` | search of the minimal hitting sets; the modelled symptoms |
| `magneton_runner/run.py`, `registry.py`, `base.py`, `schema.py` | command line, list of algorithms, interface of an algorithm, common result format |
| `magneton_runner/cases.py`, `labels.py`, `metrics.py`, `split.py` | cases, ground truth for scoring, scores, split of networks |
| `magneton_runner/example_external_algorithm.py` | template for another algorithm |
| `alg_sfl_based/` | the spectrum fault localisation code |
| `unified_sim/translate/magneton_insight.py`, `symptom_model_extra.json` | Magneton with the additional symptom types of Insight |

### 2.2 Spectrum fault localisation

- The components and their activity come from the ordered device lists of the service paths (`SD.vpns`). Each modelled symptom gives a
  fuzzy error for each component. Rows whose error passes the gate form conflicts, a bounded search finds the diagnoses (minimal
  hitting sets), and each diagnosis gets a fuzzy likelihood. It needs no training.
- **It does not see measurements,** and it can name only devices that lie on a service path.
- **The fuzzy error of a timed symptom** rises from 60 s (0) to 900 s (1), so alarms shorter than a minute contribute nothing.
- **Order matters.** A symptom is explained by the devices before it on a path. The translator writes the paths from the core outwards.
- **Options** (`--set key=value`): `conflict_gate` `threshold` with `tau` 0.5 (the runner's choice) or `strict`; `max_cardinality` 3;
  `hitting_sets` `bounded`.
- **Two symptom models:** standard (`magneton`), and with the additional Insight types (`magneton_insight`).
  `unified_sim/runner/run_case.py` runs both as the last stage of each case.

### 2.3 Command line

The dashboard runs the method for you. Without it, in the container:

```sh
cd /opt/mwu/code
python -m magneton_runner.run --list
python -m magneton_runner.run --algorithm magneton --cases <folder with algorithm_input.json> --out /data/my_results
```

Name `--out`: the default folder lies inside the image, where the user of the container may not write. The adapter `magneton25` needs
scikit-learn and tqdm, which the image does not hold; the list leaves it out and says so.

## 3. Protocols and scoring

### 3.1 Protocols

| Protocol | Input | Results | What Magneton sees |
|---|---|---|---|
| `window` | `algorithm_input.json` | `results/` | every alarm of the analysis window (6 hours by default) |
| `onset` | `onset/algorithm_input.json` | `results_onset/` | only the alarms of the 15 minutes after the known start of the fault |
| `window_orig` | `orig/algorithm_input.json` | `results_orig/` | as `window`, with the alarm codes of the first simulator added |
| `onset_orig` | `orig_onset/algorithm_input.json` | `results_orig_onset/` | as `onset`, with these codes added |

`onset` uses the known start of the fault, which nobody has in the field. It is usually easier, and worse for faults that act later than
15 minutes or whose alarms reach the management system later. The last two exist only with the setting "Original codes".

### 3.2 Label

- The faults are the entries of `truth.json` whose id is not `BG`. The true roots are `root_ne_ids` and both ends of every
  `root_link_ids` entry.
- For R-14 only the centre of the field counts. BASE and N-6 have no root and are not scored.

### 3.3 Scoring rule

- **Rank:** the best place of any true site in the ranking, counted from 1.
- **Misses:** no answer, a crash, a time-out or an unranked root get the place `universe + 1`.
- **Top-k:** the share of cases with a rank of at most k (1, 3, 10). **MRR:** the mean of 1/rank.
- `unified_sim/runner/score.py` writes `score.json` for each case and `scores.csv` and `scores_summary.json` for the experiment.

## 4. Limits

1. `onset` numbers use the known start of the fault.
2. The scorer counts only the injected fault, while the window also holds background outages that can be as severe.
3. Silent scenarios (R-3, R-4, R-5, R-9, R-10, R-11, R-27, R-29, N-2, often R-15) raise no alarm, so an algorithm that reads alarms only has
   little chance.
4. When the root itself is dark and silent (R-2, R-7, N-4), its neighbour towards the core explains every conflict, and Magneton names that
   one.
5. Ties are frequent. The service paths are made by the translator, because an Insight export has none.
