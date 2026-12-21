"""Resumable desktop installation using the shared customer deployment commands."""

import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

from certificates import CertificateOrder
import managed_tls
from toolchain import KUBECTL, tools
import yaml


ENV_FIELDS = ("LINODE_TOKEN", "LINODE_FIREWALL_TOKEN", "DS2_USERNAME", "DS2_PASSWORD", "access_key", "secret_key", "DNS_API_TOKEN")
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,50}[a-z0-9])?")
DNS_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
KUBE_NAME = re.compile(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?")


def expect(condition, reason):
    if not condition:
        raise ValueError(reason)


def atomic_write(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as output:
        staged = Path(output.name)
        output.write(text)
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def scoped_key(bucket, region, label):
    return {"label": label, "bucket_access": [{"bucket_name": bucket, "region": region, "permissions": "read_write"}]}


def project_path(base, name):
    expect(DNS_LABEL.fullmatch(name), "Use lowercase letters, digits, and hyphens for the installation name.")
    root = base / name
    expect(not root.is_symlink() and root.resolve().parent == base.resolve(), "Unable to open the installation directory.")
    return root


def address_published(record):
    try:
        answers = socket.getaddrinfo(record["host"], 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    return {answer[4][0] for answer in answers} == {record["value"]}


def read_linode(token, path):
    expect(re.fullmatch(r"[A-Za-z0-9._-]+", token), "Check the Linode API token.")
    request = Request(f"https://api.linode.com/v4/{path}", headers={"Authorization": "Bearer " + token})
    with urlopen(request, timeout=12) as response:
        return json.load(response)


def inventory(token):
    def entries(path):
        try:
            page = 1
            while True:
                result = read_linode(token, f"{path}?page={page}")
                yield from result["data"]
                if page >= result["pages"]:
                    return
                page += 1
        except HTTPError as error:
            if error.code not in (401, 403):
                raise
    account = read_linode(token, "account")
    return {"account": account.get("company") or account["euuid"],
            "regions": [{"id": r["id"], "label": r.get("label", r["id"])} for r in entries("regions") if "Kubernetes" in r["capabilities"]],
            "clusters": [{key: r[key] for key in ("id", "label", "region", "k8s_version")} for r in entries("lke/clusters")],
            "buckets": [{key: r.get(key) for key in ("label", "region", "s3_endpoint")} for r in entries("object-storage/buckets")],
            "endpoints": sorted({r["s3_endpoint"] for r in entries("object-storage/endpoints") if r.get("s3_endpoint")})}


class Installation:
    def __init__(self, root, source, tool_cache, notify):
        self.root = root
        self.source = source
        self.tool_cache = tool_cache
        self.notify = notify
        self.private = root / ".runtime"
        self.private.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.settings_path = root / "installation.json"
        self.env_path = root / ".env"
        self.state_path = self.private / "progress.json"
        self.engine = self.private / "engine"
        self.engine.mkdir(mode=0o700, exist_ok=True)
        self.state = read_json(self.state_path, {"step": "inputs"})
        self.settings = read_json(self.settings_path, {})
        self.credentials = {}
        scripts = str(source / "scripts")
        sys.path.insert(0, scripts)
        try:
            self.commands = runpy.run_path(str(Path(scripts) / "aggregator"))
        finally:
            sys.path.remove(scripts)
        self.scope = self.commands["Environment"].__init__.__globals__
        self.scope.update(ROOT=self.root, INFRA=self.engine / "infra", CHART=source / "deploy/charts/aggregator",
                          run=self.run)

    def set_step(self, step, **details):
        self.state.update(step=step, **details)
        atomic_write(self.state_path, json.dumps(self.state, ensure_ascii=False, indent=2))

    def load_env(self):
        fields = ENV_FIELDS + ("bucket_name", "endpoint")
        for field in fields:
            os.environ.pop(field, None)
        root = self.scope["ROOT"]
        self.scope["ROOT"] = self.root
        try:
            self.commands["load_credentials"]("customer", "smoke")
        finally:
            self.scope["ROOT"] = root
        self.credentials = {key: os.environ[key] for key in ENV_FIELDS if os.environ.get(key)}

    def redacted(self, text):
        for value in sorted(self.credentials.values(), key=len, reverse=True):
            text = text.replace(value, "[REDACTED]").replace(base64.b64encode(value.encode()).decode(), "[REDACTED]")
        return text

    def run(self, argv, **kwargs):
        capture = kwargs.pop("stdout", None) == subprocess.PIPE
        result = subprocess.run(argv, text=True, encoding="utf-8", stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **kwargs)
        output = self.redacted(result.stderr + ("\n" + result.stdout if not capture else ""))
        if output.strip():
            with (self.private / "installation.log").open("a", encoding="utf-8") as log:
                log.write(output[-30000:] + "\n")
        if result.returncode:
            detail = self.redacted((result.stderr or result.stdout).strip())[-2100:]
            raise ValueError(detail or f"{Path(argv[0]).name} failed. Check the installation log.")
        return result

    def save_env(self):
        expect(all("\n" not in value and "\r" not in value and "\0" not in value
                   for value in self.credentials.values()), "Remove line breaks from the input values.")
        atomic_write(self.env_path, "".join(f'{key}="{value}"\n' for key, value in self.credentials.items()))

    def save(self, data):
        expect(self.state["step"] in ("inputs", "approve"), "Once resources have been provisioned, use a new installation directory for different settings.")
        self.load_env()
        credentials = {**self.credentials, **{key: str(data[key]) for key in ENV_FIELDS if data.get(key)}}
        for key in ("LINODE_TOKEN", "DS2_USERNAME", "DS2_PASSWORD"):
            expect(credentials.get(key), f"Enter {key}.")
        expect(":" not in credentials["DS2_USERNAME"], "The DS2 username cannot contain a colon.")
        config = {key: str(data.get(key, "")).strip() for key in (
            "region", "cluster_label", "namespace", "host", "bucket", "endpoint", "version", "cluster_mode", "bucket_mode",
            "existing_id", "firewall_id", "node_port", "admin_cidrs", "worker_type", "pool_label_key", "pool_label_value",
            "dns_provider", "dns_zone", "dns_issuer_kind", "dns_issuer_name", "dns_secret_name", "dns_secret_key", "acme_email")}
        config["public_icmp_rules"] = self.commands["approved_public_icmp_rules"](data) if config["firewall_id"] else []
        config["control_plane_acl_enabled"] = data.get("control_plane_acl_enabled", True)
        expect(type(config["control_plane_acl_enabled"]) is bool, "Set control_plane_acl_enabled to true or false.")
        config["certificate_mode"] = data.get("certificate_mode", "manual")
        expect(config["certificate_mode"] in ("manual", "automatic"), "Select a certificate issuance mode.")
        for key in ("namespace", "cluster_label"):
            expect(DNS_LABEL.fullmatch(config[key]), f"Enter a lowercase name for {key}.")
        expect(re.fullmatch(r"[a-z0-9-]+", config["region"]), "Enter an LKE region ID such as jp-osa.")
        expect(config["version"] in KUBECTL, "Select a Kubernetes version.")
        expect(re.fullmatch(r"[a-z0-9-]+", config["worker_type"]), "Enter the worker plan code.")
        expect(bool(config["pool_label_key"]) == bool(config["pool_label_value"]), "Enter both the node pool label key and value.")
        expect(config["pool_label_key"] not in ("kubernetes.io/arch", "node.kubernetes.io/instance-type"), "Use a Kubernetes label that uniquely identifies the node pool.")
        expect(re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]+", config["host"].lower()),
               "Enter the log intake domain, for example logs.example.com.")
        config["host"] = config["host"].lower()
        if config["certificate_mode"] == "automatic":
            self.check_dns_provider(config, credentials)
        else:
            credentials.pop("DNS_API_TOKEN", None)
        expect(re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", config["bucket"]), "Enter the Object Storage bucket name.")
        config["endpoint"] = self.commands["object_storage_host"](config["endpoint"], config["bucket"])
        expect(config["cluster_mode"] in ("new", "existing") and config["bucket_mode"] in ("new", "existing"),
               "Choose whether to create or reuse resources.")
        if config["cluster_mode"] == "existing":
            expect(config["existing_id"].isdigit() and int(config["existing_id"]) > 0, "Enter the numeric ID of the existing LKE cluster.")
            kubeconfig = data.get("kubeconfig")
            if kubeconfig:
                self.check_kubeconfig(kubeconfig)
            config["admin_cidrs"] = ""
        else:
            kubeconfig = None
            config["existing_id"] = ""
        if config["cluster_mode"] == "new" and config["control_plane_acl_enabled"]:
            addresses = [part.strip() for part in config["admin_cidrs"].split(",") if part.strip()]
            expect(addresses, "Enter the public IPv4 CIDR for Kubernetes administration.")
            for address in addresses:
                network = ipaddress.IPv4Network(address, strict=True)
                expect(network.prefixlen and not network.is_private, "Enter a restricted public IPv4 CIDR for administrator access.")
            config["admin_cidrs"] = ", ".join(addresses)
        else:
            config["admin_cidrs"] = ""
        if config["firewall_id"]:
            expect(config["firewall_id"].isdigit() and int(config["firewall_id"]) > 0, "Enter the numeric firewall ID.")
            expect(credentials.get("LINODE_FIREWALL_TOKEN") and credentials["LINODE_FIREWALL_TOKEN"] != credentials["LINODE_TOKEN"],
                   "Enter a firewall attachment token separate from the installation token.")
            config["node_port"] = config["node_port"] or "30443"
        if config["node_port"]:
            expect(config["node_port"].isdigit() and 30000 <= int(config["node_port"]) <= 32767, "The worker port must be between 30000 and 32767.")
        if config["bucket_mode"] == "existing":
            expect(credentials.get("access_key") and credentials.get("secret_key"), "Enter both parts of the read/write key for the existing bucket.")
        else:
            credentials.pop("access_key", None)
            credentials.pop("secret_key", None)
        self.settings, self.credentials = config, credentials
        self.save_env()
        atomic_write(self.settings_path, json.dumps(config, ensure_ascii=False, indent=2) + "\n")
        if kubeconfig:
            atomic_write(self.private / "supplied-kubeconfig", kubeconfig)
        self.set_step("inputs", plan=None, resources=None)

    @staticmethod
    def check_dns_provider(config, credentials):
        provider = config["dns_provider"]
        expect(provider in ("existing", "cloudflare"), "Select an existing DNS-01 issuer or Cloudflare DNS.")
        if provider == "existing":
            expect(config["dns_issuer_kind"] in ("Issuer", "ClusterIssuer") and KUBE_NAME.fullmatch(config["dns_issuer_name"]),
                   "Enter the kind and Kubernetes name of the existing DNS-01 issuer.")
        else:
            zone = config["dns_zone"].lower().removesuffix(".")
            expect(DNS_DOMAIN.fullmatch(zone) and (config["host"] == zone or config["host"].endswith("." + zone)),
                   "Enter the Cloudflare DNS zone that contains the log intake domain.")
            config["dns_zone"] = zone
            expect(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", config["acme_email"]), "Enter a valid Let's Encrypt contact email.")
            if config["dns_secret_name"]:
                expect(KUBE_NAME.fullmatch(config["dns_secret_name"]) and re.fullmatch(r"[-._a-zA-Z0-9]+", config["dns_secret_key"]),
                       "Enter an existing Kubernetes Secret name and token key.")
                expect(config["dns_secret_name"] not in {"ds2-letsencrypt-account", "ds2-ingest-tls", "ds2-ingest-basic", "ds2-archive-writer"},
                       "Use a dedicated existing Secret for the Cloudflare token.")
            else:
                expect(credentials.get("DNS_API_TOKEN"), "Enter the Cloudflare DNS API token.")
        if provider == "existing" or config["dns_secret_name"]:
            credentials.pop("DNS_API_TOKEN", None)

    @staticmethod
    def check_kubeconfig(text):
        expect(isinstance(text, str) and len(text) <= 262144, "Check the kubeconfig file.")
        definition = yaml.safe_load(text)
        expect(isinstance(definition, dict) and definition.get("current-context"), "Select the kubeconfig file provided by your administrator.")

    def use_kubeconfig(self, data):
        expect(self.state["step"] == "kubeconfig", "This step does not accept a kubeconfig file.")
        text = data.get("kubeconfig")
        self.check_kubeconfig(text)
        atomic_write(self.private / "supplied-kubeconfig", text)
        self.set_step("prepare")
        self.advance()

    def environment(self):
        self.load_env()
        config = self.settings
        os.environ.update(bucket_name=config["bucket"], endpoint=config["endpoint"])
        self.commands["require_settings"](("LINODE_TOKEN", "DS2_USERNAME", "DS2_PASSWORD"))
        account = self.commands["api"]("account")
        recorded = self.state.get("account")
        expect(not recorded or uuid.UUID(recorded["euuid"]) == uuid.UUID(account["euuid"]), "Use the Linode account associated with this installation.")
        self.state["account"] = {"euuid": account["euuid"], "company": account.get("company")}
        folder = tools(self.tool_cache, config["version"], self.notify)
        infra = self.engine / "infra"
        for name in (".terraform.lock.hcl", "main.tf", "modules/linode-aggregator/main.tf",
                     "environments/customer/terraform.tfvars.example.json", "environments/customer/connection.example.json"):
            target_file = infra / name
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.source / "infra" / name, target_file)
        (self.engine / "deploy/values").mkdir(parents=True, exist_ok=True)
        target = read_json(infra / "environments/customer/terraform.tfvars.example.json")["target"]
        is_existing = config["cluster_mode"] == "existing"
        target.update(account_euuid=account["euuid"], region=config["region"], cluster_label=config["cluster_label"],
                      kubernetes_version=config["version"], existing_cluster_id=int(config["existing_id"]) if is_existing else None,
                      worker_type=config["worker_type"], existing_bucket=config["bucket_mode"] == "existing")
        if is_existing:
            cluster = self.commands["api"](f"lke/clusters/{target['existing_cluster_id']}")
            expect((cluster["label"], cluster["region"], cluster["k8s_version"]) ==
                   (target["cluster_label"], target["region"], target["kubernetes_version"]), "Check the existing LKE cluster name, region, and Kubernetes version.")
            target.update(worker_autoscaler=None, api_ipv4_cidrs=[])
        else:
            enabled = config.get("control_plane_acl_enabled", True)
            target.update(control_plane_acl_enabled=enabled, api_ipv4_cidrs=config["admin_cidrs"].split(", ") if enabled else [])
        conn = read_json(infra / "environments/customer/connection.example.json")
        conn.update(namespace=config["namespace"], ingest_host=config["host"],
                    cloud_firewall_id=int(config["firewall_id"]) if config["firewall_id"] else None,
                    public_icmp_rules=self.commands["approved_public_icmp_rules"](config) if config["firewall_id"] else [])
        conn.pop("public_icmp_rule", None)
        conn.pop("kubeconfig", None)  # The engine stores the generated file in its private workspace.
        values = yaml.safe_load((self.source / "deploy/values/customer.yaml").read_text())
        managed_tls.configure(values, config)
        if is_existing:
            values["nodeSelector"]["node.kubernetes.io/instance-type"] = config["worker_type"]
            if config["pool_label_key"]:
                values["nodeSelector"][config["pool_label_key"]] = config["pool_label_value"]
        if config["node_port"]:
            values["nodePort"] = int(config["node_port"])
        atomic_write(infra / "environments/customer/terraform.local.json", json.dumps({"target": target}))
        atomic_write(infra / "environments/customer/connection.local.json", json.dumps(conn))
        atomic_write(self.engine / "deploy/values/customer.local.yaml", yaml.safe_dump(values))
        self.scope["ROOT"] = self.engine
        environment = self.commands["Environment"]("customer", tool_directory=folder)
        environment.preflight()
        return environment

    def plan(self):
        expect(self.state["step"] in ("inputs", "approve", "applying"), "The installation plan cannot be regenerated at this step.")
        expect(self.settings, "Save the installation settings first.")
        self.notify("Checking the account, firewall, and installation plan")
        env = self.environment()
        plan = env.plan(emit_path=False)
        data = json.loads(self.commands["get"](env.tf + ["show", "-json", plan]))
        resources = [{"name": item["address"], "actions": item["change"]["actions"]}
                     for item in data.get("resource_changes", []) if item["change"]["actions"] != ["no-op"]]
        expect(not any("delete" in item["actions"] for item in resources), "Installation stopped because the plan includes a deletion or replacement.")
        fingerprint = hashlib.sha256(self.settings_path.read_bytes() + self.env_path.read_bytes()).hexdigest()
        self.set_step("approve", plan=str(plan), resources=resources, fingerprint=fingerprint)

    def approve(self):
        expect(self.state["step"] == "approve", "There is no installation plan to approve.")
        fingerprint = hashlib.sha256(self.settings_path.read_bytes() + self.env_path.read_bytes()).hexdigest()
        expect(fingerprint == self.state["fingerprint"], "Settings have changed. Review a new installation plan.")
        env = self.environment()
        self.set_step("applying")
        self.notify("Preparing Linode resources from the approved plan")
        env.apply(Path(self.state["plan"]))
        self.set_step("prepare")
        self.advance()

    def issue_key(self):
        expect(self.state["step"] == "storage" and self.settings["bucket_mode"] == "new", "This step does not issue a key for a new bucket.")
        expect(not self.state.get("key_requested"), "The key issuance result could not be verified. Enter the key if it was issued.")
        env = self.environment()
        env.bucket()
        self.set_step("storage", key_requested=True)
        request = scoped_key(env.target["bucket"], env.target["bucket_region"], "ds2-" + self.settings["namespace"])
        self.notify("Issuing an Object Storage key scoped to this bucket")
        try:
            data = self.commands["api"]("object-storage/keys", request, method="POST")
        except HTTPError as error:
            if error.code in (400, 401, 403, 404, 422, 429):
                self.set_step("storage", key_requested=False)
            raise
        grants = data.get("bucket_access") or []
        expect(data.get("limited") is True and len(grants) == 1 and
               all(grants[0].get(key) == value for key, value in request["bucket_access"][0].items()),
               "The key's permissions could not be verified. Check them in Cloud Manager.")
        self.credentials.update(access_key=data["access_key"], secret_key=data["secret_key"])
        self.save_env()
        self.set_step("expose", key_id=data["id"])
        self.advance()

    def use_keys(self, data):
        expect(self.state["step"] == "storage", "Bucket credentials cannot be changed at this step.")
        self.load_env()
        for key in ("access_key", "secret_key"):
            self.credentials[key] = str(data.get(key, "")).strip()
            expect(self.credentials[key], "Enter both parts of the read/write bucket key.")
        self.save_env()
        self.set_step("expose")
        self.advance()

    def start_certificate(self, restart=False):
        expect(self.state["step"] == ("txt" if restart else "terms"), "This step does not accept a certificate request.")
        if self.settings.get("certificate_mode") == "automatic":
            expect(not restart, "Retry automatic DNS-01 from the current installation step.")
            self.set_step("managed-certificate")
            self.advance()
            return
        order = self.manual_order()
        if restart:
            order.restart()
        self.notify("Requesting a Let's Encrypt certificate")
        challenge = order.start(self.settings["host"])
        self.set_step("txt", txt_record=challenge)
        if challenge is None:
            self.advance()

    def begin_manual_renewal(self):
        expect(self.state["step"] == "done" and self.settings.get("certificate_mode", "manual") == "manual",
               "Only a completed manual TLS installation can start manual renewal.")
        self.set_step("terms", renewal_id=uuid.uuid4().hex, txt_record=None)

    def manual_order(self):
        renewal_id = self.state.get("renewal_id")
        if renewal_id:
            expect(re.fullmatch(r"[a-f0-9]{32}", renewal_id), "Invalid certificate renewal state.")
        return CertificateOrder(self.private / ("acme-" + renewal_id if renewal_id else "acme"))

    def install_certificate(self, env, order, *, renewal=False):
        name = env.values["tlsSecret"]
        existing = self.commands["get"](env.kube + ["get", "secret", name, "--ignore-not-found", "-o", "json"])
        if renewal:
            expect(existing, "The manual TLS Secret is missing. Check the installation namespace.")
            secret = json.loads(existing)
            metadata = secret["metadata"]
            expect(secret["type"] == "kubernetes.io/tls" and
                   "cert-manager.io/certificate-name" not in metadata.get("annotations", {}) and
                   not any(owner.get("kind") == "Certificate" for owner in metadata.get("ownerReferences", [])),
                   "Only an existing manual TLS Secret can be renewed in this mode.")
            new_data = {name: base64.b64encode(path.read_bytes()).decode("ascii") for name, path in
                        (("tls.crt", order.chain_path), ("tls.key", order.key_path))}
            if any(secret["data"].get(key) != value for key, value in new_data.items()):
                expect(metadata.get("resourceVersion"), "The current TLS Secret version could not be read.")
                secret["data"].update(new_data)
                self.run(env.kube + ["replace", "-f", "-"], input=json.dumps(secret))
            return
        if existing:
            actual = base64.b64decode(json.loads(existing)["data"]["tls.crt"])
            expect(actual == order.chain_path.read_bytes(), "A different HTTPS certificate already exists in this namespace.")
        else:
            self.run(env.kube + ["create", "secret", "tls", name,
                                 f"--cert={order.chain_path}", f"--key={order.key_path}"])

    def advance(self):
        while True:
            step = self.state["step"]
            if step not in ("prepare", "expose", "a", "txt", "managed-certificate", "deploy", "test", "renew-deploy", "renew-verify"):
                return
            env = self.environment() if step not in ("a", "txt") else None
            if step == "prepare":
                self.notify("Checking Kubernetes access")
                existing = env.target.get("existing_cluster_id") is not None
                supplied = self.private / "supplied-kubeconfig"
                if existing and supplied.is_file():
                    env.prepare_kubeconfig(supplied)
                else:
                    try:
                        env.prepare_kubeconfig(download_existing=existing)
                    except ValueError as error:
                        if existing and "administrator role" in str(error):
                            self.set_step("kubeconfig")
                            return
                        raise
                self.set_step("expose" if self.credentials.get("access_key") and self.credentials.get("secret_key") else "storage")
            elif step == "expose":
                self.notify("Preparing the public intake IP and firewall")
                namespace = env.conn["namespace"]
                if not self.state.get("exposure_started"):
                    if env.find_resource("namespace", namespace):
                        expect(not env.find_resource("svc", env.release), "A collector already exists in this namespace. Choose a different namespace.")
                    self.set_step("expose", exposure_started=True)
                env.expose()
                service = env.kubejson("svc", env.release)
                self.set_step("a", a_record={"host": self.settings["host"], "value": self.commands["nodebalancer_ipv4"](service)})
                return
            elif step == "a":
                if not address_published(self.state["a_record"]):
                    self.notify("The A record has not propagated yet.")
                    return
                self.set_step("terms")
                return
            elif step == "txt":
                order = self.manual_order()
                self.notify("Checking DNS and the HTTPS certificate")
                if not order.finish():
                    self.notify("The TXT record has not propagated yet.")
                    return
                self.set_step("renew-deploy" if self.state.get("renewal_id") else "deploy")
            elif step == "managed-certificate":
                self.notify("Preparing cert-manager, the DNS-01 issuer, and HTTPS certificate reloads")
                managed_tls.prepare(env, self.settings, self.credentials, self.run)
                self.set_step("deploy")
            elif step == "deploy":
                self.notify("Installing the collectors and autoscaling components")
                managed = self.settings.get("certificate_mode") == "automatic"
                if not managed:
                    self.install_certificate(env, CertificateOrder(self.private / "acme"))
                env.register_secrets()
                env.bootstrap(require_tls=not managed)
                env.deploy()
                self.set_step("test")
            elif step == "renew-deploy":
                env.kubernetes_context()
                self.install_certificate(env, self.manual_order(), renewal=True)
                self.run(env.kube + ["rollout", "restart", f"deployment/{env.release}-ingress"])
                self.set_step("renew-verify")
            elif step == "renew-verify":
                self.run(env.kube + ["rollout", "status", f"deployment/{env.release}-ingress", "--timeout=5m"])
                env.verify()
                self.set_step("done", renewal_id=None, txt_record=None)
                self.notify("The renewed HTTPS certificate is being served.")
                return
            else:
                self.test_logs(env)
                return

    def test_logs(self, env):
        self.notify("Verifying HTTPS intake and Object Storage delivery")
        env.verify()
        run_id = self.state.get("run_id")
        if not run_id:
            run_id = "desktop-" + uuid.uuid4().hex[:12]
            self.set_step("test", run_id=run_id)
        folder = env.work / "runs" / run_id
        archive = self.commands["archive"]
        stored = archive.reader(env.values, {"aws_access_key_id": self.credentials["access_key"],
                                              "aws_secret_access_key": self.credentials["secret_key"]})
        if not folder.exists():
            # The load balancer can send all in-flight smoke requests to one collector.
            archive.send(folder, run_id, env.values, f"https://{self.settings['host']}{env.values['path']}",
                         parallel_requests=4)
        expect((folder / "expected.json").is_file() and (folder / "responses.jsonl").is_file(),
               "The previous test stopped while sending. Choose Send new test logs.")
        report = archive.reconcile(folder, env.values, stored, timeout=390, require_merge=False)
        status = None
        if report["passed"] and self.settings.get("certificate_mode") == "automatic":
            certificate = env.kubejson("certificate.cert-manager.io", env.release)["status"]
            status = {key: certificate[key] for key in ("notAfter", "renewalTime") if key in certificate}
        self.set_step("done" if report["passed"] else "test", report=report, report_path=str(folder / "report.json"),
                      certificate_status=status)
        if not report["passed"]:
            self.notify("Log verification has not passed. Review the results and check again.")

    def retry_test(self):
        expect(self.state["step"] == "test", "The installation is not at the test step.")
        self.set_step("test", run_id=None, report=None)
        self.advance()
