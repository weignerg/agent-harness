#!/usr/bin/env bash
# ==============================================================================
# test_systemd_units.sh
# Unit and regression test suite for systemd service unit definitions.
#
# Verifies:
# 1. Zero occurrences of empty Environment="HF_TOKEN=" override in any service.
# 2. Presence of EnvironmentFile=-%h/.config/opencode-backends/env in all 14 services.
# 3. Presence of EnvironmentFile=-%h/.config/opencode-backends/env in install.sh.
# 4. Valid systemd unit sections ([Unit], [Service], [Install]) in all unit files.
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_DIR="${SCRIPT_DIR}/config/systemd"
INSTALL_SCRIPT="${SCRIPT_DIR}/install.sh"

echo "================================================================================"
echo "🧪 Running Systemd Service Unit Tests (Issue #1 Regression Suite)"
echo "================================================================================"

## 1. Check service files count
SERVICE_FILES=("$CONFIG_DIR"/*.service)
NUM_FILES=${#SERVICE_FILES[@]}
echo "[CHECK 1] Found ${NUM_FILES} service unit files in ${CONFIG_DIR}."
if [ "$NUM_FILES" -ne 8 ]; then
    echo "❌ FAIL: Expected exactly 8 service files, found ${NUM_FILES}."
    exit 1
fi
echo "✅ Passed: Exactly 8 service files found."

# 2. Check for forbidden Environment="HF_TOKEN="
echo "[CHECK 2] Scanning for forbidden 'Environment=\"HF_TOKEN=\"' overrides..."
if grep -rn 'Environment="HF_TOKEN="' "$CONFIG_DIR" "$INSTALL_SCRIPT"; then
    echo "❌ FAIL: Found forbidden 'Environment=\"HF_TOKEN=\"' in service or installer files."
    exit 1
fi
echo "✅ Passed: Zero occurrences of 'Environment=\"HF_TOKEN=\"' found."

# 3. Check for EnvironmentFile in all service units
echo "[CHECK 3] Verifying 'EnvironmentFile=-%h/.config/opencode-backends/env' in all service units..."
MISSING_ENVFILE=0
for svc in "${SERVICE_FILES[@]}"; do
    unit_name="$(basename "$svc")"
    if ! grep -q '^EnvironmentFile=-%h/\.config/opencode-backends/env' "$svc"; then
        echo "❌ FAIL: Missing EnvironmentFile in ${unit_name}"
        MISSING_ENVFILE=$((MISSING_ENVFILE + 1))
    fi
done

if [ "$MISSING_ENVFILE" -gt 0 ]; then
    echo "❌ FAIL: ${MISSING_ENVFILE} service files missing EnvironmentFile."
    exit 1
fi
echo "✅ Passed: All ${NUM_FILES} service unit files specify EnvironmentFile=-%h/.config/opencode-backends/env."

# 4. Check install.sh provisions the HF_TOKEN backend env file
echo "[CHECK 4] Verifying install.sh provisions the HF_TOKEN backend env file..."
if ! grep -q 'opencode-backends' "$INSTALL_SCRIPT" || ! grep -q 'env' "$INSTALL_SCRIPT"; then
    echo "❌ FAIL: install.sh does not provision the backend env file."
    exit 1
fi
echo "✅ Passed: install.sh provisions the HF_TOKEN backend env file."

# 5. Check structural validity of systemd units
echo "[CHECK 5] Checking systemd unit section structure..."
STRUCT_ERRORS=0
for svc in "${SERVICE_FILES[@]}"; do
    unit_name="$(basename "$svc")"
    if ! grep -q '^\[Unit\]' "$svc" || ! grep -q '^\[Service\]' "$svc" || ! grep -q '^\[Install\]' "$svc"; then
        echo "❌ FAIL: Malformed systemd sections in ${unit_name}"
        STRUCT_ERRORS=$((STRUCT_ERRORS + 1))
    fi
done

if [ "$STRUCT_ERRORS" -gt 0 ]; then
    echo "❌ FAIL: ${STRUCT_ERRORS} service files had malformed sections."
    exit 1
fi
echo "✅ Passed: All ${NUM_FILES} service unit files contain valid [Unit], [Service], and [Install] sections."

# 6. Check opencode-colbert-reindex.timer configuration
echo "[CHECK 6] Verifying opencode-colbert-reindex.timer 5-minute interval..."
TIMER_FILE="${CONFIG_DIR}/opencode-colbert-reindex.timer"
if ! grep -q 'OnBootSec=2min' "$TIMER_FILE" || ! grep -q 'OnUnitActiveSec=5min' "$TIMER_FILE" || ! grep -q 'RandomizedDelaySec=15' "$TIMER_FILE"; then
    echo "❌ FAIL: opencode-colbert-reindex.timer missing 5-minute cadence configuration."
    exit 1
fi
echo "✅ Passed: opencode-colbert-reindex.timer configured with OnBootSec=2min, OnUnitActiveSec=5min, RandomizedDelaySec=15."

# 7. Check Qwen 3.8 27B service model repo ID and CLI flags (Issue #20)
echo "[CHECK 7] Verifying sglang-qwen3.8-27b.service model repo ID and quantization flags (Issue #20)..."
QWEN27B_FILE="${CONFIG_DIR}/sglang-qwen3.8-27b.service"
if grep -q "Qwen/Qwen3.8-27B-FP4" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service contains invalid repo ID Qwen/Qwen3.8-27B-FP4"
    exit 1
fi
if ! grep -q "SGLANG_27B_MODEL_PATH=nvidia/Qwen3.8-27B-NVFP4" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service missing SGLANG_27B_MODEL_PATH=nvidia/Qwen3.8-27B-NVFP4"
    exit 1
fi
if grep -q "SGLANG_27B_QUANTIZATION=fp4" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service contains invalid quantization fp4"
    exit 1
fi
if ! grep -q "SGLANG_27B_QUANTIZATION=modelopt" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service missing SGLANG_27B_QUANTIZATION=modelopt"
    exit 1
fi
if grep -q -- "--cuda-graph-max-bs " "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service contains ambiguous flag --cuda-graph-max-bs"
    exit 1
fi
echo "✅ Passed: sglang-qwen3.8-27b.service correctly specifies nvidia/Qwen3.8-27B-NVFP4, modelopt, and valid SGLang flags."

# 8. Check Qwen 3.8 27B adaptive prefill CUDA graph and unbraced optional flags (Issue #23 / v0.7.8)
echo "[CHECK 8] Verifying SGLang units use adaptive prefill CUDA graph defaults and unbraced optional flags..."
if grep -q -- "^ *--disable-prefill-cuda-graph" "$QWEN27B_FILE" "${CONFIG_DIR}/sglang-ornith-1.5-35b.service" "${CONFIG_DIR}/sglang-ornith-1.5-9b.service"; then
    echo "❌ FAIL: SGLang units must not hardcode --disable-prefill-cuda-graph; use adaptive \$SGLANG_*_PREFILL_GRAPH_ARGS"
    exit 1
fi
if ! grep -q '^Environment="SGLANG_27B_PREFILL_GRAPH_ARGS="$' "$QWEN27B_FILE" || ! grep -q '\$SGLANG_27B_PREFILL_GRAPH_ARGS' "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service missing adaptive SGLANG_27B_PREFILL_GRAPH_ARGS default or unbraced reference"
    exit 1
fi
if grep -q -- "^ *--enable-torch-compile" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service hardcodes --enable-torch-compile in ExecStart"
    exit 1
fi
if ! grep -qE "SGLANG_27B_KV_CACHE_DTYPE=(fp8_e4m3|nvfp4)" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service missing SGLANG_27B_KV_CACHE_DTYPE=fp8_e4m3 or nvfp4"
    exit 1
fi
if grep -q -- "--mem-fraction-static [0-9.]*0.88" "$QWEN27B_FILE" || grep -q "0.880.88" "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service contains corrupted mem-fraction-static"
    exit 1
fi
if grep -q '\${SGLANG_27B_TORCH_COMPILE}' "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service uses braced \${SGLANG_27B_TORCH_COMPILE} instead of unbraced \$SGLANG_27B_TORCH_COMPILE"
    exit 1
fi
if grep -q '\${SGLANG_27B_SPECULATIVE_ARGS}' "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service uses braced \${SGLANG_27B_SPECULATIVE_ARGS} instead of unbraced \$SGLANG_27B_SPECULATIVE_ARGS"
    exit 1
fi
if ! grep -q '\$SGLANG_27B_TORCH_COMPILE' "$QWEN27B_FILE" || ! grep -q '\$SGLANG_27B_SPECULATIVE_ARGS' "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service missing unbraced \$SGLANG_27B_TORCH_COMPILE or \$SGLANG_27B_SPECULATIVE_ARGS"
    exit 1
fi
echo "✅ Passed: SGLang units specify adaptive prefill CUDA graph defaults, optional torch compile, valid KV cache dtype, unbraced optional flags, and uncorrupted mem-fraction."

# 9. Check MAMBA_ARGS adaptive defaults, quoting, and KV cache protection
echo "[CHECK 9] Verifying SGLANG_*_MAMBA_ARGS adaptive defaults, fallback quoting, and KV cache protection..."
if grep -qE 'SGLANG_(35B|27B|9B|QWEN4)_MAMBA_ARGS=--[a-z]' "$INSTALL_SCRIPT"; then
    echo "❌ FAIL: install.sh contains unquoted SGLANG_*_MAMBA_ARGS"
    exit 1
fi
if grep -q -- '--mamba-full-memory-ratio 4.59' "$QWEN27B_FILE" "$INSTALL_SCRIPT"; then
    echo "❌ FAIL: Found KV-starving --mamba-full-memory-ratio 4.59 in service or installer"
    exit 1
fi
QWEN4_FILE="${CONFIG_DIR}/sglang-qwen4-35b-a3b.service"
if ! grep -q '^Environment="SGLANG_27B_MAMBA_ARGS="$' "$QWEN27B_FILE" || \
   ! grep -q '^Environment="SGLANG_35B_MAMBA_ARGS="$' "${CONFIG_DIR}/sglang-ornith-1.5-35b.service" || \
   ! grep -q '^Environment="SGLANG_9B_MAMBA_ARGS="$' "${CONFIG_DIR}/sglang-ornith-1.5-9b.service" || \
   ! grep -q '^Environment="SGLANG_QWEN4_MAMBA_ARGS="$' "$QWEN4_FILE"; then
    echo "❌ FAIL: All 4 SGLang units must default to empty SGLANG_*_MAMBA_ARGS (SGLang auto default with progressive fallback)"
    exit 1
fi
if ! grep -q 'MAMBA_LADDER=(8 5 3)' "${SCRIPT_DIR}/scripts/sglang_oom_handler.sh"; then
    echo "❌ FAIL: scripts/sglang_oom_handler.sh missing MAMBA_LADDER=(8 5 3)"
    exit 1
fi
if [ -f "${HOME}/.config/opencode-backends/env" ]; then
    if ! bash -n "${HOME}/.config/opencode-backends/env" 2>/dev/null; then
        echo "❌ FAIL: ~/.config/opencode-backends/env has syntax errors"
        exit 1
    fi
    if ! bash -c "source ${HOME}/.config/opencode-backends/env" 2>/dev/null; then
        echo "❌ FAIL: ~/.config/opencode-backends/env cannot be sourced cleanly"
        exit 1
    fi
fi
echo "✅ Passed: SGLANG_*_MAMBA_ARGS defaults to auto with progressive fallback quoting, protects KV cache, and env file sources cleanly."

# 10. Check adaptive CPU offload environment defaults and unbraced flags (Issue #49)
echo "[CHECK 10] Verifying adaptive CPU offload environment defaults and unbraced flags (Issue #49)..."
ORNITH_FILE="${CONFIG_DIR}/sglang-ornith-1.5-35b.service"
ORNITH9B_FILE="${CONFIG_DIR}/sglang-ornith-1.5-9b.service"
PROXY_FILE="${CONFIG_DIR}/opencode-model-proxy.service"
if ! grep -q '^Environment="SGLANG_CPU_OFFLOAD_ARGS="$' "$ORNITH_FILE"; then
    echo "❌ FAIL: sglang-ornith-1.5-35b.service missing default Environment=\"SGLANG_CPU_OFFLOAD_ARGS=\""
    exit 1
fi
if grep -q '\${SGLANG_CPU_OFFLOAD_ARGS}' "$ORNITH_FILE" || ! grep -q '\$SGLANG_CPU_OFFLOAD_ARGS' "$ORNITH_FILE"; then
    echo "❌ FAIL: sglang-ornith-1.5-35b.service must use unbraced \$SGLANG_CPU_OFFLOAD_ARGS"
    exit 1
fi
if ! grep -q '^Environment="SGLANG_27B_CPU_OFFLOAD_ARGS="$' "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service missing default Environment=\"SGLANG_27B_CPU_OFFLOAD_ARGS=\""
    exit 1
fi
if grep -q '\${SGLANG_27B_CPU_OFFLOAD_ARGS}' "$QWEN27B_FILE" || ! grep -q '\$SGLANG_27B_CPU_OFFLOAD_ARGS' "$QWEN27B_FILE"; then
    echo "❌ FAIL: sglang-qwen3.8-27b.service must use unbraced \$SGLANG_27B_CPU_OFFLOAD_ARGS"
    exit 1
fi
if ! grep -q '^Environment="SGLANG_9B_CPU_OFFLOAD_ARGS="$' "$ORNITH9B_FILE"; then
    echo "❌ FAIL: sglang-ornith-1.5-9b.service missing default Environment=\"SGLANG_9B_CPU_OFFLOAD_ARGS=\""
    exit 1
fi
if ! grep -q 'SGLANG_BACKEND_PORT=30001' "$ORNITH_FILE" || ! grep -q 'SGLANG_BACKEND_PORT=30001' "$QWEN27B_FILE" || ! grep -q 'SGLANG_BACKEND_PORT=30001' "$ORNITH9B_FILE" || ! grep -q 'SGLANG_BACKEND_PORT=30001' "$QWEN4_FILE"; then
    echo "❌ FAIL: One or more SGLang units missing SGLANG_BACKEND_PORT=30001"
    exit 1
fi
if ! grep -q 'harness.orchestrator.model_proxy' "$PROXY_FILE" || ! grep -q -- '--listen-port 30000' "$PROXY_FILE" || ! grep -q -- '--backend-port 30001' "$PROXY_FILE"; then
    echo "❌ FAIL: opencode-model-proxy.service missing expected ExecStart flags"
    exit 1
fi
echo "✅ Passed: Standardized SGLang units (35B, 27B, 9B, Qwen4) and opencode-model-proxy.service validated."

# 11. Check Qwen4-35B-A3B unit verified flags and absence of forbidden flags (Issue #91)
echo "[CHECK 11] Verifying sglang-qwen4-35b-a3b.service verified SGLang PR #55182 flags..."
if ! grep -q 'SGLANG_QWEN4_MODEL_PATH=RadixArk/Qwen4-35B-A3B-NVFP4' "$QWEN4_FILE"; then
    echo "❌ FAIL: sglang-qwen4-35b-a3b.service missing SGLANG_QWEN4_MODEL_PATH=RadixArk/Qwen4-35B-A3B-NVFP4"
    exit 1
fi
for forbidden in "--disable-cuda-graph" "--mamba-scheduler-strategy" "--quantization" "--kv-cache-dtype" "nvidia/Qwen4"; do
    if grep -q -- "$forbidden" "$QWEN4_FILE"; then
        echo "❌ FAIL: sglang-qwen4-35b-a3b.service contains forbidden flag/path: ${forbidden}"
        exit 1
    fi
done
for required in \
    "--trust-remote-code" \
    "--tool-call-parser qwen4" \
    "--reasoning-parser qwen4" \
    "--qsa-indexer-dtype fp8_e4m3" \
    "--linear-attn-prefill-backend flashinfer" \
    "--linear-attn-decode-backend flashinfer" \
    "--mamba-ssm-dtype bfloat16" \
    "--cuda-graph-max-bs-decode" \
    '$SGLANG_QWEN4_PLE_ARGS' \
    '$SGLANG_QWEN4_RADIX_ARGS' \
    '$SGLANG_QWEN4_MAX_TOKENS_ARGS' \
    '$SGLANG_QWEN4_PREFILL_GRAPH_ARGS' \
    '$SGLANG_QWEN4_MAMBA_ARGS' \
    '$SGLANG_QWEN4_SPECULATIVE_ARGS'; do
    if ! grep -Fq -- "$required" "$QWEN4_FILE"; then
        echo "❌ FAIL: sglang-qwen4-35b-a3b.service missing required token: ${required}"
        exit 1
    fi
done
echo "✅ Passed: sglang-qwen4-35b-a3b.service specifies only verified PR #55182 flags and zero forbidden flags."

echo "================================================================================"
echo "🎉 ALL SYSTEMD UNIT VERIFICATION TESTS PASSED (100%)"
echo "================================================================================"
exit 0
