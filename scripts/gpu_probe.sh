#!/usr/bin/env bash
# ==============================================================================
# gpu_probe.sh
# Probe the host GPU and emit an optimized SGLang + OpenCode profile
# as JSON, env, or flags.
#
# Delegates to `python3 -m harness.hardware.probe "$@"` with a resilient
# pure-shell procfs fallback if Python or the harness module is unavailable.
#
# Profiles:
#   rtx-5090      ~32 GB        memory_fraction 0.88  max_ctx 262144
#   rtx-pro-6000  ~48-96 GB     memory_fraction 0.90  max_ctx 262144
#   rtx-spark     ~128 GB unified memory_fraction 0.92  max_ctx 512000
#   rtx-4090      ~24 GB        memory_fraction 0.88  max_ctx 65536 / 262144
#   rtx-4080      ~16 GB        memory_fraction 0.88  max_ctx 262144
#   rtx-4070      ~12 GB        memory_fraction 0.85  max_ctx 65536
#   fallback      any <8 GB     memory_fraction 0.80  max_ctx 32768
#
# Usage:
#   scripts/gpu_probe.sh [--format json|env|flags] [--override-gpu <type>] [--target-context <int>] [--model <model>]
# ==============================================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Attempt Python module delegation first
if command -v python3 >/dev/null 2>&1; then
    if PYTHONPATH="${REPO_DIR}:${PYTHONPATH:-}" python3 -m harness.hardware.probe "$@"; then
        exit 0
    fi
fi

# ==============================================================================
# Pure-shell fallback (Procfs + Sysfs)
# ==============================================================================
FORMAT="json"
OVERRIDE_GPU=""
TARGET_CONTEXT=""
SELECTED_MODEL=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --format)
            FORMAT="${2:-json}"
            shift 2
            ;;
        --format=*)
            FORMAT="${1#*=}"
            shift
            ;;
        --override-gpu)
            OVERRIDE_GPU="${2:-}"
            shift 2
            ;;
        --override-gpu=*)
            OVERRIDE_GPU="${1#*=}"
            shift
            ;;
        --target-context)
            TARGET_CONTEXT="${2:-}"
            shift 2
            ;;
        --target-context=*)
            TARGET_CONTEXT="${1#*=}"
            shift
            ;;
        --model)
            SELECTED_MODEL="${2:-}"
            shift 2
            ;;
        --model=*)
            SELECTED_MODEL="${1#*=}"
            shift
            ;;
        -h|--help)
            cat << EOF
Usage: gpu_probe.sh [--format json|env|flags] [--override-gpu <type>] [--target-context <int>] [--model <model>]

Detects the host GPU and prints an SGLang/OpenCode profile.

Options:
  --format <fmt>         Output format: json (default), env, or flags
  --override-gpu <type>  Force profile: rtx-5090 | rtx-pro-6000 | rtx-spark | rtx-4090 | rtx-4080 | rtx-4070 | fallback
  --target-context <int> Desired target context window size
  --model <model>        Query sizing for model: ornith-1.5-35b | qwen3.8-27b | ornith-1.5-9b | qwen4-35b-a3b
  -h, --help             Show this help
EOF
            exit 0
            ;;
        *)
            echo "❌ Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

# Read host memory and cpu info
HOST_RAM_MB=32768
if [ -r /proc/meminfo ]; then
    raw_ram="$(grep -E '^MemTotal:' /proc/meminfo | awk '{print $2}')"
    if [[ "$raw_ram" =~ ^[0-9]+$ ]]; then
        HOST_RAM_MB=$(( raw_ram / 1024 ))
    fi
fi
HOST_RAM_GB=$(( HOST_RAM_MB / 1024 ))

HOST_CPU_CORES=1
if [ -r /proc/cpuinfo ]; then
    raw_cores="$(grep -c '^processor' /proc/cpuinfo || echo 1)"
    if [[ "$raw_cores" =~ ^[0-9]+$ && "$raw_cores" -gt 0 ]]; then
        HOST_CPU_CORES="$raw_cores"
    fi
fi

# Detect GPUs from procfs and sysfs
detect_procfs_gpus() {
    local pci_dev_dir="/sys/bus/pci/devices"
    [ -d "$pci_dev_dir" ] || return 1

    local gpus=()
    for dev in "$pci_dev_dir"/*; do
        [ -d "$dev" ] || continue
        [ -f "$dev/vendor" ] && [ -f "$dev/class" ] || continue
        
        local vendor pci_class
        vendor="$(cat "$dev/vendor" 2>/dev/null || true)"
        pci_class="$(cat "$dev/class" 2>/dev/null || true)"
        
        # Check NVIDIA vendor 0x10de and VGA/3D controller
        if [[ "$vendor" == "0x10de" && ( "$pci_class" == 0x0300* || "$pci_class" == 0x0302* ) ]]; then
            local bus_id driver
            bus_id="$(basename "$dev")"
            driver="unknown"
            if [ -L "$dev/driver" ]; then
                driver="$(basename "$(readlink -f "$dev/driver")")"
            fi
            
            # Filter out non-nvidia drivers
            [ "$driver" = "nvidia" ] || continue
            
            local name="NVIDIA GPU" vram_mb=0 cc="8.0"
            if [ -f "/proc/driver/nvidia/gpus/${bus_id}/information" ]; then
                name="$(grep -E '^Model:' "/proc/driver/nvidia/gpus/${bus_id}/information" | cut -d':' -f2 | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
            fi
            
            # VRAM check from resource1
            if [ -f "$dev/resource1" ]; then
                local res1_size
                res1_size="$(stat -c %s "$dev/resource1" 2>/dev/null || echo 0)"
                if [[ "$res1_size" =~ ^[0-9]+$ && "$res1_size" -gt 0 ]]; then
                    vram_mb=$(( res1_size / (1024 * 1024) ))
                fi
            fi
            
            # Estimate CC and fallback VRAM by name
            local name_upper="${name^^}"
            if [[ "$name_upper" == *"5090"* ]]; then
                cc="12.0"; [ "$vram_mb" -eq 0 ] && vram_mb=32768
            elif [[ "$name_upper" == *"5080"* ]]; then
                cc="12.0"; [ "$vram_mb" -eq 0 ] && vram_mb=16384
            elif [[ "$name_upper" == *"SPARK"* ]]; then
                cc="12.0"; [ "$vram_mb" -eq 0 ] && vram_mb=131072
            elif [[ "$name_upper" == *"H100"* || "$name_upper" == *"H200"* ]]; then
                cc="9.0"; [ "$vram_mb" -eq 0 ] && vram_mb=81920
            elif [[ "$name_upper" == *"PRO 6000"* || "$name_upper" == *"6000"* ]]; then
                cc="8.9"; [ "$vram_mb" -eq 0 ] && vram_mb=49152
            elif [[ "$name_upper" == *"4090"* ]]; then
                cc="8.9"; [ "$vram_mb" -eq 0 ] && vram_mb=24576
            elif [[ "$name_upper" == *"4080"* ]]; then
                cc="8.9"; [ "$vram_mb" -eq 0 ] && vram_mb=16384
            elif [[ "$name_upper" == *"4070"* ]]; then
                cc="8.9"; [ "$vram_mb" -eq 0 ] && vram_mb=12288
            elif [[ "$name_upper" == *"3090"* ]]; then
                cc="8.6"; [ "$vram_mb" -eq 0 ] && vram_mb=24576
            elif [[ "$name_upper" == *"3080"* ]]; then
                cc="8.6"; [ "$vram_mb" -eq 0 ] && vram_mb=10240
            elif [[ "$name_upper" == *"1060"* ]]; then
                cc="6.1"; [ "$vram_mb" -eq 0 ] && vram_mb=6144
            fi
            
            # Filter CC < 8.0
            local cc_major="${cc%%.*}"
            if [[ "$cc_major" -lt 8 ]]; then
                continue
            fi
            
            echo "${name}|${vram_mb}|${cc}|${bus_id}"
        fi
    done
}

GPU_NAME="NVIDIA GPU"
VRAM_MB=0
CC="8.0"
TP_SIZE=1
CVD="0"

if [ -n "$OVERRIDE_GPU" ]; then
    if [[ "$OVERRIDE_GPU" == *","* ]]; then
        if command -v python3 >/dev/null 2>&1; then
            py_args=(--format "$FORMAT" --override-gpu "$OVERRIDE_GPU")
            [ -n "$TARGET_CONTEXT" ] && py_args+=(--target-context "$TARGET_CONTEXT")
            [ -n "$SELECTED_MODEL" ] && py_args+=(--model "$SELECTED_MODEL")
            if PYTHONPATH="${REPO_DIR}:${PYTHONPATH:-}" python3 -m harness.hardware.probe "${py_args[@]}"; then
                exit 0
            fi
        fi
        IFS=',' read -r csv_name csv_vram csv_cc _ <<< "$OVERRIDE_GPU"
        GPU_NAME="$(echo "${csv_name:-NVIDIA GPU}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
        VRAM_MB="$(echo "${csv_vram:-0}" | tr -cd '0-9')"
        VRAM_MB="${VRAM_MB:-0}"
        CC="$(echo "${csv_cc:-8.0}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
    else
        case "$OVERRIDE_GPU" in
            rtx-5090|5090) GPU_NAME="NVIDIA GeForce RTX 5090 (32GB)"; VRAM_MB=32768; CC="12.0" ;;
            rtx-pro-6000|pro-6000|6000) GPU_NAME="NVIDIA RTX PRO 6000"; VRAM_MB=49152; CC="8.9" ;;
            rtx-spark|spark) GPU_NAME="NVIDIA RTX Spark 128GB Unified Memory"; VRAM_MB=131072; CC="12.0" ;;
            rtx-4090|4090) GPU_NAME="NVIDIA GeForce RTX 4090 (24GB)"; VRAM_MB=24576; CC="8.9" ;;
            rtx-4080|4080) GPU_NAME="NVIDIA GeForce RTX 4080 (16GB)"; VRAM_MB=16384; CC="8.9" ;;
            rtx-4070|4070) GPU_NAME="NVIDIA GeForce RTX 4070 (12GB)"; VRAM_MB=12288; CC="8.9" ;;
            fallback) GPU_NAME="unknown GPU device"; VRAM_MB=0; CC="0.0" ;;
            *) echo "❌ Unknown --override-gpu value: $OVERRIDE_GPU" >&2; exit 1 ;;
        esac
    fi
else
    mapfile -t detected < <(detect_procfs_gpus)
    if [ "${#detected[@]}" -gt 0 ]; then
        TP_SIZE="${#detected[@]}"
        IFS='|' read -r GPU_NAME VRAM_MB CC BUS_ID <<< "${detected[0]}"
        if [ "$TP_SIZE" -gt 1 ]; then
            # Homogeneous multi-GPU aggregation
            VRAM_MB=$(( VRAM_MB * TP_SIZE ))
            CVD="0"
            for ((i=1; i<TP_SIZE; i++)); do CVD="${CVD},${i}"; done
        fi
    fi
fi

VRAM_GB=$(( VRAM_MB / 1024 ))

# Profile and per-model sizing decision
PROFILE="fallback"
MODEL="ornith-1.5-9b"
MODEL_PATH="ornith-ai/Ornith-1.5-9B-NVFP4"
SERVICE="sglang-ornith-1.5-9b.service"
MAX_CTX=32768
MEM_FRACTION=0.80
OFFLOAD="pure-gpu"
CPU_OFFLOAD=false
CPU_OFFLOAD_GB=0
KV_DTYPE="nvfp4"

O35_CTX=16384; O35_MEM=0.80; O35_OFFLOAD=true; O35_OFFLOAD_GB=16; O35_REC_GB=16; O35_MODE="cpu-offload"
Q27_CTX=16384; Q27_MEM=0.80; Q27_OFFLOAD=true; Q27_OFFLOAD_GB=16; Q27_REC_GB=16; Q27_MODE="cpu-offload"
O9_CTX=32768;  O9_MEM=0.80;  O9_OFFLOAD=false; O9_OFFLOAD_GB=0;   O9_REC_GB=0;   O9_MODE="pure-gpu"

name_lower="${GPU_NAME,,}"
if [[ "$VRAM_GB" -ge 100 || "$name_lower" == *"spark"* ]]; then
    PROFILE="rtx-spark"
    O35_CTX=262144
    [[ "$name_lower" == *"spark"* ]] && O35_CTX=512000
    [ -n "$TARGET_CONTEXT" ] && O35_CTX="$TARGET_CONTEXT"
    O35_MEM=0.92; O35_OFFLOAD=false; O35_OFFLOAD_GB=0; O35_REC_GB=0
    O35_MODE="pure-gpu"; [[ "$name_lower" == *"spark"* ]] && O35_MODE="unified-memory"
    Q27_CTX=262144; [ -n "$TARGET_CONTEXT" ] && Q27_CTX="$TARGET_CONTEXT"
    Q27_MEM=0.88; Q27_OFFLOAD=false; Q27_OFFLOAD_GB=0; Q27_REC_GB=0; Q27_MODE="$O35_MODE"
    O9_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O9_CTX="$TARGET_CONTEXT"
    O9_MEM=0.88; O9_OFFLOAD=false; O9_OFFLOAD_GB=0; O9_REC_GB=0; O9_MODE="$O35_MODE"
    MODEL="ornith-1.5-35b"
elif [[ "$VRAM_GB" -ge 44 || "$name_lower" == *"pro 6000"* || "$name_lower" == *"pro-6000"* ]]; then
    PROFILE="rtx-pro-6000"
    O35_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O35_CTX="$TARGET_CONTEXT"
    O35_MEM=0.90; O35_OFFLOAD=false; O35_OFFLOAD_GB=0; O35_REC_GB=0; O35_MODE="pure-gpu"
    Q27_CTX=262144; [ -n "$TARGET_CONTEXT" ] && Q27_CTX="$TARGET_CONTEXT"
    Q27_MEM=0.88; Q27_OFFLOAD=false; Q27_OFFLOAD_GB=0; Q27_REC_GB=0; Q27_MODE="pure-gpu"
    O9_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O9_CTX="$TARGET_CONTEXT"
    O9_MEM=0.88; O9_OFFLOAD=false; O9_OFFLOAD_GB=0; O9_REC_GB=0; O9_MODE="pure-gpu"
    MODEL="ornith-1.5-35b"
elif [[ "$VRAM_GB" -ge 30 ]]; then
    PROFILE="rtx-5090"
    O35_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O35_CTX="$TARGET_CONTEXT"
    O35_MEM=0.88; O35_OFFLOAD=false; O35_OFFLOAD_GB=0; O35_REC_GB=0; O35_MODE="pure-gpu"
    Q27_CTX=262144; [ -n "$TARGET_CONTEXT" ] && Q27_CTX="$TARGET_CONTEXT"
    Q27_MEM=0.88; Q27_OFFLOAD=false; Q27_OFFLOAD_GB=0; Q27_REC_GB=0; Q27_MODE="pure-gpu"
    O9_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O9_CTX="$TARGET_CONTEXT"
    O9_MEM=0.88; O9_OFFLOAD=false; O9_OFFLOAD_GB=0; O9_REC_GB=0; O9_MODE="pure-gpu"
    MODEL="ornith-1.5-35b"
elif [[ "$VRAM_GB" -ge 20 ]]; then
    PROFILE="rtx-4090"
    O35_MEM=0.88
    if [[ -n "$TARGET_CONTEXT" && "$TARGET_CONTEXT" -ge 262144 && "$HOST_RAM_GB" -ge 32 ]]; then
        O35_CTX=262144; O35_OFFLOAD=true; O35_OFFLOAD_GB=8; O35_REC_GB=8; O35_MODE="cpu-offload"
    elif [[ "$HOST_RAM_GB" -ge 32 ]]; then
        O35_CTX=65536; [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt 65536 ] && O35_CTX="$TARGET_CONTEXT"
        O35_OFFLOAD=false; O35_OFFLOAD_GB=0; O35_REC_GB=8; O35_MODE="pure-gpu"
    else
        O35_CTX=65536; [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt 65536 ] && O35_CTX="$TARGET_CONTEXT"
        O35_OFFLOAD=false; O35_OFFLOAD_GB=0; O35_REC_GB=0; O35_MODE="pure-gpu"
    fi
    Q27_MEM=0.88
    if [[ "$HOST_RAM_GB" -ge 32 ]]; then
        Q27_CTX=65536; [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt 65536 ] && Q27_CTX="$TARGET_CONTEXT"
        Q27_OFFLOAD=true; Q27_OFFLOAD_GB=6; Q27_REC_GB=6; Q27_MODE="cpu-offload"
    else
        Q27_CTX=32768; [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt 32768 ] && Q27_CTX="$TARGET_CONTEXT"
        Q27_OFFLOAD=false; Q27_OFFLOAD_GB=0; Q27_REC_GB=0; Q27_MODE="pure-gpu"
    fi
    O9_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O9_CTX="$TARGET_CONTEXT"
    O9_MEM=0.88; O9_OFFLOAD=false; O9_OFFLOAD_GB=0; O9_REC_GB=0; O9_MODE="pure-gpu"
    MODEL="ornith-1.5-35b"
elif [[ "$VRAM_GB" -ge 14 ]]; then
    PROFILE="rtx-4080"
    if [[ "$HOST_RAM_GB" -ge 48 ]]; then
        O35_CTX=32768; O35_OFFLOAD_GB=14; O35_REC_GB=14
    else
        O35_CTX=16384; O35_OFFLOAD_GB=12; O35_REC_GB=12
    fi
    [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt "$O35_CTX" ] && O35_CTX="$TARGET_CONTEXT"
    O35_MEM=0.88; O35_OFFLOAD=true; O35_MODE="cpu-offload"
    Q27_CTX="$O35_CTX"; Q27_MEM=0.88; Q27_OFFLOAD=true; Q27_OFFLOAD_GB="$O35_OFFLOAD_GB"; Q27_REC_GB="$O35_REC_GB"; Q27_MODE="cpu-offload"
    O9_CTX=262144; [ -n "$TARGET_CONTEXT" ] && O9_CTX="$TARGET_CONTEXT"
    O9_MEM=0.88; O9_OFFLOAD=false; O9_OFFLOAD_GB=0; O9_REC_GB=0; O9_MODE="pure-gpu"
    MODEL="ornith-1.5-9b"
elif [[ "$VRAM_GB" -ge 8 ]]; then
    PROFILE="rtx-4070"
    O35_CTX=16384; [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt 16384 ] && O35_CTX="$TARGET_CONTEXT"
    O35_MEM=0.85; O35_OFFLOAD=true; O35_OFFLOAD_GB=16; O35_REC_GB=16; O35_MODE="cpu-offload"
    Q27_CTX="$O35_CTX"; Q27_MEM=0.85; Q27_OFFLOAD=true; Q27_OFFLOAD_GB=16; Q27_REC_GB=16; Q27_MODE="cpu-offload"
    O9_CTX=32768; [[ "$VRAM_GB" -ge 12 ]] && O9_CTX=65536
    [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt "$O9_CTX" ] && O9_CTX="$TARGET_CONTEXT"
    O9_MEM=0.85; O9_OFFLOAD=false; O9_OFFLOAD_GB=0; O9_REC_GB=0; O9_MODE="pure-gpu"
    MODEL="ornith-1.5-9b"
fi

# Qwen4 precision & model selection (must precede 35b / qwen matchers)
Q4_PREC="nvfp4"
Q4_MODEL_PATH="RadixArk/Qwen4-35B-A3B-NVFP4"
if [ -n "$SELECTED_MODEL" ]; then
    sm_lower="${SELECTED_MODEL,,}"
    case "$sm_lower" in
        qwen4-fp8|qwen4-35b-a3b-fp8|qwen/qwen4-35b-a3b-fp8)
            MODEL="qwen4-35b-a3b"; Q4_PREC="fp8"; Q4_MODEL_PATH="Qwen/Qwen4-35B-A3B-FP8"
            ;;
        qwen4-bf16|qwen4-35b-a3b-bf16|qwen/qwen4-35b-a3b)
            MODEL="qwen4-35b-a3b"; Q4_PREC="bf16"; Q4_MODEL_PATH="Qwen/Qwen4-35B-A3B"
            ;;
        qwen4|qwen4-35b|qwen4-35b-a3b|qwen4-nvfp4|qwen4-35b-a3b-nvfp4|radixark/qwen4-35b-a3b-nvfp4)
            MODEL="qwen4-35b-a3b"; Q4_PREC="nvfp4"; Q4_MODEL_PATH="RadixArk/Qwen4-35B-A3B-NVFP4"
            ;;
        *ornith-1.5-35b*|*ornith-35b*|35b) MODEL="ornith-1.5-35b" ;;
        *qwen3.8*|*qwen-3.8*|*27b*) MODEL="qwen3.8-27b" ;;
        *ornith-1.5-9b*|*ornith-9b*|9b) MODEL="ornith-1.5-9b" ;;
        *) echo "❌ Unknown --model value: $SELECTED_MODEL" >&2; exit 1 ;;
    esac
fi

# Compute Qwen4-35B-A3B sizing (NVFP4 / FP8 / BF16) strictly from measured VRAM_GB & HOST_RAM_GB
Q4_SUPPORTED=false
Q4_UNSUPPORTED_REASON=""
Q4_PLE_OFFLOAD=true
Q4_PLE_BACKEND="pinned"
Q4_MEM=0.90
Q4_CTX=0
Q4_MAX_TOTAL_TOKENS="0"
Q4_MAX_RUNNING_REQUESTS=1
Q4_CHUNKED_PREFILL_SIZE=512
Q4_DISABLE_RADIX_CACHE=true
Q4_DISABLE_PREFILL_CG=true
Q4_CG_MAX_BS=4
Q4_SPECULATIVE=false
Q4_MODE="unsupported"
IS_SPARK_GPU=false
[[ "$name_lower" == *"spark"* ]] && IS_SPARK_GPU=true

if [ "$Q4_PREC" = "fp8" ]; then
    if [[ "$VRAM_GB" -ge 78 || "$IS_SPARK_GPU" = true ]]; then
        Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=false; Q4_MEM=0.90
        [ "$IS_SPARK_GPU" = true ] && Q4_MEM=0.92
        Q4_CTX=131072; [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
        Q4_MAX_TOTAL_TOKENS="null"; Q4_MAX_RUNNING_REQUESTS=4
        Q4_CHUNKED_PREFILL_SIZE=2048; [[ "$VRAM_GB" -ge 94 || "$IS_SPARK_GPU" = true ]] && Q4_CHUNKED_PREFILL_SIZE=4096
        Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
        Q4_MODE="pure-gpu"; [ "$IS_SPARK_GPU" = true ] && Q4_MODE="unified-memory"
    elif [[ "$VRAM_GB" -ge 44 ]]; then
        if [[ "$HOST_RAM_GB" -ge 30 ]]; then
            Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=true; Q4_MEM=0.90
            if [[ "$VRAM_GB" -ge 60 ]]; then
                Q4_CTX=131072; Q4_MAX_TOTAL_TOKENS="null"
            else
                Q4_CTX=65536; Q4_MAX_TOTAL_TOKENS="65536"
            fi
            [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
            Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=2048
            Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
            Q4_MODE="ple-offload"
        else
            Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B FP8 with PLE offload requires >=32 GB host RAM; detected ${HOST_RAM_GB} GB."
        fi
    else
        Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B FP8 requires >=44 GB VRAM; detected ${VRAM_GB} GB VRAM. Use qwen4-nvfp4 on 32 GB GPUs."
    fi
elif [ "$Q4_PREC" = "bf16" ]; then
    if [[ "$VRAM_GB" -ge 120 || "$IS_SPARK_GPU" = true ]]; then
        Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=false; Q4_MEM=0.90
        [ "$IS_SPARK_GPU" = true ] && Q4_MEM=0.92
        Q4_CTX=131072; [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
        Q4_MAX_TOTAL_TOKENS="null"; Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=2048
        Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
        Q4_MODE="pure-gpu"; [ "$IS_SPARK_GPU" = true ] && Q4_MODE="unified-memory"
    elif [[ "$VRAM_GB" -ge 78 ]]; then
        if [[ "$HOST_RAM_GB" -ge 60 ]]; then
            Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=true; Q4_MEM=0.90
            Q4_CTX=131072; [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
            Q4_MAX_TOTAL_TOKENS="65536"; Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=2048
            Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
            Q4_MODE="ple-offload"
        else
            Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B BF16 with PLE offload requires >=64 GB host RAM; detected ${HOST_RAM_GB} GB."
        fi
    else
        Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B BF16 requires >=80 GB VRAM; detected ${VRAM_GB} GB VRAM."
    fi
else
    if [[ "$VRAM_GB" -ge 78 || "$IS_SPARK_GPU" = true ]]; then
        Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=false; Q4_MEM=0.90
        [ "$IS_SPARK_GPU" = true ] && Q4_MEM=0.92
        Q4_CTX=262144; [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
        Q4_MAX_TOTAL_TOKENS="null"; Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=4096
        Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
        Q4_MODE="pure-gpu"; [ "$IS_SPARK_GPU" = true ] && Q4_MODE="unified-memory"
    elif [[ "$VRAM_GB" -ge 60 ]]; then
        Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=false; Q4_MEM=0.90
        Q4_CTX=131072; [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
        Q4_MAX_TOTAL_TOKENS="null"; Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=2048
        Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
        Q4_MODE="pure-gpu"
    elif [[ "$VRAM_GB" -ge 44 ]]; then
        if [[ "$HOST_RAM_GB" -ge 30 ]]; then
            Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=true; Q4_MEM=0.90
            Q4_CTX=131072; [ -n "$TARGET_CONTEXT" ] && Q4_CTX="$TARGET_CONTEXT"
            Q4_MAX_TOTAL_TOKENS="65536"; Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=2048
            Q4_DISABLE_RADIX_CACHE=false; Q4_DISABLE_PREFILL_CG=false; Q4_CG_MAX_BS=8; Q4_SPECULATIVE=true
            Q4_MODE="ple-offload"
        else
            Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B NVFP4 with PLE offload requires >=32 GB host RAM; detected ${HOST_RAM_GB} GB."
        fi
    elif [[ "$VRAM_GB" -ge 30 ]]; then
        if [[ "$HOST_RAM_GB" -ge 30 ]]; then
            Q4_SUPPORTED=true; Q4_PLE_OFFLOAD=true; Q4_MEM=0.93
            Q4_CTX=16384; [ -n "$TARGET_CONTEXT" ] && [ "$TARGET_CONTEXT" -lt 16384 ] && Q4_CTX="$TARGET_CONTEXT"
            Q4_MAX_TOTAL_TOKENS="$Q4_CTX"; Q4_MAX_RUNNING_REQUESTS=4; Q4_CHUNKED_PREFILL_SIZE=512
            Q4_DISABLE_RADIX_CACHE=true; Q4_DISABLE_PREFILL_CG=true; Q4_CG_MAX_BS=4; Q4_SPECULATIVE=true
            Q4_MODE="ple-offload"
        else
            Q4_MEM=0.93
            Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B NVFP4 on 32 GB VRAM requires >=32 GB host RAM for PLE offload; detected ${HOST_RAM_GB} GB."
        fi
    else
        [[ "$VRAM_GB" -lt 20 ]] && Q4_MEM=0.88
        Q4_UNSUPPORTED_REASON="Qwen4-35B-A3B requires >=32 GB VRAM (NVFP4 + PLE offload uses ~27.9-29.6 GiB VRAM + ~25 GiB host RAM); detected ${VRAM_GB} GB VRAM."
    fi
fi

PLE_OFFLOAD=false
PLE_BACKEND="pinned"
MAX_TOTAL_TOKENS=""
MAX_RUNNING_REQUESTS=1
CHUNKED_PREFILL_SIZE=2048
DISABLE_RADIX_CACHE=false
DISABLE_PREFILL_CG=false
CG_MAX_BS=8
SPECULATIVE_ENABLED=false
MODEL_SUPPORTED=true
MODEL_UNSUPPORTED_REASON=""

case "$MODEL" in
    ornith-1.5-35b)
        MODEL_PATH="ornith-ai/Ornith-1.5-35B-A3B-NVFP4"
        SERVICE="sglang-ornith-1.5-35b.service"
        MAX_CTX="$O35_CTX"; MEM_FRACTION="$O35_MEM"; OFFLOAD="$O35_MODE"; CPU_OFFLOAD="$O35_OFFLOAD"; CPU_OFFLOAD_GB="$O35_OFFLOAD_GB"; KV_DTYPE="nvfp4"
        ;;
    qwen3.8-27b)
        MODEL_PATH="nvidia/Qwen3.8-27B-NVFP4"
        SERVICE="sglang-qwen3.8-27b.service"
        MAX_CTX="$Q27_CTX"; MEM_FRACTION="$Q27_MEM"; OFFLOAD="$Q27_MODE"; CPU_OFFLOAD="$Q27_OFFLOAD"; CPU_OFFLOAD_GB="$Q27_OFFLOAD_GB"; KV_DTYPE="fp8_e4m3"
        ;;
    ornith-1.5-9b)
        MODEL_PATH="ornith-ai/Ornith-1.5-9B-NVFP4"
        SERVICE="sglang-ornith-1.5-9b.service"
        MAX_CTX="$O9_CTX"; MEM_FRACTION="$O9_MEM"; OFFLOAD="$O9_MODE"; CPU_OFFLOAD="$O9_OFFLOAD"; CPU_OFFLOAD_GB="$O9_OFFLOAD_GB"; KV_DTYPE="nvfp4"
        ;;
    qwen4-35b-a3b)
        MODEL_PATH="$Q4_MODEL_PATH"
        SERVICE="sglang-qwen4-35b-a3b.service"
        MAX_CTX="$Q4_CTX"; MEM_FRACTION="$Q4_MEM"; OFFLOAD="$Q4_MODE"; CPU_OFFLOAD=false; CPU_OFFLOAD_GB=0; KV_DTYPE="auto"
        PLE_OFFLOAD="$Q4_PLE_OFFLOAD"; PLE_BACKEND="$Q4_PLE_BACKEND"
        [ "$Q4_MAX_TOTAL_TOKENS" != "null" ] && MAX_TOTAL_TOKENS="$Q4_MAX_TOTAL_TOKENS"
        MAX_RUNNING_REQUESTS="$Q4_MAX_RUNNING_REQUESTS"; CHUNKED_PREFILL_SIZE="$Q4_CHUNKED_PREFILL_SIZE"
        DISABLE_RADIX_CACHE="$Q4_DISABLE_RADIX_CACHE"; DISABLE_PREFILL_CG="$Q4_DISABLE_PREFILL_CG"
        CG_MAX_BS="$Q4_CG_MAX_BS"; SPECULATIVE_ENABLED="$Q4_SPECULATIVE"
        MODEL_SUPPORTED="$Q4_SUPPORTED"; MODEL_UNSUPPORTED_REASON="$Q4_UNSUPPORTED_REASON"
        ;;
esac

# Ensure display name includes VRAM if not present
DISPLAY_GPU="$GPU_NAME"
if [[ "$DISPLAY_GPU" != *"GB"* && "$VRAM_GB" -gt 0 ]]; then
    DISPLAY_GPU="${GPU_NAME} (${VRAM_GB}GB)"
fi

JSON_MAX_TOTAL_TOKENS="null"
[ -n "$MAX_TOTAL_TOKENS" ] && JSON_MAX_TOTAL_TOKENS="$MAX_TOTAL_TOKENS"

if [ "$FORMAT" = "json" ]; then
    cat << EOF
{
  "profile": "${PROFILE}",
  "memory_fraction": ${MEM_FRACTION},
  "max_context": ${MAX_CTX},
  "kv_cache_dtype": "${KV_DTYPE}",
  "offload": "${OFFLOAD}",
  "gpu": "${DISPLAY_GPU}",
  "model": "${MODEL}",
  "model_path": "${MODEL_PATH}",
  "service": "${SERVICE}",
  "tensor_parallel_size": ${TP_SIZE},
  "cuda_visible_devices": "${CVD}",
  "cpu_offload": ${CPU_OFFLOAD},
  "cpu_offload_gb": ${CPU_OFFLOAD_GB},
  "vram_gb": ${VRAM_GB}.0,
  "total_vram_mb": ${VRAM_MB},
  "host_ram_gb": ${HOST_RAM_GB}.0,
  "host_cpu_cores": ${HOST_CPU_CORES},
  "detection_tier": "procfs-fallback",
  "ple_offload_embedding": ${PLE_OFFLOAD},
  "ple_offload_backend": "${PLE_BACKEND}",
  "max_total_tokens": ${JSON_MAX_TOTAL_TOKENS},
  "max_running_requests": ${MAX_RUNNING_REQUESTS},
  "chunked_prefill_size": ${CHUNKED_PREFILL_SIZE},
  "disable_radix_cache": ${DISABLE_RADIX_CACHE},
  "disable_prefill_cuda_graph": ${DISABLE_PREFILL_CG},
  "cuda_graph_max_bs_decode": ${CG_MAX_BS},
  "speculative_enabled": ${SPECULATIVE_ENABLED},
  "supported": ${MODEL_SUPPORTED},
  "unsupported_reason": "${MODEL_UNSUPPORTED_REASON}",
  "model_sizing": {
    "ornith-1.5-35b": {
      "model": "ornith-1.5-35b",
      "model_path": "ornith-ai/Ornith-1.5-35B-A3B-NVFP4",
      "service": "sglang-ornith-1.5-35b.service",
      "max_context": ${O35_CTX},
      "memory_fraction": ${O35_MEM},
      "cpu_offload": ${O35_OFFLOAD},
      "cpu_offload_gb": ${O35_OFFLOAD_GB},
      "recommended_cpu_offload_gb": ${O35_REC_GB},
      "offload": "${O35_MODE}"
    },
    "qwen3.8-27b": {
      "model": "qwen3.8-27b",
      "model_path": "nvidia/Qwen3.8-27B-NVFP4",
      "service": "sglang-qwen3.8-27b.service",
      "max_context": ${Q27_CTX},
      "memory_fraction": ${Q27_MEM},
      "cpu_offload": ${Q27_OFFLOAD},
      "cpu_offload_gb": ${Q27_OFFLOAD_GB},
      "recommended_cpu_offload_gb": ${Q27_REC_GB},
      "offload": "${Q27_MODE}"
    },
    "ornith-1.5-9b": {
      "model": "ornith-1.5-9b",
      "model_path": "ornith-ai/Ornith-1.5-9B-NVFP4",
      "service": "sglang-ornith-1.5-9b.service",
      "max_context": ${O9_CTX},
      "memory_fraction": ${O9_MEM},
      "cpu_offload": ${O9_OFFLOAD},
      "cpu_offload_gb": ${O9_OFFLOAD_GB},
      "recommended_cpu_offload_gb": ${O9_REC_GB},
      "offload": "${O9_MODE}"
    },
    "qwen4-35b-a3b": {
      "model": "qwen4-35b-a3b",
      "model_path": "${Q4_MODEL_PATH}",
      "service": "sglang-qwen4-35b-a3b.service",
      "precision": "${Q4_PREC}",
      "max_context": ${Q4_CTX},
      "max_total_tokens": ${Q4_MAX_TOTAL_TOKENS},
      "memory_fraction": ${Q4_MEM},
      "cpu_offload": false,
      "cpu_offload_gb": 0,
      "recommended_cpu_offload_gb": 0,
      "ple_offload_embedding": ${Q4_PLE_OFFLOAD},
      "ple_offload_backend": "${Q4_PLE_BACKEND}",
      "max_running_requests": ${Q4_MAX_RUNNING_REQUESTS},
      "chunked_prefill_size": ${Q4_CHUNKED_PREFILL_SIZE},
      "disable_radix_cache": ${Q4_DISABLE_RADIX_CACHE},
      "disable_prefill_cuda_graph": ${Q4_DISABLE_PREFILL_CG},
      "cuda_graph_max_bs_decode": ${Q4_CG_MAX_BS},
      "speculative_enabled": ${Q4_SPECULATIVE},
      "offload": "${Q4_MODE}",
      "supported": ${Q4_SUPPORTED},
      "unsupported_reason": "${Q4_UNSUPPORTED_REASON}"
    }
  }
}
EOF
elif [ "$FORMAT" = "env" ]; then
    cat << EOF
PROBED_PROFILE=${PROFILE}
PROBED_MODEL=${MODEL}
PROBED_MODEL_PATH=${MODEL_PATH}
PROBED_SERVICE=${SERVICE}
PROBED_CONTEXT_LENGTH=${MAX_CTX}
PROBED_MEM_FRACTION=${MEM_FRACTION}
PROBED_KV_CACHE_DTYPE=${KV_DTYPE}
PROBED_OFFLOAD=${OFFLOAD}
PROBED_CPU_OFFLOAD=${CPU_OFFLOAD}
PROBED_CPU_OFFLOAD_GB=${CPU_OFFLOAD_GB}
PROBED_TP_SIZE=${TP_SIZE}
PROBED_CUDA_VISIBLE_DEVICES=${CVD}
PROBED_VRAM_GB=${VRAM_GB}
PROBED_GPU="${DISPLAY_GPU}"
PROBED_PLE_OFFLOAD_EMBEDDING=${PLE_OFFLOAD}
PROBED_PLE_OFFLOAD_BACKEND=${PLE_BACKEND}
PROBED_MAX_TOTAL_TOKENS=${MAX_TOTAL_TOKENS}
PROBED_MAX_RUNNING_REQUESTS=${MAX_RUNNING_REQUESTS}
PROBED_CHUNKED_PREFILL_SIZE=${CHUNKED_PREFILL_SIZE}
PROBED_DISABLE_RADIX_CACHE=${DISABLE_RADIX_CACHE}
PROBED_SPECULATIVE_ENABLED=${SPECULATIVE_ENABLED}
PROBED_MODEL_SUPPORTED=${MODEL_SUPPORTED}
PROBED_MODEL_UNSUPPORTED_REASON="${MODEL_UNSUPPORTED_REASON}"
EOF
elif [ "$FORMAT" = "flags" ]; then
    if [ "$MODEL" = "qwen4-35b-a3b" ]; then
        out="--model-path ${MODEL_PATH} --served-model-name ${MODEL} --trust-remote-code --tool-call-parser qwen4 --reasoning-parser qwen4 --qsa-indexer-dtype fp8_e4m3 --linear-attn-prefill-backend flashinfer --linear-attn-decode-backend flashinfer --mamba-ssm-dtype bfloat16 --mem-fraction-static ${MEM_FRACTION} --context-length ${MAX_CTX}"
        if [ "$PLE_OFFLOAD" = true ]; then
            out="${out} --ple-offload-embedding"
        else
            out="${out} --no-ple-offload-embedding"
        fi
        [ "$DISABLE_RADIX_CACHE" = true ] && out="${out} --disable-radix-cache"
        [ -n "$MAX_TOTAL_TOKENS" ] && [ "$MAX_TOTAL_TOKENS" -gt 0 ] 2>/dev/null && out="${out} --max-total-tokens ${MAX_TOTAL_TOKENS}"
        [ "$DISABLE_PREFILL_CG" = true ] && out="${out} --cuda-graph-backend-prefill disabled"
        out="${out} --cuda-graph-max-bs-decode ${CG_MAX_BS}"
        [ "$SPECULATIVE_ENABLED" = true ] && out="${out} --speculative-algorithm NEXTN --speculative-num-steps 3 --speculative-eagle-topk 1 --speculative-num-draft-tokens 4"
        out="${out} --chunked-prefill-size ${CHUNKED_PREFILL_SIZE} --max-running-requests ${MAX_RUNNING_REQUESTS}"
        [ "$TP_SIZE" -gt 1 ] && out="${out} --tensor-parallel-size ${TP_SIZE}"
        echo "$out"
    else
        out="--model-path ${MODEL_PATH} --served-model-name ${MODEL} --mem-fraction-static ${MEM_FRACTION} --context-length ${MAX_CTX}"
        [ "$CPU_OFFLOAD" = true ] && [ "$CPU_OFFLOAD_GB" -gt 0 ] && out="${out} --cpu-offload-gb ${CPU_OFFLOAD_GB}"
        [ "$TP_SIZE" -gt 1 ] && out="${out} --tensor-parallel-size ${TP_SIZE}"
        echo "$out"
    fi
fi
