class Topology:
    """A topology containing a graph and its VPN paths."""

    def __init__(self, G, VPNs):
        self.G = G
        self.VPNs = [list(vpn) for vpn in VPNs]

    def prepare_distances(self, alarms):
        self.G.prepare_distances(alarms)

    def get_distances_to_alarms(self, node):
        return self.G.get_distances_to_alarms(node)

    def get_shortest_paths_to_alarms(self, node):
        return self.G.get_shortest_paths_to_alarms(node)

    def get_distance_vector(self, node):
        return self.G.get_distance_vector(node)

    def get_shortest_path_vector(self, node):
        return self.G.get_shortest_path_vector(node)

    def get_all_components(self):
        return self.G.get_all_components()

    def get_all_links(self):
        return self.G.get_all_links()

    def get_graph(self):
        return self.G

    def get_vpns(self):
        return [list(vpn) for vpn in self.VPNs]
