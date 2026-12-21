import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import installation_workflow as workflow
from acme import messages
from certificates import CertificateOrder, NewCertificateRequestRequired
import terminal
import toolchain


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        account = patch.dict(os.environ, {}, clear=False)
        account.start()
        self.addCleanup(account.stop)
        self.project = self.base / "collector"
        self.installation = workflow.Installation(self.project, ROOT, self.base / "tools", lambda _: None)
        self.inputs = dict(region="jp-osa", namespace="collector", cluster_label="collector", host="logs.example.com",
                           cluster_mode="new", bucket_mode="new", bucket="ds2-logs", endpoint="jp-tyo-1.linodeobjects.com",
                           admin_cidrs="8.8.8.8/32", version="1.37", worker_type="g6-standard-4",
                           LINODE_TOKEN="install-api-token", DS2_USERNAME="ds2", DS2_PASSWORD="first pass", access_key="old")
        self.installation.save(self.inputs)

    def test_setup_keeps_two_user_input_files_and_does_not_store_secrets_in_settings(self):
        self.assertEqual({p.name for p in self.project.iterdir()}, {".runtime", ".env", "installation.json"})
        self.assertNotIn("install-api-token", self.installation.settings_path.read_text())
        self.assertNotIn("first pass", self.installation.settings_path.read_text())
        self.assertNotIn("access_key", self.installation.env_path.read_text())
        self.assertFalse(self.installation.state.get("resources"))

    def test_plan_needs_an_approval_for_unchanged_inputs(self):
        setup = self.installation
        setup.set_step("approve", fingerprint="the previously approved revision")
        with patch.object(setup, "environment") as env:
            with self.assertRaisesRegex(ValueError, "Settings have changed"):
                setup.approve()
        env.assert_not_called()

    def test_two_user_files_generate_the_shared_installer_inputs(self):
        setup = self.installation
        account = {"euuid": "12345678-9012-4abc-8def123456789012", "company": "Example"}
        calls = {"account": account, "regions/jp-osa": {"id": "jp-osa", "capabilities": ["Kubernetes"]},
                 "regions/jp-tyo": {"id": "jp-tyo", "capabilities": ["Object Storage"]}}
        endpoints = [{"region": "jp-tyo", "s3_endpoint": "jp-tyo-1.linodeobjects.com"}]
        api = MagicMock(side_effect=lambda route: calls[route])
        with patch.object(workflow, "tools", return_value=self.base), patch.dict(setup.commands, api=api), \
             patch.dict(setup.scope, api=api, api_all=MagicMock(return_value=endpoints), run=MagicMock()):
            env = setup.environment()
        self.assertEqual(env.conn["ingest_host"], "logs.example.com")
        self.assertEqual(env.target["bucket_region"], "jp-tyo")
        self.assertFalse(env.certificate["enabled"])
        self.assertEqual(env.state_path.parent.parent.parent, setup.engine)

    def test_new_storage_key_is_issued_only_for_exact_bucket_and_saved_for_resume(self):
        setup = self.installation
        env = MagicMock()
        env.target = {"bucket": "ds2-logs", "bucket_region": "jp-tyo"}
        grants = [{"bucket_name": "ds2-logs", "region": "jp-tyo", "permissions": "read_write"}]
        with patch.object(setup, "environment", return_value=env), patch.object(setup, "advance"), \
             patch.dict(setup.commands, api=MagicMock(return_value={"limited": True, "bucket_access": grants,
                       "access_key": "new-access", "secret_key": "private-key", "id": 88})):
            with self.assertRaisesRegex(ValueError, "does not issue a key"):
                setup.issue_key()
            setup.commands["api"].assert_not_called()
            setup.set_step("storage")
            setup.issue_key()
            setup.commands["api"].assert_called_once_with("object-storage/keys", {"label": "ds2-collector", "bucket_access": grants}, method="POST")
        resumed = workflow.Installation(self.project, ROOT, self.base / "tools", lambda _: None)
        resumed.load_env()
        self.assertEqual(resumed.state["step"], "expose")
        self.assertEqual(resumed.credentials["secret_key"], "private-key")

    def test_provision_existing_resources_requires_file_and_reuses_it(self):
        setup = self.installation
        fields = dict(self.inputs, cluster_mode="existing", existing_id="1234", bucket_mode="existing",
                      access_key="existing-access", secret_key="existing-secret")
        setup.save(dict(fields, kubeconfig="current-context: customer\n"))
        env = MagicMock()
        env.target = {"existing_cluster_id": 1234}
        env.conn = {"namespace": "collector"}
        env.release = "aggregator"
        env.find_resource.return_value = None
        env.kubejson.return_value = {"spec": {"type": "LoadBalancer"}, "status": {"loadBalancer": {"ingress": [{"ip": "203.0.113.3"}]}}}
        setup.set_step("prepare")
        with patch.object(setup, "environment", return_value=env):
            setup.advance()
        env.prepare_kubeconfig.assert_called_once_with(setup.private / "supplied-kubeconfig")
        self.assertEqual(setup.state["a_record"], {"host": "logs.example.com", "value": "203.0.113.3"})

    def test_dns_record_is_checked_before_certificate_terms(self):
        setup = self.installation
        setup.set_step("a", a_record={"host": "logs.example.com", "value": "203.0.113.3"})
        with patch.object(workflow.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("203.0.113.4", 443))]):
            setup.advance()
        self.assertEqual(setup.state["step"], "a")
        with patch.object(workflow.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("203.0.113.3", 443))]):
            setup.advance()
        self.assertEqual(setup.state["step"], "terms")

    def test_tls_and_test_reports_hold_completion_until_storage_matches(self):
        setup = self.installation
        setup.set_step("txt")
        env = MagicMock()
        env.work = self.base / "env-work"
        env.values = {"path": "/ds2"}
        archive = MagicMock()
        archive.reconcile.side_effect = [{"passed": False}, {"passed": True}]
        def send(folder, *_, parallel_requests):
            self.assertEqual(parallel_requests, 4)
            folder.mkdir(parents=True)
            (folder / "expected.json").touch()
            (folder / "responses.jsonl").touch()
        archive.send.side_effect = send
        with patch.object(workflow, "CertificateOrder") as order, patch.object(setup, "environment", return_value=env), \
             patch.object(setup, "install_certificate"), patch.dict(setup.commands, archive=archive):
            order.return_value.finish.return_value = False
            setup.advance()
            env.deploy.assert_not_called()
            order.return_value.finish.return_value = True
            setup.credentials.update(access_key="read-write", secret_key="secret")
            setup.advance()
            env.deploy.assert_called_once()
            self.assertEqual(setup.state["step"], "test")
            first_run = setup.state["run_id"]
            setup.advance()
            self.assertEqual(setup.state["run_id"], first_run)
            self.assertEqual(setup.state["step"], "done")
            archive.send.assert_called_once()

    def test_manual_txt_polls_dns_before_answering_the_ca(self):
        order = CertificateOrder(self.base / "acme")
        order.order_path.write_text("saved order")
        challenge = MagicMock(typ="dns-01", status=messages.STATUS_PENDING)
        challenge.chall.validation_domain_name.return_value = "_acme-challenge.logs.example.com"
        challenge.chall.validation.return_value = "expected-value"
        auth = SimpleNamespace(body=SimpleNamespace(status=messages.STATUS_PENDING, challenges=[challenge],
                                                    identifier=SimpleNamespace(value="logs.example.com")))
        resource = MagicMock(authorizations=[auth])
        resource.update.return_value = resource
        acme = MagicMock()
        acme.poll.return_value = (auth, None)
        acme.poll_and_finalize.return_value.fullchain_pem = "certificate"
        with patch.object(order, "acme_client", return_value=acme), \
             patch("certificates.messages.OrderResource.json_loads", return_value=resource), \
             patch("certificates.dns.resolver.resolve", side_effect=[[SimpleNamespace(strings=[b"other"])],
                                                                    [SimpleNamespace(strings=[b"expected-value"])]]):
            self.assertFalse(order.finish())
            acme.answer_challenge.assert_not_called()
            self.assertTrue(order.finish())
            acme.answer_challenge.assert_called_once()
        self.assertEqual(order.chain_path.read_text(), "certificate")

    def test_failed_txt_challenge_offers_to_restart_the_certificate_order(self):
        setup = MagicMock()
        setup.state = {"step": "txt"}
        setup.start_certificate.side_effect = lambda **_: setup.state.update(step="done")
        with patch.object(terminal, "wait_dns", side_effect=NewCertificateRequestRequired("TXT verification failed.")), \
             patch.object(terminal, "confirm", return_value=True) as confirm, \
             patch.object(terminal, "show_report"), patch("builtins.print"):
            terminal.guide(setup)
        confirm.assert_called_once_with("Request a new TXT record value?")
        setup.start_certificate.assert_called_once_with(restart=True)

    def test_tool_downloads_select_matching_os_and_architecture(self):
        for system, machine, target in (("Darwin", "arm64", "darwin-arm64"), ("Darwin", "x86_64", "darwin-amd64"),
                                         ("Linux", "aarch64", "linux-arm64"), ("Linux", "x86_64", "linux-amd64")):
            def response(url, *_):
                self.assertIn(target.replace("-", "_") if "terraform_" in url else
                              target.replace("-", "/") if url.endswith("/kubectl") else target, url)
                if url.endswith("/kubectl"):
                    return b"kubectl"
                payload = io.BytesIO()
                if url.endswith(".zip"):
                    with zipfile.ZipFile(payload, "w") as archive:
                        archive.writestr("terraform", b"terraform")
                else:
                    with tarfile.open(fileobj=payload, mode="w:gz") as archive:
                        member = tarfile.TarInfo(f"{target}/helm")
                        member.size = 4
                        archive.addfile(member, io.BytesIO(b"helm"))
                return payload.getvalue()
            with self.subTest(system=system, machine=machine), patch.object(toolchain.platform, "system", return_value=system), \
                 patch.object(toolchain.platform, "machine", return_value=machine), \
                 patch.object(toolchain, "checked_download", side_effect=response):
                folder = toolchain.tools(self.base / "tools", "1.37", lambda _: None)
                self.assertEqual({path.name for path in folder.iterdir()}, {"kubectl", "helm", "terraform"})
