import math
import random


class RandomAlarmFilterer:
    def __init__(self, filtering_percentage=0, random_seed=42):
        self.filtering_percentage = filtering_percentage
        self.random_seed = random_seed

    def filter(self, alarms, scenario_key=None):
        alarms = list(alarms)
        retention_percentage = round(100 - self.filtering_percentage, 8)
        number_to_keep = math.ceil(
            len(alarms) * retention_percentage / 100
        )
        number_to_filter = len(alarms) - number_to_keep

        random_generator = random.Random(
            str(self.random_seed) + ":" + str(scenario_key)
        )
        indexes = list(range(len(alarms)))
        random_generator.shuffle(indexes)
        indexes_to_filter = set(indexes[:number_to_filter])

        filtered_alarms = []
        for index, alarm in enumerate(alarms):
            if index not in indexes_to_filter:
                filtered_alarms.append(alarm)
        return filtered_alarms


class RandomRouterGroupAlarmFilterer:
    def __init__(self, filtering_percentage=0, random_seed=42):
        self.filtering_percentage = filtering_percentage
        self.random_seed = random_seed

    def filter(self, alarms, scenario_key=None):
        alarms = list(alarms)
        routers = []
        for alarm in alarms:
            router = alarm.AC
            if router not in routers:
                routers.append(router)

        retention_percentage = round(100 - self.filtering_percentage, 8)
        number_to_keep = math.ceil(
            len(routers) * retention_percentage / 100
        )
        number_to_filter = len(routers) - number_to_keep

        random_generator = random.Random(
            str(self.random_seed) + ":" + str(scenario_key)
        )
        routers_to_filter = list(routers)
        random_generator.shuffle(routers_to_filter)
        routers_to_filter = routers_to_filter[:number_to_filter]

        filtered_alarms = []
        for alarm in alarms:
            if alarm.AC not in routers_to_filter:
                filtered_alarms.append(alarm)
        return filtered_alarms


class DistributionAlarmFilterer:
    def __init__(self, distributions):
        self.distributions = distributions

    def filter(self, alarms, fault_type=None):
        filtered_alarms = []
        for alarm in alarms:
            if hasattr(alarm, "AT"):
                alarm_type = alarm.AT
            else:
                alarm_type = alarm[1]

            distribution = self.distributions.get(
                (fault_type, alarm_type)
            )
            if distribution is None:
                distribution = self.distributions.get(alarm_type, {})

            local_probability = 0
            for distance in range(4):
                local_probability += distribution.get(distance, 0)

            if local_probability > 0.5:
                filtered_alarms.append(alarm)

        return filtered_alarms
