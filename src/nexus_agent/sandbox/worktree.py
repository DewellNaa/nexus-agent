"""Ephemeral Git Worktree sandbox and automated Merge Gate (inspired by Bernstein)."""

from __future__ import annotations

import asyncio
import os
import re
import shutil

from pydantic import BaseModel, Field

from nexus_agent.guardrails.safety import PreFlightScanner


class MergeGateResult(BaseModel):
    """Structured outcome of running quality gates and merging an isolated worktree."""

    task_id: str
    branch: str
    worktree_path: str
    gate_passed: bool
    merged: bool
    commit_sha: str | None = None
    gate_logs: list[str] = Field(default_factory=list)
    diff_stat: str = ""
    summary: str = ""


class GitWorktreeSandbox:
    """Provides isolated Git worktrees per task with serialized test-gated merges."""

    def __init__(
        self,
        repo_dir: str,
        worktree_root: str | None = None,
        scanner: PreFlightScanner | None = None,
        git_user_name: str = "NexusAgent Sandbox",
        git_user_email: str = "nexus-agent@local.dev",
    ) -> None:
        self.repo_dir = os.path.abspath(repo_dir)
        self.worktree_root = os.path.abspath(
            worktree_root or os.path.join(self.repo_dir, ".nexus_worktrees")
        )
        self.scanner = scanner or PreFlightScanner()
        self.git_user_name = git_user_name
        self.git_user_email = git_user_email
        self._merge_lock = asyncio.Lock()
        self._active_worktrees: dict[str, tuple[str, str, str]] = {}

    @staticmethod
    def _sanitize_name(task_id: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", task_id).strip("-")
        return cleaned or "task"

    async def _run_git(self, *args: str, cwd: str | None = None) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd or self.repo_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out_b, err_b = await proc.communicate()
        return (
            proc.returncode or 0,
            out_b.decode("utf-8", errors="replace").strip(),
            err_b.decode("utf-8", errors="replace").strip(),
        )

    async def _resolve_base_ref(self) -> str:
        code, branch, err = await self._run_git("rev-parse", "--abbrev-ref", "HEAD")
        if code != 0:
            raise RuntimeError(f"Not a valid git repository at '{self.repo_dir}': {err}")
        if branch == "HEAD":
            _, sha, _ = await self._run_git("rev-parse", "HEAD")
            return sha
        return branch

    async def prepare(self, task_id: str) -> str:
        """Create an isolated worktree and branch for ``task_id``."""
        safe = self._sanitize_name(task_id)
        branch = f"nexus/{safe}"
        wt_path = os.path.join(self.worktree_root, safe)

        base_ref = await self._resolve_base_ref()
        await self.cleanup(task_id, delete_branch=True)
        os.makedirs(self.worktree_root, exist_ok=True)

        code, _, err = await self._run_git("worktree", "add", "-b", branch, wt_path, base_ref)
        if code != 0:
            raise RuntimeError(f"Failed to create git worktree for '{task_id}': {err}")

        self._active_worktrees[task_id] = (wt_path, branch, base_ref)
        return wt_path

    async def run_gate(
        self,
        worktree_path: str,
        verify_commands: list[str] | None = None,
    ) -> tuple[bool, list[str]]:
        """Execute Merge Gate verification commands inside the isolated worktree."""
        if not verify_commands:
            return True, ["No gate commands configured; gate passed."]

        logs: list[str] = []
        for cmd in verify_commands:
            self.scanner.scan_command(cmd)
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=worktree_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out_b, _ = await proc.communicate()
            output = out_b.decode("utf-8", errors="replace").strip()
            rc = proc.returncode or 0
            logs.append(f"$ {cmd} (exit={rc})\n{output}".strip())
            if rc != 0:
                return False, logs
        return True, logs

    async def merge_back(
        self,
        task_id: str,
        commit_message: str | None = None,
        verify_commands: list[str] | None = None,
        auto_merge: bool = True,
    ) -> MergeGateResult:
        """Commit dirty worktree changes, verify gates, and optionally merge into base branch."""
        meta = self._active_worktrees.get(task_id)
        if not meta:
            raise ValueError(f"No active worktree tracked for task '{task_id}'")
        wt_path, branch, base_ref = meta

        # Commit changes produced inside the isolated worktree
        _, status_out, _ = await self._run_git("status", "--porcelain", cwd=wt_path)
        if status_out:
            await self._run_git("add", "-A", cwd=wt_path)
            msg = commit_message or f"nexus-agent: task {task_id} changes"
            code, _, err = await self._run_git(
                "-c",
                f"user.name={self.git_user_name}",
                "-c",
                f"user.email={self.git_user_email}",
                "commit",
                "-m",
                msg,
                cwd=wt_path,
            )
            if code != 0:
                return MergeGateResult(
                    task_id=task_id,
                    branch=branch,
                    worktree_path=wt_path,
                    gate_passed=False,
                    merged=False,
                    summary=f"Failed to commit worktree changes: {err}",
                )

        _, diff_stat, _ = await self._run_git("diff", "--stat", f"{base_ref}..{branch}")

        # Execute Merge Gate checks BEFORE acquiring merge lock / touching base repo
        gate_ok, gate_logs = await self.run_gate(wt_path, verify_commands)
        if not gate_ok:
            return MergeGateResult(
                task_id=task_id,
                branch=branch,
                worktree_path=wt_path,
                gate_passed=False,
                merged=False,
                gate_logs=gate_logs,
                diff_stat=diff_stat,
                summary="Merge Gate verification failed; changes kept out of main branch.",
            )

        if not auto_merge:
            return MergeGateResult(
                task_id=task_id,
                branch=branch,
                worktree_path=wt_path,
                gate_passed=True,
                merged=False,
                gate_logs=gate_logs,
                diff_stat=diff_stat,
                summary="Gate evaluated (auto_merge disabled); branch retained for review.",
            )

        _, ahead_str, _ = await self._run_git("rev-list", "--count", f"{base_ref}..{branch}")
        if not ahead_str.isdigit() or int(ahead_str) == 0:
            return MergeGateResult(
                task_id=task_id,
                branch=branch,
                worktree_path=wt_path,
                gate_passed=True,
                merged=True,
                gate_logs=gate_logs,
                diff_stat=diff_stat,
                summary="No repository diff detected; nothing to merge.",
            )

        async with self._merge_lock:
            code, _, err = await self._run_git(
                "-c",
                f"user.name={self.git_user_name}",
                "-c",
                f"user.email={self.git_user_email}",
                "merge",
                "--no-ff",
                branch,
                "-m",
                commit_message or f"Merge isolated task '{task_id}' ({branch})",
            )
            if code != 0:
                await self._run_git("merge", "--abort")
                return MergeGateResult(
                    task_id=task_id,
                    branch=branch,
                    worktree_path=wt_path,
                    gate_passed=True,
                    merged=False,
                    gate_logs=gate_logs,
                    diff_stat=diff_stat,
                    summary=f"Merge conflict while integrating '{branch}'; aborted cleanly: {err}",
                )
            _, head_sha, _ = await self._run_git("rev-parse", "HEAD")

        return MergeGateResult(
            task_id=task_id,
            branch=branch,
            worktree_path=wt_path,
            gate_passed=True,
            merged=True,
            commit_sha=head_sha,
            gate_logs=gate_logs,
            diff_stat=diff_stat,
            summary=f"Gate passed and merged '{branch}' cleanly at {head_sha[:8]}.",
        )

    async def cleanup(self, task_id: str, delete_branch: bool = True) -> None:
        """Remove worktree directory and optionally delete its temporary branch."""
        meta = self._active_worktrees.pop(task_id, None)
        safe = self._sanitize_name(task_id)
        branch = meta[1] if meta else f"nexus/{safe}"
        wt_path = meta[0] if meta else os.path.join(self.worktree_root, safe)

        if os.path.exists(wt_path):
            await self._run_git("worktree", "remove", "--force", wt_path)
            if os.path.exists(wt_path):
                shutil.rmtree(wt_path, ignore_errors=True)
        await self._run_git("worktree", "prune")
        if delete_branch:
            await self._run_git("branch", "-D", branch)
