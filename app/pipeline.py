"""Turn a stream of Sysmon events into autostart change cases.

Uses the same code as the evaluation dataset (dataset/scripts), so the model sees the same kind
of input it was tested on. Works on recorded logs and on live events.
"""
import re
import sys
from collections import OrderedDict

from paths import RESOURCES

sys.path.insert(0, str(RESOURCES / "dataset" / "scripts"))
from build_items import (CLEANUP_RX, LINK_LOOKBACK_S, SYSTEM_WRITERS, WINDOW_S, is_meaningful_change,  # noqa: E402
                         is_registration, item_key, select_events, short, ts)
from build_testset import model_view  # noqa: E402
from extract import CREATOR_RX, KEEP, PKEEP, mechanism  # noqa: E402

GRACE_S = 1.0            # wait this long after a 5-second burst for events that arrive late
MAX_PROCESSES = 20000    # process starts kept in memory for linking
WRITER_KEYS = ("Image", "CommandLine", "ParentImage", "User", "IntegrityLevel")
RUNS_RX = re.compile(r"\\(imagepath|servicedll)$", re.I)


def signature_of(burst):
    """What changed, without times, to recognize the same change repeated."""
    return repr((sorted({short(e.get("Image")).lower() for e in burst}),
                 sorted({(e["event_id"], e.get("EventType") or "",
                          (e.get("TargetObject") or e.get("TargetFilename") or "").lower(),
                          e.get("Details") or "") for e in burst})))


def what_runs(kind, events):
    """The command this entry starts, when the events show it (Run value, ImagePath, ServiceDll)."""
    found = None
    for e in events:
        target = e.get("TargetObject") or ""
        if e["event_id"] == 13 and (kind == "run_key" or (kind == "service" and RUNS_RX.search(target))):
            if target.lower().endswith("\\servicedll"):
                return e.get("Details")  # for svchost services the DLL is what matters
            found = e.get("Details") or found
    return found


def is_removed(kind, burst):
    """True if the burst ends with the entry gone."""
    last = None
    for e in burst:
        target = (e.get("TargetObject") or "").lower()
        if kind == "run_key" and e["event_id"] in (12, 13):
            last = e.get("EventType")
        elif kind == "service" and re.search(r"\\services\\[^\\]+$", target):
            last = e.get("EventType")
        elif kind == "scheduled_task" and re.search(r"\\taskcache\\tree\\", target) \
                and not re.search(r"\\(id|index|sd)$", target):
            last = e.get("EventType")
    return last in ("DeleteValue", "DeleteKey")


def is_task_folder(events):
    """A new task folder writes only its own key; a task also gets an Id value or a definition file."""
    return not any(e["event_id"] == 11 or re.search(r"\\(id|index)$", e.get("TargetObject") or "", re.I)
                   for e in events)


class Pipeline:
    """feed() events in order, call flush(now) regularly; on_case(case) is called for each case.

    known: {"kind|name": command or None}, the entries that already exist
    task_action: optional function(name) -> command of a scheduled task (needs the live system)
    """

    def __init__(self, on_case, known=None, seen=None, task_action=None):
        self.on_case, self.task_action = on_case, task_action
        self.known = known if known is not None else {}
        self.seen = seen if seen is not None else {}
        self.pending = {}           # (kind, name) -> [start time, events]
        self.procs = OrderedDict()  # ProcessGuid -> process start
        self.writers = set()        # guids of processes that touched an autostart entry

    def feed(self, eid, data):
        if eid == 1:
            self.procs[data.get("ProcessGuid")] = {k: data[k] for k in PKEEP if data.get(k) is not None}
            if len(self.procs) > MAX_PROCESSES:
                self.writers.discard(self.procs.popitem(last=False)[0])
            return
        mech = mechanism(eid, data)
        if not mech:
            return
        e = {k: data[k] for k in KEEP if data.get(k) is not None}
        e.update(event_id=eid, mechanism=mech)
        self.writers.add(e.get("ProcessGuid"))
        key = item_key(e)
        if not key:
            return
        t = ts(e.get("UtcTime"))
        if key in self.pending and t - self.pending[key][0] > WINDOW_S:
            self._close(key)
        burst = self.pending.setdefault(key, [t, []])
        burst[0] = min(burst[0], t)
        burst[1].append(e)

    def flush(self, now=None):
        """Close bursts whose window is over; now=None closes all."""
        for key in [k for k, (start, _) in self.pending.items()
                    if now is None or now - start > WINDOW_S + GRACE_S]:
            self._close(key)

    # ------------------------------------------------------------------
    def _close(self, key):
        kind, name = key
        burst = sorted(self.pending.pop(key)[1], key=lambda e: ts(e.get("UtcTime")))
        if kind == "scheduled_task" and any(k[0] == kind and k[1].startswith(name + "\\") for k in self.pending):
            return  # a task folder, not a task
        kid = f"{kind}|{name}"
        runs = what_runs(kind, burst)
        if kind == "scheduled_task" and self.task_action:
            runs = self.task_action(name)
        if kid not in self.known:
            if not is_registration(kind, burst) or (kind == "scheduled_task" and is_task_folder(burst)):
                return
            case_type = "register"
        else:
            case_type = "modify"
            if is_removed(kind, burst):
                case_type = "remove"
                runs = runs or self.known[kid]
                self.known.pop(kid)  # if it comes back later it is new again
                self.seen.pop(kid, None)
            changed = bool(runs) and self.known.get(kid) not in (None, runs)
            if case_type == "modify" and runs and self.known[kid] is None:
                self.known[kid] = runs
            if not changed and not is_meaningful_change(kind, burst):
                return
            sig = signature_of(burst)
            if sig in self.seen.get(kid, []):
                return
            self.seen.setdefault(kid, []).append(sig)
        if case_type == "register" and is_removed(kind, burst):
            case_type = "register_and_remove"
        elif case_type == "register" or kid in self.known:
            self.known[kid] = runs or self.known.get(kid)
        # a change of another setting does not repeat the command, so show the one already known
        self.on_case(self._case(kind, name, case_type, burst, runs or self.known.get(kid)))

    def _case(self, kind, name, case_type, burst, runs):
        seen, uniq = set(), []
        for e in burst:
            sig = (e["event_id"], e.get("EventType"), e.get("TargetObject") or e.get("TargetFilename"), e.get("Details"))
            if sig not in seen:
                seen.add(sig)
                uniq.append(e)
        writer = next((self.procs[e["ProcessGuid"]] for e in uniq if e.get("ProcessGuid") in self.procs), None)
        start, end = ts(uniq[0].get("UtcTime")), ts(uniq[-1].get("UtcTime"))
        leaf = name.rsplit("\\", 1)[-1]
        related = None
        if len(leaf) > 2:
            for guid, p in self.procs.items():
                cmd = p.get("CommandLine") or ""
                if (leaf in cmd.lower() and p is not writer and not CLEANUP_RX.search(cmd)
                        and (guid in self.writers or CREATOR_RX.search(cmd))
                        and start - LINK_LOOKBACK_S <= ts(p.get("UtcTime")) <= end
                        and (related is None or ts(p["UtcTime"]) > ts(related["UtcTime"]))):
                    related = p
        it = {"mechanism": kind, "item": name, "events": select_events(uniq),
              "writer": writer and {k: writer.get(k) for k in WRITER_KEYS},
              "creator": related and {k: related.get(k) for k in ("UtcTime",) + WRITER_KEYS}}
        images = [p["Image"] for p in (writer, related) if p] + [e.get("Image") for e in uniq]
        made_by = next((i for i in images if i and short(i).lower() not in SYSTEM_WRITERS), None)
        return {"mechanism": kind, "item": name, "case_type": case_type, "time": uniq[0].get("UtcTime"),
                "runs": runs, "made_by": made_by, "model_input": model_view(it)}
