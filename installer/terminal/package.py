"""Package the shared installer for macOS, Linux, and Windows."""

import argparse
import gzip
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
VERSION = "0.11.29"
BOOTSTRAPS = {
    "darwin-arm64": ("aarch64-apple-darwin", "61c04acc52a33ef0f331e494bdfbedcdb6c26c6970c022ed3699e5860f8930e3"),
    "darwin-amd64": ("x86_64-apple-darwin", "c4c4de482da9ccdd076dc4fb5cfe7b740609029385c72f58606be3153602387d"),
    "linux-arm64": ("aarch64-unknown-linux-gnu", "94500fb064ae3c971a873cba64d94694c50677e0a4dbf78735c80509e7429919"),
    "linux-amd64": ("x86_64-unknown-linux-gnu", "04f8b82f5d47f0512dcd32c67a4a6f16a0ea27c81537c338fd0ad6b23cebe829"),
}
WINDOWS_BOOTSTRAP = ("x86_64-pc-windows-msvc", "a047d55651bc3e0ca24595b25ec4cfcb10f9dca9fb56514e661269b37d4fae68")
ENGINE = ("scripts/aggregator", "scripts/archive.py", "infra/.terraform.lock.hcl", "infra/main.tf",
          "infra/modules/linode-aggregator/main.tf", "infra/environments/customer/terraform.tfvars.example.json",
          "infra/environments/customer/connection.example.json", "deploy/values/customer.yaml")
ARCHIVE_ROOT = "ds2-log-aggregator-installer"


def fetch(url):
    with urlopen(url, timeout=45) as response:
        return response.read()


def pinned_uv(cache, target, digest, *, windows=False):
    artifact = f"uv-{target}.{'zip' if windows else 'tar.gz'}"
    path = cache / artifact
    data = path.read_bytes() if path.exists() else fetch(f"https://github.com/astral-sh/uv/releases/download/{VERSION}/{artifact}")
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"uv archive checksum mismatch: {artifact}")
    if not path.exists():
        path.write_bytes(data)
    if windows:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            binary, = (name for name in archive.namelist() if name.rsplit("/", 1)[-1] == "uv.exe")
            return archive.read(binary)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        binary = archive.extractfile(f"uv-{target}/uv").read()
    return binary


def common_files():
    for name in ("README.md", ".env.example", "installation.example.json"):
        yield name, (HERE / name).read_bytes()
    for name in ("terminal.py", "installation_workflow.py", "certificates.py", "managed_tls.py", "toolchain.py", "requirements.lock"):
        yield "Source/" + name, (HERE / name).read_bytes()
    chart = sorted(p for p in (ROOT / "deploy/charts/aggregator").rglob("*")
                   if p.is_file() and not any(part.startswith((".", "__")) for part in p.relative_to(ROOT).parts))
    for source in [*(ROOT / name for name in ENGINE), *chart]:
        yield "Source/" + source.relative_to(ROOT).as_posix(), source.read_bytes()


def notices(cache):
    for name in ("LICENSE-APACHE", "LICENSE-MIT"):
        notice = cache / name
        if not notice.exists():
            notice.write_bytes(fetch(f"https://raw.githubusercontent.com/astral-sh/uv/{VERSION}/{name}"))
        yield f"Bootstrap/{name}", notice.read_bytes()


def package(output, *, windows=False):
    cache = ROOT / ".runtime/terminal-installer" / f"uv-{VERSION}"
    cache.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        path = Path(temporary) / output.name
        if windows:
            with zipfile.ZipFile(path, "w") as archive:
                def add(name, data):
                    archive.writestr(zipfile.ZipInfo(f"{ARCHIVE_ROOT}/{name}"), data, compress_type=zipfile.ZIP_DEFLATED)

                launcher = (HERE / "install.cmd").read_text(encoding="ascii")
                add("install.cmd", launcher.replace("\n", "\r\n").encode("ascii"))
                for name, data in (*common_files(), *notices(cache)):
                    add(name, data)
                add("Bootstrap/windows-amd64/uv.exe", pinned_uv(cache, *WINDOWS_BOOTSTRAP, windows=True))
            os.replace(path, output)
            print(output)
            return
        with path.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed, \
             tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            def add(name, data, mode=0o644):
                info = tarfile.TarInfo(f"{ARCHIVE_ROOT}/{name}")
                info.size, info.mode = len(data), mode
                archive.addfile(info, io.BytesIO(data))

            add("install", (HERE / "install").read_bytes(), 0o755)
            for name, data in (*common_files(), *notices(cache)):
                add(name, data)
            for platform, (target, digest) in BOOTSTRAPS.items():
                add(f"Bootstrap/{platform}/uv", pinned_uv(cache, target, digest), 0o755)
        os.replace(path, output)
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    archive = f"{ARCHIVE_ROOT}-windows-x64.zip" if args.windows else f"{ARCHIVE_ROOT}.tar.gz"
    package((args.output or ROOT / "dist/terminal-installer" / archive).resolve(), windows=args.windows)
