"""Integration and unit tests for Master Universal Installer and Atomic Manifest Engine (Issue #2)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness.installer.manifest import (
    InstallManifest,
    ManifestEngine,
    ManifestEntry,
    compute_sha256,
)
from harness.installer.settings import (
    merge_claude_settings_file,
    merge_json_settings,
)
from harness.paths import resolve_true_repo_root

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "install.sh"
UNINSTALL_SCRIPT = REPO_ROOT / "uninstall.sh"


class TestUniversalInstaller(unittest.TestCase):
    """Integration test suite for universal install.sh and manifest rollback engine."""

    def run_installer(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
        cmd_env = os.environ.copy()
        if env:
            cmd_env.update(env)
        cmd_env["PYTHONPATH"] = f"{REPO_ROOT}:{cmd_env.get('PYTHONPATH', '')}"
        return subprocess.run(
            [str(INSTALL_SCRIPT), *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            env=cmd_env,
            check=False,
        )

    def run_uninstaller(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
        cmd_env = os.environ.copy()
        if env:
            cmd_env.update(env)
        cmd_env["PYTHONPATH"] = f"{REPO_ROOT}:{cmd_env.get('PYTHONPATH', '')}"
        return subprocess.run(
            [str(UNINSTALL_SCRIPT), *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            env=cmd_env,
            check=False,
        )

    def test_target_agy_local_sandbox(self):
        """Test --target agy provisions .orchestration/ and .agents/ symlink with manifest."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            proc = self.run_installer("--target", "agy", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            orch_dir = sandbox / ".orchestration"
            self.assertTrue(orch_dir.is_dir(), ".orchestration directory was not created")
            self.assertTrue((orch_dir / "rules" / "agent-teams.md").is_file())
            self.assertTrue((orch_dir / "GEMINI.md").is_file())
            self.assertTrue((orch_dir / "AGENTS.md").is_file())
            self.assertTrue((orch_dir / "tools" / "worktree_manager.py").is_file())

            agents_link = sandbox / ".agents"
            self.assertTrue(agents_link.is_symlink(), ".agents must be a symlink")
            self.assertTrue((agents_link / "rules" / "agent-teams.md").is_file())

            # Manifest verification
            manifest_path = orch_dir / "install_manifest.json"
            self.assertTrue(manifest_path.is_file(), "install_manifest.json was not created")
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest_data["target"], "agy")
            self.assertEqual(manifest_data["mode"], "local")
            self.assertGreater(len(manifest_data["files"]), 0)

            # Check SHA256 integrity of recorded files
            for entry in manifest_data["files"]:
                p = Path(entry["path"])
                self.assertTrue(p.is_file(), f"Recorded file does not exist: {p}")
                self.assertEqual(compute_sha256(p), entry["sha256"])

            # Check .gitignore
            gitignore = sandbox / ".gitignore"
            self.assertTrue(gitignore.is_file())
            git_content = gitignore.read_text(encoding="utf-8")
            self.assertIn(".agents/", git_content)
            self.assertIn(".orchestration/worktrees/", git_content)

    def test_target_claude_local_sandbox_with_json_merge(self):
        """Test --target claude provisions .claude/ with JSON settings merge preserving user config."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            claude_dir = sandbox / ".claude"
            claude_dir.mkdir(parents=True)

            # Pre-populate existing user settings
            user_settings = {
                "theme": "nord",
                "custom_developer_key": "special_val_999",
                "teammateMode": "manual",
                "permissions": {
                    "allow": ["read_file"],
                },
            }
            settings_path = claude_dir / "settings.json"
            settings_path.write_text(json.dumps(user_settings, indent=2), encoding="utf-8")

            proc = self.run_installer("--target", "claude", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            self.assertTrue((claude_dir / "agents" / "architect.md").is_file())
            self.assertTrue((claude_dir / "CLAUDE.md").is_file())
            self.assertTrue((claude_dir / "skills" / "vault-retrieval" / "SKILL.md").is_file())
            self.assertTrue((claude_dir / "tools" / "tdd_pipeline.py").is_file())
            self.assertTrue((claude_dir / "orchestration" / "supreme-orchestrator.md").is_file())
            self.assertTrue((claude_dir / "orchestration" / "team-orchestrator.md").is_file())

            # Verify settings merge preserved user configuration
            merged_data = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(merged_data["theme"], "nord")
            self.assertEqual(merged_data["custom_developer_key"], "special_val_999")
            self.assertEqual(merged_data["teammateMode"], "manual")
            self.assertIn("env", merged_data)
            self.assertEqual(merged_data["env"]["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"], "1")
            self.assertIn("read_file", merged_data["permissions"]["allow"])
            self.assertIn("Bash(claude --bg *)", merged_data["permissions"]["allow"])
            self.assertIn("Bash(claude stop *)", merged_data["permissions"]["deny"])

            # Manifest recorded
            manifest_path = sandbox / ".orchestration" / "install_manifest.json"
            self.assertTrue(manifest_path.is_file())

    def test_target_opencode_local_sandbox(self):
        """Test --target opencode provisions full 10-component hierarchy and slash commands."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            proc = self.run_installer("--target", "opencode", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            opencode_dir = sandbox / ".opencode"
            self.assertTrue(opencode_dir.is_dir())
            self.assertTrue((opencode_dir / "opencode.json").is_file())
            self.assertTrue((opencode_dir / "tui.json").is_file())
            self.assertTrue((opencode_dir / "AGENTS.md").is_file())
            self.assertTrue((opencode_dir / "agents" / "supreme-orchestrator.md").is_file())
            self.assertTrue((opencode_dir / "commands" / "worktree.md").is_file())
            self.assertTrue((opencode_dir / "commands" / "review.md").is_file())
            self.assertTrue((opencode_dir / "skills" / "vault-retrieval" / "SKILL.md").is_file())
            self.assertTrue((opencode_dir / "tools" / "worktree_manager.py").is_file())
            self.assertTrue((opencode_dir / "rules" / "agent-teams.md").is_file())
            self.assertTrue((opencode_dir / "plugins" / "README.md").is_file())
            self.assertTrue((opencode_dir / "themes" / "blackwell.json").is_file())
            self.assertTrue((opencode_dir / "orchestration" / "supreme-orchestrator.md").is_file())
            self.assertTrue((opencode_dir / "orchestration" / "kickoffs" / "README.md").is_file())
            self.assertTrue((opencode_dir / "orchestration" / "handoffs" / "README.md").is_file())

            # Manifest recorded
            manifest_path = sandbox / ".orchestration" / "install_manifest.json"
            self.assertTrue(manifest_path.is_file())

    def test_target_all_local_sandbox(self):
        """Test --target all provisions agy, claude, and opencode unified under .orchestration/."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            proc = self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            # Check Antigravity / Shared persistence
            self.assertTrue((sandbox / ".orchestration" / "rules" / "agent-teams.md").is_file())
            self.assertTrue((sandbox / ".agents").is_symlink())

            # Check Claude
            self.assertTrue((sandbox / ".claude" / "agents" / "worker.md").is_file())
            self.assertTrue((sandbox / ".claude" / "settings.json").is_file())

            # Check OpenCode
            self.assertTrue((sandbox / ".opencode" / "opencode.json").is_file())
            self.assertTrue((sandbox / ".opencode" / "commands" / "worktree.md").is_file())

            # Check .gitignore covers all
            git_content = (sandbox / ".gitignore").read_text(encoding="utf-8")
            self.assertIn(".agents/", git_content)
            self.assertIn(".claude/", git_content)
            self.assertIn(".opencode/", git_content)
            self.assertIn(".orchestration/worktrees/", git_content)

            # Check unified manifest contains records for all targets
            manifest_path = sandbox / ".orchestration" / "install_manifest.json"
            self.assertTrue(manifest_path.is_file())
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            recorded_paths = [f["path"] for f in manifest_data["files"]]
            self.assertTrue(any(".orchestration" in p for p in recorded_paths))
            self.assertTrue(any(".claude" in p for p in recorded_paths))
            self.assertTrue(any(".opencode" in p for p in recorded_paths))

    def test_verify_detecting_intact_and_tampered_files(self):
        """Test --verify reports success on clean state and failure on tampered or missing files."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            # Install
            proc = self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc.returncode, 0)

            # 1. Verify intact
            proc_verify = self.run_installer("--action", "verify", "--mode", "local", str(sandbox))
            self.assertEqual(proc_verify.returncode, 0, f"Verify failed unexpectedly: {proc_verify.stdout}")
            self.assertIn("Verification SUCCESS", proc_verify.stdout)

            # 2. Tamper with a file
            target_file = sandbox / ".orchestration" / "rules" / "code-quality.md"
            if target_file.is_symlink():
                content = target_file.read_text(encoding="utf-8")
                target_file.unlink()
                target_file.write_text(content + "\n# TAMPERED LINE INJECTION\n", encoding="utf-8")
            else:
                with open(target_file, "a", encoding="utf-8") as f:
                    f.write("\n# TAMPERED LINE INJECTION\n")

            proc_tampered = self.run_installer("--verify", "--mode", "local", str(sandbox))
            self.assertNotEqual(proc_tampered.returncode, 0, "Verify should fail on tampered file")
            self.assertIn("Tampered Files Detected", proc_tampered.stdout)
            self.assertIn("code-quality.md", proc_tampered.stdout)

            # 3. Missing file detection
            missing_file = sandbox / ".claude" / "CLAUDE.md"
            missing_file.unlink()

            proc_missing = self.run_installer("--verify", "--mode", "local", str(sandbox))
            self.assertNotEqual(proc_missing.returncode, 0, "Verify should fail on missing file")
            self.assertIn("Missing Files Detected", proc_missing.stdout)
            self.assertIn("CLAUDE.md", proc_missing.stdout)

    def test_uninstall_cleanly_rolling_back_without_leaving_stray_files(self):
        """Test --uninstall cleanly rolls back installed files and preserves user-modified files."""
        # Case A: Clean uninstall removes everything without leaving stray files
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertTrue((sandbox / ".orchestration").is_dir())
            self.assertTrue((sandbox / ".agents").is_symlink())
            self.assertTrue((sandbox / ".claude").is_dir())
            self.assertTrue((sandbox / ".opencode").is_dir())

            proc_uninst = self.run_installer("--uninstall", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc_uninst.returncode, 0)

            self.assertFalse((sandbox / ".agents").exists(), ".agents symlink should be removed")
            self.assertFalse((sandbox / ".claude").exists(), ".claude dir should be removed")
            self.assertFalse((sandbox / ".opencode").exists(), ".opencode dir should be removed")
            self.assertFalse((sandbox / ".orchestration").exists(), ".orchestration dir should be removed")

        # Case B: Rollback preserves user-modified files
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")

            # User edits opencode.json
            custom_file = sandbox / ".opencode" / "opencode.json"
            with open(custom_file, "a", encoding="utf-8") as f:
                f.write("\n// User custom comment\n")

            proc_uninst = self.run_installer("--action", "uninstall", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc_uninst.returncode, 0)

            # Modified file should be preserved!
            self.assertTrue(custom_file.is_file(), "User-modified file must be preserved by uninstall")
            self.assertIn("Preserved user-modified files", proc_uninst.stdout)

            # Unmodified files should still be removed
            self.assertFalse((sandbox / ".claude").exists())
            self.assertFalse((sandbox / ".agents").exists())

    def test_dry_run_performing_no_disk_modifications(self):
        """Test --dry-run performs zero filesystem modifications."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"

            # Dry-run on non-existent repo should not create anything
            proc = self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--dry-run")
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(sandbox.exists(), "Dry run must not create sandbox directory")

            # Dry-run on existing empty repo should leave it empty
            sandbox.mkdir()
            proc = self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--dry-run")
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(len(os.listdir(sandbox)), 0, "Dry run must not create any files or dirs")

            # Install real files, then test dry-run uninstall
            self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertTrue((sandbox / ".orchestration").is_dir())

            proc_uninst = self.run_installer("--uninstall", "--mode", "local", str(sandbox), "--dry-run")
            self.assertEqual(proc_uninst.returncode, 0)
            self.assertTrue((sandbox / ".orchestration").is_dir(), "Dry-run uninstall must not remove files")
            self.assertTrue((sandbox / ".claude").is_dir())
            self.assertTrue((sandbox / ".opencode").is_dir())

    def test_python_manifest_engine_direct_api(self):
        """Direct unit testing of ManifestEngine Python API."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            m_path = Path(tmp_dir) / ".orchestration" / "install_manifest.json"
            engine = ManifestEngine(m_path)

            # Record files
            f1 = Path(tmp_dir) / "test1.txt"
            f1.write_text("hello world", encoding="utf-8")
            engine.record_file(f1)

            d1 = Path(tmp_dir) / "subdir"
            d1.mkdir()
            engine.record_directory(d1)

            saved_path = engine.save(target="test", mode="local")
            self.assertEqual(saved_path, m_path)
            self.assertTrue(m_path.is_file())

            # Verify clean
            res = engine.verify()
            self.assertTrue(res["is_valid"])
            self.assertEqual(len(res["intact"]), 1)

            # Tamper
            f1.write_text("hello tampered", encoding="utf-8")
            res_tampered = engine.verify()
            self.assertFalse(res_tampered["is_valid"])
            self.assertEqual(len(res_tampered["tampered"]), 1)

            # Uninstall with force
            rollback_res = engine.uninstall(dry_run=False, force=True)
            self.assertEqual(len(rollback_res["removed_files"]), 1)
            self.assertFalse(f1.exists())

    def test_uninstaller_script_preserves_user_modified_files(self):
        """Test uninstall.sh preserves user-modified and untracked files while removing harness files."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            proc_inst = self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc_inst.returncode, 0)
            self.assertTrue((sandbox / ".orchestration").is_dir())
            self.assertTrue((sandbox / ".agents").is_symlink())
            self.assertTrue((sandbox / ".opencode" / "opencode.json").is_file())

            # User modifies opencode.json
            custom_opencode = sandbox / ".opencode" / "opencode.json"
            with open(custom_opencode, "a", encoding="utf-8") as f:
                f.write("\n// User custom comment\n")

            # User creates an untracked custom rule
            custom_rule = sandbox / ".orchestration" / "rules" / "my_custom_user_rule.md"
            custom_rule.write_text("# My Custom User Rule", encoding="utf-8")

            # Execute uninstall.sh directly via run_uninstaller
            proc_uninst = self.run_uninstaller("--local", str(sandbox), "--yes")
            self.assertEqual(proc_uninst.returncode, 0, f"Uninstaller failed: {proc_uninst.stderr}\n{proc_uninst.stdout}")

            # User-modified and untracked files must be preserved!
            self.assertTrue(custom_opencode.is_file(), "User-modified opencode.json must be preserved by uninstall.sh")
            self.assertTrue(custom_rule.is_file(), "Untracked user rule must be preserved by uninstall.sh")
            self.assertIn("Preserved user-modified files", proc_uninst.stdout)

            # Unmodified harness files must be removed
            self.assertFalse((sandbox / ".agents").exists(), ".agents symlink must be removed")
            self.assertFalse((sandbox / ".claude").exists(), ".claude directory without user files must be removed")

    def test_uninstaller_script_restores_pre_existing_settings_json(self):
        """Test uninstall.sh restores pre-existing settings.json with user keys and cleans up backup."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            claude_dir = sandbox / ".claude"
            claude_dir.mkdir(parents=True)

            pre_existing = {
                "theme": "nord",
                "custom_api_endpoint": "https://api.internal.corp/v1",
                "my_special_token_id": "tok_991823",
                "permissions": {"allow": ["custom_cmd"]},
            }
            settings_file = claude_dir / "settings.json"
            settings_file.write_text(json.dumps(pre_existing, indent=2), encoding="utf-8")

            proc_inst = self.run_installer("--target", "claude", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc_inst.returncode, 0)

            bak_file = claude_dir / "settings.json.pre-harness.bak"
            self.assertTrue(bak_file.is_file(), "settings.json.pre-harness.bak must be created on install")

            merged = json.loads(settings_file.read_text(encoding="utf-8"))
            self.assertIn("env", merged, "Merged settings should contain harness defaults")
            self.assertEqual(merged["theme"], "nord")
            self.assertEqual(merged["custom_api_endpoint"], "https://api.internal.corp/v1")

            # Execute uninstall.sh directly via run_uninstaller
            proc_uninst = self.run_uninstaller("--local", str(sandbox), "--yes")
            self.assertEqual(proc_uninst.returncode, 0, f"Uninstaller failed: {proc_uninst.stderr}\n{proc_uninst.stdout}")

            self.assertTrue(settings_file.is_file(), "settings.json must exist after uninstall")
            self.assertFalse(bak_file.exists(), "settings.json.pre-harness.bak must be removed after restore")

            restored = json.loads(settings_file.read_text(encoding="utf-8"))
            self.assertEqual(restored, pre_existing, "settings.json was not restored to its exact pre-harness state")
            self.assertNotIn("env", restored, "Harness defaults must not remain in restored settings.json")

            # Unmodified harness additions inside .claude must be removed
            self.assertFalse((claude_dir / "agents").exists())
            self.assertFalse((claude_dir / "skills").exists())
            self.assertFalse((claude_dir / "tools").exists())

    def test_pre_existing_agents_dir_backed_up_and_restored(self):
        """Test pre-existing .agents directory is backed up on install and restored on uninstall."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            agents_dir = sandbox / ".agents"
            agents_dir.mkdir()
            user_agent_file = agents_dir / "my_custom_agent.md"
            user_agent_file.write_text("# My Custom Agent", encoding="utf-8")

            proc_inst = self.run_installer("--target", "agy", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc_inst.returncode, 0)
            self.assertTrue((sandbox / ".agents").is_symlink(), ".agents should now be a symlink")
            self.assertTrue((sandbox / ".agents.pre-harness.bak").is_dir(), ".agents directory must be backed up")

            proc_uninst = self.run_uninstaller("--local", str(sandbox), "--yes")
            self.assertEqual(proc_uninst.returncode, 0)
            self.assertFalse((sandbox / ".agents").is_symlink(), ".agents must no longer be a symlink")
            self.assertTrue((sandbox / ".agents").is_dir(), ".agents must be restored as a directory")
            self.assertTrue((sandbox / ".agents" / "my_custom_agent.md").is_file(), "User agent file must be intact")
            self.assertFalse((sandbox / ".agents.pre-harness.bak").exists(), "Backup directory must be removed after restore")

    def test_gitignore_trailing_newline_safety(self):
        """Test .gitignore entries are safely appended even if file lacks a trailing newline."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            gitignore = sandbox / ".gitignore"
            # Write without trailing newline
            gitignore.write_text("node_modules", encoding="utf-8")

            proc_inst = self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            self.assertEqual(proc_inst.returncode, 0)

            content = gitignore.read_text(encoding="utf-8")
            lines = content.splitlines()
            self.assertIn("node_modules", lines)
            self.assertIn(".agents/", lines)
            self.assertFalse(any("node_modules.agents" in line for line in lines), "Newline was not inserted between entries")

    def test_opencode_backend_systemd_deployment_global_sandbox(self):
        """Test OpenCode backend deployment deploys systemd user units, tracks in manifest, verifies SHA256, and uninstalls cleanly."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "user_home"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"

            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
                "HF_TOKEN": "test_hf_token_sample",
                "ANTHROPIC_API_KEY": "test_ant_key_sample",
            }

            # 1. Install OpenCode globally in sandbox
            proc_inst = self.run_installer("--target", "opencode", "--mode", "global", "--non-interactive", env=env)
            self.assertEqual(proc_inst.returncode, 0, f"Installer failed: {proc_inst.stderr}\n{proc_inst.stdout}")

            # Verify deployed systemd user units
            expected_units = [
                "opencode-server.service",
                "opencode-model-proxy.service",
                "opencode-agent.slice",
                "opencode-colbert-reindex.service",
                "opencode-colbert-reindex.timer",
                "sglang-ornith-1.5-35b.service",
                "sglang-ornith-1.5-9b.service",
                "sglang-qwen3.8-27b.service",
                "sglang-qwen4-35b-a3b.service",
                "t3-serve.service",
            ]
            for unit in expected_units:
                unit_path = systemd_user_dir / unit
                self.assertTrue(unit_path.is_file(), f"Missing systemd user unit: {unit_path}")

            # Verify environment configuration and 0600 permissions
            env_file = sandbox / ".config" / "opencode-backends" / "env"
            self.assertTrue(env_file.is_file())
            self.assertEqual(oct(env_file.stat().st_mode & 0o777), "0o600")
            env_content = env_file.read_text(encoding="utf-8")
            self.assertIn("HF_TOKEN=test_hf_token_sample", env_content)
            self.assertIn("ANTHROPIC_API_KEY=test_ant_key_sample", env_content)

            # Verify opencode.json cloud fallback providers and global instructions
            opencode_cfg = sandbox / ".config" / "opencode" / "opencode.json"
            self.assertTrue(opencode_cfg.is_file())
            cfg_data = json.loads(opencode_cfg.read_text(encoding="utf-8"))
            self.assertIn("anthropic", cfg_data.get("provider", {}))
            self.assertIn("google", cfg_data.get("provider", {}))
            self.assertEqual(
                cfg_data.get("instructions"),
                [
                    str(sandbox / ".config" / "opencode" / "rules" / "*.md"),
                ],
            )
            self.assertTrue((sandbox / ".config" / "opencode" / "orchestration" / "supreme-orchestrator.md").is_file())
            self.assertTrue((sandbox / ".config" / "opencode" / "orchestration" / "kickoffs" / "README.md").is_file())
            self.assertTrue((sandbox / ".config" / "opencode" / "orchestration" / "handoffs" / "README.md").is_file())

            # Verify manifest tracks deployed systemd user units
            manifest_file = sandbox / ".orchestration" / "install_manifest.json"
            self.assertTrue(manifest_file.is_file())
            manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
            recorded_file_paths = [f["path"] for f in manifest_data.get("files", [])]
            for unit in expected_units:
                resolved_unit = str((systemd_user_dir / unit).resolve())
                self.assertIn(resolved_unit, recorded_file_paths, f"Unit {unit} was not recorded in manifest")

            # 2. Verify SHA-256 hashes via --verify
            proc_verify = self.run_installer("--verify", "--mode", "global", env=env)
            self.assertEqual(proc_verify.returncode, 0, f"Verify failed: {proc_verify.stdout}")
            self.assertIn("Verification SUCCESS", proc_verify.stdout)

            # 3. Verify tampering detection on a systemd unit
            target_unit = systemd_user_dir / "opencode-server.service"
            orig_content = target_unit.read_text(encoding="utf-8")
            target_unit.write_text(orig_content + "\n# TAMPERED INJECTION\n", encoding="utf-8")

            proc_tamper = self.run_installer("--verify", "--mode", "global", env=env)
            self.assertNotEqual(proc_tamper.returncode, 0, "Verify should fail when unit is tampered")
            self.assertIn("Tampered Files Detected", proc_tamper.stdout)
            self.assertIn("opencode-server.service", proc_tamper.stdout)

            # Restore original content for clean uninstall
            target_unit.write_text(orig_content, encoding="utf-8")

            # 4. Uninstall rolls back systemd user units
            proc_uninst = self.run_installer("--uninstall", "--mode", "global", "--non-interactive", env=env)
            self.assertEqual(proc_uninst.returncode, 0, f"Uninstall failed: {proc_uninst.stderr}\n{proc_uninst.stdout}")

            for unit in expected_units:
                unit_path = systemd_user_dir / unit
                self.assertFalse(unit_path.exists(), f"Unit {unit} was not removed by uninstall")

            # Non-purged env file must remain intact
            self.assertTrue(env_file.is_file(), "env file should be preserved on standard uninstall")

    def test_opencode_backend_systemd_deployment_local_with_systemd_flag(self):
        """Test OpenCode backend deployment in local repository mode with --systemd flag."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "workspace"
            sandbox.mkdir()
            repo_dir = sandbox / "target_project"
            repo_dir.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"

            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
            }

            proc_inst = self.run_installer(
                "--target", "opencode",
                "--mode", "local",
                str(repo_dir),
                "--systemd",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc_inst.returncode, 0, f"Installer failed: {proc_inst.stderr}\n{proc_inst.stdout}")

            # Verify systemd units deployed
            self.assertTrue((systemd_user_dir / "opencode-server.service").is_file())
            self.assertTrue((systemd_user_dir / "opencode-model-proxy.service").is_file())
            self.assertTrue((systemd_user_dir / "opencode-agent.slice").is_file())
            self.assertTrue((systemd_user_dir / "opencode-colbert-reindex.service").is_file())
            self.assertTrue((systemd_user_dir / "opencode-colbert-reindex.timer").is_file())
            self.assertTrue((systemd_user_dir / "sglang-ornith-1.5-35b.service").is_file())
            self.assertTrue((systemd_user_dir / "sglang-ornith-1.5-9b.service").is_file())
            self.assertTrue((systemd_user_dir / "sglang-qwen3.8-27b.service").is_file())
            self.assertTrue((systemd_user_dir / "sglang-qwen4-35b-a3b.service").is_file())
            self.assertTrue((systemd_user_dir / "t3-serve.service").is_file())

            # Manifest in local repo tracks them
            manifest_file = repo_dir / ".orchestration" / "install_manifest.json"
            self.assertTrue(manifest_file.is_file())
            manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
            recorded_file_paths = [f["path"] for f in manifest_data.get("files", [])]
            self.assertIn(str((systemd_user_dir / "opencode-server.service").resolve()), recorded_file_paths)
            self.assertIn(str((systemd_user_dir / "opencode-model-proxy.service").resolve()), recorded_file_paths)
            self.assertIn(str((systemd_user_dir / "t3-serve.service").resolve()), recorded_file_paths)

            # Verify integrity
            proc_verify = self.run_installer("--verify", "--mode", "local", str(repo_dir), env=env)
            self.assertEqual(proc_verify.returncode, 0)
            self.assertIn("Verification SUCCESS", proc_verify.stdout)

            # Uninstall
            proc_uninst = self.run_installer("--uninstall", "--mode", "local", str(repo_dir), "--non-interactive", env=env)
            self.assertEqual(proc_uninst.returncode, 0)
            self.assertFalse((systemd_user_dir / "opencode-server.service").exists())
            self.assertFalse((systemd_user_dir / "opencode-model-proxy.service").exists())
            self.assertFalse((systemd_user_dir / "opencode-agent.slice").exists())
            self.assertFalse((systemd_user_dir / "t3-serve.service").exists())

    def test_opencode_gpu_probe_tuning_in_service_unit(self):
        """Test GPU probe detects profile and tunes service unit memory fraction and context length."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "user_home"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"

            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
            }

            # Force rtx-5090 profile via --override-gpu
            proc_inst = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--override-gpu", "rtx-5090",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc_inst.returncode, 0)

            # Check service file tuning
            unit_file = systemd_user_dir / "sglang-ornith-1.5-35b.service"
            self.assertTrue(unit_file.is_file())
            unit_content = unit_file.read_text(encoding="utf-8")
            self.assertIn("--mem-fraction-static 0.88", unit_content)
            self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=262144"', unit_content)

            # Check gpu_profile.json recorded
            gpu_prof_file = sandbox / ".config" / "opencode-backends" / "gpu_profile.json"
            self.assertTrue(gpu_prof_file.is_file())
            prof_data = json.loads(gpu_prof_file.read_text(encoding="utf-8"))
            self.assertEqual(prof_data["profile"], "rtx-5090")

    def test_installer_parity_flags(self):
        """Test installer accepts and respects parity feature toggles."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()

            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(sandbox / ".config" / "systemd" / "user"),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--no-obsidian",
                "--no-vault",
                "--no-firewall",
                "--no-backends",
                "--dry-run",
                env=env,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn("Backend SGLang systemd units skipped (--no-backends)", proc.stdout)
            self.assertIn("Obsidian installation skipped (--no-obsidian)", proc.stdout)
            self.assertIn("Vault scaffolding skipped (--no-vault)", proc.stdout)
            self.assertIn("Firewall rule management skipped (--no-firewall", proc.stdout)

    def test_uninstaller_no_backup_and_wipe_backups_flags(self):
        """Test uninstaller --no-backup and --wipe-backups flags."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "test_repo"
            sandbox.mkdir()

            # Install
            self.run_installer("--target", "all", "--mode", "local", str(sandbox), "--non-interactive")
            # Dry-run uninstall with --wipe-backups
            proc_uninst = self.run_uninstaller("--local", str(sandbox), "--wipe-backups", "--dry-run", "--yes")
            self.assertEqual(proc_uninst.returncode, 0)

    def test_non_interactive_sudo_fallback(self):
        """Test non-interactive sudo fallback outputs clear warnings to stderr and copy-paste commands."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_bin = Path(tmp_dir) / "bin"
            fake_bin.mkdir()
            fake_sudo = fake_bin / "sudo"
            fake_sudo.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            fake_sudo.chmod(0o755)

            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()

            env = {
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(sandbox / ".config" / "systemd" / "user"),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--with-firewall",
                "--no-backends",
                "--non-interactive",
                env=env,
            )
            # The installer should proceed without fatal exit and emit warnings to stderr
            self.assertIn("SUDO PRIVILEGE REQUIRED - NON-INTERACTIVE / NON-ROOT ENVIRONMENT", proc.stderr)
            self.assertIn("INSTALLATION IS INCOMPLETE WITHOUT MANUAL ROOT INTERVENTION", proc.stderr)
            self.assertIn("ATTENTION: INSTALLATION INCOMPLETE - MANUAL INTERVENTION REQUIRED", proc.stdout)
            self.assertIn("sudo ufw allow 4096/tcp comment OpenCode Server", proc.stdout)

    def test_issue7_post_install_terminal_box_and_password(self):
        """Test Issue #7: Post-install UX, automatic password generation (0600), and terminal box."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()

            env = {
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
                "OPENCODE_SERVER_PASSWORD": "",
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--non-interactive",
                env=env,
            )

            # 1. Verify env file exists with mode 0600
            env_file = sandbox / ".config" / "opencode-backends" / "env"
            self.assertTrue(env_file.is_file())
            self.assertEqual(oct(env_file.stat().st_mode)[-3:], "600")

            # 2. Verify 16-character alphanumeric password
            content = env_file.read_text(encoding="utf-8")
            pass_line = [line for line in content.splitlines() if line.startswith("OPENCODE_SERVER_PASSWORD=")]
            self.assertTrue(len(pass_line) == 1)
            gen_pass = pass_line[0].split("=")[1]
            self.assertEqual(len(gen_pass), 16)
            self.assertTrue(gen_pass.isalnum())

            # 3. Verify terminal box
            self.assertIn("IMMEDIATE NEXT STEP: RUN THIS COMMAND IN YOUR TERMINAL", proc.stdout)
            self.assertIn("opencode", proc.stdout)

            # 4. Verify password displayed in summary
            self.assertIn(f"password: {gen_pass} (auto-generated)", proc.stdout)

    def test_issue7_download_models_flags(self):
        """Test Issue #7: --download-models and --no-download-models flags."""
        proc_dl = self.run_installer("--dry-run", "--target", "opencode", "--download-models")
        self.assertEqual(proc_dl.returncode, 0)
        self.assertIn("Download Opt  : true", proc_dl.stdout)
        self.assertIn("Would verify model weights", proc_dl.stdout)

        proc_nodl = self.run_installer("--dry-run", "--target", "opencode", "--no-download-models")
        self.assertEqual(proc_nodl.returncode, 0)
        self.assertIn("Download Opt  : false", proc_nodl.stdout)
        self.assertIn("Would verify model weights", proc_nodl.stdout)

    def test_issue7_default_firewall_flag(self):
        """Test Issue #7: Default firewall enabled and --no-firewall bypass."""
        proc_def = self.run_installer("--dry-run", "--target", "opencode")
        self.assertEqual(proc_def.returncode, 0)
        self.assertIn("Applying UFW firewall rules", proc_def.stdout)

        proc_nofw = self.run_installer("--dry-run", "--target", "opencode", "--no-firewall")
        self.assertEqual(proc_nofw.returncode, 0)
        self.assertIn("Firewall rule management skipped (--no-firewall", proc_nofw.stdout)

    def test_issue7_healthcheck_bypass_flags(self):
        """Test Issue #7: --healthcheck and --no-healthcheck flags."""
        proc_skip = self.run_installer("--dry-run", "--target", "opencode", "--skip-healthcheck")
        self.assertEqual(proc_skip.returncode, 0)
        self.assertIn("Backend healthchecks skipped (--no-healthcheck)", proc_skip.stdout)

    def test_issue7_sglang_context_length_service_fallback(self):
        """Test Issue #7: sglang-ornith-1.5-35b.service defines guaranteed SGLANG_CONTEXT_LENGTH fallback."""
        service_file = REPO_ROOT / "config" / "systemd" / "sglang-ornith-1.5-35b.service"
        self.assertTrue(service_file.is_file())
        content = service_file.read_text(encoding="utf-8")
        self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=262144"', content)
        self.assertIn('--context-length ${SGLANG_CONTEXT_LENGTH}', content)

        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()

            env = {
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")
            deployed_service = sandbox / ".config" / "systemd" / "user" / "sglang-ornith-1.5-35b.service"
            self.assertTrue(deployed_service.is_file())
            deployed_content = deployed_service.read_text(encoding="utf-8")
            self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=', deployed_content)
            self.assertIn('--context-length ${SGLANG_CONTEXT_LENGTH}', deployed_content)

    def test_issue7_sglang_venv_auto_healing(self):
        """Test Issue #7: SGLang venv auto-heals when import sglang initially fails in venv."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()

            # Mock candidate local sglang repository
            mock_sglang = sandbox / "git" / "sglang" / "python"
            mock_sglang.mkdir(parents=True)
            (mock_sglang / "pyproject.toml").touch()

            # Mock venv with python3 script that simulates broken sglang until pip install -e is called
            mock_stack = sandbox / ".local" / "share" / "opencode-sglang-stack"
            venv_bin = mock_stack / "venv" / "bin"
            venv_bin.mkdir(parents=True)

            py_mock = venv_bin / "python3"
            py_mock.write_text(
                '#!/bin/sh\n'
                'STATE_FILE="$(dirname "$0")/sglang_state"\n'
                'if [ "$1" = "-c" ] && [ "$2" = "import sglang" ]; then\n'
                '    if [ -f "$STATE_FILE" ]; then\n'
                '        exit 0\n'
                '    else\n'
                '        echo "ModuleNotFoundError: No module named sglang" >&2\n'
                '        exit 1\n'
                '    fi\n'
                'elif [ "$1" = "-m" ] && [ "$2" = "pip" ] && [ "$3" = "install" ]; then\n'
                '    touch "$STATE_FILE"\n'
                '    exit 0\n'
                'fi\n'
                'exit 0\n',
                encoding="utf-8",
            )
            py_mock.chmod(0o755)

            env = {
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")
            self.assertIn("sglang import check failed", proc.stdout)
            self.assertIn("Successfully auto-healed sglang via editable install", proc.stdout)

    def test_issue7_nvidia_driver_mismatch_detection(self):
        """Test Issue #7: NVIDIA driver mismatch detection emits clean minimal reboot instruction box."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()
            mock_bin = Path(tmp_dir) / "bin"
            mock_bin.mkdir()

            mock_nv = mock_bin / "nvidia-smi"
            mock_nv.write_text(
                '#!/bin/sh\n'
                'echo "Failed to initialize NVML: Driver/library version mismatch" >&2\n'
                'exit 18\n',
                encoding="utf-8",
            )
            mock_nv.chmod(0o755)

            env = {
                "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
                "COLBERT_TIMER_RETRIES": "1",
                "OPENCODE_SERVER_RETRIES": "1",
                "SGLANG_HEALTHCHECK_RETRIES": "1",
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--healthcheck",
                "--non-interactive",
                env=env,
            )
            # Healthcheck is expected to fail with non-zero exit code due to live service failure
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("REBOOT REQUIRED: NVIDIA DRIVER UPGRADE DETECTED", proc.stderr)
            self.assertIn("sudo reboot", proc.stderr)
            self.assertIn("After reboot, resume installation with:", proc.stderr)
            self.assertIn("install.sh", proc.stderr)
            self.assertNotIn("Kernel Module Version:", proc.stderr)
            self.assertNotIn("Diagnostic Information:", proc.stderr)

    def test_issue7_sglang_warmup_flags(self):
        """Test Issue #7: --skip-warmup and --warmup flag documentation and behavior."""
        proc_help = self.run_installer("--help")
        self.assertEqual(proc_help.returncode, 0)
        self.assertIn("--skip-warmup / --warmup", proc_help.stdout)

        proc_skip = self.run_installer("--dry-run", "--target", "opencode", "--skip-warmup")
        self.assertEqual(proc_skip.returncode, 0)
        self.assertIn("SGLang model warmup skipped (--skip-warmup)", proc_skip.stdout)

    def test_issue7_sglang_healthcheck_loading_progress_and_success(self):
        """Test Issue #7: SGLang healthcheck displays live loading progress and succeeds once model is loaded."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()
            mock_bin = Path(tmp_dir) / "bin"
            mock_bin.mkdir()

            state_file = mock_bin / "curl_calls.txt"

            mock_curl = mock_bin / "curl"
            mock_curl.write_text(
                '#!/bin/sh\n'
                f'STATE="{state_file}"\n'
                'for arg in "$@"; do\n'
                '    if echo "$arg" | grep -q "30000/v1/models"; then\n'
                '        COUNT=0\n'
                '        [ -f "$STATE" ] && COUNT=$(cat "$STATE")\n'
                '        COUNT=$((COUNT + 1))\n'
                '        echo "$COUNT" > "$STATE"\n'
                '        if [ "$COUNT" -eq 1 ]; then\n'
                '            if echo "$*" | grep -q "%{http_code}"; then\n'
                '                printf "\\n503"\n'
                '            else\n'
                '                printf \'{"error":"Loading model weights"}\'\n'
                '            fi\n'
                '            exit 0\n'
                '        else\n'
                '            if echo "$*" | grep -q "%{http_code}"; then\n'
                '                printf \'{"object":"list","data":[{"id":"ornith-1.5-35b"}]}\\n200\'\n'
                '            else\n'
                '                printf \'{"object":"list","data":[{"id":"ornith-1.5-35b"}]}\\n\'\n'
                '            fi\n'
                '            exit 0\n'
                '        fi\n'
                '    elif echo "$arg" | grep -q "4096"; then\n'
                '        if echo "$*" | grep -q "%{http_code}"; then\n'
                '            printf "OpenCode Server\\n200"\n'
                '        else\n'
                '            printf "OpenCode Server\\n"\n'
                '        fi\n'
                '        exit 0\n'
                '    elif echo "$arg" | grep -q "3773"; then\n'
                '        if echo "$*" | grep -q "%{http_code}"; then\n'
                '            printf "T3 Code Server\\n200"\n'
                '        else\n'
                '            printf "T3 Code Server\\n"\n'
                '        fi\n'
                '        exit 0\n'
                '    fi\n'
                'done\n'
                'exit 1\n',
                encoding="utf-8",
            )
            mock_curl.chmod(0o755)

            mock_systemctl = mock_bin / "systemctl"
            mock_systemctl.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "--user" ] && [ "$2" = "is-active" ]; then\n'
                '    echo "active"\n'
                '    exit 0\n'
                'fi\n'
                'exit 0\n',
                encoding="utf-8",
            )
            mock_systemctl.chmod(0o755)

            env = {
                "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
            }

            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--healthcheck",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")
            self.assertIn("SGLang is loading model weights into VRAM", proc.stdout)
            self.assertIn("SGLang inference engine is active and serving on port 30000.", proc.stdout)
            self.assertIn("All backend service healthchecks passed!", proc.stdout)

    def test_issue7_sglang_healthcheck_early_failure_on_failed_service(self):
        """Test Issue #7: SGLang healthcheck detects systemd service failure immediately and aborts without waiting 120s."""
        import time

        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()
            mock_bin = Path(tmp_dir) / "bin"
            mock_bin.mkdir()

            mock_curl = mock_bin / "curl"
            mock_curl.write_text(
                '#!/bin/sh\n'
                'for arg in "$@"; do\n'
                '    if echo "$arg" | grep -q "4096"; then\n'
                '        if echo "$*" | grep -q "%{http_code}"; then\n'
                '            printf "OpenCode Server\\n200"\n'
                '        else\n'
                '            printf "OpenCode Server\\n"\n'
                '        fi\n'
                '        exit 0\n'
                '    elif echo "$arg" | grep -q "3773"; then\n'
                '        if echo "$*" | grep -q "%{http_code}"; then\n'
                '            printf "T3 Code Server\\n200"\n'
                '        else\n'
                '            printf "T3 Code Server\\n"\n'
                '        fi\n'
                '        exit 0\n'
                '    fi\n'
                'done\n'
                'exit 1\n',
                encoding="utf-8",
            )
            mock_curl.chmod(0o755)

            mock_systemctl = mock_bin / "systemctl"
            mock_systemctl.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "--user" ] && [ "$2" = "is-active" ]; then\n'
                '    if [ "$3" = "sglang-ornith-1.5-35b.service" ] || [ "$4" = "sglang-ornith-1.5-35b.service" ]; then\n'
                '        echo "failed"\n'
                '        exit 1\n'
                '    fi\n'
                '    echo "active"\n'
                '    exit 0\n'
                'fi\n'
                'exit 0\n',
                encoding="utf-8",
            )
            mock_systemctl.chmod(0o755)

            env = {
                "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
            }

            start_time = time.time()
            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--healthcheck",
                "--non-interactive",
                env=env,
            )
            duration = time.time() - start_time
            self.assertNotEqual(proc.returncode, 0)
            self.assertLess(duration, 15.0, "Early failure should abort immediately, not wait 120s")
            self.assertIn("SGLang service (sglang-ornith-1.5-35b.service) status is failed; aborting wait.", proc.stdout)
            self.assertIn("SGLang inference engine failed healthcheck.", proc.stdout)
            self.assertIn("INSTALLATION INCOMPLETE: SERVICE HEALTHCHECK FAILED", proc.stderr)

    def test_issue7_opencode_server_healthcheck_early_failure(self):
        """Test Issue #7: OpenCode server healthcheck detects systemd service failure immediately and aborts without waiting 30s."""
        import time

        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()
            mock_bin = Path(tmp_dir) / "bin"
            mock_bin.mkdir()

            mock_curl = mock_bin / "curl"
            mock_curl.write_text(
                '#!/bin/sh\n'
                'for arg in "$@"; do\n'
                '    if echo "$arg" | grep -q "30000"; then\n'
                '        if echo "$*" | grep -q "%{http_code}"; then\n'
                '            printf \'{"object":"list","data":[{"id":"ornith-1.5-35b"}]}\\n200\'\n'
                '        else\n'
                '            printf \'{"object":"list","data":[{"id":"ornith-1.5-35b"}]}\\n\'\n'
                '        fi\n'
                '        exit 0\n'
                '    elif echo "$arg" | grep -q "3773"; then\n'
                '        if echo "$*" | grep -q "%{http_code}"; then\n'
                '            printf "T3 Code Server\\n200"\n'
                '        else\n'
                '            printf "T3 Code Server\\n"\n'
                '        fi\n'
                '        exit 0\n'
                '    fi\n'
                'done\n'
                'exit 1\n',
                encoding="utf-8",
            )
            mock_curl.chmod(0o755)

            mock_systemctl = mock_bin / "systemctl"
            mock_systemctl.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "--user" ] && [ "$2" = "is-active" ]; then\n'
                '    if [ "$3" = "opencode-server.service" ] || [ "$4" = "opencode-server.service" ]; then\n'
                '        echo "failed"\n'
                '        exit 1\n'
                '    fi\n'
                '    echo "active"\n'
                '    exit 0\n'
                'fi\n'
                'exit 0\n',
                encoding="utf-8",
            )
            mock_systemctl.chmod(0o755)

            env = {
                "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
            }

            start_time = time.time()
            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--healthcheck",
                "--non-interactive",
                env=env,
            )
            duration = time.time() - start_time
            self.assertNotEqual(proc.returncode, 0)
            self.assertLess(duration, 15.0, "Early failure should abort immediately, not wait 30s")
            self.assertIn("OpenCode server (opencode-server.service) status is failed; aborting wait.", proc.stdout)
            self.assertIn("OpenCode server failed healthcheck.", proc.stdout)
            self.assertIn("INSTALLATION INCOMPLETE: SERVICE HEALTHCHECK FAILED", proc.stderr)

    def test_sglang_venv_agent_harness_pth_linked(self):
        """Test that SGLang venv site-packages has agent_harness.pth created pointing to REPO_ROOT."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "user_home"
            sandbox.mkdir()
            stack_dir = sandbox / ".local" / "share" / "opencode-sglang-stack"
            sp_dir = stack_dir / "venv" / "lib" / "python3.12" / "site-packages"
            sp_dir.mkdir(parents=True)

            env = {
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
            }
            proc = self.run_installer("--target", "opencode", "--mode", "global", "--non-interactive", "--no-backends", env=env)
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            pth_file = sp_dir / "agent_harness.pth"
            self.assertTrue(pth_file.is_file(), f"Missing agent_harness.pth at {pth_file}")
            expected_root = resolve_true_repo_root(REPO_ROOT) or REPO_ROOT
            self.assertEqual(pth_file.read_text(encoding="utf-8").strip(), str(expected_root))

    def test_t3_code_serve_systemd_unit_definition(self):
        """Test Issue #15 & #24: t3-serve.service definition, ExecCondition, and structure."""
        svc_path = REPO_ROOT / "config" / "systemd" / "t3-serve.service"
        self.assertTrue(svc_path.is_file(), f"Missing unit file: {svc_path}")
        content = svc_path.read_text(encoding="utf-8")
        self.assertIn("EnvironmentFile=-%h/.config/opencode-backends/env", content)
        self.assertIn('Environment="HOME=%h"', content)
        self.assertIn('Environment="CLAUDE_CONFIG_DIR=%h/.claude"', content)
        self.assertIn('Environment="OPENCODE_CONFIG_DIR=%h/.config/opencode"', content)
        self.assertIn('Environment="GEMINI_HOME=%h/.gemini"', content)
        self.assertIn('Environment="GEMINI_CONFIG_DIR=%h/.gemini/config"', content)
        self.assertIn('Environment="T3_SERVE_HOST=0.0.0.0"', content)
        self.assertIn('Environment="T3_SERVE_PORT=3773"', content)
        self.assertIn('WorkingDirectory=%h', content)
        self.assertIn("ExecCondition=", content)
        self.assertIn("StartLimitIntervalSec=60", content)
        self.assertIn("StartLimitBurst=5", content)
        self.assertIn("t3", content)
        self.assertIn("serve", content)
        self.assertIn("3773", content)
        self.assertNotIn("http.server", content)
        self.assertNotIn("bunx", content)
        self.assertNotIn("npx", content)
        self.assertIn("WantedBy=default.target", content)

    def test_t3_code_serve_installer_flags_and_deployment(self):
        """Test Issue #15 & #24: install.sh --help documents T3 flags, and automatically deploys t3-serve.service by default."""
        proc_help = self.run_installer("--help")
        self.assertEqual(proc_help.returncode, 0)
        self.assertIn("--with-t3", proc_help.stdout)
        self.assertIn("--no-t3", proc_help.stdout)
        self.assertIn("--t3-workdir", proc_help.stdout)

        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "user_home"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"
            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
            }

            # Standard install by default (without explicit --with-t3) automatically provisions T3 serve
            proc_inst = self.run_installer("--target", "opencode", "--mode", "global", "--non-interactive", env=env)
            self.assertEqual(proc_inst.returncode, 0, f"Installer failed: {proc_inst.stderr}\n{proc_inst.stdout}")

            t3_unit = systemd_user_dir / "t3-serve.service"
            self.assertTrue(t3_unit.is_file(), f"Expected {t3_unit} to be deployed by default")
            self.assertIn("T3_SERVE_PORT=3773", t3_unit.read_text(encoding="utf-8"))
            self.assertIn("WorkingDirectory=%h", t3_unit.read_text(encoding="utf-8"))

            # Install with custom --t3-workdir
            custom_workspace = sandbox / "custom_workspace"
            custom_workspace.mkdir()
            proc_custom = self.run_installer(
                "--target", "opencode", "--mode", "global", "--non-interactive",
                "--t3-workdir", str(custom_workspace),
                env=env,
            )
            self.assertEqual(proc_custom.returncode, 0, f"Custom workdir installer failed: {proc_custom.stderr}\n{proc_custom.stdout}")
            self.assertIn(f"WorkingDirectory={custom_workspace}", t3_unit.read_text(encoding="utf-8"))

            env_file = sandbox / ".config" / "opencode-backends" / "env"
            self.assertTrue(env_file.is_file(), f"Expected {env_file} to exist")
            env_content = env_file.read_text(encoding="utf-8")
            self.assertIn("T3_SERVE_PORT=3773", env_content)
            self.assertIn("T3_SERVE_HOST=0.0.0.0", env_content)
            self.assertIn("OPENCODE_SERVER_PORT=4096", env_content)
            self.assertIn("OPENCODE_SERVER_HOST=0.0.0.0", env_content)

            # Verify installer summary output includes t3 pair instructions
            self.assertIn("t3 pair", proc_inst.stdout)
            self.assertIn("t3 pair --ttl 1h", proc_inst.stdout)

            # Verify manifest tracks it
            manifest_file = sandbox / ".orchestration" / "install_manifest.json"
            self.assertTrue(manifest_file.is_file())
            manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
            recorded_files = [f["path"] for f in manifest_data.get("files", [])]
            self.assertIn(str(t3_unit.resolve()), recorded_files)

            # Uninstall and verify removal
            proc_uninst = self.run_installer("--uninstall", "--mode", "global", "--non-interactive", env=env)
            self.assertEqual(proc_uninst.returncode, 0, f"Uninstall failed: {proc_uninst.stderr}\n{proc_uninst.stdout}")
            self.assertFalse(t3_unit.exists(), "t3-serve.service should be removed by uninstall")

            # Verify documentation mentions t3 pair and t3 pair --ttl 1h
            qs_doc = (REPO_ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
            readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
            remote_doc = (REPO_ROOT / "docs" / "remote_connections.md").read_text(encoding="utf-8")
            self.assertIn("t3 pair", qs_doc)
            self.assertIn("t3 pair --ttl 1h", qs_doc)
            self.assertIn("t3 pair", readme_doc)
            self.assertIn("t3 pair --ttl 1h", readme_doc)
            self.assertIn("t3 pair", remote_doc)
            self.assertIn("t3 pair --ttl 1h", remote_doc)

    def test_issue31_opencode_json_sglang_sync_and_model_selection(self):
        """Test Issue #31: sync_opencode_json syncs SGLang providers/models and updates active model."""
        from harness.installer.config_sync import sync_opencode_json

        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home"
            sandbox.mkdir()
            opencode_dir = sandbox / ".config" / "opencode"
            opencode_dir.mkdir(parents=True)
            opencode_json = opencode_dir / "opencode.json"

            # Create an outdated opencode.json missing local-sglang and qwen3.8-27b
            initial_data = {
                "$schema": "https://opencode.ai/config.json",
                "provider": {
                    "custom-provider": {
                        "name": "Custom Provider",
                        "options": {"apiKey": "custom-key"}
                    },
                    "ornith-local": {
                        "name": "Legacy Ornith",
                        "models": {
                            "legacy-model": {"name": "Legacy Model"}
                        }
                    }
                },
                "model": "anthropic/claude-3-7-sonnet"
            }
            opencode_json.write_text(json.dumps(initial_data, indent=2), encoding="utf-8")

            # 1. Sync with sglang_model="27b-nvfp4"
            synced = sync_opencode_json(
                opencode_json_path=opencode_json,
                repo_dir=REPO_ROOT,
                py_bin=sys.executable,
                orch_dir=sandbox / ".orchestration",
                opencode_dir=opencode_dir,
                sglang_model="27b-nvfp4",
            )

            # Assert custom provider is preserved, while duplicate ornith-local is pruned
            self.assertIn("custom-provider", synced["provider"])
            self.assertNotIn("ornith-local", synced["provider"])

            # Assert local-sglang was synced dynamically with canonical models only
            self.assertIn("local-sglang", synced["provider"])
            sglang_models = synced["provider"]["local-sglang"]["models"]
            self.assertEqual(set(sglang_models.keys()), {"qwen3.8-27b", "ornith-1.5-35b", "ornith-1.5-9b", "qwen4-35b-a3b"})

            # Assert clean, concise display names without prefix or parenthetical bloat
            self.assertEqual(sglang_models["qwen3.8-27b"]["name"], "Qwen3.8-27B-NVFP4")
            self.assertEqual(sglang_models["ornith-1.5-35b"]["name"], "ornith 1.5 35b")
            self.assertEqual(sglang_models["ornith-1.5-9b"]["name"], "ornith 1.5 9b")
            self.assertEqual(sglang_models["qwen4-35b-a3b"]["name"], "Qwen4-35B-A3B-NVFP4")
            self.assertNotIn("[SGLang", sglang_models["qwen3.8-27b"]["name"])

            # Assert primary model and role models updated to canonical local-sglang/qwen3.8-27b
            self.assertEqual(synced["model"], "local-sglang/qwen3.8-27b")
            for role in ("supreme-orchestrator", "team-orchestrator", "architect", "worker", "tester", "reviewer"):
                self.assertEqual(synced["agent"][role]["model"], "local-sglang/qwen3.8-27b")

            # 2. Sync again with sglang_model="ornith-35b"
            synced_ornith = sync_opencode_json(
                opencode_json_path=opencode_json,
                repo_dir=REPO_ROOT,
                py_bin=sys.executable,
                orch_dir=sandbox / ".orchestration",
                opencode_dir=opencode_dir,
                sglang_model="ornith-35b",
            )
            self.assertEqual(synced_ornith["model"], "local-sglang/ornith-1.5-35b")
            for role in ("supreme-orchestrator", "team-orchestrator", "architect", "worker", "tester", "reviewer"):
                self.assertEqual(synced_ornith["agent"][role]["model"], "local-sglang/ornith-1.5-35b")

            # 3. Sync without specifying sglang_model (preserving active canonical model)
            synced_default = sync_opencode_json(
                opencode_json_path=opencode_json,
                repo_dir=REPO_ROOT,
                py_bin=sys.executable,
                orch_dir=sandbox / ".orchestration",
                opencode_dir=opencode_dir,
            )
            self.assertEqual(synced_default["model"], "local-sglang/ornith-1.5-35b")

    def _sync_once(self, sandbox, sglang_model):
        """Helper: run sync_opencode_json against a fresh sandbox and return the synced dict."""
        from harness.installer.config_sync import sync_opencode_json
        opencode_dir = sandbox / ".config" / "opencode"
        opencode_dir.mkdir(parents=True, exist_ok=True)
        opencode_json = opencode_dir / "opencode.json"
        opencode_json.write_text(
            json.dumps(
                {
                    "$schema": "https://opencode.ai/config.json",
                    "provider": {},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return sync_opencode_json(
            opencode_json_path=opencode_json,
            repo_dir=REPO_ROOT,
            py_bin=sys.executable,
            orch_dir=sandbox / ".orchestration",
            opencode_dir=opencode_dir,
            sglang_model=sglang_model,
        )

    def test_issue43_qwen38_alias_and_designated_fallback_routing(self):
        """Test Issue #43 / #56: qwen3.8 alias routes to canonical qwen3.8-27b, leaves stay ornith-1.5-9b, and only canonical models are advertised."""
        heavy = ("supreme-orchestrator", "team-orchestrator", "architect", "worker", "tester", "reviewer")
        leaves = ("scout", "grunt", "summary", "compaction", "title")

        # 1. Clean `qwen3.8` alias routes heavy/workhorse roles to canonical local-sglang/qwen3.8-27b.
        with tempfile.TemporaryDirectory() as tmp:
            q = self._sync_once(Path(tmp) / "q", "qwen3.8")
            self.assertEqual(q["model"], "local-sglang/qwen3.8-27b")
            for role in heavy:
                self.assertEqual(q["agent"][role]["model"], "local-sglang/qwen3.8-27b", role)
            # Leaves and the small_model are NOT re-routed to the 27b-class qwen 3.8.
            for role in leaves:
                self.assertEqual(q["agent"][role]["model"], "local-sglang/ornith-1.5-9b", role)
            self.assertEqual(q["small_model"], "local-sglang/ornith-1.5-9b")
            # Only canonical served_model_names appear under local-sglang (no stale alias clutter).
            self.assertEqual(
                set(q["provider"]["local-sglang"]["models"].keys()),
                {"qwen3.8-27b", "ornith-1.5-35b", "ornith-1.5-9b", "qwen4-35b-a3b"},
            )

        # 2. qwen3.8-27b resolves to the same canonical target.
        with tempfile.TemporaryDirectory() as tmp:
            q2 = self._sync_once(Path(tmp) / "q2", "qwen3.8-27b")
            self.assertEqual(q2["model"], "local-sglang/qwen3.8-27b")
            for role in heavy:
                self.assertEqual(q2["agent"][role]["model"], "local-sglang/qwen3.8-27b", role)
            self.assertEqual(q2["agent"]["scout"]["model"], "local-sglang/ornith-1.5-9b")

        # 3. Default route (no --sglang-model) on a fresh config defaults to canonical ornith-1.5-35b.
        with tempfile.TemporaryDirectory() as tmp:
            d = self._sync_once(Path(tmp) / "d", None)
            self.assertEqual(d["model"], "local-sglang/ornith-1.5-35b")

        # 4. Explicit ornith-35b selection routes heavy/workhorse to ornith-1.5-35b.
        with tempfile.TemporaryDirectory() as tmp:
            o = self._sync_once(Path(tmp) / "o", "ornith-35b")
            self.assertEqual(o["model"], "local-sglang/ornith-1.5-35b")
            for role in heavy:
                self.assertEqual(o["agent"][role]["model"], "local-sglang/ornith-1.5-35b", role)
            self.assertEqual(o["agent"]["scout"]["model"], "local-sglang/ornith-1.5-9b")

    def test_issue91_qwen4_config_sync_and_variants(self):
        """Test Issue #91: Qwen4 selectors route to local-sglang/qwen4-35b-a3b and preserve native variants."""
        heavy = ("supreme-orchestrator", "team-orchestrator", "architect", "worker", "tester", "reviewer")
        leaves = ("scout", "grunt", "summary", "compaction", "title")

        for selector in ("qwen4", "qwen4-35b-a3b", "qwen4-fp8", "qwen4-bf16", "RadixArk/Qwen4-35B-A3B-NVFP4"):
            with tempfile.TemporaryDirectory() as tmp:
                q4 = self._sync_once(Path(tmp) / "q4", selector)
                self.assertEqual(q4["model"], "local-sglang/qwen4-35b-a3b", selector)
                for role in heavy:
                    self.assertEqual(q4["agent"][role]["model"], "local-sglang/qwen4-35b-a3b", (selector, role))
                for role in leaves:
                    self.assertEqual(q4["agent"][role]["model"], "local-sglang/ornith-1.5-9b", (selector, role))
                self.assertEqual(q4["small_model"], "local-sglang/ornith-1.5-9b")
                q4_entry = q4["provider"]["local-sglang"]["models"]["qwen4-35b-a3b"]
                self.assertEqual(set(q4_entry["variants"].keys()), {"xhigh", "high", "low", "off"})
                for vname, vcfg in q4_entry["variants"].items():
                    self.assertIn("reasoningEffort", vcfg)
                    self.assertNotIn("thinkingBudget", vcfg, vname)

        # Unknown model must still fall back to local-sglang/qwen3.8-27b
        with tempfile.TemporaryDirectory() as tmp:
            fb = self._sync_once(Path(tmp) / "fb", "totally-unknown-model")
            self.assertEqual(fb["model"], "local-sglang/qwen3.8-27b")

    def test_issue56_prunes_stale_models_and_migrates_legacy_refs(self):
        """Test Issue #56: sync_opencode_json prunes stale models on catalog changes and migrates legacy model strings."""
        from harness.installer.config_sync import sync_opencode_json
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "home"
            opencode_dir = sandbox / ".config" / "opencode"
            opencode_dir.mkdir(parents=True)
            opencode_json = opencode_dir / "opencode.json"
            opencode_json.write_text(
                json.dumps(
                    {
                        "$schema": "https://opencode.ai/config.json",
                        "provider": {
                            "custom-provider": {"name": "Custom", "models": {"m1": {"name": "M1"}}},
                            "ornith-local": {"name": "Ornith", "models": {"ornith-1.5-35b": {"name": "old"}}},
                            "local-sglang": {
                                "name": "Local SGLang",
                                "models": {
                                    "qwen-3.8-nvfp4": {"name": "stale"},
                                    "qwen-3.8-q6": {"name": "stale"},
                                    "qwen3.8": {"name": "stale"},
                                    "deleted-old-model": {"name": "removed"},
                                },
                            },
                        },
                        "model": "local-sglang/qwen-3.8-nvfp4",
                        "small_model": "ornith-local/ornith-1.5-9b",
                        "agent": {
                            "worker": {"model": "ornith-local/ornith-1.5-35b"},
                            "scout": {"model": "ornith-local/ornith-1.5-9b"},
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            synced = sync_opencode_json(
                opencode_json_path=opencode_json,
                repo_dir=REPO_ROOT,
                py_bin=sys.executable,
                orch_dir=sandbox / ".orchestration",
                opencode_dir=opencode_dir,
            )
            self.assertNotIn("ornith-local", synced["provider"])
            self.assertIn("custom-provider", synced["provider"])
            self.assertEqual(
                set(synced["provider"]["local-sglang"]["models"].keys()),
                {"qwen3.8-27b", "ornith-1.5-35b", "ornith-1.5-9b", "qwen4-35b-a3b"},
            )
            self.assertEqual(synced["model"], "local-sglang/qwen3.8-27b")
            self.assertEqual(synced["small_model"], "local-sglang/ornith-1.5-9b")
            self.assertEqual(synced["agent"]["worker"]["model"], "local-sglang/ornith-1.5-35b")
            self.assertEqual(synced["agent"]["scout"]["model"], "local-sglang/ornith-1.5-9b")

            # Also verify removing a model from models_catalog.json prunes it immediately
            mini_repo = Path(tmp) / "repo"
            (mini_repo / "config" / "models").mkdir(parents=True)
            (mini_repo / "config" / "opencode").mkdir(parents=True)
            shutil.copy(REPO_ROOT / "config" / "opencode" / "opencode.json", mini_repo / "config" / "opencode" / "opencode.json")
            catalog = json.loads((REPO_ROOT / "config" / "models" / "models_catalog.json").read_text(encoding="utf-8"))
            catalog.pop("sglang-qwen3.8-27b", None)
            (mini_repo / "config" / "models" / "models_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")

            resynced = sync_opencode_json(
                opencode_json_path=opencode_json,
                repo_dir=mini_repo,
                py_bin=sys.executable,
                orch_dir=sandbox / ".orchestration",
                opencode_dir=opencode_dir,
            )
            self.assertEqual(
                set(resynced["provider"]["local-sglang"]["models"].keys()),
                {"ornith-1.5-35b", "ornith-1.5-9b", "qwen4-35b-a3b"},
            )

    def test_issue37_t3_antigravity_provider_sync_and_workspace_entrypoints(self):
        """Test Issue #37: T3 Code Antigravity provider sync and workspace instruction entrypoints."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "user_home"
            sandbox.mkdir()
            mock_repo = Path(tmp_dir) / "project_repo"
            mock_repo.mkdir()

            # Pre-seed T3 Code provider directory in sandbox
            prov_dir = sandbox / ".t3" / "userdata" / "providers" / "antigravity" / "ac0a3dfd6dddb20962cecff6ee5fe65e19d3923be20e52c5ab52ff877f7e4c32"
            prov_dir.mkdir(parents=True)

            env = {
                "USER_HOME": str(sandbox),
                "HOME": str(sandbox),
                "OPENCODE_SERVER_PASSWORD": "",
            }

            # Run global install for agy
            proc_global = self.run_installer("--target", "agy", "--mode", "global", "--non-interactive", env=env)
            self.assertEqual(proc_global.returncode, 0, f"Installer failed: {proc_global.stderr}\n{proc_global.stdout}")

            # Verify T3 Antigravity provider sandbox is synced
            self.assertTrue((prov_dir / "GEMINI.md").is_symlink())
            self.assertTrue((prov_dir / "AGENTS.md").is_symlink())
            self.assertTrue((prov_dir / "config" / "rules").is_symlink())
            self.assertTrue((prov_dir / "config" / "plugins").is_symlink())
            self.assertTrue((prov_dir / "config" / "mcp_config.json").is_symlink())
            self.assertTrue((prov_dir / "config" / "skills").is_symlink())

            # Run local install into mock_repo
            proc_local = self.run_installer("--target", "all", "--mode", "local", str(mock_repo), "--non-interactive", env=env)
            self.assertEqual(proc_local.returncode, 0, f"Local install failed: {proc_local.stderr}\n{proc_local.stdout}")

            # Verify workspace entrypoints exist
            self.assertTrue((mock_repo / "AGENTS.md").is_symlink())
            self.assertTrue((mock_repo / "GEMINI.md").is_symlink())
            self.assertTrue((mock_repo / "CLAUDE.md").is_symlink())

    def test_issue48_rtx5090_ornith_context_preservation_and_qwen_mamba_args(self):
        """Test Issue #48: Selecting qwen3.8 on rtx-5090 preserves Ornith 256k context and configures Qwen Mamba cache size."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "user_home"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"

            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
            }

            proc_inst = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--override-gpu", "rtx-5090",
                "--sglang-model", "qwen3.8",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc_inst.returncode, 0, f"Installer failed: {proc_inst.stderr}\n{proc_inst.stdout}")

            # 1. Ornith service must preserve 256k (262144) context on RTX 5090 even when qwen3.8 was selected
            ornith_unit = systemd_user_dir / "sglang-ornith-1.5-35b.service"
            self.assertTrue(ornith_unit.is_file())
            ornith_content = ornith_unit.read_text(encoding="utf-8")
            self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=262144"', ornith_content)

            # 2. Qwen 27B service must have 262144 context on RTX 5090 and adaptive SGLANG_27B_MAMBA_ARGS (no 4.59 ratio starvation)
            qwen_unit = systemd_user_dir / "sglang-qwen3.8-27b.service"
            self.assertTrue(qwen_unit.is_file())
            qwen_content = qwen_unit.read_text(encoding="utf-8")
            self.assertIn('Environment="SGLANG_27B_CONTEXT_LENGTH=262144"', qwen_content)
            self.assertIn('Environment="SGLANG_27B_MAMBA_ARGS="', qwen_content)
            self.assertIn("$SGLANG_27B_MAMBA_ARGS", qwen_content)
            self.assertNotIn("--mamba-full-memory-ratio 4.59", qwen_content)

    def test_issue49_adaptive_hardware_sizing_and_cpu_offload(self):
        """Test Issue #49: Adaptive per-model GPU/RAM sizing, context scaling, and CPU offload in install.sh."""
        # 1. RTX 5090 (32 GB VRAM): 100% in VRAM (empty offload args) for both Ornith 35B (256k) and Qwen 27B (256k)
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home_5090"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"
            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
            }
            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--override-gpu", "rtx-5090",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            ornith_content = (systemd_user_dir / "sglang-ornith-1.5-35b.service").read_text(encoding="utf-8")
            qwen_content = (systemd_user_dir / "sglang-qwen3.8-27b.service").read_text(encoding="utf-8")
            ornith9b_content = (systemd_user_dir / "sglang-ornith-1.5-9b.service").read_text(encoding="utf-8")
            self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=262144"', ornith_content)
            self.assertIn('Environment="SGLANG_CPU_OFFLOAD_ARGS="', ornith_content)
            self.assertIn("$SGLANG_CPU_OFFLOAD_ARGS", ornith_content)
            self.assertIn('Environment="SGLANG_27B_CONTEXT_LENGTH=262144"', qwen_content)
            self.assertIn('Environment="SGLANG_27B_CPU_OFFLOAD_ARGS="', qwen_content)
            self.assertIn("$SGLANG_27B_CPU_OFFLOAD_ARGS", qwen_content)
            self.assertIn('Environment="SGLANG_9B_CONTEXT_LENGTH=262144"', ornith9b_content)
            self.assertIn('Environment="SGLANG_9B_CPU_OFFLOAD_ARGS="', ornith9b_content)

        # 2. RTX 4090 (24 GB VRAM, host RAM >= 32 GB): Ornith 35B at 64k pure-GPU, Qwen 27B at 64k with 6 GB CPU offload
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home_4090"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"
            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
            }
            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--override-gpu", "rtx-4090",
                "--sglang-model", "qwen3.8",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            ornith_content = (systemd_user_dir / "sglang-ornith-1.5-35b.service").read_text(encoding="utf-8")
            qwen_content = (systemd_user_dir / "sglang-qwen3.8-27b.service").read_text(encoding="utf-8")
            self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=65536"', ornith_content)
            self.assertIn('Environment="SGLANG_CPU_OFFLOAD_ARGS="', ornith_content)
            self.assertIn('Environment="SGLANG_27B_CONTEXT_LENGTH=65536"', qwen_content)
            self.assertIn('Environment="SGLANG_27B_CPU_OFFLOAD_ARGS=--cpu-offload-gb 6"', qwen_content)

            env_content = (sandbox / ".config" / "opencode-backends" / "env").read_text(encoding="utf-8")
            self.assertIn('SGLANG_27B_CPU_OFFLOAD_ARGS="--cpu-offload-gb 6"', env_content)
            self.assertIn("PROBED_CPU_OFFLOAD_GB=6", env_content)

        # 3. RTX 4090 with TARGET_CONTEXT=262144: Ornith 35B enables 8 GB CPU offload for 256k context
        with tempfile.TemporaryDirectory() as tmp_dir:
            sandbox = Path(tmp_dir) / "home_4090_256k"
            sandbox.mkdir()
            systemd_user_dir = sandbox / ".config" / "systemd" / "user"
            env = {
                "USER_HOME": str(sandbox),
                "SYSTEMD_USER_DIR": str(systemd_user_dir),
                "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
                "TARGET_CONTEXT": "262144",
            }
            proc = self.run_installer(
                "--target", "opencode",
                "--mode", "global",
                "--override-gpu", "rtx-4090",
                "--non-interactive",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed: {proc.stderr}\n{proc.stdout}")

            ornith_content = (systemd_user_dir / "sglang-ornith-1.5-35b.service").read_text(encoding="utf-8")
            self.assertIn('Environment="SGLANG_CONTEXT_LENGTH=262144"', ornith_content)
            self.assertIn('Environment="SGLANG_CPU_OFFLOAD_ARGS=--cpu-offload-gb 8"', ornith_content)

        # 4. RTX 4080 (16 GB VRAM) and RTX 4070 (12 GB VRAM) profiles
        for gpu_override, expected_ctx, expected_offload in [
            ("rtx-4080", "32768", "14"),
            ("rtx-4070", "16384", "16"),
        ]:
            with tempfile.TemporaryDirectory() as tmp_dir:
                sandbox = Path(tmp_dir) / f"home_{gpu_override}"
                sandbox.mkdir()
                systemd_user_dir = sandbox / ".config" / "systemd" / "user"
                env = {
                    "USER_HOME": str(sandbox),
                    "SYSTEMD_USER_DIR": str(systemd_user_dir),
                    "BACKEND_DIR": str(sandbox / ".config" / "opencode-backends"),
                    "OPENCODE_HOME_DIR": str(sandbox / ".config" / "opencode"),
                }
                proc = self.run_installer(
                    "--target", "opencode",
                    "--mode", "global",
                    "--override-gpu", gpu_override,
                    "--non-interactive",
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, f"Installer failed for {gpu_override}: {proc.stderr}\n{proc.stdout}")

                ornith_content = (systemd_user_dir / "sglang-ornith-1.5-35b.service").read_text(encoding="utf-8")
                qwen_content = (systemd_user_dir / "sglang-qwen3.8-27b.service").read_text(encoding="utf-8")
                self.assertIn(f'Environment="SGLANG_CONTEXT_LENGTH={expected_ctx}"', ornith_content)
                self.assertIn(f'Environment="SGLANG_CPU_OFFLOAD_ARGS=--cpu-offload-gb {expected_offload}"', ornith_content)
                self.assertIn(f'Environment="SGLANG_27B_CONTEXT_LENGTH={expected_ctx}"', qwen_content)
                self.assertIn(f'Environment="SGLANG_27B_CPU_OFFLOAD_ARGS=--cpu-offload-gb {expected_offload}"', qwen_content)

    def test_issue54_per_unit_systemctl_disable_loop(self):
        """Test Issue #54: install.sh loops per unit rather than passing multiple units to systemctl --user disable --now."""
        import re

        install_text = INSTALL_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("for _legacy_u in", install_text)
        joined = re.sub(r"\\\n\s*", " ", install_text)
        disable_lines = [line for line in joined.splitlines() if "systemctl --user disable --now" in line]
        self.assertGreater(len(disable_lines), 0)
        for line in disable_lines:
            after = line.split("disable --now", 1)[1]
            after = re.split(r"[|;&>]|2>/dev/null", after)[0].strip()
            args = [a for a in after.split() if a]
            self.assertEqual(
                len(args),
                1,
                f"Expected single unit per systemctl --user disable --now call, got {args}: {line.strip()}",
            )


if __name__ == "__main__":
    unittest.main()


