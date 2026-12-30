"""How long does one explanation take? Compares three ways to ask the model, on 10 cases of the public dataset.

  python eval/measure_speed.py --name compare1

  original   every event written out
  short      repeated paths written once (dataset/scripts/shorten.py)
  saved      short, and the model continues from its saved state after the instructions

Every case is asked all three ways in a row, so a slow phase of the PC affects them equally.
Saves results/speed/<name>.json. Plug in a laptop and close other programs first.
"""
import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "dataset" / "scripts")]
from explain import PROMPT, Explainer  # noqa: E402

INSTALLED = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SysLens AI"
WAYS = ("original", "short", "saved")


def machine():
    info = {"system": platform.platform(), "logical_cores": os.cpu_count()}
    if sys.platform == "win32":
        ps = ("$c=Get-CimInstance Win32_Processor|Select -First 1; $m=(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory;"
              "$b=(Get-CimInstance -Namespace root/wmi BatteryStatus -ErrorAction SilentlyContinue).PowerOnline;"
              "$s=[bool](Get-Process SysLens -ErrorAction SilentlyContinue);"
              "@{cpu=$c.Name.Trim();cores=$c.NumberOfCores;ram_gb=[math]::Round($m/1GB,1);plugged_in=$b;syslens_running=$s}"
              "|ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, errors="replace")
        try:
            info.update(json.loads(r.stdout))
        except ValueError:
            pass
    return info


def ask(ex, case, way):
    """The same request as Explainer.explain, but returning the timings llama-server reports."""
    c = {"model_input": case}
    if way == "original":
        text = PROMPT.read_text(encoding="utf-8").split("### USER\n")[1].strip()
        text = text.replace("{change}", json.dumps(case, ensure_ascii=False))
    else:
        text = ex.prompt(c)
    t0 = time.time()
    if way == "saved":
        ex.load_instructions(c)
    restore_s = time.time() - t0
    d = ex.post("/v1/chat/completions", {
        "messages": [{"role": "user", "content": text}], "temperature": 0, "seed": 0, "max_tokens": 512,
        "chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": way == "saved"})
    total, t = time.time() - t0, d["timings"]
    answer = d["choices"][0]["message"].get("content") or ""
    try:
        verdict = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])["verdict"]
    except (ValueError, KeyError):
        verdict = None
    return {"total_s": round(total, 2), "restore_s": round(restore_s, 2), "prefill_s": round(t["prompt_ms"] / 1000, 2),
            "decoding_s": round(t["predicted_ms"] / 1000, 2), "read_tokens": t["prompt_n"],
            "reused_tokens": t.get("cache_n", 0), "written_tokens": t["predicted_n"], "verdict": verdict, "answer": answer}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--model", default=str(INSTALLED / "models" / "detect-model.gguf"))
    ap.add_argument("--llama-server", default=str(INSTALLED / "llama" / "llama-server.exe"))
    ap.add_argument("--threads", type=int)
    a = ap.parse_args()
    for p in (a.model, a.llama_server):
        if not Path(p).is_file():
            sys.exit(f"Not found: {p}")
    cases = [json.loads(x) for x in (ROOT / "eval" / "speed_cases.jsonl").read_text(encoding="utf-8").splitlines()]
    pc = machine()
    print(json.dumps(pc))
    if pc.get("plugged_in") is False:
        sys.exit("The laptop runs on battery, which makes it slower. Plug it in and start again.")
    if pc.get("syslens_running"):
        sys.exit("SysLens AI is running. Right-click its icon next to the clock, choose Quit and start again.")
    rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        ex = Explainer(a.llama_server, a.model, threads=a.threads, saved=folder)
        try:
            ex.start()
            print(f"Model loaded in {ex.load_s} s. Preparing (not counted) ...", flush=True)
            first = {k: v for k, v in cases[0].items() if k != "id"}
            t0 = time.time()
            ex.load_instructions({"model_input": first})
            save_s = round(time.time() - t0, 2)
            saved_mb = round(sum(f.stat().st_size for f in Path(folder).iterdir()) / 1e6, 1)
            ask(ex, first, "short")
            print(f"Instructions saved once in {save_s} s, {saved_mb} MB\n\n"
                  "case      way         total  prefill  decoding   tokens read (reused) / written   verdict")
            for i, c in enumerate(cases):
                c = dict(c)
                cid = c.pop("id")
                for way in WAYS[i % 3:] + WAYS[:i % 3]:  # another order for each case
                    r = {"id": cid, "way": way, **ask(ex, c, way)}
                    rows.append(r)
                    print(f"{cid:10}{way:10}{r['total_s']:7.1f}{r['prefill_s']:9.1f}{r['decoding_s']:10.1f}   "
                          f"{r['read_tokens']} ({r['reused_tokens']}) / {r['written_tokens']}   {r['verdict']}", flush=True)
        finally:
            ex.stop()
    n, summary = len(cases), {}
    for way in WAYS:
        w = [r for r in rows if r["way"] == way]
        summary[way] = {k: round(sum(r[k] for r in w) / n, 2)
                        for k in ("total_s", "restore_s", "prefill_s", "decoding_s", "read_tokens", "written_tokens")}
    by = {(r["id"], r["way"]): r for r in rows}
    ids = [c["id"] for c in cases]
    summary["same_verdict_as_original"] = {w: sum(by[i, w]["verdict"] == by[i, "original"]["verdict"] for i in ids) for w in WAYS[1:]}
    summary["saved_same_answer_as_short"] = sum(by[i, "saved"]["answer"] == by[i, "short"]["answer"] for i in ids)
    print("\nMean of", n, "cases\n" + json.dumps(summary, indent=1))
    out = ROOT / "results" / "speed" / f"{a.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"name": a.name, "machine": pc, "threads": a.threads, "load_s": ex.load_s, "save_s": save_s,
                               "saved_mb": saved_mb, "summary": summary, "cases": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print("Saved", out)


if __name__ == "__main__":
    main()
