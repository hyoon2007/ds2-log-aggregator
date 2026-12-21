"""Interactive terminal entry point for macOS, Linux, and Windows."""

import argparse
import errno
from getpass import getpass
import os
from pathlib import Path
import shlex
import sys
import time
from urllib.error import HTTPError, URLError

import certifi
from acme.errors import Error as AcmeError

from certificates import NewCertificateRequestRequired
from installation_workflow import Installation, inventory, project_path, read_linode


def lock_installation(lock):
    if os.name == "nt":
        import msvcrt

        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno != errno.EACCES:
                raise
            raise BlockingIOError(errno.EACCES, "This installation is already running") from error
    else:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def ask(label, default=None, *, required=True, secret=False):
    while True:
        hint = " [use saved value]" if secret and default else f" [{default}]" if default else ""
        value = (getpass if secret else input)(label + hint + ": ")
        if not secret:
            value = value.strip()
        if value or default is not None or not required:
            return value or default or ""
        print("Enter a value.")


def choose(question, options, default=1):
    print("\n" + question)
    for index, option in enumerate(options, 1):
        print(f"  {index}. {option}")
    while True:
        value = ask("Number", str(default))
        if value.isascii() and value.isdigit() and 1 <= int(value) <= len(options):
            return int(value) - 1
        print("Enter a number from the list.")


def confirm(question, accept_default=False):
    while True:
        answer = input(f"{question} [{'Y/n' if accept_default else 'y/N'}] ").strip().lower()
        # Retain the confirmation aliases accepted by earlier installer versions.
        if answer in ("y", "yes", "\uc608", "\ub124") or (not answer and accept_default):
            return True
        if answer in ("n", "no", "\uc544\ub2c8\uc624", "\uc544\ub2c8\uc694") or not answer:
            return False
        print("Enter y or n.")


def choose_item(items, title, label, search_prompt="Search by name or code"):
    if len(items) > 15:
        print(f"\n{title}")
        search = ask(search_prompt, required=False).casefold()
        items = [item for item in items if search in label(item).casefold()]
    options = [label(item) for item in items[:15]] + ["Enter manually"]
    selection = choose(title, options)
    return items[selection] if selection < len(options) - 1 else None


def read_kubeconfig():
    entered = ask("Paste the kubeconfig path or drag the file into this terminal")
    path = Path(entered).expanduser()
    if not path.is_file():
        if os.name == "nt":
            candidate = entered.removeprefix("& ").strip()
            if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in ('"', "'"):
                quote, candidate = candidate[0], candidate[1:-1]
                if quote == "'":
                    candidate = candidate.replace("''", "'")
            path = Path(candidate).expanduser()
        else:
            try:
                unescaped, = shlex.split(entered)
                path = Path(unescaped).expanduser()
            except ValueError:
                pass
    if not path.is_file() or path.stat().st_size > 262144:
        raise ValueError("Choose a readable kubeconfig file.")
    return path.read_text(encoding="utf-8-sig")


def read_firewall_rules(token, firewall_id):
    if not firewall_id.isascii() or not firewall_id.isdigit() or int(firewall_id) <= 0:
        raise ValueError("Enter the numeric Cloud Firewall ID.")
    try:
        return read_linode(token, f"networking/firewalls/{firewall_id}/rules")["inbound"]
    except HTTPError as error:
        if error.code in (401, 403, 404):
            raise ValueError(f"Unable to read firewall {firewall_id}. Check the ID and Firewalls Read Only access on the installation token.") from error
        raise


def review_public_inbound_rules(setup, firewall_id, rules):
    public = setup.commands["public_inbound_rules"](rules)
    if not public:
        return []
    print(f"\nFirewall {firewall_id}: inbound rules allowing all IPv4 or IPv6 sources")
    describe = setup.commands["describe_firewall_rule"]
    for rule in public:
        print(f"  {describe(rule)}")
    eligible = setup.commands["public_icmp_candidates"](public)
    blocked = [describe(rule) for rule in public if rule.get("label") not in eligible]
    if blocked:
        raise ValueError("Only approved ICMP rules with unique names can remain open to all sources. "
                         "Restrict the sources of these rules in Cloud Manager and retry:\n"
                         + "\n".join(f"  {details}" for details in blocked))
    return [rule["label"] for rule in public if confirm(f"Approve public ICMP rule {rule['label']}?")]


def choose_worker_node_port(setup, firewall_id, rules, default):
    print("Your existing firewall must allow TCP from the NodeBalancer backend network (192.168.255.0/24) to this port on the workers.")
    while True:
        entered = ask("Worker TCP port allowed from the NodeBalancer", default)
        if not entered.isascii() or not entered.isdigit() or not 30000 <= int(entered) <= 32767:
            print("Enter a TCP port from 30000 to 32767.")
        elif setup.commands["allows_nodebalancer_port"](rules, int(entered)):
            return entered
        else:
            print(f"Firewall {firewall_id} does not allow TCP {entered} from 192.168.255.0/24. Enter a port allowed by this firewall.")


def choose_certificate(old, saved):
    mode = choose("HTTPS certificate", ["Manual DNS-01", "Automatic DNS-01 with cert-manager"],
                  2 if old.get("certificate_mode") == "automatic" else 1)
    if mode == 0:
        return {"certificate_mode": "manual"}
    print("Configure Cloudflare directly, or use an existing DNS-01 issuer for another supported DNS provider.")
    provider = choose("DNS-01 provider setup", ["Use an existing DNS-01 Issuer or ClusterIssuer", "Configure Cloudflare DNS"],
                      2 if old.get("dns_provider") == "cloudflare" else 1)
    options = {"certificate_mode": "automatic"}
    if provider == 0:
        kind = choose("Existing DNS-01 issuer type", ["Issuer", "ClusterIssuer"],
                      2 if old.get("dns_issuer_kind") == "ClusterIssuer" else 1)
        options.update(dns_provider="existing", dns_issuer_kind=("Issuer", "ClusterIssuer")[kind],
                       dns_issuer_name=ask("Existing DNS-01 issuer name", old.get("dns_issuer_name") or None))
    else:
        options.update(dns_provider="cloudflare", dns_zone=ask("Cloudflare DNS zone", old.get("dns_zone") or None),
                       acme_email=ask("Let's Encrypt contact email", old.get("acme_email") or None))
        if confirm("Use an existing Kubernetes Secret for the Cloudflare API token?", bool(old.get("dns_secret_name"))):
            options.update(dns_secret_name=ask("Cloudflare API token Secret name", old.get("dns_secret_name") or None),
                           dns_secret_key=ask("Cloudflare API token Secret key", old.get("dns_secret_key") or "api-token"))
        else:
            options["DNS_API_TOKEN"] = ask("Cloudflare DNS API token", saved.get("DNS_API_TOKEN"), secret=True)
    return options


def fill_settings(setup):
    old = setup.settings
    setup.load_env()
    saved = setup.credentials
    token = ask("Linode API token", saved.get("LINODE_TOKEN"), secret=True)
    try:
        accounts = inventory(token)
    except HTTPError as error:
        if error.code in (401, 403):
            raise ValueError("Unable to read the Linode account. Check the installation token and its Account Read Only permission.") from error
        raise
    print(f"Target Linode account: {accounts['account']}")
    settings = {"LINODE_TOKEN": token}
    settings["cluster_mode"] = ("new", "existing")[choose("Kubernetes environment", ["Create a new LKE cluster", "Use an existing LKE cluster"],
                                                           2 if old.get("cluster_mode") == "existing" else 1)]
    if settings["cluster_mode"] == "existing":
        cluster = choose_item(accounts["clusters"], "Existing LKE cluster", lambda item: f"{item['label']} ({item['region']}, ID {item['id']})")
        if cluster:
            settings.update(existing_id=str(cluster["id"]), cluster_label=cluster["label"],
                            version=cluster["k8s_version"], region=cluster["region"])
        else:
            settings.update(existing_id=ask("Existing LKE cluster ID", old.get("existing_id")),
                            cluster_label=ask("Existing LKE cluster name", old.get("cluster_label")),
                            region=ask("Existing LKE region ID", old.get("region")),
                            version=ask("Existing Kubernetes version (1.36 or 1.37)", old.get("version", "1.37")))
        if confirm("Do you have a kubeconfig file from your administrator?"):
            settings["kubeconfig"] = read_kubeconfig()
        if confirm("Select one of multiple node pools using a Kubernetes label?", bool(old.get("pool_label_key"))):
            settings["pool_label_key"] = ask("Node pool label key", old.get("pool_label_key"))
            settings["pool_label_value"] = ask("Node pool label value", old.get("pool_label_value"))
    else:
        location = choose_item(accounts["regions"], "LKE region", lambda item: f"{item['label']} ({item['id']})",
                               "Search LKE regions by name or code (for example, jp-osa)")
        settings.update(region=location["id"] if location else ask("LKE region ID", old.get("region")),
                        cluster_label=ask("New LKE cluster name", old.get("cluster_label", "ds2-collector")),
                        version=("1.37", "1.36")[choose("Kubernetes version", ["1.37", "1.36"], 2 if old.get("version") == "1.36" else 1)])
        print("Control Plane ACL limits Kubernetes API access to the administrator IP ranges you enter.")
        settings["control_plane_acl_enabled"] = confirm("Enable Control Plane ACL?", old.get("control_plane_acl_enabled", True))
        if settings["control_plane_acl_enabled"]:
            settings["admin_cidrs"] = ask("Administrator public IPv4 CIDRs (comma-separated)", old.get("admin_cidrs") or None)
    settings.update(worker_type=ask("Worker plan code", old.get("worker_type", "g6-standard-4")),
                    namespace=ask("Kubernetes namespace", old.get("namespace", "ds2-collector")))
    settings["bucket_mode"] = ("existing", "new")[choose("Object Storage", ["Use an existing bucket", "Create a new bucket"],
                                                        2 if old.get("bucket_mode") == "new" else 1)]
    bucket = None
    if settings["bucket_mode"] == "existing":
        bucket = choose_item(accounts["buckets"], "Existing bucket", lambda item: f"{item['label']} ({item['region']})")
    settings["bucket"] = bucket["label"] if bucket else ask("Object Storage bucket name", old.get("bucket"))
    if bucket and bucket.get("s3_endpoint"):
        settings["endpoint"] = bucket["s3_endpoint"]
    else:
        endpoint = choose_item(accounts["endpoints"], "Object Storage endpoint", str)
        settings["endpoint"] = endpoint or ask("Object Storage endpoint", old.get("endpoint"))
    if settings["bucket_mode"] == "existing":
        settings["access_key"] = ask("Bucket access key", saved.get("access_key"), secret=True)
        settings["secret_key"] = ask("Bucket secret key", saved.get("secret_key"), secret=True)
    settings.update(host=ask("Log intake domain (for example, logs.example.com)", old.get("host")),
                    DS2_USERNAME=ask("DS2 username", saved.get("DS2_USERNAME")),
                    DS2_PASSWORD=ask("DS2 password", saved.get("DS2_PASSWORD"), secret=True))
    settings.update(choose_certificate(old, saved))
    if confirm("Attach an approved existing Cloud Firewall?", bool(old.get("firewall_id"))):
        firewall_id = ask("Cloud Firewall ID", old.get("firewall_id") or None)
        rules = read_firewall_rules(token, firewall_id)
        settings["public_icmp_rules"] = review_public_inbound_rules(setup, firewall_id, rules)
        settings["firewall_id"] = firewall_id
        settings["node_port"] = choose_worker_node_port(setup, firewall_id, rules, old.get("node_port") or "30443")
        print("Create a separate Linode API token in this account. Grant Account, LKE, and Linodes Read Only and Firewalls Read/Write.")
        settings["LINODE_FIREWALL_TOKEN"] = ask("Linode API token for firewall management", saved.get("LINODE_FIREWALL_TOKEN"), secret=True)
    setup.save(settings)


def record(kind, details):
    print(f"\nCreate this {kind} record in your DNS provider's console.")
    print(f"  Type: {kind}\n  Name: {details['host']}\n  Value:{details['value']}")


def wait_dns(setup):
    step = setup.state["step"]
    kind, key = ("A", "a_record") if step == "a" else ("TXT", "txt_record")
    details = setup.state.get(key)
    if details:
        record(kind, details)
        input("Press Enter after creating the record. ")
    while True:
        setup.advance()
        if setup.state["step"] != step:
            return
        time.sleep(10)


def show_report(setup):
    report = setup.state.get("report")
    if not report:
        return
    print(f"\nHTTPS intake: {report['http_200']}/{report['requests']} requests returned HTTP 200")
    print(f"Object Storage: {report['stored_unique']}/{report['expected']} log lines stored")
    missing = len(report["approved_missing"]) + len(report["unapproved_missing"])
    print(f"Missing: {missing}, duplicate: {sum(report['duplicates'].values())}, changed: {len(report['mismatched'])}")
    print(f"Verification report: {setup.state['report_path']}")
    certificate = setup.state.get("certificate_status") or {}
    if certificate.get("notAfter"):
        print(f"Certificate expiry at verification: {certificate['notAfter']}")
    if certificate.get("renewalTime"):
        print(f"Scheduled certificate renewal at verification: {certificate['renewalTime']}")


def guide(setup):
    resumed_completed = setup.state["step"] == "done"
    while True:
        step = setup.state["step"]
        if step == "inputs":
            if setup.settings and setup.env_path.is_file() and confirm("Use the saved installation settings and .env?", True):
                setup.save(dict(setup.settings))
            else:
                fill_settings(setup)
            setup.plan()
        elif step == "approve":
            account = setup.state["account"]
            print(f"\nInstallation plan for {account.get('company') or account['euuid']}")
            mode = "Automatic DNS-01 with cert-manager" if setup.settings.get("certificate_mode") == "automatic" else "Manual DNS-01"
            print(f"  HTTPS certificate: {mode}")
            for item in setup.state["resources"]:
                actions = ", ".join({"create": "Create", "update": "Update", "read": "Read"}.get(item, item) for item in item["actions"])
                print(f"  {actions}: {item['name']}")
            if not setup.state["resources"]:
                print("  Terraform has no changes to apply.")
            choice = choose("What would you like to do with this plan?", ["Approve the plan and start installation", "Edit settings", "Save and exit"], 3)
            if choice == 0:
                setup.approve()
            elif choice == 1:
                fill_settings(setup)
                setup.plan()
            else:
                return
        elif step == "applying":
            print("The previous Terraform apply was interrupted. The installer will plan from the current state.")
            if not confirm("Review a new plan?", True):
                return
            setup.plan()
        elif step == "kubeconfig":
            print("This token cannot download the existing cluster's kubeconfig. Select the file provided by your administrator.")
            setup.use_kubeconfig({"kubeconfig": read_kubeconfig()})
        elif step == "storage":
            setup.load_env()
            if all(setup.credentials.get(key) for key in ("access_key", "secret_key")):
                setup.use_keys(setup.credentials)
                continue
            if not setup.state.get("key_requested") and confirm(f"Issue a read/write key scoped to the {setup.settings['bucket']} bucket?"):
                setup.issue_key()
            elif confirm("Enter an existing bucket key?"):
                setup.use_keys({"access_key": ask("Bucket access key", secret=True), "secret_key": ask("Bucket secret key", secret=True)})
            else:
                return
        elif step in ("a", "txt"):
            try:
                wait_dns(setup)
            except NewCertificateRequestRequired as error:
                if step != "txt":
                    raise
                print(str(error))
                if not confirm("Request a new TXT record value?"):
                    return
                setup.start_certificate(restart=True)
        elif step == "terms":
            print("Let's Encrypt terms of service: https://letsencrypt.org/repository/")
            if not confirm("Accept the terms and request a certificate?"):
                return
            setup.start_certificate()
        elif step == "test" and setup.state.get("report"):
            show_report(setup)
            retry = choose("Log delivery verification", ["Check stored logs for the same test", "Send new test logs", "Save and exit"], 3)
            if retry == 0:
                setup.advance()
            elif retry == 1:
                setup.retry_test()
            else:
                return
        elif step == "done":
            show_report(setup)
            print(f"\nInstallation and verification complete. DS2 destination: https://{setup.settings['host']}/ds2")
            if resumed_completed and setup.settings.get("certificate_mode", "manual") == "manual" and confirm("Renew the manual HTTPS certificate?"):
                resumed_completed = False
                setup.begin_manual_renewal()
                continue
            return
        else:
            setup.advance()


def main():
    if os.name != "nt":
        os.umask(0o077)
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--base", type=Path, required=True)
    args = parser.parse_args()
    base = args.base.resolve()
    projects = base / "Installations"
    projects.mkdir(mode=0o700, parents=True, exist_ok=True)
    print("DS2 Log Collector Installer")
    print("Follow the prompts. Press Ctrl+C to stop and resume the same installation later.")
    current = Path.cwd()
    if (current / "installation.json").exists() and (current / ".env").exists() and confirm(f"Use the current directory?\n{current}", True):
        root = current
    else:
        known = sorted(path.name for path in projects.iterdir()
                       if not path.is_symlink() and (path / "installation.json").is_file())
        index = choose("Installation directory", known + ["Start a new installation"]) if known else 0
        name = known[index] if index < len(known) else ask("Installation name (lowercase letters, digits, and hyphens)", "ds2-collector")
        root = project_path(projects, name)
    private = root / ".runtime"
    root.mkdir(mode=0o700, exist_ok=True)
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (private / "terminal.lock").open("a+b") as lock:
        try:
            lock_installation(lock)
        except BlockingIOError:
            print("This installation is running in another terminal.", file=sys.stderr)
            return 1
        print(f"\nInstallation directory: {root}")
        last = None
        def progress(message):
            nonlocal last
            if message != last:
                print("\n" + message, flush=True)
                last = message
        setup = Installation(root, args.source.resolve(), base / "Tools", progress)
        while True:
            try:
                guide(setup)
                return 0
            except (ValueError, KeyError, OSError, AcmeError) as error:
                print(f"\n{setup.redacted(str(error))}\nInstallation log: {private / 'installation.log'}")
                if not confirm("Retry the current step?"):
                    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nProgress saved. Select the same installation to resume.")
        sys.exit(130)
