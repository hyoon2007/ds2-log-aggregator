"""Install pinned command line tools in the app's own directory."""

import hashlib
import io
from pathlib import Path
import platform
import tarfile
from urllib.request import urlopen
import zipfile


TERRAFORM = "1.9.8"
HELM = "3.19.0"
KUBECTL = {"1.36": "1.36.0", "1.37": "1.37.0"}


def download(url):
    with urlopen(url, timeout=45) as response:
        return response.read()


def checked_download(url, checksum_url, filename=None):
    checksums = download(checksum_url).decode().splitlines()
    if filename:
        valid = [parts[0] for row in checksums if (parts := row.split()) and parts[-1] == filename]
        if len(valid) != 1:
            raise ValueError(f"{filename} is missing from the published checksum list.")
        expected, = valid
    else:
        expected = checksums[0].split()[0]
    payload = download(url)
    if hashlib.sha256(payload).hexdigest() != expected.lower():
        raise ValueError("The download checksum did not match. Try again.")
    return payload


def tools(folder, k8s_version, notify):
    system = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}.get(platform.system())
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64", "amd64": "amd64"}.get(platform.machine().lower())
    windows = system == "windows"
    if not system or not arch or (windows and arch != "amd64"):
        raise ValueError("Use macOS or Linux on 64-bit Intel/AMD or ARM, or Windows on 64-bit Intel/AMD.")
    suffix = ".exe" if windows else ""
    kubectl = KUBECTL[k8s_version]
    target = f"{system}-{arch}"
    folder = Path(folder) / f"{target}-{TERRAFORM}-{HELM}-{kubectl}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    def install(name, source):
        name += suffix
        path = folder / name
        if path.is_file():
            return
        notify(f"Downloading and verifying {name}")
        payload = source()
        staged = path.with_suffix(".download")
        staged.write_bytes(payload)
        staged.chmod(0o700)
        staged.replace(path)

    def terraform():
        base = f"https://releases.hashicorp.com/terraform/{TERRAFORM}/terraform_{TERRAFORM}"
        name = f"terraform_{TERRAFORM}_{system}_{arch}.zip"
        payload = checked_download(base + f"_{system}_{arch}.zip", base + "_SHA256SUMS", name)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            return archive.read("terraform" + suffix)

    def helm():
        extension = "zip" if windows else "tar.gz"
        url = f"https://get.helm.sh/helm-v{HELM}-{target}.{extension}"
        payload = checked_download(url, url + ".sha256sum")
        if windows:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                return archive.read(f"{target}/helm.exe")
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            return archive.extractfile(f"{target}/helm").read()

    kubectl_url = f"https://dl.k8s.io/release/v{kubectl}/bin/{system}/{arch}/kubectl{suffix}"
    install("terraform", terraform)
    install("helm", helm)
    install("kubectl", lambda: checked_download(kubectl_url, kubectl_url + ".sha256"))
    return folder
