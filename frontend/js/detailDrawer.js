import { api } from "./api.js";
import { escapeHtml, renderMarkdown } from "./markdown.js";
import { closeModal, openModal, showToast, state, statusLabel } from "./state.js";

let currentItem = null;
let saveTimer = null;
let notesMode = "edit"; // edit | preview
let conflictServerItem = null;
let onMutateRef = null;

export function setDrawerMutateHandler(fn) {
  onMutateRef = fn;
}

async function triggerMutate() {
  if (onMutateRef) await onMutateRef();
}

export function closeDrawers() {
  if (saveTimer) {
    clearTimeout(saveTimer);
    saveTimer = null;
  }
  state.openItemId = null;
  state.openDayDate = null;
  state.drawerHasUnsavedEdits = false;
  currentItem = null;
  conflictServerItem = null;
  document.getElementById("item-drawer").classList.add("hidden");
  document.getElementById("day-drawer").classList.add("hidden");
}

export function initDrawerBackdrop() {
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      const modal = document.getElementById("modal-backdrop");
      if (modal && !modal.classList.contains("hidden")) {
        closeModal();
        return;
      }
      if (state.openItemId || state.openDayDate) {
        closeDrawers();
      }
    }
  });
}

// Compute valid parent options for item (exclude self, descendants, deleted, and depth+height > 3)
function getValidParentOptions(item) {
  const childrenMap = new Map();
  for (const it of state.items) {
    if (it.parent_id) {
      if (!childrenMap.has(it.parent_id)) childrenMap.set(it.parent_id, []);
      childrenMap.get(it.parent_id).push(it.id);
    }
  }
  const descendants = new Set();
  const stack = [...(childrenMap.get(item.id) || [])];
  while (stack.length) {
    const cur = stack.pop();
    if (!descendants.has(cur)) {
      descendants.add(cur);
      for (const k of childrenMap.get(cur) || []) stack.push(k);
    }
  }
  const subtreeHeight = (nid) => {
    const kids = childrenMap.get(nid) || [];
    if (!kids.length) return 1;
    return 1 + Math.max(...kids.map(subtreeHeight));
  };
  const myHeight = subtreeHeight(item.id);

  return state.items
    .filter((cand) => {
      if (cand.id === item.id) return false;
      if (cand.status === "deleted") return false;
      if (descendants.has(cand.id)) return false;
      if (cand.depth + myHeight > 3) return false;
      return true;
    })
    .sort((a, b) => a.full_path.join("/").localeCompare(b.full_path.join("/"), "zh-CN"));
}

export async function openItemDrawer(itemId) {
  document.getElementById("day-drawer").classList.add("hidden");
  state.openDayDate = null;
  state.openItemId = itemId;
  conflictServerItem = null;
  notesMode = "edit";

  try {
    currentItem = await api.getItem(itemId);
  } catch (err) {
    showToast(err.message || "无法加载事项详情", { type: "error" });
    return;
  }

  document.getElementById("item-drawer").classList.remove("hidden");
  renderItemDrawer();
}

export async function refreshOpenItemIfClean() {
  if (!state.openItemId || state.drawerHasUnsavedEdits) return;
  try {
    currentItem = await api.getItem(state.openItemId);
    renderItemDrawer();
  } catch {
    // ignore silent refresh failure
  }
}

function setSaveStatus(text, isConflict = false) {
  const el = document.getElementById("drawer-save-status");
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("conflict", isConflict);
}

async function performSave(patch) {
  if (!currentItem) return;
  setSaveStatus("保存中…");
  try {
    const updated = await api.updateItem(currentItem.id, {
      ...patch,
      expected_version: currentItem.version,
    });
    currentItem = updated;
    conflictServerItem = null;
    state.drawerHasUnsavedEdits = false;
    setSaveStatus(`已保存 · v${updated.version}`);
    await triggerMutate();
    return updated;
  } catch (err) {
    if (err.status === 409 && err.code === "VERSION_CONFLICT") {
      conflictServerItem = err.data.server_item || null;
      setSaveStatus("检测到另一端更新冲突", true);
      renderItemDrawer();
      return null;
    }
    setSaveStatus("保存失败", true);
    showToast(err.message || "保存失败", { type: "error" });
    return null;
  }
}

function scheduleDebouncedSave(getPatch) {
  state.drawerHasUnsavedEdits = true;
  setSaveStatus("有未保存修改…");
  if (saveTimer) clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    saveTimer = null;
    await performSave(getPatch());
  }, 550);
}

function renderItemDrawer() {
  const container = document.getElementById("item-drawer-content");
  if (!currentItem) return;
  const it = currentItem;
  const isDeleted = it.status === "deleted";
  const isRoot = !it.parent_id;
  const canEditTags = isRoot || it.active_children_count > 0;
  const validParents = getValidParentOptions(it);

  const conflictHtml = conflictServerItem
    ? `
      <div class="conflict-banner">
        <span>该事项已在另一台电脑或窗口更新（服务端 v${conflictServerItem.version}）。为防止覆盖，请刷新后核对。</span>
        <button type="button" class="btn btn-xs btn-subtle" id="btn-reload-conflict">加载最新</button>
      </div>
    `
    : "";

  const statusButtonsHtml =
    it.status === "deleted"
      ? `<button type="button" class="btn btn-sage-soft btn-sm" id="act-restore-item">从回收区恢复到待办顶部</button>`
      : it.status === "shelved"
      ? `<button type="button" class="btn btn-sage-soft btn-sm" id="act-restore-item">恢复到待办顶部</button>
         <button type="button" class="btn btn-danger-soft btn-sm" id="act-delete-item">移入回收区</button>`
      : it.status === "done"
      ? `<button type="button" class="btn btn-subtle btn-sm" id="act-uncomplete-item">取消完成（回到待办）</button>
         <button type="button" class="btn btn-danger-soft btn-sm" id="act-delete-item">移入回收区</button>`
      : `<button type="button" class="btn btn-sage-soft btn-sm" id="act-complete-item">标为已完成</button>
         <button type="button" class="btn btn-subtle btn-sm" id="act-shelve-item">手动搁置</button>
         <button type="button" class="btn btn-danger-soft btn-sm" id="act-delete-item">移入回收区</button>`;

  const colorHtml = `<div style="display:flex;flex-direction:column;gap:5px;">
      <div class="color-palette-row">
        ${state.curatedColors
          .map((c) => {
            const isDefaultBlack = c.toUpperCase() === "#111111";
            const isSelected = (it.effective_color || "#111111").toUpperCase() === c.toUpperCase();
            return `<button
              type="button"
              class="swatch-btn ${isSelected ? "selected" : ""}"
              style="background:${c}"
              data-pick-color="${isDefaultBlack ? "" : c}"
              title="${isDefaultBlack ? "默认黑色" : c}"
              ${isDeleted ? "disabled" : ""}
            ></button>`;
          })
          .join("")}
      </div>
      ${
        it.active_children_count > 0
          ? '<span class="muted-text" style="font-size:11px;">修改颜色会递归同步到全部子项目</span>'
          : ""
      }
    </div>`;

  const tagsHtml = canEditTags
    ? `<div class="color-palette-row">
        ${state.tags
          .map((tag) => {
            const isDirect = it.direct_tag_ids.includes(tag.id);
            const isInherited = !isDirect && it.inherited_tag_ids.includes(tag.id);
            return `<button
              type="button"
              class="tag-pill ${isDirect ? "active" : ""} ${isInherited ? "inherited" : ""}"
              data-toggle-tag="${tag.id}"
              ${isDeleted ? "disabled" : ""}
              title="${isInherited ? "继承自上级节点，点击也可在本节点直接挂载" : "点击切换标签"}"
            ># ${escapeHtml(tag.name)}${isInherited ? " (继承)" : ""}</button>`;
          })
          .join("")}
        ${
          isDeleted
            ? ""
            : `<button type="button" class="tag-pill" id="btn-drawer-new-tag" style="border-style:dashed;" title="创建并挂载新标签">+ 新标签</button>`
        }
      </div>`
    : `<div class="color-palette-row">
        ${
          it.effective_tags.length
            ? it.effective_tags
                .map((t) => `<span class="tag-pill inherited"># ${escapeHtml(t.name)} (继承)</span>`)
                .join("")
            : '<span class="muted-text">标签挂载于项目父节点/根节点并向下继承</span>'
        }
      </div>`;

  const linksHtml = it.links.length
    ? it.links
        .map(
          (lk, idx) => `
        <div class="link-row">
          <a href="${escapeHtml(lk.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(lk.url)}">
            ↗ ${escapeHtml(lk.title || lk.url)}
          </a>
          ${
            isDeleted
              ? ""
              : `<button type="button" class="mini-act-btn danger" data-del-link="${idx}" title="移除链接">×</button>`
          }
        </div>`
        )
        .join("")
    : '<div class="muted-text">暂无参考/成果链接</div>';

  const schedsHtml = it.schedules.length
    ? it.schedules
        .map(
          (s) => `
        <div class="drawer-sched-row">
          <div style="display:flex;align-items:center;gap:8px;">
            <button type="button" class="sched-check ${s.is_done ? "checked" : ""}" data-drawer-sched-toggle="${s.id}" title="切换当日完成态">
              ${s.is_done ? "✓" : ""}
            </button>
            <span style="font-family:var(--font-mono);${s.is_done ? "text-decoration:line-through;color:var(--ink-muted)" : ""}">${escapeHtml(s.plan_date)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:6px;">
            <input type="date" class="input input-sm" style="padding:2px 6px;font-size:11.5px;" value="${escapeHtml(s.plan_date)}" data-drawer-sched-move="${s.id}" title="改期（移动到另一天）" />
            <button type="button" class="mini-act-btn danger" data-drawer-sched-cancel="${s.id}" title="取消此日排期">×</button>
          </div>
        </div>`
        )
        .join("")
    : '<div class="muted-text">尚未安排到任何日期</div>';

  container.innerHTML = `
    <div class="drawer-header">
      <div style="display:flex;align-items:center;gap:8px;">
        <span class="status-badge ${escapeHtml(it.status)}">${statusLabel(it.status)}</span>
        <span id="drawer-save-status" class="save-status-text">已保存 · v${it.version}</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        ${
          it.status === "todo"
            ? `<button type="button" class="btn btn-xs ${it.is_pinned ? "btn-primary" : "btn-subtle"}" id="drawer-pin-btn">${
                it.is_pinned ? "已置顶" : "置顶"
              }</button>`
            : ""
        }
        <button type="button" class="icon-btn" id="btn-close-item-drawer" title="关闭 (Esc)">✕</button>
      </div>
    </div>

    <div class="drawer-body">
      ${conflictHtml}

      <div>
        ${
          it.parent_path.length
            ? `<div class="muted-text" style="margin-bottom:4px;">${it.parent_path.map(escapeHtml).join(" / ")}</div>`
            : ""
        }
        <input
          id="drawer-title-input"
          class="drawer-title-input"
          type="text"
          value="${escapeHtml(it.title)}"
          ${isDeleted ? "disabled" : ""}
        />
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:8px;">
        ${statusButtonsHtml}
      </div>

      <div class="drawer-meta-grid">
        <span class="meta-key">上级归属</span>
        <select id="drawer-parent-select" class="input input-sm" ${isDeleted ? "disabled" : ""}>
          <option value="">（顶级根项目 / 独立事项）</option>
          ${validParents
            .map(
              (p) =>
                `<option value="${escapeHtml(p.id)}" ${p.id === it.parent_id ? "selected" : ""}>${escapeHtml(
                  p.full_path.join(" / ")
                )}${p.status === "done" ? "（已完成）" : ""}</option>`
            )
            .join("")}
        </select>

        <span class="meta-key">项目色标</span>
        ${colorHtml}

        <span class="meta-key">父节点标签</span>
        ${tagsHtml}

        <span class="meta-key">活跃时间</span>
        <span class="muted-text" style="font-family:var(--font-mono);">${escapeHtml(
          (it.last_active_at || "").slice(0, 16).replace("T", " ")
        )}${it.shelve_reason === "auto_7wd" ? " · 7工作日自动搁置" : ""}</span>
      </div>

      <!-- Free Markdown Notes -->
      <div class="md-section">
        <div class="md-toolbar">
          <span class="sub-block-title" style="margin:0;">信息与备注（轻量 Markdown）</span>
          <div class="md-mode-tabs">
            <button type="button" class="md-mode-tab ${notesMode === "edit" ? "active" : ""}" data-md-mode="edit">编辑</button>
            <button type="button" class="md-mode-tab ${notesMode === "preview" ? "active" : ""}" data-md-mode="preview">预览</button>
          </div>
        </div>
        ${
          notesMode === "edit"
            ? `<textarea
                id="drawer-notes-textarea"
                class="md-textarea"
                placeholder="支持 **加粗**、- 列表、1. 编号、\`行内代码\` 与 \`\`\` 代码块；原始 HTML 会被安全转义…"
                ${isDeleted ? "disabled" : ""}
              >${escapeHtml(it.notes_md || "")}</textarea>`
            : `<div class="md-preview">${renderMarkdown(it.notes_md || "")}</div>`
        }
      </div>

      <!-- Pure Evidence / Reference Links -->
      <div>
        <div class="sub-block-title">
          <span>参考 / 成果链接（纯链接）</span>
        </div>
        <div class="links-list" style="margin-bottom:8px;">${linksHtml}</div>
        ${
          isDeleted
            ? ""
            : `<form id="drawer-add-link-form" style="display:flex;gap:6px;">
                <input id="link-title-input" type="text" class="input input-sm" style="width:36%;" placeholder="链接名称（可选）" />
                <input id="link-url-input" type="url" class="input input-sm" style="flex:1;" placeholder="https://..." required />
                <button type="submit" class="btn btn-subtle btn-sm">添加</button>
              </form>`
        }
      </div>

      <!-- Schedules Status Block -->
      <div>
        <div class="sub-block-title">
          <span>日历排期（共 ${it.schedules.length} 次）</span>
          ${
            isDeleted
              ? ""
              : `<div style="display:flex;align-items:center;gap:5px;">
                  <input id="drawer-add-sched-date" type="date" class="input input-sm" style="padding:2px 6px;font-size:11.5px;" value="${escapeHtml(
                    state.today
                  )}" />
                  <button type="button" class="btn btn-subtle btn-xs" id="btn-drawer-add-sched">+ 新增排期</button>
                </div>`
          }
        </div>
        <div class="drawer-sched-list">${schedsHtml}</div>
      </div>
    </div>
  `;

  // Bind Drawer Events
  document.getElementById("btn-close-item-drawer").onclick = () => closeDrawers();

  const reloadConflictBtn = document.getElementById("btn-reload-conflict");
  if (reloadConflictBtn) {
    reloadConflictBtn.onclick = async () => {
      await openItemDrawer(it.id);
    };
  }

  const pinBtn = document.getElementById("drawer-pin-btn");
  if (pinBtn) {
    pinBtn.onclick = async () => {
      try {
        currentItem = await api.togglePin(it.id);
        await triggerMutate();
        renderItemDrawer();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  const titleInput = document.getElementById("drawer-title-input");
  titleInput.addEventListener("input", () => {
    const val = titleInput.value;
    scheduleDebouncedSave(() => ({ title: val.trim() || currentItem.title }));
  });

  const notesArea = document.getElementById("drawer-notes-textarea");
  if (notesArea) {
    notesArea.addEventListener("input", () => {
      const val = notesArea.value;
      currentItem.notes_md = val;
      scheduleDebouncedSave(() => ({ notes_md: val }));
    });
  }

  container.querySelectorAll("[data-md-mode]").forEach((btn) => {
    btn.onclick = () => {
      notesMode = btn.dataset.mdMode;
      renderItemDrawer();
    };
  });

  const parentSelect = document.getElementById("drawer-parent-select");
  parentSelect.onchange = async () => {
    const res = await performSave({ parent_id: parentSelect.value || null });
    if (res) {
      if ((res.restored_ancestor_ids || []).length > 0) {
        showToast(`已归入上级，并在待办中复原 ${res.restored_ancestor_ids.length} 个直系父项目`);
      }
      renderItemDrawer();
    }
  };

  container.querySelectorAll("[data-pick-color]").forEach((btn) => {
    btn.onclick = async () => {
      const picked = btn.dataset.pickColor || null;
      const res = await performSave({ color: picked });
      if (res) renderItemDrawer();
    };
  });

  container.querySelectorAll("[data-toggle-tag]").forEach((btn) => {
    btn.onclick = async () => {
      const tid = btn.dataset.toggleTag;
      const next = it.direct_tag_ids.includes(tid)
        ? it.direct_tag_ids.filter((x) => x !== tid)
        : [...it.direct_tag_ids, tid];
      const res = await performSave({ tag_ids: next });
      if (res) renderItemDrawer();
    };
  });

  const newTagBtn = document.getElementById("btn-drawer-new-tag");
  if (newTagBtn) {
    newTagBtn.onclick = async () => {
      const name = window.prompt("输入新标签名称（创建后自动挂载到当前父节点）：");
      if (!name || !name.trim()) return;
      try {
        const created = await api.createTag(name.trim());
        await triggerMutate();
        const res = await performSave({ tag_ids: [...it.direct_tag_ids, created.id] });
        if (res) renderItemDrawer();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  const linkForm = document.getElementById("drawer-add-link-form");
  if (linkForm) {
    linkForm.onsubmit = async (e) => {
      e.preventDefault();
      const t = document.getElementById("link-title-input").value.trim();
      const u = document.getElementById("link-url-input").value.trim();
      if (!u) return;
      const nextLinks = [...it.links, { title: t || u, url: u }];
      const res = await performSave({ links: nextLinks });
      if (res) renderItemDrawer();
    };
  }

  container.querySelectorAll("[data-del-link]").forEach((btn) => {
    btn.onclick = async () => {
      const idx = Number(btn.dataset.delLink);
      const nextLinks = it.links.filter((_, i) => i !== idx);
      const res = await performSave({ links: nextLinks });
      if (res) renderItemDrawer();
    };
  });

  // Status actions
  const completeBtn = document.getElementById("act-complete-item");
  if (completeBtn) {
    completeBtn.onclick = async () => {
      try {
        const res = await api.setItemStatus(it.id, "done");
        const affected = res.affected_ids || [it.id];
        const subCount = Math.max(0, affected.length - 1);
        currentItem = res.item;
        await triggerMutate();
        renderItemDrawer();
        showToast(subCount > 0 ? `已标记为完成（含 ${subCount} 个子项目）` : "已标记为完成", {
          onUndo: async () => {
            await api.setItemStatus(it.id, "todo", { only_ids: affected });
            await triggerMutate();
            if (state.openItemId === it.id) await openItemDrawer(it.id);
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  const uncompleteBtn = document.getElementById("act-uncomplete-item");
  if (uncompleteBtn) {
    uncompleteBtn.onclick = async () => {
      try {
        const res = await api.setItemStatus(it.id, "todo", { cascade: true });
        currentItem = res.item;
        await triggerMutate();
        renderItemDrawer();
        showToast("已回到待办顶部");
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  const shelveBtn = document.getElementById("act-shelve-item");
  if (shelveBtn) {
    shelveBtn.onclick = async () => {
      try {
        const res = await api.setItemStatus(it.id, "shelved");
        const affected = res.affected_ids || [it.id];
        const subCount = Math.max(0, affected.length - 1);
        currentItem = res.item;
        await triggerMutate();
        renderItemDrawer();
        showToast(subCount > 0 ? `已手动搁置（含 ${subCount} 个子项目）` : "已手动搁置", {
          onUndo: async () => {
            await api.setItemStatus(it.id, "todo", { only_ids: affected });
            await triggerMutate();
            if (state.openItemId === it.id) await openItemDrawer(it.id);
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  const restoreBtn = document.getElementById("act-restore-item");
  if (restoreBtn) {
    restoreBtn.onclick = async () => {
      try {
        const res = await api.setItemStatus(it.id, "todo", { cascade: true });
        currentItem = res.item;
        await triggerMutate();
        renderItemDrawer();
        showToast("已恢复到待办顶部");
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  const deleteBtn = document.getElementById("act-delete-item");
  if (deleteBtn) {
    deleteBtn.onclick = () => confirmSoftDeleteItem(it, true);
  }

  // Schedules inside drawer
  const addSchedBtn = document.getElementById("btn-drawer-add-sched");
  if (addSchedBtn) {
    addSchedBtn.onclick = async () => {
      const planDate = document.getElementById("drawer-add-sched-date").value;
      if (!planDate) return;
      try {
        await api.addSchedule(it.id, planDate);
        await triggerMutate();
        await openItemDrawer(it.id);
        showToast(`已新增 ${planDate} 排期`);
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  container.querySelectorAll("[data-drawer-sched-toggle]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api.toggleScheduleDone(btn.dataset.drawerSchedToggle);
        await triggerMutate();
        await openItemDrawer(it.id);
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  });

  container.querySelectorAll("[data-drawer-sched-move]").forEach((inp) => {
    inp.onchange = async () => {
      if (!inp.value) return;
      try {
        await api.moveSchedule(inp.dataset.drawerSchedMove, inp.value);
        await triggerMutate();
        await openItemDrawer(it.id);
        showToast(`排期已移动到 ${inp.value}`);
      } catch (err) {
        showToast(err.message, { type: "error" });
        await openItemDrawer(it.id);
      }
    };
  });

  container.querySelectorAll("[data-drawer-sched-cancel]").forEach((btn) => {
    btn.onclick = async () => {
      const sid = btn.dataset.drawerSchedCancel;
      try {
        await api.cancelSchedule(sid);
        await triggerMutate();
        await openItemDrawer(it.id);
        showToast("已取消该日排期", {
          onUndo: async () => {
            await api.restoreSchedule(sid);
            await triggerMutate();
            if (state.openItemId === it.id) await openItemDrawer(it.id);
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  });
}

export async function confirmSoftDeleteItem(item, reopenAfterUndo = false) {
  const doDelete = async (cascade) => {
    const res = await api.setItemStatus(item.id, "deleted", { cascade });
    await triggerMutate();
    if (state.openItemId === item.id) {
      currentItem = res.item;
      renderItemDrawer();
    }
    showToast(`已将「${item.title}」移入回收区`, {
      onUndo: async () => {
        await api.setItemStatus(item.id, "todo", { cascade: true });
        await triggerMutate();
        if (reopenAfterUndo && state.openItemId === item.id) {
          await openItemDrawer(item.id);
        }
      },
    });
  };

  try {
    await doDelete(false);
  } catch (err) {
    if (err.status === 409 && err.code === "HAS_ACTIVE_CHILDREN") {
      openModal(
        `
          <h3 class="modal-title">连同子事项一并移入回收区？</h3>
          <p class="modal-subtitle">${escapeHtml(err.message)}。系统仅作软删除，之后随时可完整恢复原有层级。</p>
          <div class="modal-footer">
            <button type="button" class="btn btn-subtle btn-sm" id="modal-cancel">取消</button>
            <button type="button" class="btn btn-danger-soft btn-sm" id="modal-confirm-cascade">全部移入回收区</button>
          </div>
        `,
        ({ close }) => {
          document.getElementById("modal-cancel").onclick = close;
          document.getElementById("modal-confirm-cascade").onclick = async () => {
            close();
            try {
              await doDelete(true);
            } catch (e2) {
              showToast(e2.message, { type: "error" });
            }
          };
        }
      );
      return;
    }
    showToast(err.message || "删除失败", { type: "error" });
  }
}

// =========================================================================
// Day Focus Drawer (Click any day number / "+N more" on Month Calendar)
// =========================================================================
export function openDayDrawer(ymd) {
  document.getElementById("item-drawer").classList.add("hidden");
  state.openItemId = null;
  state.openDayDate = ymd;
  document.getElementById("day-drawer").classList.remove("hidden");
  renderDayDrawer();
}

export function refreshOpenDayDrawer() {
  if (state.openDayDate) renderDayDrawer();
}

function renderDayDrawer() {
  const ymd = state.openDayDate;
  if (!ymd) return;
  const container = document.getElementById("day-drawer-content");
  const dayScheds = state.schedules
    .filter((s) => s.plan_date === ymd && (!state.calendarDoneOnly || s.is_done))
    .sort((a, b) => {
      if (Boolean(a.is_done) !== Boolean(b.is_done)) return a.is_done ? 1 : -1;
      const sa = Number(a.sort_order || 0);
      const sb = Number(b.sort_order || 0);
      if (sa !== sb) return sa - sb;
      return String(a.created_at || "").localeCompare(String(b.created_at || ""));
    });
  const doneCount = dayScheds.filter((s) => s.is_done).length;
  const todoItems = state.items.filter((it) => it.status === "todo");

  container.innerHTML = `
    <div class="drawer-header">
      <div>
        <div style="font-family:var(--font-serif);font-size:18px;font-weight:700;">${escapeHtml(ymd)}${
          ymd === state.today ? ' <span class="day-today-label">· 今天</span>' : ""
        }</div>
        <div class="muted-text">${
          state.calendarDoneOnly
            ? dayScheds.length
              ? `仅显示已完成 · 共 ${dayScheds.length} 项`
              : "当日暂无已完成排期"
            : dayScheds.length
            ? `排期 ${doneCount}/${dayScheds.length} 已完成`
            : "当日暂无排期"
        }</div>
      </div>
      <button type="button" class="icon-btn" id="btn-close-day-drawer" title="关闭 (Esc)">✕</button>
    </div>

    <div class="drawer-body">
      <form id="day-quick-create-form" style="display:flex;flex-direction:column;gap:8px;padding:12px;background:var(--bg-canvas);border:1px solid var(--border-light);border-radius:8px;">
        <div class="field-label">在此日快速新增临时事项（同步入待办池）</div>
        <div style="display:flex;gap:6px;">
          <input id="day-qc-title" type="text" class="input input-sm" style="flex:1;" placeholder="输入事项标题…" required autocomplete="off" />
          <button type="submit" class="btn btn-primary btn-sm">新增</button>
        </div>
        <label class="checkbox-inline">
          <input type="checkbox" id="day-qc-done" />
          <span>同时勾选当日完成</span>
        </label>
      </form>

      ${
        todoItems.length
          ? `<form id="day-pick-existing-form" style="display:flex;gap:6px;align-items:center;">
              <select id="day-existing-select" class="input input-sm" style="flex:1;">
                <option value="">从待办池挑选已有事项排到此日…</option>
                ${todoItems
                  .map(
                    (it) =>
                      `<option value="${escapeHtml(it.id)}">${escapeHtml(
                        it.parent_path.length ? `${it.parent_path.join(" / ")} / ${it.title}` : it.title
                      )}</option>`
                  )
                  .join("")}
              </select>
              <button type="submit" class="btn btn-subtle btn-sm">排入</button>
            </form>`
          : ""
      }

      <div>
        <div class="sub-block-title">当日排期清单</div>
        <div class="drawer-sched-list">
          ${
            dayScheds.length === 0
              ? '<div class="empty-state">这一天还没有排期，可以从左侧拖入或上方直接新建。</div>'
              : dayScheds
                  .map(
                    (s) => `
                  <div class="drawer-sched-row" style="border-left:3px solid ${escapeHtml(s.effective_color || "#111111")};">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;">
                      <button type="button" class="sched-check ${s.is_done ? "checked" : ""}" data-day-toggle="${s.id}">
                        ${s.is_done ? "✓" : ""}
                      </button>
                      <div style="min-width:0;flex:1;cursor:pointer;" data-day-open-item="${s.item_id}">
                        <div style="font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;${
                          s.is_done ? "text-decoration:line-through;color:var(--ink-muted);" : ""
                        }">
                          ${escapeHtml(s.item_title || "未命名事项")}${s.item_deleted ? ' <span class="status-badge deleted">已删除</span>' : ""}
                        </div>
                        ${
                          s.parent_path && s.parent_path.length
                            ? `<div class="muted-text" style="font-size:11px;">${escapeHtml(s.parent_path.join(" / "))}</div>`
                            : ""
                        }
                      </div>
                    </div>
                    <div style="display:flex;align-items:center;gap:4px;">
                      <input type="date" class="input input-sm" style="padding:2px 5px;font-size:11px;width:116px;" value="${escapeHtml(s.plan_date)}" data-day-move="${s.id}" title="移动到另一日" />
                      <button type="button" class="mini-act-btn danger" data-day-cancel="${s.id}" title="取消排期">×</button>
                    </div>
                  </div>`
                  )
                  .join("")
          }
        </div>
      </div>
    </div>
  `;

  document.getElementById("btn-close-day-drawer").onclick = () => closeDrawers();

  document.getElementById("day-quick-create-form").onsubmit = async (e) => {
    e.preventDefault();
    const titleEl = document.getElementById("day-qc-title");
    const doneEl = document.getElementById("day-qc-done");
    const title = titleEl.value.trim();
    if (!title) return;
    try {
      await api.quickCreateOnDate({
        title,
        plan_date: ymd,
        is_done: doneEl.checked,
      });
      await triggerMutate();
      renderDayDrawer();
      showToast(`已在 ${ymd} 新增事项并同步入待办池`);
    } catch (err) {
      showToast(err.message, { type: "error" });
    }
  };

  const pickForm = document.getElementById("day-pick-existing-form");
  if (pickForm) {
    pickForm.onsubmit = async (e) => {
      e.preventDefault();
      const itemId = document.getElementById("day-existing-select").value;
      if (!itemId) return;
      try {
        await api.addSchedule(itemId, ymd);
        await triggerMutate();
        renderDayDrawer();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  }

  container.querySelectorAll("[data-day-toggle]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api.toggleScheduleDone(btn.dataset.dayToggle);
        await triggerMutate();
        renderDayDrawer();
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  });

  container.querySelectorAll("[data-day-open-item]").forEach((el) => {
    el.onclick = () => openItemDrawer(el.dataset.dayOpenItem);
  });

  container.querySelectorAll("[data-day-move]").forEach((inp) => {
    inp.onchange = async () => {
      if (!inp.value || inp.value === ymd) return;
      try {
        await api.moveSchedule(inp.dataset.dayMove, inp.value);
        await triggerMutate();
        renderDayDrawer();
        showToast(`排期已移动到 ${inp.value}`);
      } catch (err) {
        showToast(err.message, { type: "error" });
        renderDayDrawer();
      }
    };
  });

  container.querySelectorAll("[data-day-cancel]").forEach((btn) => {
    btn.onclick = async () => {
      const sid = btn.dataset.dayCancel;
      try {
        await api.cancelSchedule(sid);
        await triggerMutate();
        renderDayDrawer();
        showToast("已取消该日排期", {
          onUndo: async () => {
            await api.restoreSchedule(sid);
            await triggerMutate();
            renderDayDrawer();
          },
        });
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  });
}
