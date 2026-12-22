from __future__ import annotations

import base64
import os
import selectors
import signal
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlsplit, urlunsplit

from git import Repo

from helpers import plugins, projects, secrets

PLUGIN_NAME = "multi_root_projects"
FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
MAX_ERROR_LENGTH = 800
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class WorkspaceError(ValueError):
    """Safe, user-facing workspace error."""


@contextmanager
def operation_lock(project_name: str) -> Iterator[None]:
    """Serialize configuration and Git mutations for one project."""
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(project_name, threading.RLock())
    with lock:
        yield


def validate_project_name(value: Any) -> str:
    try:
        name = projects.validate_project_name(str(value or "").strip())
    except ValueError as exc:
        raise WorkspaceError("Invalid project name.") from exc
    root = Path(projects.get_project_folder(name))
    if not root.is_dir() or root.is_symlink():
        raise WorkspaceError("Project not found.")
    if not Path(projects.get_project_meta(name)).is_dir():
        raise WorkspaceError("This folder is not an initialized Agent Zero project.")
    return name


def project_root(project_name: str) -> Path:
    return Path(projects.get_project_folder(validate_project_name(project_name))).resolve()


def validate_folder(value: Any) -> str:
    folder = str(value or "").strip()
    if (
        not FOLDER_RE.fullmatch(folder)
        or folder.startswith(".")
        or folder.endswith((".", "-", "_"))
        or folder in {".", ".."}
    ):
        raise WorkspaceError(
            "Use a direct child folder name with letters, numbers, dots, underscores or dashes."
        )
    return folder


def repository_path(project_name: str, folder: str) -> Path:
    root = project_root(project_name)
    path = root / validate_folder(folder)
    if path.is_symlink():
        raise WorkspaceError("Repository folders cannot be symbolic links.")
    resolved = path.resolve(strict=False)
    if resolved.parent != root:
        raise WorkspaceError("Repository path escapes the project workspace.")
    return resolved


def root_has_git(project_name: str) -> bool:
    return (project_root(project_name) / ".git").exists()


def ensure_multi_root_allowed(project_name: str) -> None:
    if root_has_git(project_name):
        raise WorkspaceError(
            "This project already has a Git root. Use the native single-repository integration or a non-Git project workspace."
        )


def validate_remote_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url or len(url) > 2048 or any(ord(c) < 32 for c in url):
        raise WorkspaceError("Enter a valid Git repository URL.")
    if any(c.isspace() for c in url) or url.startswith("-") or "ext::" in url.lower():
        raise WorkspaceError("This Git remote is not allowed.")
    if url.startswith("/"):
        path = Path(url)
        if not path.is_dir():
            raise WorkspaceError("The local source repository does not exist.")
        return str(path.resolve())
    parsed = urlsplit(url)
    if parsed.scheme:
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https", "ssh", "git", "file"}:
            raise WorkspaceError("Only HTTPS, SSH, Git and file repository URLs are supported.")
        if parsed.username is not None or parsed.password is not None:
            raise WorkspaceError("Do not include credentials in the repository URL.")
        if scheme in {"http", "https", "ssh", "git"} and not parsed.hostname:
            raise WorkspaceError("The repository URL has no host.")
        if scheme == "file":
            if parsed.netloc not in {"", "localhost"}:
                raise WorkspaceError("Only local file repository URLs are supported.")
            path = Path(unquote(parsed.path))
            if not path.is_absolute() or not path.is_dir():
                raise WorkspaceError("The local source repository does not exist.")
        return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment))
    if re.fullmatch(r"[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:.+", url):
        return url
    raise WorkspaceError("Enter an absolute Git URL or an absolute local repository path.")


def sanitized_remote(remote: str) -> str:
    """Return a credential-free display URL, failing closed on malformed input."""
    if not remote:
        return ""
    try:
        parsed = urlsplit(remote)
        if parsed.scheme in {"http", "https", "ssh", "git"}:
            if not parsed.hostname:
                return ""
            host = parsed.hostname
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            # Accessing .port validates it. Never return the original on failure.
            port = parsed.port
            if port is not None:
                host += f":{port}"
            return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
        if parsed.scheme == "file":
            if parsed.username is not None or parsed.password is not None:
                return ""
            if parsed.netloc not in {"", "localhost"}:
                return ""
            return urlunsplit(("file", parsed.netloc, parsed.path, "", ""))
    except (TypeError, ValueError):
        return ""
    # Only accepted non-URL forms may pass through; fail closed otherwise.
    if remote.startswith("/") or re.fullmatch(r"[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:.+", remote):
        return remote
    return ""


def _remote_details(repo: Repo, remote_name: str | None = None) -> tuple[str, str]:
    """Return the raw remote name and URL without exposing them to the prompt."""
    try:
        if remote_name:
            remote = repo.remotes[remote_name]
        elif "origin" in repo.remotes:
            remote = repo.remotes.origin
        elif repo.remotes:
            remote = repo.remotes[0]
        else:
            return "", ""
        return str(remote.name), str(remote.url)
    except Exception:
        return "", ""


def _configured_repositories(project_name: str) -> list[dict[str, str]]:
    config = plugins.get_plugin_config(
        PLUGIN_NAME, project_name=project_name, agent_profile="", caller="agent"
    ) or {}
    entries = config.get("repositories", [])
    if not isinstance(entries, list):
        raise WorkspaceError("The Multi-Root project configuration is invalid.")
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise WorkspaceError("The Multi-Root repository configuration is invalid.")
        folder = validate_folder(entry.get("folder"))
        if folder.casefold() in seen:
            raise WorkspaceError(f"Duplicate managed repository folder: {folder}")
        seen.add(folder.casefold())
        name = str(entry.get("name") or folder).strip()[:120] or folder
        remote = str(entry.get("remote_url") or "").strip()
        result.append({"name": name, "folder": folder, "remote_url": sanitized_remote(remote)})
    return sorted(result, key=lambda item: item["folder"].casefold())


def _save_repositories(project_name: str, entries: list[dict[str, str]]) -> None:
    existing = plugins.get_plugin_config(
        PLUGIN_NAME, project_name=project_name, agent_profile="", caller="agent"
    ) or {}
    settings = {key: value for key, value in existing.items() if key != "repositories"}
    settings["repositories"] = [
        {
            "name": str(entry["name"]),
            "folder": str(entry["folder"]),
            "remote_url": sanitized_remote(str(entry.get("remote_url") or "")),
        }
        for entry in entries
    ]
    plugins.save_plugin_config(
        PLUGIN_NAME,
        project_name=project_name,
        agent_profile="",
        settings=settings,
        caller="agent",
    )


def _open_repository(project_name: str, folder: str) -> Repo:
    path = repository_path(project_name, folder)
    if not path.is_dir():
        raise WorkspaceError(f"Repository folder does not exist: {folder}")
    try:
        repo = Repo(path)
    except Exception as exc:
        raise WorkspaceError(f"Not a valid Git repository: {folder}") from exc
    if repo.bare:
        raise WorkspaceError(f"Bare repositories cannot be managed as working roots: {folder}")
    try:
        if Path(repo.working_tree_dir).resolve() != path:
            raise WorkspaceError(f"Only direct repository roots are supported: {folder}")
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"Could not inspect repository: {folder}") from exc
    return repo


def _origin_url(repo: Repo) -> str:
    try:
        if repo.remotes:
            remote = repo.remotes.origin if "origin" in repo.remotes else repo.remotes[0]
            return sanitized_remote(remote.url)
    except Exception:
        pass
    return ""


def _last_commit(repo: Repo) -> dict[str, str] | None:
    try:
        commit = repo.head.commit
        return {
            "hash": commit.hexsha[:12],
            "message": str(commit.message).split("\n", 1)[0][:160],
            "author": str(commit.author)[:160],
            "date": datetime.fromtimestamp(commit.committed_date, tz=timezone.utc).isoformat(),
        }
    except Exception:
        return None


def _status_fields(repo: Repo) -> dict[str, Any]:
    """Read-only Git status fields shared by managed and discovered entries."""
    fields: dict[str, Any] = {
        "is_git_repo": True,
        "current_branch": "",
        "is_dirty": False,
        "untracked_count": 0,
        "last_commit": None,
        "ahead": 0,
        "behind": 0,
        "tracking_branch": "",
        "upstream_error": False,
        "error": "",
    }
    origin = _origin_url(repo)
    if origin:
        fields["remote_url"] = origin
    fields["is_dirty"] = repo.is_dirty(
        index=True, working_tree=True, untracked_files=True
    )
    fields["untracked_count"] = len(repo.untracked_files)
    fields["last_commit"] = _last_commit(repo)
    try:
        fields["current_branch"] = (
            repo.active_branch.name
            if not repo.head.is_detached
            else f"detached@{repo.head.commit.hexsha[:7]}"
        )
    except Exception:
        fields["current_branch"] = "unborn"
    try:
        tracking = repo.active_branch.tracking_branch()
    except Exception:
        tracking = None
    if tracking:
        fields["tracking_branch"] = tracking.path
        try:
            counts = repo.git.rev_list(
                "--left-right", "--count", f"{tracking.path}...HEAD"
            ).split()
            if len(counts) != 2:
                raise WorkspaceError("Upstream comparison unavailable.")
            fields["behind"], fields["ahead"] = int(counts[0]), int(counts[1])
        except Exception:
            fields["upstream_error"] = True
    return fields


def repository_status(project_name: str, entry: dict[str, str]) -> dict[str, Any]:
    folder = validate_folder(entry["folder"])
    result: dict[str, Any] = {
        "name": str(entry.get("name") or folder),
        "folder": folder,
        "remote_url": sanitized_remote(str(entry.get("remote_url") or "")),
        "path": "",
        "exists": False,
        "is_git_repo": False,
        "current_branch": "",
        "is_dirty": False,
        "untracked_count": 0,
        "last_commit": None,
        "ahead": 0,
        "behind": 0,
        "tracking_branch": "",
        "upstream_error": False,
        "error": "",
        "managed": True,
    }
    try:
        path = repository_path(project_name, folder)
        result["path"] = str(path)
        result["exists"] = path.exists()
    except WorkspaceError as exc:
        # A broken entry must not hide the other independent repositories.
        result["error"] = str(exc)
        return result
    if not path.is_dir():
        result["error"] = "Repository folder is missing."
        return result
    try:
        repo = _open_repository(project_name, folder)
        result.update(_status_fields(repo))
    except WorkspaceError as exc:
        result["error"] = str(exc)
    except Exception:
        result["error"] = "Could not read this repository's status."
    return result


def status(project_name: str) -> dict[str, Any]:
    name = validate_project_name(project_name)
    entries = _configured_repositories(name)
    managed = [repository_status(name, entry) for entry in entries]
    managed_folders = {entry["folder"].casefold() for entry in entries}
    discovered: list[dict[str, str]] = []
    for child in sorted(project_root(name).iterdir(), key=lambda item: item.name.casefold()):
        if (
            child.name.casefold() in managed_folders
            or child.name.startswith(".")
            or child.is_symlink()
            or not child.is_dir()
        ):
            continue
        try:
            repo = _open_repository(name, child.name)
        except WorkspaceError:
            continue
        discovered.append(
            {
                "name": child.name,
                "folder": child.name,
                "remote_url": _origin_url(repo),
                "path": str(child.resolve()),
                "managed": False,
                **_status_fields(repo),
            }
        )
    return {
        "project_name": name,
        "project_path": str(project_root(name)),
        "root_git_repo": root_has_git(name),
        "repositories": managed,
        "discovered": discovered,
    }


def clone_repository(project_name: str, name: Any, url: Any, token: str = "") -> dict[str, Any]:
    project_name = validate_project_name(project_name)
    ensure_multi_root_allowed(project_name)
    folder = validate_folder(name)
    remote = validate_remote_url(url)
    entries = _configured_repositories(project_name)
    if any(entry["folder"].casefold() == folder.casefold() for entry in entries):
        raise WorkspaceError(f"Repository is already managed: {folder}")
    destination = repository_path(project_name, folder)
    if destination.exists() and (
        destination.is_symlink() or not destination.is_dir() or any(destination.iterdir())
    ):
        raise WorkspaceError("The destination already exists and is not an empty directory.")
    created = not destination.exists()
    credential = str(token or "") or _project_token(project_name)
    command = _git_auth_command(remote, credential)
    command.extend(["clone", "--progress", "--", remote, str(destination)])
    try:
        _run_git(command, credential, timeout=300)
        repo = _open_repository(project_name, folder)
        entries.append(
            {"name": folder, "folder": folder, "remote_url": _origin_url(repo) or remote}
        )
        _save_repositories(project_name, entries)
    except Exception:
        # Clean up only a directory created by this request, never pre-existing content.
        if created:
            shutil.rmtree(destination, ignore_errors=True)
        raise
    return status(project_name)


def register_repository(project_name: str, folder: Any) -> dict[str, Any]:
    project_name = validate_project_name(project_name)
    ensure_multi_root_allowed(project_name)
    folder = validate_folder(folder)
    repo = _open_repository(project_name, folder)
    for remote in repo.remotes:
        # Existing repositories are untrusted input too, not only clone URLs.
        validate_remote_url(str(remote.url))
    entries = _configured_repositories(project_name)
    if any(entry["folder"].casefold() == folder.casefold() for entry in entries):
        raise WorkspaceError(f"Repository is already managed: {folder}")
    entries.append({"name": folder, "folder": folder, "remote_url": _origin_url(repo)})
    _save_repositories(project_name, entries)
    return status(project_name)


def remove_repository(project_name: str, folder: Any) -> dict[str, Any]:
    project_name = validate_project_name(project_name)
    folder = validate_folder(folder)
    entries = _configured_repositories(project_name)
    remaining = [entry for entry in entries if entry["folder"] != folder]
    if len(remaining) == len(entries):
        raise WorkspaceError(f"Repository is not managed: {folder}")
    _save_repositories(project_name, remaining)
    # Deliberately unregister only: never delete repository files or history.
    return status(project_name)


def _project_token(project_name: str) -> str:
    """GitHub credential chain, fully independent of other plugins."""
    try:
        project_values = secrets.get_project_secrets_manager(
            project_name, merge_with_global=False
        ).load_secrets()
        token = str(project_values.get("GITHUB_TOKEN") or project_values.get("GH_TOKEN") or "")
    except Exception:
        token = ""
    if token:
        return token
    token = _plugin_config_token()
    if token:
        return token
    try:
        global_values = secrets.get_secrets_manager().load_secrets()
        return str(global_values.get("GITHUB_TOKEN") or global_values.get("GH_TOKEN") or "")
    except Exception:
        return ""


def _plugin_config_token() -> str:
    """This plugin's own GitHub token: server environment first, then A0 Secrets."""
    name = "MULTI_ROOT_GITHUB_TOKEN"
    value = os.getenv(name, "")
    if value:
        return str(value)
    try:
        return str(secrets.SecretsManager.get_instance().load_secrets().get(name, "") or "")
    except Exception:
        return ""


def _git_auth_command(remote: str, token: str) -> list[str]:
    command = ["git"]
    parsed = urlsplit(remote)
    # Reusable project credentials are only ever sent over GitHub HTTPS.
    if token and parsed.scheme.lower() == "https" and parsed.hostname:
        if parsed.hostname.casefold() in {"github.com", "www.github.com"}:
            auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            command.extend(
                ["-c", f"http.https://github.com/.extraHeader=Authorization: Basic {auth}"]
            )
    return command


def _redact(text: str, credential: str = "") -> str:
    if credential:
        text = text.replace(credential, "[redacted]")
        encoded = base64.b64encode(f"x-access-token:{credential}".encode()).decode()
        text = text.replace(encoded, "[redacted]")
    text = re.sub(r"(https?://)[^/@\s]+@", r"\1[redacted]@", text)
    text = re.sub(
        r"(Authorization:\s*(?:Basic|Bearer)\s+)[^\s]+",
        r"\1[redacted]",
        text,
        flags=re.I,
    )
    return text.strip()[:MAX_ERROR_LENGTH] or "Git operation failed."


def _run_git(
    command: list[str],
    credential: str = "",
    timeout: int = 120,
    cwd: Path | None = None,
) -> str:
    env = os.environ.copy()
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "Never",
            "GIT_ASKPASS": "true",
            "GIT_ALLOW_PROTOCOL": "http:https:ssh:git:file",
        }
    )
    limit = 64 * 1024
    grace = 2.0
    deadline = time.monotonic() + timeout
    hard_deadline = deadline + grace
    process: subprocess.Popen[bytes] | None = None
    timed_out = False
    truncated = False
    streams: dict[int, bytearray] = {"stdout": bytearray(), "stderr": bytearray()}
    open_descriptors: dict[int, str] = {}
    selector = selectors.DefaultSelector()

    def terminate_group() -> None:
        if process is None:
            return
        # The leader may have exited while a descendant still holds our pipes.
        # Signal the whole group regardless, then reap the direct child.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if process.poll() is None:
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if process.poll() is None:
            process.wait(timeout=1)

    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        assert process.stdout is not None and process.stderr is not None
        for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            descriptor = stream.fileno()
            os.set_blocking(descriptor, False)
            open_descriptors[descriptor] = name
            selector.register(stream, selectors.EVENT_READ, descriptor)

        while open_descriptors:
            if time.monotonic() >= deadline and not timed_out:
                timed_out = True
                terminate_group()
            if timed_out and time.monotonic() >= hard_deadline:
                break
            wait = max(0.0, min(0.1, deadline - time.monotonic()))
            for key, _ in selector.select(wait):
                try:
                    chunk = os.read(key.fd, 8192)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                    open_descriptors.pop(key.data, None)
                    continue
                # Keep bounded tails while draining pipes; never buffer all output.
                buffer = streams[open_descriptors[key.data]]
                buffer.extend(chunk)
                if len(buffer) > limit:
                    del buffer[:-limit]
                    truncated = True
            if not open_descriptors and process.poll() is not None:
                break
    except OSError as exc:
        raise WorkspaceError("Could not start the Git executable.") from exc
    finally:
        selector.close()
        if process is not None:
            if process.poll() is None:
                terminate_group()
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()

    if timed_out:
        raise WorkspaceError(f"Git operation timed out after {timeout} seconds.")
    out = streams["stdout"].decode("utf-8", errors="replace").strip()
    err = streams["stderr"].decode("utf-8", errors="replace").strip()
    if process is not None and process.returncode != 0:
        raise WorkspaceError(_redact(err or out, credential))
    if truncated:
        out = "[output truncated]\n" + out
    return out[:MAX_ERROR_LENGTH]


def _find_entry(project_name: str, folder: Any) -> dict[str, str]:
    folder = validate_folder(folder)
    for entry in _configured_repositories(project_name):
        if entry["folder"] == folder:
            return entry
    raise WorkspaceError(f"Repository is not managed: {folder}")


def _assert_no_ignored_collisions(repo: Repo) -> None:
    """Prevent an incoming tracked path from replacing an ignored local path."""
    incoming = {
        item
        for item in repo.git.diff(
            "--name-only", "-z", "--diff-filter=ACMRT", "HEAD..@{upstream}"
        ).split("\0")
        if item
    }
    if not incoming:
        return
    ignored = {
        item
        for item in repo.git.ls_files(
            "--others", "--ignored", "--exclude-standard", "-z"
        ).split("\0")
        if item
    }
    collisions = sorted(
        path
        for path in ignored
        if any(
            path == change
            or path.startswith(change + "/")
            or change.startswith(path + "/")
            for change in incoming
        )
    )
    if collisions:
        shown = ", ".join(collisions[:3])
        raise WorkspaceError(
            f"Incoming files would replace ignored local files: {shown}. No files were changed."
        )


def _has_commit_identity(repo: Repo) -> bool:
    """True when Git can attribute a commit in this repository."""
    try:
        with repo.config_reader() as config:
            return bool(config.get_value("user", "name", "") and config.get_value("user", "email", ""))
    except Exception:
        return False


def _identity_from_github_token(token: str) -> tuple[str, str] | None:
    """Derive a commit identity from the GitHub token's account, like GitHub's own noreply address."""
    if not token:
        return None
    try:
        import requests

        response = requests.get(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "multi-root-projects",
            },
            timeout=10,
        )
        if response.status_code != 200:
            return None
        account = response.json()
        user_id = account.get("id")
        login = str(account.get("login") or "").strip()
        if not user_id or not login:
            return None
        return f"{user_id}+{login}@users.noreply.github.com", login
    except Exception:
        return None


def _ensure_commit_identity(project_name: str, repo: Repo, folder: str) -> None:
    """Write a repo-local identity when none exists, so commits never fail obscurely."""
    if _has_commit_identity(repo):
        return
    try:
        config = plugins.get_plugin_config(
            PLUGIN_NAME, project_name=project_name, agent_profile="", caller="agent"
        ) or {}
        name = str(config.get("git_user_name") or "").strip()
        email = str(config.get("git_user_email") or "").strip()
    except Exception:
        name = email = ""
    if not name or not email:
        derived = _identity_from_github_token(_project_token(project_name))
        if derived:
            email, name = derived
    if not name or not email:
        raise WorkspaceError(
            "This repository has no Git identity. Set git_user_name and git_user_email "
            "in this plugin's settings, or run 'git config user.name / user.email' in the repository."
        )
    try:
        with repo.config_writer() as writer:
            writer.set_value("user", "name", name)
            writer.set_value("user", "email", email)
    except Exception as exc:
        raise WorkspaceError(f"Could not write the Git identity for {folder}: {exc}") from exc


def git_action(
    project_name: str, action: str, folder: Any = None, commit_message: str = ""
) -> dict[str, Any]:
    project_name = validate_project_name(project_name)
    if action not in {"fetch", "pull", "commit", "push"}:
        raise WorkspaceError("Unsupported Git operation.")
    if action in {"pull", "commit", "push"}:
        ensure_multi_root_allowed(project_name)
    commit_text = ""
    if action == "commit":
        commit_text = str(commit_message or "").strip()
        if not commit_text:
            raise WorkspaceError("Enter a commit message before committing.")
        if len(commit_text) > 2000:
            raise WorkspaceError("The commit message is too long (2000 characters max).")
    entries = (
        _configured_repositories(project_name)
        if folder is None or str(folder).strip() == ""
        else [_find_entry(project_name, folder)]
    )
    if not entries:
        return {**status(project_name), "results": []}
    results: list[dict[str, Any]] = []
    for entry in entries:
        target = entry["folder"]
        credential = _project_token(project_name)
        try:
            repo = _open_repository(project_name, target)
            tracking = None
            branch = ""
            if action == "commit":
                if repo.head.is_detached:
                    raise WorkspaceError("The repository HEAD is detached. Commit on a branch first.")
                if not repo.is_dirty(index=True, working_tree=True, untracked_files=True):
                    results.append(
                        {
                            "folder": target,
                            "ok": True,
                            "message": "Nothing to commit — the working tree is clean.",
                        }
                    )
                    continue
                _ensure_commit_identity(project_name, repo, target)
                repo.git.add("-A")
                repo.git.commit("-m", commit_text)
                results.append(
                    {"folder": target, "ok": True, "message": "Committed all local changes."}
                )
                continue
            if action == "pull":
                ensure_multi_root_allowed(project_name)
                if repo.head.is_detached:
                    raise WorkspaceError("The repository HEAD is detached.")
                tracking = repo.active_branch.tracking_branch()
                if not tracking:
                    raise WorkspaceError("The current branch has no upstream tracking branch.")
                if repo.is_dirty(index=True, working_tree=True, untracked_files=True):
                    raise WorkspaceError(
                        "Local changes are present. Commit or move them before pulling; no files were changed."
                    )
                markers = (
                    "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"
                )
                if any((Path(repo.git_dir) / marker).exists() for marker in markers):
                    raise WorkspaceError("Finish or abort the current Git operation before pulling.")
            elif action == "push":
                if repo.head.is_detached:
                    raise WorkspaceError("The repository HEAD is detached. Push a branch instead.")
                branch = repo.active_branch.name
                tracking = repo.active_branch.tracking_branch()
            remote_name, raw_remote = _remote_details(
                repo, tracking.remote_name if tracking else None
            )
            if not raw_remote:
                raise WorkspaceError("No usable Git remote is configured.")
            # Validate the actual remote at every operation, including changed config.
            remote = validate_remote_url(raw_remote)
            path = repository_path(project_name, target)
            command = _git_auth_command(remote, credential)
            if action == "push":
                command.extend(
                    ["-C", str(path), "push"]
                    + (["-u"] if not tracking else [])
                    + ["--", remote_name, f"refs/heads/{branch}:refs/heads/{branch}"]
                )
                output = _run_git(command, credential, cwd=path, timeout=300)
                message = output or "Pushed to the remote repository."
            else:
                command.extend(["-C", str(path), "fetch", "--prune", "--", remote_name])
                output = _run_git(command, credential, cwd=path)
                message = output or "Fetched remote refs."
            if action == "pull":
                counts = repo.git.rev_list(
                    "--left-right", "--count", "HEAD...@{upstream}"
                ).split()
                ahead, behind = (int(value) for value in counts)
                if ahead and behind:
                    raise WorkspaceError(
                        "Local and upstream history have diverged. No merge or rebase was attempted."
                    )
                if behind == 0:
                    message = "Already up to date."
                else:
                    _assert_no_ignored_collisions(repo)
                    command = _git_auth_command(remote, credential)
                    command.extend(
                        ["-C", str(path), "merge", "--ff-only", "--", tracking.path]
                    )
                    output = _run_git(command, credential, cwd=path)
                    message = output or "Fast-forwarded successfully."
            results.append({"folder": target, "ok": True, "message": message})
        except Exception as exc:
            results.append(
                {"folder": target, "ok": False, "message": _redact(str(exc), credential)}
            )
    return {**status(project_name), "results": results}


def agent_context(project_name: str) -> str:
    entries = _configured_repositories(validate_project_name(project_name))
    if not entries:
        return ""
    lines = [
        "This A0 project is a multi-root workspace containing independent Git repositories.",
        "Run Git commands against a specific repository root with `git -C <absolute-path> ...`; do not assume the project root is a Git repository.",
        "Do not treat these as submodules. Keep each repository's branch, status and history independent.",
        "Registered repositories:",
    ]
    for entry in entries:
        remote = entry.get("remote_url") or "no remote configured"
        lines.append(f"- {entry['name']}: {repository_path(project_name, entry['folder'])} ({remote})")
    return "\n".join(lines)


async def locked(project_name: str, operation):
    """Run blocking Git work outside the event loop, serialized per project."""
    import asyncio

    name = validate_project_name(project_name)
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(name, threading.RLock())

    def invoke():
        with lock:
            return operation()

    return await asyncio.to_thread(invoke)
