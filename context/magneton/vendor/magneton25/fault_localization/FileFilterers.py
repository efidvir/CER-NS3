import math
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from tqdm import tqdm

try:
    from .LocalizationOptions import get_localization_options
    from .Scenario import Fault, FileMetadata, Scenario
except ImportError:
    from LocalizationOptions import get_localization_options
    from Scenario import Fault, FileMetadata, Scenario


def _check_stage_1(filename):
    try:
        scenario = Scenario(filename)
    except Exception as error:
        return filename, ["could not load: " + str(error)]

    reasons = []
    components = set(scenario.get_all_components())
    links = set()
    for link in scenario.get_all_links():
        links.add(frozenset(link))

    if len(components) < 2:
        reasons.append("fewer than two components")
    if len(links) < 2:
        reasons.append("fewer than two links")
    if len(scenario.AS) == 0:
        reasons.append("no alarms")
    if len(scenario.T.VPNs) < 2:
        reasons.append("fewer than two VPNs")
    if len(scenario.FS) == 0:
        reasons.append("no root causes")

    for alarm in scenario.AS:
        if alarm.AC not in components:
            reasons.append("alarm contains an unknown component")
            break

    for fault in scenario.FS:
        if Fault.is_link_fault(fault.FT):
            if frozenset(fault.FC) not in links:
                reasons.append("fault contains an unknown link")
                break
        elif fault.FC not in components:
            reasons.append("fault contains an unknown component")
            break

    return filename, reasons


def _check_stage_2(filename):
    try:
        scenario = Scenario(filename)
        scenario.prepare_distances()

        fault_vectors = []
        used_origins = set()
        for fault in scenario.FS:
            if Fault.is_link_fault(fault.FT):
                origins = fault.FC
            else:
                origins = [fault.FC]

            for origin in origins:
                if origin not in used_origins:
                    used_origins.add(origin)
                    fault_vectors.append(scenario.get_distances_to_alarms(origin))

        for alarm in scenario.AS:
            reachable = False
            for vector in fault_vectors:
                if vector[alarm.AC] != math.inf:
                    reachable = True
                    break
            if not reachable:
                return filename, ["an alarm is unreachable from every fault"]

        return filename, []
    except Exception as error:
        return filename, ["reachability failed: " + str(error)]


def _check_stage_3(filename):
    scenario = Scenario(filename)
    fault_types = []
    for fault in scenario.FS:
        fault_types.append(fault.FT)

    if 1 not in fault_types:
        return filename, []

    rf_marginal_components = set()
    for alarm in scenario.AS:
        if alarm.AT == "rf_marginal":
            rf_marginal_components.add(alarm.AC)

    if len(rf_marginal_components) == 0:
        return filename, ["no rf_marginal alarm"]

    for fault in scenario.FS:
        if fault.FT != 1:
            continue
        if Fault.is_link_fault(fault.FT):
            origins = fault.FC
        else:
            origins = [fault.FC]
        for origin in origins:
            if origin not in rf_marginal_components:
                return filename, ["type-1 fault without rf_marginal alarm"]

    return filename, []


def _check_stage_4(filename):
    scenario = Scenario(filename)
    graph = scenario.T.G
    backbone_alarms = 0

    for alarm in scenario.AS:
        vpn_neighbors = 0
        for neighbor in graph.E.get(alarm.AC, {}):
            if len(graph.E[alarm.AC][neighbor]) > 0:
                vpn_neighbors += 1
        if vpn_neighbors >= 2:
            backbone_alarms += 1

    if backbone_alarms > 1:
        return filename, []
    return filename, ["fewer than two alarms on VPN backbone nodes"]


def _check_stage_5(filename):
    scenario = Scenario(filename)
    vpn_links = set()

    for vpn in scenario.get_topology().get_vpns():
        for index in range(len(vpn) - 1):
            vpn_links.add(frozenset([vpn[index], vpn[index + 1]]))

    for fault in scenario.FS:
        if Fault.is_link_fault(fault.FT):
            faulty_link = frozenset(fault.FC)
            if faulty_link not in vpn_links:
                return filename, [
                    "faulty link " + str(fault.FC) + " is not traversed by any VPN"
                ]

    return filename, []




class FilesFilterer:
    """Filters scenario files through the original phases and VPN fault validation."""

    def __init__(self, directory, workers=16):
        self.directory = Path(directory)
        self.workers = workers
        if not self.directory.is_dir():
            raise NotADirectoryError(directory)

        self.stage_0_files = []
        self.stage_1_files = None
        self.stage_2_files = None
        self.stage_3_files = None
        self.stage_4_files = None
        self.stage_5_files = None
        self.rejected_files = {}

        for path in sorted(self.directory.iterdir()):
            if path.is_file():
                self.stage_0_files.append(str(path))

        self.files = list(self.stage_0_files)
        self.stages = [list(self.stage_0_files)]

    def get_files(self):
        return list(self.files)

    def get_files_by_p(self, p):
        files = []
        for filename in self.files:
            metadata = FileMetadata(filename)
            if p in metadata.get_fault_types():
                files.append(filename)
        return files

    def get_stage_files(self, stage):
        files = getattr(self, "stage_" + str(stage) + "_files")
        if files is None:
            return []
        return list(files)

    def get_rejected_files(self):
        return dict(self.rejected_files)

    def _finish_stage(self, stage, accepted_files):
        setattr(self, "stage_" + str(stage) + "_files", accepted_files)
        self.files = accepted_files
        self.stages.append(list(accepted_files))
        return self.get_files()

    def _run_stage(self, stage, check_file):
        accepted_files = []

        with ProcessPoolExecutor(
            max_workers=self.workers,
            initializer=Scenario.initialize_runtime,
            initargs=(
                Scenario.get_alarm_filterer(),
                get_localization_options(),
            ),
        ) as executor:
            futures = []
            for filename in self.files:
                futures.append(executor.submit(check_file, filename))

            progress = tqdm(
                as_completed(futures),
                total=len(futures),
                desc="Filtering stage " + str(stage),
            )
            for future in progress:
                filename, reasons = future.result()
                if len(reasons) == 0:
                    accepted_files.append(filename)
                else:
                    self.rejected_files[filename] = reasons

        accepted_files.sort()
        return self._finish_stage(stage, accepted_files)

    def stage_1_filtering(self):
        """Reject files missing the basic scenario structures."""
        return self._run_stage(1, _check_stage_1)

    def stage_2_filtering(self):
        """Reject scenarios with alarms unreachable from every fault."""
        return self._run_stage(2, _check_stage_2)

    def stage_3_filtering(self):
        """Apply the original rf_marginal assumption to type-1 faults."""
        return self._run_stage(3, _check_stage_3)

    def stage_4_filtering(self):
        """Keep scenarios with at least two alarms on VPN backbone nodes."""
        return self._run_stage(4, _check_stage_4)

    def stage_5_filtering(self):
        """Reject faulty links that are not traversed by any VPN."""
        return self._run_stage(5, _check_stage_5)


FileFilterer = FilesFilterer
