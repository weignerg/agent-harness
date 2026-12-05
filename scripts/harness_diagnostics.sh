#!/usr/bin/env bash
# ==============================================================================
# scripts/harness_diagnostics.sh - service health, free VRAM, port, active requests.
# Exit 0 = healthy (service active and port reachable), 1 otherwise.
# Env: SGLANG_HOST (127.0.0.1), SGLANG_PORT (30000), SERVICE name override.
# ==============================================================================
set -uo pipefail
HOST="${SGLANG_HOST:-127.0.0.1}"; PORT="${SGLANG_PORT:-30000}"
if [ -z "${SERVICE:-}" ]; then
    SERVICE="sglang-ornith-1.5-35b.service"
    if [ -r "${HOME}/.config/opencode-backends/env" ]; then
        _env_svc="$(grep -s '^SGLANG_SERVICE=' "${HOME}/.config/opencode-backends/env" | head -n1 | cut -d'=' -f2- | tr -d '"\047')"
        if [ -n "$_env_svc" ]; then
            SERVICE="$_env_svc"
        else
            _env_primary="$(grep -s '^SGLANG_PRIMARY_MODEL=' "${HOME}/.config/opencode-backends/env" | head -n1 | cut -d'=' -f2- | tr -d '"\047')"
            _env_primary_lc="${_env_primary,,}"
            if [[ "$_env_primary_lc" == *"qwen4"* ]]; then
                SERVICE="sglang-qwen4-35b-a3b.service"
            elif [[ "$_env_primary_lc" == *"27b"* || "$_env_primary_lc" == *"qwen"* ]]; then
                SERVICE="sglang-qwen3.8-27b.service"
            elif [[ "$_env_primary_lc" == *"9b"* ]]; then
                SERVICE="sglang-ornith-1.5-9b.service"
            fi
        fi
    fi
fi
BAD=0
echo "== OpenCode harness diagnostics ($(date '+%F %T')) =="
if command -v systemctl >/dev/null 2>&1; then
    st="$(systemctl --user is-active "$SERVICE" 2>/dev/null || true)"; st="${st:-unknown}"
    echo "service  $SERVICE: $st"; [ "$st" = active ] || BAD=1
else echo "service  systemctl unavailable"; BAD=1; fi
gpu_found=0
if command -v nvidia-smi >/dev/null 2>&1 && out="$(nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader,nounits 2>/dev/null)"; then
    if [ -n "$out" ]; then
        while IFS=, read -r n u t; do
            u="$(echo "$u" | xargs)"; t="$(echo "$t" | xargs)"
            echo "gpu      $(echo "$n" | xargs): ${u} MiB used / ${t} MiB total, $((t - u)) MiB free"
            gpu_found=1
        done <<<"$out"
    fi
fi
if [ "$gpu_found" -eq 0 ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -x "${SCRIPT_DIR}/gpu_probe.sh" ] && probe_out="$("${SCRIPT_DIR}/gpu_probe.sh" --format json 2>/dev/null)"; then
        g_name="$(echo "$probe_out" | grep -o '"gpu": *"[^"]*"' | head -1 | cut -d'"' -f4)"
        g_mem="$(echo "$probe_out" | grep -o '"total_vram_mb": *[0-9]*' | head -1 | grep -o '[0-9]*' || true)"
        g_tier="$(echo "$probe_out" | grep -o '"detection_tier": *"[^"]*"' | head -1 | cut -d'"' -f4 || echo "procfs")"
        if [ -n "$g_name" ]; then
            echo "gpu      ${g_name}: active (${g_mem:-32768} MiB total, probed via ${g_tier})"
            gpu_found=1
        fi
    elif ls /proc/driver/nvidia/gpus/*/information >/dev/null 2>&1; then
        for info in /proc/driver/nvidia/gpus/*/information; do
            m="$(grep -E '^Model:' "$info" | cut -d':' -f2 | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
            echo "gpu      ${m:-NVIDIA GPU}: driver active (procfs detected, nvidia-smi NVML mismatch)"
            gpu_found=1
        done
    fi
fi
if [ "$gpu_found" -eq 0 ]; then
    echo "gpu      nvidia-smi unavailable"
fi
if (exec 3<>"/dev/tcp/${HOST}/${PORT}") 2>/dev/null; then
    echo "port     ${HOST}:${PORT} reachable"
    if m="$(curl -sf --max-time 3 "http://${HOST}:${PORT}/metrics" 2>/dev/null)"; then
        run="$(grep -E '^sglang:num_running_reqs' <<<"$m" | awk '{print $NF}' | head -1)"
        que="$(grep -E '^sglang:num_queue_reqs' <<<"$m" | awk '{print $NF}' | head -1)"
        echo "requests running=${run:-n/a} queued=${que:-n/a}"
    else echo "requests metrics endpoint unavailable"; fi
else echo "port     ${HOST}:${PORT} NOT reachable"; BAD=1; fi
ctx="${HOME}/.config/opencode-backends/context_length.state"
if [ -r "$ctx" ]; then
    echo "context  $(cat "$ctx")"
else
    _base_ctx="262144"
    _svc_lc="${SERVICE,,}"
    _ctx_key="SGLANG_CONTEXT_LENGTH"
    if [[ "$_svc_lc" == *"qwen4"* ]]; then _ctx_key="SGLANG_QWEN4_CONTEXT_LENGTH"
    elif [[ "$_svc_lc" == *"27b"* || "$_svc_lc" == *"qwen"* ]]; then _ctx_key="SGLANG_27B_CONTEXT_LENGTH"
    elif [[ "$_svc_lc" == *"9b"* ]]; then _ctx_key="SGLANG_9B_CONTEXT_LENGTH"
    fi
    if [ -r "${HOME}/.config/opencode-backends/env" ]; then
        _env_ctx="$(grep -s "^${_ctx_key}=" "${HOME}/.config/opencode-backends/env" | tail -n1 | cut -d'=' -f2- | tr -d '"\047')"
        [[ "$_env_ctx" =~ ^[0-9]+$ ]] && [ "$_env_ctx" -gt 0 ] && _base_ctx="$_env_ctx"
    fi
    echo "context  baseline (${_base_ctx})"
fi
exit $BAD
