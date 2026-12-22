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


def render(*settings, values=VALUES):
    result = subprocess.run(["helm", "template", "aggregator", str(CHART), "--kube-version", "1.36.0",
                             "-f", str(values), "--set", "certificate.enabled=false", *settings],
                            env=dict(os.environ, KUBECONFIG=os.devnull),
                            text=True, capture_output=True)
    return result


def documents(*settings, values=VALUES):
    manifest = render(*settings, values=values)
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

    def test_checkpoint_http_keeps_the_public_https_service_and_limits_backend_access(self):
        common = (*PROXY, "--set", "serviceType=ClusterIP,ingressProxy.routeTraffic=true,"
                  "safeScaleDown.enabled=true,safeScaleDown.mode=checkpoint,"
                  "safeScaleDown.image=registry.example.test/collector-drain:validation")
        https = documents(*common)
        http = documents(*common, "--set", "ingressProxy.upstreamProtocol=http,ingressProxy.additionalProxyRelease=public")
        self.assertEqual(http[("Service", "aggregator")], https[("Service", "aggregator")])
        nginx = http[("ConfigMap", "aggregator-ingress")]["data"]["nginx.conf"]
        self.assertIn("listen 8443 ssl;", nginx)
        self.assertIn("proxy_pass http://aggregator-vector:8443;", nginx)
        self.assertNotIn("proxy_ssl_", nginx)
        vector = http[("Service", "aggregator-vector")]["spec"]
        self.assertEqual(vector["type"], "ClusterIP")
        self.assertEqual(vector["ports"][0], {"name": "http", "port": 8443, "targetPort": "http", "appProtocol": "http"})
        sts = http[("StatefulSet", "aggregator")]["spec"]
        drain = next(c for c in sts["template"]["spec"]["containers"] if c["name"] == "drain")
        env = {item["name"]: item.get("value") for item in drain["env"]}
        self.assertEqual((env["DS2_INTAKE_PROTOCOL"], env["DS2_MAX_INFLIGHT"], env["DS2_INTAKE_BACKLOG"]),
                         ("http", "0", "128"))
        self.assertEqual(drain["readinessProbe"]["httpGet"]["path"], "/ready-http")
        self.assertNotIn("tls", {mount["name"] for mount in drain["volumeMounts"]})
        policy = http[("NetworkPolicy", "aggregator-intake")]["spec"]
        rule = policy["ingress"][0]
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8443}])
        self.assertEqual([item["podSelector"]["matchLabels"]["app.kubernetes.io/instance"] for item in rule["from"]],
                         ["aggregator-ingress", "public-ingress"])

    def test_integrated_customer_defaults_to_public_https_and_restricted_internal_http(self):
        docs = documents(*PROXY, values=ROOT / "deploy/values/customer.yaml")
        public = docs[("Service", "aggregator")]["spec"]
        self.assertEqual(public["ports"][0]["port"], 443)
        self.assertEqual(public["ports"][0]["targetPort"], "https")
        nginx = docs[("Deployment", "aggregator-ingress")]["spec"]["template"]
        self.assertTrue(public["selector"].items() <= nginx["metadata"]["labels"].items())
        config = docs[("ConfigMap", "aggregator-ingress")]["data"]["nginx.conf"]
        self.assertIn("listen 8443 ssl;", config)
        self.assertIn("upstream collector_http {", config)
        self.assertIn("server aggregator-vector:8443;", config)
        self.assertIn("keepalive 128 local;", config)
        self.assertIn("keepalive_timeout 8s;", config)
        self.assertIn("proxy_pass http://collector_http;", config)
        self.assertIn("proxy_next_upstream off;", config)
        self.assertEqual(nginx["spec"]["containers"][0]["resources"]["limits"]["cpu"], "500m")
        vector = docs[("Service", "aggregator-vector")]["spec"]
        self.assertEqual(vector["type"], "ClusterIP")
        self.assertEqual(vector["ports"][0]["targetPort"], "http")
        collectors = docs[("StatefulSet", "aggregator")]["spec"]["template"]
        drain = next(c for c in collectors["spec"]["containers"] if c["name"] == "drain")
        self.assertIn({"name": "DS2_INTAKE_PROTOCOL", "value": "http"}, drain["env"])
        self.assertIn({"name": "DS2_INTAKE_BACKLOG", "value": "256"}, drain["env"])
        self.assertEqual(drain["resources"]["limits"]["cpu"], "1500m")
        policy = docs[("NetworkPolicy", "aggregator-intake")]["spec"]
        instance = "app.kubernetes.io/instance"
        self.assertEqual(policy["podSelector"]["matchLabels"], {instance: collectors["metadata"]["labels"][instance]})
        intake_rules = [rule for rule in policy["ingress"]
                        if {"protocol": "TCP", "port": 8443} in rule["ports"]]
        self.assertEqual(intake_rules, [{"ports": [{"protocol": "TCP", "port": 8443}],
                                        "from": [{"podSelector": {"matchLabels": {
                                            instance: nginx["metadata"]["labels"][instance]}}}]}])

    def test_proxy_can_point_to_a_separate_http_release_while_its_collector_keeps_tls(self):
        settings = (*PROXY,"--set","ingressProxy.routeTraffic=true")
        original = documents(*settings)
        updated = documents(*settings,"--set","ingressProxy.upstream.serviceName=stream-collectors,"
                            "ingressProxy.upstream.port=8443,ingressProxy.upstream.protocol=http")
        for key in (("Service", "aggregator"), ("StatefulSet", "aggregator")):
            self.assertEqual(original[key],updated[key])
        deployment = updated[("Deployment","aggregator-ingress")]["spec"]["template"]["spec"]
        config_name = next(v["configMap"]["name"] for v in deployment["volumes"] if v["name"] == "config")
        nginx = updated[("ConfigMap",config_name)]["data"]["nginx.conf"]
        self.assertIn("proxy_pass http://stream-collectors.default.svc.cluster.local:8443;", nginx)

    def test_connection_pool_follows_the_selected_upstream_protocol(self):
        settings = (*PROXY, "--set", "ingressProxy.routeTraffic=true,ingressProxy.upstreamKeepaliveConnections=128,"
                    "ingressProxy.upstream.serviceName=stream-collectors,ingressProxy.upstream.port=8443")
        for protocol in ("http", "https"):
            with self.subTest(protocol=protocol):
                docs = documents(*settings, "--set", f"ingressProxy.upstream.protocol={protocol}")
                deployment = docs[("Deployment", "aggregator-ingress")]["spec"]["template"]["spec"]
                config_name = next(v["configMap"]["name"] for v in deployment["volumes"] if v["name"] == "config")
                config = docs[("ConfigMap", config_name)]["data"]["nginx.conf"]
                if protocol == "http":
                    self.assertIn("server stream-collectors.default.svc.cluster.local:8443;", config)
                    self.assertIn("proxy_pass http://collector_http;", config)
                else:
                    self.assertIn("proxy_pass https://stream-collectors.default.svc.cluster.local:8443;", config)
                    self.assertIn("proxy_ssl_verify on;", config)
                self.assertEqual("keepalive 128 local;" in config, protocol == "http")

    def test_http_intake_cannot_replace_a_direct_tls_listener(self):
        result = render(*PROXY,"--set","ingressProxy.upstreamProtocol=http")
        self.assertNotEqual(result.returncode,0)
        self.assertIn("HTTP collector intake requires checkpoint mode and routing through the HTTPS ingress proxy",result.stderr)


if __name__ == "__main__":
    unittest.main()
