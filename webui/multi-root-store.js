import { createStore } from "/js/AlpineStore.js";
import { callJsonApi } from "/js/api.js";
import { showConfirmDialog } from "/js/confirmDialog.js";
import {
  toastFrontendError,
  toastFrontendSuccess,
  toastFrontendWarning,
} from "/components/notifications/notification-store.js";

const API_PATH = "/plugins/multi_root_projects/repositories";
const COLLAPSE_STORAGE_KEY = "a0.multiRootProjects.collapsedRepos";
const TITLE = "Multi-Root Projects";

function errorMessage(error, fallback, secret = "") {
  let message = error instanceof Error ? error.message : String(error || "");
  if (secret) message = message.split(secret).join("[redacted]");
  return message.trim() || fallback;
}

function notify(method, message) {
  // A0 notifications render HTML; Git output and backend errors are untrusted text.
  Promise.resolve(method(escapeHtml(message), TITLE)).catch(() => {});
}

function folderOf(repository) {
  return String(repository?.folder || "");
}

function activeProjectName() {
  try {
    return String(globalThis.Alpine?.store("chats")?.selectedContext?.project?.name || "");
  } catch {
    return "";
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "\"": "&quot;",
    "'": "&#39;",
  })[character]);
}

export const store = createStore("multiRootProjects", {
  projects: [],
  selectedProject: "",
  status: null,
  loadingProjects: false,
  loadingStatus: false,
  cloneBusy: false,
  cloneName: "",
  cloneUrl: "",
  allBusy: { fetch: false, pull: false },
  repoBusy: {},
  discoveredBusy: {},
  collapsedRepos: {},
  commitDrafts: {},
  _lifecycle: 0,
  _statusRequest: 0,

  get selectedProjectTitle() {
    const project = this.projects.find((item) => item.name === this.selectedProject);
    return project?.title || project?.name || "";
  },

  get repositories() {
    return Array.isArray(this.status?.repositories) ? this.status.repositories : [];
  },

  get discovered() {
    return Array.isArray(this.status?.discovered) ? this.status.discovered : [];
  },

  get rootGitRepo() {
    return this.status?.root_git_repo === true;
  },

  get mutationLocked() {
    return this.rootGitRepo || !this.selectedProject || !this.status;
  },

  get anyBusy() {
    return this.cloneBusy
      || this.allBusy.fetch
      || this.allBusy.pull
      || Object.keys(this.repoBusy).length > 0
      || Object.keys(this.discoveredBusy).length > 0;
  },

  get allCollapsed() {
    const repositories = this.repositories;
    return repositories.length > 0 && repositories.every((repository) => Boolean(this.collapsedRepos[folderOf(repository)]));
  },

  get cloneNameConflict() {
    const name = this.cloneName.trim().toLowerCase();
    if (!name) return "";
    const existing = [...this.repositories, ...this.discovered];
    const hit = existing.find((repository) => String(repository.folder || "").toLowerCase() === name);
    return hit ? String(hit.name || hit.folder) : "";
  },

  loadCollapsedState() {
    try {
      const parsed = JSON.parse(localStorage.getItem(COLLAPSE_STORAGE_KEY) || "{}");
      this.collapsedRepos = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch {
      this.collapsedRepos = {};
    }
  },

  saveCollapsedState() {
    try {
      localStorage.setItem(COLLAPSE_STORAGE_KEY, JSON.stringify(this.collapsedRepos));
    } catch {
      /* Persistence is best effort. */
    }
  },

  isCollapsed(folder) {
    return Boolean(this.collapsedRepos[folder]);
  },

  toggleCollapsed(folder) {
    const next = { ...this.collapsedRepos };
    if (next[folder]) delete next[folder];
    else next[folder] = true;
    this.collapsedRepos = next;
    this.saveCollapsedState();
  },

  setAllCollapsed(collapsed) {
    const next = {};
    if (collapsed) {
      for (const repository of this.repositories) next[folderOf(repository)] = true;
    }
    this.collapsedRepos = next;
    this.saveCollapsedState();
  },

  startProjectWatcher() {
    if (this._stopProjectWatcher) return;
    const alpine = globalThis.Alpine;
    if (!alpine?.effect) return;
    let followTimer = null;
    const effect = alpine.effect(() => {
      // Only the chats store is read here, so only it is tracked. Reading own
      // store state would re-trigger on every manual switch and yank the
      // panel back to the active project.
      const name = activeProjectName();
      if (!name) return;
      if (followTimer) clearTimeout(followTimer);
      followTimer = setTimeout(() => {
        followTimer = null;
        this.followActiveProject(name);
      }, 0);
    });
    this._stopProjectWatcher = () => {
      try {
        effect?.stop?.();
      } catch {
        /* The watcher is best effort. */
      }
      if (followTimer) {
        clearTimeout(followTimer);
        followTimer = null;
      }
    };
  },

  followActiveProject(name) {
    if (!name || name === this.selectedProject) return;
    if (this.anyBusy || this.loadingStatus || this.loadingProjects) return;
    if (!this.projects.some((project) => project.name === name)) return;
    this.selectProject(name);
  },

  stopProjectWatcher() {
    try {
      this._stopProjectWatcher?.();
    } catch {
      /* The watcher is best effort. */
    }
    this._stopProjectWatcher = null;
  },

  async onOpen() {
    const lifecycle = ++this._lifecycle;
    ++this._statusRequest;
    this.loadingProjects = true;
    this.loadingStatus = false;
    this.projects = [];
    this.selectedProject = "";
    this.status = null;
    this.cloneName = "";
    this.cloneUrl = "";
    this.cloneBusy = false;
    this.allBusy = { fetch: false, pull: false };
    this.repoBusy = {};
    this.discoveredBusy = {};
    this.loadCollapsedState();
    this.startProjectWatcher();
    await this.loadProjects(lifecycle);
  },

  cleanup() {
    ++this._lifecycle;
    ++this._statusRequest;
    this.cloneBusy = false;
    this.allBusy = { fetch: false, pull: false };
    this.repoBusy = {};
    this.discoveredBusy = {};
    this.collapsedRepos = {};
    this.commitDrafts = {};
    this.stopProjectWatcher();
    const token = document.getElementById("mrp-clone-token");
    if (token) token.value = "";
  },

  async request(payload) {
    const response = await callJsonApi(API_PATH, payload);
    if (!response?.ok) {
      throw new Error(response?.error || "The repository request failed.");
    }
    return response.data || {};
  },

  async loadProjects(lifecycle = this._lifecycle) {
    this.loadingProjects = true;
    try {
      const data = await this.request({ action: "projects" });
      if (lifecycle !== this._lifecycle) return;
      this.projects = Array.isArray(data.projects) ? data.projects : [];
      if (this.projects.length) {
        const active = activeProjectName();
        const preferred = active && this.projects.some((project) => project.name === active)
          ? active
          : this.projects[0].name;
        await this.selectProject(preferred, lifecycle);
      }
    } catch (error) {
      if (lifecycle !== this._lifecycle) return;
      this.projects = [];
      this.selectedProject = "";
      this.status = null;
      notify(toastFrontendError, errorMessage(error, "Could not load Agent Zero projects."));
    } finally {
      if (lifecycle === this._lifecycle) this.loadingProjects = false;
    }
  },

  async selectProject(projectName, lifecycle = this._lifecycle) {
    const name = String(projectName || "");
    this.selectedProject = name;
    this.status = null;
    this.repoBusy = {};
    this.discoveredBusy = {};
    this.cloneName = "";
    this.cloneUrl = "";
    const token = document.getElementById("mrp-clone-token");
    if (token) token.value = "";
    const requestId = ++this._statusRequest;
    if (name) await this.loadStatus({ lifecycle, requestId, silent: false });
  },

  async loadStatus({ lifecycle = this._lifecycle, requestId, silent = false } = {}) {
    if (!this.selectedProject || lifecycle !== this._lifecycle) return;
    const id = requestId ?? ++this._statusRequest;
    const projectName = this.selectedProject;
    this.loadingStatus = true;
    try {
      const data = await this.request({ action: "status", project_name: projectName });
      if (lifecycle !== this._lifecycle || id !== this._statusRequest || projectName !== this.selectedProject) return;
      this.applyStatus(data);
    } catch (error) {
      if (lifecycle !== this._lifecycle || id !== this._statusRequest || projectName !== this.selectedProject) return;
      if (!silent) notify(toastFrontendError, errorMessage(error, "Could not load repository status."));
    } finally {
      if (lifecycle === this._lifecycle && id === this._statusRequest) this.loadingStatus = false;
    }
  },

  applyStatus(data) {
    this.status = {
      project_name: data.project_name || this.selectedProject,
      project_path: data.project_path || "",
      root_git_repo: data.root_git_repo === true,
      repositories: Array.isArray(data.repositories) ? data.repositories : [],
      discovered: Array.isArray(data.discovered) ? data.discovered : [],
    };
  },

  isRepoBusy(folder, action = null) {
    const current = this.repoBusy[folder];
    return action ? current === action : Boolean(current);
  },

  isDiscoveredBusy(folder) {
    return Boolean(this.discoveredBusy[folder]);
  },

  remoteHref(url) {
    const value = String(url || "").trim();
    return /^https?:\/\//i.test(value) ? value : "";
  },

  shortHash(hash) {
    const value = String(hash || "");
    return value ? value.slice(0, 8) : "";
  },

  formatDate(value) {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  },

  trackingLabel(repository) {
    if (repository?.upstream_error) return "Upstream comparison unavailable";
    const parts = [];
    if (Number(repository?.ahead) > 0) parts.push(`${Number(repository.ahead)} ahead`);
    if (Number(repository?.behind) > 0) parts.push(`${Number(repository.behind)} behind`);
    if (!parts.length && repository?.tracking_branch) parts.push("Up to date with upstream");
    return parts.join(" · ");
  },

  async cloneRepository(event) {
    if (this.anyBusy || this.mutationLocked) return;
    const name = this.cloneName.trim();
    const url = this.cloneUrl.trim();
    if (!name || !url) {
      notify(toastFrontendWarning, "Enter a display name and Git URL.");
      return;
    }
    const form = event?.target?.closest?.("form") || event?.target;
    const tokenInput = form?.querySelector?.("#mrp-clone-token") || document.getElementById("mrp-clone-token");
    const token = tokenInput?.value || "";
    const payload = { action: "clone", project_name: this.selectedProject, name, url };
    if (token) payload.token = token;
    if (tokenInput) tokenInput.value = "";
    if (tokenInput) tokenInput.defaultValue = "";

    const lifecycle = this._lifecycle;
    const projectName = this.selectedProject;
    const requestId = ++this._statusRequest;
    this.cloneBusy = true;
    try {
      const data = await this.request(payload);
      if (lifecycle !== this._lifecycle || projectName !== this.selectedProject) return;
      this.applyStatus(data);
      this.cloneName = "";
      this.cloneUrl = "";
      notify(toastFrontendSuccess, `Cloned and registered ${name}.`);
    } catch (error) {
      if (lifecycle === this._lifecycle) notify(toastFrontendError, errorMessage(error, `Could not clone ${name}.`, token));
    } finally {
      if (tokenInput) tokenInput.value = "";
      if (tokenInput) tokenInput.defaultValue = "";
      if (lifecycle === this._lifecycle) {
        this.cloneBusy = false;
        this.loadingStatus = false;
        this._statusRequest = Math.max(this._statusRequest, requestId);
      }
    }
  },

  async registerDiscovered(repository) {
    const folder = folderOf(repository);
    if (!folder || this.mutationLocked || this.anyBusy) return;
    const lifecycle = this._lifecycle;
    const projectName = this.selectedProject;
    const requestId = ++this._statusRequest;
    this.discoveredBusy = { ...this.discoveredBusy, [folder]: true };
    try {
      const data = await this.request({ action: "register", project_name: projectName, folder });
      if (lifecycle !== this._lifecycle || projectName !== this.selectedProject) return;
      this.applyStatus(data);
      notify(toastFrontendSuccess, `Registered ${repository.name || folder}.`);
    } catch (error) {
      if (lifecycle === this._lifecycle) notify(toastFrontendError, errorMessage(error, `Could not register ${folder}.`));
    } finally {
      if (lifecycle === this._lifecycle) {
        const next = { ...this.discoveredBusy };
        delete next[folder];
        this.discoveredBusy = next;
        this.loadingStatus = false;
        this._statusRequest = Math.max(this._statusRequest, requestId);
      }
    }
  },

  async removeRepository(repository) {
    const folder = folderOf(repository);
    if (!folder || this.anyBusy || !this.selectedProject) return;
    const label = repository.name || folder;
    const lifecycle = this._lifecycle;
    const projectName = this.selectedProject;
    const confirmed = await showConfirmDialog({
      title: "Remove from management?",
      message: `Remove ${escapeHtml(label)} from this workspace's managed repositories? This only unregisters it. No files or Git history will be deleted.`,
      confirmText: "Remove from management",
      cancelText: "Keep repository",
      type: "warning",
    });
    if (!confirmed || this.anyBusy || lifecycle !== this._lifecycle || projectName !== this.selectedProject) return;

    const requestId = ++this._statusRequest;
    this.repoBusy = { ...this.repoBusy, [folder]: "remove" };
    try {
      const data = await this.request({ action: "remove", project_name: projectName, folder });
      if (lifecycle !== this._lifecycle || projectName !== this.selectedProject) return;
      this.applyStatus(data);
      notify(toastFrontendSuccess, `${label} was removed from management. Its files were not deleted.`);
    } catch (error) {
      if (lifecycle === this._lifecycle) notify(toastFrontendError, errorMessage(error, `Could not unregister ${label}.`));
    } finally {
      if (lifecycle === this._lifecycle) {
        const next = { ...this.repoBusy };
        delete next[folder];
        this.repoBusy = next;
        this.loadingStatus = false;
        this._statusRequest = Math.max(this._statusRequest, requestId);
      }
    }
  },

  operationMessage(action, folder, results) {
    const verb = { fetch: "Fetch", pull: "Pull", commit: "Commit", push: "Push" }[action] || action;
    const target = folder || "all repositories";
    if (!Array.isArray(results) || !results.length) return `${verb} completed for ${target}.`;
    const failures = results.filter((result) => !result?.ok);
    const detail = results.map((result) => `${result.folder}: ${result.message || (result.ok ? "OK" : "Failed")}`).join(" · ");
    if (!failures.length) return `${verb} succeeded for ${target}. ${detail}`;
    if (failures.length === results.length) return `${verb} failed for ${target}. ${detail}`;
    return `${verb} completed with ${failures.length} failure(s) for ${target}. ${detail}`;
  },

  async runGitAction(action, folder = null) {
    if (!["fetch", "pull", "commit", "push"].includes(action)) return;
    if (!this.selectedProject || this.anyBusy || this.loadingStatus) return;
    if (action !== "fetch" && this.mutationLocked) return;
    let commitMessage = "";
    if (action === "commit") {
      commitMessage = String(this.commitDrafts?.[folder] || "").trim();
      if (!commitMessage) {
        notify(toastFrontendWarning, "Enter a commit message first.");
        return;
      }
    }
    const lifecycle = this._lifecycle;
    const projectName = this.selectedProject;
    const requestId = ++this._statusRequest;
    if (folder) this.repoBusy = { ...this.repoBusy, [folder]: action };
    else this.allBusy = { ...this.allBusy, [action]: true };

    try {
      const payload = { action, project_name: projectName };
      if (folder) payload.folder = folder;
      if (action === "commit") payload.commit_message = commitMessage;
      const data = await this.request(payload);
      if (lifecycle !== this._lifecycle || projectName !== this.selectedProject) return;
      this.applyStatus(data);
      const results = Array.isArray(data.results) ? data.results : [];
      const failures = results.filter((result) => !result?.ok);
      if (action === "commit" && !failures.length) {
        const drafts = { ...this.commitDrafts };
        delete drafts[folder];
        this.commitDrafts = drafts;
      }
      const message = this.operationMessage(action, folder, results);
      if (failures.length === results.length && results.length) notify(toastFrontendError, message);
      else if (failures.length) notify(toastFrontendWarning, message);
      else notify(toastFrontendSuccess, message);
    } catch (error) {
      if (lifecycle === this._lifecycle) notify(toastFrontendError, errorMessage(error, `Could not ${action} ${folder || "repositories"}.`));
    } finally {
      if (lifecycle === this._lifecycle) {
        if (folder) {
          const next = { ...this.repoBusy };
          delete next[folder];
          this.repoBusy = next;
        } else {
          this.allBusy = { ...this.allBusy, [action]: false };
        }
        this.loadingStatus = false;
        this._statusRequest = Math.max(this._statusRequest, requestId);
      }
    }
  },
});
