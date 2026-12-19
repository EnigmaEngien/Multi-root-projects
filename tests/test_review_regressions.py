from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path

from git import Repo

from usr.plugins.multi_root_projects.helpers import workspace
from usr.plugins.multi_root_projects.tests.test_workspace import (
    PROJECT,
    WorkspaceFixtureMixin,
    git,
)


class ReviewRegressionTests(WorkspaceFixtureMixin, unittest.TestCase):
    def project_path(self) -> Path:
        return self.base / "usr" / "projects" / PROJECT

    def test_existing_or_changed_helper_remote_cannot_execute(self) -> None:
        remote = self.make_remote("frontend")
        path = self.project_path() / "frontend"
        marker = self.base / "helper-executed"
        git("clone", str(remote), str(path))
        repo = Repo(path)
        malicious = f"ext::sh -c 'touch {marker}'"
        git("remote", "set-url", "origin", malicious, cwd=path)
        git("config", "protocol.ext.allow", "always", cwd=path)

        with self.assertRaises(workspace.WorkspaceError):
            workspace.register_repository(PROJECT, "frontend")
        self.assertFalse(marker.exists())

        git("remote", "set-url", "origin", str(remote), cwd=path)
        workspace.register_repository(PROJECT, "frontend")
        git("remote", "set-url", "origin", malicious, cwd=path)
        result = workspace.git_action(PROJECT, "fetch", "frontend")
        self.assertFalse(result["results"][0]["ok"])
        self.assertFalse(marker.exists())
        self.assertNotIn("ext::", result["results"][0]["message"])

    def test_remote_display_never_leaks_credentials(self) -> None:
        malformed = "https://user:secret@example.com:bad/repo.git"
        self.assertEqual(workspace.sanitized_remote(malformed), "")
        self.assertEqual(
            workspace.sanitized_remote("https://user:secret@example.com/repo.git"),
            "https://example.com/repo.git",
        )
        self.assertEqual(workspace.sanitized_remote("ext::sh -c anything"), "")
        credential_file = "file://user:secret@localhost/tmp/repo.git"
        self.assertEqual(workspace.sanitized_remote(credential_file), "")

        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        path = self.project_path() / "frontend"
        git("remote", "set-url", "origin", malformed, cwd=path)
        status = workspace.status(PROJECT)
        context = workspace.agent_context(PROJECT)
        self.assertNotIn("secret", json.dumps(status))
        self.assertNotIn("secret", context)

        git("remote", "set-url", "origin", credential_file, cwd=path)
        self.assertNotIn("secret", json.dumps(workspace.status(PROJECT)))

    def test_pull_preserves_ignored_local_file_collision(self) -> None:
        remote = self.make_remote("frontend")
        seed = self.base / "frontend-seed"
        (seed / ".gitignore").write_text("local.txt\n", encoding="utf-8")
        git("add", ".gitignore", cwd=seed)
        git("commit", "-m", "add ignore rule", cwd=seed)
        git("push", cwd=seed)

        workspace.clone_repository(PROJECT, "frontend", str(remote))
        path = self.project_path() / "frontend"
        repo = Repo(path)
        original_head = repo.head.commit.hexsha
        (path / "local.txt").write_text("DO NOT DELETE\n", encoding="utf-8")

        (seed / "local.txt").write_text("REMOTE CONTENT\n", encoding="utf-8")
        git("add", "-f", "local.txt", cwd=seed)
        git("commit", "-m", "track local file", cwd=seed)
        git("push", cwd=seed)

        result = workspace.git_action(PROJECT, "pull", "frontend")
        self.assertFalse(result["results"][0]["ok"])
        self.assertIn("ignored local files", result["results"][0]["message"])
        self.assertEqual((path / "local.txt").read_text(), "DO NOT DELETE\n")
        self.assertEqual(repo.head.commit.hexsha, original_head)

    def test_pull_preserves_non_ascii_ignored_file_collision(self) -> None:
        filename = "café.txt"
        remote = self.make_remote("frontend")
        seed = self.base / "frontend-seed"
        (seed / ".gitignore").write_text(f"{filename}\n", encoding="utf-8")
        git("add", ".gitignore", cwd=seed)
        git("commit", "-m", "add unicode ignore rule", cwd=seed)
        git("push", cwd=seed)

        workspace.clone_repository(PROJECT, "frontend", str(remote))
        path = self.project_path() / "frontend"
        repo = Repo(path)
        original_head = repo.head.commit.hexsha
        (path / filename).write_text("DO NOT DELETE\n", encoding="utf-8")

        (seed / filename).write_text("REMOTE CONTENT\n", encoding="utf-8")
        git("add", "-f", filename, cwd=seed)
        git("commit", "-m", "track unicode local file", cwd=seed)
        git("push", cwd=seed)

        result = workspace.git_action(PROJECT, "pull", "frontend")
        self.assertFalse(result["results"][0]["ok"])
        self.assertIn("ignored local files", result["results"][0]["message"])
        self.assertEqual((path / filename).read_text(encoding="utf-8"), "DO NOT DELETE\n")
        self.assertEqual(repo.head.commit.hexsha, original_head)

    def test_ahead_only_pull_is_already_up_to_date(self) -> None:
        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        path = self.project_path() / "frontend"
        (path / "local.txt").write_text("local commit\n", encoding="utf-8")
        git("add", "local.txt", cwd=path)
        git("commit", "-m", "local commit", cwd=path)
        expected = git("rev-parse", "HEAD", cwd=path)

        result = workspace.git_action(PROJECT, "pull", "frontend")
        self.assertTrue(result["results"][0]["ok"], result["results"])
        self.assertEqual(result["results"][0]["message"], "Already up to date.")
        self.assertEqual(git("rev-parse", "HEAD", cwd=path), expected)

    def test_fetch_allows_detached_head_and_missing_upstream(self) -> None:
        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        path = self.project_path() / "frontend"
        git("checkout", "--detach", cwd=path)
        result = workspace.git_action(PROJECT, "fetch", "frontend")
        self.assertTrue(result["results"][0]["ok"], result["results"])

        git("checkout", "main", cwd=path)
        git("branch", "--unset-upstream", cwd=path)
        result = workspace.git_action(PROJECT, "fetch", "frontend")
        self.assertTrue(result["results"][0]["ok"], result["results"])

    def test_symlink_entry_does_not_hide_other_repositories(self) -> None:
        first = self.make_remote("frontend")
        second = self.make_remote("backend")
        workspace.clone_repository(PROJECT, "frontend", str(first))
        workspace.clone_repository(PROJECT, "backend", str(second))
        path = self.project_path() / "backend"
        moved = self.base / "backend-outside"
        path.rename(moved)
        path.symlink_to(moved, target_is_directory=True)

        result = workspace.status(PROJECT)
        self.assertEqual(len(result["repositories"]), 2)
        by_folder = {item["folder"]: item for item in result["repositories"]}
        self.assertTrue(by_folder["frontend"]["is_git_repo"])
        self.assertIn("symbolic links", by_folder["backend"]["error"])
        self.assertEqual(by_folder["backend"]["path"], "")

    def test_process_output_is_bounded_and_timeout_kills_group(self) -> None:
        output = workspace._run_git(
            [sys.executable, "-c", "import sys;sys.stdout.write('x'*200000);sys.stderr.write('e'*200000)"]
        )
        self.assertLessEqual(len(output), workspace.MAX_ERROR_LENGTH)

        start = time.monotonic()
        with self.assertRaisesRegex(workspace.WorkspaceError, "timed out"):
            workspace._run_git(
                [sys.executable, "-c", "import subprocess;subprocess.Popen(['sleep','30'])"],
                timeout=0.2,
            )
        self.assertLess(time.monotonic() - start, 5.0)


if __name__ == "__main__":
    unittest.main()
