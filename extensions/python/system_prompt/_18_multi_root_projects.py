from __future__ import annotations

from typing import Any

from agent import LoopData
from helpers import projects
from helpers.extension import Extension
from usr.plugins.multi_root_projects.helpers import workspace


class MultiRootProjectContext(Extension):
    async def execute(
        self,
        system_prompt: list[str] = [],
        loop_data: LoopData = LoopData(),
        **kwargs: Any,
    ) -> None:
        if not self.agent:
            return
        project_name = projects.get_context_project_name(self.agent.context)
        if not project_name:
            return
        try:
            context = workspace.agent_context(project_name)
        except Exception:
            # A broken optional integration must not prevent the agent from starting.
            return
        if context:
            system_prompt.append(context)
