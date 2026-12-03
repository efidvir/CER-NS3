import math
import pickle
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from tqdm import tqdm

try:
    from .LocalizationOptions import get_localization_options
    from .Scenario import Fault, Scenario
except ImportError:
    from LocalizationOptions import get_localization_options
    from Scenario import Fault, Scenario


def _iter_learned(files_list, workers, desc):
    """Run the per-scenario counter in-process or in a pool.

    ``workers <= 1`` stays in-process. A one-worker pool still spawn()s on
    Windows, and spawn cannot import this package unless the parent was
    launched as a module from the repository root. The counts are identical
    either way: both paths call ``_learn_scenario_distribution``.
    """
    if workers <= 1:
        return _learn_in_process(files_list, desc)

    try:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=Scenario.initialize_runtime,
            initargs=(
                Scenario.get_alarm_filterer(),
                get_localization_options(),
            ),
        ) as executor:
            futures = []
            for file_name in files_list:
                futures.append(executor.submit(_learn_scenario_distribution, file_name))
            learned = []
            progress = tqdm(as_completed(futures), total=len(futures), desc=desc)
            for future in progress:
                learned.append(future.result())
            return learned
    except (PermissionError, OSError) as exc:
        # Windows often refuses to spawn the pool (WinError 5). The counts
        # are the same function either way.
        print(f'process pool unavailable ({exc}); training in-process', flush=True)
        return _learn_in_process(files_list, desc)


def _learn_in_process(files_list, desc):
    learned = []
    for file_name in tqdm(files_list, desc=desc):
        learned.append(_learn_scenario_distribution(file_name))
    return learned


def _learn_scenario_distribution(file_name):
    scenario = Scenario(file_name)
    fault = scenario.FS[0]
    scenario.prepare_distances()

    if Fault.is_link_fault(fault.FT):
        origins = fault.FC
    else:
        origins = [fault.FC]

    origin_vectors = []
    for origin in origins:
        origin_vectors.append(scenario.get_distances_to_alarms(origin))

    counts = {}
    for vector in origin_vectors:
        for alarm in scenario.AS:
            distance = vector[alarm.AC]

            if distance == math.inf:
                continue

            if alarm.AT not in counts:
                counts[alarm.AT] = {}
            counts[alarm.AT][distance] = counts[alarm.AT].get(distance, 0) + 1

    return fault.FT, counts


# TODO: The learners currently assume that every scenario contains one fault.
class DistributionLearner:
    """Learns P(distance | alarm type) across all fault types."""

    def __init__(self, files_list=None, workers=16):
        self.distributions = {}
        self.maximum_distances = {}
        self.training_scenarios = 0
        self.workers = workers

        if files_list is not None:
            self.train(files_list)

    def train(self, files_list):
        counts = {}
        self.distributions = {}
        self.maximum_distances = {}
        self.training_scenarios = 0

        for _, scenario_counts in _iter_learned(
            files_list, self.workers, "Learning general distributions"
        ):
            for alarm_type in scenario_counts:
                if alarm_type not in counts:
                    counts[alarm_type] = {}
                for distance in scenario_counts[alarm_type]:
                    counts[alarm_type][distance] = (
                        counts[alarm_type].get(distance, 0)
                        + scenario_counts[alarm_type][distance]
                    )

            self.training_scenarios += 1

        for alarm_type in counts:
            total = sum(counts[alarm_type].values())
            self.maximum_distances[alarm_type] = max(counts[alarm_type])
            self.distributions[alarm_type] = {}
            for distance in counts[alarm_type]:
                self.distributions[alarm_type][distance] = (
                    counts[alarm_type][distance] / total
                )

        return self

    def get_distribution(self, fault_type, alarm_type):
        """Return the same alarm-type distribution for every fault type."""

        return self.distributions.get(alarm_type, {})

    def export_model(self, file_name):
        """Export every learner field to a pickle file."""

        file_name = Path(file_name)
        file_name.parent.mkdir(parents=True, exist_ok=True)
        with file_name.open("wb") as file:
            pickle.dump(self.__dict__, file, protocol=pickle.HIGHEST_PROTOCOL)
        return file_name

    @classmethod
    def import_model(cls, file_name):
        """Reconstruct a learner from a trusted exported artifact."""

        with Path(file_name).open("rb") as file:
            fields = pickle.load(file)
        learner = cls()
        learner.__dict__.update(fields)
        return learner


class PerFaultTypeDistributionLearner:
    """Learns P(distance | fault type, alarm type)."""

    def __init__(self, files_list=None, workers=16):
        self.distributions = {}
        self.maximum_distances = {}
        self.training_scenarios = 0
        self.workers = workers

        if files_list is not None:
            self.train(files_list)

    def train(self, files_list):
        counts = {}
        self.distributions = {}
        self.maximum_distances = {}
        self.training_scenarios = 0

        for fault_type, scenario_counts in _iter_learned(
            files_list, self.workers, "Learning per-fault-type distributions"
        ):
            for alarm_type in scenario_counts:
                key = (fault_type, alarm_type)
                if key not in counts:
                    counts[key] = {}
                for distance in scenario_counts[alarm_type]:
                    counts[key][distance] = (
                        counts[key].get(distance, 0)
                        + scenario_counts[alarm_type][distance]
                    )

            self.training_scenarios += 1

        for key in counts:
            total = sum(counts[key].values())
            self.maximum_distances[key] = max(counts[key])
            self.distributions[key] = {}
            for distance in counts[key]:
                self.distributions[key][distance] = counts[key][distance] / total

        return self

    def get_distribution(self, fault_type, alarm_type):
        return self.distributions.get((fault_type, alarm_type), {})

    def export_model(self, file_name):
        """Export every learner field to a pickle file."""

        file_name = Path(file_name)
        file_name.parent.mkdir(parents=True, exist_ok=True)
        with file_name.open("wb") as file:
            pickle.dump(self.__dict__, file, protocol=pickle.HIGHEST_PROTOCOL)
        return file_name

    @classmethod
    def import_model(cls, file_name):
        """Reconstruct a learner from a trusted exported artifact."""

        with Path(file_name).open("rb") as file:
            fields = pickle.load(file)
        learner = cls()
        learner.__dict__.update(fields)
        return learner


class CandidateGenerator:
    """Generates candidate diagnoses for a fault type."""

    def generate_candidates(self, scenario, fault_type=None):
        candidates = []

        if fault_type is None:
            fault_type = scenario.FS[0].FT
        if Fault.is_link_fault(fault_type):
            seen_links = set()
            for link in scenario.get_all_links():
                link_key = frozenset(link)
                if link_key not in seen_links:
                    seen_links.add(link_key)
                    candidates.append([link[0], link[1]])
        else:
            for component in scenario.get_all_components():
                candidates.append([component])
        return candidates
