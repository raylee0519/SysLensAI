# SysLens AI for Windows

Reports every change to a Windows autostart entry (Run keys, services, scheduled tasks) and lets a local
model explain it. Nothing about your PC is sent out.

The alert comes from the recorded facts and appears about 6 seconds after the change. The model's note follows
later and is only an opinion: in our [evaluation](../results/README.md) it was wrong about roughly one in seven
normal changes, so it never decides whether something is shown.

## Try it on a recorded log (any system)

```bash
pip install -r app/requirements.txt
python app/watcher.py --replay some_sysmon.evtx --gpu      # --no-model shows the alerts only
```

## Run it live (Windows)

**With the installer.** Run `SysLens_setup.exe` and open SysLens AI from the Start menu. Remove it in Settings > Apps.
Windows asks for administrator rights, and may warn about an unknown publisher because the program is not signed.

To build the installer, install Python and [NSIS](https://nsis.sourceforge.io) (`winget install NSIS.NSIS`), then
double-click `app\build_exe.bat`. It creates `dist\SysLens_setup.exe`.

**From the source**, in an administrator terminal: `pip install -r app\requirements.txt`, then `python app\gui.py`.

| | Basic mode | Full mode |
|---|---|---|
| Needs | nothing | Sysmon turned on |
| What changed, what it runs, signature | yes | yes |
| Which program and command made the change | no | yes |
| Explanations by Detect Model | no | yes |

At the first start a setup page offers to turn on Sysmon (an optional feature of Windows 11) and to download Detect
Model and llama.cpp. Skip it to stay in basic mode; the "Set up" button brings it back. To turn Sysmon off later, run in
an administrator terminal: `sysmon -u`, then `Disable-WindowsOptionalFeature -Online -FeatureName Sysmon`.

Closing the window keeps SysLens AI watching behind its icon next to the clock. Right-click the icon to quit.
Building again keeps the downloaded model and the alert history.

**Detect Model** is our name for the model we chose: [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B) by the Qwen
team (Apache 2.0), quantized to Q4_K_M and used with our prompt. We did not train it. The download is quantized the same
way as the file we evaluated but is not the identical file; to use your own, save it as `models\detect-model.gguf` next
to the exe.

**CPU or GPU.** On a PC with an NVIDIA, Radeon RX/Pro or Intel Arc card with at least 4 GB of memory, SysLens AI
downloads the Vulkan version of llama.cpp and runs the model on that card while enough of its memory is free. Otherwise it
uses the CPU: 12 seconds per explanation on average on a laptop with an Intel i7-1165G7, plus a few seconds to start the
model.

**Faster on the CPU.** Most of the time goes into reading the input, so repeated paths are written once, and the model's
state after reading the fixed instructions is saved in `data\saved` (about 60 MB) and loaded for each change. In a
[test on 10 cases](../results/speed/compare1.json) this took the mean from 19.9 to 12.0 seconds.

A Sysmon that is already set up is left as it is.

Changes made while the watcher was closed are reported at the next start.

## How it works

| File | Job |
|---|---|
| `windows.py` | Reads new Sysmon events; checks task actions and file signatures; shows notifications |
| `pipeline.py` | Groups events into one case per change, with the same code that built the evaluation dataset |
| `explain.py` | Starts the model when needed, asks it, and unloads it after 2 idle minutes |
| `watcher.py` | Follows the changes, writes the log, compares entries in basic mode; console version |
| `gui.py` | The window: setup page, list of changes, details |
| `tray.py` | The icon next to the clock |
| `first_run.py` | Turns on Sysmon and downloads the model and llama.cpp, after the setup page asked |
| `syslens.spec`, `installer.nsi`, `build_exe.bat` | Build the program and its installer |

A program that makes many changes gets one notification and one summary. All changes are listed, and the first five are
explained.

At each sign-in Windows copies some of its services under a new name, such as `AarSvc_5f4b1`. Detect Model called half of
these suspicious in our public dataset, so a rule handles them: a copy that runs exactly what its original runs is only
logged. For a service inside `svchost.exe`, the signature check looks at the DLL it loads.
