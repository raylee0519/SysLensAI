"""Where does the time of one explanation go? Runs the program's own model setup on 10 cases of the public dataset.

  python eval/measure_speed.py --name baseline
  python eval/measure_speed.py --name short --short      # repeated paths written once

Saves results/speed/<name>.json. Plug in a laptop and close other programs first.
"""
import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "dataset" / "scripts")]
from explain import Explainer  # noqa: E402
from shorten import shorten, shorten_prompt  # noqa: E402

INSTALLED = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SysLens AI"


def machine():
    info = {"system": platform.platform(), "logical_cores": os.cpu_count()}
    if sys.platform == "win32":
        ps = ("$c=Get-CimInstance Win32_Processor|Select -First 1; $m=(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory;"
              "$b=(Get-CimInstance -Namespace root/wmi BatteryStatus -ErrorAction SilentlyContinue).PowerOnline;"
              "@{cpu=$c.Name.Trim();cores=$c.NumberOfCores;ram_gb=[math]::Round($m/1GB,1);plugged_in=$b}|ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, errors="replace")
        try:
            info.update(json.loads(r.stdout))
        except ValueError:
            pass
    return info


def ask(ex, case):
    """The same request as Explainer.explain, but returning the timings llama-server reports."""
    body = {"messages": [{"role": "user", "content": ex.prompt({"model_input": case})}], "temperature": 0, "seed": 0,
            "max_tokens": 512, "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(ex.url + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.load(r)
    t = d["timings"]
    return {"id": case["id"], "total_s": round(time.time() - t0, 2), "read_s": round(t["prompt_ms"] / 1000, 2),
            "write_s": round(t["predicted_ms"] / 1000, 2), "read_tokens": t["prompt_n"],
            "reused_tokens": t.get("cache_n", 0), "written_tokens": t["predicted_n"],
            "answer": d["choices"][0]["message"].get("content")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--model", default=str(INSTALLED / "models" / "detect-model.gguf"))
    ap.add_argument("--llama-server", default=str(INSTALLED / "llama" / "llama-server.exe"))
    ap.add_argument("--threads", type=int)
    ap.add_argument("--short", action="store_true", help="shorter input, see dataset/scripts/shorten.py")
    a = ap.parse_args()
    for p in (a.model, a.llama_server):
        if not Path(p).is_file():
            sys.exit(f"Not found: {p}")
    cases = [json.loads(x) for x in (ROOT / "eval" / "speed_cases.jsonl").read_text(encoding="utf-8").splitlines()]
    pc = machine()
    print(json.dumps(pc))
    if pc.get("plugged_in") is False:
        print("The laptop runs on battery, which makes it slower. Plug it in and start again.")
        return
    ex = Explainer(a.llama_server, a.model, threads=a.threads)
    if a.short:
        ex.template = shorten_prompt(ex.template)
    rows = []
    try:
        ex.start()
        print(f"Model loaded in {ex.load_s} s\n\ncase         total   read  write   tokens read (reused) / written")
        for c in cases:
            r = ask(ex, shorten(c) if a.short else c)
            rows.append(r)
            print(f"{r['id']:10}{r['total_s']:7.1f}{r['read_s']:7.1f}{r['write_s']:7.1f}   "
                  f"{r['read_tokens']} ({r['reused_tokens']}) / {r['written_tokens']}", flush=True)
    finally:
        ex.stop()
    tot = {k: sum(r[k] for r in rows) for k in ("total_s", "read_s", "write_s", "read_tokens", "written_tokens")}
    summary = {"mean_total_s": round(tot["total_s"] / len(rows), 2), "median_total_s": statistics.median(r["total_s"] for r in rows), "load_s": ex.load_s,
               "read_share": round(tot["read_s"] / (tot["read_s"] + tot["write_s"]), 3), "write_share": round(tot["write_s"] / (tot["read_s"] + tot["write_s"]), 3),
               "read_tokens_per_s": round(tot["read_tokens"] / tot["read_s"], 1),
               "write_tokens_per_s": round(tot["written_tokens"] / tot["write_s"], 1)}
    print("\n" + json.dumps(summary, indent=1))
    out = ROOT / "results" / "speed" / f"{a.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"name": a.name, "machine": pc, "threads": a.threads, "short": a.short, "summary": summary, "cases": rows},
                              indent=1, ensure_ascii=False), encoding="utf-8")
    print("Saved", out)


if __name__ == "__main__":
    main()
