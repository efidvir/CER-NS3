import math
from abc import ABC, abstractmethod

try:
    from .AlarmFilterer import DistributionAlarmFilterer
    from .IsolationHelpers import CandidateGenerator
    from .LocalizationOptions import LOCALIZATION_OPTIONS
    from .Scenario import Scenario
except ImportError:
    from AlarmFilterer import DistributionAlarmFilterer
    from IsolationHelpers import CandidateGenerator
    from LocalizationOptions import LOCALIZATION_OPTIONS
    from Scenario import Scenario

# TODO : some extra code have been added , make sure to remove it after the experments are over.
class IsolationApproach(ABC):
    """Shared ranking pipeline for the concrete isolation approaches."""

    def __init__(self, learner, smoothing=0.001):
        self.learner = learner
        self.smoothing = smoothing
        self._alarm_filterer = DistributionAlarmFilterer(learner.distributions)
        self.last_diagnostics = {}

    @property
    def score_type(self):
        if LOCALIZATION_OPTIONS["candidate_scoring"] == "component_sum":
            return "sum of component log scores"
        return "log score"

    def _assign_probabilities_per_component(
        self,
        scenario,
        distribution,
        distances,
    ):
        conflict = {}
        probability_sum = 0

        for component in scenario.get_all_components():
            distance = distances[component]
            probability = distribution.get(distance, 0)
            conflict[component] = probability
            probability_sum += probability

        if probability_sum == 0:
            return {}

        for component in conflict:
            conflict[component] /= probability_sum
        return conflict

    def _assign_probabilities_per_distance_bin(
        self,
        scenario,
        distribution,
        distances,
    ):
        distance_counts = {}
        for component in scenario.get_all_components():
            distance = distances[component]
            distance_counts[distance] = distance_counts.get(distance, 0) + 1

        conflict = {}
        probability_sum = 0
        for component in scenario.get_all_components():
            distance = distances[component]
            probability = distribution.get(distance, 0)
            probability /= distance_counts[distance]
            conflict[component] = probability
            probability_sum += probability

        if probability_sum == 0:
            return {}

        for component in conflict:
            conflict[component] /= probability_sum
        return conflict

    def generate_probabilistic_conflicts(self, scenario, fault_type=None):
        scenario.prepare_distances()
        conflicts = {}
        if fault_type is None:
            fault_type = scenario.FS[0].FT

        if LOCALIZATION_OPTIONS["internal_alarm_filter"] == "none":
            filtered_alarms = list(scenario.AS)
        else:
            filtered_alarms = self._alarm_filterer.filter(
                scenario.AS,
                fault_type=fault_type,
            )
        self.last_diagnostics.update({
            "observed_alarm_count": len(scenario.AS),
            "alarms_after_distribution_filter": len(filtered_alarms),
            "empty_after_random_filter": len(scenario.AS) == 0,
            "empty_after_distribution_filter": (
                len(scenario.AS) > 0 and len(filtered_alarms) == 0
            ),
        })
        if len(filtered_alarms) == 0:
            self.last_diagnostics["failure_reason"] = "no usable alarms"

        for alarm in filtered_alarms:
            distribution = self.learner.get_distribution(fault_type, alarm.AT)
            if len(distribution) == 0:
                continue

            distances = scenario.get_distance_vector(alarm.AC)
            if (
                LOCALIZATION_OPTIONS["conflict_probability_assignment"]
                == "per_distance_bin"
            ):
                conflict = self._assign_probabilities_per_distance_bin(
                    scenario,
                    distribution,
                    distances,
                )
            else:
                conflict = self._assign_probabilities_per_component(
                    scenario,
                    distribution,
                    distances,
                )

            if conflict:
                conflicts[(alarm.AC, alarm.AT)] = conflict

        return conflicts

    def score_components(self, probabilistic_conflicts):
        component_scores = {}

        for conflict in probabilistic_conflicts.values():
            for component in conflict:
                if component not in component_scores:
                    component_scores[component] = 0
                probability = conflict[component]
                if probability == 0:
                    probability = self.smoothing
                component_scores[component] += math.log(probability)

        return component_scores

    def _score_candidates_by_endpoint_union(
        self,
        candidates,
        component_scores,
        probabilistic_conflicts,
    ):
        if len(candidates) == 0 or len(component_scores) == 0:
            return []

        ranked_candidates = []

        for candidate in candidates:
            if len(candidate) == 1:
                candidate_score = component_scores[candidate[0]]
            else:
                candidate_score = 0
                for conflict in probabilistic_conflicts.values():
                    probability = 0
                    for component in candidate:
                        probability += conflict.get(component, 0)
                    if probability == 0:
                        probability = self.smoothing
                    candidate_score += math.log(probability)

            ranked_candidates.append((candidate, candidate_score))

        ranked_candidates.sort(key=lambda item: item[1], reverse=True)
        return ranked_candidates

    def _score_candidates_by_component_sum(
        self,
        candidates,
        component_scores,
        probabilistic_conflicts,
    ):
        if len(candidates) == 0 or len(component_scores) == 0:
            return []

        ranked_candidates = []
        for candidate in candidates:
            candidate_score = 0
            for component in candidate:
                candidate_score += component_scores[component]
            ranked_candidates.append((candidate, candidate_score))

        ranked_candidates.sort(key=lambda item: item[1], reverse=True)
        return ranked_candidates

    def score_candidates(
        self,
        candidates,
        component_scores,
        probabilistic_conflicts,
    ):
        if LOCALIZATION_OPTIONS["candidate_scoring"] == "component_sum":
            return self._score_candidates_by_component_sum(
                candidates,
                component_scores,
                probabilistic_conflicts,
            )
        return self._score_candidates_by_endpoint_union(
            candidates,
            component_scores,
            probabilistic_conflicts,
        )

    def _diagnose_for_fault_type(self, scenario, fault_type):
        candidates = CandidateGenerator().generate_candidates(scenario, fault_type)
        conflicts = self.generate_probabilistic_conflicts(scenario, fault_type)
        component_scores = self.score_components(conflicts)
        return self.score_candidates(candidates, component_scores, conflicts)

    @staticmethod
    def _as_scenario(scenario):
        if isinstance(scenario, Scenario):
            return scenario
        return Scenario(scenario)

    @abstractmethod
    def diagnose(self, scenario):
        """Return candidates ranked from most to least likely."""

class IsolationAloneApproach(IsolationApproach):
    """Isolate with the general distance distribution learner."""

    def __init__(self, distribution_learner, smoothing=0.001):
        super().__init__(distribution_learner, smoothing)

    def diagnose(self, scenario):
        scenario = self._as_scenario(scenario)
        self.last_diagnostics = {}
        # the fault type is ignored at the distribution level , but needed to generate node/link candidates.
        return self._diagnose_for_fault_type(scenario, scenario.FS[0].FT)


class IsolationGivenFaultTypeApproach(IsolationApproach):
    """Isolate using distributions conditioned on the known fault type."""

    def __init__(self, per_fault_type_distribution_learner, smoothing=0.001):
        super().__init__(per_fault_type_distribution_learner, smoothing)

    def diagnose(self, scenario, fault_type=None):
        scenario = self._as_scenario(scenario)
        self.last_diagnostics = {}
        known_fault_type = (
            scenario.FS[0].FT if fault_type is None else int(fault_type)
        )
        return self._diagnose_for_fault_type(scenario, known_fault_type)


class IsolationWithClassificationApproach(IsolationApproach):
    """Classify the fault type, then isolate with its conditional model."""

    def __init__(
        self,
        per_fault_type_distribution_learner,
        classifier,
        smoothing=0.001,
    ):
        super().__init__(per_fault_type_distribution_learner, smoothing)
        self.classifier = classifier
        self.last_diagnostics = None

    def diagnose(self, scenario):
        scenario = self._as_scenario(scenario)
        if len(scenario.AS) == 0:
            self.last_diagnostics = {
                "observed_alarm_count": 0,
                "alarms_after_distribution_filter": 0,
                "empty_after_random_filter": True,
                "empty_after_distribution_filter": False,
                "failure_reason": "no alarms after random filtering",
            }
            return []

        predicted_fault_type = int(self.classifier.predict(scenario))
        self.last_diagnostics = {
            "predicted_fault_type": predicted_fault_type,
        }
        return self._diagnose_for_fault_type(scenario, predicted_fault_type)
