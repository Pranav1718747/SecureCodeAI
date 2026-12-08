"""VCS Git operations provider with bounded timeouts, token auth header, and non-interactive safety."""

import base64
import os
import subprocess
import structlog

from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

GIT_CLONE_TIMEOUT_SECONDS = int(os.environ.get("GIT_CLONE_TIMEOUT_SECONDS", "60"))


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

    def clone(self, repo_url: str, local_path: str, branch: str = None) -> None:
        """Clones a repository into a local path with explicit timeout and safe token auth."""
        if not repo_url.startswith(("http://", "https://")):
            raise ValueError("Repository clone URL must start with http:// or https://.")

        safe_url = redact_secrets(repo_url)
        logger.info("vcs.git_provider.cloning", url=safe_url, path=local_path, branch=branch, timeout=GIT_CLONE_TIMEOUT_SECONDS)
        clone_cmd = ["git", "clone", "--depth", "1"]
        if branch:
            clone_cmd.extend(["--branch", branch])
        clone_cmd.extend([repo_url, local_path])

        git_env = self._build_git_env(repo_url)

        try:
            subprocess.run(
                clone_cmd,
                check=True,
                capture_output=True,
                timeout=GIT_CLONE_TIMEOUT_SECONDS,
                env=git_env,
            )
        except subprocess.CalledProcessError as e:
            raw_stderr = e.stderr.decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else str(e.stderr)
            safe_stderr = redact_secrets(raw_stderr)
            if "dumb http transport does not support shallow" in safe_stderr.lower():
                full_cmd = ["git", "clone"]
                if branch:
                    full_cmd.extend(["--branch", branch])
                full_cmd.extend([repo_url, local_path])
                try:
                    subprocess.run(
                        full_cmd,
                        check=True,
                        capture_output=True,
                        timeout=GIT_CLONE_TIMEOUT_SECONDS,
                        env=git_env,
                    )
                    return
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
