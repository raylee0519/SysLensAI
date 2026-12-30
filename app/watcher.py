"""Watch Windows autostart entries and explain each change.

  python app/watcher.py                                   live, on Windows (run as administrator)
                                                          full if Sysmon is on, basic if not
                                                          (gui.py does the same in a window)
  python app/watcher.py --replay some_sysmon.evtx         recorded log, on any system

Every change is reported at once from the facts alone. The model only adds an explanation
afterwards; its opinion never decides whether a change is shown.
"""
import argparse
import json
import queue
import shutil
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from explain import Explainer  # noqa: E402
from paths import DATA, HOME, reason  # noqa: E402
from pipeline import Pipeline, short, ts  # noqa: E402

NAMES = {"run_key": "Run entry", "service": "service", "scheduled_task": "scheduled task"}
ACTIONS = {"register": "New", "modify": "Changed", "remove": "Removed", "register_and_remove": "Added and removed"}
OPINION = {"normal": "looks normal", "suspicious": "looks suspicious", "unsure": "not enough evidence"}
BASIC_EVERY_S = 5      # basic mode: seconds between two readings of all entries
GROUP_S = 60           # changes by the same program within this time share one notification
EXPLAIN_PER_GROUP = 5  # an installer can add dozens of entries; explain this many, list all


def clean(s):
    """Entry names come from other programs: drop control characters before showing them."""
    return "".join(c if c.isprintable() else "?" for c in str(s))


def clean_lines(s):
    return [clean(x) for x in str(s).splitlines() if x.strip()]


class Reporter:
    def __init__(self, log_path, explainer=None, inspect=None, toast=None, ui=None, skip=None):
        self.ui = ui or (lambda kind, **data: None)  # tells a window what happened
        self.log_path, self.explainer, self.inspect, self.toast = log_path, explainer, inspect, toast
        self.skip = skip  # says which changes are routine work of Windows: logged, not shown
        self.lock, self.jobs, self.groups, self.count = threading.Lock(), queue.Queue(), {}, 0
        self.stopping = False
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()

    def log(self, row):
        with self.lock, open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def say(self, *lines):
        with self.lock:
            print("\n".join(clean(x) for x in lines), flush=True)

    def on_case(self, case):
        if self.skip and self.skip(case):
            self.log({"type": "skipped", "item": case["item"], "case_type": case["case_type"], "time": case["time"]})
            return
        self.count += 1
        n, now = self.count, ts(case["time"])
        if self.inspect and case["case_type"] != "remove":
            case["file_check"] = self.inspect(case)
        title = f"{ACTIONS[case['case_type']]} {NAMES[case['mechanism']]}: {case['item']}"
        basic = "model_input" not in case
        lines = [f"[{n}] {case['time'][:19]} UTC  {title}",
                 f"     Runs:      {case['runs'] or 'not known'}"]
        if case.get("was"):
            lines.append(f"     Before:    {case['was']}")
        if not basic:
            lines.append(f"     Made by:   {case['made_by'] or 'Windows (no other program recorded)'}")
        if case.get("file_check"):
            lines.append(f"     Signature: {case['file_check']}")
        self.say(*lines)
        key = case["made_by"] or (case["item"] if basic else "Windows")
        g = self.groups.get(key)
        if g is None or now - g["start"] > GROUP_S:
            g = self.groups[key] = {"start": now, "n": 0, "told": 1}
            if self.toast:
                self.toast(title, f"Runs: {case['runs'] or 'unknown'}\n{case.get('file_check') or ''}")
        g["n"] += 1
        self.log({"type": "change", "id": n, **case})
        explain = bool(self.explainer) and not basic and g["n"] <= EXPLAIN_PER_GROUP
        self.ui("change", id=n, case=case, explain=explain)
        if explain:
            self.jobs.put((n, case))
        elif self.explainer and not basic:  # basic: who made the change is not known, the model would only guess
            self.say(f"     Detect Model: skipped, {EXPLAIN_PER_GROUP} changes by this program were already explained")

    def tick(self, now):
        """One summary notification when a program made several changes."""
        for key, g in list(self.groups.items()):
            if now - g["start"] > GROUP_S:
                if g["n"] > g["told"] and self.toast:
                    self.toast(f"{short(key)} made {g['n']} autostart changes", "See the watcher window for the list.")
                del self.groups[key]

    def _work(self):
        while True:
            try:
                n, case = self.jobs.get(timeout=1)
            except queue.Empty:
                if self.explainer:
                    self.explainer.stop_if_idle()
                continue
            try:
                if not self.stopping:
                    r = self.explainer.explain(case)
                    self.say(f"[{n}] Detect Model on {case['item']} ({OPINION[r['verdict']]}, may be wrong, {r['seconds']} s):",
                             f"     {r['reason']}")
                    self.log({"type": "explanation", "id": n, **r, "load_s": self.explainer.load_s})
                    self.ui("note", id=n, **r)
            except Exception as e:  # the alert was already shown; never let the model stop the watcher
                self.say(f"[{n}] Detect Model not available: {reason(e)}")
                self.log({"type": "explanation", "id": n, "error": reason(e)})
                self.ui("note", id=n, error=reason(e))
            finally:
                self.jobs.task_done()

    def close(self, wait):
        if wait:
            self.jobs.join()
        self.stopping = True
        if self.explainer:
            self.explainer.stop()


def replay(path, rep, limit):
    from extract import read_evtx
    pipe, n = Pipeline(rep.on_case), 0
    for eid, data in read_evtx(str(path)):
        pipe.feed(eid, data)
        n += 1
        if data.get("UtcTime"):
            now = ts(data["UtcTime"])
            pipe.flush(now)
            rep.tick(now)
        if limit and rep.count >= limit:
            break
    else:
        pipe.flush()
    rep.say("", f"{n} events read, {rep.count} autostart changes")


def load_state(path, rep):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        rep.say("Saved state was damaged; starting fresh.")
        return {}


def save_state(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(path)


def compare(old, new):
    """Differences between two snapshots, as basic cases (no information on who made the change)."""
    kinds = {k.split("|")[0] for k in new}
    for kid in sorted(old.keys() | new.keys()):
        kind, name = kid.split("|", 1)
        if kid not in old:
            yield {"mechanism": kind, "item": name, "case_type": "register", "runs": new[kid]}
        elif kid not in new:
            if kind in kinds:  # a whole kind missing means it could not be read, not that all is gone
                yield {"mechanism": kind, "item": name, "case_type": "remove", "runs": old[kid]}
        elif new[kid] and old[kid] and new[kid] != old[kid]:
            yield {"mechanism": kind, "item": name, "case_type": "modify", "runs": new[kid], "was": old[kid]}


def live_basic(rep, state_path):
    """Without Sysmon: read all entries every few seconds and report what differs."""
    import windows as win
    known = load_state(state_path, rep).get("known")
    if known is None:
        known = win.snapshot()
        save_state(state_path, {"known": known})
    rep.say(f"Watching {len(known)} autostart entries, basic mode: Sysmon is off, so alerts cannot say which "
            "program made a change, and Detect Model is not used.", "Press Ctrl+C to stop.", "")
    rep.ui("ready", entries=len(known), full=False)
    while not rep.stopping:
        new = win.snapshot()
        kinds = {k.split("|")[0] for k in new}
        now = win.now_utc()
        changes = list(compare(known, new))
        for c in changes:
            rep.on_case({**c, "time": now, "made_by": None})
        rep.tick(ts(now))
        merged = {**{k: v for k, v in known.items() if k.split("|")[0] not in kinds}, **new}
        for k, v in merged.items():
            merged[k] = v or known.get(k)  # a definition that could not be read just now keeps its old value
        if merged != known:
            known = merged
            save_state(state_path, {"known": known})
        time.sleep(BASIC_EVERY_S)


def live(rep, state_path):
    """With Sysmon: follow its event log."""
    import windows as win
    newest = win.last_record_id()
    state = load_state(state_path, rep)
    if state.get("last", newest + 1) > newest:  # first run, or the log was cleared
        state = {"last": newest, "seen": {}, "known": win.snapshot()}
    pipe = Pipeline(rep.on_case, state["known"], state["seen"], task_action=win.task_action)
    for _, eid, data in win.recent_processes():
        pipe.feed(eid, data)

    save_state(state_path, state)
    rep.say(f"Watching {len(state['known'])} autostart entries, full mode (Sysmon is on).", "Press Ctrl+C to stop.", "")
    rep.ui("ready", entries=len(state["known"]), full=True)
    read = state["last"]
    while not rep.stopping:
        for read, eid, data in win.new_events(read):
            pipe.feed(eid, data)
        now = ts(win.now_utc())
        pipe.flush(now)
        rep.tick(now)
        if not pipe.pending and read != state["last"]:
            state["last"] = read  # only when nothing is half-collected, so a restart loses no change
            save_state(state_path, state)
        time.sleep(1)


def find_model():
    ours = HOME / "models" / "detect-model.gguf"
    evaluated = HOME / "models" / "qwen3.5-4b-Q4_K_M.gguf"  # the same model under its evaluation name
    return str(evaluated if evaluated.is_file() and not ours.is_file() else ours)


def find_server():
    beside = HOME / "llama" / ("llama-server.exe" if sys.platform == "win32" else "llama-server")
    if beside.is_file():
        return str(beside)
    return shutil.which("llama-server") or str(Path("~/llama.cpp/build/bin/llama-server").expanduser())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--replay", metavar="EVTX", help="read a recorded Sysmon log instead of the live one")
    ap.add_argument("--limit", type=int, help="with --replay: stop after N changes")
    ap.add_argument("--no-model", action="store_true", help="report changes without explanations")
    ap.add_argument("--model", default=find_model())
    ap.add_argument("--llama-server", default=find_server())
    ap.add_argument("--gpu", action="store_true", help="use the GPU (default: CPU only)")
    ap.add_argument("--threads", type=int)
    ap.add_argument("--idle", type=int, default=120, help="unload the model after this many idle seconds")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not a.replay:
        if sys.platform != "win32":
            sys.exit("Live watching needs Windows. On this system use --replay <file.evtx>.")
        import windows as win
        if not win.is_admin():
            sys.exit("Run this as administrator: some entries and the Sysmon log are not readable otherwise.")
    explainer = None
    if not a.no_model:
        missing = [f"{what} not found: {p}" for what, p in (("Detect Model", a.model), ("llama-server", a.llama_server))
                   if not Path(p).is_file()]
        if missing:
            print("Detect Model is off.", *missing, sep="\n  ")
        else:
            explainer = Explainer(a.llama_server, a.model, a.idle, a.threads, a.gpu, saved=DATA / "saved")
    if a.replay:
        if not Path(a.replay).is_file():
            sys.exit(f"File not found: {a.replay}")
        rep = Reporter(DATA / "replay_log.jsonl", explainer)
    else:
        rep = Reporter(DATA / "log.jsonl", explainer, win.check_case, win.toast, skip=win.is_windows_copy)
    done = False
    try:
        if a.replay:
            replay(a.replay, rep, a.limit)
        elif win.sysmon_running():
            live(rep, DATA / "state.json")
        else:
            live_basic(rep, DATA / "state_basic.json")
        done = True
    except KeyboardInterrupt:
        rep.say("", "Stopped.")
    finally:
        rep.close(wait=done)


if __name__ == "__main__":
    main()
