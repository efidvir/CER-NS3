# Magneton port divergence record

Every difference between the Magneton diagnoser as run here and the
implementation it derives from. Kept so that no reported number rests on an
undocumented change.

**Reference chain:** magneton-25 (BGU), `algs_nfl08.py`
(+ `algs_helpers_staccato.py`, `algs_helpers_fuzzy_ranking_est_func_min.py`) →
vendored in this repository as `alg_sfl_based/` → wrapped by
`magneton_runner/adapters/magneton.py`.

The vendored code is unchanged, apart from two debug lines without effect that
were removed (row 6). `variant='as-vendored'` calls it verbatim.

---

## Verified starting point

| Input | `as-vendored` |
|---|---|
| `algorithm_input.json` (repo root) | `KeyError: 'loss_percent'` |
| `outputs/P-02/algorithm_input.json` | `KeyError: '9'` |
| `outputs/P-01/algorithm_input.json` | zero error vector → no conflicts → `IndexError` |

So the diagnoser produced no output on any available input before this work.

---

## A. Correctness repairs

Bugs. No option; the broken behaviour is not worth preserving beyond
`as-vendored`.

| # | Vendored behaviour | Repaired | Where |
|---|---|---|---|
| 1 | Fuzzy error reads `parameters['loss_percent']`; the exporter writes `loss_ratio` for the same quantity | Both names accepted, same bounds (0.5, 30) | `symptom_model.py` `GRADED_PARAMS` |
| 2 | `components_fuzzy_errors[str(s['location'])]` raises `KeyError` for a symptom on a device that is on no VPN path | Counted as `off_path` and skipped; the count is reported in every result | `magneton.py:_error_vector` |
| 3 | Writes `error_vector[ic]` while `ic` enumerates a dict, so the error can land on the wrong component | Written at the component's own spectrum index | `magneton.py:_error_vector` |
| 4 | `ranked_diagnoses_verbal[0]` raises `IndexError` when no diagnosis was produced | Returns `status='degenerate'` with the reason | `magneton.py:_run_repaired` |
| 5 | `normalize_diagnoses` divides by a probability sum that can be zero | Zero-mass case returns `degenerate` before normalizing | `magneton.py:_run_repaired` |
| 6 | Debug residue: one `print`, one unused variable | removed here and in `alg_sfl_based/sfl_based.py` | — |
| 7 | `root_cause` hardcoded `'unknown'`, `evidence` always `[]` | Per-candidate evidence: contributing alarm codes, fuzzy error, discount factor | `magneton.py:_run_repaired` |
| 18 | The fuzzy likelihood multiplies `1 - e_i` over every spectrum row the diagnosis does not cover. On a large topology that is hundreds of factors below one, so the product underflows float64 to exactly `0.0`, every candidate ties at zero, and the diagnoser produces no ranking. Measured: all 200 candidates scored zero on all 10 scoreable cells of the 781-device topology | Same objective accumulated in log space (`log_domain=True`, default). `-inf` is reserved for genuine refutation — an unexplained saturated row. Pass `log_domain=False` for the exact vendored arithmetic | `magneton.py:_fuzzy_log_likelihood`, `test_log_likelihood_*` |

Item 18 is a repair rather than an option because zero-versus-zero carries no
ranking information, but it is not bit-identical to the linear ascent and the
reason is recorded in the function docstring: the vendored stop test compares
absolute changes in a scale-dependent product, so removing a constant factor
lets the ascent run to convergence instead of stopping because the numbers got
small. On 432 random-spectrum comparisons the log form reached an equal
objective 301 times, a better one 131 times and a worse one twice. Both effects
favour the diagnoser being measured.

## B. Performance, semantics preserved

Mathematically identical results, pinned by
`magneton_runner/tests/test_magneton_internals.py`.

| # | Vendored | Repaired | Evidence of equivalence |
|---|---|---|---|
| 8 | `indexOf(components, c)` linear scan inside nested per-path loops | dict index | same relation by construction |
| 9 | Resolves its symptom model relative to the working directory and writes `alg_sfl_based/spectrum.png` on every call | No side-effect output; `as-vendored` is invoked with the working directory pinned to the repository root | — |
| 10 | Component order from `list(set(...))`, which is not stable across runs | `sorted(...)` | spectrum row/column order becomes reproducible |
| 11 | Fuzzy likelihood builds a SymPy expression over the whole spectrum and differentiates w.r.t. *every* component, then reads back only the diagnosis's derivatives | Closed-form numeric likelihood and gradient over only the rows in which a diagnosis member is active | `test_fuzzy_likelihood_matches_sympy` — exact agreement (< 1e-9) on 30 diagnosis/spectrum combinations; both stop conditions applied in the vendored order |
| 13 | STACCATO with no row-subsumption reduction | Superset conflict rows dropped before search | `test_reduce_rows_preserves_hitting_sets`; hitting sets of a family are invariant under superset removal |

## C. Semantic changes, behind options

These change results. Defaults reproduce the vendored behaviour; each is
reported as a separate configuration.

| # | Issue | Option | Default |
|---|---|---|---|
| 12 | The vendored source documents `r(d) = f(d) * ic(d)` but computes `ic(d)` alone, discarding the fuzzy likelihood | `interaction=multiply` (documented formula), `replace` (vendored code), `off` | `multiply` |
| 14 | Conflicts require `error_vector[i] == 1` exactly, so a component with mean fuzzy error 0.958 raises no conflict and the graded fuzzy machinery cannot influence the diagnosis at all | `conflict_gate=strict` (vendored), `threshold` with `tau` | `strict` |
| 15 | `staccato` is configured λ=1, L=∞ — its own docstring says it "computes _all_ solutions". Does not terminate in practical time: one simulated scenario ran 11 minutes without returning | `hitting_sets=bounded` (cardinality- and count-bounded, deadline-aware) or `staccato-all` (vendored) | `bounded` |
| 16 | Singleton conflicts (a component sharing no path with any upstream component) are handled implicitly inside the search | Extracted as a forced core first, so `max_cardinality` bounds the *free* faults beyond what is structurally unavoidable. This is STACCATO's own `in_all` case | always on in `bounded` |
| 17 | Only `packet_loss` is modelled, with bounds on a parameter the exporter no longer writes | Symptom model derived from `real_data_adapters.alarm_vocabulary.ALL_CODES` (72 types) with the causal/symptom classification and weights fixed in that module | see `magneton_runner/symptom_model.py` |

### On item 17 — the widened vocabulary

The vocabulary is not tuned on accuracy. Codes come from the shared alarm
vocabulary, the causal/symptom split and its weights are fixed in
`symptom_model.py`, and fuzzy errors are assigned by a fixed precedence: a real graded ramp where the
symptom carries a magnitude (the only path the vendored code implemented),
then duration or severity, then the code's class weight. Bounds are inherited
(`loss_percent` 0.5–30 from the vendored model) or taken from documented data
statistics (`duration_s` 60–900 s from the real-data alarm-hygiene statistics, the
flap-debounce floor and one PM window). No bound was chosen by looking at
accuracy.

---

## D. Not addressed — open for Phase 0/1

| Issue | Note |
|---|---|
| Upstream diff not done | The vendored port's own divergences from `algs_nfl08` are unknown until the reference is readable |
| Variant choice (decision D1) | Only `nfl08` is vendored. `nfl1`–`nfl6` differ in matrix construction, prior, and discount-factor placement |
| **`algs_fuzzysfl` may be the better-suited variant** | Upstream has a *transaction × component* spectrum, the classical SFL formulation. The vendored `nfl08` uses a **component × component** upstream-reachability matrix instead, which structurally forces path-origin components to be their own only explanation — see the observation below |
| `alg_lp_based` | Stub returning `'unknown'`; excluded (decision D2) |

### The observation behind that last row

Because the spectrum is component × component and `A[i][j] = 1` means *j is
upstream-or-equal to i on a shared path*, the conflict row of a failing
component contains exactly its upstream set. A component at the origin of
every path it belongs to has a row of size 1, so it is forced into every
diagnosis and can never be exonerated.

Measured consequences:

- **`outputs/P-02`** (aggregation hub outage, 78 of 120 devices on paths):
  4 of 8 conflicts are singletons at spoke devices. Minimum diagnosis
  cardinality is 5; the flattened ranking puts 7 `Spoke_2_*` devices above
  everything else, because the victims of the outage are unexonerable while
  the hub is merely one of several ways to explain the remaining conflicts.
For the evaluation: set-level metrics are not optional for this algorithm. Flat top-1 measures
   the artifact above, not the method's localizing power.

---

## magneton-25 alarm-distance isolation

Reference: `vendor/magneton25/`, snapshot of
magneton-25 (BGU). Wrapped by `magneton_runner/adapters/magneton25.py`. The ranker,
classifier, distance graph and conflict normalisation are the vendored
code. The adapter's job is the contract, not a second implementation.

| # | Vendored behaviour | What the adapter does | Why |
|---|---|---|---|
| C1 | `Scenario` requires `SD.vpns[*].path_history` | Real contracts that only have `devices` gain a synthesized `path_history` before load. | Some inputs lack the field and raised `KeyError` |
| C2 | Distributions are keyed on the alarm-type string. Unknown codes are skipped | `magneton_runner/code_fold.py` rewrites real-only codes onto simulator codes that are in the vendored tier vocabulary, and only those. `link_up` is left as `link_up` | `fold_sim_code` would collapse clears that this model treats as their own types |
| C3 | `diagnose()` on the pooled and given-type approaches reads `scenario.FS[0]` | Scored files keep `root_causes: []`. The oracle variants pass the type (from the `P-XX` case id) into the approach. The pooled variant calls `_diagnose_for_fault_type` because its public `diagnose` has no type argument | Putting the label in the scored file would make the leak invisible |
| C4 | Log scores, higher is better, often negative | Each native candidate becomes one `Diagnosis`. Probabilities are a softmax of the log scores. The flat node ranking is marginal mass | The schema sums probability mass; raw log scores are not masses |
| C5 | Training uses a process pool at any worker count | `workers <= 1` runs in-process. The per-scenario counter is the same function | A one-worker pool `spawn()`s on Windows and fails unless the parent was launched a particular way |
| C6 | Process-global `LocalizationOptions`, defaulting to the published modes | The adapter pins those defaults around every train and every score and records them on the result | Another caller in the same process could otherwise change the algorithm under the reported name |
| C7 | An empty candidate list is just `[]` | `status='degenerate'`, with the vendored failure reason when there is one | A silent empty `ok` would drop out of the denominator |

`blind` is the headline. `oracle-type` and `pooled-oracle-type` exist to
measure the fault label, on the same split, and are not the headline result.

