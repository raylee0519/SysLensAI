"""Local model that explains a case. Loaded when needed, unloaded after an idle period."""
import hashlib
import json
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from paths import RESOURCES, reason

sys.path.insert(0, str(RESOURCES / "dataset" / "scripts"))
from shorten import shorten, shorten_prompt  # noqa: E402

PROMPT = RESOURCES / "eval" / "prompts" / "qwen3.5.txt"
VERDICTS = ("normal", "suspicious", "unsure")
GPU_NEEDS_MIB = 3800  # model, context and working memory
# extra facts only the live program has; described to the model only when present
FACTS = {"runs": "the command this entry starts",
         "file_check": "digital signature of the file it starts, checked on this PC"}


class Explainer:
    def __init__(self, server, model, idle_s=120, threads=None, gpu=False, pick_gpu=False, saved=None):
        self.server, self.model, self.idle_s = str(server), str(model), idle_s
        self.args = (["-t", str(threads)] if threads else [])
        self.saved = Path(saved) if saved else None  # folder for the model's state after reading the instructions
        if self.saved:
            self.saved.mkdir(parents=True, exist_ok=True)
            self.args += ["--slot-save-path", str(self.saved)]
        self.gpu = ["-ngl", "99"] if gpu else None  # server options for the GPU; None: use the CPU
        self.why_cpu = ""  # shown to the user when a GPU was expected
        self.pick_gpu = pick_gpu  # look for a suitable GPU at the first start
        self.template = shorten_prompt(PROMPT.read_text(encoding="utf-8").split("### USER\n")[1].strip())
        self.proc, self.last_used, self.load_s = None, 0.0, 0.0

    def find_gpu(self):
        """Options for the first fast GPU with enough free memory for the whole model, or None."""
        from windows import is_fast_gpu
        self.why_cpu = "llama.cpp does not see the graphics card"
        try:
            out = subprocess.run([self.server, "--list-devices"], capture_output=True, text=True, errors="replace",
                                 timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return None
        for device, name, free in re.findall(r"^\s*(\w+\d+): (.+) \(\d+ MiB, (\d+) MiB free\)", out.stdout + out.stderr, re.M):
            if is_fast_gpu(name):
                if int(free) < GPU_NEEDS_MIB:
                    self.why_cpu = f"the graphics card has {int(free):,} MB free, {GPU_NEEDS_MIB:,} MB are needed"
                    continue
                self.why_cpu = ""
                return ["-ngl", "99", "--device", device]
        return None

    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        if self.pick_gpu:
            self.gpu = self.find_gpu()  # again at every start: a game may have taken the memory
        try:
            self._start(self.gpu or ["-ngl", "0"])
        except RuntimeError:
            if not self.gpu:
                raise
            self.use_cpu()
            self._start(["-ngl", "0"])

    def use_cpu(self):
        self.gpu, self.pick_gpu = None, False
        self.why_cpu = "the model failed on the graphics card"

    def _start(self, device_args):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        t0 = time.time()
        self.proc = subprocess.Popen(
            [self.server, "-m", self.model, "--host", "127.0.0.1", "--port", str(port), "-c", "4096", "-np", "1",
             "--jinja", "--cache-ram", "0", "--ctx-checkpoints", "0", *device_args, *self.args],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        if sys.platform == "win32":
            from windows import end_with_us
            end_with_us(self.proc)
        while time.time() - t0 < 180:
            if self.proc.poll() is not None:
                raise RuntimeError(f"llama-server stopped (exit code {self.proc.returncode})")
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                    if r.status == 200:
                        self.load_s = round(time.time() - t0, 1)
                        return
            except OSError:
                pass
            time.sleep(0.3)
        self.stop()
        raise RuntimeError("llama-server did not start within 180 s")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def stop_if_idle(self):
        if self.proc and time.time() - self.last_used > self.idle_s:
            self.stop()

    def post(self, path, body):
        req = urllib.request.Request(self.url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.load(r)

    def load_instructions(self, case):
        """Continue from the saved state after the instructions, which are the same for every case.

        The state must end exactly there: Qwen3.5 cannot go back to an earlier point of what it has read."""
        text = self.instructions(case)
        files = [Path(p).stat() for p in (self.server, self.model)]
        key = repr((text, [(f.st_size, int(f.st_mtime)) for f in files], self.gpu))
        name = f"instructions-{hashlib.sha256(key.encode()).hexdigest()[:16]}.bin"
        if (self.saved / name).is_file():
            try:
                return self.post("/slots/0?action=restore", {"filename": name})
            except urllib.error.HTTPError:
                pass  # damaged file: make it again
        full = self.post("/apply-template", {"messages": [{"role": "user", "content": text + "{"}],
                                             "chat_template_kwargs": {"enable_thinking": False}})["prompt"]
        start = full[:full.index(text) + len(text)]
        tokens = self.post("/tokenize", {"content": start, "parse_special": True})["tokens"]
        self.post("/slots/0?action=erase", {})
        self.post("/completion", {"prompt": tokens, "n_predict": 0})
        done = self.post("/slots/0?action=save", {"filename": name})
        for old in sorted(self.saved.glob("instructions-*.bin"), key=lambda f: f.stat().st_mtime)[:-4]:
            old.unlink()  # from an earlier model or prompt; about 60 MB each
        return done

    def instructions(self, case):
        """The part of the prompt before the change."""
        return self.with_facts(case)[0].split("{change}")[0]

    def with_facts(self, case):
        facts = {k: case[k] for k in FACTS if case.get("file_check") and case.get(k)}
        text = self.template
        if facts:
            lines = "".join(f"\n- {k}: {FACTS[k]}" for k in facts)
            text = re.sub(r"(- related_process:[^\n]*)", lambda m: m.group(1) + lines, text, count=1)
        return text, facts

    def prompt(self, case):
        text, facts = self.with_facts(case)
        return text.replace("{change}", json.dumps({**shorten(case["model_input"]), **facts}, ensure_ascii=False))

    def explain(self, case):
        """Return {"verdict", "reason", "seconds"}; raises RuntimeError if the model gives no valid answer."""
        self.start()
        t0 = time.time()
        msgs = [{"role": "user", "content": self.prompt(case)}]
        if self.saved:
            try:
                self.load_instructions(case)
            except (OSError, ValueError, KeyError):
                pass  # the model then reads the instructions again, which only takes longer
        try:
            for _ in range(2):  # one retry, as in the evaluation
                body = {"messages": msgs, "temperature": 0, "seed": 0, "max_tokens": 512,
                        "chat_template_kwargs": {"enable_thinking": False}}
                req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(),
                                             {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=300) as r:
                    text = json.load(r)["choices"][0]["message"].get("content") or ""
                m = re.search(r"\{.*\}", text, re.S)
                try:
                    o = json.loads(m.group(0)) if m else {}
                except json.JSONDecodeError:
                    o = {}
                v = str(o.get("verdict", "")).strip().lower()
                if v in VERDICTS:
                    return {"verdict": v, "reason": str(o.get("reason", "")), "seconds": round(time.time() - t0, 1),
                            "device": "GPU" if self.gpu else "CPU", "why_cpu": self.why_cpu}
                msgs = msgs[:1] + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": "Answer with the JSON object only."}]
        except (OSError, ValueError, KeyError) as e:
            self.stop()
            if self.gpu:  # one more try without it
                self.use_cpu()
                return self.explain(case)
            raise RuntimeError(f"model request failed: {reason(e)}") from e
        finally:
            self.last_used = time.time()
        raise RuntimeError("the model did not return a valid answer")
