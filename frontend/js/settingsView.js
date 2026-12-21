import { api } from "./api.js";
import { escapeHtml } from "./markdown.js";
import { showToast, state } from "./state.js";
import { openItemDrawer } from "./detailDrawer.js";

let onReloadAll = null;
let loadedBackupJson = null;
let loadedPreview = null;

export function initSettingsView({ reloadAll }) {
  onReloadAll = reloadAll;

  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api.updateSettings({
        timezone: document.getElementById("setting-timezone").value,
        week_start_day: Number(document.getElementById("setting-week-start").value),
        auto_shelve_workdays: Number(document.getElementById("setting-auto-shelve").value),
      });
      await onReloadAll();
      showToast("偏好设置已保存");
    } catch (err) {
      showToast(err.message || "保存失败", { type: "error" });
    }
  });

  document.getElementById("btn-create-snapshot").addEventListener("click", async () => {
    try {
      const res = await api.createSnapshot();
      renderSnapshotsList(res.snapshots || []);
      showToast("已生成本地数据库快照");
    } catch (err) {
      showToast(err.message, { type: "error" });
    }
  });

  document.getElementById("btn-export-backup").addEventListener("click", async () => {
    try {
      const backup = await api.exportBackup();
      const blob = new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const day = (backup.exported_at || state.today || "export").slice(0, 10);
      a.href = url;
      a.download = `work-calendar-backup-${day}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast("全量 JSON 备份已导出");
    } catch (err) {
      showToast(err.message || "导出失败", { type: "error" });
    }
  });

  document.getElementById("backup-file-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    document.getElementById("backup-file-name").textContent = file.name;
    try {
      const text = await file.text();
      loadedBackupJson = JSON.parse(text);
      loadedPreview = await api.previewBackup(loadedBackupJson);
      renderBackupPreview();
    } catch (err) {
      loadedBackupJson = null;
      loadedPreview = null;
      const panel = document.getElementById("backup-preview-panel");
      panel.classList.remove("hidden");
      panel.innerHTML = `<div class="form-error">解析或校验失败：${escapeHtml(err.message)}</div>`;
    }
  });
}

export async function renderSettingsView() {
  // Populate preferences
  const tzSel = document.getElementById("setting-timezone");
  const curTz = state.settings.timezone || "Asia/Shanghai";
  if (!Array.from(tzSel.options).some((o) => o.value === curTz)) {
    const opt = document.createElement("option");
    opt.value = curTz;
    opt.textContent = curTz;
    tzSel.appendChild(opt);
  }
  tzSel.value = curTz;
  document.getElementById("setting-week-start").value = String(state.settings.week_start_day || 1);
  document.getElementById("setting-auto-shelve").value = String(state.settings.auto_shelve_workdays || 7);

  const authBadge = document.getElementById("settings-auth-badge");
  authBadge.textContent = state.authEnabled
    ? "访问鉴权：已开启个人密码保护"
    : "访问鉴权：未设密码（可设 CALENDAR_PASSWORD 开启）";

  renderRecycleBin();

  try {
    const snapData = await api.listSnapshots();
    renderSnapshotsList(snapData.snapshots || []);
  } catch {
    renderSnapshotsList([]);
  }
}

function renderSnapshotsList(snapshots) {
  const el = document.getElementById("snapshots-list");
  if (!snapshots.length) {
    el.innerHTML = '<div class="muted-text">尚无快照，首次写入或点击「立即生成快照」时自动创建。</div>';
    return;
  }
  el.innerHTML = snapshots
    .map((s) => {
      const kb = Math.max(1, Math.round((s.size_bytes || 0) / 1024));
      return `
        <div class="snapshot-row">
          <span class="snapshot-name">${escapeHtml(s.filename)}</span>
          <span class="muted-text" style="font-family:var(--font-mono);">${kb} KB</span>
        </div>
      `;
    })
    .join("");
}

function renderBackupPreview() {
  const panel = document.getElementById("backup-preview-panel");
  panel.classList.remove("hidden");
  if (!loadedPreview) return;

  if (!loadedPreview.valid) {
    panel.innerHTML = `
      <div class="form-error" style="margin-bottom:8px;">备份校验未通过，无法导入（共 ${loadedPreview.errors.length} 处问题）：</div>
      <ul style="margin:0;padding-left:18px;font-size:12px;color:var(--danger);">
        ${loadedPreview.errors.slice(0, 10).map((e) => `<li>${escapeHtml(e)}</li>`).join("")}
      </ul>
    `;
    return;
  }

  const sum = loadedPreview.summary;
  const conflicts = loadedPreview.conflicts || [];

  panel.innerHTML = `
    <div class="preview-stats">
      <div class="stat-box">
        <div class="stat-box-num" style="color:var(--sage);">${sum.added}</div>
        <div class="stat-box-label">新增条目</div>
      </div>
      <div class="stat-box">
        <div class="stat-box-num">${sum.unchanged}</div>
        <div class="stat-box-label">完全一致（跳过）</div>
      </div>
      <div class="stat-box">
        <div class="stat-box-num" style="color:${conflicts.length ? "var(--ochre)" : "var(--ink-primary)"};">${conflicts.length}</div>
        <div class="stat-box-label">冲突条目</div>
      </div>
    </div>

    ${
      conflicts.length
        ? `
        <div style="margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;">
          <span class="field-label">冲突默认合并策略：</span>
          <select id="backup-default-strategy" class="select-compact" style="max-width:220px;">
            <option value="keep_local">默认保留本地（推荐）</option>
            <option value="use_import">默认全部选用导入</option>
          </select>
        </div>
        <div class="conflict-list">
          ${conflicts
            .map(
              (c) => `
            <div class="conflict-row">
              <div style="min-width:0;flex:1;">
                <div style="font-weight:600;">${escapeHtml(c.label)}</div>
                <div class="muted-text">本地：${escapeHtml(c.local_summary)}</div>
                <div class="muted-text">导入：${escapeHtml(c.import_summary)}</div>
              </div>
              <select class="select-compact" data-conflict-override="${escapeHtml(`${c.entity}:${c.id}`)}">
                <option value="">跟随默认</option>
                <option value="keep_local">保留本地</option>
                <option value="use_import">选用导入</option>
              </select>
            </div>`
            )
            .join("")}
        </div>`
        : '<div class="muted-text" style="margin-bottom:10px;">无任何冲突，可直接单事务安全导入。</div>'
    }

    <div style="display:flex;align-items:center;justify-content:space-between;">
      <label class="checkbox-inline">
        <input type="checkbox" id="backup-import-settings" checked />
        <span>同时恢复偏好设置</span>
      </label>
      <div style="display:flex;gap:8px;">
        <button type="button" class="btn btn-subtle btn-sm" id="btn-cancel-import">取消</button>
        <button type="button" class="btn btn-primary btn-sm" id="btn-commit-import">确认单事务导入</button>
      </div>
    </div>
  `;

  document.getElementById("btn-cancel-import").onclick = () => {
    loadedBackupJson = null;
    loadedPreview = null;
    panel.classList.add("hidden");
    document.getElementById("backup-file-input").value = "";
    document.getElementById("backup-file-name").textContent = "未选择文件";
  };

  document.getElementById("btn-commit-import").onclick = async () => {
    const strategyEl = document.getElementById("backup-default-strategy");
    const defaultStrategy = strategyEl ? strategyEl.value : "keep_local";
    const overrides = {};
    panel.querySelectorAll("[data-conflict-override]").forEach((sel) => {
      if (sel.value) overrides[sel.dataset.conflictOverride] = sel.value;
    });
    const importSettings = document.getElementById("backup-import-settings").checked;

    try {
      const res = await api.importBackup(loadedBackupJson, defaultStrategy, overrides, importSettings);
      loadedBackupJson = null;
      loadedPreview = null;
      panel.classList.add("hidden");
      document.getElementById("backup-file-input").value = "";
      document.getElementById("backup-file-name").textContent = "未选择文件";
      await onReloadAll();
      showToast(`导入成功（写入 ${res.items_applied} 条事项、${res.schedules_applied} 条排期）`);
    } catch (err) {
      showToast(err.message || "导入失败，已回滚", { type: "error" });
    }
  };
}

function renderRecycleBin() {
  const deleted = state.items.filter((it) => it.status === "deleted");
  document.getElementById("recycle-count-badge").textContent = `${deleted.length} 项`;
  const listEl = document.getElementById("recycle-bin-list");

  if (!deleted.length) {
    listEl.innerHTML = '<div class="muted-text">回收区为空。</div>';
    return;
  }

  listEl.innerHTML = deleted
    .map(
      (it) => `
      <div class="recycle-row">
        <div style="min-width:0;flex:1;">
          <div style="font-weight:500;cursor:pointer;" data-recycle-open="${it.id}">${escapeHtml(it.title)}</div>
          <div class="muted-text" style="font-size:11.5px;">
            ${it.parent_path.length ? `${escapeHtml(it.parent_path.join(" / "))} · ` : ""}
            删除于 ${escapeHtml((it.deleted_at || "").slice(0, 16).replace("T", " "))}
            ${it.schedule_total > 0 ? ` · 保留 ${it.schedule_total} 条历史排期` : ""}
          </div>
        </div>
        <button type="button" class="btn btn-sage-soft btn-xs" data-recycle-restore="${it.id}">恢复到待办顶部</button>
      </div>
    `
    )
    .join("");

  listEl.querySelectorAll("[data-recycle-open]").forEach((el) => {
    el.onclick = () => openItemDrawer(el.dataset.recycleOpen);
  });

  listEl.querySelectorAll("[data-recycle-restore]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api.setItemStatus(btn.dataset.recycleRestore, "todo", { cascade: true });
        await onReloadAll();
        showToast("已恢复到待办顶部");
      } catch (err) {
        showToast(err.message, { type: "error" });
      }
    };
  });
}
