"""Environment checks run before provider or Kubernetes mutations."""
import importlib.machinery
import importlib.util
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
loader = importlib.machinery.SourceFileLoader("commands", str(ROOT / "scripts/aggregator"))
spec = importlib.util.spec_from_loader(loader.name, loader)
commands = importlib.util.module_from_spec(spec)
loader.exec_module(commands)


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = self.root / "infra/environments/validation"
        self.directory.mkdir(parents=True)
        (self.root / "deploy/values").mkdir(parents=True)
        for name, value in (("ROOT", self.root), ("INFRA", self.root / "infra")):
            p = patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, {}, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.target = {
            "environment": "validation", "bucket": "test", "s3_endpoint": "s3.example.org",
            "account_euuid": "00000000-0000-4000-8000-000000000001",
            "existing_cluster_id": None, "existing_bucket": False,
            "region": "test", "bucket_region": "test", "kubernetes_version": "1.32",
        }
        self.conn = {"environment": "validation", "ingest_host": "ds2.example.org", "context": "c",
                     "kubeconfig": "/test/config", "namespace": "test",
                     "state_url": "https://state.example.org/aggregator-validation"}
        self.values = {"environment": "validation", "bucket": "test", "signingRegion": "test",
                       "endpoint": "https://s3.example.org"}
        self.save()

    def save(self):
        (self.directory / "terraform.local.json").write_text(json.dumps({"target": self.target}))
        (self.directory / "connection.local.json").write_text(json.dumps(self.conn))
        name = self.target["environment"]
        (self.root / f"deploy/values/{name}.local.yaml").write_text(yaml.safe_dump(self.values))

    def customer(self):
        self.directory = self.directory.parent / "customer"
        self.directory.mkdir()
        self.target["environment"] = self.values["environment"] = self.conn["environment"] = "customer"
        self.conn.update(state_url="https://state.example.org/aggregator-customer", ingest_host="Logs.Customer.Example.")
        self.values["certificate"] = {"enabled": True, "issuerRef": {"kind": "ClusterIssuer", "name": "le-dns"}}
        self.save()
        return commands.Environment("customer")

    def service(self, endpoints):
        return {"kind": "Service", "metadata": {"annotations": {
                    "meta.helm.sh/release-name": "aggregator", "meta.helm.sh/release-namespace": self.conn["namespace"]}},
                "spec": {"type": "LoadBalancer"}, "status": {"loadBalancer": {"ingress": endpoints}}}

    def test_integrated_deploy_waits_for_the_updated_collectors_before_checking_keda(self):
        env = self.customer()
        env.integrated = True
        env.values["autoscaling"]["keda"]["minReplicas"] = 2
        service = self.service([{"ip": "203.0.113.10"}])
        workloads = [
            {"metadata": {"generation": 2}, "status": {"observedGeneration": 1, "updatedReadyReplicas": 2}},
            {"metadata": {"generation": 2}, "status": {"observedGeneration": 2, "updatedReadyReplicas": 1}},
            {"metadata": {"generation": 2}, "status": {"observedGeneration": 2, "updatedReadyReplicas": 2}},
        ]
        with patch.object(env, "kubejson", side_effect=[service, *workloads]), \
             patch.object(env, "check_service_profile"), patch.object(env, "install_autoscaling_addons"), \
             patch.object(env, "prepare_certificate"), patch.object(env, "dry_run_chart"), \
             patch.object(env, "ready_endpoints", return_value={"aggregator-0", "aggregator-1"}) as endpoints, \
             patch.object(env, "verify") as verify, patch.object(commands, "run"), \
             patch.object(commands.time, "sleep") as sleep:
            env.deploy()
        self.assertEqual(sleep.call_count, 2)
        endpoints.assert_called_once_with("aggregator-vector")
        verify.assert_called_once_with(dns=True, wait_for_scaler=True)

    def test_customer_expose_creates_services_only_and_prints_the_a_record(self):
        env = self.customer()
        output = io.StringIO()
        with patch.object(env, "kubernetes_context") as context, patch.object(env, "find_resource", return_value=None), \
             patch.object(env, "kubejson", side_effect=[{}, self.service([{"ip": "203.0.113.10"}])]), \
             patch.object(commands, "run") as run, redirect_stdout(output):
            env.expose()
        context.assert_called_once_with(stage_kubeconfig=False)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][len(env.helm)], "install")
        self.assertIn("receiverEnabled=false,certificate.enabled=false", run.call_args.args[0])
        self.assertIn("DNS record  logs.customer.example.  A  203.0.113.10", output.getvalue())

    def test_customer_expose_reuses_existing_services_after_waiting_for_ip(self):
        env = self.customer()
        output = io.StringIO()
        loaded = self.service([{"ip": "2001:db8::1"}, {"ip": "203.0.113.10"}])
        for service in (self.service([]), loaded):
            with self.subTest(service=service), patch.object(env, "kubernetes_context"), \
                 patch.object(env, "find_resource", side_effect=[{"kind": "Namespace"}, service]), \
                 patch.object(env, "kubejson", side_effect=[{}, loaded]), patch.object(commands, "run") as run, \
                 redirect_stdout(output):
                env.expose()
            if service is loaded:
                run.assert_not_called()
            else:
                run.assert_called_once_with(env.kube + ["wait", "service/aggregator", "--timeout=10m",
                                                        "--for=jsonpath={.status.loadBalancer.ingress}"])
        self.assertEqual(output.getvalue().count("203.0.113.10"), 2)

    def test_managed_dns_requires_a_record_for_the_actual_load_balancer(self):
        env = self.customer()
        service = self.service([{"ip": "203.0.113.10"}])
        def lookup(host, port, **kwargs):
            ip = "203.0.113.20" if host == env.conn["ingest_host"] else host
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, port))]

        with patch.object(commands.socket, "getaddrinfo", side_effect=lookup):
            with self.assertRaisesRegex(ValueError, r"expected DNS record .* A  203\.0\.113\.10"):
                env.check_dns(service)

    def test_managed_deploy_waits_for_certificate_before_enabling_receivers(self):
        env = self.customer()
        service = self.service([{"ip": "203.0.113.10"}])
        issuer = {"spec": {"acme": {"server": commands.LETS_ENCRYPT, "solvers": [{"dns01": {"webhook": {}}}]}}}
        certificate = {"kind": "Certificate", "metadata": service["metadata"], "spec": {
            "dnsNames": [env.conn["ingest_host"]], "secretName": env.values["tlsSecret"], "issuerRef": env.issuer_ref()}}
        for fail_wait in (False, True):
            def operation(args, **kwargs):
                if fail_wait and "--for=condition=Ready" in args:
                    raise subprocess.CalledProcessError(1, args)

            with self.subTest(fail_wait=fail_wait), patch.object(env, "check_dns"), \
                 patch.object(env, "kubejson", side_effect=[service, issuer, certificate]), \
                 patch.object(env, "find_resource", side_effect=[None, None]), patch.object(commands, "get", return_value=""), \
                 patch.object(env, "dry_run_chart") as dry_run, patch.object(env, "check_secret") as secret, \
                 patch.object(env, "verify") as verify, patch.object(commands, "run", side_effect=operation) as run:
                if fail_wait:
                    with self.assertRaises(subprocess.CalledProcessError):
                        env.deploy()
                    verify.assert_not_called()
                    secret.assert_not_called()
                else:
                    env.deploy()
                    verify.assert_called_once_with(dns=True, wait_for_scaler=False)
                    secret.assert_called_once_with(env.values["tlsSecret"], {"tls.crt", "tls.key"})
            calls = [call.args[0] for call in run.call_args_list]
            self.assertIn("receiverEnabled=false", calls[1])
            self.assertIn("--for=condition=Ready", calls[2])
            self.assertEqual(dry_run.call_count, 1 if fail_wait else 2)
            if not fail_wait:
                self.assertIn("receiverEnabled=true", calls[3])

    def test_managed_deploy_retry_never_disables_running_receivers(self):
        env = self.customer()
        service = self.service([{"ip": "203.0.113.10"}])
        issuer = {"spec": {"acme": {"server": commands.LETS_ENCRYPT, "solvers": [{"dns01": {"webhook": {}}}]}}}
        certificate = {"kind": "Certificate", "metadata": service["metadata"], "spec": {
            "dnsNames": [env.conn["ingest_host"]], "secretName": env.values["tlsSecret"], "issuerRef": env.issuer_ref()}}
        with patch.object(env, "check_dns"), patch.object(env, "kubejson", side_effect=[service, issuer, certificate]), \
             patch.object(env, "find_resource", side_effect=[certificate, {"kind": "StatefulSet"}]), \
             patch.object(env, "dry_run_chart") as dry_run, patch.object(env, "check_secret"), \
             patch.object(env, "verify"), patch.object(commands, "run") as run:
            env.deploy()
        dry_run.assert_called_once()
        self.assertFalse(any("receiverEnabled=false" in call.args[0] for call in run.call_args_list))

    def test_wrong_values_and_state(self):
        self.values["environment"] = "customer"
        self.save()
        with self.assertRaisesRegex(ValueError, "wrong values environment"):
            commands.Environment("validation")
        self.values["environment"] = "validation"
        self.conn["state_url"] = self.conn["state_url"].replace("-validation", "-customer")
        self.save()
        with self.assertRaisesRegex(ValueError, "state URL"):
            commands.Environment("validation")

    def test_wrong_token(self):
        with patch.object(commands, "api", return_value={"euuid": "wrong"}) as api:
            with self.assertRaisesRegex(ValueError, "wrong Linode account"):
                commands.Environment("validation").preflight()
            api.assert_called_once_with("account")

    def test_local_backend_receipt_uses_the_environment_state_path(self):
        self.conn.pop("state_url")
        self.conn.update(state_backend="local", ingest_host="")
        self.save()
        env = commands.Environment("validation")
        path = self.root / "validation.tfplan"
        path.write_bytes(b"test plan")
        self.assertEqual(env.stamp(path)["state"], str(self.root / ".runtime/validation/terraform.tfstate"))
        self.assertEqual(env.tf_root, self.root / ".runtime/validation/terraform-root")

    def test_shared_firewall_rejects_public_inbound(self):
        env = commands.Environment("validation")
        env.conn["firewall_label"] = "example-ingress-firewall"
        env.target["worker_firewall_id"] = env.values["nodeBalancerFirewallId"] = 42
        firewall = {"label": "example-ingress-firewall", "status": "enabled"}
        for cidr, family in (("0.0.0.0/0", "ipv4"), ("::/0", "ipv6")):
            with self.subTest(cidr=cidr), patch.object(commands, "api", side_effect=[
                    firewall, {"inbound_policy": "DROP", "inbound": [
                        {"action": "ACCEPT", "addresses": {family: [cidr]}}
                    ]}]) as api:
                with self.assertRaisesRegex(ValueError, "accepting all"):
                    env.firewall()
                self.assertEqual(api.call_count, 2)

    def test_shared_firewall_allows_only_named_icmp_exception(self):
        env = commands.Environment("validation")
        env.conn.update(firewall_label="example-ingress-firewall", public_icmp_rule="accept-ICMP")
        env.target["worker_firewall_id"] = env.values["nodeBalancerFirewallId"] = 42
        firewall = {"label": "example-ingress-firewall", "status": "enabled"}
        rule = {"label": "accept-ICMP", "action": "ACCEPT", "protocol": "ICMP", "ports": None,
                "addresses": {"ipv4": ["0.0.0.0/0"], "ipv6": ["::/0"]}}
        with patch.object(commands, "api", side_effect=[
                firewall, {"inbound_policy": "DROP", "inbound": [rule]}]):
            env.firewall()
        with patch.object(commands, "api", side_effect=[
                firewall, {"inbound_policy": "DROP", "inbound": [dict(rule, protocol="TCP")]}]):
            with self.assertRaisesRegex(ValueError, "accepting all"):
                env.firewall()

    def test_manual_nodebalancer_firewall_requires_live_attachment_and_no_annotation(self):
        self.conn.update(firewall_label="ds2-collector-firewall", worker_firewall_after_create_id=42,
                         nodebalancer_firewall_manual=True)
        self.values["nodeBalancerTags"] = ["example-tag"]
        self.save()
        env = commands.Environment("validation")
        firewall = {"id": 42, "label": "ds2-collector-firewall", "status": "enabled"}
        with patch.object(commands, "api", side_effect=[firewall, {"inbound_policy": "DROP", "inbound": []}]):
            env.firewall()
        env.values["nodeBalancerFirewallId"] = 42
        with self.assertRaisesRegex(ValueError, "no Service firewall ID"):
            env.firewall()
        service = {"metadata": {}, "status": {"loadBalancer": {"ingress": [{"ip": "192.0.2.5"}]}}}
        nodebalancer = {"id": 123, "ipv4": "192.0.2.5", "region": "test", "tags": ["example-tag"]}
        with patch.object(commands, "api_all", return_value=[dict(nodebalancer, tags=[])]):
            with self.assertRaisesRegex(ValueError, "NodeBalancer is missing configured tags"):
                env.verify_nodebalancer_firewall(service)
        with patch.object(commands, "api_all", side_effect=[[nodebalancer], []]):
            with self.assertRaisesRegex(ValueError, "NodeBalancer firewall differs"):
                env.verify_nodebalancer_firewall(service)
        with patch.object(commands, "api_all", side_effect=[[nodebalancer], [firewall]]):
            env.verify_nodebalancer_firewall(service)
        service["metadata"]["annotations"] = {commands.FIREWALL_ANNOTATION: "42"}
        with self.assertRaisesRegex(ValueError, "remove the Service firewall annotation"):
            env.verify_nodebalancer_firewall(service)

    def test_manual_nodebalancer_firewall_can_be_verified_independently(self):
        env = self.customer()
        env.conn["nodebalancer_firewall_manual_id"] = 42
        self.assertTrue(env.manual_nodebalancer_firewall())
        self.assertEqual(env.nodebalancer_firewall_id(), 42)
        service = self.service([{"ip": "203.0.113.10"}])
        nodebalancer = {"id": 123, "ipv4": "203.0.113.10", "region": "test"}
        with patch.object(commands, "api_all", side_effect=[[nodebalancer], [{"id": 42}]]):
            env.verify_nodebalancer_firewall(service)

    def test_foreign_context(self):
        env = commands.Environment("validation")
        with patch.object(env, "init"), patch.object(env, "cluster"), patch.object(commands, "get",
             side_effect=["123", "https://foreign.example.org"]), patch.object(commands, "api_all",
             return_value=[{"endpoint": "https://lke.example.org"}]), patch.object(env, "kubejson") as kube:
            with self.assertRaisesRegex(ValueError, "API server differs"):
                env.bootstrap()
            kube.assert_not_called()

    def test_validation_worker_protection_rejects_another_cluster_before_writing(self):
        env = commands.Environment("validation")
        env.conn["worker_firewall_after_create_id"] = 42
        env.target["worker_type"] = "g6-standard-4"
        pool = {"type": "g6-standard-4", "nodes": [{"instance_id": 11}, {"instance_id": 12}]}
        with patch.object(commands, "api_all", return_value=[pool]), patch.object(
                commands, "api", return_value={"lke_cluster_id": 99, "region": "test"}) as api:
            with self.assertRaisesRegex(ValueError, "worker differs"):
                env.worker_protection(123, configure=True)
            api.assert_called_once_with("linode/instances/11")

    def test_changed_plan(self):
        env = commands.Environment("validation")
        path = self.root / "validation.tfplan"
        path.write_bytes(b"test plan")
        path.with_suffix(".receipt.json").write_text(json.dumps(env.stamp(path)))
        path.write_bytes(b"different plan")
        with patch.object(env, "init") as init:
            with self.assertRaisesRegex(ValueError, "saved plan"):
                env.apply(path)
            init.assert_not_called()


if __name__ == "__main__":
    unittest.main()
