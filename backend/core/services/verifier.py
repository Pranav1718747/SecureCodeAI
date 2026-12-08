"""Sandbox verification service with isolated Git worktree patch validation."""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import structlog
from core.models import VerificationRun, Patch

logger = structlog.get_logger(__name__)


def _extract_touched_new_lines(diff_text: str) -> set[int]:
    """Return 1-based line numbers modified/added in the patched file according to unified diff hunks."""
    touched: set[int] = set()
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    cur_new_line = 0
    in_hunk = False
    for line in (diff_text or "").splitlines():
        m = hunk_re.match(line)
        if m:
            cur_new_line = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("diff --git ") or line.startswith("--- ") or line.startswith("+++ "):
            in_hunk = False
            continue
        if line.startswith("+"):
            touched.add(cur_new_line)
            cur_new_line += 1
        elif line.startswith("-"):
            # Line removed before cur_new_line; attribute nearby line range
            touched.add(cur_new_line)
        elif line.startswith("\\"):
            continue
        else:
            cur_new_line += 1
    return touched


class SandboxVerificationService:
    @staticmethod
    def run_bandit_local(code_diff: str):
        """Runs local bandit CLI on a snippet/file (returns exit_code -2 if not installed)."""
        bandit_bin = shutil.which("bandit")
        if not bandit_bin:
            return False, "Bandit CLI is not installed in this environment.", -2

        with tempfile.NamedTemporaryFile(delete=False, suffix=".py", mode="w", encoding="utf-8") as tmp_file:
            tmp_file.write(code_diff or "")
            host_path = tmp_file.name

        try:
            proc = subprocess.run(
                [bandit_bin, "-q", "-f", "json", host_path],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return proc.returncode == 0, proc.stdout or proc.stderr, proc.returncode
        except Exception as e:
            return False, str(e), -1
        finally:
            if os.path.exists(host_path):
                os.remove(host_path)

    @staticmethod
    def _run_bandit_file(target_path: str) -> tuple[bool | None, str, int | None, list[dict]]:
        bandit_bin = shutil.which("bandit")
        if not bandit_bin:
            return None, "Bandit CLI is not installed (check skipped).", None, []
        proc = subprocess.run(
            [bandit_bin, "-q", "-f", "json", target_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        raw_out = (proc.stdout or proc.stderr or "").strip()
        issues: list[dict] = []
        if proc.stdout:
            try:
                parsed = json.loads(proc.stdout)
                issues = list(parsed.get("results") or [])
            except Exception:
                pass
        return proc.returncode == 0, raw_out, proc.returncode, issues

    @staticmethod
    def _prepare_isolated_worktree(patch: Patch, worktree_dir: str) -> tuple[bool, str, str]:
        """Clone repo into isolated worktree or initialize from stored snapshot.

        Returns (ready, source_kind, detail_message).
        """
        vuln = patch.vulnerability
        scan = vuln.scan
        repo = scan.repository
        rel_path = (vuln.file_path or "").lstrip("/")

        # 1. Try cloning real repository URL with authenticated GitProvider
        clone_url = (getattr(repo, "clone_url", "") or "").strip()
        if clone_url and clone_url.startswith(("http://", "https://", "file://", "/")):
            try:
                from core.services.vcs import GitProvider

                branch = scan.branch_name or repo.default_branch
                GitProvider().clone(clone_url, worktree_dir, branch=branch)
                if scan.commit_hash:
                    subprocess.run(
                        ["git", "-C", worktree_dir, "checkout", scan.commit_hash],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                if os.path.exists(os.path.join(worktree_dir, rel_path)):
                    return True, "git_clone", f"Cloned {clone_url}"
            except Exception as clone_exc:
                logger.info("verifier.worktree_clone_fallback", reason=str(clone_exc)[:180])
                # Clear partial dir before fallback seeding
                for entry in os.listdir(worktree_dir):
                    full = os.path.join(worktree_dir, entry)
                    if os.path.isdir(full):
                        shutil.rmtree(full, ignore_errors=True)
                    else:
                        os.remove(full)

        # 2. Seed from completed ZipUpload or persisted Vulnerability context into clean git repo
        baseline_content = None
        source_kind = ""
        zip_upload = repo.zip_uploads.filter(status="COMPLETED").order_by("-created_at").first()
        if zip_upload and getattr(zip_upload, "extracted_path", None):
            zip_file = os.path.join(zip_upload.extracted_path, rel_path)
            if os.path.exists(zip_file):
                with open(zip_file, "r", encoding="utf-8", errors="replace") as f:
                    baseline_content = f.read()
                source_kind = "zip_upload"

        if baseline_content is None:
            ctx = (getattr(vuln, "code_context", None) or "").strip("\n")
            if ctx:
                baseline_content = ctx + "\n"
                source_kind = "vuln_context"

        if baseline_content is None:
            return False, "missing_source", "Target repository file is unavailable for isolated worktree creation."

        subprocess.run(["git", "init", worktree_dir], check=True, capture_output=True, text=True)
        subprocess.run(["git", "-C", worktree_dir, "config", "user.name", "SecureCode Verifier"], check=True, capture_output=True)
        subprocess.run(["git", "-C", worktree_dir, "config", "user.email", "verifier@securecode.ai"], check=True, capture_output=True)
        target_abs = os.path.join(worktree_dir, rel_path)
        os.makedirs(os.path.dirname(target_abs), exist_ok=True)
        with open(target_abs, "w", encoding="utf-8") as f:
            f.write(baseline_content)
        subprocess.run(["git", "-C", worktree_dir, "add", rel_path], check=True, capture_output=True)
        subprocess.run(["git", "-C", worktree_dir, "commit", "-m", "baseline"], check=True, capture_output=True)
        return True, source_kind, f"Seeded isolated git repo from {source_kind}"

    @staticmethod
    def run_verification(patch: Patch):
        """Apply patch in an isolated temp git worktree, run available checks, and persist truth."""
        diff_text = (patch.diff_content or "").strip()
        vuln = patch.vulnerability
        rel_path = (vuln.file_path or "").lstrip("/")

        if not diff_text or "@@" not in diff_text:
            VerificationRun.objects.create(
                patch=patch,
                sast_tool="SYNTAX_CHECK",
                passed=False,
                execution_time_seconds=0.0,
                exit_code=1,
                stdout_log="Cannot validate empty patch or missing unified diff hunks.",
            )
            ai_json = dict(patch.ai_response_json or {})
            ai_json["validation"] = {
                "patch_apply_passed": False,
                "syntax_passed": None,
                "compilation_passed": None,
                "bandit_passed": None,
                "semgrep_passed": None,
                "tests_passed": None,
                "status": "FAILED",
                "checks": [
                    {
                        "name": "Patch Applicability",
                        "command": "git apply --check",
                        "status": "FAILED",
                        "passed": False,
                        "exit_code": 1,
                        "output": "Patch diff_content is empty or missing valid unified diff hunks.",
                    }
                ],
            }
            patch.ai_response_json = ai_json
            patch.status = "REJECTED"
            patch.save()
            return False

        # Transition explicitly to RUNNING state
        ai_json = dict(patch.ai_response_json or {})
        ai_json["validation"] = {
            **dict(ai_json.get("validation") or {}),
            "status": "RUNNING",
        }
        patch.ai_response_json = ai_json
        patch.status = "VERIFYING"
        patch.save(update_fields=["ai_response_json", "status", "updated_at"])

        checks: list[dict] = []
        apply_passed: bool | None = None
        syntax_passed: bool | None = None
        compilation_passed: bool | None = None
        bandit_passed: bool | None = None
        semgrep_passed: bool | None = None
        tests_passed: bool | None = None

        with tempfile.TemporaryDirectory(prefix="scai_verify_") as worktree_dir:
            start_mono = time.monotonic()
            ready, source_kind, source_detail = SandboxVerificationService._prepare_isolated_worktree(
                patch, worktree_dir
            )
            target_abs = os.path.join(worktree_dir, rel_path)
            pre_bandit_issues: list[dict] = []
            if ready and os.path.exists(target_abs) and rel_path.endswith(".py"):
                _, _, _, pre_bandit_issues = SandboxVerificationService._run_bandit_file(target_abs)

            # 1. Patch Applicability check via `git apply --check` + `git apply`
            apply_start = time.monotonic()
            if ready:
                diff_input = diff_text if diff_text.endswith("\n") else diff_text + "\n"
                chk_proc = subprocess.run(
                    ["git", "-C", worktree_dir, "apply", "--check", "-"],
                    input=diff_input,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if chk_proc.returncode == 0:
                    app_proc = subprocess.run(
                        ["git", "-C", worktree_dir, "apply", "-"],
                        input=diff_input,
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    apply_passed = app_proc.returncode == 0
                    apply_code = app_proc.returncode
                    apply_out = (app_proc.stdout or app_proc.stderr or f"Applied cleanly ({source_kind})").strip()
                else:
                    apply_passed = False
                    apply_code = chk_proc.returncode
                    apply_out = (chk_proc.stderr or chk_proc.stdout or "git apply --check failed").strip()
            else:
                apply_passed = False
                apply_code = 1
                apply_out = source_detail

            checks.append(
                {
                    "name": "Patch Applicability",
                    "command": "git apply --check && git apply",
                    "status": "PASSED" if apply_passed else "FAILED",
                    "passed": apply_passed,
                    "exit_code": apply_code,
                    "duration_ms": round((time.monotonic() - apply_start) * 1000),
                    "output": apply_out[:1500],
                }
            )

            # 2. Language Syntax & Compilation Check (Python py_compile + ast.parse)
            if rel_path.endswith(".py"):
                syn_start = time.monotonic()
                if apply_passed and os.path.exists(target_abs):
                    py_proc = subprocess.run(
                        [sys.executable, "-m", "py_compile", target_abs],
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    with open(target_abs, "r", encoding="utf-8", errors="replace") as f:
                        patched_source = f.read()
                    ast_ok, ast_msg = SandboxVerificationService.check_syntax(patched_source)
                    syntax_passed = (py_proc.returncode == 0) and ast_ok
                    compilation_passed = py_proc.returncode == 0
                    syn_code = py_proc.returncode if py_proc.returncode != 0 else (0 if ast_ok else 1)
                    syn_out = (py_proc.stderr or ast_msg or "py_compile + ast.parse succeeded").strip()
                else:
                    # Fallback syntax check on dedented code snippet ONLY to capture real syntax failure
                    code_snippet = (
                        patch.ai_response_json.get("patch")
                        if isinstance(patch.ai_response_json, dict) and patch.ai_response_json.get("patch")
                        else ""
                    )
                    if code_snippet:
                        import textwrap

                        ast_ok, ast_msg = SandboxVerificationService.check_syntax(textwrap.dedent(code_snippet))
                        syntax_passed = ast_ok
                        compilation_passed = None
                        syn_code = 0 if ast_ok else 1
                        syn_out = ast_msg
                    else:
                        syntax_passed = False
                        compilation_passed = False
                        syn_code = 1
                        syn_out = "Skipped compilation because patch failed to apply."

                checks.append(
                    {
                        "name": "Syntax Compilation",
                        "command": f"python3 -m py_compile {rel_path}",
                        "status": "PASSED" if syntax_passed else "FAILED",
                        "passed": syntax_passed,
                        "exit_code": syn_code,
                        "duration_ms": round((time.monotonic() - syn_start) * 1000),
                        "output": syn_out[:1500],
                    }
                )
                VerificationRun.objects.create(
                    patch=patch,
                    sast_tool="SYNTAX_CHECK",
                    passed=bool(syntax_passed),
                    execution_time_seconds=round(time.monotonic() - syn_start, 3),
                    exit_code=syn_code,
                    stdout_log=syn_out[:2000],
                )
            else:
                checks.append(
                    {
                        "name": "Syntax Compilation",
                        "command": "N/A",
                        "status": "NOT_RUN",
                        "passed": None,
                        "exit_code": None,
                        "output": f"No local compiler configured for {os.path.splitext(rel_path)[1] or 'unknown'} files.",
                    }
                )

            # 3. Security Check (Bandit on patched file inside isolated worktree)
            if apply_passed and rel_path.endswith(".py") and os.path.exists(target_abs):
                ban_start = time.monotonic()
                b_raw_ok, b_out, b_code, post_issues = SandboxVerificationService._run_bandit_file(target_abs)
                if b_code is None:
                    bandit_passed = None
                    checks.append(
                        {
                            "name": "Bandit Security Scan",
                            "command": f"bandit -q -f json {rel_path}",
                            "status": "NOT_RUN",
                            "passed": None,
                            "exit_code": None,
                            "output": b_out,
                        }
                    )
                else:
                    touched_lines = _extract_touched_new_lines(diff_text)
                    touched_issues = [
                        iss for iss in post_issues
                        if int(iss.get("line_number") or 0) in touched_lines
                    ]
                    new_issue_delta = max(0, len(post_issues) - len(pre_bandit_issues))
                    bandit_passed = (len(touched_issues) == 0) and (new_issue_delta == 0)
                    effective_code = 0 if bandit_passed else (b_code or 1)
                    summary_msg = (
                        f"Bandit passed on patched lines (pre_issues={len(pre_bandit_issues)}, "
                        f"post_issues={len(post_issues)}, touched_line_issues={len(touched_issues)})."
                        if bandit_passed
                        else f"Bandit flagged {len(touched_issues)} issue(s) on patched lines / delta={new_issue_delta}:\n{b_out[:1000]}"
                    )
                    checks.append(
                        {
                            "name": "Bandit Security Scan",
                            "command": f"bandit -q -f json {rel_path}",
                            "status": "PASSED" if bandit_passed else "FAILED",
                            "passed": bandit_passed,
                            "exit_code": effective_code,
                            "duration_ms": round((time.monotonic() - ban_start) * 1000),
                            "output": summary_msg[:1500],
                        }
                    )
                    VerificationRun.objects.create(
                        patch=patch,
                        sast_tool="BANDIT",
                        passed=bool(bandit_passed),
                        execution_time_seconds=round(time.monotonic() - ban_start, 3),
                        exit_code=effective_code,
                        stdout_log=summary_msg[:2000],
                    )
            else:
                checks.append(
                    {
                        "name": "Bandit Security Scan",
                        "command": f"bandit -q -f json {rel_path}",
                        "status": "NOT_RUN",
                        "passed": None,
                        "exit_code": None,
                        "output": "Bandit skipped (requires Python target file with applied patch).",
                    }
                )

            # 4. Semgrep Check (never fabricate True; run only if semgrep CLI exists & local rules/JSON succeed)
            semgrep_bin = shutil.which("semgrep")
            local_rules = next(
                (p for p in (os.path.join(worktree_dir, ".semgrep.yml"), os.path.join(worktree_dir, ".semgrep")) if os.path.exists(p)),
                None,
            )
            if apply_passed and semgrep_bin and os.path.exists(target_abs) and local_rules:
                sg_start = time.monotonic()
                try:
                    sg_proc = subprocess.run(
                        [semgrep_bin, "--config", local_rules, "--metrics=off", "--json", "--quiet", target_abs],
                        capture_output=True,
                        text=True,
                        timeout=45,
                    )
                    sg_parsed = json.loads(sg_proc.stdout) if sg_proc.stdout and sg_proc.stdout.strip().startswith("{") else None
                    if isinstance(sg_parsed, dict) and "results" in sg_parsed:
                        findings_cnt = len(sg_parsed.get("results") or [])
                        semgrep_passed = findings_cnt == 0
                        sg_out = f"Semgrep found {findings_cnt} issue(s)."
                        checks.append(
                            {
                                "name": "Semgrep SAST Scan",
                                "command": f"semgrep --config {os.path.basename(local_rules)} --json {rel_path}",
                                "status": "PASSED" if semgrep_passed else "FAILED",
                                "passed": semgrep_passed,
                                "exit_code": sg_proc.returncode,
                                "duration_ms": round((time.monotonic() - sg_start) * 1000),
                                "output": sg_out[:1500],
                            }
                        )
                        VerificationRun.objects.create(
                            patch=patch,
                            sast_tool="SEMGREP",
                            passed=bool(semgrep_passed),
                            execution_time_seconds=round(time.monotonic() - sg_start, 3),
                            exit_code=sg_proc.returncode,
                            stdout_log=sg_out[:2000],
                        )
                    else:
                        semgrep_passed = None
                        checks.append(
                            {
                                "name": "Semgrep SAST Scan",
                                "command": f"semgrep --config {os.path.basename(local_rules)} --json {rel_path}",
                                "status": "NOT_RUN",
                                "passed": None,
                                "exit_code": None,
                                "output": "Semgrep CLI did not produce structured JSON output; check remained NOT_RUN.",
                            }
                        )
                except Exception as sg_exc:
                    semgrep_passed = None
                    checks.append(
                        {
                            "name": "Semgrep SAST Scan",
                            "command": "semgrep",
                            "status": "NOT_RUN",
                            "passed": None,
                            "exit_code": None,
                            "output": f"Semgrep unavailable in runtime: {sg_exc}",
                        }
                    )
            else:
                checks.append(
                    {
                        "name": "Semgrep SAST Scan",
                        "command": "semgrep",
                        "status": "NOT_RUN",
                        "passed": None,
                        "exit_code": None,
                        "output": (
                            "No local Semgrep ruleset (.semgrep.yml) configured in repository; check remained NOT_RUN."
                            if semgrep_bin
                            else "Semgrep CLI not installed; check remained NOT_RUN."
                        ),
                    }
                )

            # 5. Targeted Tests (pytest only if test files actually exist in worktree)
            has_tests = False
            if apply_passed and os.path.isdir(worktree_dir):
                for _root, _dirs, _files in os.walk(worktree_dir):
                    if "/.git" in _root:
                        continue
                    if any(fn.startswith("test_") or fn.endswith("_test.py") for fn in _files):
                        has_tests = True
                        break
            pytest_bin = shutil.which("pytest")
            if apply_passed and has_tests and pytest_bin:
                pt_start = time.monotonic()
                pt_proc = subprocess.run(
                    [pytest_bin, "-q"],
                    cwd=worktree_dir,
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                tests_passed = pt_proc.returncode == 0
                pt_out = (pt_proc.stdout or pt_proc.stderr or "").strip()
                checks.append(
                    {
                        "name": "Targeted Test Suite",
                        "command": "pytest -q",
                        "status": "PASSED" if tests_passed else "FAILED",
                        "passed": tests_passed,
                        "exit_code": pt_proc.returncode,
                        "duration_ms": round((time.monotonic() - pt_start) * 1000),
                        "output": pt_out[:1500],
                    }
                )
                VerificationRun.objects.create(
                    patch=patch,
                    sast_tool="PYTEST",
                    passed=bool(tests_passed),
                    execution_time_seconds=round(time.monotonic() - pt_start, 3),
                    exit_code=pt_proc.returncode,
                    stdout_log=pt_out[:2000],
                )
            else:
                checks.append(
                    {
                        "name": "Targeted Test Suite",
                        "command": "pytest -q",
                        "status": "NOT_RUN",
                        "passed": None,
                        "exit_code": None,
                        "output": "No repository test files present to execute." if not has_tests else "pytest CLI not installed.",
                    }
                )

            total_ms = round((time.monotonic() - start_mono) * 1000)

        results_executed = [
            r for r in (apply_passed, syntax_passed, bandit_passed, semgrep_passed, tests_passed)
            if r is not None
        ]
        if any(r is False for r in results_executed) or not apply_passed:
            overall_status = "FAILED"
            passed = False
        elif results_executed and all(r is True for r in results_executed):
            overall_status = "VERIFIED"
            passed = True
        else:
            overall_status = "NOT_RUN"
            passed = False

        validation_state = {
            "patch_apply_passed": apply_passed,
            "syntax_passed": syntax_passed,
            "compilation_passed": compilation_passed,
            "bandit_passed": bandit_passed,
            "semgrep_passed": semgrep_passed,
            "tests_passed": tests_passed,
            "status": overall_status,
            "total_duration_ms": total_ms,
            "checks": checks,
        }
        ai_json = dict(patch.ai_response_json or {})
        ai_json["validation"] = validation_state
        patch.ai_response_json = ai_json
        if overall_status == "VERIFIED":
            patch.status = "VERIFIED"
        elif overall_status == "FAILED":
            patch.status = "REJECTED"
        else:
            patch.status = "GENERATED"
        patch.save()

        return passed

    @staticmethod
    def run_bandit(code_diff: str):
        """Legacy helper preserving Bandit container/local check."""
        try:
            import docker

            client = docker.from_env()
            with tempfile.NamedTemporaryFile(delete=False, suffix=".py", mode="w", encoding="utf-8") as tmp_file:
                tmp_file.write(code_diff)
                host_path = tmp_file.name
            try:
                cmd = "sh -c 'pip install bandit -q && bandit -r /app/target.py -f json'"
                container = client.containers.run(
                    image="python:3.11-alpine",
                    command=cmd,
                    volumes={host_path: {"bind": "/app/target.py", "mode": "ro"}},
                    network_disabled=True,
                    detach=False,
                    remove=True,
                )
                return True, container.decode("utf-8"), 0
            except docker.errors.ContainerError as e:
                return False, e.stderr.decode("utf-8") if e.stderr else str(e), e.exit_status
            finally:
                if os.path.exists(host_path):
                    os.remove(host_path)
        except Exception as e:
            return False, str(e), -1

    @staticmethod
    def run_semgrep(file_path: str):
        """Run real Semgrep CLI if available; return exit_code -2 when absent (never fake True)."""
        semgrep_bin = shutil.which("semgrep")
        if not semgrep_bin:
            return None, f"Semgrep CLI not installed; check skipped for {file_path}", -2
        proc = subprocess.run([semgrep_bin, "--json", "--quiet", file_path], capture_output=True, text=True, timeout=45)
        return proc.returncode == 0, proc.stdout or proc.stderr, proc.returncode

    @staticmethod
    def check_syntax(code_string: str):
        """Checks python syntax using ast."""
        try:
            ast.parse(code_string)
            return True, "Syntax OK"
        except SyntaxError as e:
            return False, str(e)
