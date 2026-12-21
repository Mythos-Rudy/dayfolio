import { api, setUnauthorizedHandler } from "./api.js";
import { escapeHtml } from "./markdown.js";
import {
  applyBootstrapData,
  getCurrentGridRange,
  initMonthFromToday,
  showToast,
  state,
  statusLabel,
} from "./state.js";
import { initCalendarView, renderCalendarWorkspace } from "./calendarView.js";
import {
  initDrawerBackdrop,
  openItemDrawer,
  refreshOpenDayDrawer,
  refreshOpenItemIfClean,
  setDrawerMutateHandler,
} from "./detailDrawer.js";
import { initSettingsView, renderSettingsView } from "./settingsView.js";

let initializedMonth = false;
let searchDebounce = null;

function setSyncState(mode, label) {
  const indicator = document.getElementById("sync-indicator");
  const textEl = document.getElementById("sync-text");
  if (!indicator || !textEl) return;
  indicator.classList.remove("syncing", "error");
  if (mode === "syncing") indicator.classList.add("syncing");
  if (mode === "error") indicator.classList.add("error");
  textEl.textContent = label;
}

function showAuthGate() {
  document.getElementById("auth-gate").classList.remove("hidden");
  setTimeout(() => document.getElementById("auth-password").focus(), 30);
}

function hideAuthGate() {
  document.getElementById("auth-gate").classList.add("hidden");
}

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-pill").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.view === viewName);
  });
  document.querySelectorAll(".view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${viewName}`);
  });
  if (viewName === "calendar") renderCalendarWorkspace();
  if (viewName === "settings") renderSettingsView();
}

async function reloadAll({ silent = false } = {}) {
  if (!silent) setSyncState("syncing", "同步中…");
  try {
    let startDate = null;
    let endDate = null;
    if (initializedMonth) {
      const range = getCurrentGridRange();
      startDate = range.startDate;
      endDate = range.endDate;
    }

    const data = await api.bootstrap(startDate, endDate);
    applyBootstrapData(data);

    if (!initializedMonth) {
      initMonthFromToday(data.today);
      initializedMonth = true;
      // Fetch exact schedule & weekly-goal range for current month grid
      const range = getCurrentGridRange();
      const [schedRes, wgRes] = await Promise.all([
        api.listSchedules(range.startDate, range.endDate),
        api.listWeeklyGoals(range.startDate, range.endDate),
      ]);
      state.schedules = schedRes.schedules || [];
      state.weeklyGoals = new Map(
        (wgRes.weekly_goals || []).map((wg) => [wg.week_start_date, wg.content || ""])
      );
    }

    renderCalendarWorkspace();
    if (state.activeView === "settings") renderSettingsView();
    refreshOpenDayDrawer();
    await refreshOpenItemIfClean();

    setSyncState("ok", "已同步");
  } catch (err) {
    setSyncState("error", "同步异常");
    if (!silent && err.status !== 401) {
      showToast(err.message || "加载数据失败", { type: "error" });
    }
  }
}

function initGlobalSearch() {
  const input = document.getElementById("global-search-input");
  const dropdown = document.getElementById("global-search-dropdown");

  // "/" shortcut to focus search
  document.addEventListener("keydown", (e) => {
    if (
      e.key === "/" &&
      document.activeElement.tagName !== "INPUT" &&
      document.activeElement.tagName !== "TEXTAREA" &&
      document.activeElement.tagName !== "SELECT"
    ) {
      e.preventDefault();
      input.focus();
    }
  });

  async function runSearch() {
    const q = input.value.trim();
    if (!q) {
      dropdown.classList.add("hidden");
      return;
    }
    try {
      const res = await api.listItems({ q, include_shelved: true, include_deleted: true });
      const hits = res.items || [];
      dropdown.classList.remove("hidden");
      if (!hits.length) {
        dropdown.innerHTML = `<div class="empty-state" style="padding:16px;">未找到包含「${escapeHtml(q)}」的事项或备注</div>`;
        return;
      }
      dropdown.innerHTML = `
        <div class="search-result-header">
          <span>搜索结果（含已搁置与回收区）</span>
          <span>${hits.length} 条</span>
        </div>
        ${hits
          .slice(0, 20)
          .map(
            (it) => `
          <div class="search-result-item" data-search-hit="${it.id}">
            <span class="color-swatch-dot" style="background:${escapeHtml(it.effective_color)};margin-top:5px;"></span>
            <div style="min-width:0;flex:1;">
              <div class="search-result-title">${escapeHtml(it.title)}</div>
              <div class="search-result-meta">
                <span class="status-badge ${escapeHtml(it.status)}">${statusLabel(it.status)}</span>
                ${it.parent_path.length ? `<span>${escapeHtml(it.parent_path.join(" / "))}</span>` : ""}
                ${it.schedule_total > 0 ? `<span>${it.schedule_done}/${it.schedule_total} 排期</span>` : ""}
              </div>
            </div>
          </div>`
          )
          .join("")}
      `;
      dropdown.querySelectorAll("[data-search-hit]").forEach((row) => {
        row.onclick = () => {
          dropdown.classList.add("hidden");
          input.value = "";
          openItemDrawer(row.dataset.searchHit);
        };
      });
    } catch {
      dropdown.classList.add("hidden");
    }
  }

  input.addEventListener("input", () => {
    if (searchDebounce) clearTimeout(searchDebounce);
    searchDebounce = setTimeout(runSearch, 200);
  });

  input.addEventListener("focus", () => {
    if (input.value.trim()) runSearch();
  });

  document.addEventListener("click", (e) => {
    if (!document.getElementById("global-search-wrap").contains(e.target)) {
      dropdown.classList.add("hidden");
    }
  });
}

function initDualPcAutoSync() {
  // Automatically pull fresh data when switching back to this tab (company PC <-> home PC)
  let lastSyncAt = Date.now();
  const maybeSync = () => {
    if (!state.authenticated) return;
    if (document.visibilityState && document.visibilityState !== "visible") return;
    const now = Date.now();
    if (now - lastSyncAt < 2500) return;
    lastSyncAt = now;
    reloadAll({ silent: true });
  };
  window.addEventListener("focus", maybeSync);
  document.addEventListener("visibilitychange", maybeSync);
}

async function bootstrapApp() {
  setUnauthorizedHandler(() => {
    state.authenticated = false;
    showAuthGate();
  });

  // Navigation wiring
  document.querySelectorAll(".nav-pill").forEach((pill) => {
    pill.addEventListener("click", () => switchView(pill.dataset.view));
  });
  document.getElementById("brand-home").addEventListener("click", () => switchView("calendar"));

  // Auth form wiring
  document.getElementById("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("auth-error");
    errEl.classList.add("hidden");
    const pw = document.getElementById("auth-password").value;
    try {
      await api.login(pw);
      state.authenticated = true;
      document.getElementById("auth-password").value = "";
      hideAuthGate();
      document.getElementById("btn-logout").classList.toggle("hidden", !state.authEnabled);
      await reloadAll();
    } catch (err) {
      errEl.textContent = err.message || "登录失败";
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    await api.logout();
    state.authenticated = false;
    showAuthGate();
  });

  initDrawerBackdrop();
  setDrawerMutateHandler(() => reloadAll({ silent: true }));
  initCalendarView({ reloadAll });
  initSettingsView({ reloadAll });
  initGlobalSearch();
  initDualPcAutoSync();

  // Check Auth Status
  try {
    const authStatus = await api.authStatus();
    state.authEnabled = Boolean(authStatus.auth_enabled);
    state.authenticated = Boolean(authStatus.authenticated);
    document.getElementById("btn-logout").classList.toggle("hidden", !state.authEnabled || !state.authenticated);
    if (!state.authenticated) {
      showAuthGate();
      return;
    }
    await reloadAll();
  } catch (err) {
    setSyncState("error", "连接失败");
    showToast("无法连接到工作日历本地服务", { type: "error" });
  }
}

bootstrapApp();
