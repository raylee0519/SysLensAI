# SysLens AI

A local AI that watches Windows autostart entries (Run keys, services, scheduled tasks) and explains
each change to the user. Everything runs on the PC; no data leaves it.

The repository has two parts: a **comparison of small language models** for this job, security-specialized and
general, on real Windows logs at two compression levels (Q8 and Q4), and the **[watcher](app/README.md)** that uses the result.

## Results

11 configurations, tested on 742 normal and 147 attack-made autostart changes from two datasets.

| Model | Quant. | False positives ↓ | Detected ↑ | Memory (GB) | Tokens/s |
|---|---|---:|---:|---:|---:|
| Qwen3.5-4B | Q8 | 22.5% | 83.7% | 5.4 | 54 |
| Qwen3.5-4B | Q4 | 21.3% | 83.7% | 3.6 | 75 |
| Qwen3.5-2B | Q8 | 12.4% | 62.6% | 2.7 | 112 |
| Qwen3.5-2B | Q4 | 37.6% | 71.4% | 1.8 | 156 |
| Qwen3.5-0.8B | Q8 | 37.6% | 51.7% | 1.2 | 219 |
| Qwen3.5-0.8B | Q4 | 44.9% | 78.2% | 0.9 | 276 |
| MiST-8B (security) | Q8 | 17.3% | 70.8% | 9.5 | 33 |
| MiST-8B (security) | Q4 | 23.3% | 66.0% | 5.8 | 50 |
| Foundation-Sec-1.1-8B (security) | Q8 | 0.4% | 14.3% | 9.3 | 33 |
| Foundation-Sec-1.1-8B (security) | Q4 | 1.6% | 17.7% | 5.7 | 50 |
| EDR-AI-3B (security) | Q8 | 46.6% | 93.2% | 3.8 | 70 |

Measured on an Apple M5 Pro with llama.cpp.

**What we found**

1. **Security-specialized models were not always better.** Qwen3.5-4B, a general model, was on par with
   MiST-8B at about 60% of the memory (Q4). Foundation-Sec called most attacks normal, and EDR-AI flagged almost half of
   the normal changes.
2. **The effect of 4-bit quantization depends on the model.** Qwen3.5-4B was almost unchanged at Q4, while
   the false positives of Qwen3.5-2B tripled.

## Faster on a laptop CPU

On a laptop without a usable GPU, 65% of the waiting time was the model reading its input (prefill). Two changes reduce it:

1. **Shorter input.** Sysmon writes one event per changed value, so the same paths were repeated many times.
   [`shorten.py`](dataset/scripts/shorten.py) writes each path once.
2. **Saved instructions.** The instructions are the same for every change. The model's state after reading them is saved
   in a file and loaded each time.

| Qwen3.5-4B Q4 | Time per explanation ↓ | False positives ↓ | Detected ↑ |
|---|---:|---:|---:|
| Original | 19.9 s | 21.3% (158/742) | 83.7% (123/147) |
| Shorter input | 17.1 s | 14.8% (110/742) | 83.0% (122/147) |
| Shorter input + saved instructions | **12.0 s** | **14.7%** (109/742) | 83.0% (122/147) |

Accuracy was measured on a Mac (M5 Pro, GPU), speed on a Windows laptop (CPU).

Full results, setup and limitations: [results/README.md](results/README.md)

## Repository

| Folder | Content |
|---|---|
| [`dataset/`](dataset/README.md) | Evaluation dataset built from public Sysmon logs, and the code that builds it |
| [`app/`](app/README.md) | The watcher: live on Windows, or on a recorded log on any system |
| `eval/` | Download, quantization and evaluation scripts, and the prompt for each model |
| [`results/`](results/README.md) | Metrics and model answers |
| `models/manifest.json` | Exact source, version and SHA-256 of every model file (weights are not included) |

## Reproduce

```bash
pip install -U huggingface_hub requests psutil
python eval/download_models.py                               # weights from Hugging Face
python eval/quantize_models.py --llama-cpp ~/llama.cpp       # needs a llama.cpp build
python eval/evaluate.py run --model models/qwen3.5-4b-Q4_K_M.gguf --data dataset   # --saved for both changes above
```
