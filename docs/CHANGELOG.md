# Changelog

All notable changes to this project are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

This changelog covers releases **v0.4.0 through v0.8.0**. For the full history of earlier
versions, see [Earlier releases (v0.1.0–v0.3.0)](#earlier-releases-v010v030) below.

## [v0.8.0] - 2026-12-04

### Added
- **Optional Qwen4-35B-A3B local SGLang backend integration (#91)** (`config/models/models_catalog.json`, `core/manifest.json`, `config/opencode/opencode.json`, `config/systemd/sglang-qwen4-35b-a3b.service`, `harness/hardware/probe.py`, `scripts/gpu_probe.sh`, `harness/installer/config_sync.py`, `harness/installer/compiler.py`, `harness/installer/manifest.py`, `harness/orchestrator/model_proxy.py`, `scripts/sglang_oom_handler.sh`, `install.sh`, `uninstall.sh`, `scripts/harness_diagnostics.sh`):
  - Added optional `qwen4-35b-a3b` model profile (`--sglang-model qwen4` / `qwen4-nvfp4` -> `RadixArk/Qwen4-35B-A3B-NVFP4`, `qwen4-fp8` -> `Qwen/Qwen4-35B-A3B-FP8`, `qwen4-bf16` -> `Qwen/Qwen4-35B-A3B`) while keeping `ornith-1.5-35b` as the default profile.
  - Added `sglang-qwen4-35b-a3b.service` using verified SGLang PR #55182 flags (`--trust-remote-code`, `--tool-call-parser qwen4`, `--reasoning-parser qwen4`, `--qsa-indexer-dtype fp8_e4m3`, `--linear-attn-prefill-backend flashinfer`, `--linear-attn-decode-backend flashinfer`, `--mamba-ssm-dtype bfloat16`, per-stage CUDA graph controls, PLE embedding offload, and NEXTN MTP).
  - Added precision-aware VRAM/host-RAM hardware sizing across 32 GB (RTX 5090 PLE offload recipe), 48 GB, 64 GB, 96 GB+, and 128 GB unified tiers, WSL2 pinned-RAM warnings, unsupported `<32 GB` VRAM/RAM refusal guard (`--force-unsupported-vram` override), and non-destructive PR #55182 / `tiktoken` / `transformers>=5.19.0` preflight.
  - Added Qwen4 OpenCode model configuration with multimodal text+image input and native `xhigh`/`high`/`low`/`off` reasoning effort variants (no `thinkingBudget`).
  - Upgraded `scripts/sglang_oom_handler.sh` with a 4-stage Qwen4 OOM fallback ladder (disable MTP -> disable prefill CUDA graphs -> step Mamba cache `8->5->3` in `bfloat16` -> step context & `--max-total-tokens` down to `8192`) and `*qwen4*` precedence before `*qwen*`.
  - Fixed `scripts/gpu_probe.sh --format env` hardcoded `PROBED_KV_CACHE_DTYPE=nvfp4` bug to emit the probed `KV_DTYPE` (`auto` for Qwen4).
- Version bump `0.7.9` → `0.8.0`.

## [v0.7.9] - 2026-11-30

### Added & Fixed
- **Automatic Node.js (`>=22` LTS) + `npm`/`npx` provisioning in Windows WSL2 & Linux installers (#87)** (`windows/install-windows.ps1`, `install.sh`, `docs/WINDOWS.md`, `windows/tests/wsl-bootstrap.tests.ps1`, `tests/test_installer_features.sh`):
  - Updated `windows/install-windows.ps1` Step `(3)` to idempotently ensure `node` (`>=22` LTS) and `npm`/`npx` are installed inside WSL Ubuntu as `root` via NodeSource 22.x (`deb.nodesource.com/setup_22.x` + `apt-get install -y nodejs`), skipping cleanly when `node >= 22` and `npm` are already present and falling back to `apt-get install -y nodejs npm || apt-get install -y nodejs` when NodeSource is unreachable.
  - Added `ensure_nodejs()` to `install.sh` and invoked it during the global install path before backend/runtime setup, supporting `apt-get` (NodeSource 22.x + apt fallback), `pacman`, `dnf`, and `zypper` via non-fatal `run_sudo` with clean `--dry-run` and isolated sandbox skipping (testable via `HARNESS_TEST_NODEJS_BOOTSTRAP=1`).
  - Added regression coverage in `windows/tests/wsl-bootstrap.tests.ps1` and `tests/test_installer_features.sh`.
- **Aligned stale regression assertions with adaptive SGLang defaults (#88)** (`tests/test_compiler.py`, `tests/test_universal_installer.py`, `tests/test_installer_features.sh`):
  - Updated assertions expecting hardcoded `--disable-prefill-cuda-graph`, `--max-mamba-cache-size 5`, and `SGLANG_HEALTHCHECK_RETRIES:-240` to verify the adaptive `Environment="SGLANG_27B_PREFILL_GRAPH_ARGS="`, `Environment="SGLANG_27B_MAMBA_ARGS="`, `360s` healthcheck default, and progressive `--disable-prefill-cuda-graph` handling in `scripts/sglang_oom_handler.sh`.
  - Allowed canonical GitHub repository URLs in `tests/test_installer_features.sh` Test 13 sanitization check while preserving host-path and handle leak detection.
- Version bump `0.7.8` → `0.7.9`.

## [v0.7.8] - 2026-11-21

### Changed & Fixed
- **Try-with-defaults → progressive automatic fallback for prefill CUDA graphs & Mamba cache across all 3 SGLang models** (`config/systemd/sglang-*.service`, `scripts/sglang_oom_handler.sh`, `install.sh`, `harness/hardware/probe.py`):
  - Restored full-performance defaults across all 3 hybrid Mamba/GDN service templates (`sglang-ornith-1.5-35b.service`, `sglang-ornith-1.5-9b.service`, `sglang-qwen3.8-27b.service`): prefill CUDA graphs are **enabled by default** (`SGLANG_*_PREFILL_GRAPH_ARGS=""`) and Mamba cache uses **SGLang's auto default** (`SGLANG_*_MAMBA_ARGS=""`), so machines with sufficient VRAM headroom (such as 32 GB+ GPUs) keep full prefill CUDA graphs and default Mamba sizing without penalty.
  - Upgraded `scripts/sglang_oom_handler.sh` into a per-model progressive fallback engine persisted in `~/.config/opencode-backends/context_length.state` (isolated per model):
    1. Prefill CUDA graph capture crash/OOM/stall → disables only `--disable-prefill-cuda-graph`, preserving default Mamba cache & context length.
    2. Memory / Mamba pressure (before prefill capture or after prefill is disabled) → steps Mamba cache down `auto → 8 → 5 → 3` (dropping decode CUDA graph `max_bs` to `4` at size `3`), preserving context length.
    3. Context length ladder (`262144 → 131072 → 65536 → 32768`) only after prefill & Mamba bounds are exhausted.
    4. Ignores graceful `SIGTERM` stops and non-memory errors (`401`/`GatedRepoError`, `unrecognized arguments`, `ModuleNotFoundError`); `--reset` restores full defaults.
  - Wired live startup verification in `install.sh` (`verify_backend_healthchecks`) to watch the active unit's systemd `InvocationID` journal for worker crashes (`double free`, `SIGABRT`/`SIGSEGV`, CUDA OOM) or stalled prefill graph capture (`>90s`), invoke `sglang_oom_handler.sh --fallback-step`, restart cleanly, and re-verify automatically without waiting the full 360s timeout.
  - Kept WSL2-only safety tuning (`mem_fraction <= 0.82` on `<= 26 GB` GPUs and `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:False`) while preserving native Linux `mem_fraction=0.88` and `expandable_segments:True`.
- Version bump `0.7.7` → `0.7.8`.

## [v0.7.7] - 2026-11-20

### Fixed
- **SGLang breakable prefill CUDA graph crash (`double free or corruption`), oversized Mamba cache, and WSL2 allocator safety across all 3 models** (`config/systemd/sglang-*.service`, `harness/hardware/probe.py`, `install.sh`):
  - Disabled breakable prefill CUDA graph capture (`--disable-prefill-cuda-graph`), capped decode CUDA graph batch sizes (`--cuda-graph-max-bs-decode`), and bounded Mamba SSM cache slots (`--max-mamba-cache-size`) across all three hybrid Mamba/GDN service templates (`sglang-ornith-1.5-9b.service`, `sglang-ornith-1.5-35b.service`, `sglang-qwen3.8-27b.service`).
  - Added resource-adaptive runtime limits in `harness/hardware/probe.py` (`compute_model_runtime_limits()`) and `install.sh`: tight VRAM tiers (`< 14 GB`) or CPU-offloaded models scale to `--max-mamba-cache-size 3 --cuda-graph-max-bs-decode 4`, while pure-GPU `>= 14 GB` tiers use `--max-mamba-cache-size 5 --cuda-graph-max-bs-decode 8`.
  - Automatically switches `PYTORCH_CUDA_ALLOC_CONF` to `expandable_segments:False` and caps static VRAM fraction to `0.82` on `<= 24 GB` WSL2 GPUs in deployed SGLang units and warmup subshells (avoiding WSL2 GPU-PV `cuMemMap` / CUDA graph conflicts and leaving desktop compositor headroom), while preserving `expandable_segments:True` on native Linux.
- **Clearer Windows WSL Linux password prompt** (`windows/install-windows.ps1`):
  - Replaced the two-step `[y/N]` + password prompt with a single masked `Read-Host -AsSecureString` prompt (`Optional Linux password for '<user>' (press Enter to skip - recommended for WSL auto-login)`), preventing passwords typed at a `y/N` prompt from echoing or being silently discarded.
- Version bump `0.7.6` → `0.7.7`.

## [v0.7.6] - 2026-11-20

### Fixed
- **FlashInfer CCCL compiler/toolkit minor-version mismatch on pip-installed CUDA wheels** (`config/systemd/sglang-*.service`, `install.sh`):
  - PyTorch/FlashInfer venv wheels install `nvidia-cuda-nvcc` (13.4) alongside `nvidia-cuda-runtime` headers (`CUDART_VERSION` 13.0) inside `nvidia/cu13/`, triggering `#error "CUDA compiler and CUDA toolkit headers are incompatible"` in `flashinfer/data/cccl/libcudacxx/include/cuda/std/__cccl/cuda_toolkit.h`.
  - Added `NVCC_PREPEND_FLAGS=-DCCCL_DISABLE_CTK_COMPATIBILITY_CHECK` and `FLASHINFER_EXTRA_CUDAFLAGS=-DCCCL_DISABLE_CTK_COMPATIBILITY_CHECK` to all SGLang systemd service units and the `install.sh` warmup subshell.
  - Raised the default SGLang live healthcheck timeout ceiling from `240s` to `360s` to accommodate first-run FlashInfer JIT kernel compilation on laptop CPUs.
- Version bump `0.7.5` → `0.7.6`.

## [v0.7.5] - 2026-11-20

### Fixed
- **SGLang FlashInfer/PyTorch JIT compilation on fresh Ubuntu/WSL2 hosts** (`config/systemd/sglang-*.service`, `install.sh`, `windows/install-windows.ps1`):
  - Added `%h/.local/share/opencode-sglang-stack/venv/bin` and `%h/.local/share/opencode-sglang-stack/cuda-home/bin` to `PATH` across all SGLang systemd service templates (`sglang-ornith-1.5-9b.service`, `sglang-ornith-1.5-35b.service`, `sglang-qwen3.8-27b.service`) so pip-installed `ninja` in the venv is always discoverable (resolving `FileNotFoundError: [Errno 2] No such file or directory: 'ninja'`).
  - Added `ninja-build` to the WSL2 Ubuntu apt bootstrap package list in `windows/install-windows.ps1`.
  - Added `resolve_sglang_cuda_home()` in `install.sh` to wire a valid `CUDA_HOME` into deployed SGLang units and warmup subshells — preferring system `/opt/cuda` or `/usr/local/cuda` when `bin/nvcc` is present, and otherwise synthesizing `~/.local/share/opencode-sglang-stack/cuda-home` from the venv's pip-installed NVIDIA CUDA toolkit (`nvidia/cu13`, `nvidia/cu12`, or `nvidia/cuda_nvcc`) with `lib64/libcudart.so` and `lib64/stubs/libcuda.so` symlinks for FlashInfer JIT linking.
  - Updated `install.sh` service activation to `systemctl --user restart` an unhealthy/stopped SGLang unit after `daemon-reload` (while leaving an already-healthy server untouched) so `-Refresh` immediately applies updated unit files.
- Version bump `0.7.4` → `0.7.5`.

## [v0.7.4] - 2026-11-20

### Fixed
- **Fresh-PC Windows PowerShell 5.1 runtime crash in `Get-InstalledDistro`** (`windows/install-windows.ps1`):
  - Replaced invalid PS 5.1 `[int](if (...) { ... } else { ... })` parenthesized expression (triggered on fresh machines where `wsl.exe` returns non-zero before WSL is installed) with standard `if`/`else`, hoisted inline `if` out of the return hashtable, and wrapped `wsl.exe` queries with `$ErrorActionPreference = "Continue"`.
  - Used `wsl.exe --install -d Ubuntu --no-launch` (with fallback) so Ubuntu OOBE does not collide with the installer's Step 3b user setup.
- Added PS 5.1 parenthesized-`if` regression guard in `windows/tests/wsl-bootstrap.tests.ps1`.
- Version bump `0.7.3` → `0.7.4`.

## [v0.7.3] - 2026-11-20

### Fixed
- **Windows PowerShell 5.1 & WSL2 bootstrap fixes** (`windows/install-windows.ps1`):
  - Fixed PowerShell 5.1 `EmptyPipeElement` parse errors (moved pipes to trailing line ends and removed raw UTF-8 em-dash), `Test-IsAdmin` operator precedence cast, DISM `.State` detection (plus Windows 11 Store WSL2 where `VirtualMachinePlatform` is enabled without legacy `Microsoft-Windows-Subsystem-Linux`), `Write-State` parenthesized string cast, and Step 2 distro-present reboot-loop guard.
  - Added `--cd ~` to all `wsl.exe` invocations to eliminate UNC path translation warnings, and kept `install.sh` interactive by default (only passing `-y` when `-Quiet` is set).
- **OpenCode auto-install & systemd service resolution** (`install.sh`):
  - Automatically installs the `opencode` CLI (`https://opencode.ai/install`) when missing, symlinks `~/.local/bin/opencode -> ~/.opencode/bin/opencode`, patches `ExecStart=` in `opencode-server.service`, and verifies port `4096` health.
- **Python 3.12 standalone venv for SGLang** (`install.sh`):
  - Provisions Python 3.12 via `uv` when the host ships Python 3.13/3.14+ (e.g. Ubuntu 26.04) so PyTorch/SGLang wheels install cleanly without compiling from source.
- **Hardware-probed model & GPU capability protection** (`install.sh`, `harness/hardware/probe.py`):
  - Fixed `SGLANG_MODEL` default clobbering `gpu_probe.sh` auto-selection so 16 GB GPUs (e.g. RTX 4090 Laptop / RTX 4080) cleanly select and run `sglang-ornith-1.5-9b.service` across systemd, `env`, `opencode.json`, and compiled agents unless `--sglang-model` is explicitly passed.
  - Added NVIDIA compute-capability (`>= 7.5`) and VRAM (`>= 8 GB`) pre-flight guard to skip local SGLang installation, model weight download, and healthcheck polling on unsupported GPUs (e.g. Pascal GTX 1060), plus fail-fast systemd crash-loop detection (`SubState=auto-restart`).
- **Hugging Face token persistence & modern `hf` CLI** (`install.sh`):
  - Replaced deprecated `huggingface-cli` with the modern `hf` CLI (`hf download`), added a step-by-step Hugging Face account & Read token prompt (only prompted when `HF_TOKEN` is unset), and reliably persisted user-pasted tokens into `~/.config/opencode-backends/env`.
- **Guided T3 Code pairing UX** (`install.sh`):
  - Replaced internal jargon with plain-English T3 Code login instructions and runs `t3 pair --ttl 1h` directly during install while showing how to re-run it later.

### Changed
- Added PowerShell 5.1 compatibility assertions in `windows/tests/wsl-bootstrap.tests.ps1` and GPU guard / `hf` CLI / probed-model tests in `tests/test_guided_config_gate.sh`.
- Version bump `0.7.2` → `0.7.3`.

## [v0.7.2] - 2026-11-20

### Added
- **Two self-extracting release artifacts** (`release-build/make_linux_installer.sh`,
  `release-build/make_windows_installer.ps1`, `release-build/release-test`): deterministic
  `base64(tar.gz)` self-extracting installers (`install-agent-harness-v0.7.2-linux.sh` and
  `install-agent-harness-v0.7.2-windows10-11.ps1`) with embedded SHA-256 verification before
  extraction/execution; removes the legacy separate source-tarball release path. —
  [#64](https://github.com/weignerg/agent-harness/issues/64),
  [#65](https://github.com/weignerg/agent-harness/issues/65)
- **Guided per-runtime configuration wizard + human-confirmed T3 completion gate** in
  `install.sh`: interactive checklist covering OpenCode, Claude Code, and Antigravity / T3 Code
  pairing, `OPENCODE_SERVER_USERNAME` ↔ WSL `[user] default=` reconciliation, and a
  human-confirmed end-to-end T3 Supreme Orchestrator verification gate. —
  [#67](https://github.com/weignerg/agent-harness/issues/67)
- **Windows/WSL bootstrap test suite** (`windows/tests/wsl-bootstrap.tests.ps1`) and guided
  wizard/gate regression suite (`tests/test_guided_config_gate.sh`).

### Fixed
- **WSL2 bootstrap hardening** (`windows/install-windows.ps1`): rewritten `Get-InstalledDistro`
  exact-instance detection with `0x80070xxx` error surfacing, `[boot] systemd=true` persistence
  in `/etc/wsl.conf` (and removal of `--no-healthcheck`), interactive Linux username/password/sudo
  setup decoupled from Windows login, and Task Scheduler at-logon auto-resume across the
  mandatory WSL reboot. — [#66](https://github.com/weignerg/agent-harness/issues/66)

### Changed
- **T3 top-level-thread dispatch for team-orchestrators**: refactored harness orchestration rules,
  `core/manifest.json`, and `harness/installer/compiler.py` so per-issue team-orchestrators
  launch as T3 top-level threads (gated on running under T3 Code) with durable `variant: high`
  options compilation. — [#68](https://github.com/weignerg/agent-harness/issues/68)
- Version bump `0.7.1` → `0.7.2`.

## [v0.7.1] - 2026-11-16

### Added
- `windows/install-windows.ps1` — Windows 11 (WSL2) one-command install bootstrap: run from
  inside the downloaded v0.7.1 source bundle; provisions WSL + Ubuntu, handles the single
  mandatory reboot via a resume marker, copies the bundle to a canonical install target, and
  runs `install.sh` inside WSL. (Issue #61)
- `docs/WINDOWS.md` — Windows (WSL) install guide (TLDR one-liner, reboot note,
  requirements, troubleshooting, update/uninstall).
- `README.md` — "Windows (WSL) — PowerShell One-Command Install" quick-start section
  + documentation pointer.

### Changed
- Version bump `0.6.0` → `0.7.1`.

## [v0.6.0] - 2026-11-15

### Added
- Adaptive multi-machine GPU/RAM sizing and CPU offload — [#49](https://github.com/weignerg/agent-harness/issues/49)
- Standardized `sglang-<model>.service` names and deployed `opencode-model-proxy` on port 30000 — [#52](https://github.com/weignerg/agent-harness/issues/52)
- Optional `qwen3.8` model alias; formalized qwen 3.8 as the designated fallback target — [#43](https://github.com/weignerg/agent-harness/issues/43)

### Changed
- Restored full RTX 5090 context and completed the dynamic model proxy — [#48](https://github.com/weignerg/agent-harness/issues/48)
- Synced OpenCode/T3 model lists dynamically from the catalog and rejected unknown models — [#56](https://github.com/weignerg/agent-harness/issues/56)

### Fixed
- Preserved `SGLANG_UNIT=%n` for the OOM handler and guarded proxy startup readiness — [#52](https://github.com/weignerg/agent-harness/issues/52) _(follow-up commit 53f61fe, no issue number in subject)_
- Bumped Qwen 27B Mamba cache size to 5, isolated OOM state, and cleaned up install loops — [#54](https://github.com/weignerg/agent-harness/issues/54)

### Documentation
- Documented supreme-on-qwen / qwen-3.8 fallback + leaf-ornith behavior — [#43](https://github.com/weignerg/agent-harness/issues/43)

### Chore
- Version bump to 0.6.0 — [#58](https://github.com/weignerg/agent-harness/pull/58)

## [v0.5.2] - 2026-11-05

### Added
- Dynamic model router and idle-unloader proxy for orchestrators — [#46](https://github.com/weignerg/agent-harness/pull/46) _(unattributed; no issue number derivable)_

### Changed
- _(none)_

### Fixed
- _(none)_

### Documentation
- _(none)_

### Chore
- Version bump to 0.5.2 — [#47](https://github.com/weignerg/agent-harness/pull/47)

## [v0.5.1] - 2026-11-05

### Added
- `t3-serve.service` working-directory configuration and a `--t3-workdir` installer flag — [#35](https://github.com/weignerg/agent-harness/issues/35)
- Thread-dispatch mechanisms: instruct agents to recognize T3 Code and use thread-dispatch — [#41](https://github.com/weignerg/agent-harness/issues/41)

### Changed
- Synced harness instructions, rules, and workspace entrypoints for T3 Code sessions — [#37](https://github.com/weignerg/agent-harness/issues/37)

### Fixed
- SGLang text-generation corruption fixed, model names cleaned, 256k context verified, supreme-orchestrator restored — [#39](https://github.com/weignerg/agent-harness/issues/39)
- Quoted `MAMBA_ARGS` and enforced whitespace quoting in the env file — [#44](https://github.com/weignerg/agent-harness/pull/44) _(unattributed; no issue number derivable)_

### Documentation
- _(no dedicated docs-only commits in range; docs were folded into feature PRs)_

### Chore
- Version bump to 0.5.1 — [#45](https://github.com/weignerg/agent-harness/pull/45)

## [v0.5.0] - 2026-11-01

### Added
- Automatic `t3-serve` setup: env config, systemd activation, and healthcheck parity with `opencode serve` — [#24](https://github.com/weignerg/agent-harness/issues/24)
- T3 pairing token minted and displayed in the installer summary, with a documented `t3 pair` workflow — [#29](https://github.com/weignerg/agent-harness/issues/29)

### Changed
- SGLang providers/models synced into existing `opencode.json`; sandbox daemon leaks prevented — [#31](https://github.com/weignerg/agent-harness/issues/31)
- Clean, concise model display names for T3 Code readability — [#33](https://github.com/weignerg/agent-harness/issues/33)

### Fixed
- Qwen 27B NVFP4 warmup: switched to `nvidia/Qwen3.8-27B-NVFP4`, validated warmup & service flags, and resolved 27b-q6 GGUF quantization — [#20](https://github.com/weignerg/agent-harness/issues/20)
- Fixed `opencode-sglang-qwen27b.service` sed corruption, warmup CUDA-graph timeout, and service startup — [#23](https://github.com/weignerg/agent-harness/issues/23)
- Used unbraced variable expansion for optional flags in the qwen27b service — [#23](https://github.com/weignerg/agent-harness/issues/23)
- Guarded `opencode` reload and sandbox-regex-pattern review findings — [#31](https://github.com/weignerg/agent-harness/issues/31)
- Pass 1 review findings: Test-18 schema handling and Python timeout fallback — [#29](https://github.com/weignerg/agent-harness/issues/29)

### Documentation
- Codified zero-warmup session context, drive-to-completion, and host invariants in the charter — [#25](https://github.com/weignerg/agent-harness/issues/25)
- Aligned the T3 Code systemd unit name to `t3-serve.service` — [#25](https://github.com/weignerg/agent-harness/issues/25)
- Authored the TL;DR Quickstart & Multi-Runtime Usage Guide — [#19](https://github.com/weignerg/agent-harness/issues/19)

### Chore
- Version bump to 0.5.0 and `develop`→`release` merge — [#21](https://github.com/weignerg/agent-harness/pull/21)

## [v0.4.0] - 2026-10-31

### Added
- Adopted the Qwen 3.8 27B dense profile alongside Ornith 35B, plus a selectable Qwen 3.5 27B dense profile — [#16](https://github.com/weignerg/agent-harness/issues/16)
- Added Claude `--bg` agent-teams dispatch and settings permissions — [#12](https://github.com/weignerg/agent-harness/issues/12)
- Added `t3-serve` systemd unit, installer flags, and docs for T3 Code sessions — [#15](https://github.com/weignerg/agent-harness/issues/15)
- Added base-branch and existing-branch support for hierarchical worktree provisioning — [#10](https://github.com/weignerg/agent-harness/issues/10)
- Added dual-scope (global vs workspace) configuration for the AGY runtime — [#10](https://github.com/weignerg/agent-harness/issues/10)

### Changed
- SSOT architecture + MCP hardening across runtimes, removing legacy templates in favor of a shared core/config — [#10](https://github.com/weignerg/agent-harness/issues/10)
- Multi-runtime parity: canonical 3-agent architecture, refreshed `supreme-orchestrator` permissions, and a clean agent-teams rule — [#9](https://github.com/weignerg/agent-harness/pull/9)

### Fixed
- Runtime bash ask/deny gates and per-role task fan-out for safety — [#13](https://github.com/weignerg/agent-harness/issues/13)
- Review findings for orchestrator git gates and claude parity — [#13](https://github.com/weignerg/agent-harness/issues/13)
- Claude Pass 1 review findings: interactive inspection, kickoff paths, and wildcard deny rules — [#12](https://github.com/weignerg/agent-harness/issues/12)
- AGY: restored `send_message` to silent leaves, compiler-tool invariants, native tool-name alignment, and the multi-tier subagent hierarchy — [#14](https://github.com/weignerg/agent-harness/issues/14)
- SGLang: purged legacy `qwen35` references and enforced per-role task gates; resolved installer-test syntax and clean markers during rollup — [#11](https://github.com/weignerg/agent-harness/issues/11)
- Installer hardening: bare `python3` path, venv-before-sync ordering, leaf `task:deny` compilation, SSOT paths, uninstallation safety, and audit findings across agy/opencode/claude — [#10](https://github.com/weignerg/agent-harness/issues/10)
- opencode: restored sampling hyperparams and the question-tools map; corrected permission-evaluation order, MCP module pathing, and host safety guards — [#10](https://github.com/weignerg/agent-harness/issues/10)

### Documentation
- Codified the hierarchical epic & nested-issue workflow across runtimes — [#10](https://github.com/weignerg/agent-harness/issues/10)

### Chore
- Version bump to 0.4.0 — [#18](https://github.com/weignerg/agent-harness/pull/18)

## Earlier releases (v0.1.0–v0.3.0)

<a name="earlier-releases-v010v030"></a>
Full release notes and history for versions **v0.1.0 through v0.3.0** live on the GitHub release
pages (linked in the repository's [Releases](https://github.com/weignerg/agent-harness/releases)
section). This file begins tracking from v0.4.0.
