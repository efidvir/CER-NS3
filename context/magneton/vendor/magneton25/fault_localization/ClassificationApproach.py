import pickle
from pathlib import Path

from sklearn.naive_bayes import BernoulliNB
from tqdm import tqdm

try:
    from .Scenario import Alarm, Scenario
except ImportError:
    from Scenario import Alarm, Scenario


class NaiveBayesLearner:
    """Trains a fault-type classifier from raw alarm presence."""

    def __init__(self, scenarios=None):
        self.model = None
        self.alarm_types = []
        self.training_scenarios = 0

        if scenarios is not None:
            self.train(scenarios)

    def train(self, scenarios):
        features = []
        labels = []
        skipped_scenarios = 0

        self.alarm_types = Alarm.get_all_alarm_types()
        alarm_indexes = {}
        for index in range(len(self.alarm_types)):
            alarm_indexes[self.alarm_types[index]] = index

        for source in tqdm(scenarios, desc="Training classifier"):
            if isinstance(source, Scenario):
                scenario = source
            else:
                scenario = Scenario(source)

            if len(scenario.FS) != 1:
                skipped_scenarios += 1
                continue

            row = [0] * len(self.alarm_types)
            for alarm in scenario.AS:
                index = alarm_indexes.get(alarm.AT)
                if index is not None:
                    row[index] = 1

            features.append(row)
            labels.append(scenario.FS[0].FT)

        if len(features) == 0:
            raise ValueError("no single-fault scenarios were provided for training")
        if skipped_scenarios > 0:
            raise ValueError(
                "skipped "
                + str(skipped_scenarios)
                + " scenarios because they contain multiple faults"
            )

        self.model = BernoulliNB(alpha=1.0)
        self.model.fit(features, labels)
        self.training_scenarios = len(features)
        return self

    def export_model(self, file_name):
        """Export every learner field to a pickle file."""

        if self.model is None:
            raise ValueError("cannot export an untrained classifier")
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
        if learner.model is None:
            raise ValueError("model artifact contains an untrained classifier")
        return learner


class ClassificationApproach:
    """Classify fault types from the alarms exposed by a Scenario."""

    def __init__(self, model, alarm_types):
        self.model = model
        self.alarm_types = list(alarm_types)
        self.alarm_indexes = {}
        for index in range(len(self.alarm_types)):
            self.alarm_indexes[self.alarm_types[index]] = index

    @classmethod
    def from_learner(cls, learner):
        if learner.model is None:
            raise ValueError("the classifier learner has not been trained")
        return cls(learner.model, learner.alarm_types)

    def _get_features(self, scenario):
        if not isinstance(scenario, Scenario):
            scenario = Scenario(scenario)

        features = [0] * len(self.alarm_types)
        for alarm in scenario.AS:
            index = self.alarm_indexes.get(alarm.AT)
            if index is not None:
                features[index] = 1
        return [features]

    def predict(self, scenario):
        return int(self.model.predict(self._get_features(scenario))[0])

    def predict_probabilities(self, scenario):
        features = self._get_features(scenario)
        return self._predict_probabilities_from_features(features)

    def predict_with_probabilities(self, scenario):
        """Predict and return probabilities from one Scenario observation."""

        features = self._get_features(scenario)
        predicted_type = int(self.model.predict(features)[0])
        probabilities = self._predict_probabilities_from_features(features)
        return predicted_type, probabilities

    def _predict_probabilities_from_features(self, features):
        probabilities = self.model.predict_proba(features)[0]
        result = {}
        for index in range(len(self.model.classes_)):
            result[int(self.model.classes_[index])] = float(probabilities[index])
        return result
