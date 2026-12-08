"""VCS Git operations provider with bounded timeouts and non-interactive safety."""

import os
import subprocess
import structlog

logger = structlog.get_logger(__name__)

GIT_CLONE_TIMEOUT_SECONDS = int(os.environ.get("GIT_CLONE_TIMEOUT_SECONDS", "60"))


class GitProvider:
    """Handles Git version control operations safely without interactive prompts or hangs."""

    def clone(self, repo_url: str, local_path: str, branch: str = None) -> None:
        """Clones a repository into a local path with explicit timeout."""
        if not repo_url.startswith("http"):
            return

        logger.info("vcs.git_provider.cloning", url=repo_url, path=local_path, timeout=GIT_CLONE_TIMEOUT_SECONDS)
        clone_cmd = ["git", "clone", "--depth", "1"]
        if branch:
            clone_cmd.extend(["--branch", branch])
        clone_cmd.extend([repo_url, local_path])

        git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

        try:
            subprocess.run(
                clone_cmd,
                check=True,
                capture_output=True,
                timeout=GIT_CLONE_TIMEOUT_SECONDS,
                env=git_env,
            )
        except subprocess.CalledProcessError as e:
            stderr_str = e.stderr.decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else str(e.stderr)
            if branch and "Remote branch" in stderr_str:
                fallback_cmd = ["git", "clone", "--depth", "1", repo_url, local_path]
                subprocess.run(
                    fallback_cmd,
                    check=True,
                    capture_output=True,
                    timeout=GIT_CLONE_TIMEOUT_SECONDS,
                    env=git_env,
                )
            else:
                raise e
