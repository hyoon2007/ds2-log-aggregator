# DS2 Log Collector Installer

Use the same archive on macOS and glibc-based Linux on 64-bit Intel, AMD, or ARM systems. Extract `ds2-log-aggregator-installer.tar.gz`, open a terminal in the extracted folder, and run:

```sh
./install
```

The installer prepares Python, Terraform, Helm, and the kubectl version that matches the selected LKE version. The installation workstation needs internet access. The installer uses your user directory.

1. Start a new installation or resume a saved installation. Enter the values at the prompts, or put copies of `.env.example` and `installation.example.json` named `.env` and `installation.json` in the current folder. The installer hides token and password input.
2. Confirm the Linode account. Choose whether to create or reuse the LKE cluster and Object Storage bucket independently. Review the Terraform plan and approve it to provision the resources. For a new bucket, separately approve a bucket-scoped read/write key or enter an existing key.
3. Create the DNS A record shown by the installer. After DNS checks and acceptance of the Let's Encrypt terms, create the TXT record shown for DNS-01 validation. The installer checks DNS, obtains the certificate, and deploys the collectors. The manual DNS procedure also requires a TXT record during certificate renewal.
4. Check the HTTPS intake and Object Storage results separately. The installer reports HTTP 200 responses and counts stored, missing, duplicate, and changed test lines. Once verification passes, use the printed HTTPS URL and the same Basic authentication credentials in the DS2 destination.

The integrated installation starts with two collectors and allows KEDA to scale to five. The default targets are 5 authenticated POST requests per second or 3,000,000 gzip bytes per second per collector, measured over two minutes. LKE scales the worker pool separately. One collector is scheduled per worker.

Protect the installation directory. Its `.env` and `.runtime` files contain credentials, certificate keys, and Terraform state. Press Ctrl+C to stop. Run the same installer and select the saved installation to resume. If Terraform was interrupted during apply, review a fresh plan before continuing.
