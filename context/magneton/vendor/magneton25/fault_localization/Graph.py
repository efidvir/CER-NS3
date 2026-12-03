import math
from collections import deque


class Graph:
    """A VPN-aware graph based on the original Graph2 implementation."""

    def __init__(self, VPNs, components=None, links=None):
        self.V = {}
        self.E = {}
        self.VPNs = [list(vpn) for vpn in VPNs]
        self.distances = None
        self.alarms = set()
        self.alarm_components = []
        self._state_alarms = None
        self._state_graph = {}
        self._component_states = {}

        if components is None:
            components = []
            seen_components = set()
            for vpn in self.VPNs:
                for component in vpn:
                    if component not in seen_components:
                        seen_components.add(component)
                        components.append(component)

        if links is None:
            links = []
            seen_links = set()
            for vpn in self.VPNs:
                for index in range(len(vpn) - 1):
                    link = (vpn[index], vpn[index + 1])
                    link_key = frozenset(link)
                    if link_key not in seen_links:
                        seen_links.add(link_key)
                        links.append(link)

        for component in components:
            self.V[component] = True
            self.E[component] = {}

        self.links = []
        for link in links:
            first = link[0]
            second = link[1]
            self.links.append((first, second))
            self.E[first][second] = []
            self.E[second][first] = []

        for vpn_number in range(len(self.VPNs)):
            vpn = self.VPNs[vpn_number]
            color = "vpn" + str(vpn_number + 1)

            for index in range(len(vpn) - 1):
                first = vpn[index]
                second = vpn[index + 1]

                if first in self.E and second in self.E[first]:
                    if color not in self.E[first][second]:
                        self.E[first][second].append(color)
                        self.E[second][first].append(color)

    def prepare_distances(self, alarms):
        """Prepare one complete vector per distinct alarm component."""

        new_alarms = set()
        alarm_components = []
        for alarm in alarms:
            if hasattr(alarm, "AC"):
                component = alarm.AC
            else:
                component = alarm
            if component not in new_alarms:
                new_alarms.add(component)
                alarm_components.append(component)

        if self.distances is not None and new_alarms == self.alarms:
            return

        self.alarms = new_alarms
        self.alarm_components = alarm_components
        self.distances = {}
        for component in self.alarm_components:
            self.distances[component] = self._calculate_vectors(component)

    def _calculate_vectors(self, start):
        alarm_key = frozenset(self.alarms)

        if alarm_key != self._state_alarms:
            self._state_alarms = alarm_key
            self._state_graph = {}
            self._component_states = {}

            for component in self.V:
                self._component_states[component] = []

            for first in self.E:
                for second in self.E[first]:
                    for vpn in self.E[first][second]:
                        if first in self.alarms:
                            first_state = (first, None)
                        else:
                            first_state = (first, vpn)

                        if second in self.alarms:
                            second_state = (second, None)
                        else:
                            second_state = (second, vpn)

                        if first_state not in self._state_graph:
                            self._state_graph[first_state] = []
                            self._component_states[first].append(first_state)

                        if second_state not in self._state_graph:
                            self._state_graph[second_state] = []
                            self._component_states[second].append(second_state)

                        self._state_graph[first_state].append(second_state)

        distances = {}
        for component in self.V:
            distances[component] = {
                "distance": math.inf,
                "shortest path": [],
            }

        # An alarm can name an id that is not a graph node (device 0 in some
        # P-06 cells). That alarm has no distance and must not abort training.
        if start not in self._component_states:
            return distances

        distances[start] = {"distance": 0, "shortest path": [start]}

        queue = deque()
        visited = set()
        parents = {}

        for state in self._component_states[start]:
            queue.append((state, 0))
            visited.add(state)
            parents[state] = None

        while queue:
            state, current_distance = queue.popleft()

            for next_state in self._state_graph.get(state, []):
                if next_state in visited:
                    continue

                visited.add(next_state)
                parents[next_state] = state
                new_distance = current_distance + 1
                queue.append((next_state, new_distance))

                component = next_state[0]
                if new_distance < distances[component]["distance"]:
                    path = []
                    path_state = next_state
                    while path_state is not None:
                        path.append(path_state[0])
                        path_state = parents[path_state]
                    path.reverse()

                    distances[component] = {
                        "distance": new_distance,
                        "shortest path": path,
                    }

        return distances

    def get_distances_to_alarms(self, node):
        if self.distances is None:
            raise RuntimeError("Call prepare_distances before requesting distances")

        alarm_distances = {}
        for alarm in self.alarm_components:
            saved_distance = self.distances[alarm][node]
            alarm_distances[alarm] = saved_distance["distance"]
        return alarm_distances

    def get_shortest_paths_to_alarms(self, node):
        if self.distances is None:
            raise RuntimeError("Call prepare_distances before requesting paths")

        alarm_paths = {}
        for alarm in self.alarm_components:
            saved_path = self.distances[alarm][node]["shortest path"]
            alarm_paths[alarm] = list(reversed(saved_path))
        return alarm_paths

    def get_distance_vector(self, node):
        if self.distances is None:
            raise RuntimeError("Call prepare_distances before requesting a vector")
        if node not in self.distances:
            self.distances[node] = self._calculate_vectors(node)

        # extract only the distances from the results
        result_vector = {}
        for other_node in self.distances[node]:
            result_vector[other_node] = self.distances[node][other_node]["distance"]
        return result_vector

    def get_shortest_path_vector(self, node):
        if self.distances is None:
            raise RuntimeError("Call prepare_distances before requesting a vector")
        if node not in self.distances:
            self.distances[node] = self._calculate_vectors(node)

        # extract only the shortest paths from the results
        result_vector = {}
        for other_node in self.distances[node]:
            saved_path = self.distances[node][other_node]["shortest path"]
            result_vector[other_node] = list(saved_path)
        return result_vector

    def get_all_components(self):
        return list(self.V.keys())

    def get_all_links(self):
        return list(self.links)


class HopGraph(Graph):
    """A graph whose distances use every physical link as one hop."""

    def _calculate_vectors(self, start):
        distances = {}
        for component in self.V:
            distances[component] = {
                "distance": math.inf,
                "shortest path": [],
            }
        if start not in self.V:
            return distances

        distances[start] = {
            "distance": 0,
            "shortest path": [start],
        }
        queue = deque([start])

        while queue:
            current = queue.popleft()
            current_distance = distances[current]["distance"]
            current_path = distances[current]["shortest path"]

            for neighbor in self.E[current]:
                if distances[neighbor]["distance"] != math.inf:
                    continue
                distances[neighbor] = {
                    "distance": current_distance + 1,
                    "shortest path": current_path + [neighbor],
                }
                queue.append(neighbor)

        return distances
