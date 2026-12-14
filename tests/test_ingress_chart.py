"""Check that staging, cutover and isolation preserve the Service contract."""
import copy
from hashlib import sha256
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

    def test_external_upstream_preserves_the_public_service_and_adopts_only_matching_config(self):
        default = documents(*PROXY, "--set", "ingressProxy.routeTraffic=true")
        settings = (*PROXY, "--set", "ingressProxy.routeTraffic=true,ingressProxy.upstream.port=443",
                    "--set-string", "ingressProxy.upstream.serviceName=archive-collector")
        docs = documents(*settings)
        service = ("Service", "aggregator")
        deployment = ("Deployment", "aggregator-ingress")
        self.assertEqual(docs[service], default[service])
        self.assertEqual(docs[("ConfigMap", "aggregator-ingress")], default[("ConfigMap", "aggregator-ingress")])
        template = docs[deployment]["spec"]["template"]
        mount = next(volume["configMap"]["name"] for volume in template["spec"]["volumes"] if volume["name"] == "config")
        config = docs[("ConfigMap", mount)]
        nginx = config["data"]["nginx.conf"]
        checksum = sha256(nginx.encode()).hexdigest()
        self.assertTrue(config["immutable"])
        self.assertIn("proxy_pass https://archive-collector.default.svc.cluster.local:443;", nginx)
        self.assertIn("proxy_ssl_verify on;", nginx)
        self.assertEqual(template["metadata"]["annotations"]["checksum/config"], checksum)
        adoption = ("--set-string", "ingressProxy.upstream.adoptConfigMap.name=previous-ingress-config," +
                    f"ingressProxy.upstream.adoptConfigMap.sha256={checksum}")
        adopted = documents(*settings, *adoption)
        self.assertEqual(adopted[("ConfigMap", "previous-ingress-config")]["data"], config["data"])
        self.assertNotIn(("ConfigMap", mount), adopted)
        changed = documents(*settings, *adoption, "--set", "ingressProxy.upstream.port=8443")
        self.assertNotIn(("ConfigMap", "previous-ingress-config"), changed)
        self.assertNotIn(("ConfigMap", mount), changed)

    def test_external_upstream_requires_a_service_name_and_a_valid_port(self):
        for settings in (
            ("--set", "ingressProxy.upstream.port=443"),
            ("--set", "ingressProxy.upstream.serviceName=archive-collector,ingressProxy.upstream.port=0"),
            ("--set", "ingressProxy.upstream.serviceName=archive.example.invalid,ingressProxy.upstream.port=443"),
        ):
            with self.subTest(settings=settings):
                self.assertNotEqual(render(*PROXY, *settings).returncode, 0)


if __name__ == "__main__":
    unittest.main()
