"""Everything that needs Windows: live Sysmon events, existing entries, task actions, signatures, toasts."""
import json
import ntpath
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET

CHANNEL = "Microsoft-Windows-Sysmon/Operational"
IDS = "(EventID=1 or EventID=11 or EventID=12 or EventID=13 or EventID=14)"
TASK_DIR = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Tasks")
RUN_PATHS = [r"Software\Microsoft\Windows\CurrentVersion", r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion"]
RUN_KEYS = ["Run", "RunOnce", r"Policies\Explorer\Run"]
# Windows programs that run whatever they are given: their own signature says nothing about the payload
HOSTS = {"cmd.exe", "powershell.exe", "pwsh.exe", "rundll32.exe", "regsvr32.exe", "mshta.exe", "wscript.exe",
         "cscript.exe", "msiexec.exe", "svchost.exe", "schtasks.exe", "conhost.exe", "forfiles.exe", "explorer.exe"}


# ---------------------------------------------------------------- events
def is_fast_gpu(name):
    return bool(re.search(r"NVIDIA|Radeon\W*(TM)?\W*(RX|Pro|VII)\b|Arc\W.*\b[AB]\d{2,3}", name, re.I))


def parse_event(xml):
    """Event XML -> (record id, event id, data)."""
    root = ET.fromstring(xml)
    ns = {"e": root.tag[1:].split("}")[0]}
    data = {d.get("Name"): d.text or "" for d in root.iterfind("e:EventData/e:Data", ns)}
    return (int(root.findtext("e:System/e:EventRecordID", namespaces=ns)),
            int(root.findtext("e:System/e:EventID", namespaces=ns)), data)


def query(where):
    """Yield matching Sysmon events, oldest first."""
    import win32evtlog as ev
    h = ev.EvtQuery(CHANNEL, ev.EvtQueryChannelPath | ev.EvtQueryForwardDirection, f"*[System[{where}]]")
    while True:
        batch = ev.EvtNext(h, 64)
        if not batch:
            return
        for x in batch:
            try:
                yield parse_event(ev.EvtRender(x, ev.EvtRenderEventXml))
            except ET.ParseError:
                continue


DISPLAY_ADAPTERS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


def gpu_name(needs_mib):
    """Name of a fast graphics card with enough memory for the model, or None.

    Read from the registry: in many laptops the card is not connected to a screen, and then Windows leaves
    it out of the list of display devices."""
    import winreg as wr
    try:
        with wr.OpenKey(wr.HKEY_LOCAL_MACHINE, DISPLAY_ADAPTERS) as k:
            subs = [wr.EnumKey(k, i) for i in range(wr.QueryInfoKey(k)[0])]
    except OSError:
        return None
    for sub in subs:
        try:
            with wr.OpenKey(wr.HKEY_LOCAL_MACHINE, f"{DISPLAY_ADAPTERS}\\{sub}") as k:
                name = str(wr.QueryValueEx(k, "DriverDesc")[0])
                memory = wr.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]
        except OSError:
            continue
        if is_fast_gpu(name) and isinstance(memory, int) and memory >> 20 >= needs_mib:
            return name
    return None


def sysmon_running():
    try:
        out = powershell("(Get-Service -Name Sysmon* -ErrorAction SilentlyContinue).Status")
    except (OSError, subprocess.SubprocessError):
        return False
    return "Running" in out


def sysmon_installed():
    try:
        return bool(powershell("(Get-Service -Name Sysmon* -ErrorAction SilentlyContinue).Name"))
    except (OSError, subprocess.SubprocessError):
        return True  # unknown: treat as present, so that nothing is changed


def last_record_id():
    import win32evtlog as ev
    h = ev.EvtQuery(CHANNEL, ev.EvtQueryChannelPath | ev.EvtQueryReverseDirection, "*")
    batch = ev.EvtNext(h, 1)
    return parse_event(ev.EvtRender(batch[0], ev.EvtRenderEventXml))[0] if batch else 0


def recent_processes(minutes=60):
    return query(f"EventID=1 and TimeCreated[timediff(@SystemTime) <= {minutes * 60000}]")


def new_events(after):
    return query(f"{IDS} and EventRecordID > {after}")


# ---------------------------------------------------------------- entries that already exist
def snapshot():
    """{"kind|name": command or None}, named exactly as the pipeline names them."""
    import winreg as wr
    known = {}

    def values(root, path):
        try:
            with wr.OpenKey(root, path) as k:
                for i in range(wr.QueryInfoKey(k)[1]):
                    name, val, _ = wr.EnumValue(k, i)
                    yield name, str(val)
        except OSError:
            return

    def subkeys(root, path):
        try:
            with wr.OpenKey(root, path) as k:
                return [wr.EnumKey(k, i) for i in range(wr.QueryInfoKey(k)[0])]
        except OSError:
            return []

    roots = [("HKLM", wr.HKEY_LOCAL_MACHINE, "")] + [
        ("HKU", wr.HKEY_USERS, sid + "\\") for sid in subkeys(wr.HKEY_USERS, "") if not sid.endswith("_Classes")]
    for hive, root, prefix in roots:
        for base in RUN_PATHS:
            for key in RUN_KEYS:
                for name, val in values(root, f"{prefix}{base}\\{key}"):
                    known[f"run_key|{hive}\\{key.lower()}\\{name.lower() or '(empty name)'}"] = val
    services = r"SYSTEM\CurrentControlSet\Services"
    for name in subkeys(wr.HKEY_LOCAL_MACHINE, services):
        vals = {n.lower(): v for n, v in values(wr.HKEY_LOCAL_MACHINE, f"{services}\\{name}")}
        dll = {n.lower(): v for n, v in values(wr.HKEY_LOCAL_MACHINE, f"{services}\\{name}\\Parameters")}
        if "imagepath" in vals or "type" in vals:
            known[f"service|{name.lower()}"] = dll.get("servicedll") or vals.get("imagepath")
    for folder, _, files in os.walk(TASK_DIR):
        for f in files:
            name = os.path.relpath(os.path.join(folder, f), TASK_DIR).lower()
            known[f"scheduled_task|{name}"] = task_action(name)
    return known


# ---------------------------------------------------------------- services
COPY_RX = re.compile(r"(.+)_[0-9a-f]{4,16}", re.I)
IS_TEMPLATE, IS_COPY = 0x40, 0x80  # flags in the Type of a service


def service(name):
    """{"type", "imagepath", "servicedll", "failurecommand"} of a service, or None if it does not exist."""
    import winreg as wr
    out = dict.fromkeys(("type", "imagepath", "servicedll", "failurecommand"))
    path = rf"SYSTEM\CurrentControlSet\Services\{name}"
    for sub, wanted in (("", ("type", "imagepath", "servicedll", "failurecommand")), (r"\Parameters", ("servicedll",))):
        try:
            with wr.OpenKey(wr.HKEY_LOCAL_MACHINE, path + sub) as k:
                for value in wanted:
                    try:
                        out[value] = wr.QueryValueEx(k, value)[0]
                    except OSError:
                        pass
        except OSError:
            if not sub:
                return None
    return out


def recorded_service(case):
    """The same facts from the recorded events, for a service that is already gone."""
    out = dict.fromkeys(("type", "imagepath", "servicedll", "failurecommand"))
    for e in (case.get("model_input") or {}).get("events", []):
        m = re.search(r"\\services\\[^\\]+\\(?:parameters\\)?([^\\]+)$", e.get("TargetObject") or "", re.I)
        value = m and m.group(1).lower()
        if e.get("event_id") == 13 and value in out:
            number = re.fullmatch(r"DWORD \((0x[0-9a-f]+)\)", e.get("Details") or "", re.I)
            out[value] = int(number.group(1), 16) if number else e.get("Details")
    return out


def same_command(a, b):
    def plain(x):
        return " ".join(os.path.expandvars(str(x or "")).lower().split())
    return plain(a) == plain(b)


def is_windows_copy(case):
    """True for the copy of a service that Windows makes for each sign-in (AarSvc -> AarSvc_5f4b1).

    The name only finds the original. The copy must run exactly what the original runs."""
    m = COPY_RX.fullmatch(case["item"]) if case["mechanism"] == "service" else None
    original = service(m.group(1)) if m else None
    if not original or not isinstance(original["type"], int) or original["type"] & (IS_TEMPLATE | IS_COPY) != IS_TEMPLATE:
        return False
    if case["case_type"] == "remove":
        return any(original[x] and same_command(case["runs"], original[x]) for x in ("imagepath", "servicedll"))
    copy = service(case["item"]) or recorded_service(case)
    return (isinstance(copy["type"], int) and bool(copy["type"] & IS_COPY)
            and bool(copy["imagepath"]) and same_command(copy["imagepath"], original["imagepath"])
            and (not copy["servicedll"] or same_command(copy["servicedll"], original["servicedll"]))
            and (not copy["failurecommand"] or same_command(copy["failurecommand"], original["failurecommand"])))


_task_cache = {}  # path -> (modified time, size, command): only changed definitions are read again


def task_action(name):
    """Command(s) of a scheduled task, from its definition file."""
    path = os.path.normpath(os.path.join(TASK_DIR, name))
    if not path.lower().startswith(TASK_DIR.lower() + os.sep):
        return None
    try:
        st = os.stat(path)
        if _task_cache.get(path, (0, 0))[:2] == (st.st_mtime_ns, st.st_size):
            return _task_cache[path][2]
        if st.st_size > 1_000_000:
            return None
        root = ET.fromstring(open(path, "rb").read())
    except (OSError, ET.ParseError, ValueError):
        return None
    out = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "Exec":
            part = {c.tag.rsplit("}", 1)[-1]: (c.text or "").strip() for c in node}
            out.append(" ".join(x for x in (part.get("Command"), part.get("Arguments")) if x))
        elif tag == "ComHandler":
            cid = next((c.text for c in node if c.tag.endswith("ClassId")), "")
            out.append(f"COM handler {cid}")
    command = " ; ".join(out) or None
    _task_cache[path] = (st.st_mtime_ns, st.st_size, command)
    return command


# ---------------------------------------------------------------- signature of the program that will run
def program_path(command):
    """Path of the program in a command line, or None."""
    c = os.path.expandvars((command or "").strip())
    m = re.match(r'"([^"]+)"', c) or re.match(r"(.+?\.(?:exe|dll|sys|com|scr|bat|cmd|ps1|vbs|js))(?=[\s,]|$)", c, re.I)
    p = m.group(1) if m else c.split(" ")[0]
    p = re.sub(r"^\\\?\?\\", "", p)
    root = os.environ.get("SystemRoot", r"C:\Windows")
    p = re.sub(r"^\\systemroot\\", lambda _: root + "\\", p, flags=re.I)
    if re.match(r"system32\\", p, re.I):
        p = root + "\\" + p
    elif p and not re.match(r"[a-z]:\\|\\\\", p, re.I):
        name = p if "." in p else p + ".exe"  # no folder given: explorer.exe and regedit.exe are not in System32
        found = (os.path.join(d, name) for d in (os.path.join(root, "System32"), root))
        p = next((f for f in found if os.path.isfile(f)), None) or shutil.which(name) or os.path.join(root, "System32", name)
    return p or None


def powershell(script, **env):
    """Run a fixed script; values are passed as environment variables, never pasted into the script."""
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       env={**os.environ, **{k: str(v) for k, v in env.items()}}, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    return r.stdout.strip()


SIGNATURE_PS = """[Console]::OutputEncoding=[Text.Encoding]::UTF8
$s=Get-AuthenticodeSignature -LiteralPath $env:DETECT_PATH
@{status="$($s.Status)";signer="$($s.SignerCertificate.Subject)"}|ConvertTo-Json -Compress"""


def file_check(command):
    """Short plain-text result of the signature check, or None if there is nothing to check."""
    if not command or command.startswith("COM handler"):
        return None
    path = program_path(command)
    if path.startswith("\\\\"):
        return "on a network share, not checked"
    if not os.path.isfile(path):
        return "file not found"
    try:
        o = json.loads(powershell(SIGNATURE_PS, DETECT_PATH=path))
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
    if o["status"] == "Valid":
        m = re.search(r'(?:^|, )(?:O|CN)=("[^"]+"|[^,]+)', o["signer"])
        text = "valid signature, " + (m.group(1).strip('"') if m else o["signer"])
        if os.path.basename(path).lower() in HOSTS:
            text += " (a Windows tool that runs other code, so look at its arguments)"
        return text
    return "not signed" if o["status"] == "NotSigned" else f"signature problem: {o['status']}"


def check_case(case):
    """Signature of what the entry really starts: for a service inside svchost.exe, that is its DLL."""
    runs = case["runs"]
    if case["mechanism"] == "service" and runs and ntpath.basename(program_path(runs) or "").lower() == "svchost.exe":
        m = COPY_RX.fullmatch(case["item"])
        names = [case["item"]] + ([m.group(1)] if m else [])  # a copy may use the DLL of its original
        dll = next((s["servicedll"] for s in map(service, names) if s and s["servicedll"]), None)
        if not dll:
            return "the DLL that svchost.exe loads for this service was not found"
        result = file_check(dll)
        return result and f"{result} ({ntpath.basename(program_path(dll))}, loaded by svchost.exe)"
    return file_check(runs)


# ---------------------------------------------------------------- notification
TOAST_PS = """[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom,ContentType=WindowsRuntime]
$t=[Security.SecurityElement]::Escape($env:DETECT_TITLE);$b=[Security.SecurityElement]::Escape($env:DETECT_BODY)
$x=New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
$id='{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show([Windows.UI.Notifications.ToastNotification]::new($x))"""


def toast(title, body):
    try:
        powershell(TOAST_PS, DETECT_TITLE=title[:120], DETECT_BODY=body[:300])
    except (OSError, subprocess.SubprocessError):
        pass  # the console and the log still have the alert


_job = None


def end_with_us(proc):
    """Windows ends proc when this program ends, even if its window is simply closed."""
    global _job
    import win32job as wj
    if _job is None:
        _job = wj.CreateJobObject(None, "")
        info = wj.QueryInformationJobObject(_job, wj.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= wj.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        wj.SetInformationJobObject(_job, wj.JobObjectExtendedLimitInformation, info)
    wj.AssignProcessToJobObject(_job, int(proc._handle))


def is_admin():
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def now_utc():
    return time.strftime("%Y-%m-%d %H:%M:%S.000", time.gmtime())
