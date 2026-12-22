from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from git import Repo

from helpers import files
from usr.plugins.multi_root_projects.helpers import workspace


PROJECT = "demo"


def git(*args: str, cwd: Path | None = None) -> str:
    env = os.environ.copy()
    env.update(
        GIT_AUTHOR_NAME="A0 Test",
        GIT_AUTHOR_EMAIL="a0@example.invalid",
        GIT_COMMITTER_NAME="A0 Test",
        GIT_COMMITTER_EMAIL="a0@example.invalid",
    )
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


class WorkspaceFixtureMixin:
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="a0-multi-root-test-")
        self.base = Path(self.tempdir.name)
        self.base_patch = patch.object(files, "_base_dir", str(self.base))
        self.base_patch.start()
        plugin_dir = self.base / "usr" / "plugins" / workspace.PLUGIN_NAME
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "plugin.yaml").write_text(
            "name: multi_root_projects\n"
            "title: Multi-Root Projects\n"
            "description: Test\n"
            "version: 0.1.0\n"
            "settings_sections: []\n"
            "per_project_config: true\n"
            "per_agent_config: false\n",
            encoding="utf-8",
        )
        (plugin_dir / "default_config.yaml").write_text(
            "repositories: []\n", encoding="utf-8"
        )
        (self.base / "usr" / "projects" / PROJECT / ".a0proj").mkdir(parents=True)

    def tearDown(self) -> None:
        self.base_patch.stop()
        self.tempdir.cleanup()

    def make_remote(self, name: str, content: str = "initial") -> Path:
        remote = self.base / f"{name}-remote.git"
        seed = self.base / f"{name}-seed"
        git("init", "--bare", "--initial-branch=main", str(remote))
        git("init", "--initial-branch=main", str(seed))
        (seed / "README.md").write_text(f"{content}\n", encoding="utf-8")
        git("add", "README.md", cwd=seed)
        git("commit", "-m", content, cwd=seed)
        git("remote", "add", "origin", str(remote), cwd=seed)
        git("push", "-u", "origin", "main", cwd=seed)
        return remote

    def commit_remote_change(self, remote: Path, message: str) -> str:
        seed = Path(str(remote).replace("-remote.git", "-seed"))
        with (seed / "README.md").open("a", encoding="utf-8") as handle:
            handle.write(f"{message}\n")
        git("add", "README.md", cwd=seed)
        git("commit", "-m", message, cwd=seed)
        git("push", cwd=seed)
        return git("rev-parse", "HEAD", cwd=seed)

class WorkspaceTestCase(WorkspaceFixtureMixin, unittest.TestCase):
    def test_two_roots_clone_fetch_pull_and_unregister_without_delete(self) -> None:
        remote_a = self.make_remote("frontend", "frontend initial")
        remote_b = self.make_remote("backend", "backend initial")

        first = workspace.clone_repository(PROJECT, "frontend", str(remote_a))
        second = workspace.clone_repository(PROJECT, "backend", str(remote_b))
        self.assertEqual(len(first["repositories"]), 1)
        self.assertEqual(len(second["repositories"]), 2)
        self.assertEqual(
            {entry["folder"] for entry in second["repositories"]},
            {"frontend", "backend"},
        )
        self.assertFalse(second["root_git_repo"])
        project = self.base / "usr" / "projects" / PROJECT
        self.assertTrue((project / "frontend" / ".git").is_dir())
        self.assertTrue((project / "backend" / ".git").is_dir())

        expected = self.commit_remote_change(remote_a, "frontend update")
        fetched = workspace.git_action(PROJECT, "fetch", "frontend")
        self.assertEqual(fetched["results"], [
            {"folder": "frontend", "ok": True, "message": "Fetched remote refs."}
        ])
        by_folder = {entry["folder"]: entry for entry in fetched["repositories"]}
        self.assertEqual(by_folder["frontend"]["behind"], 1)
        self.assertEqual(by_folder["backend"]["behind"], 0)

        pulled = workspace.git_action(PROJECT, "pull", "frontend")
        self.assertTrue(pulled["results"][0]["ok"])
        repo_a = Repo(project / "frontend")
        repo_b = Repo(project / "backend")
        self.assertEqual(repo_a.head.commit.hexsha, expected)
        self.assertNotEqual(repo_a.head.commit.hexsha, repo_b.head.commit.hexsha)

        config_path = (
            project / ".a0proj" / "plugins" / workspace.PLUGIN_NAME / "config.json"
        )
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(len(config["repositories"]), 2)
        self.assertNotIn("token", config_path.read_text(encoding="utf-8"))

        removed = workspace.remove_repository(PROJECT, "backend")
        self.assertEqual(len(removed["repositories"]), 1)
        self.assertTrue((project / "backend" / ".git").is_dir())
        self.assertTrue(any(entry["folder"] == "backend" for entry in removed["discovered"]))

        registered = workspace.register_repository(PROJECT, "backend")
        self.assertEqual(len(registered["repositories"]), 2)
        context = workspace.agent_context(PROJECT)
        self.assertIn("frontend", context)
        self.assertIn("backend", context)
        self.assertIn("git -C", context)

    def test_pull_never_discards_dirty_or_divergent_work(self) -> None:
        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        path = self.base / "usr" / "projects" / PROJECT / "frontend"
        repo = Repo(path)
        original_head = repo.head.commit.hexsha
        (path / "local.txt").write_text("do not delete\n", encoding="utf-8")

        self.commit_remote_change(remote, "remote update")
        dirty = workspace.git_action(PROJECT, "pull", "frontend")
        self.assertFalse(dirty["results"][0]["ok"])
        self.assertIn("Local changes", dirty["results"][0]["message"])
        self.assertEqual((path / "local.txt").read_text(encoding="utf-8"), "do not delete\n")
        self.assertEqual(repo.head.commit.hexsha, original_head)

        (path / "local.txt").unlink()
        (path / "README.md").write_text("local divergent change\n", encoding="utf-8")
        git("add", "README.md", cwd=path)
        git("commit", "-m", "local divergent change", cwd=path)
        diverged_head = repo.head.commit.hexsha
        divergent = workspace.git_action(PROJECT, "pull", "frontend")
        self.assertFalse(divergent["results"][0]["ok"])
        self.assertIn("diverged", divergent["results"][0]["message"])
        self.assertEqual(repo.head.commit.hexsha, diverged_head)
        self.assertEqual(
            (path / "README.md").read_text(encoding="utf-8"),
            "local divergent change\n",
        )

    def test_validation_root_repository_and_symlink_protection(self) -> None:
        remote = self.make_remote("frontend")
        for invalid in ("../outside", ".a0proj", "nested/repo", "bad-", ".hidden"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(workspace.WorkspaceError):
                    workspace.clone_repository(PROJECT, invalid, str(remote))
        with self.assertRaises(workspace.WorkspaceError):
            workspace.clone_repository(
                PROJECT, "frontend", "https://token@github.com/example/repo.git"
            )
        with self.assertRaises(workspace.WorkspaceError):
            workspace.clone_repository(PROJECT, "frontend", "ext::sh -c anything")

        outside = self.make_remote("outside")
        link = self.base / "usr" / "projects" / PROJECT / "linked"
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(workspace.WorkspaceError):
            workspace.clone_repository(PROJECT, "linked", str(remote))

        root = self.base / "usr" / "projects" / PROJECT
        git("init", str(root))
        self.assertTrue(workspace.status(PROJECT)["root_git_repo"])
        with self.assertRaisesRegex(workspace.WorkspaceError, "already has a Git root"):
            workspace.clone_repository(PROJECT, "frontend", str(remote))
        with self.assertRaisesRegex(workspace.WorkspaceError, "already has a Git root"):
            workspace.register_repository(PROJECT, "outside")

    def test_clone_failure_does_not_leave_new_destination(self) -> None:
        with self.assertRaises(workspace.WorkspaceError):
            workspace.clone_repository(
                PROJECT, "missing", str(self.base / "does-not-exist")
            )
        self.assertFalse(
            (self.base / "usr" / "projects" / PROJECT / "missing").exists()
        )

    def test_auth_and_error_redaction(self) -> None:
        secret = "github-secret-value"
        command = workspace._git_auth_command(
            "https://github.com/example/repo.git", secret
        )
        self.assertTrue(any("http.https://github.com/.extraHeader=Authorization: Basic" in part for part in command))
        self.assertEqual(
            workspace._git_auth_command("http://github.com/example/repo.git", secret),
            ["git"],
        )
        self.assertNotIn(secret, " ".join(command))
        self.assertEqual(workspace._git_auth_command(str(Path("/tmp/repo")), secret), ["git"])
        error = workspace._redact(
            f"fatal: {secret} Authorization: Basic abcdef https://user:pass@example.invalid/repo",
            secret,
        )
        self.assertNotIn(secret, error)
        self.assertNotIn("user:pass", error)
        self.assertNotIn("abcdef", error)
        self.assertIn("[redacted]", error)

    def test_commit_push_and_native_repo_status(self) -> None:
        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        workspace.remove_repository(PROJECT, "frontend")
        discovered = {item["folder"]: item for item in workspace.status(PROJECT)["discovered"]}
        self.assertIn("frontend", discovered)
        native = discovered["frontend"]
        self.assertFalse(native["managed"])
        self.assertTrue(native["is_git_repo"])
        self.assertEqual(native["current_branch"], "main")
        self.assertFalse(native["is_dirty"])
        self.assertIsNotNone(native["last_commit"])
        # Cloning into the existing native folder is blocked.
        with self.assertRaises(workspace.WorkspaceError):
            workspace.clone_repository(PROJECT, "frontend", str(remote))
        workspace.register_repository(PROJECT, "frontend")
        root = workspace.repository_path(PROJECT, "frontend")
        # GitPython commits need an identity; the fixture sets it repo-locally.
        with Repo(root).config_writer() as config:
            config.set_value("user", "name", "A0 Test")
            config.set_value("user", "email", "a0@example.invalid")
        (root / "notes.txt").write_text("changed", encoding="utf-8")
        with self.assertRaises(workspace.WorkspaceError):
            workspace.git_action(PROJECT, "commit", "frontend")
        result = workspace.git_action(PROJECT, "commit", "frontend", commit_message="Update notes")
        self.assertTrue(result["results"][0]["ok"])
        managed = workspace.status(PROJECT)["repositories"][0]
        self.assertFalse(managed["is_dirty"])
        self.assertEqual(managed["ahead"], 1)
        pushed = workspace.git_action(PROJECT, "push", "frontend")
        self.assertTrue(pushed["results"][0]["ok"])
        self.assertEqual(workspace.status(PROJECT)["repositories"][0]["ahead"], 0)

    def test_plugin_config_token_fallback(self) -> None:
        with patch.dict(os.environ, {"MULTI_ROOT_GITHUB_TOKEN": "own-token-123"}):
            self.assertEqual(workspace._plugin_config_token(), "own-token-123")
            command = workspace._git_auth_command("https://github.com/owner/repo.git", "own-token-123")
            self.assertTrue(any("Authorization: Basic" in part for part in command))
            self.assertNotIn("own-token-123", " ".join(command))

    def test_commit_without_identity_gets_repo_local_one(self) -> None:
        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        root = workspace.repository_path(PROJECT, "frontend")
        derived = ("199-test@users.noreply.github.com", "EnigmaEngien")
        with patch.object(workspace, "_identity_from_github_token", return_value=derived):
            with patch.object(workspace, "_project_token", return_value="token-123"):
                (root / "file.txt").write_text("changed", encoding="utf-8")
                result = workspace.git_action(
                    PROJECT, "commit", "frontend", commit_message="Add file"
                )
        self.assertTrue(result["results"][0]["ok"])
        repo = Repo(root)
        with repo.config_reader() as config:
            self.assertEqual(config.get_value("user", "name"), "EnigmaEngien")
            self.assertEqual(config.get_value("user", "email"), "199-test@users.noreply.github.com")

    def test_commit_without_any_identity_reports_clearly(self) -> None:
        remote = self.make_remote("frontend")
        workspace.clone_repository(PROJECT, "frontend", str(remote))
        root = workspace.repository_path(PROJECT, "frontend")
        with patch.object(workspace, "_identity_from_github_token", return_value=None):
            with patch.object(workspace, "_project_token", return_value=""):
                with patch.object(
                    workspace.plugins,
                    "get_plugin_config",
                    return_value={"repositories": [{"name": "frontend", "folder": "frontend", "remote_url": ""}], "git_user_name": "", "git_user_email": ""},
                ):
                    (root / "file.txt").write_text("changed", encoding="utf-8")
                    result = workspace.git_action(PROJECT, "commit", "frontend", commit_message="Add file")
        self.assertFalse(result["results"][0]["ok"])
        self.assertIn("no Git identity", result["results"][0]["message"])

    def test_async_lock_and_api_handler(self) -> None:
        from usr.plugins.multi_root_projects.api.repositories import Repositories

        remote = self.make_remote("frontend")
        result = asyncio.run(
            workspace.locked(
                PROJECT,
                lambda: workspace.clone_repository(PROJECT, "frontend", str(remote)),
            )
        )
        self.assertEqual(len(result["repositories"]), 1)
        self.assertTrue(Repositories.requires_auth())
        self.assertTrue(Repositories.requires_csrf())


if __name__ == "__main__":
    unittest.main()
