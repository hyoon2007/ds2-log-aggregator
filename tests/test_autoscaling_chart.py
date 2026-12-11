"""Verify chart defaults and reject scale-in without an archive safety hook."""

from copy import deepcopy
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy/charts/aggregator"


def render(values):
    return subprocess.run(["helm", "template", "collector", str(CHART), "--kube-version", "1.36.4", "-f", "-"],
                          input=yaml.safe_dump(values), text=True, capture_output=True)


def autoscaling_values():
    return {"serviceType": "ClusterIP", "autoscaling": {"enabled": True, "keda": {
        "enabled": True, "serverAddress": "http://prometheus.monitoring.svc:9090",
        "posts": {"query": "vector(0)", "threshold": 1.5},
        "compressedBytes": {"query": "vector(0)", "threshold": 2000}}}}


def safe_values():
    values = autoscaling_values()
    values["safeScaleDown"] = {"enabled": True, "maxCollectors": 3, "readerSecret": "archive-reader",
                               "image": "registry.example.test/collector-drain:validation"}
    values["autoscaling"]["keda"]["scaleDown"] = {"enabled": True}
    return values


class TestAutoscalingChart(unittest.TestCase):
    def resources(self, values):
        result = render(values)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}

    def test_fixed_profile_and_scale_up_only(self):
        fixed = self.resources({})
        self.assertNotIn("ScaledObject", fixed)
        self.assertEqual(fixed["StatefulSet"]["spec"]["replicas"], 2)
        scaler = self.resources(autoscaling_values())["ScaledObject"]["spec"]
        self.assertEqual(scaler["scaleTargetRef"]["apiVersion"], "apps/v1")
        self.assertEqual(scaler["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]["scaleDown"],
                         {"selectPolicy": "Disabled"})

    def test_scale_down_uses_kruise_and_both_fail_closed_triggers(self):
        resources = self.resources(safe_values())
        spec = resources["ScaledObject"]["spec"]
        self.assertEqual(spec["scaleTargetRef"]["apiVersion"], "apps.kruise.io/v1beta1")
        self.assertNotIn("replicas", resources["StatefulSet"]["spec"])
        self.assertTrue(resources["StatefulSet"]["spec"]["lifecycle"]["preDelete"]["markPodNotReady"])
        self.assertEqual(spec["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]["scaleDown"],
                         {"stabilizationWindowSeconds": 1800,
                          "policies": [{"type": "Pods", "value": 1, "periodSeconds": 180}]})
        self.assertEqual({t["name"] for t in spec["triggers"]}, {"posts", "compressed-bytes"})
        self.assertTrue(all(t["metadata"]["ignoreNullValues"] == "false" for t in spec["triggers"]))

    def test_invalid_scale_down_profiles_fail_render(self):
        cases = (
            ("requires the collector archive safety hook", lambda v: v.pop("safeScaleDown")),
            ("permitted ordinals", lambda v: v["autoscaling"]["keda"].update(maxReplicas=4)),
            ("at least minReplicas", lambda v: v["autoscaling"]["keda"].update(minReplicas=4)),
            ("threshold", lambda v: v["autoscaling"]["keda"]["posts"].update(threshold=0)),
        )
        values = safe_values()
        for message, modify in cases:
            with self.subTest(message=message):
                invalid = deepcopy(values)
                modify(invalid)
                result = render(invalid)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
