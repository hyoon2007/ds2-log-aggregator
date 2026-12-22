# DS2 Log Collector Installer

On Windows 11 x64, extract `ds2-log-aggregator-installer-windows-x64.zip`, open PowerShell in the extracted folder, and run `.\install.cmd`. The included `uv.exe` prepares Python and its dependencies in your user directory. The installer uses native Windows deployment tools without WSL. The Windows end-to-end installation check remains pending.

On macOS or glibc-based Linux on 64-bit Intel, AMD, or ARM systems, extract `ds2-log-aggregator-installer.tar.gz`, open a terminal in the extracted folder, and run:

```sh
./install
```

The installer prepares Python 3.12, Terraform 1.9.8, Helm 3.19.0, and the kubectl version that matches the selected LKE version (1.36 or 1.37). The installation workstation needs internet access. Verify the archive against the SHA-256 in the accompanying Word guide.

The collector uses the public `collector-drain` v0.4.0 image pinned by digest in `Source/deploy/values/customer.yaml`.

DS2 connects to the public NGINX endpoint over HTTPS. Within Kubernetes, NGINX connects to the collector over HTTP. A NetworkPolicy restricts access to the collector's TCP 8443 port to the installation's NGINX pods in the same namespace. Use a cluster network plugin that enforces Kubernetes NetworkPolicy.

1. Start a new installation or resume a saved installation. Enter the values at the prompts, or put copies of `.env.example` and `installation.example.json` named `.env` and `installation.json` in the current folder. The installer hides token and password input.
2. Confirm the Linode account. Choose whether to create or reuse the LKE cluster and Object Storage bucket independently, and select a [certificate mode](#dns-and-https). Review and approve the Terraform plan. For a new bucket, separately approve a bucket-scoped read/write key or enter an existing key.
3. Ask the DNS administrator to create the A record displayed by the installer. Follow the prompts for the selected certificate mode.
4. Check the HTTPS intake and Object Storage results separately. The installer reports HTTP 200 responses and counts stored, missing, duplicate, and changed test lines. Once verification passes, use the printed HTTPS URL and the same Basic authentication credentials in the DS2 destination.

## DNS and HTTPS

The DNS administrator creates the A record for the NodeBalancer address in both modes. DNS-01 verifies control of the ingestion domain by checking a TXT record at `_acme-challenge.<hostname>`. [Let’s Encrypt DNS-01 challenge](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge)

- **Manual DNS-01.** Add the TXT record displayed by the installer. Before expiry, reopen the completed installation, choose **Renew the manual HTTPS certificate?**, and add the new TXT record when prompted.
- **Automatic DNS-01 with cert-manager.** cert-manager creates and removes the TXT record using the DNS provider’s API and manages issuance and renewal. Reloader restarts NGINX when cert-manager updates the TLS Secret.

For automatic DNS-01, select **Configure Cloudflare DNS** and enter the zone, contact email, and an API token with DNS Edit and Zone Read access for the zone. You can also reference an existing Secret. For providers such as Akamai DNS or Amazon Route 53, ask the cluster administrator to prepare a production Let’s Encrypt DNS-01 issuer. Select its kind and enter its name in the installer. An `Issuer` lives in the collector namespace. A `ClusterIssuer` can be referenced from multiple namespaces. [DNS providers](https://cert-manager.io/docs/configuration/acme/dns01/#supported-dns01-providers) · [Issuer scope](https://cert-manager.io/docs/concepts/issuer/#namespaces)

## Operation and recovery

The integrated installation starts with two collector pods and allows KEDA to scale to five. The per-pod targets are 250 authenticated POSTs/s and 4,700,000 gzip bytes/s (4.7 MB/s), measured over two minutes. Either metric can request more pods. LKE scales the worker pool separately. One collector pod is scheduled per worker.

NGINX keeps up to 128 idle internal HTTP connections per NGINX worker for eight seconds. The collector TCP 8443 listen backlog is 256. The CPU limits are 500m for NGINX and 1500m for the safe scale-down sidecar. Vector batches by 5 seconds or 50 MB and allows 5 S3 PUT requests per second with up to 2 concurrent PUTs per collector pod.

When attaching an existing Cloud Firewall, the installer lists inbound rules that allow all IPv4 or IPv6 sources. Approve each public ICMP rule your organization has authorized. If any other protocol is open to all sources, restrict its source ranges in Cloud Manager before continuing. The installer checks the rules again before provisioning.

For a new standard LKE cluster, choose whether to restrict Kubernetes API access with the Control Plane ACL. If you enable it, enter the administrator's public IPv4 CIDRs separated by commas. With an approved Cloud Firewall, the worker NodePort defaults to TCP 30443. The firewall must allow the selected port from the NodeBalancer backend network (`192.168.255.0/24`). The separate Linode API token for firewall management needs Account, LKE, and Linodes Read Only and Firewalls Read/Write.

Protect the installation directory. Its `.env` and `.runtime` files contain credentials, certificate keys, and Terraform state. Press Ctrl+C to stop. Run the same installer and select the saved installation to resume. If Terraform was interrupted during apply, review a fresh plan before continuing.

For storage verification, **Check stored logs for the same test** reuses the test ledger. **Send new test logs** starts a new test.
