# Multi-Root Projects — local implementation plan

## Goal

Allow one Agent Zero project to act as a workspace containing multiple independent Git repository roots. A0 project metadata, chats, knowledge, variables and secrets remain shared; every repository keeps its own `.git`, remote, branch, working tree and history.

## Workspace layout

```text
usr/projects/<project>/
├── .a0proj/                 # A0 and plugin configuration
├── frontend/                # independent Git root
├── backend/                 # independent Git root
└── another-repo/            # independent Git root
```

The project root itself must not be a Git working-tree root for plugin-managed clone/register operations. Existing single-repository A0 projects remain usable through the native project integration. Nested submodules are not created or managed.

## Components

1. **Plugin-local workspace service**
   - Validate projects and direct-child repository names/paths.
   - Store only display name, folder and sanitized remote URL in `.a0proj/plugins/multi_root_projects/config.json` through the normal plugin configuration API.
   - Clone into absent or empty direct-child folders and register the result.
   - Discover already-cloned direct-child repositories and register/unregister them without deleting files.
   - Report remote, branch, dirty state, untracked count, last commit and upstream ahead/behind counts independently.
   - Fetch and fast-forward-only pull one or all registered repositories. Never reset, force, auto-stash or rewrite history.

2. **Authenticated plugin API**
   - Keep the normal `ApiHandler` authentication and CSRF defaults.
   - Actions: `projects`, `status`, `clone`, `register`, `remove`, `fetch`, `pull`.
   - Validate every project/path/action server-side. Serialize Git operations per project to avoid configuration races.
   - Return per-repository operation results so one failure does not hide other results.

3. **Credentials and error handling**
   - Accept an optional token only for the current clone request; do not persist it.
   - For subsequent clone/fetch/pull operations, read `GITHUB_TOKEN` (or `GH_TOKEN`) from the selected project's encrypted A0 secrets.
   - Send tokens only as GitHub HTTPS Basic Auth headers. Never put them in remote URLs, Git configuration, API responses or logs.
   - Reject credential-bearing URLs and executable Git remote-helper schemes. Support HTTPS/SSH/Git/file URLs and existing absolute local repository paths (the latter also enables isolated tests).
   - Sanitize Git errors and bound command duration/output.

4. **WebUI**
   - Plugin main screen with an A0 project selector.
   - Add/clone form, repository cards with independent status, fetch/pull actions, registration of discovered repositories and non-destructive removal from the managed list.
   - Clear warning when the selected project has a native root Git repository.
   - Use A0 notifications, store gating and responsive layout. No inline secret/token values after an action completes.

5. **Agent context**
   - Inject only registered repository names, absolute paths and sanitized remotes for the active project.
   - Instruct the agent to run Git commands with `git -C <repository-path>` and not treat the workspace root as a repository.
   - Never inject tokens or other secrets.

6. **Verification**
   - Framework-runtime import/compile checks and manifest validation.
   - Unit/integration tests using temporary local Git repositories: two roots in one project, independent status, clone/register/remove, fetch/pull, local-change preservation, invalid paths, root-repository rejection and token redaction.
   - JavaScript syntax checks.
   - Live authenticated API flow against the running A0 instance using an isolated temporary project and local remotes, followed by cleanup.
   - Browser smoke test for project selection, clone/register/status and responsive layout, followed by an independent review.

## Explicit non-goals for the local version

- No submodule/worktree orchestration, commits, pushes, rebases, merges, force operations or destructive repository deletion.
- No modification of A0 core project files or the native single-root project status.
- No background daemon or scheduled synchronization.
- No public repository, Plugin Index entry or publication yet. The layout remains suitable for a later standalone community repository with README and LICENSE.
