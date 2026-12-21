# DS2 Log Collector Installer

On Windows 11 x64, extract `ds2-log-aggregator-installer-windows-x64.zip`, open PowerShell in the extracted folder, and run `.\install.cmd`. The included `uv.exe` prepares Python and its dependencies in your user directory. The installer uses native Windows deployment tools without WSL. The Windows end-to-end installation check remains pending.

On macOS or glibc-based Linux on 64-bit Intel, AMD, or ARM systems, extract `ds2-log-aggregator-installer.tar.gz`, open a terminal in the extracted folder, and run:

```sh
./install
```

The installer prepares Python 3.12, Terraform 1.9.8, Helm 3.19.0, and the kubectl version that matches the selected LKE version (1.36 or 1.37). The installation workstation needs internet access. Verify the archive against the SHA-256 in the accompanying Word guide.

The collector uses the public `collector-drain` v0.4.0 image pinned by digest in `Source/deploy/values/customer.yaml`.

1. Start a new installation or resume a saved installation. Enter the values at the prompts, or put copies of `.env.example` and `installation.example.json` named `.env` and `installation.json` in the current folder. The installer hides token and password input.
2. Confirm the Linode account. Choose whether to create or reuse the LKE cluster and Object Storage bucket independently. Review the Terraform plan and approve it to provision the resources. For a new bucket, separately approve a bucket-scoped read/write key or enter an existing key.
3. Create the DNS A record shown by the installer. With **Manual DNS-01**, enter the TXT record shown after accepting the Let's Encrypt terms. Choose this option if DNS API access is unavailable. With **Automatic DNS-01 with cert-manager**, select a preconfigured production Let's Encrypt DNS-01 Issuer or ClusterIssuer, or give the installer a Cloudflare zone, contact email, and scoped DNS token or existing Secret. cert-manager presents the TXT challenge and renews the certificate in Kubernetes. Reloader rolls NGINX when cert-manager updates the TLS Secret.
4. Check the HTTPS intake and Object Storage results separately. The installer reports HTTP 200 responses and counts stored, missing, duplicate, and changed test lines. Once verification passes, use the printed HTTPS URL and the same Basic authentication credentials in the DS2 destination.

The integrated installation starts with two collectors and allows KEDA to scale to five. The default targets are 5 authenticated POST requests per second or 3,000,000 gzip bytes per second per collector, measured over two minutes. LKE scales the worker pool separately. One collector is scheduled per worker.

When attaching an existing Cloud Firewall, the installer lists inbound rules that allow all IPv4 or IPv6 sources. Approve each public ICMP rule your organization has authorized. If any other protocol is open to all sources, restrict its source ranges in Cloud Manager before continuing. The installer checks the rules again before provisioning.

For a new standard LKE cluster, choose whether to restrict Kubernetes API access with the Control Plane ACL. If you enable it, enter the administrator's public IPv4 CIDRs separated by commas. With an approved Cloud Firewall, the worker NodePort defaults to TCP 30443. The firewall must allow the selected port from the NodeBalancer backend network (`192.168.255.0/24`). The separate Linode API token for firewall management needs Account, LKE, and Linodes Read Only and Firewalls Read/Write.

Protect the installation directory. Its `.env` and `.runtime` files contain credentials, certificate keys, and Terraform state. Press Ctrl+C to stop. Run the same installer and select the saved installation to resume. If Terraform was interrupted during apply, review a fresh plan before continuing.

For manual certificate renewal, reopen the completed installation and select **Renew the manual HTTPS certificate?**. For storage verification, **Check stored logs for the same test** reuses the test ledger. **Send new test logs** starts a new test.
