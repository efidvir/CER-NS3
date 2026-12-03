"""Scenario file parsing and the central scenario facade."""

import gzip
import io
import json
import zipfile
from pathlib import Path

try:
    from .Graph import Graph, HopGraph
    from .LocalizationOptions import (
        LOCALIZATION_OPTIONS,
        set_localization_options,
    )
    from .ScenarioDataClasses import (
        ALARM_TIERS_BY_LEVEL,
        ALARM_TYPE_TO_TIER,
        FAULT_TYPE_BY_NAME,
        Alarm,
        Fault,
        FaultyLink,
        FaultyRouter,
        FileMetadata,
    )
    from .Topology import Topology
except ImportError:
    from Graph import Graph, HopGraph
    from LocalizationOptions import LOCALIZATION_OPTIONS, set_localization_options
    from ScenarioDataClasses import (
        ALARM_TIERS_BY_LEVEL,
        ALARM_TYPE_TO_TIER,
        FAULT_TYPE_BY_NAME,
        Alarm,
        Fault,
        FaultyLink,
        FaultyRouter,
        FileMetadata,
    )
    from Topology import Topology


class Scenario:
    """A scenario S = (T, FS, AS) loaded from a result file."""

    _alarm_filterer = None

    @classmethod
    def set_alarm_filterer(cls, alarm_filterer=None):
        cls._alarm_filterer = alarm_filterer

    @classmethod
    def get_alarm_filterer(cls):
        return cls._alarm_filterer

    @classmethod
    def initialize_runtime(cls, alarm_filterer=None, localization_options=None):
        """Initialize process-wide state in a spawned worker."""

        if localization_options is not None:
            set_localization_options(**localization_options)
        cls.set_alarm_filterer(alarm_filterer)

    def __init__(self, filename):
        self.filename = str(filename)
        self.metadata = FileMetadata(filename)
        self.distance_mode = LOCALIZATION_OPTIONS["distance_mode"]
        self.distance_alarm_source = LOCALIZATION_OPTIONS[
            "distance_alarm_source"
        ]
        path = Path(filename)
        data = self.__open_file(path)

        components = []
        port_to_component = {}
        self.component_details = []

        for component in data["COMPS"]:
            component_id = component["id"]
            components.append(component_id)
            self.component_details.append({
                "id": component_id,
                "name": component.get("name", str(component_id)),
                "lat": component.get("lat"),
                "lon": component.get("lon"),
            })
            for port in component.get("ports", []):
                port_to_component[port["id"]] = component_id

        links = []
        for link in data["SD"]["links"]:
            first = link["ports"][0]
            second = link["ports"][1]
            first = port_to_component.get(first, first)
            second = port_to_component.get(second, second)
            links.append((first, second))

        vpns = []
        seen_vpns = set()
        for vpn_name in data["SD"]["vpns"]:
            vpn = data["SD"]["vpns"][vpn_name]
            for history in vpn["path_history"]:
                path_tuple = tuple(history["path"])
                if path_tuple not in seen_vpns:
                    seen_vpns.add(path_tuple)
                    vpns.append(list(path_tuple))

        graph_class = HopGraph if self.distance_mode == "hop" else Graph
        graph = graph_class(vpns, components=components, links=links)
        self.T = Topology(graph, vpns)

        raw_alarms = []
        seen_alarms = set()
        for observation in data["OBS"]:
            for symptom in observation["symptoms"]:
                parameters = symptom.get("parameters", {})
                if "device" not in parameters:
                    continue

                component = parameters["device"]
                if component not in components:
                    component = port_to_component.get(component, component)
                alarm_key = (component, symptom["type"])

                if alarm_key not in seen_alarms:
                    seen_alarms.add(alarm_key)
                    raw_alarms.append(Alarm(component, symptom["type"]))

        self._raw_alarms = tuple(raw_alarms)
        if self._alarm_filterer is None:
            self.AS = list(self._raw_alarms)
        else:
            self.AS = self._alarm_filterer.filter(
                self._raw_alarms,
                scenario_key=self.metadata.name,
            )

        metadata_faults = self.metadata.get_faults()
        root_causes = data.get("root_causes", [])
        self.FS = []

        if isinstance(root_causes, dict):
            root_causes = [root_causes]

        if len(root_causes) > 0 and isinstance(root_causes[0], dict):
            for root_number in range(len(root_causes)):
                root_cause = root_causes[root_number]
                root_cause_name = root_cause.get("root_cause")
                if root_cause_name not in FAULT_TYPE_BY_NAME:
                    raise ValueError(
                        "unknown root cause type: " + str(root_cause_name)
                    )
                fault_type = FAULT_TYPE_BY_NAME[root_cause_name]

                parameters = ""
                if root_number < len(metadata_faults):
                    parameters = metadata_faults[root_number].parameters

                locations = root_cause.get("location", [])
                if not isinstance(locations, list):
                    locations = [locations]

                if Fault.is_link_fault(fault_type):
                    self.FS.append(
                        Fault.create_fault(
                            list(locations),
                            fault_type,
                            parameters,
                        )
                    )
                else:
                    for location in locations:
                        self.FS.append(
                            Fault.create_fault(
                                location,
                                fault_type,
                                parameters,
                            )
                        )

        elif len(root_causes) > 0:
            if len(metadata_faults) > 1:
                raise ValueError(
                    "bare root_causes cannot describe multiple faults"
                )

            fault_type = self.metadata.get_p()
            parameters = ""
            if len(metadata_faults) > 0:
                fault_type = metadata_faults[0].FT
                parameters = metadata_faults[0].parameters
            if fault_type is None:
                raise ValueError(
                    "fault type is missing from " + self.metadata.name
                )

            if Fault.is_link_fault(fault_type):
                self.FS.append(
                    Fault.create_fault(
                        list(root_causes),
                        fault_type,
                        parameters,
                    )
                )
            else:
                for location in root_causes:
                    self.FS.append(
                        Fault.create_fault(location, fault_type, parameters)
                    )

    def __open_file(self, path):
        if path.suffix.lower() == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as file:
                data = json.load(file)
        elif path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                names = []
                for name in archive.namelist():
                    if not name.endswith("/"):
                        names.append(name)
                with archive.open(names[0]) as file:
                    if names[0].lower().endswith(".gz"):
                        with gzip.GzipFile(fileobj=file) as compressed:
                            data = json.load(
                                io.TextIOWrapper(
                                    compressed,
                                    encoding="utf-8",
                                )
                            )
                    else:
                        data = json.load(
                            io.TextIOWrapper(file, encoding="utf-8")
                        )
        else:
            with open(path, "r", encoding="utf-8") as file:
                data = json.load(file)
        return data

    def get_metadata(self):
        return self.metadata

    def get_topology(self):
        return self.T

    def get_alarms(self):
        return list(self.AS)

    def get_raw_alarms(self):
        """Return alarms parsed before observation filtering."""

        return list(self._raw_alarms)

    def get_faults(self):
        return list(self.FS)

    def get_component_details(self):
        return [dict(component) for component in self.component_details]

    def prepare_distances(self):
        if self.distance_alarm_source == "observed":
            alarms = self.AS
        else:
            alarms = self._raw_alarms
        self.T.prepare_distances(alarms)

    def get_distances_to_alarms(self, node):
        return self.T.get_distances_to_alarms(node)

    def get_shortest_paths_to_alarms(self, node):
        return self.T.get_shortest_paths_to_alarms(node)

    def get_distance_vector(self, node):
        return self.T.get_distance_vector(node)

    def get_shortest_path_vector(self, node):
        return self.T.get_shortest_path_vector(node)

    def get_all_components(self):
        return self.T.get_all_components()

    def get_all_links(self):
        return self.T.get_all_links()
