import { escapeHtml } from "./markdown.js";

export const state = {
  authEnabled: false,
  authenticated: true,
  activeView: "calendar", // calendar | tree | settings
  today: "",
  year: 2026,
  month: 12, // 1..12
  settings: {
    timezone: "Asia/Shanghai",
    week_start_day: 1,
    auto_shelve_workdays: 7,
  },
  curatedColors: [],
  tags: [],
  items: [],
  itemsById: new Map(),
  schedules: [],
  weeklyGoals: new Map(), // week_start_date -> content string

  // Calendar / Pool UI state
  poolStatus: "todo", // todo | done | shelved | deleted
  filterRootId: "",
  filterTagId: "",
  calendarDoneOnly: false,

  // Active drag state
  dragPayload: null, // { type: 'pool-item' | 'calendar-schedule', itemId, scheduleId?, fromDate?, isPinned? }

  // Open drawer state
  openItemId: null,
  openDayDate: null,
  drawerHasUnsavedEdits: false,
};

const listeners = new Set();

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function notify(reason = "update") {
  for (const fn of listeners) {
    fn(reason);
  }
}

export function applyBootstrapData(data) {
  state.today = data.today;
  state.settings = data.settings;
  state.curatedColors = data.curated_colors || [];
  state.tags = data.tags || [];
  state.items = data.items || [];
  state.itemsById = new Map(state.items.map((it) => [it.id, it]));
  state.schedules = data.schedules || [];
  if (Array.isArray(data.weekly_goals)) {
    state.weeklyGoals = new Map(
      data.weekly_goals.map((wg) => [wg.week_start_date, wg.content || ""])
    );
  }
}

export function initMonthFromToday(todayYmd) {
  const [y, m] = todayYmd.split("-").map(Number);
  state.year = y;
  state.month = m;
}

// Date Utilities (pure YYYY-MM-DD, timezone-safe)
export function formatYmd(year, month, day) {
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

export function parseYmdParts(ymd) {
  const [y, m, d] = ymd.split("-").map(Number);
  return { year: y, month: m, day: d };
}

export function getMonthGridDates(year, month, weekStartDay = 1) {
  // Always produce 6 full weeks (42 days) or 5 weeks (35 days) covering the entire month cleanly
  const firstDay = new Date(Date.UTC(year, month - 1, 1));
  const lastDay = new Date(Date.UTC(year, month, 0));
  const firstDow = firstDay.getUTCDay(); // 0=Sun .. 6=Sat

  let leading = 0;
  if (weekStartDay === 1) {
    // Monday start: Mon(1)->0, Tue(2)->1, ..., Sun(0)->6
    leading = (firstDow + 6) % 7;
  } else {
    // Sunday start: Sun(0)->0, Mon(1)->1, ...
    leading = firstDow;
  }

  const daysInMonth = lastDay.getUTCDate();
  const totalCells = leading + daysInMonth <= 35 ? 35 : 42;
  const startUtc = new Date(Date.UTC(year, month - 1, 1 - leading));

  const cells = [];
  for (let i = 0; i < totalCells; i++) {
    const d = new Date(startUtc.getTime() + i * 86400000);
    const y = d.getUTCFullYear();
    const m = d.getUTCMonth() + 1;
    const day = d.getUTCDate();
    const dow = d.getUTCDay(); // 0=Sun, 6=Sat
    cells.push({
      ymd: formatYmd(y, m, day),
      year: y,
      month: m,
      day,
      dow,
      isCurrentMonth: y === year && m === month,
      isWeekend: dow === 0 || dow === 6,
    });
  }
  return cells;
}

export function getCurrentGridRange() {
  const cells = getMonthGridDates(state.year, state.month, state.settings.week_start_day || 1);
  return {
    startDate: cells[0].ymd,
    endDate: cells[cells.length - 1].ymd,
    cells,
  };
}

export function getWeekdayLabels(weekStartDay = 1) {
  if (weekStartDay === 7) {
    return [
      { label: "周日", isWeekend: true },
      { label: "周一", isWeekend: false },
      { label: "周二", isWeekend: false },
      { label: "周三", isWeekend: false },
      { label: "周四", isWeekend: false },
      { label: "周五", isWeekend: false },
      { label: "周六", isWeekend: true },
    ];
  }
  return [
    { label: "周一", isWeekend: false },
    { label: "周二", isWeekend: false },
    { label: "周三", isWeekend: false },
    { label: "周四", isWeekend: false },
    { label: "周五", isWeekend: false },
    { label: "周六", isWeekend: true },
    { label: "周日", isWeekend: true },
  ];
}

export function statusLabel(status) {
  switch (status) {
    case "todo":
      return "待办";
    case "done":
      return "已完成";
    case "shelved":
      return "已搁置";
    case "deleted":
      return "已删除";
    default:
      return status;
  }
}

// Toast & 5-second Undo Bar
export function showToast(message, { type = "info", undoLabel = null, onUndo = null, duration = 3200 } = {}) {
  const region = document.getElementById("toast-region");
  if (!region) return;
  const el = document.createElement("div");
  el.className = `toast ${type === "error" ? "toast-error" : ""}`;
  const effectiveDuration = onUndo ? 5000 : duration;

  el.innerHTML = `
    <span>${escapeHtml(message)}</span>
    ${onUndo ? `<button type="button" class="toast-undo-btn">${escapeHtml(undoLabel || "撤销")}</button>` : ""}
    ${onUndo ? `<div class="toast-progress"></div>` : ""}
  `;

  let timer = null;
  const dismiss = () => {
    if (timer) clearTimeout(timer);
    if (el.parentNode) el.parentNode.removeChild(el);
  };

  if (onUndo) {
    const undoBtn = el.querySelector(".toast-undo-btn");
    undoBtn.addEventListener("click", async () => {
      dismiss();
      try {
        await onUndo();
      } catch (err) {
        showToast(err.message || "撤销失败", { type: "error" });
      }
    });
  }

  region.appendChild(el);
  timer = setTimeout(dismiss, effectiveDuration);
}

// Generic Non-blocking Floating Modal Helper (does NOT block or blur main UI)
export function openModal(htmlContent, onMount) {
  const backdrop = document.getElementById("modal-backdrop");
  const card = document.getElementById("modal-card");
  card.innerHTML = `<button type="button" class="modal-close-corner" id="modal-corner-close" title="关闭 (Esc)">✕</button>${htmlContent}`;
  backdrop.classList.remove("hidden");

  const close = () => {
    backdrop.classList.add("hidden");
    card.innerHTML = "";
  };

  const cornerBtn = card.querySelector("#modal-corner-close");
  if (cornerBtn) cornerBtn.onclick = close;

  if (onMount) {
    onMount({ card, close });
  }
  return close;
}

export function closeModal() {
  const backdrop = document.getElementById("modal-backdrop");
  const card = document.getElementById("modal-card");
  if (backdrop) backdrop.classList.add("hidden");
  if (card) card.innerHTML = "";
}
