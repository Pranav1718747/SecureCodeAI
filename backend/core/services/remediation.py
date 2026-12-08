"""Git remediation, PR preview, and push pipeline services."""

import os
import shutil
import subprocess
import tempfile
import time
import logging
from dataclasses import dataclass
from typing import List, Dict, Optional, Tuple
import requests
from ai.utils.redaction import redact_secrets
from core.models import Patch, Vulnerability


def get_pr_logger(scan_id: str) -> logging.Logger:
    log_dir = os.path.join(os.getcwd(), 'logs', 'pr')
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"{scan_id}.log")
    
    logger = logging.getLogger(f"pr_logger_{scan_id}")
    logger.setLevel(logging.DEBUG)
    
    if not logger.handlers:
        fh = logging.FileHandler(log_file)
        fh.setLevel(logging.DEBUG)
        formatter = logging.Formatter('%(asctime)s - [%(levelname)s] - %(message)s')
        fh.setFormatter(formatter)
        logger.addHandler(fh)
        
    return logger


@dataclass
class GitCommandResult:
    command: str
    stdout: str
    stderr: str
    exit_code: int
    duration_ms: int


class GitCommandError(Exception):
    def __init__(
        self,
        stage: str,
        result: GitCommandResult,
        category: str,
        reason: str,
        human_message: str,
        possible_fixes: List[str],
        error_code: str = "GIT_OPERATION_FAILED",
        retryable: bool = True,
    ):
        self.stage = stage
        self.result = result
        self.category = category
        self.reason = reason
        self.human_message = human_message
        self.possible_fixes = possible_fixes
        self.error_code = error_code
        self.retryable = retryable
        super().__init__(self.human_message)


def analyze_git_error(stage: str, result: GitCommandResult) -> GitCommandError:
    stderr_lower = (result.stderr or "").lower()
    command_str = redact_secrets(result.command or "")

    category = "Git Operation Failed"
    reason = redact_secrets(result.stderr)[:250] or "Git command failed."
    human_message = f"Git {stage} failed: {reason}"
    possible_fixes = ["Check logs for details.", "Verify repository access."]
    error_code = {
        "git_clone": "GIT_CLONE_FAILED",
        "git_checkout": "GIT_CHECKOUT_FAILED",
        "git_diff": "GIT_DIFF_FAILED",
        "apply_patch": "PATCH_APPLY_FAILED",
    }.get(stage, "GIT_OPERATION_FAILED")
    retryable = True

    if "permission denied" in stderr_lower or "authentication failed" in stderr_lower or "could not read username" in stderr_lower or "403" in stderr_lower:
        category = "Authentication Failed"
        error_code = "GITHUB_AUTH_FAILED"
        retryable = False
        if "publickey" in stderr_lower:
            reason = "SSH Permission denied (publickey)."
            human_message = "GitHub rejected the operation because your SSH key is not authorized."
            possible_fixes = ["Configure HTTPS with GITHUB_TOKEN or authorize your SSH key."]
        else:
            reason = "GitHub authentication failed or token lacks repository permissions."
            human_message = "GitHub rejected authentication. Verify GITHUB_TOKEN is valid and has repo permissions."
            possible_fixes = ["Configure GITHUB_TOKEN environment variable.", "Verify token has 'repo' scope."]

    elif "not found" in stderr_lower and ("repository" in stderr_lower or "404" in stderr_lower):
        category = "Repository Not Found"
        error_code = "REPOSITORY_NOT_FOUND"
        retryable = False
        reason = "Repository not found on GitHub."
        human_message = "The specified repository could not be found or is inaccessible."
        possible_fixes = ["Verify repository full_name and GITHUB_TOKEN access."]

    elif ("pathspec" in stderr_lower and "did not match" in stderr_lower) or ("remote branch" in stderr_lower and "not found" in stderr_lower):
        category = "Branch Not Found"
        error_code = "BRANCH_NOT_FOUND"
        retryable = False
        reason = "Target branch does not exist."
        human_message = "The configured repository branch could not be found."
        possible_fixes = ["Verify the repository default branch exists."]

    elif "bad object" in stderr_lower or "unknown revision" in stderr_lower:
        category = "Commit Not Found"
        error_code = "COMMIT_NOT_FOUND"
        retryable = False
        reason = "Target commit SHA not found."
        human_message = "The target commit could not be found in the repository."
        possible_fixes = ["Trigger a fresh scan on the latest commit."]

    elif "patch does not apply" in stderr_lower or "corrupt patch" in stderr_lower or "merge conflict" in stderr_lower or "conflict" in stderr_lower:
        category = "Patch Apply Failed"
        error_code = "PATCH_APPLY_FAILED"
        retryable = False
        reason = "Patch does not cleanly apply to target file."
        human_message = "The generated patch conflicts with the current repository file."
        possible_fixes = ["Regenerate the patch against the latest branch."]

    elif "nothing to commit" in stderr_lower:
        category = "Nothing To Commit"
        error_code = "PATCH_INVALID"
        retryable = False
        reason = "No changes detected after applying patch."
        human_message = "No file modifications were produced by the patch."
        possible_fixes = ["Verify the patch modifies the vulnerable code."]

    elif "could not resolve host" in stderr_lower or "timed out" in stderr_lower:
        category = "Network Error"
        error_code = "GIT_CLONE_FAILED" if stage == "git_clone" else "GIT_OPERATION_FAILED"
        retryable = True
        reason = "Network or DNS timeout contacting GitHub."
        human_message = "Failed to connect to GitHub due to a network timeout."
        possible_fixes = ["Retry the request.", "Verify outbound network connectivity."]
    
    elif "fetch first" in stderr_lower or "non-fast-forward" in stderr_lower:
        category = "Git State Errors"
        reason = "Remote branch has newer commits."
        human_message = "Push was rejected because the remote branch has commits not present locally."
        possible_fixes = ["Pull latest changes before pushing.", "Delete the remote branch if stale."]

    return GitCommandError(
        stage=stage,
        result=result,
        category=category,
        reason=reason,
        human_message=human_message,
        possible_fixes=possible_fixes,
        error_code=error_code,
        retryable=retryable,
    )


class GitService:
    @staticmethod
    def _run_git_cmd(workspace_path: str, cmd: List[str], stage: str, logger: logging.Logger, timeout: int = 60) -> GitCommandResult:
        start_time = time.time()
        full_cmd = ['git'] + cmd
        safe_cmd_str = redact_secrets(" ".join(full_cmd))

        logger.info(f"[{stage}] Executing: {safe_cmd_str}")
        git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

        try:
            result = subprocess.run(
                full_cmd,
                cwd=workspace_path,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=git_env,
            )
            duration_ms = int((time.time() - start_time) * 1000)

            command_result = GitCommandResult(
                command=safe_cmd_str,
                stdout=redact_secrets(result.stdout.strip()),
                stderr=redact_secrets(result.stderr.strip()),
                exit_code=result.returncode,
                duration_ms=duration_ms
            )

            logger.debug(f"[{stage}] Exit Code: {result.returncode} in {duration_ms}ms")
            if result.returncode != 0:
                logger.error(f"[{stage}] Command failed (exit {result.returncode}): {command_result.stderr[:250]}")
                raise analyze_git_error(stage, command_result)

            return command_result

        except subprocess.TimeoutExpired as e:
            duration_ms = int((time.time() - start_time) * 1000)
            failed_result = GitCommandResult(safe_cmd_str, "", f"Git command timed out after {timeout}s", 124, duration_ms)
            logger.error(f"[{stage}] Command timed out.")
            raise analyze_git_error(stage, failed_result)
        except Exception as e:
            if isinstance(e, GitCommandError):
                raise e
            duration_ms = int((time.time() - start_time) * 1000)
            failed_result = GitCommandResult(safe_cmd_str, "", redact_secrets(str(e)), -1, duration_ms)
            logger.error(f"[{stage}] Command exception: {failed_result.stderr}")
            raise analyze_git_error(stage, failed_result)

    @classmethod
    def push_branch(cls, workspace_path: str, branch_name: str, default_branch: str, logger: logging.Logger) -> str:
        stage = "git_push"
        from config.env import settings
        token = settings.github_token
        
        try:
            remote_url_res = cls._run_git_cmd(workspace_path, ['config', '--get', 'remote.origin.url'], stage, logger)
            remote_url = remote_url_res.stdout
        except GitCommandError:
            remote_url = None
            
        if not remote_url:
            failed_result = GitCommandResult("git config", "", "No remote 'origin' configured.", 1, 0)
            raise analyze_git_error(stage, failed_result)
            
        if "https://" in remote_url and "@" not in remote_url:
            if not token:
                failed_result = GitCommandResult("git push", "", "fatal: could not read Username for 'https://github.com'", 128, 0)
                raise analyze_git_error(stage, failed_result)
            import base64
            auth_b64 = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
            cls._run_git_cmd(
                workspace_path,
                ['config', 'http.https://github.com/.extraheader', f'AUTHORIZATION: basic {auth_b64}'],
                stage,
                logger,
            )
            
        if default_branch:
            logger.info(f"[{stage}] Verifying merge-base between HEAD and origin/{default_branch}")
            try:
                graph_res = cls._run_git_cmd(workspace_path, ['log', '--graph', '--oneline', '--decorate', '-n', '10'], stage, logger)
                logger.info(f"[{stage}] Git History:\n{graph_res.stdout}")
                
                head_sha_res = cls._run_git_cmd(workspace_path, ['rev-parse', 'HEAD'], stage, logger)
                target_sha_res = cls._run_git_cmd(workspace_path, ['rev-parse', f'origin/{default_branch}'], stage, logger)
                logger.info(f"[{stage}] HEAD is at {head_sha_res.stdout.strip()}")
                logger.info(f"[{stage}] origin/{default_branch} is at {target_sha_res.stdout.strip()}")
                
                merge_base_res = cls._run_git_cmd(workspace_path, ['merge-base', 'HEAD', f'origin/{default_branch}'], stage, logger)
                if not merge_base_res.stdout.strip():
                    raise ValueError("Empty merge-base result")
                logger.info(f"[{stage}] Valid merge base found: {merge_base_res.stdout.strip()}")
            except (GitCommandError, ValueError) as e:
                failed_result = GitCommandResult("git merge-base", "", "Branch has no history in common with main", 1, 0)
                raise GitCommandError(stage, failed_result, "Repository Errors", "Unrelated Git History", "The feature branch does not share commits with the default branch.", ["Ensure repository was cloned correctly.", "Do not use 'git init' manually."])
            
        import uuid
        retry_count = 0
        max_retries = 3
        
        while retry_count < max_retries:
            try:
                ls_remote_res = cls._run_git_cmd(workspace_path, ['ls-remote', '--heads', 'origin', branch_name], stage, logger)
                if branch_name in ls_remote_res.stdout:
                    logger.warning(f"[{stage}] Remote branch {branch_name} already exists. Forcing recovery.")
                    raise GitCommandError(stage, GitCommandResult("git push", "", "rejected: branch exists", 1, 0), "Repository Errors", "Push rejected", "Branch already exists", [])
                
                logger.info(f"[{stage}] Push command: git push -u origin {branch_name}")
                push_res = cls._run_git_cmd(workspace_path, ['push', '-u', 'origin', branch_name], stage, logger)
                logger.info(f"[{stage}] Push output:\n{push_res.stdout}\n{push_res.stderr}")
                
                ls_remote_res = cls._run_git_cmd(workspace_path, ['ls-remote', '--heads', 'origin', branch_name], stage, logger)
                if branch_name not in ls_remote_res.stdout:
                    failed_result = GitCommandResult("git ls-remote", ls_remote_res.stdout, "Branch was never pushed.", 1, 0)
                    raise analyze_git_error(stage, failed_result)
                
                logger.info(f"[{stage}] Final pushed branch: {branch_name}")
                return branch_name
                
            except GitCommandError as e:
                err_msg = e.result.stderr.lower() if e.result else ""
                
                if "rejected" in err_msg or "non-fast-forward" in err_msg or "behind its remote" in err_msg or "failed to push some refs" in err_msg or "exists" in err_msg:
                    logger.warning(f"[{stage}] Push rejected. Recovery attempt {retry_count + 1}/{max_retries}")
                    
                    new_branch_name = f"securecode/fix-{branch_name.split('-')[1]}-{uuid.uuid4().hex[:8]}"
                    logger.info(f"[{stage}] Generated brand new branch: {new_branch_name}")
                    
                    cls._run_git_cmd(workspace_path, ['checkout', '-b', new_branch_name], stage, logger)
                    
                    try:
                        cls._run_git_cmd(workspace_path, ['branch', '-d', branch_name], stage, logger)
                    except Exception:
                        pass
                        
                    branch_name = new_branch_name
                    retry_count += 1
                else:
                    e.dev_message = e.result.stderr if e.result else str(e)
                    raise e
                    
        failed_result = GitCommandResult("git push", "", f"Failed to push after {max_retries} retries", 1, 0)
        raise analyze_git_error(stage, failed_result)


class GitVerificationService:
    @staticmethod
    def verify_repository(workspace_path: str, logger: logging.Logger) -> None:
        stage = "verify_repository"
        logger.info(f"[{stage}] Verifying repository state at {workspace_path}")
        
        if not os.path.exists(workspace_path):
            raise GitCommandError(stage, GitCommandResult("", "", "Directory does not exist", 1, 0), "Repository Errors", "Repository not found", "The local workspace directory is missing.", [])
            
        if not os.path.exists(os.path.join(workspace_path, '.git')):
            raise GitCommandError(stage, GitCommandResult("", "", "Not a git repository", 1, 0), "Repository Errors", "Invalid repository", "The directory is not a valid Git repository.", [])
            
        try:
            GitService._run_git_cmd(workspace_path, ['rev-parse', 'HEAD'], stage, logger)
        except GitCommandError:
            pass

    @staticmethod
    def verify_authentication(workspace_path: str, logger: logging.Logger) -> None:
        stage = "verify_authentication"
        logger.info(f"[{stage}] Verifying authentication")
        
        try:
            remote_res = GitService._run_git_cmd(workspace_path, ['config', '--get', 'remote.origin.url'], stage, logger)
            remote_url = remote_res.stdout
        except GitCommandError:
            return
            
        if remote_url.startswith("https://"):
            from config.env import settings
            token = settings.github_token
            if not token:
                failed_res = GitCommandResult("auth check", "", "GitHub PAT missing", 1, 0)
                raise GitCommandError(stage, failed_res, "Authentication Failed", "GitHub Personal Access Token is missing.", "GitHub requires authentication but no GITHUB_TOKEN environment variable was provided.", ["Configure GITHUB_TOKEN environment variable."])

    @staticmethod
    def verify_patch(workspace_path: str, logger: logging.Logger) -> None:
        stage = "verify_patch"
        logger.info(f"[{stage}] Verifying patch changes")
        
        GitService._run_git_cmd(workspace_path, ['add', '.'], stage, logger)
        
        res = GitService._run_git_cmd(workspace_path, ['diff', '--cached', '--name-only'], stage, logger)
        if not res.stdout.strip():
            failed_res = GitCommandResult("git diff --cached", "", "No patch changes detected.", 1, 0)
            raise GitCommandError(stage, failed_res, "Git State Errors", "Nothing to commit.", "No changes were detected after applying the patch.", ["Verify the patch actually modifies the file."])


class BranchService:
    @staticmethod
    def create_branch(workspace_path: str, scan_id: str, logger: logging.Logger) -> str:
        stage = "create_branch"
        import uuid
        branch_name = f"securecode/fix-{str(scan_id)[:8]}-{uuid.uuid4().hex[:8]}"
        GitService._run_git_cmd(workspace_path, ['checkout', '-b', branch_name], stage, logger)
        return branch_name


class CommitService:
    @staticmethod
    def create_commit(workspace_path: str, vuln: Vulnerability, logger: logging.Logger) -> str:
        stage = "create_commit"
        GitService._run_git_cmd(workspace_path, ['add', '.'], stage, logger)
        commit_message = f"SecureCode AI: Automatically remediate security vulnerability\n\nFix: {vuln.title}"
        GitService._run_git_cmd(workspace_path, ['commit', '-m', commit_message], stage, logger)
        
        res = GitService._run_git_cmd(workspace_path, ['rev-parse', '--short', 'HEAD'], stage, logger)
        return res.stdout


class PatchApplicationService:
    @staticmethod
    def apply_patch(patch: Patch, logger: logging.Logger):
        logger.info("[PR] Pipeline started")
        vuln = patch.vulnerability
        repo = vuln.scan.repository

        diff_text = (patch.diff_content or "").strip()
        val_status = ((patch.ai_response_json or {}).get("validation") or {}).get("status")
        if not diff_text or "@@" not in diff_text:
            raise GitCommandError(
                "validate_patch",
                GitCommandResult("patch_check", "", "Patch diff is empty or invalid.", 1, 0),
                "Patch Invalid",
                "Cannot create Pull Request for an empty or malformed patch.",
                "Patch diff is empty or invalid. Regenerate a valid AI patch before creating a PR.",
                ["Generate a valid AI patch first."],
                error_code="PATCH_INVALID",
                retryable=False,
            )
        if patch.status == 'REJECTED' or val_status == 'FAILED':
            raise GitCommandError(
                "validate_patch",
                GitCommandResult("patch_check", "", "Patch failed verification checks.", 1, 0),
                "Validation Failed",
                "Cannot create Pull Request because patch validation failed.",
                "Patch validation failed. Fix or regenerate the patch so validation passes before opening a PR.",
                ["Review validation output and regenerate patch."],
                error_code="PATCH_VALIDATION_FAILED",
                retryable=False,
            )
        if patch.status != 'VERIFIED' or val_status != 'VERIFIED':
            raise GitCommandError(
                "validate_patch",
                GitCommandResult("patch_check", "", f"Patch validation status is '{val_status or 'NOT_RUN'}'.", 1, 0),
                "Patch Unverified",
                "Patch must pass isolated validation before creating a Pull Request.",
                "Patch has not passed verification checks yet. Run validation first.",
                ["Click Run Validation on the Validation tab."],
                error_code="PATCH_NOT_VERIFIED",
                retryable=False,
            )

        workspace_base = "/tmp/securecode/workspaces"
        workspace_path = os.path.join(workspace_base, str(patch.id))

        stage = "git_clone"
        try:
            os.makedirs(workspace_base, exist_ok=True)
            if os.path.exists(workspace_path):
                shutil.rmtree(workspace_path)

            from config.env import settings
            from core.services.vcs import GitProvider

            token = (settings.github_token or os.environ.get("GITHUB_TOKEN", "")).strip()
            default_branch = vuln.scan.branch_name or repo.default_branch or "main"
            clone_url = (getattr(repo, "clone_url", "") or "").strip()

            if repo and repo.full_name and (not clone_url or "github.com" in clone_url.lower()):
                headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.v3+json"} if token else {}
                try:
                    repo_res = requests.get(f"https://api.github.com/repos/{repo.full_name}", headers=headers, timeout=8)
                    if repo_res.status_code == 401:
                        raise GitCommandError(
                            stage,
                            GitCommandResult("github_repo_lookup", "", "HTTP 401 Bad credentials", 401, 0),
                            "Authentication Failed",
                            "GitHub rejected GITHUB_TOKEN (401 Unauthorized).",
                            "GitHub authentication failed. Update GITHUB_TOKEN with a valid token before creating a PR.",
                            ["Configure a valid GITHUB_TOKEN in .env."],
                            error_code="GITHUB_AUTH_FAILED",
                            retryable=False,
                        )
                    if repo_res.status_code == 200:
                        default_branch = repo_res.json().get('default_branch', default_branch)
                except GitCommandError:
                    raise
                except Exception:
                    pass
                clone_url = clone_url or f"https://github.com/{repo.full_name}.git"

            if not clone_url:
                raise ValueError("Repository clone_url and full_name are missing.")

            logger.info(f"[{stage}] Cloning {redact_secrets(clone_url)} into {workspace_path}")
            try:
                GitProvider().clone(clone_url, workspace_path, branch=default_branch)
            except Exception as clone_exc:
                raise analyze_git_error(
                    stage,
                    GitCommandResult("git clone", "", redact_secrets(str(clone_exc)), 128, 0),
                ) from clone_exc

            GitService._run_git_cmd(workspace_path, ['config', 'user.email', 'security@securecode.ai'], stage, logger)
            GitService._run_git_cmd(workspace_path, ['config', 'user.name', 'SecureCode AI'], stage, logger)

            patch.ai_response_json = patch.ai_response_json or {}
            patch.ai_response_json["_default_branch"] = default_branch

        except Exception as e:
            if isinstance(e, GitCommandError):
                raise e
            safe_err = redact_secrets(str(e))
            failed_res = GitCommandResult("workspace_setup", "", safe_err, 1, 0)
            raise GitCommandError("workspace_setup", failed_res, "Repository Errors", "Failed to clone repository", safe_err, ["Check repository URL and GITHUB_TOKEN permissions."])

        GitVerificationService.verify_repository(workspace_path, logger)
        GitVerificationService.verify_authentication(workspace_path, logger)

        branch_name = BranchService.create_branch(workspace_path, vuln.scan.id, logger)
        patch.branch_name = branch_name
        patch.save(update_fields=['branch_name'])

        stage = "apply_patch"
        logger.info(f"[{stage}] Applying verified unified diff to workspace")
        try:
            diff_input = diff_text if diff_text.endswith("\n") else diff_text + "\n"
            chk = subprocess.run(
                ['git', '-C', workspace_path, 'apply', '--check', '-'],
                input=diff_input,
                capture_output=True,
                text=True,
                timeout=20,
            )
            if chk.returncode != 0:
                raise analyze_git_error(
                    stage,
                    GitCommandResult("git apply --check", chk.stdout, chk.stderr, chk.returncode, 0),
                )
            app = subprocess.run(
                ['git', '-C', workspace_path, 'apply', '-'],
                input=diff_input,
                capture_output=True,
                text=True,
                timeout=20,
            )
            if app.returncode != 0:
                raise analyze_git_error(
                    stage,
                    GitCommandResult("git apply", app.stdout, app.stderr, app.returncode, 0),
                )
        except GitCommandError:
            raise
        except Exception as e:
            safe_err = redact_secrets(str(e))
            failed_res = GitCommandResult("git apply", "", safe_err, 1, 0)
            raise GitCommandError(stage, failed_res, "Patch Apply Failed", "Failed to apply patch to file", safe_err, ["Regenerate the patch against the latest branch."], retryable=False)

        GitVerificationService.verify_patch(workspace_path, logger)

        commit_sha = CommitService.create_commit(workspace_path, vuln, logger)
        patch.commit_sha = commit_sha
        patch.save(update_fields=['commit_sha'])

        final_branch = GitService.push_branch(workspace_path, branch_name, default_branch, logger)
        if final_branch != branch_name:
            patch.branch_name = final_branch
            patch.save(update_fields=['branch_name'])

        return workspace_path


class GitHubApiService:
    @staticmethod
    def create_pull_request(patch: Patch, logger: logging.Logger) -> dict:
        stage = "github_pr_create"
        vuln = patch.vulnerability
        repo = vuln.scan.repository

        clone_url = (getattr(repo, "clone_url", "") or "").strip()
        if clone_url and "github.com" not in clone_url.lower():
            failed_res = GitCommandResult("github_api", "", "Non-GitHub remote cannot open GitHub PR.", 1, 0)
            raise GitCommandError(
                stage,
                failed_res,
                "GitHub Remote Required",
                "Branch & commit were pushed to the Git remote, but GitHub PR API only applies to github.com repositories.",
                f"Branch '{patch.branch_name}' (commit {patch.commit_sha}) was pushed to '{redact_secrets(clone_url)}', which is not a GitHub remote.",
                ["Connect a GitHub repository with valid GITHUB_TOKEN to open a GitHub Pull Request."],
                error_code="GITHUB_REMOTE_REQUIRED",
                retryable=False,
            )

        logger.info(f"[{stage}] Creating PR via GitHub API")
        from config.env import settings
        token = (settings.github_token or os.environ.get("GITHUB_TOKEN", "")).strip()
        if not token:
            failed_res = GitCommandResult("github_api", "", "GITHUB_TOKEN is missing", 401, 0)
            raise GitCommandError(stage, failed_res, "Authentication Failed", "GitHub Personal Access Token is missing.", "GitHub API requires authentication.", ["Configure GITHUB_TOKEN environment variable."], error_code="GITHUB_AUTH_FAILED", retryable=False)

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github.v3+json"
        }

        try:
            repo_res = requests.get(f"https://api.github.com/repos/{repo.full_name}", headers=headers, timeout=8)
            if repo_res.status_code == 401:
                raise GitCommandError(stage, GitCommandResult("GET repo", "", "HTTP 401 Bad credentials", 401, 0), "Authentication Failed", "GitHub rejected GITHUB_TOKEN.", "GitHub authentication failed (401 Unauthorized).", ["Provide a valid GITHUB_TOKEN with repo scope."], error_code="GITHUB_AUTH_FAILED", retryable=False)
            if repo_res.status_code == 403:
                raise GitCommandError(stage, GitCommandResult("GET repo", "", "HTTP 403 Forbidden", 403, 0), "Permission Denied", "GITHUB_TOKEN lacks repository access.", "GitHub rejected access (403 Forbidden).", ["Ensure GITHUB_TOKEN has repo/pull_requests permissions."], error_code="GITHUB_PERMISSION_DENIED", retryable=False)
            if repo_res.status_code == 200:
                base_branch = repo_res.json().get('default_branch', repo.default_branch)
            else:
                base_branch = repo.default_branch
        except GitCommandError:
            raise
        except requests.exceptions.RequestException:
            base_branch = repo.default_branch

        head_branch = patch.branch_name

        try:
            pulls_url = f"https://api.github.com/repos/{repo.full_name}/pulls?state=open&head={head_branch}"
            pulls_res = requests.get(pulls_url, headers=headers, timeout=8)
            if pulls_res.status_code == 200 and pulls_res.json():
                logger.info(f"[{stage}] PR already exists for {head_branch}")
                return pulls_res.json()[0]
        except requests.exceptions.RequestException:
            pass

        ai_meta = patch.ai_response_json or {}
        pr_title = ai_meta.get("pr_title") or f"fix(security): resolve {vuln.title}"
        pr_description = ai_meta.get("pr_description") or patch.explanation

        url = f"https://api.github.com/repos/{repo.full_name}/pulls"
        data = {
            "title": pr_title,
            "body": pr_description,
            "head": head_branch,
            "base": base_branch
        }

        start_time = time.time()
        logger.info(f"[{stage}] Request Payload prepared for {repo.full_name} ({head_branch} -> {base_branch})")
        try:
            response = requests.post(url, headers=headers, json=data, timeout=15)
            duration_ms = int((time.time() - start_time) * 1000)

            if response.status_code == 201:
                logger.info(f"[{stage}] PR created successfully in {duration_ms}ms")
                return response.json()
            else:
                safe_body = redact_secrets(response.text[:400])
                logger.error(f"[{stage}] GitHub API returned {response.status_code}: {safe_body}")
                failed_res = GitCommandResult(f"POST {url}", safe_body, f"HTTP {response.status_code}", response.status_code, duration_ms)

                category = "GitHub API Errors"
                reason = "Failed to create Pull Request."
                human_message = f"GitHub API rejected the Pull Request request (HTTP {response.status_code})."
                possible_fixes = ["Check repository permissions.", "Ensure branch was pushed successfully."]
                err_code = "GITHUB_PR_FAILED"
                retryable = response.status_code >= 500

                if response.status_code == 401:
                    category = "Authentication Failed"
                    err_code = "GITHUB_AUTH_FAILED"
                    reason = "Invalid or expired GitHub token."
                    human_message = "GitHub rejected authentication (401 Unauthorized). Check GITHUB_TOKEN."
                    possible_fixes = ["Configure a valid GITHUB_TOKEN with repo scope."]
                elif response.status_code == 403:
                    category = "Permission Denied"
                    err_code = "GITHUB_PERMISSION_DENIED"
                    reason = "GitHub token lacks permission to create pull requests."
                    human_message = "GitHub denied Pull Request creation (403 Forbidden)."
                    possible_fixes = ["Grant 'Contents' and 'Pull requests' write permissions to GITHUB_TOKEN."]
                elif response.status_code == 404:
                    err_code = "REPOSITORY_NOT_FOUND"
                    reason = "Repository not found or access denied."
                    human_message = f"GitHub repository '{repo.full_name}' not found or inaccessible."
                    possible_fixes = ["Check GITHUB_TOKEN permissions.", "Verify repository exists."]
                elif response.status_code == 422:
                    err_code = "PR_VALIDATION_FAILED"
                    try:
                        error_json = response.json()
                        reason = "Validation Failed"
                        errors = error_json.get("errors", [])
                        if errors:
                            error_messages = [e.get("message", "") for e in errors]
                            human_message = " | ".join(error_messages)
                            if "A pull request already exists" in human_message:
                                reason = "Pull Request already exists."
                            elif "No commits between" in human_message:
                                reason = "No commits between branches."
                        else:
                            human_message = error_json.get("message", "Validation Failed")
                    except ValueError:
                        pass

                    possible_fixes = [
                        f"Head Branch: {head_branch}",
                        f"Base Branch: {base_branch}",
                        "Check if branch exists remotely."
                    ]

                raise GitCommandError(stage, failed_res, category, reason, human_message, possible_fixes, error_code=err_code, retryable=retryable)

        except requests.exceptions.RequestException as e:
            duration_ms = int((time.time() - start_time) * 1000)
            safe_err = redact_secrets(str(e))
            logger.error(f"[{stage}] Network error calling GitHub API: {safe_err}")
            failed_res = GitCommandResult(f"POST {url}", "", safe_err, 1, duration_ms)
            raise GitCommandError(stage, failed_res, "Network Errors", "Failed to connect to GitHub API.", "Network error occurred while calling GitHub.", ["Check internet connection."])


class PullRequestPreviewService:
    @staticmethod
    def generate_preview(patch: Patch, logger: logging.Logger) -> dict:
        github_response = GitHubApiService.create_pull_request(patch, logger)
        pr_url = github_response.get("html_url")
        if not pr_url:
            raise GitCommandError(
                "github_pr_create",
                GitCommandResult("POST pulls", str(github_response), "Missing html_url in GitHub response", 1, 0),
                "GitHub API Errors",
                "GitHub did not return a Pull Request URL.",
                "GitHub API response did not include html_url.",
                ["Check GitHub API response logs."],
                error_code="GITHUB_PR_FAILED",
                retryable=True,
            )

        vuln = patch.vulnerability
        repo = vuln.scan.repository

        ai_meta = patch.ai_response_json or {}
        additions = 0
        deletions = 0
        if patch.diff_content:
            additions = len([line for line in patch.diff_content.split('\n') if line.startswith('+') and not line.startswith('+++')])
            deletions = len([line for line in patch.diff_content.split('\n') if line.startswith('-') and not line.startswith('---')])

        validation = ai_meta.get("validation", {})

        preview = {
            "repository": repo.full_name,
            "base_branch": github_response.get("base", {}).get("ref") or repo.default_branch,
            "new_branch": patch.branch_name,
            "commit_sha": patch.commit_sha,
            "commit_message": ai_meta.get("commit_message") or f"fix(security): {vuln.title}",
            "pr_title": github_response.get("title"),
            "pr_description": github_response.get("body"),
            "pr_number": github_response.get("number"),
            "pr_url": pr_url,
            "github_response": github_response,
            "files_changed": len(ai_meta.get("files_modified") or []) or 1,
            "additions": additions,
            "deletions": deletions,
            "confidence": ai_meta.get("confidence"),
            "validation_status": validation,
            "diff_content": patch.diff_content,
        }

        patch.pr_preview_data = preview
        patch.pull_request_url = pr_url
        patch.status = 'PR_OPENED'
        patch.save()

        return preview
