# DS2 Log Collector installation on Windows

Open the accompanying Windows installation guide and follow the steps in PowerShell. Use the native Windows versions of Terraform, Helm 3, kubectl, and Python.

Extract the Windows ZIP. In PowerShell, open the extracted project directory, create a Python virtual environment, and check the installer commands:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
py -3.13 -m venv .venv
$Python = Join-Path $PWD '.venv\Scripts\python.exe'
& $Python -m pip install -r scripts/requirements.txt
& $Python ./scripts/aggregator --help
```

Keep your installation directory and `.env` accessible only to installation administrators. Set `LINODE_TOKEN` and run `& $Python ./scripts/aggregator account` to verify the account and obtain its EUUID. Set `bucket_name`, `endpoint`, `access_key`, and `secret_key` for Object Storage. Set `DS2_USERNAME` and `DS2_PASSWORD` to the same Basic authentication credentials used by the DS2 destination.

After filling in the configuration files, run preflight:

```powershell
& $Python ./scripts/aggregator preflight
```

Use the same PowerShell command format for `plan`, `apply`, `prepare-kubeconfig`, `expose`, `register-secrets`, `deploy`, `verify`, and `smoke`. Follow the Windows installation guide for the required inputs, the DNS and TLS steps, and the success checks after each command.
