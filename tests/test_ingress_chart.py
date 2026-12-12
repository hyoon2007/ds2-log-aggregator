"""Check that staging, cutover and isolation preserve the Service contract."""
import copy
import os
from pathlib import Path
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy/charts/aggregator"
VALUES = ROOT / "deploy/values/customer-fixed.yaml"
PROXY = ["--set", "ingressProxy.enabled=true", "--set-string",
         "ingressProxy.upstreamServerName=logs.proxy.test"]


def render(*settings):
    result = subprocess.run(["helm", "template", "aggregator", str(CHART), "--kube-version", "1.36.0",
                             "-f", str(VALUES), "--set", "certificate.enabled=false", *settings],
                            env=dict(os.environ, KUBECONFIG=os.devnull),
                            text=True, capture_output=True)
    return result


def documents(*settings):
    manifest = render(*settings)
    if manifest.returncode:
        raise AssertionError(manifest.stderr)
    return {(item["kind"], item["metadata"]["name"]): item
            for item in yaml.safe_load_all(manifest.stdout)}


class ProxyTemplates(unittest.TestCase):
    def test_stage_and_cutover_keep_loadbalancer_configuration(self):
        service = ("Service", "aggregator")
        direct = documents()
        staged = documents(*PROXY)
        cutover = documents(*PROXY, "--set", "ingressProxy.routeTraffic=true")
        self.assertEqual(direct[service], staged[service])
        self.assertNotIn(("Deployment", "aggregator-ingress"), direct)
        self.assertIn(("Deployment", "aggregator-ingress"), staged)
        expected = copy.deepcopy(direct[service])
        expected["spec"]["selector"]["app.kubernetes.io/instance"] = "aggregator-ingress"
        self.assertEqual(expected, cutover[service])
        self.assertEqual(cutover[("Service", "aggregator-vector")]["spec"]["selector"], direct[service]["spec"]["selector"])
        self.assertEqual(direct[("StatefulSet", "aggregator")], cutover[("StatefulSet", "aggregator")])

    def test_isolated_service_and_backend_independent_proxy_readiness(self):
        docs = documents(*PROXY, "--set", "ingressProxy.routeTraffic=true,serviceType=ClusterIP")
        ingress = docs[("Service", "aggregator")]
        self.assertEqual(ingress["spec"]["type"], "ClusterIP")
        self.assertNotIn("nodePort", ingress["spec"]["ports"][0])
        self.assertNotIn("annotations", ingress["metadata"])
        proxy = docs[("Deployment", "aggregator-ingress")]["spec"]
        self.assertEqual(proxy["replicas"], 2)
        health = proxy["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]
        self.assertEqual(health, {"path": "/ready", "port": "ready"})
        nginx = docs[("ConfigMap", "aggregator-ingress")]["data"]["nginx.conf"]
        self.assertIn("location = /ready { return 200; }", nginx)
        self.assertIn("error_page 502 504 = @vector_unavailable;", nginx)
        self.assertIn("proxy_next_upstream off;", nginx)
        self.assertIn("proxy_ssl_verify on;", nginx)

    def test_cutover_requires_the_proxy_to_be_enabled(self):
        self.assertNotEqual(render("--set", "ingressProxy.routeTraffic=true").returncode, 0)


if __name__ == "__main__":
    unittest.main()
