import contextlib
import io
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/charts/aggregator/files"))
import firewall_sync


def node(instance, ip):
    return {"metadata": {"name": f"worker-{instance}"}, "spec": {"providerID": f"linode://{instance}"},
            "status": {"addresses": [{"type": "InternalIP", "address": ip}]}}


class LinodeFixture:
    def __init__(self):
        self.members = [10, 11]
        self.instances = {10: {"id": 10, "lke_cluster_id": 1}, 11: {"id": 11, "lke_cluster_id": 1},
                          12: {"id": 12, "lke_cluster_id": 1, "interface_generation": "linode"},
                          13: {"id": 13, "lke_cluster_id": 2}}
        self.attachments = {}
        self.writes = []

    def __call__(self, path, *, method="GET", payload=None):
        if method == "POST" and path == "networking/firewalls/42/devices":
            self.writes.append((payload["type"], payload["id"]))
            self.attachments[payload["type"], payload["id"]] = 42
            return {}
        if path == "account":
            return {"euuid": "12345678-9012-4abc-8def123456789012"}
        if path == "networking/firewalls/42":
            return {"id": 42, "status": "enabled"}
        if path == "lke/clusters/1/pools/5":
            return {"id": 5, "nodes": [{"instance_id": i} for i in self.members]}
        parts = path.split("/")
        assert parts[:2] == ["linode", "instances"], path
        instance = int(parts[2])
        if len(parts) == 3:
            return self.instances[instance]
        if parts[3:] == ["interfaces"]:
            return {"interfaces": [{"id": 120, "public": {}}, {"id": 121, "vlan": {}}]}
        assert parts[-1] == "firewalls?page=1", path
        kind_id = ("linode_interface", int(parts[4])) if parts[3] == "interfaces" else ("linode", instance)
        attachment = self.attachments.get(kind_id)
        return {"data": [{"id": attachment}] if attachment else [], "pages": 1}


class FirewallSyncTests(unittest.TestCase):
    def reconcile(self, linode, nodes, account="12345678-9012-4abc-8def-123456789012"):
        with contextlib.redirect_stdout(io.StringIO()):
            return firewall_sync.reconcile(linode, lambda path: {"items": nodes}, account, 42, 1, 5)

    def test_initial_scale_out_replacement_and_idempotence(self):
        linode = LinodeFixture()
        initial = [node(10, "10.0.0.10"), node(11, "10.0.0.11")]
        proven = self.reconcile(linode, initial)
        self.assertEqual(proven, {"worker-10": ["10.0.0.10"], "worker-11": ["10.0.0.11"]})
        self.assertEqual(self.reconcile(linode, initial), proven)
        self.assertEqual(linode.writes, [("linode", 10), ("linode", 11)])

        linode.members.append(12)
        scaled = initial + [node(12, "10.0.0.12"), node(13, "10.0.0.13")]
        self.assertEqual(set(self.reconcile(linode, scaled)), {"worker-10", "worker-11", "worker-12"})
        self.assertEqual(linode.writes[-1], ("linode_interface", 120))

        linode.members.remove(10)
        linode.members.append(14)
        linode.instances[14] = {"id": 14, "lke_cluster_id": 1}
        self.assertEqual(set(self.reconcile(linode, scaled + [node(14, "10.0.0.14")])),
                         {"worker-11", "worker-12", "worker-14"})
        self.assertEqual(linode.writes[-1], ("linode", 14))

    def test_foreign_account_and_worker_firewall_are_preserved(self):
        linode = LinodeFixture()
        linode.members.append(13)
        linode.attachments["linode", 10] = 99
        nodes = [node(10, "10.0.0.10"), node(11, "10.0.0.11"), node(13, "10.0.0.13")]
        with self.assertRaisesRegex(ValueError, "different Linode account"):
            self.reconcile(linode, nodes, account="12345678-9012-4abc-8def-123456789013")
        self.assertEqual(linode.writes, [])
        self.assertEqual(set(self.reconcile(linode, nodes)), {"worker-11"})
        self.assertEqual(linode.writes, [("linode", 11)])
        self.assertEqual(linode.attachments["linode", 10], 99)

    def test_unconfirmed_attachment_is_not_published(self):
        linode = LinodeFixture()
        linode.members = [10]

        def lagged_api(path, **options):
            if path.endswith("firewalls?page=1"):
                return {"data": [], "pages": 1}
            return linode(path, **options)

        self.assertEqual(self.reconcile(lagged_api, [node(10, "10.0.0.10")]), {})
        self.assertEqual(linode.writes, [("linode", 10)])
