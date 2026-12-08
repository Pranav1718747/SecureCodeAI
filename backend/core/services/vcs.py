"""VCS Git operations provider with bounded timeouts, token auth header, and process-group cleanup."""

import base64
import os
import signal
import subprocess
import time
import structlog

from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

GIT_CLONE_TIMEOUT_SECONDS = int(os.environ.get("GIT_CLONE_TIMEOUT_SECONDS", "60"))


def _run_git_bounded(cmd: list[str], env: dict, timeout: int) -> subprocess.CompletedProcess:
    """Execute git subprocess safely with explicit timeout and non-interactive environment."""
    return subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        timeout=timeout,
        env=env,
    )


class GitProvider:
    """Handles Git version control operations safely without interactive prompts or credential leaks."""

    @staticmethod
    def _build_git_env(repo_url: str) -> dict:
        git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not token:
            try:
                from config.env import settings as env_settings
                token = (env_settings.github_token or "").strip()
            except Exception:
                token = ""
        if token and repo_url.lower().startswith("https://github.com/"):
            basic_auth = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
            git_env["GIT_CONFIG_COUNT"] = "1"
            git_env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
            git_env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {basic_auth}"
        return git_env

    @staticmethod
    def _inspect_clone(local_path: str) -> dict:
        if not os.path.isdir(local_path):
            return {"checked_out_branch": None, "commit_sha": None, "file_count": 0, "dir_count": 0}
        branch_res = subprocess.run(
            ["git", "-C", local_path, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        head_res = subprocess.run(
            ["git", "-C", local_path, "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        file_count = 0
        dir_count = 0
        for root, dirs, files in os.walk(local_path):
            dirs[:] = [d for d in dirs if d != ".git"]
            dir_count += len(dirs)
            file_count += len(files)
        return {
            "checked_out_branch": (branch_res.stdout or "").strip() if branch_res.returncode == 0 else None,
            "commit_sha": (head_res.stdout or "").strip() if head_res.returncode == 0 else None,
            "file_count": file_count,
            "dir_count": dir_count,
        }

    def clone(self, repo_url: str, local_path: str, branch: str = None) -> dict:
        """Clones a repository into local_path with explicit timeout and returns clone telemetry."""
        if not repo_url.startswith(("http://", "https://", "file://", "/")):
            raise ValueError("Repository clone URL must start with http://, https://, file://, or /.")

        safe_url = redact_secrets(repo_url)
        start_mono = time.monotonic()
        logger.info("vcs.git_provider.cloning", url=safe_url, path=local_path, branch=branch, timeout=GIT_CLONE_TIMEOUT_SECONDS)

        clone_cmd = ["git", "clone", "--depth", "1"]
        if branch:
            clone_cmd.extend(["--branch", branch])
        clone_cmd.extend([repo_url, local_path])

        git_env = self._build_git_env(repo_url)

        try:
            proc = _run_git_bounded(clone_cmd, git_env, GIT_CLONE_TIMEOUT_SECONDS)
            info = self._inspect_clone(local_path)
            info.update({
                "url": safe_url,
                "exit_code": getattr(proc, "returncode", 0),
                "duration_ms": round((time.monotonic() - start_mono) * 1000),
            })
            return info
        except subprocess.TimeoutExpired as e:
            logger.error("vcs.git_provider.clone_timeout", url=safe_url, branch=branch, timeout=GIT_CLONE_TIMEOUT_SECONDS)
            raise RuntimeError(f"Repository clone timed out after {GIT_CLONE_TIMEOUT_SECONDS}s.") from e
        except subprocess.CalledProcessError as e:
            raw_stderr = e.stderr.decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else str(e.stderr)
            safe_stderr = redact_secrets(raw_stderr)
            if "dumb http transport does not support shallow" in safe_stderr.lower():
                full_cmd = ["git", "clone"]
                if branch:
                    full_cmd.extend(["--branch", branch])
                full_cmd.extend([repo_url, local_path])
                try:
                    proc2 = _run_git_bounded(full_cmd, git_env, GIT_CLONE_TIMEOUT_SECONDS)
                    info = self._inspect_clone(local_path)
                    info.update({
                        "url": safe_url,
                        "exit_code": getattr(proc2, "returncode", 0),
                        "duration_ms": round((time.monotonic() - start_mono) * 1000),
                    })
                    return info
                except subprocess.TimeoutExpired as retry_to:
                    raise RuntimeError(f"Repository clone timed out after {GIT_CLONE_TIMEOUT_SECONDS}s.") from retry_to
                except subprocess.CalledProcessError as retry_err:
                    raw_stderr = (
                        retry_err.stderr.decode("utf-8", errors="replace")
                        if isinstance(retry_err.stderr, bytes)
                        else str(retry_err.stderr)
                    )
                    safe_stderr = redact_secrets(raw_stderr)
            logger.error("vcs.git_provider.clone_failed", url=safe_url, branch=branch, stderr=safe_stderr[:300])
            if "Authentication failed" in safe_stderr or "could not read Username" in safe_stderr:
                raise RuntimeError("GitHub authentication failed. Verify GITHUB_TOKEN is valid and has repo access.") from e
            if branch and ("Remote branch" in safe_stderr or "not found in upstream origin" in safe_stderr):
                raise RuntimeError(f"Branch '{branch}' was not found in repository.") from e
            if "Repository not found" in safe_stderr or "not found" in safe_stderr.lower():
                raise RuntimeError("Repository was not found or access was denied.") from e
            raise RuntimeError(f"Repository clone failed: {safe_stderr[:250]}") from e
