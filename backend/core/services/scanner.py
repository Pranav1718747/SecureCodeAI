"""File scanner service for repo traversal, symlink/binary safety, and code filtering."""

import os
import structlog

logger = structlog.get_logger(__name__)


def _is_binary_file(full_path: str) -> bool:
    """Return True if the file contains NUL bytes or cannot be safely read as text."""
    try:
        with open(full_path, "rb") as f:
            chunk = f.read(2048)
        return b"\x00" in chunk
    except OSError:
        return True


class FileScannerService:
    """Handles file system traversal and filtering for source code."""

    MAX_FILE_BYTES = 100_000

    SKIP_DIRS = {
        ".git", "__pycache__", "node_modules", "venv", ".venv",
        "env", ".env", "dist", "build", "target", "coverage",
        ".tox", ".mypy_cache", ".pytest_cache", ".next",
        ".nuxt", "vendor", "bower_components", "eggs",
        ".eggs", "site-packages", "migrations", "staticfiles",
    }

    SKIP_EXTENSIONS = {
        # Binary / media
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico",
        ".svg", ".webp", ".mp3", ".mp4", ".avi", ".mov",
        ".pdf", ".zip", ".tar", ".gz", ".rar", ".7z",
        ".woff", ".woff2", ".ttf", ".eot", ".otf",
        ".pyc", ".pyo", ".so", ".dll", ".exe", ".o",
        ".class", ".jar", ".war", ".bin", ".dat",
        ".sqlite3", ".db",
        # Lock files
        ".lock",
    }

    SKIP_FILENAMES = {
        "package-lock.json", "yarn.lock", "poetry.lock",
        "Pipfile.lock", "composer.lock", "Gemfile.lock",
        "pnpm-lock.yaml", ".DS_Store", "Thumbs.db",
        ".gitignore", ".gitattributes", "LICENSE", "LICENSE.md",
        "CHANGELOG.md", "CONTRIBUTING.md",
    }

    SOURCE_EXTENSIONS = {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go",
        ".rs", ".c", ".cpp", ".h", ".hpp", ".cs", ".rb",
        ".php", ".swift", ".kt", ".scala", ".sql", ".sh",
        ".bash", ".env", ".yml", ".yaml", ".json", ".xml",
        ".html", ".css", ".scss", ".less", ".vue", ".svelte",
        ".tf", ".hcl", ".toml", ".ini", ".cfg", ".conf",
    }

    def generate_file_tree_with_stats(self, local_repo_path: str) -> tuple[list[str], dict]:
        """Traverse repository safely without following symlinks and exclude binaries/oversized files."""
        file_tree: list[str] = []
        root_real = os.path.realpath(local_repo_path)
        stats = {
            "total_seen_files": 0,
            "supported_files": 0,
            "skipped_symlinks": 0,
            "skipped_binary": 0,
            "skipped_oversized": 0,
            "skipped_extension": 0,
            "skipped_dirs": 0,
            "languages_detected": set(),
        }

        for root, dirs, files in os.walk(local_repo_path, followlinks=False):
            kept_dirs = []
            for d in dirs:
                if d in self.SKIP_DIRS or os.path.islink(os.path.join(root, d)):
                    stats["skipped_dirs"] += 1
                else:
                    kept_dirs.append(d)
            dirs[:] = sorted(kept_dirs)

            for file in sorted(files):
                stats["total_seen_files"] += 1
                full_path = os.path.join(root, file)

                if os.path.islink(full_path):
                    stats["skipped_symlinks"] += 1
                    continue

                # Ensure resolved path remains inside repository root
                try:
                    real_file = os.path.realpath(full_path)
                    if not (real_file == root_real or real_file.startswith(root_real + os.sep)):
                        stats["skipped_symlinks"] += 1
                        continue
                except OSError:
                    stats["skipped_symlinks"] += 1
                    continue

                _, ext = os.path.splitext(file)
                ext_lower = ext.lower()

                if file in self.SKIP_FILENAMES or ext_lower in self.SKIP_EXTENSIONS:
                    stats["skipped_extension"] += 1
                    continue
                if ext_lower and ext_lower not in self.SOURCE_EXTENSIONS and file not in ("Dockerfile", "Makefile"):
                    stats["skipped_extension"] += 1
                    continue
                if not ext_lower and file not in ("Dockerfile", "Makefile"):
                    stats["skipped_extension"] += 1
                    continue

                try:
                    if os.path.getsize(full_path) > self.MAX_FILE_BYTES:
                        stats["skipped_oversized"] += 1
                        continue
                except OSError:
                    continue

                if _is_binary_file(full_path):
                    stats["skipped_binary"] += 1
                    continue

                rel_path = os.path.relpath(full_path, local_repo_path)
                file_tree.append(rel_path)
                if ext_lower:
                    stats["languages_detected"].add(ext_lower.lstrip("."))
                elif file in ("Dockerfile", "Makefile"):
                    stats["languages_detected"].add(file.lower())

        stats["supported_files"] = len(file_tree)
        stats["languages_detected"] = sorted(stats["languages_detected"])
        logger.info("scanner.file_tree_generated", **{k: v for k, v in stats.items()})
        return file_tree, stats

    def generate_file_tree(self, local_repo_path: str) -> list[str]:
        """Traverses the path and returns a filtered list of relative file paths."""
        file_tree, _ = self.generate_file_tree_with_stats(local_repo_path)
        return file_tree
