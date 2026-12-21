from __future__ import annotations

from typing import Any

from helpers import projects
from helpers.api import ApiHandler, Request, Response
from usr.plugins.multi_root_projects.helpers import workspace


class Repositories(ApiHandler):
    """Project-scoped Multi-Root repository management with default auth/CSRF."""

    async def process(self, input: dict, request: Request) -> dict | Response:
        action = str(input.get("action") or "status").strip().lower()
        try:
            if action == "projects":
                items = projects.get_active_projects_list() or []
                return {
                    "ok": True,
                    "data": {
                        "projects": [
                            {"name": item.get("name", ""), "title": item.get("title", "")}
                            for item in items
                            if item.get("name")
                        ]
                    },
                }

            project_name = workspace.validate_project_name(input.get("project_name"))
            if action == "status":
                data = await workspace.locked(project_name, lambda: workspace.status(project_name))
            elif action == "clone":
                data = await workspace.locked(
                    project_name,
                    lambda: workspace.clone_repository(
                        project_name,
                        input.get("name"),
                        input.get("url"),
                        token=str(input.get("token") or ""),
                    ),
                )
            elif action == "register":
                data = await workspace.locked(
                    project_name,
                    lambda: workspace.register_repository(project_name, input.get("folder")),
                )
            elif action == "remove":
                data = await workspace.locked(
                    project_name,
                    lambda: workspace.remove_repository(project_name, input.get("folder")),
                )
            elif action in {"fetch", "pull"}:
                data = await workspace.locked(
                    project_name,
                    lambda: workspace.git_action(project_name, action, input.get("folder")),
                )
            elif action == "commit":
                data = await workspace.locked(
                    project_name,
                    lambda: workspace.git_action(
                        project_name,
                        "commit",
                        input.get("folder"),
                        commit_message=str(input.get("commit_message") or ""),
                    ),
                )
            elif action == "push":
                data = await workspace.locked(
                    project_name,
                    lambda: workspace.git_action(project_name, "push", input.get("folder")),
                )
            else:
                raise workspace.WorkspaceError(f"Unknown repository action: {action}")
            return {"ok": True, "data": data}
        except workspace.WorkspaceError as exc:
            return {"ok": False, "error": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            # Never reflect unexpected Git errors, paths or credentials to the browser.
            return {"ok": False, "error": "The repository operation could not be completed."}
