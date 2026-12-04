#!/usr/bin/env bash
# Simulated startup-crash & OOM progressive fallback tests for scripts/sglang_oom_handler.sh
# (mock systemctl, sandboxed HOME).
set -uo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; P=0; F=0
pass(){ echo "  ✅ PASS: $1"; P=$((P+1)); }; fail(){ echo "  ❌ FAIL: $1"; F=$((F+1)); }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT; mkdir "$T/bin" "$T/home"
printf '#!/usr/bin/env bash\necho "$@" >> "%s/calls"\n' "$T" > "$T/bin/systemctl"; chmod +x "$T/bin/systemctl"
unset SGLANG_SERVICE SGLANG_PRIMARY_MODEL SGLANG_UNIT SGLANG_CONTEXT_LENGTH SGLANG_27B_CONTEXT_LENGTH SGLANG_9B_CONTEXT_LENGTH
export PATH="$T/bin:$PATH" HOME="$T/home"; H="$R/scripts/sglang_oom_handler.sh"; S="$HOME/.config/opencode-backends/context_length.state"

# 1. Baseline defaults: prefill graph enabled, Mamba auto, decode bs 8, context 262144
[ "$("$H" --status)" = 262144 ] && pass "baseline context 262144" || fail "baseline context"
"$H" --status-all | grep -q 'prefill_graph=enabled mamba_cache=auto decode_cg_bs=8' \
    && pass "baseline defaults: prefill=enabled, mamba=auto, decode_cg_bs=8" \
    || fail "baseline defaults"

# 2. Clean stop leaves state untouched
SERVICE_RESULT=success "$H" >/dev/null
[ ! -e "$S" ] && [ ! -e "$T/calls" ] && pass "non-OOM leaves state alone" || fail "false positive"

# 3. Prefill CUDA graph capture crash (double free) -> Stage 1 disables ONLY prefill CUDA graph
cat << 'EOF' > "$T/log"
[2026-11-20 22:00:00] Capture target prefill CUDA graph begin. backend=breakable, avail mem=0.85 GB
double free or corruption (!prev)
EOF
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code "$H" >/dev/null
if grep -qx 'SGLANG_35B_PREFILL_GRAPH_ARGS=--disable-prefill-cuda-graph' "$S" && \
   "$H" --status-all | grep -q 'context=262144 prefill_graph=--disable-prefill-cuda-graph mamba_cache=auto decode_cg_bs=8' && \
   grep -q -- '--user --no-block restart sglang-ornith-1.5-35b.service' "$T/calls"; then
    pass "prefill graph double-free -> Stage 1 disables prefill graph only (keeps Mamba=auto & 256k)"
else
    fail "Stage 1 prefill fallback"
fi

# 4. Subsequent OOMs -> Stage 2 steps Mamba cache auto -> 8 -> 5 -> 3 (with decode bs 4) before touching context
OOM_FORCE=1 "$H" >/dev/null
"$H" --status-all | grep -q 'context=262144 .*mamba_cache=8 decode_cg_bs=8' \
    && pass "Stage 2a OOM -> Mamba cache auto -> 8 (context stays 262144)" \
    || fail "Stage 2a Mamba 8"

OOM_FORCE=1 "$H" >/dev/null
"$H" --status-all | grep -q 'context=262144 .*mamba_cache=5 decode_cg_bs=8' \
    && pass "Stage 2b OOM -> Mamba cache 8 -> 5 (context stays 262144)" \
    || fail "Stage 2b Mamba 5"

OOM_FORCE=1 "$H" >/dev/null
"$H" --status-all | grep -q 'context=262144 .*mamba_cache=3 decode_cg_bs=4' \
    && pass "Stage 2c OOM -> Mamba cache 5 -> 3 + decode_cg_bs=4 (context stays 262144)" \
    || fail "Stage 2c Mamba 3"

# State file must remain cleanly bash-sourceable with quoted MAMBA_ARGS
if bash -n "$S" && bash -c "source '$S'" 2>/dev/null; then
    pass "context_length.state with quoted MAMBA_ARGS sources cleanly in bash"
else
    fail "context_length.state bash syntax"
fi

# 5. Once prefill & Mamba bounds are exhausted -> Stage 3 steps context 262144 -> 131072 -> 65536 -> 32768
OOM_FORCE=1 "$H" >/dev/null
grep -qx 'SGLANG_CONTEXT_LENGTH=131072' "$S" && pass "Stage 3a OOM -> context 262144 -> 131072" || fail "Stage 3a 131072"

SERVICE_RESULT=oom-kill "$H" >/dev/null
[ "$("$H" --status)" = 65536 ] && pass "Stage 3b cgroup oom-kill -> 65536" || fail "Stage 3b 65536"

echo "CUDA out of memory. Tried to allocate" > "$T/log"
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code "$H" >/dev/null
[ "$("$H" --status)" = 32768 ] && pass "Stage 3c log scan -> 32768" || fail "Stage 3c 32768"

# 6. Floor at 32k stops restart loop
rm -f "$T/calls"
OOM_FORCE=1 "$H" >/dev/null 2>&1; rc=$?
[ $rc -eq 1 ] && [ "$("$H" --status)" = 32768 ] && [ ! -e "$T/calls" ] \
    && pass "floor at 32k, no restart loop" \
    || fail "floor at 32k"

# 7. Non-OOM / auth / CLI failures ignored
echo "unrelated traceback" > "$T/log"
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code "$H" >/dev/null
[ "$("$H" --status)" = 32768 ] && [ ! -e "$T/calls" ] && pass "unrelated failure ignored" || fail "unrelated log"

echo "401 Client Error: Unauthorized for url (GatedRepoError)" > "$T/log"
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code "$H" >/dev/null
[ ! -e "$T/calls" ] && pass "401/GatedRepoError auth failure ignored" || fail "auth error ignored"

# 8. --reset clears prefill/mamba/decode_bs overrides and restores 256k
"$H" --reset >/dev/null
"$H" --status-all | grep -q 'context=262144 prefill_graph=enabled mamba_cache=auto decode_cg_bs=8' \
    && pass "--reset restores full defaults (256k, prefill=enabled, mamba=auto, bs=8)" \
    || fail "reset defaults"

# 9. OOM BEFORE prefill capture (during Mamba/KV allocation) steps Mamba first, keeping prefill graph ON
cat << 'EOF' > "$T/log"
[2026-11-20 22:01:00] Mamba Cache is allocated. max_mamba_cache_size: 45
torch.OutOfMemoryError: CUDA out of memory while allocating KV cache
EOF
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code SGLANG_SERVICE=sglang-ornith-1.5-9b.service "$H" >/dev/null
if SGLANG_SERVICE=sglang-ornith-1.5-9b.service "$H" --status-all | grep -q 'context=262144 prefill_graph=enabled mamba_cache=8 decode_cg_bs=8'; then
    pass "pre-capture Mamba/KV OOM steps Mamba cache first while keeping prefill CUDA graph enabled"
else
    fail "pre-capture Mamba OOM priority"
fi

# 10. SIGTERM intentional shutdown ignored
rm -f "$T/calls"
printf 'CUDA out of memory\nSIGTERM received. Draining requests and shutting down...\n' > "$T/log"
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code "$H" >/dev/null
[ "$("$H" --status)" = 262144 ] && [ ! -e "$T/calls" ] \
    && pass "SIGTERM intentional stop ignored (no restart, state unchanged)" \
    || fail "SIGTERM intentional stop"

# 11. Per-model state isolation (27B vs 35B vs 9B)
rm -f "$S" "$T/calls"
"$H" --reset >/dev/null
PREFILL_CRASH_FORCE=1 SGLANG_SERVICE=sglang-qwen3.8-27b.service "$H" >/dev/null
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen3.8-27b.service "$H" >/dev/null
if "$H" --status-all | grep -q 'context=262144 prefill_graph=enabled mamba_cache=auto' && \
   SGLANG_SERVICE=sglang-qwen3.8-27b.service "$H" --status-all | grep -q 'prefill_graph=--disable-prefill-cuda-graph mamba_cache=8'; then
    pass "27B fallback state is isolated from 35B state"
else
    fail "per-model state isolation"
fi

# 12. --fallback-step --no-restart mode (used by install.sh)
rm -f "$T/calls"
SGLANG_SERVICE=sglang-ornith-1.5-9b.service "$H" --fallback-step prefill --no-restart >/dev/null
if SGLANG_SERVICE=sglang-ornith-1.5-9b.service "$H" --status-all | grep -q 'prefill_graph=--disable-prefill-cuda-graph' && \
   [ ! -e "$T/calls" ]; then
    pass "--fallback-step prefill --no-restart persists state without calling systemctl"
else
    fail "--fallback-step --no-restart"
fi

# 13. All 4 systemd units wired to context_length.state, handler, and unbraced fallback vars
for U in \
    "$R/config/systemd/sglang-ornith-1.5-35b.service" \
    "$R/config/systemd/sglang-ornith-1.5-9b.service" \
    "$R/config/systemd/sglang-qwen3.8-27b.service" \
    "$R/config/systemd/sglang-qwen4-35b-a3b.service"; do
    b="$(basename "$U")"
    if grep -q 'ExecStopPost=.*sglang_oom_handler.sh' "$U" && \
       grep -q 'context_length.state' "$U" && \
       grep -qE '\$SGLANG_(35B|27B|9B|QWEN4)_PREFILL_GRAPH_ARGS' "$U" && \
       grep -qE '\$SGLANG_(35B|27B|9B|QWEN4)_MAMBA_ARGS' "$U"; then
        pass "${b} wired to handler, state file, and unbraced fallback vars"
    else
        fail "${b} wiring"
    fi
done

# 14. Qwen4 precedence regression test (*qwen4* must match BEFORE *qwen*)
rm -f "$S" "$T/calls"
if SGLANG_PRIMARY_MODEL=local-sglang/qwen4-35b-a3b "$H" --status-all | grep -q '^service=sglang-qwen4-35b-a3b.service ' && \
   SGLANG_PRIMARY_MODEL=local-sglang/qwen4-35b-a3b "$H" --status-all | grep -q 'speculative=enabled'; then
    pass "Qwen4 precedence: SGLANG_PRIMARY_MODEL=local-sglang/qwen4-35b-a3b -> sglang-qwen4-35b-a3b.service (QWEN4 tag)"
else
    fail "Qwen4 precedence over *qwen*"
fi

# 15. Full 4-stage Qwen4 progressive OOM ladder
rm -f "$S" "$T/calls"
# Stage 1: disable MTP (writes explicit empty override SGLANG_QWEN4_SPECULATIVE_ARGS="")
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
if grep -qx 'SGLANG_QWEN4_SPECULATIVE_ARGS=""' "$S" && \
   SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" --status-all | grep -q 'speculative=disabled prefill_graph=enabled mamba_cache=auto decode_cg_bs=8' && \
   grep -q -- '--user --no-block restart sglang-qwen4-35b-a3b.service' "$T/calls"; then
    pass "Qwen4 Stage 1: disables MTP via SGLANG_QWEN4_SPECULATIVE_ARGS=\"\" (keeps prefill, mamba=auto, 256k)"
else
    fail "Qwen4 Stage 1 MTP disable"
fi

# Stage 2: disable prefill CUDA graph using --cuda-graph-backend-prefill disabled
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
if grep -q 'SGLANG_QWEN4_PREFILL_GRAPH_ARGS="--cuda-graph-backend-prefill disabled"' "$S" && \
   SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" --status-all | grep -q 'speculative=disabled prefill_graph=--cuda-graph-backend-prefill disabled mamba_cache=auto'; then
    pass "Qwen4 Stage 2: disables prefill CUDA graph via --cuda-graph-backend-prefill disabled"
else
    fail "Qwen4 Stage 2 prefill CUDA graph disable"
fi

# Stage 3: Mamba cache 8 -> 5 -> 3 with --mamba-ssm-dtype bfloat16 and decode_cg_bs=4 at 3
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
if grep -q 'SGLANG_QWEN4_MAMBA_ARGS="--max-mamba-cache-size 8 --mamba-radix-cache-strategy extra_buffer --mamba-ssm-dtype bfloat16"' "$S"; then
    pass "Qwen4 Stage 3a: Mamba cache -> 8 (bfloat16)"
else
    fail "Qwen4 Stage 3a Mamba 8 bfloat16"
fi
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
if grep -q 'SGLANG_QWEN4_MAMBA_ARGS="--max-mamba-cache-size 3 --mamba-radix-cache-strategy extra_buffer --mamba-ssm-dtype bfloat16"' "$S" && \
   grep -qx 'SGLANG_QWEN4_CUDA_GRAPH_MAX_BS=4' "$S"; then
    pass "Qwen4 Stage 3c: Mamba cache -> 3 (bfloat16) + SGLANG_QWEN4_CUDA_GRAPH_MAX_BS=4"
else
    fail "Qwen4 Stage 3c Mamba 3 + bs=4"
fi

# State file with Qwen4 overrides must remain cleanly bash-sourceable
if bash -n "$S" && bash -c "source '$S'" 2>/dev/null; then
    pass "Qwen4 context_length.state sources cleanly in bash"
else
    fail "Qwen4 context_length.state bash syntax"
fi

# Stage 4: Context length + max-total-tokens step-down down to 8192 floor
for expected_ctx in 131072 65536 32768 16384 8192; do
    OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
    actual_ctx="$(SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" --status)"
    if [ "$actual_ctx" != "$expected_ctx" ]; then
        fail "Qwen4 Stage 4 expected context ${expected_ctx}, got ${actual_ctx}"
    fi
done
if grep -qx 'SGLANG_QWEN4_CONTEXT_LENGTH=8192' "$S" && grep -q 'SGLANG_QWEN4_MAX_TOKENS_ARGS="--max-total-tokens 8192"' "$S"; then
    pass "Qwen4 Stage 4: stepped context & --max-total-tokens down to 8192"
else
    fail "Qwen4 Stage 4 context/max-tokens step-down"
fi

# Floor at 8192 returns exit code 1 with no restart loop
rm -f "$T/calls"
OOM_FORCE=1 SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null 2>&1; rc=$?
if [ "$rc" -eq 1 ] && [ ! -e "$T/calls" ]; then
    pass "Qwen4 floor at 8192 halts cleanly without restart loop"
else
    fail "Qwen4 floor at 8192 (rc=$rc)"
fi

# 16. Non-OOM startup errors (missing tiktoken / unrecognized PR #55182 args) ignored
rm -f "$S" "$T/calls"
echo "ModuleNotFoundError: No module named 'tiktoken'" > "$T/log"
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
if [ ! -e "$S" ] && [ ! -e "$T/calls" ]; then
    pass "Qwen4 non-OOM filter ignores ModuleNotFoundError: tiktoken"
else
    fail "Qwen4 non-OOM filter tiktoken"
fi

echo "error: unrecognized arguments: --ple-offload-embedding" > "$T/log"
OPENCODE_OOM_LOG="$T/log" SERVICE_RESULT=exit-code SGLANG_SERVICE=sglang-qwen4-35b-a3b.service "$H" >/dev/null
if [ ! -e "$S" ] && [ ! -e "$T/calls" ]; then
    pass "Qwen4 non-OOM filter ignores unrecognized arguments: --ple-offload-embedding"
else
    fail "Qwen4 non-OOM filter unrecognized arguments"
fi

# 17. RTX 5090 32 GB env-baseline regression: prefill already disabled & context=16384 in env
rm -f "$S" "$T/calls"
mkdir -p "$HOME/.config/opencode-backends"
cat > "$HOME/.config/opencode-backends/env" <<'EOF'
SGLANG_PRIMARY_MODEL="RadixArk/Qwen4-35B-A3B-NVFP4"
SGLANG_QWEN4_CONTEXT_LENGTH=16384
SGLANG_QWEN4_PREFILL_GRAPH_ARGS="--cuda-graph-backend-prefill disabled"
SGLANG_QWEN4_MAX_TOKENS_ARGS="--max-total-tokens 16384"
SGLANG_QWEN4_CUDA_GRAPH_MAX_BS=4
EOF

# Case-insensitive HF repo ID routing from env
if "$H" --status-all | grep -q '^service=sglang-qwen4-35b-a3b.service ' && \
   "$H" --status | grep -qx '16384'; then
    pass "Qwen4 mixed-case HF repo ID in env routes to sglang-qwen4-35b-a3b.service and reads 16384 baseline"
else
    fail "Qwen4 mixed-case HF repo ID / env baseline"
fi

# Step 1: disable MTP; Step 2: skips prefill (already disabled in env!) -> Mamba 8; Steps 3-4: Mamba 5, 3; Step 5: 16384 -> 8192
OOM_FORCE=1 "$H" >/dev/null # MTP disabled
OOM_FORCE=1 "$H" >/dev/null # Mamba 8 (skipped redundant prefill step!)
if grep -q 'SGLANG_QWEN4_MAMBA_ARGS="--max-mamba-cache-size 8 ' "$S" && \
   ! grep -q '^SGLANG_QWEN4_PREFILL_GRAPH_ARGS=' "$S"; then
    pass "Qwen4 RTX 5090 skips redundant prefill disable when already disabled in env"
else
    fail "Qwen4 RTX 5090 prefill skip"
fi
OOM_FORCE=1 "$H" >/dev/null # Mamba 5
OOM_FORCE=1 "$H" >/dev/null # Mamba 3
OOM_FORCE=1 "$H" >/dev/null # 16384 -> 8192 (NOT 131072!)
if [ "$("$H" --status)" = "8192" ] && grep -qx 'SGLANG_QWEN4_CONTEXT_LENGTH=8192' "$S"; then
    pass "Qwen4 RTX 5090 steps context 16384 -> 8192 without jumping up to 131072"
else
    fail "Qwen4 RTX 5090 context step (got $("$H" --status))"
fi

# --reset removes QWEN4 state keys so probed 16384 baseline from env is restored
"$H" --reset >/dev/null
if [ "$("$H" --status)" = "16384" ] && ! grep -q '^SGLANG_QWEN4_CONTEXT_LENGTH=' "$S" 2>/dev/null; then
    pass "Qwen4 --reset restores probed 16384 env baseline instead of overwriting with 262144"
else
    fail "Qwen4 --reset env baseline (got $("$H" --status))"
fi
rm -f "$HOME/.config/opencode-backends/env"

echo "RESULTS: $P passed, $F failed"; [ $F -eq 0 ]
