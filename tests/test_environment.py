"""Environment checks run before provider or Kubernetes mutations."""
import importlib.machinery
import importlib.util
import base64
from contextlib import redirect_stderr, redirect_stdout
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
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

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

    def test_cluster_id_rejects_quoted_null(self):
        self.target["existing_cluster_id"] = "null"
        self.save()
        with self.assertRaisesRegex(ValueError, "existing_cluster_id must be JSON null without quotes"):
            commands.Environment("validation")

    def test_installation_uses_explicit_windows_executable_paths(self):
        tools = self.root / "Windows tools"
        with patch.object(commands, "os", wraps=os) as windows:
            windows.name = "nt"
            env = commands.Environment("validation", tool_directory=tools)
        for argv, name in ((env.tf, "terraform.exe"), (env.helm, "helm.exe"), (env.kube, "kubectl.exe")):
            self.assertEqual(argv[0], str(tools / name))

    def downloaded_kubeconfig(self, server):
        return yaml.safe_dump({
            "current-context": "downloaded",
            "contexts": [{"name": "downloaded", "context": {"cluster": "target"}}],
            "clusters": [{"name": "target", "cluster": {"server": server}}],
        })

    def test_prepare_kubeconfig_imports_existing_cluster_file_with_read_only_api(self):
        destination = self.root / ".runtime/validation/kubeconfig"
        self.conn["kubeconfig"] = ".runtime/validation/kubeconfig"
        self.target["existing_cluster_id"] = 123
        self.save()
        environment = commands.Environment("validation")
        source = self.root / "downloaded config.yaml"
        server = "https://target.api.example:6443"
        source.write_text(self.downloaded_kubeconfig(server))
        original = source.read_bytes()
        with patch.object(environment, "applied_cluster_id", return_value="123"), \
             patch.object(environment, "cluster_api_endpoints", return_value={server}), \
             patch.object(commands, "api") as api:
            with self.assertRaisesRegex(ValueError, "pass --source"):
                environment.prepare_kubeconfig()
            self.assertFalse(destination.exists())
            environment.prepare_kubeconfig(source)
            environment.prepare_kubeconfig(source)
            api.assert_not_called()
        output = yaml.safe_load(destination.read_bytes())
        self.assertEqual(output["current-context"], "c")
        self.assertEqual(output["contexts"][0]["name"], "c")
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(environment.kube[2], str(destination))
        self.assertEqual(environment.helm[2], str(destination))
        stored = destination.read_bytes()
        with patch.object(environment, "applied_cluster_id", return_value="123"), \
             patch.object(environment, "cluster_api_endpoints", return_value={"https://other.example"}):
            with self.assertRaisesRegex(ValueError, "does not point to the selected LKE API server"):
                environment.prepare_kubeconfig(source)
        self.assertEqual(destination.read_bytes(), stored)

    def test_prepare_kubeconfig_downloads_and_retries_for_new_cluster(self):
        self.conn.pop("kubeconfig")
        self.save()
        environment = commands.Environment("validation")
        server = "https://target.api.example:6443"
        payload = base64.b64encode(self.downloaded_kubeconfig(server).encode()).decode()
        not_ready = HTTPError("https://api.linode.com", 404, "Not ready", None, None)
        with patch.object(environment, "applied_cluster_id", return_value="123"), \
             patch.object(environment, "cluster_api_endpoints", return_value={server}), \
             patch.object(commands, "api", side_effect=[not_ready, {"kubeconfig": payload}]) as api, \
             patch.object(commands.time, "sleep") as sleep, redirect_stderr(io.StringIO()):
            environment.prepare_kubeconfig()
        self.assertEqual([args.args for args in api.call_args_list], [("lke/clusters/123/kubeconfig",)] * 2)
        sleep.assert_called_once()
        destination = self.root / ".runtime/validation/kubeconfig"
        self.assertEqual(yaml.safe_load(destination.read_bytes())["current-context"], "c")
        if os.name != "nt":
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def test_prepare_kubeconfig_does_not_retry_on_permission_error(self):
        self.conn.pop("kubeconfig")
        self.save()
        environment = commands.Environment("validation")
        denied = HTTPError("https://api.linode.com", 403, "Forbidden", None, None)
        with patch.object(environment, "applied_cluster_id", return_value="123"), \
             patch.object(environment, "cluster_api_endpoints", return_value={"https://target.api.example:6443"}), \
             patch.object(commands, "api", side_effect=denied), \
             patch.object(commands.time, "sleep") as sleep, redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "LKE Read/Write token"):
                environment.prepare_kubeconfig()
        sleep.assert_not_called()
        self.assertFalse(environment.kubeconfig_path.exists())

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

    def test_only_the_customer_package_defaults_to_customer(self):
        customer = self.directory.parent / "customer"
        customer.mkdir()
        (customer / "connection.example.json").touch()

        with patch.object(commands.os, "umask"), patch.object(commands, "Environment") as environment, \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for args in (["preflight"], ["preflight", "--env", "customer"],
                         ["aggregator", "preflight"], ["aggregator", "preflight", "--env", "customer"]):
                with patch.object(sys, "argv", args):
                    self.assertEqual(commands.main(), 0)
                environment.assert_called_once_with("customer")
                environment.reset_mock()
            with patch.object(sys, "argv", ["preflight", "--env", "unknown"]):
                with self.assertRaises(SystemExit) as invalid:
                    commands.main()
                self.assertEqual(invalid.exception.code, 2)

            (self.directory / "connection.example.json").touch()
            with patch.object(sys, "argv", ["preflight"]):
                with self.assertRaises(SystemExit) as missing:
                    commands.main()
                self.assertEqual(missing.exception.code, 2)
            environment.assert_not_called()
            with patch.object(sys, "argv", ["preflight", "--env", "customer"]):
                self.assertEqual(commands.main(), 0)
            environment.assert_called_once_with("customer")

    def test_account_reads_dotenv_before_install_configuration_exists(self):
        customer = self.directory.parent / "customer"
        customer.mkdir()
        (customer / "connection.example.json").touch()
        (self.root / ".env").write_bytes(b"\xef\xbb\xbf# example\r\nLINODE_TOKEN='test-token'\r\n")
        output = io.StringIO()
        account = {"euuid": "32d97437-1130-48f5-8abc-8c23da5be666"}
        with patch.object(commands.os, "umask"), patch.object(sys, "argv", ["aggregator", "account"]), \
             patch.object(commands, "urlopen") as request, redirect_stdout(output):
            request.return_value.__enter__.return_value = io.StringIO(json.dumps(account))
            self.assertEqual(commands.main(), 0)
        request.assert_called_once()
        self.assertEqual(request.call_args.args[0].get_header("Authorization"), "Bearer test-token")
        self.assertEqual(output.getvalue().strip(), account["euuid"])

    def test_dotenv_keeps_password_literal_and_prefers_terminal_value(self):
        password = r"pass # with $(literal) and a \ backslash"
        (self.root / ".env").write_text(f'LINODE_TOKEN=file-token\nDS2_PASSWORD="{password}"\n'
                                        'S3_WRITE_SECRET_ACCESS_KEY=writer\nAWS_PROFILE=reader\n'
                                        'TF_CLI_ARGS=unapproved\n', encoding="utf-8")
        os.environ["LINODE_TOKEN"] = "terminal-token"
        commands.load_credentials("customer", "smoke")
        self.assertEqual(os.environ, {"LINODE_TOKEN": "terminal-token", "DS2_PASSWORD": password,
                                      "AWS_PROFILE": "reader"})

    def test_storage_target_reaches_helm_and_saved_terraform_plan(self):
        os.environ.update(bucket_name="customer-archive", endpoint="https://jp-tyo-1.linodeobjects.com/",
                          access_key="fixture-access", secret_key="fixture-secret")
        self.values["signingRegion"] = "example"
        env = self.customer()
        plan_target = {}

        def api(route):
            if route == "account":
                return {"euuid": self.target["account_euuid"]}
            return {"id": route.split("/")[-1], "capabilities": ["Kubernetes", "Object Storage"]}

        def run(argv, **_kwargs):
            if "plan" in argv:
                varfile = next(arg.removeprefix("-var-file=") for arg in argv if arg.startswith("-var-file="))
                plan_target.update(commands.read(Path(varfile))["target"])
                self.assertNotIn("fixture-secret", Path(varfile).read_text())
                filename = next(arg.removeprefix("-out=") for arg in argv if arg.startswith("-out="))
                Path(filename).write_bytes(b"plan")

        with patch.object(commands, "api", side_effect=api), patch.object(commands, "api_all") as api_all, \
             patch.object(env, "init"), patch.object(commands, "run", side_effect=run) as calls, \
             redirect_stdout(io.StringIO()):
            api_all.return_value = [{"region": "jp-tyo-3", "s3_endpoint": "jp-tyo-1.linodeobjects.com"}]
            env.preflight()
            env.plan()
        api_all.assert_called_once_with("object-storage/endpoints")
        self.assertEqual(plan_target, env.target)
        self.assertEqual((plan_target["bucket"], plan_target["bucket_region"], plan_target["s3_endpoint"]),
                         ("customer-archive", "jp-tyo-3", "jp-tyo-1.linodeobjects.com"))
        helm = calls.call_args_list[0].args[0]
        for override in ("bucket=customer-archive", "endpoint=https://jp-tyo-1.linodeobjects.com",
                         "signingRegion=us-east-1"):
            self.assertIn(override, helm)
        self.assertEqual(commands.read(env.varfile)["target"]["bucket"], "test")
        receipt, = env.work.glob("*.receipt.json")
        self.assertEqual(commands.read(receipt)["target"], plan_target)

    def test_existing_bucket_uses_its_own_endpoint_and_region(self):
        os.environ.update(bucket_name="customer-archive", endpoint="customer-archive.jp-osa-1.linodeobjects.com")
        self.target["existing_bucket"] = True
        env = self.customer()
        with patch.object(commands, "api") as api, patch.object(commands, "api_all") as api_all, \
             patch.object(env, "bucket"), patch.object(commands, "run"):
            api.side_effect = [{"euuid": self.target["account_euuid"]},
                               {"id": "test", "capabilities": ["Kubernetes"]},
                               {"id": "jp-osa", "capabilities": ["Object Storage"]}]
            api_all.return_value = [
                {"label": "another-bucket", "region": "jp-tyo-3", "s3_endpoint": "jp-tyo-1.linodeobjects.com"},
                {"label": "customer-archive", "region": "jp-osa", "s3_endpoint": "jp-osa-1.linodeobjects.com"},
            ]
            env.preflight()
        api_all.assert_called_once_with("object-storage/buckets")
        self.assertEqual(env.target["bucket_region"], "jp-osa")
        self.assertEqual(env.values["endpoint"], "https://jp-osa-1.linodeobjects.com")

    def test_storage_endpoint_rejects_another_bucket_or_non_linode_host(self):
        for endpoint in ("https://unrelated.example.net", "https://other.jp-osa-1.linodeobjects.com",
                         "https://jp-osa-1.linodeobjects.com:8443", "https://jp-osa-1.linodeobjects.com/path"):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, "set endpoint"):
                commands.object_storage_host(endpoint, "customer-archive")

    def test_new_storage_keys_are_used_for_secret_and_archive_reads(self):
        env = self.customer()
        (self.directory / "connection.example.json").touch()
        (self.root / ".env").write_text("bucket_name=customer-archive\nendpoint=jp-osa-1.linodeobjects.com\n"
                                        "access_key=fixture-access\nsecret_key=fixture-secret\n"
                                        "DS2_USERNAME=test-user\nDS2_PASSWORD=test-password\n", encoding="utf-8")
        os.environ.update(AWS_PROFILE="unrelated-aws-profile", AWS_ACCESS_KEY_ID="unrelated-access",
                          AWS_SECRET_ACCESS_KEY="unrelated-secret")
        commands.load_credentials("customer", "register-secrets")
        env = commands.Environment("customer")
        with patch.object(env, "kubernetes_context"), patch.object(env, "kubejson"), \
             patch.object(commands, "get", return_value=""), patch.object(commands, "run") as run:
            env.register_secrets()
        manifests = [json.loads(call.kwargs["input"]) for call in run.call_args_list]
        self.assertEqual(base64.b64decode(manifests[1]["data"]["access_key"]), b"fixture-access")
        self.assertEqual(base64.b64decode(manifests[1]["data"]["secret_key"]), b"fixture-secret")
        with patch.object(commands.os, "umask"), patch.object(sys, "argv", ["reconcile", "--run-id", "example-run"]), \
             patch.object(commands, "Environment", return_value=env), patch.object(env, "preflight"), \
             patch.object(env, "bucket"), patch.object(commands.archive, "reconcile", return_value={"passed": True}) as reconcile, \
             redirect_stdout(io.StringIO()):
            self.assertEqual(commands.main(), 0)
        client = reconcile.call_args.args[2]
        url = client.generate_presigned_url("get_object", Params={"Bucket": "customer-archive", "Key": "one.log.gz"})
        self.assertEqual(client.meta.endpoint_url, "https://jp-osa-1.linodeobjects.com")
        self.assertTrue(parse_qs(urlsplit(url).query)["X-Amz-Credential"][0].startswith("fixture-access/"))

    def test_register_secrets_validates_all_new_values_and_preserves_existing_secret(self):
        env = self.customer()
        basic = env.values["basicSecret"]
        writer = env.values["s3Secret"]
        os.environ["S3_WRITE_ACCESS_KEY_ID"] = "write-key"
        with patch.object(env, "kubernetes_context") as context, patch.object(env, "kubejson"), \
             patch.object(env, "check_secret") as check_secret, patch.object(commands, "get") as get, \
             patch.object(commands, "run") as run, redirect_stdout(io.StringIO()):
            get.side_effect = [f"secret/{basic}", ""]
            with self.assertRaisesRegex(ValueError, "S3_WRITE_SECRET_ACCESS_KEY"):
                env.register_secrets()
            run.assert_not_called()
            context.assert_called_once()
            check_secret.assert_called_once_with(basic, {"username", "password"})
            get.side_effect = [f"secret/{basic}", ""]
            os.environ["S3_WRITE_SECRET_ACCESS_KEY"] = "test-write-secret"
            env.register_secrets()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], env.kube + ["create", "-f", "-"])
        manifest = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(manifest["metadata"], {"name": writer, "namespace": env.conn["namespace"]})
        self.assertEqual({k: base64.b64decode(v).decode() for k, v in manifest["data"].items()},
                         {"access_key": "write-key", "secret_key": "test-write-secret"})

    def test_local_backend_points_at_source_module_without_a_symlink(self):
        self.conn.update(state_backend="local", state_url=None)
        self.save()
        infra = self.root / "infra"
        (infra / "main.tf").write_text('module "aggregator" {\n  source = "./modules/linode-aggregator"\n}\n')
        (infra / ".terraform.lock.hcl").touch()
        (infra / "modules/linode-aggregator").mkdir(parents=True)
        env = commands.Environment("validation")
        with patch.object(commands, "run") as run:
            env.init()
        override = (env.tf_root / "backend_override.tf").read_text()
        self.assertIn('source = "../../../infra/modules/linode-aggregator"', override)
        self.assertFalse((env.tf_root / "modules").exists())
        self.assertIn(f"-backend-config=path={env.state_path}", run.call_args.args[0])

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
            response = {"items": [{"spec": {"dnsName": env.conn["ingest_host"]}, "status": {"reason": "DNS provider permission denied"}}]} if fail_wait else certificate
            def operation(args, **kwargs):
                if fail_wait and "--for=condition=Ready" in args:
                    raise subprocess.CalledProcessError(1, args)

            with self.subTest(fail_wait=fail_wait), patch.object(env, "check_dns"), \
                 patch.object(env, "kubejson", side_effect=[service, issuer, response]), \
                 patch.object(env, "find_resource", side_effect=[None, None]), patch.object(commands, "get", return_value=""), \
                 patch.object(env, "dry_run_chart") as dry_run, patch.object(env, "check_secret") as secret, \
                 patch.object(env, "verify") as verify, patch.object(commands, "run", side_effect=operation) as run:
                if fail_wait:
                    with self.assertRaisesRegex(ValueError, "DNS provider permission denied"):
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

    def test_shared_firewall_allows_multiple_approved_public_icmp_rules(self):
        env = commands.Environment("validation")
        env.conn["public_icmp_rules"] = ["ping-v4", "ping-v6"]
        firewall = {"label": "example-ingress-firewall", "status": "enabled"}
        ipv4 = {"label": "ping-v4", "action": "ACCEPT", "protocol": "ICMP", "ports": None,
                "addresses": {"ipv4": ["0.0.0.0/0"]}}
        ipv6 = dict(ipv4, label="ping-v6", addresses={"ipv6": ["::/0"]})
        rules = {"inbound_policy": "DROP", "inbound": [ipv4, ipv6]}
        with patch.object(commands, "api", side_effect=[firewall, rules]):
            self.assertEqual(env.check_firewall(42), [ipv4, ipv6])

        cases = (([ipv4, dict(ipv6, protocol="TCP", ports="443")], "ping-v6 | TCP | ports: 443"),
                 ([ipv4, dict(ipv6, protocol="UDP", ports="53")], "ping-v6 | UDP | ports: 53"),
                 ([dict(ipv4, protocol="TCP", ports="443", addresses={"ipv4": ["0.0.0.0/1", "128.0.0.0/1"]}), ipv6],
                  "ping-v4 | TCP | ports: 443"),
                 ([ipv4, dict(ipv6, protocol="ALL")], "ping-v6 | ALL"),
                 ([ipv4, dict(ipv6, label="different")], "different | ICMP"),
                 ([ipv4, dict(ipv6, label="ping-v4")], "ping-v4 | ICMP"))
        for changed, expected in cases:
            with self.subTest(expected=expected), patch.object(commands, "api", side_effect=[
                    firewall, dict(rules, inbound=changed)]):
                with self.assertRaises(ValueError) as error:
                    env.check_firewall(42)
                self.assertIn(expected, str(error.exception))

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

    def test_automatic_firewall_requires_an_explicit_nodeport_before_api_calls(self):
        env = self.customer()
        env.cloud_firewall_id = 42
        for node_port in (None, "30443", 443):
            env.values["nodePort"] = node_port
            with self.subTest(node_port=node_port), patch.object(commands, "api") as api:
                with self.assertRaisesRegex(ValueError, r"set nodePort.*deploy/values/customer\.local\.yaml"):
                    env.preflight()
                api.assert_not_called()

    def test_automatic_firewall_preflight_checks_nodeport_sources_and_rule_order(self):
        env = self.customer()
        env.cloud_firewall_id = 42
        os.environ.update(LINODE_TOKEN="install-token", LINODE_FIREWALL_TOKEN="firewall-token")
        allowed = {"action": "ACCEPT", "protocol": "TCP", "ports": "30443", "addresses": {"ipv4": ["192.168.255.0/24"]}}
        public_https = dict(allowed, ports="443", addresses={"ipv4": ["203.0.113.0/24"]})
        deny = dict(allowed, action="DROP", protocol="ALL", ports=None, addresses={"ipv4": ["192.168.255.0/25"]})
        left = dict(allowed, protocol="6", ports="443, 30440-30445", addresses={"ipv4": ["192.168.255.0/25"]})
        right = dict(allowed, addresses={"ipv4": ["192.168.255.128/25"]})
        cases = (
            ("automatically assigned port", 32266, [public_https, allowed], False),
            ("allowed from another source", 30443, [dict(allowed, addresses=public_https["addresses"])], False),
            ("UDP only", 30443, [dict(allowed, protocol="UDP")], False),
            ("earlier rule drops part of the backend range", 30443, [deny, allowed], False),
            ("explicit allow takes precedence", 30443, [allowed, deny], True),
            ("port range and combined source coverage", 30443, [left, right], True),
        )
        for name, node_port, inbound, accepted in cases:
            env.values["nodePort"] = node_port
            responses = {"account": {"euuid": env.target["account_euuid"]},
                         "networking/firewalls/42": {"status": "enabled"},
                         "networking/firewalls/42/rules": {"inbound_policy": "DROP", "inbound": inbound},
                         "regions/test": {"id": "test", "capabilities": ["Kubernetes", "Object Storage"]}}
            with self.subTest(name=name), patch.object(commands, "api", side_effect=lambda path, **_: responses[path]), \
                 patch.object(commands, "run") as run:
                if accepted:
                    env.preflight()
                    run.assert_called_once()
                else:
                    with self.assertRaisesRegex(ValueError, f"firewall 42 does not allow TCP {node_port}"):
                        env.preflight()
                    run.assert_not_called()

    def test_automatic_nodebalancer_firewall_uses_api_after_ip_allocation(self):
        env = self.customer()
        env.cloud_firewall_id = 42
        service = self.service([{"ip": "203.0.113.10"}])
        nodebalancer = {"id": 123, "ipv4": "203.0.113.10", "region": "test"}
        with patch.object(commands, "api_all", side_effect=[[nodebalancer], [], [{"id": 42}]]), \
             patch.object(commands, "api") as api:
            env.verify_nodebalancer_firewall(service, attach=True)
        api.assert_called_once_with("networking/firewalls/42/devices", {"type": "nodebalancer", "id": 123},
                                    method="POST", token_name="LINODE_FIREWALL_TOKEN")
        with patch.object(commands, "api_all", side_effect=[[nodebalancer], [{"id": 99}]]), \
             patch.object(commands, "api") as api:
            with self.assertRaisesRegex(ValueError, "an existing firewall was preserved"):
                env.verify_nodebalancer_firewall(service, attach=True)
        api.assert_not_called()

    def test_automatic_firewall_pool_uses_lke_instance_ids_without_pool_labels(self):
        env = self.customer()
        env.cloud_firewall_id = 42
        env.target["worker_type"] = "g6-standard-4"
        env.target["account_euuid"] = "12345678-9012-4abc-8def123456789012"
        pool = {"id": 93, "type": "g6-standard-4", "nodes": [{"instance_id": 11}, {"instance_id": 12}]}
        nodes = [{"metadata": {"labels": {"kubernetes.io/arch": "amd64",
                                         "node.kubernetes.io/instance-type": "g6-standard-4"}},
                  "spec": {"providerID": f"linode://{i}"}} for i in (11, 12)]
        env.select_firewall_pool(90, [pool], nodes)
        self.assertIn("firewallSync.id=42,firewallSync.clusterId=90,firewallSync.poolId=93", env.chart_options())
        self.assertIn("firewallSync.account=12345678-9012-4abc-8def-123456789012", env.chart_options())
        self.assertFalse(any("nodeBalancerFirewallId" in arg for arg in env.chart_options()))
        pool["nodes"].pop()
        with self.assertRaisesRegex(ValueError, "must select a single LKE pool"):
            env.select_firewall_pool(90, [pool], nodes)

    def test_verify_selects_firewall_pool_in_fresh_environment(self):
        env = self.customer()
        env.cloud_firewall_id = 42
        env.target["worker_type"] = "g6-standard-4"
        pool = {"id": 93, "type": "g6-standard-4", "nodes": [{"instance_id": 11}]}
        node = {"metadata": {"labels": {"kubernetes.io/arch": "amd64",
                                        "node.kubernetes.io/instance-type": "g6-standard-4"}},
                "spec": {"providerID": "linode://11"}}
        with patch.object(env, "kubernetes_context", return_value=90), \
             patch.object(commands, "api_all", return_value=iter([pool])) as pools, \
             patch.object(env, "kubejson", side_effect=[{"items": [node]}, {"data": {"live": "config"}}]), \
             patch.object(commands, "get", return_value="data: {}") as template:
            with self.assertRaisesRegex(ValueError, "live Vector config differs"):
                env.verify()
        pools.assert_called_once_with("lke/clusters/90/pools")
        self.assertEqual(env.firewall_pool, (90, 93))
        self.assertIn("firewallSync.id=42,firewallSync.clusterId=90,firewallSync.poolId=93",
                      template.call_args.args[0])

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
