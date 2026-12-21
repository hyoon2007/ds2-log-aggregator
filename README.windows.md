# Install the DS2 Log Collector on Windows

Use Windows 11 x64 on Intel or AMD with internet access. Download the test ZIP and its matching Word guide. DS2 connects to NGINX over public HTTPS, and NGINX connects to the collectors over internal HTTP. A NetworkPolicy restricts collector TCP port 8443 to the installation's NGINX pods in the same namespace. [Windows 11 x64 test ZIP](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-log-aggregator-installer-windows-x64.zip)

Extract the ZIP, open PowerShell in the folder containing `install.cmd`, and run:

```powershell
.\install.cmd
```

The bundled `uv.exe` sets up Python and its packages in your user directory. The installer downloads the native Windows editions of Terraform, Helm, and kubectl. Use your normal Windows account and existing PowerShell. The package needs no WSL.

Review the Linode account and Terraform plan before approving changes. Use **Save and exit** to stop at plan review. To resume, run the same command and select the saved installation. In a completed installation, check both the count of HTTP 200 responses and the count of matching records in Object Storage before connecting DS2. The installation directory is under `%LOCALAPPDATA%\DS2 Installer` by default. Keep its credentials, certificate keys, and Terraform state private.

The Windows archive and shared installer tests were checked. End-to-end installation on Windows hardware or a Windows VM remains unverified. The Word guides cover the screens, examples, and checksums. The main README describes the shared settings. [English Word guide](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-install-en-windows-rev2.docx) · [한국어 Word guide](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-install-ko-windows-rev2.docx) · [Installation and operations README](README.md)
