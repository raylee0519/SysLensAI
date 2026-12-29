"""Turns on Sysmon and downloads the model and llama.cpp. Called only after the user agreed (see gui.py).

progress(text, fraction) is told what is happening; fraction is None when it is not known.
"""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import urllib.request
import zipfile

from paths import DATA, FROZEN, HOME, RESOURCES

# Detect Model is Qwen3.5-4B (Apache 2.0) under our own name, not trained by us. This file is quantized the
# same way as the one we evaluated: static Q4_K_M, unmodified official weights.
# The sha256 pins this exact file, so a changed upload is refused.
MODEL_URL = "https://huggingface.co/munimentai/Qwen3.5-4B-GGUF/resolve/main/qwen3.5-4b-Q4_K_M.gguf"
MODEL_SIZE = 2783446784
MODEL_SHA = "5ca0d868d45462e33c7671740bbd97b1ec4d38834827609fcd1a3f726cf49649"
LLAMA_TAG = "b12939"
LLAMA_API = f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{LLAMA_TAG}"

MODEL = HOME / "models" / "detect-model.gguf"
LLAMA = HOME / "llama"
GPU_PART = LLAMA / "ggml-vulkan.dll"  # present only in the GPU version
SYSMON_CONFIG = (RESOURCES if FROZEN else HOME / "app") / "sysmon-config.xml"


def open_url(url, start=0):
    headers = {"User-Agent": "SysLens"}
    if start:
        headers["Range"] = f"bytes={start}-"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)


def download(url, dest, size, sha, progress, label):
    """Download to dest; continues an interrupted download and keeps the file only if its sha256 is right."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    if shutil.disk_usage(dest.parent).free < size - have + 500_000_000:
        raise RuntimeError(f"not enough free disk space ({size / 1e9:.1f} GB needed)")
    if have < size:
        with open_url(url, have) as r:
            if have and r.status != 206:  # the server sends the whole file again
                have = 0
            with open(part, "ab" if have else "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    have += len(chunk)
                    progress(f"Downloading {label}: {have / 1e9:.2f} of {size / 1e9:.2f} GB", have / size)
    if have < size:
        raise RuntimeError("the connection ended early; try again to continue where it stopped")
    progress(f"Checking {label}", None)
    digest = hashlib.sha256()
    with open(part, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != sha:
        part.unlink()
        raise RuntimeError(f"{dest.name} is not the expected file and was deleted")
    part.replace(dest)


def get_model(progress):
    download(MODEL_URL, MODEL, MODEL_SIZE, MODEL_SHA, progress, "Detect Model")


def get_llama(progress, gpu=False):
    """The CPU version, or with gpu the Vulkan version, which works on NVIDIA, AMD and Intel and includes the CPU."""
    progress("Looking up llama.cpp", None)
    arch = "arm64" if platform.machine().upper() == "ARM64" else "x64"
    kind = "vulkan" if gpu and arch == "x64" else "cpu"
    name = f"llama-{LLAMA_TAG}-bin-win-{kind}-{arch}.zip"
    with open_url(LLAMA_API) as r:
        asset = next((x for x in json.load(r)["assets"] if x["name"] == name), None)
    if not asset or not str(asset.get("digest")).startswith("sha256:"):
        raise RuntimeError(f"{name} with a checksum was not found on GitHub")
    archive = LLAMA / name
    download(asset["browser_download_url"], archive, asset["size"], asset["digest"].split(":")[1], progress, "llama.cpp")
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():  # flat, whatever folder the archive uses inside
            file = os.path.basename(info.filename.replace("\\", "/"))
            if file:
                with z.open(info) as src, open(LLAMA / file, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    archive.unlink()
    try:
        ok = subprocess.run([str(LLAMA / "llama-server.exe"), "--version"], capture_output=True, timeout=60,
                            creationflags=subprocess.CREATE_NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    if not ok:
        (LLAMA / "llama-server.exe").unlink(missing_ok=True)
        raise RuntimeError("llama.cpp does not start; it may need the Microsoft Visual C++ runtime "
                           "(winget install Microsoft.VCRedist.2015+.x64)")


def turn_on_sysmon(progress):
    progress("Turning on Sysmon. This can take a few minutes.", None)
    ps = ["powershell.exe", "-NoProfile", "-Command",
          "$ErrorActionPreference='Stop';"
          "$r=Enable-WindowsOptionalFeature -Online -FeatureName Sysmon -NoRestart; if($r.RestartNeeded){exit 3}"]
    code = subprocess.run(ps, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).returncode  # its messages are in the language of Windows
    if code == 3:
        raise RuntimeError("Windows must restart first; restart the PC, then open SysLens AI again")
    if code:
        raise RuntimeError("Windows could not turn on Sysmon; this version may not have it, a Windows update may add it")
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "sysmon.exe")
    r = subprocess.run([exe, "-accepteula", "-i", str(SYSMON_CONFIG)], capture_output=True, text=True,
                       errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode:
        said = [x.strip() for x in (r.stdout + r.stderr).splitlines() if x.strip() and x.isascii()]
        raise RuntimeError("Sysmon did not start: " + (said[-1] if said else f"code {r.returncode}"))
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "sysmon_turned_on").touch()  # the uninstaller offers to turn it off again only in this case
