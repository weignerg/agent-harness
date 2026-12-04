#!/usr/bin/env bash
# Locks the production SGLang unit to the verified flags (Task 3.1 / 3.2).
set -uo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; P=0; F=0
pass(){ echo "  ✅ PASS: $1"; P=$((P+1)); }; fail(){ echo "  ❌ FAIL: $1"; F=$((F+1)); }
U="$R/config/systemd/sglang-ornith-1.5-35b.service"
need(){ grep -qE -- "$1" "$U" && pass "$2" || fail "$2"; }
need '--model-path ornith-ai/Ornith-1.5-35B-A3B-NVFP4' "NVFP4 model path"
need '--served-model-name ornith-1.5-35b' "served model name"
need '--mem-fraction-static 0.88' "mem fraction 0.88"
need '--chunked-prefill-size 2048' "chunked prefill 2048"
need '--max-running-requests 1' "max running requests 1"
need '--tool-call-parser qwen3_coder' "tool-call parser"
need '--reasoning-parser qwen3' "reasoning parser"
need 'SGLANG_BACKEND_PORT=30001' "default backend port 30001"
need '--port \$\{SGLANG_BACKEND_PORT\}' "backend port flag"
need '--host 127.0.0.1' "loopback only"
need '--context-length (262144|\$\{?SGLANG_CONTEXT_LENGTH)' "256k context (default 262144)"
need 'Environment="SGLANG_CONTEXT_LENGTH=262144"' "explicit SGLANG_CONTEXT_LENGTH default"
need 'PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True' "expandable_segments allocator"
need 'CUDA_HOME=/opt/cuda' "CUDA_HOME"
for _su in "$R/config/systemd/sglang-ornith-1.5-35b.service" "$R/config/systemd/sglang-ornith-1.5-9b.service" "$R/config/systemd/sglang-qwen3.8-27b.service" "$R/config/systemd/sglang-qwen4-35b-a3b.service"; do
    if grep -q 'opencode-sglang-stack/venv/bin' "$_su" && grep -q 'opencode-sglang-stack/cuda-home/bin' "$_su"; then
        pass "$(basename "$_su") PATH includes venv/bin and cuda-home/bin"
    else
        fail "$(basename "$_su") PATH missing venv/bin or cuda-home/bin"
    fi
    if grep -q 'NVCC_PREPEND_FLAGS=-DCCCL_DISABLE_CTK_COMPATIBILITY_CHECK' "$_su" && grep -q 'FLASHINFER_EXTRA_CUDAFLAGS=-DCCCL_DISABLE_CTK_COMPATIBILITY_CHECK' "$_su"; then
        pass "$(basename "$_su") sets CCCL CTK compatibility flags"
    else
        fail "$(basename "$_su") missing CCCL CTK compatibility flags"
    fi
    if grep -qE '\$SGLANG_(35B|27B|9B|QWEN4)_PREFILL_GRAPH_ARGS' "$_su" && \
       grep -q -- '--cuda-graph-max-bs-decode' "$_su" && \
       grep -qE '\$SGLANG_(35B|27B|9B|QWEN4)_MAMBA_ARGS' "$_su" && \
       ! grep -q -- '^ *--disable-prefill-cuda-graph' "$_su"; then
        pass "$(basename "$_su") uses adaptive prefill CUDA graph and Mamba cache defaults"
    else
        fail "$(basename "$_su") missing adaptive prefill CUDA graph or Mamba cache vars"
    fi
done
Q4="$R/config/systemd/sglang-qwen4-35b-a3b.service"
if grep -q 'SGLANG_QWEN4_MODEL_PATH=RadixArk/Qwen4-35B-A3B-NVFP4' "$Q4" && \
   grep -q -- '--trust-remote-code' "$Q4" && \
   grep -q -- '--tool-call-parser qwen4' "$Q4" && \
   grep -q -- '--reasoning-parser qwen4' "$Q4" && \
   grep -q -- '--mamba-ssm-dtype bfloat16' "$Q4" && \
   grep -q -- '--qsa-indexer-dtype fp8_e4m3' "$Q4" && \
   ! grep -qE -- '(--disable-cuda-graph|--mamba-scheduler-strategy|--quantization|--kv-cache-dtype|nvidia/Qwen4)' "$Q4"; then
    pass "sglang-qwen4-35b-a3b.service uses verified Qwen4 flags and zero forbidden flags"
else
    fail "sglang-qwen4-35b-a3b.service verified/forbidden flag check"
fi
if grep -qE -- '--context-length [0-9]+\$' "$U"; then fail "corrupted context-length string in template"; else pass "unbroken context-length parameter"; fi
DEPLOYED="$HOME/.config/systemd/user/sglang-ornith-1.5-35b.service"
if [ -f "$DEPLOYED" ]; then
    if grep -qE -- '--context-length [0-9]+\$' "$DEPLOYED"; then fail "corrupted context-length string in deployed unit"; else pass "deployed unit context-length valid"; fi
fi
if grep -qiE 'speculative|eagle|dflash|d-flash|draft|cpu-offload' "$U"; then fail "no speculative/offload flags"; else pass "no speculative/offload flags"; fi
Q27B="$R/config/systemd/sglang-qwen3.8-27b.service"
if grep -q '^Environment="SGLANG_27B_MAMBA_ARGS="$' "$Q27B" && ! grep -q -- '--mamba-full-memory-ratio 4.59' "$Q27B"; then pass "qwen27b Mamba cache uses adaptive default without KV starvation"; else fail "qwen27b Mamba cache configuration"; fi
grep -q 'local-sglang' "$R/config/opencode/opencode.json" && ! grep -q 'ornith-local' "$R/config/opencode/opencode.json" && grep -q '"baseURL": "http://127.0.0.1:30000/v1"' "$R/config/opencode/opencode.json" && grep -q '"apiKey": "EMPTY"' "$R/config/opencode/opencode.json" && pass "opencode.json provider direct to :30000" || fail "opencode provider"
[ -s "$R/docs/inference_architecture.md" ] && grep -q 'eagle-3' "$R/docs/inference_architecture.md" && grep -q 'continuous batching' "$R/docs/inference_architecture.md" && pass "docs/inference_architecture.md present" || fail "architecture doc"
if curl -sf --max-time 2 http://127.0.0.1:30001/v1/models -o /tmp/_models.json 2>/dev/null; then
    grep -qE '"max_model_len": *(1048576|262144|131072|65536|32768|16384)' /tmp/_models.json && pass "live backend /v1/models reports valid context" || fail "live max_model_len"
elif curl -sf --max-time 2 http://127.0.0.1:30000/v1/models -o /tmp/_models.json 2>/dev/null; then
    if grep -q '"max_model_len":' /tmp/_models.json; then
        grep -qE '"max_model_len": *(1048576|262144|131072|65536|32768|16384)' /tmp/_models.json && pass "live /v1/models reports valid context" || fail "live max_model_len"
    elif grep -q '"owned_by": *"local-sglang"' /tmp/_models.json; then
        pass "live model-proxy /v1/models active on :30000 (backend idle)"
    else
        fail "live max_model_len"
    fi
else echo "  ℹ️  SGLang not running; live /v1/models check skipped"; fi
echo "RESULTS: $P passed, $F failed"; [ $F -eq 0 ]
