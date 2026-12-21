export class ApiError extends Error {
  constructor(message, status = 500, code = "API_ERROR", data = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.data = data;
  }
}

let onUnauthorizedCallback = null;

export function setUnauthorizedHandler(fn) {
  onUnauthorizedCallback = fn;
}

async function request(url, options = {}) {
  const opts = {
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  };
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(url, opts);
  let data = {};
  const text = await resp.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { error: text };
    }
  }
  if (!resp.ok) {
    if (resp.status === 401 && onUnauthorizedCallback && !url.startsWith("/api/auth/")) {
      onUnauthorizedCallback();
    }
    throw new ApiError(
      data.error || `请求失败 (${resp.status})`,
      resp.status,
      data.code || "HTTP_ERROR",
      data
    );
  }
  return data;
}

export const api = {
  // Auth
  authStatus: () => request("/api/auth/status"),
  login: (password) => request("/api/auth/login", { method: "POST", body: { password } }),
  logout: () => request("/api/auth/logout", { method: "POST" }),

  // Bootstrap & Schedules
  bootstrap: (startDate, endDate) => {
    const qs = new URLSearchParams();
    if (startDate) qs.set("start_date", startDate);
    if (endDate) qs.set("end_date", endDate);
    return request(`/api/bootstrap?${qs.toString()}`);
  },
  listSchedules: (startDate, endDate) => {
    const qs = new URLSearchParams({ start_date: startDate, end_date: endDate });
    return request(`/api/schedules?${qs.toString()}`);
  },

  // Items
  listItems: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
    });
    return request(`/api/items?${qs.toString()}`);
  },
  getItem: (id) => request(`/api/items/${encodeURIComponent(id)}`),
  createItem: (payload) => request("/api/items", { method: "POST", body: payload }),
  quickCreateOnDate: (payload) => request("/api/items/quick-on-date", { method: "POST", body: payload }),
  updateItem: (id, payload) => request(`/api/items/${encodeURIComponent(id)}`, { method: "PATCH", body: payload }),
  togglePin: (id, isPinned) =>
    request(`/api/items/${encodeURIComponent(id)}/pin`, {
      method: "POST",
      body: isPinned === undefined ? {} : { is_pinned: isPinned },
    }),
  moveToTop: (id) => request(`/api/items/${encodeURIComponent(id)}/move-to-top`, { method: "POST", body: {} }),
  reorderPool: (orderedIds, isPinned, movedItemId) =>
    request("/api/items/reorder-pool", {
      method: "POST",
      body: { ordered_ids: orderedIds, is_pinned: isPinned, moved_item_id: movedItemId },
    }),
  reorderTree: (parentId, orderedIds) =>
    request("/api/items/reorder-tree", {
      method: "POST",
      body: { parent_id: parentId, ordered_ids: orderedIds },
    }),
  setItemStatus: (id, status, extra = {}) =>
    request(`/api/items/${encodeURIComponent(id)}/status`, {
      method: "POST",
      body: { status, ...extra },
    }),

  // Schedules
  addSchedule: (itemId, planDate) =>
    request("/api/schedules", { method: "POST", body: { item_id: itemId, plan_date: planDate } }),
  moveSchedule: (scheduleId, targetDate) =>
    request(`/api/schedules/${encodeURIComponent(scheduleId)}/move`, {
      method: "PATCH",
      body: { target_date: targetDate },
    }),
  reorderDaySchedules: (planDate, orderedIds) =>
    request("/api/schedules/reorder-day", {
      method: "POST",
      body: { plan_date: planDate, ordered_ids: orderedIds },
    }),
  toggleScheduleDone: (scheduleId, isDone) =>
    request(`/api/schedules/${encodeURIComponent(scheduleId)}/toggle-done`, {
      method: "POST",
      body: isDone === undefined ? {} : { is_done: isDone },
    }),
  cancelSchedule: (scheduleId) =>
    request(`/api/schedules/${encodeURIComponent(scheduleId)}`, { method: "DELETE" }),
  restoreSchedule: (scheduleId) =>
    request(`/api/schedules/${encodeURIComponent(scheduleId)}/restore`, { method: "POST", body: {} }),

  // Weekly Goals (independent plain-text checklist per week)
  listWeeklyGoals: (startDate, endDate) => {
    const qs = new URLSearchParams();
    if (startDate) qs.set("start_date", startDate);
    if (endDate) qs.set("end_date", endDate);
    return request(`/api/weekly-goals?${qs.toString()}`);
  },
  saveWeeklyGoal: (weekStartDate, content) =>
    request(`/api/weekly-goals/${encodeURIComponent(weekStartDate)}`, {
      method: "PUT",
      body: { content },
    }),

  // Tags
  listTags: () => request("/api/tags"),
  createTag: (name) => request("/api/tags", { method: "POST", body: { name } }),
  renameTag: (id, name) => request(`/api/tags/${encodeURIComponent(id)}`, { method: "PATCH", body: { name } }),
  deleteTag: (id) => request(`/api/tags/${encodeURIComponent(id)}`, { method: "DELETE" }),

  // Settings, Snapshots & Backup
  getSettings: () => request("/api/settings"),
  updateSettings: (payload) => request("/api/settings", { method: "PUT", body: payload }),
  listSnapshots: () => request("/api/snapshots"),
  createSnapshot: () => request("/api/snapshots", { method: "POST", body: {} }),
  exportBackup: () => request("/api/backup/export"),
  previewBackup: (backup) => request("/api/backup/preview", { method: "POST", body: { backup } }),
  importBackup: (backup, defaultStrategy = "keep_local", conflictOverrides = {}, importSettings = true) =>
    request("/api/backup/import", {
      method: "POST",
      body: {
        backup,
        default_strategy: defaultStrategy,
        conflict_overrides: conflictOverrides,
        import_settings: importSettings,
      },
    }),
};
