# Install the DS2 Log Collector on Windows

Use Windows 11 x64 on Intel or AMD with internet access. Get `ds2-log-aggregator-installer-windows-x64.zip` and its Word guide. Extract the ZIP, open PowerShell in the folder containing `install.cmd`, and run:

```powershell
.\install.cmd
```

The bundled `uv.exe` sets up Python and its packages in your user directory. The installer downloads the native Windows editions of Terraform, Helm, and kubectl. Use your normal Windows account and existing PowerShell. The package needs no WSL.

Review the Linode account and Terraform plan before approving changes. Use **Save and exit** to stop at plan review. To resume, run the same command and select the saved installation. In a completed installation, check both the count of HTTP 200 responses and the count of matching records in Object Storage before connecting DS2. The installation directory is under `%LOCALAPPDATA%\DS2 Installer` by default. Keep its credentials, certificate keys, and Terraform state private.

The Windows archive and shared installer tests were checked. The end-to-end Windows installation check remains pending. For the screens, examples, and checksums, use the [English Word guide](guides/ds2-install-en-windows.docx) or the [한국어 Word guide](guides/ds2-install-ko-windows.docx). See the [installation and operations README](README.md) for the shared settings.
