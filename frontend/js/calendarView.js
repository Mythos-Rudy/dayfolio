import { api } from "./api.js";
import { escapeHtml } from "./markdown.js";
import {
  getCurrentGridRange,
  getWeekdayLabels,
  openModal,
  showToast,
  state,
  statusLabel,
} from "./state.js";
import { confirmSoftDeleteItem, openDayDrawer, openItemDrawer } from "./detailDrawer.js";

let onReloadAll = null;

// Persist collapsed node IDs in localStorage (default: expanded so children are immediately visible)
const COLLAPSE_STORAGE_KEY = "wc_collapsed_tree_ids";
const collapsedIds = new Set(loadCollapsedIds());
let addingChildParentId = null;
let editingTitleItemId = null;
let titleClickTimer = null;

function loadCollapsedIds() {
  try {
    const raw = localStorage.getItem(COLLAPSE_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function saveCollapsedIds() {
  try {
    localStorage.setItem(COLLAPSE_STORAGE_KEY, JSON.stringify(Array.from(collapsedIds)));
  } catch {
    // ignore storage errors
  }
}

export function initCalendarView({ reloadAll }) {
  onReloadAll = reloadAll;

  // Quick-add root item to top of unpinned pool
  const quickForm = document.getElementById("pool-quick-add-form");
  const quickInput = document.getElementById("pool-quick-add-input");
  quickForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = quickInput.value.trim();
    if (!title) return;
    quickInput.disabled = true;
    try {
      await api.createItem({ title });
      quickInput.value = "";
      state.poolStatus = "todo";
      await onReloadAll();
    } catch (err) {
      showToast(err.message || "创建失败", { type: "error" });
    } finally {
      quickInput.disabled = false;
      quickInput.focus();
    }
  });

  // Pool status tabs
  document.querySelectorAll("[data-pool-status]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.poolStatus = tab.dataset.poolStatus;
      addingChildParentId = null;
      renderCalendarWorkspace();
    });
  });

  // Pool filters & Tag Manager button
  const rootSel = document.getElementById("filter-root");
  const tagSel = document.getElementById("filter-tag");
  const clearBtn = document.getElementById("btn-clear-filters");
  const manageTagsBtn = document.getElementById("btn-manage-tags");

  rootSel.addEventListener("change", () => {
    state.filterRootId = rootSel.value;
    renderCalendarWorkspace();
  });
  tagSel.addEventListener("change", () => {
    state.filterTagId = tagSel.value;
    renderCalendarWorkspace();
  });
  clearBtn.addEventListener("click", () => {
    state.filterRootId = "";
    state.filterTagId = "";
    renderCalendarWorkspace();
  });
  manageTagsBtn.addEventListener("click", () => openTagManagerModal());

  // Month Navigation
  document.getElementById("btn-prev-month").addEventListener("click", async () => {
    if (state.month === 1) {
      state.year -= 1;
      state.month = 12;
    } else {
      state.month -= 1;
    }
    await onReloadAll();
  });
  document.getElementById("btn-next-month").addEventListener("click", async () => {
    if (state.month === 12) {
      state.year += 1;
      state.month = 1;
    } else {
      state.month += 1;
    }
    await onReloadAll();
  });
  document.getElementById("btn-today").addEventListener("click", async () => {
    if (state.today) {
      const [y, m] = state.today.split("-").map(Number);
      state.year = y;
      state.month = m;
      await onReloadAll();
    }
  });
  document.getElementById("month-jump-input").addEventListener("change", async (e) => {
    const val = e.target.value;
    if (!val || !/^\d{4}-\d{2}$/.test(val)) return;
    const [y, m] = val.split("-").map(Number);
    state.year = y;
    state.month = m;
    await onReloadAll();
  });

  const doneOnlyToggle = document.getElementById("calendar-done-only-toggle");
  if (doneOnlyToggle) {
    doneOnlyToggle.addEventListener("change", () => {
      state.calendarDoneOnly = doneOnlyToggle.checked;
      renderMonthCalendar();
      if (state.openDayDate) {
        // Keep open day drawer consistent if currently open
        openDayDrawer(state.openDayDate);
      }
    });
  }
}

function matchesActiveFilters(item) {
  if (state.filterRootId && item.root_id !== state.filterRootId) return false;
  if (state.filterTagId && !item.effective_tag_ids.includes(state.filterTagId)) return false;
  return true;
}

function matchesScheduleFilters(sched) {
  if (state.calendarDoneOnly && !sched.is_done) return false;
  if (state.filterRootId && sched.root_id !== state.filterRootId) return false;
  if (state.filterTagId && !(sched.effective_tag_ids || []).includes(state.filterTagId)) return false;
  return true;
}

export function renderCalendarWorkspace() {
  renderPoolFiltersAndCounts();
  renderPoolList();
  renderMonthCalendar();
}

function renderPoolFiltersAndCounts() {
  const counts = { todo: 0, done: 0, shelved: 0, deleted: 0 };
  for (const it of state.items) {
    if (!matchesActiveFilters(it)) continue;
    if (counts[it.status] !== undefined) counts[it.status] += 1;
  }
  for (const st of Object.keys(counts)) {
    const el = document.getElementById(`count-${st}`);
    if (el) el.textContent = String(counts[st]);
  }

  document.querySelectorAll("[data-pool-status]").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.poolStatus === state.poolStatus);
  });

  const rootSel = document.getElementById("filter-root");
  const roots = state.items
    .filter((it) => !it.parent_id && it.status !== "deleted")
    .sort((a, b) => a.title.localeCompare(b.title, "zh-CN"));
  rootSel.innerHTML =
    '<option value="">全部项目</option>' +
    roots
      .map(
        (r) =>
          `<option value="${escapeHtml(r.id)}" ${r.id === state.filterRootId ? "selected" : ""}>${escapeHtml(
            r.title
          )}</option>`
      )
      .join("");

  const tagSel = document.getElementById("filter-tag");
  tagSel.innerHTML =
    '<option value="">全部标签</option>' +
    state.tags
      .map(
        (t) =>
          `<option value="${escapeHtml(t.id)}" ${t.id === state.filterTagId ? "selected" : ""}># ${escapeHtml(
            t.name
          )}</option>`
      )
      .join("");

  const clearBtn = document.getElementById("btn-clear-filters");
  clearBtn.classList.toggle("hidden", !state.filterRootId && !state.filterTagId);

  const wdHint = document.getElementById("hint-workdays");
  if (wdHint) wdHint.textContent = String(state.settings.auto_shelve_workdays || 7);
}

// =========================================================================
// Single-Line Collapsible Tree inside Left Todo Rail (All Status Lists)
// =========================================================================
function buildTreeWithAncestors(matchedItems) {
  const matchedIdSet = new Set(matchedItems.map((it) => it.id));
  const displayIdSet = new Set(matchedIdSet);

  // Include ALL direct ancestor parent nodes so sub-items keep their original tree structure
  for (const it of matchedItems) {
    for (const ancId of it.ancestor_ids || []) {
      if (state.itemsById.has(ancId)) {
        displayIdSet.add(ancId);
      }
    }
  }

  // Keep consistent Todo-list ordering (pool_sort_order DESC) across all lists
  const displayItems = state.items
    .filter((it) => displayIdSet.has(it.id))
    .sort((a, b) => Number(b.pool_sort_order) - Number(a.pool_sort_order));

  const childrenMap = new Map();
  const topNodes = [];

  for (const it of displayItems) {
    if (it.parent_id && displayIdSet.has(it.parent_id)) {
      if (!childrenMap.has(it.parent_id)) childrenMap.set(it.parent_id, []);
      childrenMap.get(it.parent_id).push(it);
    } else {
      topNodes.push(it);
    }
  }

  return { topNodes, childrenMap, matchedIdSet };
}

function renderInlineChildInput(parentId) {
  return `
    <form class="inline-child-form" data-inline-child-form="${parentId}">
      <input
        type="text"
        class="inline-child-input"
        id="inline-child-input"
        placeholder="输入子项目名称，回车创建，Esc 取消…"
        autocomplete="off"
        required
      />
      <button type="submit" class="btn btn-primary btn-xs">添加</button>
      <button type="button" class="mini-act-btn" data-cancel-inline-child title="取消">×</button>
    </form>
  `;
}

function renderPoolTreeNode(it, childrenMap, matchedIdSet, level = 0) {
  const kids = childrenMap.get(it.id) || [];
  const isMatched = matchedIdSet.has(it.id);
  const isContextAncestor = !isMatched;
  const isAddingHere = addingChildParentId === it.id;
  const hasChildrenArea = kids.length > 0 || isAddingHere;
  const isExpanded = !collapsedIds.has(it.id) || isAddingHere;
  const isTodoTab = state.poolStatus === "todo";
  const isDoneTab = state.poolStatus === "done";
  const canAddChild = it.status !== "deleted" && it.depth < 3 && (isTodoTab || isDoneTab);

  const schedBadge =
    it.schedule_total > 0
      ? `<span class="pool-row-sched ${it.schedule_done === it.schedule_total ? "all-done" : ""}" data-open-item="${
          it.id
        }" style="cursor:pointer;" title="排期完成 ${it.schedule_done}/${it.schedule_total}（点击查看详情）">${
          it.schedule_done
        }/${it.schedule_total}</span>`
      : "";

  let inlineSuffix = schedBadge;
  if (isContextAncestor) {
    inlineSuffix += `<span class="pool-row-reason muted" title="直系父节点（当前状态：${statusLabel(it.status)}）">${statusLabel(
      it.status
    )}</span>`;
  } else if (it.status === "todo") {
    if (it.has_notes) {
      inlineSuffix += `<span class="pool-row-note-dot" data-open-item="${it.id}" style="cursor:pointer;" title="含 Markdown 备注（点击查看详情）"></span>`;
    }
    if (level === 0 && it.direct_tags && it.direct_tags.length > 0) {
      inlineSuffix += `<span class="pool-row-inline-tag" title="标签：${escapeHtml(
        it.direct_tags.map((t) => "#" + t.name).join(" ")
      )}">#${escapeHtml(it.direct_tags[0].name)}</span>`;
    }
  } else if (it.status === "done") {
    const shortDate = (it.completed_date || "").slice(5);
    if (shortDate) inlineSuffix += `<span class="pool-row-reason muted">${escapeHtml(shortDate)}</span>`;
  } else if (it.status === "shelved") {
    inlineSuffix +=
      it.shelve_reason === "auto_7wd"
        ? '<span class="pool-row-reason" title="7 工作日无进度自动搁置">7日搁置</span>'
        : '<span class="pool-row-reason muted">已搁置</span>';
  } else if (it.status === "deleted") {
    inlineSuffix += '<span class="pool-row-reason muted">已删除</span>';
  }

  const chevronHtml =
    kids.length > 0
      ? `<button type="button" class="tree-chevron-btn ${isExpanded ? "expanded" : ""}" data-toggle-expand="${
          it.id
        }" title="${isExpanded ? "收起子项目" : `展开 ${kids.length} 个子项目`}">
          <svg viewBox="0 0 12 12" width="10" height="10" fill="none">
            <path d="M4 2.5L8 6L4 9.5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>`
      : '<span class="tree-chevron-spacer"></span>';

  const isEditingHere = editingTitleItemId === it.id;

  const actionsHtml = isEditingHere
    ? ""
    : isContextAncestor
    ? canAddChild
      ? `<div class="pool-row-actions">
          <button type="button" class="mini-act-btn" data-act-add-child="${it.id}" title="在此项目下追加子项目">+</button>
        </div>`
      : ""
    : isTodoTab && it.status === "todo"
    ? `
      <div class="pool-row-actions">
        ${
          canAddChild
            ? `<button type="button" class="mini-act-btn" data-act-add-child="${it.id}" title="添加子项目">+</button>`
            : ""
        }
        ${
          level === 0
            ? `<button type="button" class="mini-act-btn ${it.is_pinned ? "active" : ""}" data-act-pin="${
                it.id
              }" title="${it.is_pinned ? "取消置顶" : "置顶"}">📌</button>`
            : ""
        }
        <button type="button" class="mini-act-btn" data-act-top="${it.id}" title="移到顶部">↑</button>
        <button type="button" class="mini-act-btn" data-act-done="${it.id}" title="标为已完成（递归同步子项目）">✓</button>
        <button type="button" class="mini-act-btn" data-act-shelve="${it.id}" title="手动搁置（递归同步子项目）">⏸</button>
        <button type="button" class="mini-act-btn danger" data-act-del="${it.id}" title="移入回收区">×</button>
      </div>`
    : `<div style="display:flex;align-items:center;gap:3px;flex-shrink:0;">
        ${
          canAddChild
            ? `<button type="button" class="mini-act-btn" data-act-add-child="${it.id}" title="追加新子项目（自动复原直系父项目到待办）">+</button>`
            : ""
        }
        <button type="button" class="pool-row-restore-btn" data-act-restore="${it.id}" title="恢复到待办顶部（含关联子项目）">${
          it.status === "done" ? "重开" : "恢复"
        }</button>
      </div>`;

  const titleTooltip =
    (it.parent_path.length ? it.parent_path.join(" / ") + " / " : "") +
    it.title +
    (it.status !== "deleted" ? "（单击打开详情，双击直接改名，拖到月历排期）" : "（单击查看详情）");

  const rowMainHtml = isEditingHere
    ? `<input
        type="text"
        class="pool-inline-title-input"
        id="pool-inline-title-input"
        data-editing-item-id="${it.id}"
        value="${escapeHtml(it.title)}"
        autocomplete="off"
      />`
    : `<div class="pool-row-main">
        <span class="pool-row-title" data-title-item="${it.id}" data-can-rename="${
        it.status !== "deleted" ? "1" : "0"
      }" title="${escapeHtml(titleTooltip)}">${escapeHtml(it.title)}</span>
        ${inlineSuffix}
      </div>`;

  const canDrag = it.status !== "deleted" && !isEditingHere;
  const hasCustomColor = Boolean(it.effective_color && it.effective_color.toUpperCase() !== "#111111");

  return `
    <div class="pool-tree-node" data-tree-node-id="${it.id}">
      <div
        class="pool-row ${it.is_pinned && level === 0 && isTodoTab && isMatched ? "is-pinned" : ""} ${
    level > 0 ? "is-child" : ""
  } ${isContextAncestor ? "is-context-ancestor" : ""} ${hasCustomColor ? "has-color" : ""}"
        style="--item-color:${escapeHtml(it.effective_color)}"
        draggable="${canDrag ? "true" : "false"}"
        data-pool-item-id="${it.id}"
        data-pool-parent-id="${it.parent_id || ""}"
        data-pool-pinned="${it.is_pinned ? "1" : "0"}"
        data-pool-depth="${it.depth}"
      >
        ${chevronHtml}
        <span class="pool-color-dot"></span>
        ${rowMainHtml}
        ${actionsHtml}
      </div>
      ${
        hasChildrenArea && isExpanded
          ? `<div class="pool-tree-children" data-children-of="${it.id}">
              ${isAddingHere ? renderInlineChildInput(it.id) : ""}
              ${kids.map((k) => renderPoolTreeNode(k, childrenMap, matchedIdSet, level + 1)).join("")}
            </div>`
          : ""
      }
    </div>
  `;
}

function renderPoolList() {
  const container = document.getElementById("pool-list-container");
  const filtered = state.items.filter(
    (it) => it.status === state.poolStatus && matchesActiveFilters(it)
  );

  if (filtered.length === 0) {
    const emptyMsg = {
      todo: "待办池很清爽，上方输入回车即可记一条，或直接点击月历格子「+」新增。",
      done: "暂无已完成事项。",
      shelved: "暂无搁置事项（非置顶且 7 个工作日无进度会自动静默移入此处）。",
      deleted: "回收区为空（系统仅做软删除，所有删除项都会保存在此处）。",
    }[state.poolStatus];
    container.innerHTML = `<div class="empty-state"><div class="empty-state-title">空空如也</div><div>${emptyMsg}</div></div>`;
    return;
  }

  const { topNodes, childrenMap, matchedIdSet } = buildTreeWithAncestors(filtered);

  if (state.poolStatus === "todo") {
    const pinnedRoots = topNodes.filter((it) => it.is_pinned && matchedIdSet.has(it.id));
    const unpinnedRoots = topNodes.filter((it) => !(it.is_pinned && matchedIdSet.has(it.id)));
    let html = "";
    if (pinnedRoots.length > 0) {
      html += `
        <div>
          <div class="pool-section-label" data-drop-to-root="pinned"><span><span class="pin-glyph">📌</span>置顶聚焦</span><span>${pinnedRoots.length}</span></div>
          <div class="pool-section-list" data-reorder-group="pinned">
            ${pinnedRoots.map((it) => renderPoolTreeNode(it, childrenMap, matchedIdSet, 0)).join("")}
          </div>
        </div>
      `;
    }
    html += `
      <div>
        <div class="pool-section-label" data-drop-to-root="unpinned" title="将子项目拖到此处可升为顶级项目"><span>项目与待办</span><span>${unpinnedRoots.length}</span></div>
        <div class="pool-section-list" data-reorder-group="unpinned">
          ${unpinnedRoots.map((it) => renderPoolTreeNode(it, childrenMap, matchedIdSet, 0)).join("")}
        </div>
      </div>
    `;
    container.innerHTML = html;
  } else {
    const sectionTitle = {
      done: "已完成项目树",
      shelved: "已搁置项目树",
      deleted: "回收区项目树",
    }[state.poolStatus];
    container.innerHTML = `
      <div>
        <div class="pool-section-label"><span>${sectionTitle}</span><span>${filtered.length}</span></div>
        <div class="pool-section-list">
          ${topNodes.map((it) => renderPoolTreeNode(it, childrenMap, matchedIdSet, 0)).join("")}
        </div>
      </div>
    `;
  }

  bindPoolEvents(container);

  if (addingChildParentId) {
    const inp = document.getElementById("inline-child-input");
    if (inp) inp.focus();
  }
  if (editingTitleItemId) {
    const editInp = document.getElementById("pool-inline-title-input");
    if (editInp) {
      editInp.focus();
      editInp.select();
    }
  }
}

function bindPoolEvents(container) {
  // Expand / collapse tree branches
  container.querySelectorAll("[data-toggle-expand]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = btn.dataset.toggleExpand;
      if (collapsedIds.has(id)) {
        collapsedIds.delete(id);
      } else {
        collapsedIds.add(id);
      }
      saveCollapsedIds();
      renderPoolList();
    });
  });

  // Inline child quick-add trigger
  container.querySelectorAll("[data-act-add-child]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const pid = btn.dataset.actAddChild;
      collapsedIds.delete(pid);
      saveCollapsedIds();
      addingChildParentId = pid;
      renderPoolList();
    });
  });

  // Inline child quick-add form submit / cancel
  const inlineForm = container.querySelector("[data-inline-child-form]");
  if (inlineForm) {
    const pid = inlineForm.dataset.inlineChildForm;
    const inp = inlineForm.querySelector("#inline-child-input");
    const cancelBtn = inlineForm.querySelector("[data-cancel-inline-child]");

    const cancel = () => {
      addingChildParentId = null;
      renderPoolList();
    };
    cancelBtn.onclick = cancel;
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        cancel();
      }
    });
    inlineForm.onsubmit = async (e) => {
      e.preventDefault();
      const title = inp.value.trim();
      if (!title) return;
      inp.disabled = true;
      try {
        const created = await api.createItem({ title, parent_id: pid });
        addingChildParentId = null;
        const restoredAncs = created.restored_ancestor_ids || [];
        for (const aid of restoredAncs) collapsedIds.delete(aid);
        collapsedIds.delete(pid);
        saveCollapsedIds();
        if (restoredAncs.length > 0) {
          state.poolStatus = "todo";
        }
        await onReloadAll();
        if (restoredAncs.length > 0) {
          showToast(`已追加子项目，并在待办中复原 ${restoredAncs.length} 个直系父项目`);
        }
      } catch (err) {
        inp.disabled = false;
        showToast(err.message || "添加子项目失败", { type: "error" });
      }
    };
  }

  // Single-click title -> open Detail Drawer; Double-click title -> inline rename
  container.querySelectorAll("[data-title-item]").forEach((el) => {
    const itemId = el.dataset.titleItem;
    const canRename = el.dataset.canRename === "1";

    el.addEventListener("click", (e) => {
      e.stopPropagation();
      if (titleClickTimer) {
        clearTimeout(titleClickTimer);
        titleClickTimer = null;
      }
      if (!canRename) {
        openItemDrawer(itemId);
        return;
      }
      if (e.detail === 1) {
        titleClickTimer = setTimeout(() => {
          titleClickTimer = null;
          openItemDrawer(itemId);
        }, 210);
      }
    });

    if (canRename) {
      el.addEventListener("dblclick", (e) => {
        e.stopPropagation();
        if (titleClickTimer) {
          clearTimeout(titleClickTimer);
          titleClickTimer = null;
        }
        editingTitleItemId = itemId;
        addingChildParentId = null;
        renderPoolList();
      });
    }
  });

  const inlineTitleInput = container.querySelector("#pool-inline-title-input");
  if (inlineTitleInput) {
    const itemId = inlineTitleInput.dataset.editingItemId;
    const origItem = state.itemsById.get(itemId);
    let committed = false;

    const commitEdit = async (cancel = false) => {
      if (committed) return;
      committed = true;
      const nextTitle = inlineTitleInput.value.trim();
      editingTitleItemId = null;

      if (cancel || !origItem || !nextTitle || nextTitle === origItem.title) {
        renderPoolList();
        return;
      }
      try {
        await api.updateItem(itemId, {
          title: nextTitle,
          expected_version: origItem.version,
        });
        await onReloadAll();
      } catch (err) {
        showToast(err.message || "修改标题失败", { type: "error" });
        await onReloadAll();
      }
    };

    inlineTitleInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        commitEdit(false);
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        commitEdit(true);
      }
    });
    inlineTitleInput.addEventListener("blur", () => commitEdit(false));
  }

  container.querySelectorAll("[data-open-item]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      openItemDrawer(el.dataset.openItem);
    });
  });

  container.querySelectorAll("[data-act-pin]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await api.togglePin(btn.dataset.actPin);
        await onReloadAll();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  container.querySelectorAll("[data-act-top]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await api.moveToTop(btn.dataset.actTop);
        await onReloadAll();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  container.querySelectorAll("[data-act-done]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = btn.dataset.actDone;
      try {
        const res = await api.setItemStatus(id, "done");
        const affected = res.affected_ids || [id];
        const subCount = Math.max(0, affected.length - 1);
        await onReloadAll();
        showToast(subCount > 0 ? `已完成（含 ${subCount} 个子项目）` : "事项已标记为完成", {
          onUndo: async () => {
            await api.setItemStatus(id, "todo", { only_ids: affected });
            await onReloadAll();
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  container.querySelectorAll("[data-act-shelve]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = btn.dataset.actShelve;
      try {
        const res = await api.setItemStatus(id, "shelved");
        const affected = res.affected_ids || [id];
        const subCount = Math.max(0, affected.length - 1);
        await onReloadAll();
        showToast(subCount > 0 ? `已搁置（含 ${subCount} 个子项目）` : "已手动搁置", {
          onUndo: async () => {
            await api.setItemStatus(id, "todo", { only_ids: affected });
            await onReloadAll();
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  container.querySelectorAll("[data-act-del]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const item = state.itemsById.get(btn.dataset.actDel);
      if (item) confirmSoftDeleteItem(item);
    });
  });

  container.querySelectorAll("[data-act-restore]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await api.setItemStatus(btn.dataset.actRestore, "todo", { cascade: true });
        await onReloadAll();
        showToast("已恢复到待办顶部");
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  // Helper: check if candidateTargetId is self or descendant of draggedId (prevent cycle)
  const isDescendantOrSelf = (draggedId, candidateTargetId) => {
    if (draggedId === candidateTargetId) return true;
    const targetItem = state.itemsById.get(candidateTargetId);
    return Boolean(targetItem && (targetItem.ancestor_ids || []).includes(draggedId));
  };

  // Allow dragging a sub-item onto section header to promote it back to top-level root!
  container.querySelectorAll("[data-drop-to-root]").forEach((hdr) => {
    hdr.addEventListener("dragover", (e) => {
      if (!state.dragPayload || state.dragPayload.type !== "pool-item") return;
      if (!state.dragPayload.parentId) return; // already root
      e.preventDefault();
      hdr.classList.add("drag-over-root");
    });
    hdr.addEventListener("dragleave", () => {
      hdr.classList.remove("drag-over-root");
    });
    hdr.addEventListener("drop", async (e) => {
      if (!state.dragPayload || state.dragPayload.type !== "pool-item") return;
      if (!state.dragPayload.parentId) return;
      e.preventDefault();
      hdr.classList.remove("drag-over-root");
      const draggedId = state.dragPayload.itemId;
      try {
        await api.updateItem(draggedId, { parent_id: null });
        await onReloadAll();
        showToast("已升为顶级项目");
      } catch (err) {
        showToast(err.message || "调整层级失败", { type: "error" });
      }
    });
  });

  // Drag & Drop for Pool Rows:
  // 1) Drag to Calendar = Add Schedule
  // 2) Drag onto sibling edge (top/bottom 22%) = Reorder
  // 3) Drag onto body of another item (middle 56%, or full row across groups) = Reparent as child!
  container.querySelectorAll(".pool-row[draggable='true']").forEach((row) => {
    row.addEventListener("dragstart", (e) => {
      const itemId = row.dataset.poolItemId;
      const isPinned = row.dataset.poolPinned === "1";
      const parentId = row.dataset.poolParentId || "";
      state.dragPayload = { type: "pool-item", itemId, isPinned, parentId };
      row.classList.add("dragging");
      e.dataTransfer.effectAllowed = "copyMove";
      e.dataTransfer.setData("text/plain", JSON.stringify(state.dragPayload));
    });

    row.addEventListener("dragend", () => {
      row.classList.remove("dragging");
      state.dragPayload = null;
      document
        .querySelectorAll(".drag-over, .drag-over-top, .drag-over-bottom, .drag-over-child, .drag-over-root")
        .forEach((el) => {
          el.classList.remove("drag-over", "drag-over-top", "drag-over-bottom", "drag-over-child", "drag-over-root");
        });
    });

    row.addEventListener("dragover", (e) => {
      if (!state.dragPayload || state.dragPayload.type !== "pool-item") return;
      if (state.poolStatus !== "todo") return;
      const draggedId = state.dragPayload.itemId;
      const targetId = row.dataset.poolItemId;
      if (isDescendantOrSelf(draggedId, targetId)) return;

      e.preventDefault();
      const rect = row.getBoundingClientRect();
      const ratio = (e.clientY - rect.top) / rect.height;
      const targetDepth = Number(row.dataset.poolDepth || 1);
      const sameGroup =
        (row.dataset.poolParentId || "") === state.dragPayload.parentId &&
        (row.dataset.poolPinned === "1") === state.dragPayload.isPinned;

      row.classList.remove("drag-over-top", "drag-over-bottom", "drag-over-child");
      if (sameGroup && ratio < 0.22) {
        row.classList.add("drag-over-top");
      } else if (sameGroup && ratio > 0.78) {
        row.classList.add("drag-over-bottom");
      } else if (targetDepth < 3) {
        row.classList.add("drag-over-child");
      } else if (sameGroup) {
        row.classList.add(ratio < 0.5 ? "drag-over-top" : "drag-over-bottom");
      }
    });

    row.addEventListener("dragleave", (e) => {
      if (!row.contains(e.relatedTarget)) {
        row.classList.remove("drag-over-top", "drag-over-bottom", "drag-over-child");
      }
    });

    row.addEventListener("drop", async (e) => {
      if (!state.dragPayload || state.dragPayload.type !== "pool-item") return;
      if (state.poolStatus !== "todo") return;
      const draggedId = state.dragPayload.itemId;
      const targetId = row.dataset.poolItemId;
      if (isDescendantOrSelf(draggedId, targetId)) return;

      e.preventDefault();
      const isChildDrop = row.classList.contains("drag-over-child");
      const insertBefore = row.classList.contains("drag-over-top");
      row.classList.remove("drag-over-top", "drag-over-bottom", "drag-over-child");

      if (isChildDrop) {
        try {
          await api.updateItem(draggedId, { parent_id: targetId });
          collapsedIds.delete(targetId);
          saveCollapsedIds();
          await onReloadAll();
          const targetItem = state.itemsById.get(targetId);
          showToast(`已移入「${targetItem ? targetItem.title : "目标项目"}」作为子项目`);
        } catch (err) {
          showToast(err.message || "调整层级失败", { type: "error" });
        }
        return;
      }

      // Reorder among siblings in the same container
      const targetPinned = row.dataset.poolPinned === "1";
      const listContainer = row.closest(".pool-tree-children, .pool-section-list");
      if (!listContainer) return;
      const siblingIds = Array.from(listContainer.children)
        .filter((el) => el.classList.contains("pool-tree-node"))
        .map((el) => el.dataset.treeNodeId);

      if (!siblingIds.includes(draggedId)) return;
      const without = siblingIds.filter((id) => id !== draggedId);
      const targetIdx = without.indexOf(targetId);
      without.splice(insertBefore ? targetIdx : targetIdx + 1, 0, draggedId);

      try {
        await api.reorderPool(without, targetPinned, draggedId);
        await onReloadAll();
      } catch (err) {
        showToast(err.message || "排序保存失败", { type: "error" });
      }
    });
  });
}

// =========================================================================
// Tag Manager Modal (Replaces dedicated Project Tree sidebar)
// =========================================================================
function openTagManagerModal() {
  const renderBody = (card, close) => {
    card.innerHTML = `
      <button type="button" class="modal-close-corner" id="tm-corner-close" title="关闭 (Esc)">✕</button>
      <h3 class="modal-title">管理父节点标签</h3>
      <p class="modal-subtitle">标签挂载于项目父节点/根节点（点击事项详情可勾选），筛选时向下继承覆盖所有子项目。</p>
      <form id="tm-create-form" class="inline-form" style="margin-bottom:12px;">
        <input id="tm-create-input" type="text" class="input input-sm" placeholder="输入新标签名…" required autocomplete="off" />
        <button type="submit" class="btn btn-primary btn-sm">新增标签</button>
      </form>
      <div class="tags-manage-list" style="max-height:260px;overflow-y:auto;">
        ${
          state.tags.length === 0
            ? '<div class="empty-state" style="padding:16px;">暂无标签，在上方输入名称即可创建。</div>'
            : state.tags
                .map(
                  (t) => `
              <div class="tag-manage-row">
                <span class="tag-pill"># ${escapeHtml(t.name)}</span>
                <div style="display:flex;align-items:center;gap:4px;">
                  <button type="button" class="btn btn-xs btn-ghost" data-tm-rename="${t.id}">重命名</button>
                  <button type="button" class="btn btn-xs btn-danger-soft" data-tm-delete="${t.id}">删除</button>
                </div>
              </div>`
                )
                .join("")
        }
      </div>
      <div class="modal-footer">
        <button type="button" class="btn btn-subtle btn-sm" id="tm-close">完成</button>
      </div>
    `;

    card.querySelector("#tm-close").onclick = close;
    card.querySelector("#tm-corner-close").onclick = close;
    const inp = card.querySelector("#tm-create-input");
    setTimeout(() => inp.focus(), 20);

    card.querySelector("#tm-create-form").onsubmit = async (e) => {
      e.preventDefault();
      const name = inp.value.trim();
      if (!name) return;
      try {
        await api.createTag(name);
        await onReloadAll();
        renderBody(card, close);
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };

    card.querySelectorAll("[data-tm-rename]").forEach((btn) => {
      btn.onclick = async () => {
        const tag = state.tags.find((t) => t.id === btn.dataset.tmRename);
        if (!tag) return;
        const nextName = window.prompt("重命名标签（所有关联与筛选自动同步）：", tag.name);
        if (!nextName || !nextName.trim() || nextName.trim() === tag.name) return;
        try {
          await api.renameTag(tag.id, nextName.trim());
          await onReloadAll();
          renderBody(card, close);
          showToast("标签已重命名");
        } catch (err) {
          showToast(err.message, { type: "error" });
        }
      };
    });

    card.querySelectorAll("[data-tm-delete]").forEach((btn) => {
      btn.onclick = async () => {
        const tag = state.tags.find((t) => t.id === btn.dataset.tmDelete);
        if (!tag) return;
        try {
          await api.deleteTag(tag.id);
          if (state.filterTagId === tag.id) state.filterTagId = "";
          await onReloadAll();
          renderBody(card, close);
          showToast(`已删除标签「${tag.name}」`);
        } catch (err) {
          showToast(err.message, { type: "error" });
        }
      };
    });
  };

  openModal("", ({ card, close }) => renderBody(card, close));
}

// =========================================================================
// Weekly Goals (Independent Pure-Text Checklist in First Column of Each Week)
// =========================================================================
const rawModeWeeks = new Set();
const weeklySaveTimers = new Map();

function parseWeeklyGoalLines(rawText) {
  const src = String(rawText ?? "").replace(/\r\n?/g, "\n");
  if (!src.trim()) return [];
  const rawLines = src.split("\n");
  const result = [];
  for (const raw of rawLines) {
    if (!raw.trim()) continue;
    const leadMatch = raw.match(/^([ \t]*)/);
    const lead = leadMatch ? leadMatch[1] : "";
    let indent = 0;
    for (const ch of lead) {
      indent += ch === "\t" ? 2 : 1;
    }
    const level = Math.min(2, Math.floor(indent / 2));
    let body = raw.slice(lead.length);
    // Optional markdown bullet prefix (- or *)
    body = body.replace(/^[-*]\s+/, "");
    let done = false;
    const cbMatch = body.match(/^\[([ xX])\]\s?(.*)$/);
    if (cbMatch) {
      done = cbMatch[1].toLowerCase() === "x";
      body = cbMatch[2];
    }
    result.push({ indent: level, done, text: body });
  }
  return result;
}

function serializeWeeklyGoalLines(lines) {
  const cleaned = lines.filter((l) => (l.text || "").trim() !== "" || l.done);
  return cleaned
    .map((l) => `${"  ".repeat(Math.max(0, Math.min(2, l.indent || 0)))}${l.done ? "[x] " : "[ ] "}${l.text}`)
    .join("\n");
}

function computeVisibleWeeklyLines(lines, doneOnly) {
  if (!doneOnly) {
    return lines.map((l, idx) => ({ ...l, idx, isContext: false }));
  }
  // In "仅看已完成" mode: show all done lines + direct unchecked ancestor lines of done subtasks
  const visibleMap = new Map(); // idx -> isContext
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].done) {
      visibleMap.set(i, false);
      let targetIndent = lines[i].indent;
      for (let j = i - 1; j >= 0 && targetIndent > 0; j--) {
        if (lines[j].indent < targetIndent) {
          targetIndent = lines[j].indent;
          if (!visibleMap.has(j)) {
            visibleMap.set(j, !lines[j].done);
          }
        }
      }
    }
  }
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    if (visibleMap.has(i)) {
      out.push({ ...lines[i], idx: i, isContext: visibleMap.get(i) });
    }
  }
  return out;
}

function scheduleWeeklyGoalPersist(weekStartDate, content, immediate = false) {
  state.weeklyGoals.set(weekStartDate, content);
  const existingTimer = weeklySaveTimers.get(weekStartDate);
  if (existingTimer) {
    clearTimeout(existingTimer);
    weeklySaveTimers.delete(weekStartDate);
  }
  const doSave = async () => {
    weeklySaveTimers.delete(weekStartDate);
    try {
      await api.saveWeeklyGoal(weekStartDate, content);
    } catch (err) {
      showToast(err.message || "周目标保存失败", { type: "error" });
    }
  };
  if (immediate) {
    doSave();
  } else {
    weeklySaveTimers.set(weekStartDate, setTimeout(doSave, 400));
  }
}

function formatWeekRangeLabel(weekCells) {
  const first = weekCells[0];
  const last = weekCells[weekCells.length - 1];
  return `${first.month}/${first.day}–${last.month}/${last.day}`;
}

function renderWeekGoalInnerHtml(weekStart, rangeLabel) {
  const raw = state.weeklyGoals.get(weekStart) || "";
  const lines = parseWeeklyGoalLines(raw);
  const totalCount = lines.length;
  const doneCount = lines.filter((l) => l.done).length;
  const isRaw = rawModeWeeks.has(weekStart) && !state.calendarDoneOnly;
  const visibleLines = computeVisibleWeeklyLines(lines, state.calendarDoneOnly);

  const countBadge =
    totalCount > 0
      ? `<span class="day-count-mini">${
          state.calendarDoneOnly ? `✓ ${doneCount}` : `${doneCount}/${totalCount}`
        }</span>`
      : "";

  const bodyHtml = isRaw
    ? `<textarea
        class="wg-raw-textarea"
        data-wg-raw="${weekStart}"
        placeholder="一行一个周目标，前加两个空格表示子任务，如：&#10;[ ] 完成评审&#10;  [x] 整理文档"
      >${escapeHtml(raw)}</textarea>`
    : `
      <div class="week-goal-lines" data-wg-lines="${weekStart}">
        ${
          state.calendarDoneOnly && visibleLines.length === 0
            ? '<div class="wg-empty-done">暂无已完成目标</div>'
            : visibleLines
                .map(
                  (line) => `
              <div class="wg-line indent-${line.indent} ${line.done ? "is-done" : ""} ${
                    line.isContext ? "is-context" : ""
                  }" data-wg-line-idx="${line.idx}">
                <button
                  type="button"
                  class="wg-check ${line.done ? "checked" : ""}"
                  data-wg-toggle="${line.idx}"
                  title="${line.done ? "取消勾选" : "勾选完成"}"
                >${line.done ? "✓" : ""}</button>
                <input
                  type="text"
                  class="wg-text-input"
                  data-wg-input="${line.idx}"
                  value="${escapeHtml(line.text)}"
                  placeholder="${line.indent > 0 ? "子任务…" : "周目标…"}"
                  autocomplete="off"
                />
                ${
                  state.calendarDoneOnly
                    ? ""
                    : `<div class="wg-line-actions">
                        ${
                          line.indent < 2
                            ? `<button type="button" class="wg-mini-btn" data-wg-add-sub="${line.idx}" title="添加子任务（也可用 Tab 缩进）">↳</button>`
                            : ""
                        }
                        <button type="button" class="wg-mini-btn danger" data-wg-del="${line.idx}" title="删除此行">×</button>
                      </div>`
                }
              </div>`
                )
                .join("")
        }
      </div>
      ${
        state.calendarDoneOnly
          ? ""
          : `<input
              type="text"
              class="wg-add-input"
              data-wg-new="${weekStart}"
              placeholder="+ 记一条周目标（Tab 缩进子任务）"
              autocomplete="off"
            />`
      }
    `;

  return `
    <div class="week-goal-header">
      <span class="week-goal-range">${escapeHtml(rangeLabel)}</span>
      <div class="week-goal-header-right">
        ${countBadge}
        ${
          state.calendarDoneOnly
            ? ""
            : `<button type="button" class="week-goal-mode-btn ${isRaw ? "active" : ""}" data-wg-toggle-raw="${weekStart}" title="${
                isRaw ? "切回勾选列表" : "切换纯文本批量编辑"
              }">${isRaw ? "完成" : "纯文本"}</button>`
        }
      </div>
    </div>
    ${bodyHtml}
  `;
}

function rerenderSingleWeekGoalCell(cellEl, focusInfo = null) {
  const weekStart = cellEl.dataset.weekStart;
  const rangeLabel = cellEl.dataset.weekRange || "";
  cellEl.innerHTML = renderWeekGoalInnerHtml(weekStart, rangeLabel);
  bindSingleWeekGoalCell(cellEl);
  if (focusInfo) {
    if (focusInfo.type === "line") {
      const inp = cellEl.querySelector(`[data-wg-input="${focusInfo.idx}"]`);
      if (inp) {
        inp.focus();
        const pos = focusInfo.cursor === "end" ? inp.value.length : 0;
        inp.setSelectionRange(pos, pos);
      }
    } else if (focusInfo.type === "new") {
      const inp = cellEl.querySelector(`[data-wg-new="${weekStart}"]`);
      if (inp) inp.focus();
    } else if (focusInfo.type === "raw") {
      const ta = cellEl.querySelector(`[data-wg-raw="${weekStart}"]`);
      if (ta) ta.focus();
    }
  }
}

function bindSingleWeekGoalCell(cellEl) {
  const weekStart = cellEl.dataset.weekStart;

  const getLinesFromDomOrState = () => {
    const rawTa = cellEl.querySelector(`[data-wg-raw="${weekStart}"]`);
    if (rawTa) return parseWeeklyGoalLines(rawTa.value);
    const lines = parseWeeklyGoalLines(state.weeklyGoals.get(weekStart) || "");
    // Sync any currently-edited visible inputs into lines
    cellEl.querySelectorAll("[data-wg-input]").forEach((inp) => {
      const idx = Number(inp.dataset.wgInput);
      if (lines[idx]) lines[idx].text = inp.value;
    });
    return lines;
  };

  // Toggle raw plain-text mode
  const rawToggleBtn = cellEl.querySelector(`[data-wg-toggle-raw="${weekStart}"]`);
  if (rawToggleBtn) {
    rawToggleBtn.onclick = () => {
      if (rawModeWeeks.has(weekStart)) {
        const rawTa = cellEl.querySelector(`[data-wg-raw="${weekStart}"]`);
        if (rawTa) {
          const normalized = serializeWeeklyGoalLines(parseWeeklyGoalLines(rawTa.value));
          scheduleWeeklyGoalPersist(weekStart, normalized, true);
        }
        rawModeWeeks.delete(weekStart);
        rerenderSingleWeekGoalCell(cellEl);
      } else {
        rawModeWeeks.add(weekStart);
        rerenderSingleWeekGoalCell(cellEl, { type: "raw" });
      }
    };
  }

  // Raw textarea handlers
  const rawTa = cellEl.querySelector(`[data-wg-raw="${weekStart}"]`);
  if (rawTa) {
    rawTa.addEventListener("input", () => {
      scheduleWeeklyGoalPersist(weekStart, rawTa.value, false);
    });
    rawTa.addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        const start = rawTa.selectionStart;
        const end = rawTa.selectionEnd;
        rawTa.value = rawTa.value.slice(0, start) + "  " + rawTa.value.slice(end);
        rawTa.selectionStart = rawTa.selectionEnd = start + 2;
        scheduleWeeklyGoalPersist(weekStart, rawTa.value, false);
      }
    });
    rawTa.addEventListener("blur", () => {
      const normalized = serializeWeeklyGoalLines(parseWeeklyGoalLines(rawTa.value));
      scheduleWeeklyGoalPersist(weekStart, normalized, true);
    });
    return;
  }

  // Checkbox toggle
  cellEl.querySelectorAll("[data-wg-toggle]").forEach((btn) => {
    btn.onclick = () => {
      const idx = Number(btn.dataset.wgToggle);
      const lines = getLinesFromDomOrState();
      if (!lines[idx]) return;
      lines[idx].done = !lines[idx].done;
      scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
      rerenderSingleWeekGoalCell(cellEl);
    };
  });

  // Add subtask button
  cellEl.querySelectorAll("[data-wg-add-sub]").forEach((btn) => {
    btn.onclick = () => {
      const idx = Number(btn.dataset.wgAddSub);
      const lines = getLinesFromDomOrState();
      if (!lines[idx]) return;
      const childIndent = Math.min(2, lines[idx].indent + 1);
      // Insert after parent's existing direct children block or right below parent
      let insertAt = idx + 1;
      while (insertAt < lines.length && lines[insertAt].indent > lines[idx].indent) {
        insertAt++;
      }
      lines.splice(insertAt, 0, { indent: childIndent, done: false, text: "" });
      // Keep raw state with empty line placeholder until user types
      state.weeklyGoals.set(
        weekStart,
        lines.map((l) => `${"  ".repeat(l.indent)}${l.done ? "[x] " : "[ ] "}${l.text}`).join("\n")
      );
      rerenderSingleWeekGoalCell(cellEl, { type: "line", idx: insertAt, cursor: "end" });
    };
  });

  // Delete line button
  cellEl.querySelectorAll("[data-wg-del]").forEach((btn) => {
    btn.onclick = () => {
      const idx = Number(btn.dataset.wgDel);
      const lines = getLinesFromDomOrState();
      if (!lines[idx]) return;
      lines.splice(idx, 1);
      scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
      rerenderSingleWeekGoalCell(cellEl);
    };
  });

  // Inline text input editing (Enter / Tab / Shift+Tab / Backspace / ArrowUp / ArrowDown)
  cellEl.querySelectorAll("[data-wg-input]").forEach((inp) => {
    const idx = Number(inp.dataset.wgInput);

    inp.addEventListener("input", () => {
      const lines = getLinesFromDomOrState();
      if (!lines[idx]) return;
      lines[idx].text = inp.value;
      scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), false);
    });

    inp.addEventListener("blur", () => {
      const lines = getLinesFromDomOrState();
      const serialized = serializeWeeklyGoalLines(lines);
      scheduleWeeklyGoalPersist(weekStart, serialized, true);
      // Clean up blank transient line if user left it empty without typing
      if (lines[idx] && lines[idx].text.trim() === "" && !lines[idx].done) {
        setTimeout(() => {
          if (!cellEl.contains(document.activeElement)) {
            rerenderSingleWeekGoalCell(cellEl);
          }
        }, 60);
      }
    });

    inp.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;

      if (e.key === "Enter") {
        e.preventDefault();
        const lines = getLinesFromDomOrState();
        if (!lines[idx]) return;
        const curIndent = lines[idx].indent;
        lines.splice(idx + 1, 0, { indent: curIndent, done: false, text: "" });
        scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
        // Keep the new blank line in local state so rerender displays it ready for typing
        state.weeklyGoals.set(
          weekStart,
          lines.map((l) => `${"  ".repeat(l.indent)}${l.done ? "[x] " : "[ ] "}${l.text}`).join("\n")
        );
        rerenderSingleWeekGoalCell(cellEl, { type: "line", idx: idx + 1, cursor: "end" });
      } else if (e.key === "Tab") {
        e.preventDefault();
        const lines = getLinesFromDomOrState();
        if (!lines[idx]) return;
        const nextIndent = e.shiftKey
          ? Math.max(0, lines[idx].indent - 1)
          : Math.min(2, lines[idx].indent + 1);
        if (nextIndent !== lines[idx].indent) {
          lines[idx].indent = nextIndent;
          scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
          state.weeklyGoals.set(
            weekStart,
            lines.map((l) => `${"  ".repeat(l.indent)}${l.done ? "[x] " : "[ ] "}${l.text}`).join("\n")
          );
          rerenderSingleWeekGoalCell(cellEl, { type: "line", idx, cursor: "end" });
        }
      } else if (e.key === "Backspace" && inp.value === "") {
        e.preventDefault();
        const lines = getLinesFromDomOrState();
        if (!lines[idx]) return;
        if (lines[idx].indent > 0) {
          lines[idx].indent -= 1;
          scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
          state.weeklyGoals.set(
            weekStart,
            lines.map((l) => `${"  ".repeat(l.indent)}${l.done ? "[x] " : "[ ] "}${l.text}`).join("\n")
          );
          rerenderSingleWeekGoalCell(cellEl, { type: "line", idx, cursor: "end" });
        } else {
          lines.splice(idx, 1);
          scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
          const focusTarget = idx > 0 ? { type: "line", idx: idx - 1, cursor: "end" } : { type: "new" };
          rerenderSingleWeekGoalCell(cellEl, focusTarget);
        }
      } else if (e.key === "ArrowUp" && idx > 0) {
        e.preventDefault();
        const prev = cellEl.querySelector(`[data-wg-input="${idx - 1}"]`);
        if (prev) {
          prev.focus();
          prev.setSelectionRange(prev.value.length, prev.value.length);
        }
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        const next =
          cellEl.querySelector(`[data-wg-input="${idx + 1}"]`) ||
          cellEl.querySelector(`[data-wg-new="${weekStart}"]`);
        if (next) next.focus();
      }
    });
  });

  // Bottom "+ 记一条周目标…" quick-add input
  const newInp = cellEl.querySelector(`[data-wg-new="${weekStart}"]`);
  if (newInp) {
    const commitNewLine = (keepFocusOnNew = false, indentLevel = 0) => {
      const text = newInp.value.trim();
      if (!text) return false;
      const lines = getLinesFromDomOrState();
      lines.push({ indent: indentLevel, done: false, text });
      scheduleWeeklyGoalPersist(weekStart, serializeWeeklyGoalLines(lines), true);
      rerenderSingleWeekGoalCell(
        cellEl,
        keepFocusOnNew ? { type: "new" } : null
      );
      return true;
    };

    newInp.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        commitNewLine(true, 0);
      } else if (e.key === "Tab" && !e.shiftKey) {
        // Tab while typing in bottom box adds as subtask of previous line!
        const lines = getLinesFromDomOrState();
        if (lines.length > 0 && newInp.value.trim()) {
          e.preventDefault();
          const subIndent = Math.min(2, lines[lines.length - 1].indent + 1);
          commitNewLine(true, subIndent);
        }
      } else if (e.key === "ArrowUp") {
        const allInputs = cellEl.querySelectorAll("[data-wg-input]");
        if (allInputs.length > 0) {
          e.preventDefault();
          const last = allInputs[allInputs.length - 1];
          last.focus();
          last.setSelectionRange(last.value.length, last.value.length);
        }
      }
    });

    newInp.addEventListener("blur", () => {
      if (newInp.value.trim()) {
        commitNewLine(false, 0);
      }
    });
  }
}

// =========================================================================
// Right Month Calendar Rendering & Drag/Drop (Add vs Move!)
// =========================================================================
function renderMonthCalendar() {
  const titleEl = document.getElementById("calendar-month-title");
  titleEl.textContent = `${state.year} 年 ${state.month} 月`;

  const jumpInput = document.getElementById("month-jump-input");
  jumpInput.value = `${String(state.year).padStart(4, "0")}-${String(state.month).padStart(2, "0")}`;

  const doneOnlyToggle = document.getElementById("calendar-done-only-toggle");
  if (doneOnlyToggle) doneOnlyToggle.checked = Boolean(state.calendarDoneOnly);

  const weekStartDay = state.settings.week_start_day || 1;
  const weekdaysEl = document.getElementById("calendar-weekdays");
  weekdaysEl.innerHTML =
    '<div class="weekday-cell is-week-goal-header">周目标</div>' +
    getWeekdayLabels(weekStartDay)
      .map(
        (w) =>
          `<div class="weekday-cell ${w.isWeekend ? "is-weekend" : ""}">${w.label}</div>`
      )
      .join("");

  const { cells } = getCurrentGridRange();
  const schedByDate = new Map();
  for (const s of state.schedules) {
    if (!matchesScheduleFilters(s)) continue;
    if (!schedByDate.has(s.plan_date)) schedByDate.set(s.plan_date, []);
    schedByDate.get(s.plan_date).push(s);
  }

  // Group cells into week rows (7 days each), prepending one independent Week Goal cell per row
  const rowFragments = [];
  for (let w = 0; w < cells.length; w += 7) {
    const weekCells = cells.slice(w, w + 7);
    const weekStart = weekCells[0].ymd;
    const rangeLabel = formatWeekRangeLabel(weekCells);

    rowFragments.push(`
      <div
        class="week-goal-cell"
        data-week-start="${weekStart}"
        data-week-range="${escapeHtml(rangeLabel)}"
        draggable="false"
      >
        ${renderWeekGoalInnerHtml(weekStart, rangeLabel)}
      </div>
    `);

    for (const cell of weekCells) {
      const isToday = cell.ymd === state.today;
      // Undone schedules stay on top; completed schedules move to the very bottom; custom sort_order respected
      const dayScheds = [...(schedByDate.get(cell.ymd) || [])].sort((a, b) => {
        if (Boolean(a.is_done) !== Boolean(b.is_done)) {
          return a.is_done ? 1 : -1;
        }
        const sa = Number(a.sort_order || 0);
        const sb = Number(b.sort_order || 0);
        if (sa !== sb) return sa - sb;
        return String(a.created_at || "").localeCompare(String(b.created_at || ""));
      });
      const doneCount = dayScheds.filter((s) => s.is_done).length;

      rowFragments.push(`
        <div
          class="day-cell ${cell.isWeekend ? "is-weekend" : ""} ${
        cell.isCurrentMonth ? "" : "is-other-month"
      } ${isToday ? "is-today" : ""}"
          data-date="${cell.ymd}"
        >
          <div class="day-cell-header">
            <button type="button" class="day-num-btn" data-open-day="${cell.ymd}" title="查看 ${cell.ymd} 完整排期">
              <span class="day-num">${cell.day === 1 && !cell.isCurrentMonth ? `${cell.month}/${cell.day}` : cell.day}</span>
              ${isToday ? '<span class="day-today-label">今天</span>' : ""}
              ${
                dayScheds.length > 0
                  ? `<span class="day-count-mini">${
                      state.calendarDoneOnly ? `✓ ${dayScheds.length}` : `${doneCount}/${dayScheds.length}`
                    }</span>`
                  : ""
              }
            </button>
            <button type="button" class="day-add-btn" data-quick-create-date="${cell.ymd}" title="在 ${cell.ymd} 新建临时事项">+</button>
          </div>
          <div class="day-schedules">
            ${dayScheds
              .map((s) => {
                const effColor = s.effective_color || "#111111";
                const hasColor = effColor.toUpperCase() !== "#111111";
                return `
              <div
                class="sched-chip ${hasColor ? "has-color" : ""} ${s.is_done ? "is-done" : ""} ${
                  s.item_deleted ? "is-deleted" : ""
                }"
                style="--item-color:${escapeHtml(effColor)}"
                draggable="true"
                data-sched-id="${s.id}"
                data-sched-item-id="${s.item_id}"
                data-sched-date="${s.plan_date}"
                title="${escapeHtml(
                  (s.parent_path?.length ? s.parent_path.join(" / ") + " / " : "") + (s.item_title || "")
                )}（拖动到其他日期可移动排期）"
              >
                <button type="button" class="sched-check ${s.is_done ? "checked" : ""}" data-toggle-sched="${s.id}" title="勾选完成/未完成">
                  ${s.is_done ? "✓" : ""}
                </button>
                <span class="sched-title" data-open-sched-item="${s.item_id}">
                  ${escapeHtml(s.item_title || "未命名事项")}${s.item_deleted ? " (已删)" : ""}
                </span>
                ${s.has_notes ? '<span class="sched-note-dot" title="含 Markdown 备注"></span>' : ""}
                <button type="button" class="sched-del-btn" data-cancel-sched="${s.id}" title="取消此日排期">×</button>
              </div>`;
              })
              .join("")}
          </div>
        </div>
      `);
    }
  }

  const gridEl = document.getElementById("calendar-grid");
  gridEl.innerHTML = rowFragments.join("");

  gridEl.querySelectorAll(".week-goal-cell").forEach((cellEl) => {
    bindSingleWeekGoalCell(cellEl);
  });
  bindCalendarEvents(gridEl);
}

function pulseScheduleChip(scheduleId) {
  if (!scheduleId) return;
  const chip = document.querySelector(`[data-sched-id="${CSS.escape(scheduleId)}"]`);
  if (!chip) return;
  chip.classList.remove("pulse-dup");
  void chip.offsetWidth;
  chip.classList.add("pulse-dup");
}

function bindCalendarEvents(gridEl) {
  gridEl.querySelectorAll("[data-open-day]").forEach((btn) => {
    btn.addEventListener("click", () => openDayDrawer(btn.dataset.openDay));
  });

  gridEl.querySelectorAll("[data-quick-create-date]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openQuickCreateOnDateModal(btn.dataset.quickCreateDate);
    });
  });

  gridEl.querySelectorAll("[data-toggle-sched]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await api.toggleScheduleDone(btn.dataset.toggleSched);
        await onReloadAll();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  gridEl.querySelectorAll("[data-open-sched-item]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      openItemDrawer(el.dataset.openSchedItem);
    });
  });

  gridEl.querySelectorAll("[data-cancel-sched]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const sid = btn.dataset.cancelSched;
      try {
        await api.cancelSchedule(sid);
        await onReloadAll();
        showToast("已取消该日排期", {
          onUndo: async () => {
            await api.restoreSchedule(sid);
            await onReloadAll();
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    });
  });

  // Dragging schedule chips: both within-day vertical reorder AND cross-day move (with exact position!)
  gridEl.querySelectorAll(".sched-chip[draggable='true']").forEach((chip) => {
    const chipId = chip.dataset.schedId;
    const chipDate = chip.dataset.schedDate;

    chip.addEventListener("dragstart", (e) => {
      state.dragPayload = {
        type: "calendar-schedule",
        scheduleId: chipId,
        itemId: chip.dataset.schedItemId,
        fromDate: chipDate,
      };
      chip.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", JSON.stringify(state.dragPayload));
    });

    chip.addEventListener("dragend", () => {
      chip.classList.remove("dragging");
      state.dragPayload = null;
      document
        .querySelectorAll(".day-cell.drag-over, .sched-chip.drag-over-top, .sched-chip.drag-over-bottom")
        .forEach((el) => {
          el.classList.remove("drag-over", "drag-over-top", "drag-over-bottom");
        });
    });

    chip.addEventListener("dragover", (e) => {
      if (!state.dragPayload) return;
      if (state.dragPayload.type === "calendar-schedule" && state.dragPayload.scheduleId === chipId) {
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      const parentCell = chip.closest(".day-cell");
      if (parentCell) parentCell.classList.remove("drag-over");

      const rect = chip.getBoundingClientRect();
      const before = e.clientY < rect.top + rect.height / 2;
      chip.classList.toggle("drag-over-top", before);
      chip.classList.toggle("drag-over-bottom", !before);
      e.dataTransfer.dropEffect = state.dragPayload.type === "pool-item" ? "copy" : "move";
    });

    chip.addEventListener("dragleave", (e) => {
      if (!chip.contains(e.relatedTarget)) {
        chip.classList.remove("drag-over-top", "drag-over-bottom");
      }
    });

    chip.addEventListener("drop", async (e) => {
      if (!state.dragPayload) return;
      if (state.dragPayload.type === "calendar-schedule" && state.dragPayload.scheduleId === chipId) {
        return;
      }
      e.preventDefault();
      e.stopPropagation();

      const insertBefore = chip.classList.contains("drag-over-top");
      chip.classList.remove("drag-over-top", "drag-over-bottom");
      const listEl = chip.closest(".day-schedules");
      const currentIds = listEl
        ? Array.from(listEl.querySelectorAll(".sched-chip")).map((el) => el.dataset.schedId)
        : [];

      const payload = state.dragPayload;
      try {
        let insertedSchedId = null;
        if (payload.type === "calendar-schedule") {
          if (payload.fromDate !== chipDate) {
            await api.moveSchedule(payload.scheduleId, chipDate);
          }
          insertedSchedId = payload.scheduleId;
        } else if (payload.type === "pool-item") {
          const added = await api.addSchedule(payload.itemId, chipDate);
          insertedSchedId = added.id;
        }

        if (insertedSchedId) {
          const without = currentIds.filter((id) => id !== insertedSchedId);
          const targetIdx = without.indexOf(chipId);
          if (targetIdx !== -1) {
            without.splice(insertBefore ? targetIdx : targetIdx + 1, 0, insertedSchedId);
          } else {
            without.push(insertedSchedId);
          }
          await api.reorderDaySchedules(chipDate, without);
        }
        await onReloadAll();
      } catch (err) {
        if (err.status === 409 && err.code === "DUPLICATE_SCHEDULE") {
          showToast(err.message);
          pulseScheduleChip(err.data?.existing_schedule_id);
          return;
        }
        showToast(err.message || "排期位置更新失败", { type: "error" });
      }
    });
  });

  gridEl.querySelectorAll(".day-cell").forEach((cell) => {
    const targetDate = cell.dataset.date;

    cell.addEventListener("dragover", (e) => {
      if (!state.dragPayload) return;
      if (state.dragPayload.type === "calendar-schedule" && state.dragPayload.fromDate === targetDate) {
        return;
      }
      e.preventDefault();
      e.dataTransfer.dropEffect = state.dragPayload.type === "pool-item" ? "copy" : "move";
      cell.dataset.dropHint =
        state.dragPayload.type === "pool-item" ? "+ 新增到此日" : "→ 移动到此日";
      cell.classList.add("drag-over");
    });

    cell.addEventListener("dragleave", (e) => {
      if (!cell.contains(e.relatedTarget)) {
        cell.classList.remove("drag-over");
      }
    });

    cell.addEventListener("drop", async (e) => {
      e.preventDefault();
      cell.classList.remove("drag-over");
      let payload = state.dragPayload;
      if (!payload) {
        try {
          payload = JSON.parse(e.dataTransfer.getData("text/plain") || "null");
        } catch {
          payload = null;
        }
      }
      if (!payload) return;

      try {
        if (payload.type === "pool-item") {
          await api.addSchedule(payload.itemId, targetDate);
          await onReloadAll();
          if (state.calendarDoneOnly) {
            showToast(`已排入 ${targetDate}（当前勾选了「仅看已完成」，取消勾选即可见）`);
          }
        } else if (payload.type === "calendar-schedule") {
          if (payload.fromDate === targetDate) return;
          await api.moveSchedule(payload.scheduleId, targetDate);
          await onReloadAll();
        }
      } catch (err) {
        if (err.status === 409 && err.code === "DUPLICATE_SCHEDULE") {
          showToast(err.message);
          pulseScheduleChip(err.data?.existing_schedule_id);
          return;
        }
        showToast(err.message || "排期操作失败", { type: "error" });
      }
    });
  });
}

function openQuickCreateOnDateModal(ymd) {
  const roots = state.items
    .filter((it) => it.status !== "deleted" && it.depth < 3)
    .sort((a, b) => a.full_path.join("/").localeCompare(b.full_path.join("/"), "zh-CN"));

  openModal(
    `
      <h3 class="modal-title">在 ${escapeHtml(ymd)} 新建事项</h3>
      <p class="modal-subtitle">作为独立项目/事项同步加入左侧 Todo 栏，并与当日排期一一对应。</p>
      <form id="modal-qc-form" style="display:flex;flex-direction:column;gap:11px;">
        <div class="field-row">
          <label class="field-label" for="qc-title">事项标题</label>
          <input id="qc-title" type="text" class="input" placeholder="例如：临时排查线上超时告警" required autocomplete="off" />
        </div>
        <div class="field-row">
          <label class="field-label" for="qc-parent">归属上级（可选，默认独立根项目）</label>
          <select id="qc-parent" class="input input-sm">
            <option value="">（作为独立根项目/事项）</option>
            ${roots
              .map(
                (r) =>
                  `<option value="${escapeHtml(r.id)}">${escapeHtml(r.full_path.join(" / "))}${
                    r.status === "done" ? "（已完成）" : ""
                  }</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field-row">
          <label class="field-label" for="qc-notes">备注信息（轻量 Markdown，可选）</label>
          <textarea id="qc-notes" rows="3" class="input" placeholder="随手记一点上下文或处理结论…"></textarea>
        </div>
        <div style="display:flex;gap:16px;">
          <label class="checkbox-inline">
            <input type="checkbox" id="qc-sched-done" />
            <span>勾选当日排期完成</span>
          </label>
          <label class="checkbox-inline">
            <input type="checkbox" id="qc-item-done" />
            <span>同时完结整个事项</span>
          </label>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-subtle btn-sm" id="modal-cancel">取消</button>
          <button type="submit" class="btn btn-primary btn-sm">创建并排期</button>
        </div>
      </form>
    `,
    ({ close }) => {
      const titleInput = document.getElementById("qc-title");
      setTimeout(() => titleInput.focus(), 20);
      document.getElementById("modal-cancel").onclick = close;
      document.getElementById("modal-qc-form").onsubmit = async (e) => {
        e.preventDefault();
        const title = titleInput.value.trim();
        if (!title) return;
        try {
          const res = await api.quickCreateOnDate({
            title,
            plan_date: ymd,
            parent_id: document.getElementById("qc-parent").value || null,
            notes_md: document.getElementById("qc-notes").value,
            is_done: document.getElementById("qc-sched-done").checked,
            mark_item_done: document.getElementById("qc-item-done").checked,
          });
          close();
          const restoredCount = (res.restored_ancestor_ids || []).length;
          if (restoredCount > 0) {
            state.poolStatus = "todo";
            for (const aid of res.restored_ancestor_ids) collapsedIds.delete(aid);
            saveCollapsedIds();
          }
          await onReloadAll();
          showToast(
            restoredCount > 0
              ? `已在 ${ymd} 创建并复原 ${restoredCount} 个直系父项目到待办`
              : `已在 ${ymd} 创建并加入 Todo 栏`
          );
        } catch (err) {
          showToast(err.message || "创建失败", { type: "error" });
        }
      };
    }
  );
}
