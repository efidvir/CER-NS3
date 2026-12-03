# Vendored `fault_localization`

Snapshot of BGU's magneton-25.

Only the runtime package is vendored, not the experiment runners or the
visualizers:

```text
fault_localization/AlarmFilterer.py
fault_localization/ClassificationApproach.py
fault_localization/FileFilterers.py
fault_localization/Graph.py
fault_localization/IsolationApproaches.py
fault_localization/IsolationHelpers.py
fault_localization/LocalizationOptions.py
fault_localization/Scenario.py
fault_localization/ScenarioDataClasses.py
fault_localization/Topology.py
fault_localization/__init__.py
```

Behavioural divergences from this snapshot are recorded in
`magneton_runner/PORT_DIFF.md` under "magneton-25 alarm-distance isolation". Two
files differ from the snapshot: `IsolationHelpers.py` (training without a process
pool, row C5) and `Graph.py` (an alarm that names an id outside the graph has no
distance). The other files are unmodified.
