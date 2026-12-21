<div align="center">
  <img src="logo.png" width="128" alt="Multi-Root Projects icon">

  <h1>Multi-Root Projects</h1>
</div>

Manage several independent Git repository roots inside one Agent Zero project. The A0 project remains the shared workspace for chats, instructions, knowledge, variables and secrets; every repository keeps its own `.git`, remote, branch, working tree and history.

## Workspace model

```text
usr/projects/my-project/
├── .a0proj/
├── frontend/    # independent Git root
├── backend/     # independent Git root
└── mobile/      # independent Git root
```

These are **not submodules**. The project root should not itself be a Git working-tree root when cloning or registering repositories with this plugin. Existing native single-repository A0 projects remain usable through A0's built-in integration; the plugin detects this situation and blocks clone/register/pull operations there.

## Use

1. Enable **Multi-Root Projects** in the Plugins UI.
2. Open **Multi-Root** in the right application canvas, next to Files, Browser, Desktop and Editor. The canvas can also be undocked into a modal.
3. Select an A0 project.
4. Clone a repository or register an existing direct-child Git root. Cloning into an existing folder is blocked and warned about.
5. Use **Fetch**, **Pull (fast-forward)**, **Commit** and **Push** per repository or for all managed repositories. Cards can be collapsed individually or all at once.

**Remove from management** only removes the repository from the plugin's list. It never deletes repository files or Git history. An unregistered repository appears under discovered repositories and can be registered again.

## Safe Git behavior

- Clone/register only direct child folders; paths and symbolic links are validated.
- Commit stages all local changes and requires an explicit message; push uses the same credential chain as fetch/pull.
- No overwrite of existing nonempty destinations.
- Fetch/pull works per repository or for all managed repositories.
- Pull uses fast-forward only. Dirty trees, detached HEADs, missing upstreams and divergent history are rejected without resetting, stashing or rewriting local work.
- Commands run without a shell, with prompts disabled and bounded execution time.
- HTTPS, SSH, Git, file and absolute local repository sources are supported. Credential-bearing URLs and executable remote-helper schemes are rejected.

## Private GitHub repositories

A token entered in the clone form is used only for that request and is not persisted by the plugin. For later clone/fetch/pull/commit/push operations, the plugin resolves credentials in this order:

1. `GITHUB_TOKEN` or `GH_TOKEN` from the selected project's encrypted A0 secrets.
2. This plugin's own `MULTI_ROOT_GITHUB_TOKEN` — server environment variable first, then A0 Secrets. See **Settings → Plugins → Multi-Root Projects** for setup steps.
3. `GITHUB_TOKEN` or `GH_TOKEN` from the global A0 secrets.

Tokens are only ever sent to `github.com` over HTTPS. They are not written into remote URLs, Git configuration, API responses or the agent prompt, and never stored in this plugin's own configuration. Other HTTPS Git hosts use the configured normal Git credential helpers; the plugin does not inject a GitHub token there.

Tokens are sent only as GitHub HTTPS Basic Auth headers. They are not written into remote URLs, Git configuration, API responses or the agent prompt. Other HTTPS Git hosts use the configured normal Git credential helpers; the plugin does not inject a GitHub token there.

## Agent context

For projects with managed repositories, a system-prompt extension lists repository names, absolute paths and sanitized remotes. It instructs the agent to use `git -C <repository-path>` rather than treating the workspace root as one repository. No credentials are included.

## Local verification

Run the dependency-free integration suite with the Agent Zero framework Python:

```sh
cd /a0
/opt/venv-a0/bin/python -m unittest -v usr.plugins.multi_root_projects.tests.test_workspace
node --check usr/plugins/multi_root_projects/webui/multi-root-store.js
```

The tests create and remove temporary local Git repositories. They cover two independent roots, independent status, fetch and fast-forward pull, dirty/divergent work preservation, ignored-file collisions (including Unicode names), registration without deletion, path validation, unsafe remotes, process bounds and credential redaction.

## Installation and removal

`hooks.py` only verifies the existing `git` prerequisite and manages imported module/bytecode state. There are no added dependencies, daemons or scheduled jobs. Installation does not require an Execute button or a manual setup command.

Uninstalling the plugin does **not** delete project repositories or their `.a0proj/plugins/multi_root_projects/config.json` configuration. Remove such project configuration manually only if you no longer want it. Repository working trees always remain user data.

## Current scope

This local version intentionally does not provide commits, pushes, rebases, merges, force operations, submodule/worktree orchestration or destructive repository deletion. It also does not modify A0 core project files or replace A0's native single-root Git status.
