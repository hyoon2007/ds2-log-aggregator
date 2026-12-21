import json
import os
import ssl
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import UUID


POLL_INTERVAL = 15
SNAPSHOT_TTL = 180
KUBE_CREDENTIALS = Path("/var/run/secrets/kubernetes.io/serviceaccount")
LINODE_TOKEN = Path("/etc/ds2-firewall/credential/token")


def client(base, token_file, context=None):
    def request(path, *, method="GET", payload=None):
        headers = {"Authorization": "Bearer " + token_file.read_text().strip(), "Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/merge-patch+json" if method == "PATCH" else "application/json"
        with urlopen(Request(f"{base}/{path}", data=data, headers=headers, method=method),
                     context=context, timeout=10) as response:
            return json.load(response)
    return request


def firewall_ids(linode, path):
    page = 1
    ids = set()
    while True:
        result = linode(f"{path}?page={page}")
        ids.update(item["id"] for item in result["data"])
        if page >= result["pages"]:
            return ids
        page += 1


def protect_worker(linode, firewall, cluster, instance):
    path = f"linode/instances/{instance}"
    info = linode(path)
    if info["id"] != instance or info.get("lke_cluster_id") != cluster:
        raise ValueError("worker does not belong to the configured LKE cluster")
    if info.get("interface_generation") == "linode":
        interfaces = [i for i in linode(path + "/interfaces")["interfaces"]
                      if i.get("public") is not None or i.get("vpc") is not None]
        if not interfaces:
            raise ValueError("worker has no public or VPC interface to protect")
        devices = [(i["id"], "linode_interface", f"{path}/interfaces/{i['id']}/firewalls") for i in interfaces]
    else:
        devices = [(instance, "linode", path + "/firewalls")]

    attachments = [firewall_ids(linode, route) for _, _, route in devices]
    if any(active and active != {firewall} for active in attachments):
        raise ValueError("worker already has a different firewall")
    for (device, kind, route), active in zip(devices, attachments):
        if not active:
            linode(f"networking/firewalls/{firewall}/devices", method="POST", payload={"type": kind, "id": device})
            if firewall_ids(linode, route) != {firewall}:
                raise ValueError("waiting for firewall attachment confirmation")
            print(f"Attached firewall {firewall} to {kind} {device}", flush=True)


def reconcile(linode, kube, account, firewall, cluster, pool):
    if UUID(linode("account")["euuid"]) != UUID(account):
        raise ValueError("firewall token belongs to a different Linode account")
    approved = linode(f"networking/firewalls/{firewall}")
    if approved["id"] != firewall or approved["status"] != "enabled":
        raise ValueError("configured firewall is unavailable or disabled")
    pool_info = linode(f"lke/clusters/{cluster}/pools/{pool}")
    if pool_info["id"] != pool:
        raise ValueError("worker pool differs from the configured LKE pool")
    members = {n["instance_id"] for n in pool_info["nodes"] if type(n.get("instance_id")) is int and n["instance_id"] > 0}
    kube_nodes = kube("api/v1/nodes")["items"]
    protected = set()
    for instance in sorted(members):
        try:
            protect_worker(linode, firewall, cluster, instance)
        except (URLError, OSError, ValueError, KeyError) as exc:
            print(f"Worker {instance}: {exc}", flush=True)
        else:
            protected.add(f"linode://{instance}")
    nodes = {}
    for node in kube_nodes:
        metadata = node["metadata"]
        if node["spec"].get("providerID") in protected:
            ips = sorted({item["address"] for item in node["status"].get("addresses", [])
                          if item["type"] in ("InternalIP", "ExternalIP")})
            if ips:
                nodes[metadata["name"]] = ips
    return nodes


def main():
    account = os.environ["LINODE_ACCOUNT"]
    firewall, cluster, pool = (int(os.environ[k]) for k in ("FIREWALL_ID", "LKE_CLUSTER_ID", "LKE_POOL_ID"))
    namespace = quote(os.environ["POD_NAMESPACE"], safe="")
    name = quote(os.environ["STATUS_NAME"], safe="")
    route = f"api/v1/namespaces/{namespace}/configmaps/{name}"
    kube_context = ssl.create_default_context(cafile=str(KUBE_CREDENTIALS / "ca.crt"))
    kube = client("https://kubernetes.default.svc", KUBE_CREDENTIALS / "token", kube_context)
    linode = client("https://api.linode.com/v4", LINODE_TOKEN)
    while True:
        try:
            nodes = reconcile(linode, kube, account, firewall, cluster, pool)
        except (URLError, OSError, ValueError, KeyError) as exc:
            print(f"Firewall verification failed: {exc}", flush=True)
            nodes = {}
        status = {"id": firewall, "pool": pool, "expires": int(time.time()) + SNAPSHOT_TTL, "nodes": nodes}
        try:
            kube(route, method="PATCH", payload={"data": {"status.json": json.dumps(status)}})
        except (URLError, OSError, ValueError) as exc:
            print(f"Publishing firewall verification failed: {exc}", flush=True)
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
