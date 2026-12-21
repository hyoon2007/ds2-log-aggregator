"""Prepare an approved DNS-01 issuer and load renewed certificates into NGINX."""

import base64
import json


CERT_MANAGER_CHART = "oci://quay.io/jetstack/charts/cert-manager"
CERT_MANAGER_VERSION = "v1.22.0"
RELOADER_REPO = "https://stakater.github.io/stakater-charts"
RELOADER_VERSION = "2.2.21"
RELOADER = "ds2-certificate-reloader"
CLOUDFLARE_ISSUER = "ds2-cloudflare-dns01"
CLOUDFLARE_SECRET = "ds2-cloudflare-dns-api"
CLOUDFLARE_KEY = "api-token"
CERT_MANAGER_CRDS = ("certificates.cert-manager.io", "issuers.cert-manager.io", "clusterissuers.cert-manager.io")


def cloudflare_secret(config):
    return config.get("dns_secret_name") or CLOUDFLARE_SECRET, config.get("dns_secret_key") or CLOUDFLARE_KEY


def configure(values, config):
    certificate = values["certificate"]
    managed = config.get("certificate_mode") == "automatic"
    certificate["enabled"] = managed
    certificate.pop("acme", None)
    if not managed:
        return
    if config["dns_provider"] == "existing":
        certificate["issuerRef"] = {"kind": config["dns_issuer_kind"], "name": config["dns_issuer_name"]}
    else:
        name, key = cloudflare_secret(config)
        certificate["issuerRef"] = {"kind": "Issuer", "name": CLOUDFLARE_ISSUER}
        certificate["acme"] = {"email": config["acme_email"], "accountKeySecretName": "ds2-letsencrypt-account",
                               "dnsZone": config["dns_zone"],
                               "dns01": {"cloudflare": {"apiTokenSecretRef": {"name": name, "key": key}}}}


def prepare(env, config, credentials, run):
    installed = [env.find_resource("crd", name) for name in CERT_MANAGER_CRDS]
    if not any(installed):
        helm = [*env.helm[:-1], "cert-manager"]
        run(helm + ["upgrade", "--install", "cert-manager", CERT_MANAGER_CHART,
                    "--version", CERT_MANAGER_VERSION, "--create-namespace", "--set", "crds.enabled=true",
                    "--wait", "--timeout", "5m"])
    elif not all(installed):
        raise ValueError("The cluster has an incomplete cert-manager installation. Ask the cluster administrator to repair it.")
    for name in CERT_MANAGER_CRDS:
        run(env.kube + ["wait", f"crd/{name}", "--for=condition=Established", "--timeout=2m"])
        api_versions = env.kubejson("crd", name)["spec"]["versions"]
        if not any(version["name"] == "v1" and version["served"] for version in api_versions):
            raise ValueError(f"The installed cert-manager must serve v1 for {name}.")

    name = env.certificate["reloaderDeployment"]
    if not env.find_resource("deployment", name):
        if name != RELOADER:
            raise ValueError(f"The selected Reloader deployment {name} was not found in {env.conn['namespace']}.")
        run(env.helm + ["upgrade", "--install", RELOADER, "reloader", "--repo", RELOADER_REPO,
                        "--version", RELOADER_VERSION, "--set", f"fullnameOverride={RELOADER}",
                        "--set", "reloader.watchGlobally=false,reloader.ignoreConfigMaps=true,reloader.reloadStrategy=annotations",
                        "--wait", "--timeout", "5m"])

    if config["dns_provider"] == "cloudflare":
        name, key = cloudflare_secret(config)
        if config.get("dns_secret_name"):
            env.check_secret(name, {key})
        else:
            token = credentials.get("DNS_API_TOKEN")
            if not token:
                raise ValueError("Set DNS_API_TOKEN in .env before installing the Cloudflare credentials.")
            encoded = base64.b64encode(token.encode()).decode("ascii")
            existing = env.find_resource("secret", name)
            if existing:
                if existing.get("data", {}).get(key) != encoded:
                    raise ValueError(f"The existing Secret {name} contains a different DNS API token. Review the installation inputs.")
            else:
                secret = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                          "metadata": {"name": name, "namespace": env.conn["namespace"]}, "data": {key: encoded}}
                run(env.kube + ["create", "-f", "-"], input=json.dumps(secret))
