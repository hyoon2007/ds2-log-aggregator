# DS2 Log Collector documentation

Start with the [installation and operations README](README.md) for DNS and certificate choices and deployment defaults.

The installers keep DS2 on public HTTPS and use HTTP between NGINX and the collectors. A NetworkPolicy restricts collector TCP port 8443 to the installation's NGINX pods in the same namespace.

- macOS and Linux — [Installer TAR.GZ](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-log-aggregator-installer.tar.gz), [English Word guide](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-install-en-macos-linux-rev2.docx), [한국어 Word guide](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-install-ko-macos-linux-rev2.docx)
- Windows 11 x64 test build — [Test ZIP](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-log-aggregator-installer-windows-x64.zip), [English Word guide](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-install-en-windows-rev2.docx), [한국어 Word guide](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.2/ds2-install-ko-windows-rev2.docx)
- [English test results](TEST_RESULTS.en.md)

The Windows build is for testing. End-to-end installation on Windows hardware or a Windows VM remains unverified.
