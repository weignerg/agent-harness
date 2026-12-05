---
name: sglang-management
description: Monitor local SGLang inference engine, manage KV-cache memory fraction, and execute OOM context recovery. Use when checking SGLang service status, diagnosing context length errors, or resetting the OOM watchdog.
---

# SGLang Engine Management Skill

Use this skill to inspect and maintain the local high-performance SGLang inference service.

## Core Services
- **Port 30000**: Dynamic router & idle unloader proxy (`opencode-model-proxy.service`) forwarding to backend port `30001`.
- **Port 30001 (Backends)**: `sglang-ornith-1.5-35b.service`, `sglang-qwen3.8-27b.service`, `sglang-ornith-1.5-9b.service`, `sglang-qwen4-35b-a3b.service` (optional Qwen4-35B-A3B MoE).
- Endpoint: `http://127.0.0.1:30000/v1`

## Health Check
Inspect live backend inference health:
```bash
curl -s http://127.0.0.1:30000/v1/models | jq .
systemctl --user status opencode-model-proxy.service sglang-ornith-1.5-35b.service
```

## Qwen4-35B-A3B (`sglang-qwen4-35b-a3b.service`)
- **Checkpoints**: `RadixArk/Qwen4-35B-A3B-NVFP4` (default NVFP4), `Qwen/Qwen4-35B-A3B-FP8` (FP8, >=48 GB VRAM w/ PLE offload or >=80 GB pure GPU), `Qwen/Qwen4-35B-A3B` (BF16, >=80 GB VRAM).
- **Runtime Prerequisite**: Requires SGLang PR #55182 (`sgl-project/sglang` branch `qwen4` or Docker `lmsysorg/sglang:qwen4`), `torch==2.14.1`, `flashinfer_python[cu13]==0.7.4`, `transformers>=5.19.0`, and `tiktoken`. PyPI `sglang<=1.0.0` does not yet support Qwen4.
- **Verified Flags**: Uses `--trust-remote-code`, `--tool-call-parser qwen4`, `--reasoning-parser qwen4`, `--qsa-indexer-dtype fp8_e4m3`, `--linear-attn-prefill-backend flashinfer`, `--linear-attn-decode-backend flashinfer`, `--mamba-ssm-dtype bfloat16`, and per-stage CUDA graph flags (`--cuda-graph-backend-prefill disabled` / `--cuda-graph-max-bs-decode`). Never use deprecated `--disable-cuda-graph`, `--mamba-scheduler-strategy`, `--quantization`, or `--kv-cache-dtype` on Qwen4.
- **PLE Embedding Offload & WSL2 Pinned RAM**: On 32–48 GB GPUs (e.g., RTX 5090 32 GB), Qwen4 uses `--ple-offload-embedding --ple-offload-backend pinned` (~25 GiB pinned host RAM). On WSL2 with `<50 GB` Linux RAM, increase `memory=` in `%USERPROFILE%\.wslconfig` to `>=56GB` (64 GB recommended) or switch to `--ple-offload-backend file`. GPUs with `<32 GB` VRAM are unsupported.

## OOM Watchdog & Context Recovery
If an OOM occurs, `~/.orchestration/tools/sglang_oom_handler.sh` (or `.agents/tools/sglang_oom_handler.sh`) applies progressive per-model fallback persisted in `~/.config/opencode-backends/context_length.state`:
- **Ornith / Qwen3.8 (3-stage)**: disable prefill CUDA graphs -> step Mamba cache `8 -> 5 -> 3` (`float32`, decode `max_bs=4`) -> step context `262144 -> 131072 -> 65536 -> 32768`.
- **Qwen4-35B-A3B (4-stage)**: Stage 1 disables MTP (`SGLANG_QWEN4_SPECULATIVE_ARGS=""`) -> Stage 2 disables prefill CUDA graphs (`--cuda-graph-backend-prefill disabled`) -> Stage 3 steps Mamba cache `8 -> 5 -> 3` (`bfloat16`, decode `max_bs=4`) -> Stage 4 steps context & `--max-total-tokens` down to `8192`. Non-OOM startup errors (`ModuleNotFoundError`, `unrecognized arguments`, `401`) are ignored.
```bash
~/.orchestration/tools/sglang_oom_handler.sh --status-all
~/.orchestration/tools/sglang_oom_handler.sh --reset
# or workspace: .agents/tools/sglang_oom_handler.sh --reset
```
