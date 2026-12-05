---
description: Process safety invariants, non-termination of orchestrators, credential boundaries
trigger: always_on
---

# Rule: Process, Credential & Execution Safety

- **Orchestrator Non-Termination Invariant**: Never kill, stop, or terminate `supreme-orchestrator` or `team-orchestrator` — neither via OS commands (`kill`, `pkill`, `killall`, `systemctl stop`) nor via subagent/task management tools (`manage_subagents` with `Action: "kill"` or `manage_task` with `Action: "kill"`).
- **Directory Discipline Invariant**: Never create, resolve, or write to an ad-hoc `.orchestration` directory inside a git worktree or arbitrary working subdirectory. All task handoffs, memory indices, logs, and worktrees must strictly bind to the authoritative anchored `.orchestration` root (either `<main_repo>/.orchestration` for local harnesses or `~/.orchestration` for global harnesses).
- **Process Protection**: Never kill or restart parent orchestrator sessions, background terminals, or active inference services (`opencode-model-proxy.service`, `sglang-ornith-1.5-35b.service`, `sglang-qwen3.8-27b.service`, `sglang-ornith-1.5-9b.service`, `sglang-qwen4-35b-a3b.service`).
- **Credential Protection**: Never print, leak, or commit `HF_TOKEN`, API keys, or credentials. Read environment files only from `%h/.config/opencode-backends/env` or secure keyrings.
- **Portability**: Never hardcode host-specific mount paths (network mounts, absolute user home directories). Resolve paths via `$HOME` or XDG variables.
- **Read-Only Sandbox Guard**: When executing sensitive, air-gapped, or audit tasks, sessions must run with read-only sandbox enforcement (`block_external_writes.py` / read-only block settings). Mutating external operations (`git push`, `curl`, `wget`, `ssh`, mutating MCP API calls) are blocked fail-closed at the PreToolUse level.
- **Human Authorization for Outward Writes**: Any outward-facing modification (pushing commits to remote origin, closing/transitioning tracking tickets, creating public PR comments) requires explicit human go-ahead. Local authoring and testing within isolated worktrees do not require pre-approval.
