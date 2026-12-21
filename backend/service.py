from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from .db import Database
from .domain import (
    CURATED_COLORS,
    DEFAULT_ITEM_COLOR,
    MAX_TREE_DEPTH,
    VALID_ITEM_STATUSES,
    VALID_SHELVE_REASONS,
    VALID_WEEK_START_DAYS,
    DomainError,
    compute_ancestor_chain,
    count_workdays_between,
    generate_uuidv7,
    get_descendants,
    get_zoneinfo,
    now_iso,
    parse_iso_date_in_tz,
    parse_ymd,
    today_date,
    validate_color,
    validate_full_tree,
    validate_links,
    validate_tree_move,
)

BACKUP_SCHEMA_VERSION = 1


class CalendarService:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------
    # Settings helpers
    # ------------------------------------------------------------------
    def _get_settings_row(self, conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute(
            "SELECT timezone, week_start_day, auto_shelve_workdays, updated_at FROM settings WHERE id = 1"
        ).fetchone()
        if row is None:
            return {
                "timezone": "Asia/Shanghai",
                "week_start_day": 1,
                "auto_shelve_workdays": 7,
                "updated_at": now_iso("Asia/Shanghai"),
            }
        return dict(row)

    def get_settings(self) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            return self._get_settings_row(conn)

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            current = self._get_settings_row(conn)

        tz_name = str(payload.get("timezone", current["timezone"])).strip()
        get_zoneinfo(tz_name)  # validates timezone

        week_start_day = int(payload.get("week_start_day", current["week_start_day"]))
        if week_start_day not in VALID_WEEK_START_DAYS:
            raise DomainError("周起始日只能为 1（周一）或 7（周日）", code="INVALID_WEEK_START")

        auto_shelve_workdays = int(
            payload.get("auto_shelve_workdays", current["auto_shelve_workdays"])
        )
        if auto_shelve_workdays < 1 or auto_shelve_workdays > 365:
            raise DomainError("自动搁置工作日数必须在 1 到 365 之间", code="INVALID_SHELVE_DAYS")

        ts = now_iso(tz_name)
        with self.db.write_transaction(tz_name=tz_name) as conn:
            conn.execute(
                """
                UPDATE settings
                SET timezone = ?, week_start_day = ?, auto_shelve_workdays = ?, updated_at = ?
                WHERE id = 1
                """,
                (tz_name, week_start_day, auto_shelve_workdays, ts),
            )
            return self._get_settings_row(conn)

    # ------------------------------------------------------------------
    # Internal tree / enrichment helpers
    # ------------------------------------------------------------------
    def _load_all_items_map(self, conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        rows = conn.execute("SELECT * FROM items").fetchall()
        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["links"] = json.loads(d.pop("links_json") or "[]")
            d["is_pinned"] = bool(d["is_pinned"])
            result[d["id"]] = d
        return result

    def _load_active_tags_map(self, conn: sqlite3.Connection) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
        tag_rows = conn.execute(
            "SELECT id, name, deleted_at, created_at, updated_at FROM tags WHERE deleted_at IS NULL ORDER BY LOWER(name) ASC"
        ).fetchall()
        tags_map = {r["id"]: dict(r) for r in tag_rows}
        link_rows = conn.execute("SELECT item_id, tag_id FROM item_tags").fetchall()
        item_tags_map: dict[str, list[str]] = {}
        for lr in link_rows:
            if lr["tag_id"] in tags_map:
                item_tags_map.setdefault(lr["item_id"], []).append(lr["tag_id"])
        return tags_map, item_tags_map

    def _enrich_items(
        self,
        items_map: dict[str, dict[str, Any]],
        tags_map: dict[str, dict[str, Any]],
        item_tags_map: dict[str, list[str]],
        schedule_counts: dict[str, dict[str, int]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        parent_map = {iid: it["parent_id"] for iid, it in items_map.items()}
        children_count: dict[str, int] = {}
        active_children_count: dict[str, int] = {}
        for it in items_map.values():
            pid = it["parent_id"]
            if pid:
                children_count[pid] = children_count.get(pid, 0) + 1
                if it["status"] != "deleted":
                    active_children_count[pid] = active_children_count.get(pid, 0) + 1

        enriched: dict[str, dict[str, Any]] = {}
        for iid, raw in items_map.items():
            it = dict(raw)
            try:
                ancestors = compute_ancestor_chain(iid, parent_map)
            except DomainError:
                ancestors = []
            # ancestors = [parent, grandparent] -> reverse for root-first path
            root_first = list(reversed(ancestors))
            root_id = root_first[0] if root_first else iid
            root_item = items_map.get(root_id, it)

            effective_color = it["color"]
            if not effective_color:
                for aid in ancestors:
                    anc_color = items_map.get(aid, {}).get("color")
                    if anc_color:
                        effective_color = anc_color
                        break
            effective_color = effective_color or DEFAULT_ITEM_COLOR
            parent_path = [items_map[aid]["title"] for aid in root_first if aid in items_map]
            full_path = parent_path + [it["title"]]

            direct_tag_ids = list(item_tags_map.get(iid, []))
            inherited_tag_ids: list[str] = []
            seen_tags = set(direct_tag_ids)
            for aid in root_first:
                for tid in item_tags_map.get(aid, []):
                    if tid not in seen_tags:
                        seen_tags.add(tid)
                        inherited_tag_ids.append(tid)

            all_tag_ids = direct_tag_ids + inherited_tag_ids
            sc = (schedule_counts or {}).get(iid, {"total": 0, "done": 0})

            it["depth"] = 1 + len(ancestors)
            it["root_id"] = root_id
            it["ancestor_ids"] = root_first
            it["parent_path"] = parent_path
            it["full_path"] = full_path
            it["effective_color"] = effective_color
            it["direct_tag_ids"] = direct_tag_ids
            it["inherited_tag_ids"] = inherited_tag_ids
            it["effective_tag_ids"] = all_tag_ids
            it["direct_tags"] = [tags_map[t] for t in direct_tag_ids if t in tags_map]
            it["effective_tags"] = [tags_map[t] for t in all_tag_ids if t in tags_map]
            it["children_count"] = children_count.get(iid, 0)
            it["active_children_count"] = active_children_count.get(iid, 0)
            it["schedule_total"] = sc["total"]
            it["schedule_done"] = sc["done"]
            it["has_notes"] = bool((it["notes_md"] or "").strip())
            it["links_count"] = len(it["links"])
            enriched[iid] = it
        return enriched

    def _max_pool_order(self, conn: sqlite3.Connection, is_pinned: int) -> float:
        row = conn.execute(
            "SELECT MAX(pool_sort_order) AS m FROM items WHERE status = 'todo' AND is_pinned = ?",
            (is_pinned,),
        ).fetchone()
        return float(row["m"]) if row and row["m"] is not None else 0.0

    def _max_tree_order(self, conn: sqlite3.Connection, parent_id: str | None) -> float:
        if parent_id is None:
            row = conn.execute("SELECT MAX(tree_sort_order) AS m FROM items WHERE parent_id IS NULL").fetchone()
        else:
            row = conn.execute(
                "SELECT MAX(tree_sort_order) AS m FROM items WHERE parent_id = ?",
                (parent_id,),
            ).fetchone()
        return float(row["m"]) if row and row["m"] is not None else 0.0

    def _max_day_schedule_order(self, conn: sqlite3.Connection, plan_date: str) -> float:
        row = conn.execute(
            "SELECT MAX(sort_order) AS m FROM schedules WHERE plan_date = ? AND deleted_at IS NULL",
            (plan_date,),
        ).fetchone()
        return float(row["m"]) if row and row["m"] is not None else 0.0

    def _restore_done_ancestors_in_conn(
        self, conn: sqlite3.Connection, parent_id: str | None, ts: str
    ) -> list[str]:
        """When an active todo item is placed under a completed parent, restore all direct done ancestors to todo."""
        if parent_id is None:
            return []
        rows = conn.execute("SELECT id, parent_id, status FROM items").fetchall()
        parent_map = {r["id"]: r["parent_id"] for r in rows}
        status_map = {r["id"]: r["status"] for r in rows}
        chain = [parent_id] + compute_ancestor_chain(parent_id, parent_map)
        done_ancestors = [aid for aid in chain if status_map.get(aid) == "done"]
        if not done_ancestors:
            return []

        base_order = self._max_pool_order(conn, 0) + 1024.0
        for idx, aid in enumerate(done_ancestors):
            conn.execute(
                """
                UPDATE items
                SET status = 'todo', completed_date = NULL, shelve_reason = NULL,
                    is_pinned = 0, pool_sort_order = ?, last_active_at = ?,
                    version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (base_order + idx * 10.0, ts, ts, aid),
            )
        return done_ancestors

    def _refresh_activity_with_ancestors(
        self, conn: sqlite3.Connection, item_id: str, ts_iso: str
    ) -> None:
        """Refresh last_active_at on item_id and all of its ancestors."""
        rows = conn.execute("SELECT id, parent_id, last_active_at FROM items").fetchall()
        parent_map = {r["id"]: r["parent_id"] for r in rows}
        active_map = {r["id"]: r["last_active_at"] for r in rows}

        targets = [item_id]
        try:
            targets.extend(compute_ancestor_chain(item_id, parent_map))
        except DomainError:
            pass

        for tid in targets:
            existing = active_map.get(tid)
            # Only move last_active_at forward (or set if missing)
            if not existing or ts_iso >= existing:
                conn.execute(
                    "UPDATE items SET last_active_at = ? WHERE id = ?",
                    (ts_iso, tid),
                )

    def _get_schedule_counts(self, conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
        rows = conn.execute(
            """
            SELECT item_id, COUNT(*) AS total, SUM(is_done) AS done
            FROM schedules
            WHERE deleted_at IS NULL
            GROUP BY item_id
            """
        ).fetchall()
        return {r["item_id"]: {"total": int(r["total"]), "done": int(r["done"] or 0)} for r in rows}

    # ------------------------------------------------------------------
    # 7-Workday Silent Auto-Shelve Engine
    # ------------------------------------------------------------------
    def run_auto_shelve(self, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        """Silently shelve inactive non-pinned todo items after N workdays (Mon-Fri)."""
        with self.db.read_conn() as conn:
            settings = self._get_settings_row(conn)

        tz_name = settings["timezone"]
        threshold = int(settings["auto_shelve_workdays"])
        today = today_date(tz_name, now_dt=now_dt)
        today_str = today.isoformat()
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name, create_snapshot=False) as conn:
            items = conn.execute("SELECT * FROM items").fetchall()
            if not items:
                return {"shelved_ids": [], "refreshed_ids": []}

            items_map = {r["id"]: dict(r) for r in items}
            parent_map = {iid: it["parent_id"] for iid, it in items_map.items()}
            children_map: dict[str, list[str]] = {}
            for iid, pid in parent_map.items():
                if pid is not None:
                    children_map.setdefault(pid, []).append(iid)

            # 1. Refresh last_active_at if an item has any active schedule whose plan_date <= today
            sched_rows = conn.execute(
                """
                SELECT item_id, MAX(plan_date) AS max_reached_date
                FROM schedules
                WHERE deleted_at IS NULL AND plan_date <= ?
                GROUP BY item_id
                """,
                (today_str,),
            ).fetchall()

            refreshed_ids: list[str] = []
            for sr in sched_rows:
                iid = sr["item_id"]
                reached_date_str = sr["max_reached_date"]
                if not reached_date_str or iid not in items_map:
                    continue
                reached_date = parse_ymd(reached_date_str)
                cur_active_date = parse_iso_date_in_tz(items_map[iid]["last_active_at"], tz_name)
                if reached_date > cur_active_date:
                    tz = get_zoneinfo(tz_name)
                    reached_iso = dt.datetime.combine(reached_date, dt.time(9, 0), tzinfo=tz).isoformat()
                    self._refresh_activity_with_ancestors(conn, iid, reached_iso)
                    items_map[iid]["last_active_at"] = reached_iso
                    refreshed_ids.append(iid)

            # Reload last_active_at after ancestor propagation
            if refreshed_ids:
                for r in conn.execute("SELECT id, last_active_at FROM items").fetchall():
                    if r["id"] in items_map:
                        items_map[r["id"]]["last_active_at"] = r["last_active_at"]

            # 2. Items with today or future active schedules are exempt
            future_sched_rows = conn.execute(
                """
                SELECT DISTINCT item_id
                FROM schedules
                WHERE deleted_at IS NULL AND plan_date >= ?
                """,
                (today_str,),
            ).fetchall()
            has_today_or_future_sched = {r["item_id"] for r in future_sched_rows}

            # 3. Evaluate from deepest nodes upward so if all children get shelved in the same pass,
            #    parent status is evaluated accurately without premature shelving
            depth_list: list[tuple[int, str]] = []
            for iid in items_map:
                try:
                    d = 1 + len(compute_ancestor_chain(iid, parent_map))
                except DomainError:
                    d = 1
                depth_list.append((d, iid))
            depth_list.sort(key=lambda x: x[0], reverse=True)

            shelved_ids: list[str] = []
            for _, iid in depth_list:
                it = items_map[iid]
                if it["status"] != "todo":
                    continue
                if it["is_pinned"]:
                    continue
                if iid in has_today_or_future_sched:
                    continue

                # Check if any descendant is still active (todo)
                desc_ids = get_descendants(iid, children_map)
                if any(items_map[did]["status"] == "todo" for did in desc_ids if did in items_map):
                    continue

                last_active_date = parse_iso_date_in_tz(it["last_active_at"], tz_name)
                workdays_elapsed = count_workdays_between(last_active_date, today)
                if workdays_elapsed >= threshold:
                    conn.execute(
                        """
                        UPDATE items
                        SET status = 'shelved', shelve_reason = 'auto_7wd',
                            version = version + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (ts, iid),
                    )
                    it["status"] = "shelved"
                    it["shelve_reason"] = "auto_7wd"
                    shelved_ids.append(iid)

            return {"shelved_ids": shelved_ids, "refreshed_ids": refreshed_ids}

    # ------------------------------------------------------------------
    # Bootstrap / State Read
    # ------------------------------------------------------------------
    def get_bootstrap(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        run_shelve: bool = True,
        now_dt: dt.datetime | None = None,
    ) -> dict[str, Any]:
        if run_shelve:
            self.run_auto_shelve(now_dt=now_dt)

        with self.db.read_conn() as conn:
            settings = self._get_settings_row(conn)
            tz_name = settings["timezone"]
            today = today_date(tz_name, now_dt=now_dt)
            items_map = self._load_all_items_map(conn)
            tags_map, item_tags_map = self._load_active_tags_map(conn)
            sched_counts = self._get_schedule_counts(conn)
            enriched = self._enrich_items(items_map, tags_map, item_tags_map, sched_counts)

            items_list = sorted(
                enriched.values(),
                key=lambda x: (
                    0 if x["status"] == "todo" else 1,
                    0 if x["is_pinned"] else 1,
                    -float(x["pool_sort_order"]),
                ),
            )

            schedules = self._query_schedules_in_conn(conn, enriched, start_date, end_date)
            weekly_goals = self._query_weekly_goals_in_conn(conn, start_date, end_date)
            return {
                "today": today.isoformat(),
                "settings": settings,
                "curated_colors": list(CURATED_COLORS),
                "tags": list(tags_map.values()),
                "items": items_list,
                "schedules": schedules,
                "weekly_goals": weekly_goals,
            }

    def _query_weekly_goals_in_conn(
        self,
        conn: sqlite3.Connection,
        start_date: str | None,
        end_date: str | None,
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        sql = "SELECT week_start_date, content, updated_at FROM weekly_goals WHERE 1=1"
        if start_date:
            parse_ymd(start_date, "开始日期")
            sql += " AND week_start_date >= ?"
            params.append(start_date)
        if end_date:
            parse_ymd(end_date, "结束日期")
            sql += " AND week_start_date <= ?"
            params.append(end_date)
        sql += " ORDER BY week_start_date ASC"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_weekly_goals(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            return self._query_weekly_goals_in_conn(conn, start_date, end_date)

    def upsert_weekly_goal(
        self, week_start_date: str, content: str, now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        parse_ymd(week_start_date, "周起始日期")
        text = str(content if content is not None else "")
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            conn.execute(
                """
                INSERT INTO weekly_goals (week_start_date, content, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(week_start_date) DO UPDATE SET
                    content = excluded.content,
                    updated_at = excluded.updated_at
                """,
                (week_start_date, text, ts),
            )
            row = conn.execute(
                "SELECT week_start_date, content, updated_at FROM weekly_goals WHERE week_start_date = ?",
                (week_start_date,),
            ).fetchone()
            return dict(row)

    def _query_schedules_in_conn(
        self,
        conn: sqlite3.Connection,
        enriched: dict[str, dict[str, Any]],
        start_date: str | None,
        end_date: str | None,
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        sql = "SELECT * FROM schedules WHERE deleted_at IS NULL"
        if start_date:
            parse_ymd(start_date, "开始日期")
            sql += " AND plan_date >= ?"
            params.append(start_date)
        if end_date:
            parse_ymd(end_date, "结束日期")
            sql += " AND plan_date <= ?"
            params.append(end_date)
        sql += " ORDER BY plan_date ASC, sort_order ASC, created_at ASC"
        rows = conn.execute(sql, params).fetchall()

        result: list[dict[str, Any]] = []
        for r in rows:
            s = dict(r)
            s["is_done"] = bool(s["is_done"])
            it = enriched.get(s["item_id"])
            if it:
                s["item_title"] = it["title"]
                s["item_status"] = it["status"]
                s["item_deleted"] = it["status"] == "deleted"
                s["effective_color"] = it["effective_color"]
                s["parent_path"] = it["parent_path"]
                s["root_id"] = it["root_id"]
                s["effective_tag_ids"] = it["effective_tag_ids"]
                s["has_notes"] = it["has_notes"]
                s["links_count"] = it["links_count"]
            result.append(s)
        return result

    def list_schedules(self, start_date: str | None = None, end_date: str | None = None) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            items_map = self._load_all_items_map(conn)
            tags_map, item_tags_map = self._load_active_tags_map(conn)
            sched_counts = self._get_schedule_counts(conn)
            enriched = self._enrich_items(items_map, tags_map, item_tags_map, sched_counts)
            return self._query_schedules_in_conn(conn, enriched, start_date, end_date)

    # ------------------------------------------------------------------
    # Item Operations
    # ------------------------------------------------------------------
    def get_item_detail(self, item_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            items_map = self._load_all_items_map(conn)
            if item_id not in items_map:
                raise DomainError("事项不存在", code="NOT_FOUND", status=404)
            tags_map, item_tags_map = self._load_active_tags_map(conn)
            sched_counts = self._get_schedule_counts(conn)
            enriched = self._enrich_items(items_map, tags_map, item_tags_map, sched_counts)

            item = enriched[item_id]
            sched_rows = conn.execute(
                """
                SELECT * FROM schedules
                WHERE item_id = ? AND deleted_at IS NULL
                ORDER BY plan_date DESC, created_at DESC
                """,
                (item_id,),
            ).fetchall()
            item["schedules"] = [
                {**dict(r), "is_done": bool(r["is_done"])} for r in sched_rows
            ]
            children = [
                c
                for c in enriched.values()
                if c["parent_id"] == item_id and c["status"] != "deleted"
            ]
            children.sort(key=lambda c: float(c["tree_sort_order"]))
            item["children"] = children
            return item

    def list_items(
        self,
        status: str | None = None,
        q: str | None = None,
        root_id: str | None = None,
        tag_id: str | None = None,
        include_shelved: bool = True,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            items_map = self._load_all_items_map(conn)
            tags_map, item_tags_map = self._load_active_tags_map(conn)
            sched_counts = self._get_schedule_counts(conn)
            enriched = self._enrich_items(items_map, tags_map, item_tags_map, sched_counts)

        query = (q or "").strip().lower()
        results: list[dict[str, Any]] = []
        for it in enriched.values():
            if status:
                if it["status"] != status:
                    continue
            else:
                if it["status"] == "deleted" and not include_deleted:
                    continue
                if it["status"] == "shelved" and not include_shelved:
                    continue

            if root_id and it["root_id"] != root_id:
                continue

            if tag_id and tag_id not in it["effective_tag_ids"]:
                continue

            if query:
                haystack = f"{it['title']}\n{it['notes_md']}\n{' '.join(it['parent_path'])}".lower()
                if query not in haystack:
                    continue

            results.append(it)

        results.sort(
            key=lambda x: (
                0 if x["is_pinned"] else 1,
                -float(x["pool_sort_order"]),
            )
        )
        return results

    def create_item(self, payload: dict[str, Any], now_dt: dt.datetime | None = None) -> dict[str, Any]:
        title = str(payload.get("title", "")).strip()
        if not title:
            raise DomainError("事项标题不能为空", code="EMPTY_TITLE")
        notes_md = str(payload.get("notes_md", "") or "")
        links = validate_links(payload.get("links", []))
        parent_id = payload.get("parent_id") or None
        color = validate_color(payload.get("color"))
        if color == DEFAULT_ITEM_COLOR:
            color = None
        is_pinned = 1 if payload.get("is_pinned") else 0
        tag_ids = payload.get("tag_ids") or []

        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]

        ts = now_iso(tz_name, now_dt=now_dt)
        new_id = generate_uuidv7()

        with self.db.write_transaction(tz_name=tz_name) as conn:
            if parent_id is not None:
                rows = conn.execute("SELECT id, parent_id, status, color FROM items").fetchall()
                parent_map = {r["id"]: r["parent_id"] for r in rows}
                status_map = {r["id"]: r["status"] for r in rows}
                color_map = {r["id"]: r["color"] for r in rows}
                parent_map[new_id] = None
                validate_tree_move(new_id, parent_id, parent_map, status_map)
                # Inherit parent's manually assigned color if child didn't specify one
                if color is None:
                    color = color_map.get(parent_id)

            pool_order = self._max_pool_order(conn, is_pinned) + 1024.0
            tree_order = self._max_tree_order(conn, parent_id) + 1024.0

            conn.execute(
                """
                INSERT INTO items (
                    id, title, notes_md, links_json, parent_id, color, status,
                    is_pinned, pool_sort_order, tree_sort_order, last_active_at,
                    completed_date, shelve_reason, deleted_at, version, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'todo', ?, ?, ?, ?, NULL, NULL, NULL, 1, ?, ?)
                """,
                (
                    new_id,
                    title,
                    notes_md,
                    json.dumps(links, ensure_ascii=False),
                    parent_id,
                    color,
                    is_pinned,
                    pool_order,
                    tree_order,
                    ts,
                    ts,
                    ts,
                ),
            )

            if tag_ids:
                self._apply_item_tags_in_conn(conn, new_id, parent_id, tag_ids, ts)

            restored_ancestors: list[str] = []
            if parent_id is not None:
                restored_ancestors = self._restore_done_ancestors_in_conn(conn, parent_id, ts)
                self._refresh_activity_with_ancestors(conn, parent_id, ts)

        detail = self.get_item_detail(new_id)
        if restored_ancestors:
            detail["restored_ancestor_ids"] = restored_ancestors
        return detail

    def quick_create_on_date(self, payload: dict[str, Any], now_dt: dt.datetime | None = None) -> dict[str, Any]:
        """Atomically create an independent root Item + a Schedule on plan_date."""
        title = str(payload.get("title", "")).strip()
        if not title:
            raise DomainError("事项标题不能为空", code="EMPTY_TITLE")
        plan_date_str = str(payload.get("plan_date", "")).strip()
        parse_ymd(plan_date_str, "排期日期")
        notes_md = str(payload.get("notes_md", "") or "")
        links = validate_links(payload.get("links", []))
        parent_id = payload.get("parent_id") or None
        color = validate_color(payload.get("color"))
        if color == DEFAULT_ITEM_COLOR:
            color = None
        mark_schedule_done = bool(payload.get("is_done", False))
        mark_item_done = bool(payload.get("mark_item_done", False))
        if mark_item_done:
            mark_schedule_done = True

        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]

        ts = now_iso(tz_name, now_dt=now_dt)
        new_item_id = generate_uuidv7()
        new_sched_id = generate_uuidv7()

        with self.db.write_transaction(tz_name=tz_name) as conn:
            if parent_id is not None:
                rows = conn.execute("SELECT id, parent_id, status, color FROM items").fetchall()
                parent_map = {r["id"]: r["parent_id"] for r in rows}
                status_map = {r["id"]: r["status"] for r in rows}
                color_map = {r["id"]: r["color"] for r in rows}
                parent_map[new_item_id] = None
                validate_tree_move(new_item_id, parent_id, parent_map, status_map)
                if color is None:
                    color = color_map.get(parent_id)

            pool_order = self._max_pool_order(conn, 0) + 1024.0
            tree_order = self._max_tree_order(conn, parent_id) + 1024.0
            status = "done" if mark_item_done else "todo"
            completed_date = plan_date_str if mark_item_done else None

            conn.execute(
                """
                INSERT INTO items (
                    id, title, notes_md, links_json, parent_id, color, status,
                    is_pinned, pool_sort_order, tree_sort_order, last_active_at,
                    completed_date, shelve_reason, deleted_at, version, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, NULL, NULL, 1, ?, ?)
                """,
                (
                    new_item_id,
                    title,
                    notes_md,
                    json.dumps(links, ensure_ascii=False),
                    parent_id,
                    color,
                    status,
                    pool_order,
                    tree_order,
                    ts,
                    completed_date,
                    ts,
                    ts,
                ),
            )
            sched_order = self._max_day_schedule_order(conn, plan_date_str) + 1024.0
            conn.execute(
                """
                INSERT INTO schedules (id, item_id, plan_date, is_done, sort_order, deleted_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (new_sched_id, new_item_id, plan_date_str, 1 if mark_schedule_done else 0, sched_order, ts, ts),
            )
            restored_ancestors: list[str] = []
            if parent_id is not None:
                if not mark_item_done:
                    restored_ancestors = self._restore_done_ancestors_in_conn(conn, parent_id, ts)
                self._refresh_activity_with_ancestors(conn, parent_id, ts)

        item = self.get_item_detail(new_item_id)
        schedule = next((s for s in item["schedules"] if s["id"] == new_sched_id), None)
        return {"item": item, "schedule": schedule, "restored_ancestor_ids": restored_ancestors}

    def _apply_item_tags_in_conn(
        self,
        conn: sqlite3.Connection,
        item_id: str,
        parent_id: str | None,
        tag_ids: list[str],
        ts: str,
    ) -> None:
        # Tags live on root / parent nodes (or independent root tasks)
        has_children = (
            conn.execute(
                "SELECT 1 FROM items WHERE parent_id = ? AND status != 'deleted' LIMIT 1",
                (item_id,),
            ).fetchone()
            is not None
        )
        if parent_id is not None and not has_children and len(tag_ids) > 0:
            raise DomainError(
                "标签挂载在项目父节点/根节点上，叶节点自动继承所属父节点标签",
                code="TAG_ONLY_ON_PARENT_OR_ROOT",
            )

        unique_ids = list(dict.fromkeys(tag_ids))
        for tid in unique_ids:
            row = conn.execute(
                "SELECT id FROM tags WHERE id = ? AND deleted_at IS NULL", (tid,)
            ).fetchone()
            if row is None:
                raise DomainError(f"标签不存在或已删除: {tid}", code="TAG_NOT_FOUND")

        conn.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
        for tid in unique_ids:
            conn.execute(
                "INSERT INTO item_tags (item_id, tag_id, created_at) VALUES (?, ?, ?)",
                (item_id, tid, ts),
            )

    def update_item(
        self, item_id: str, payload: dict[str, Any], now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]

        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainError("事项不存在", code="NOT_FOUND", status=404)
            current = dict(row)

            expected_version = payload.get("expected_version")
            if expected_version is not None and int(expected_version) != int(current["version"]):
                server_item = self._get_item_in_conn_for_conflict(conn, item_id)
                raise DomainError(
                    "该事项已在另一窗口或另一台电脑上更新，请刷新后核对再保存",
                    code="VERSION_CONFLICT",
                    status=409,
                    extra={"server_item": server_item},
                )

            title = current["title"]
            if "title" in payload:
                title = str(payload["title"] or "").strip()
                if not title:
                    raise DomainError("事项标题不能为空", code="EMPTY_TITLE")

            notes_md = current["notes_md"]
            if "notes_md" in payload:
                notes_md = str(payload["notes_md"] or "")

            links_json = current["links_json"]
            if "links" in payload:
                links_json = json.dumps(validate_links(payload["links"]), ensure_ascii=False)

            color = current["color"]
            color_changed = False
            if "color" in payload:
                next_color = validate_color(payload["color"])
                if next_color == DEFAULT_ITEM_COLOR:
                    next_color = None
                color = next_color
                color_changed = True

            parent_id = current["parent_id"]
            if "parent_id" in payload:
                new_parent_id = payload["parent_id"] or None
                if new_parent_id != parent_id:
                    rows = conn.execute("SELECT id, parent_id, status, color FROM items").fetchall()
                    parent_map = {r["id"]: r["parent_id"] for r in rows}
                    status_map = {r["id"]: r["status"] for r in rows}
                    color_map = {r["id"]: r["color"] for r in rows}
                    validate_tree_move(item_id, new_parent_id, parent_map, status_map)
                    parent_id = new_parent_id
                    # If moved under a parent with a manually assigned color, recursively inherit it
                    if not color_changed and new_parent_id is not None and color_map.get(new_parent_id):
                        color = color_map[new_parent_id]
                        color_changed = True

            completed_date = current["completed_date"]
            if "completed_date" in payload and current["status"] == "done":
                cd = payload["completed_date"]
                if cd:
                    parse_ymd(str(cd), "完成日期")
                    completed_date = str(cd)

            conn.execute(
                """
                UPDATE items
                SET title = ?, notes_md = ?, links_json = ?, parent_id = ?, color = ?,
                    completed_date = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (title, notes_md, links_json, parent_id, color, completed_date, ts, item_id),
            )

            # Recursively propagate color to all descendant sub-items
            if color_changed:
                all_rows = conn.execute("SELECT id, parent_id FROM items").fetchall()
                children_map: dict[str, list[str]] = {}
                for r in all_rows:
                    if r["parent_id"] is not None:
                        children_map.setdefault(r["parent_id"], []).append(r["id"])
                for desc_id in get_descendants(item_id, children_map):
                    conn.execute(
                        "UPDATE items SET color = ?, version = version + 1, updated_at = ? WHERE id = ?",
                        (color, ts, desc_id),
                    )

            if "tag_ids" in payload:
                self._apply_item_tags_in_conn(conn, item_id, parent_id, payload["tag_ids"] or [], ts)

            restored_ancestors: list[str] = []
            if parent_id is not None and current["status"] == "todo" and parent_id != current["parent_id"]:
                restored_ancestors = self._restore_done_ancestors_in_conn(conn, parent_id, ts)

            self._refresh_activity_with_ancestors(conn, item_id, ts)

        detail = self.get_item_detail(item_id)
        if restored_ancestors:
            detail["restored_ancestor_ids"] = restored_ancestors
        return detail

    def _get_item_in_conn_for_conflict(self, conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
        items_map = self._load_all_items_map(conn)
        tags_map, item_tags_map = self._load_active_tags_map(conn)
        sched_counts = self._get_schedule_counts(conn)
        enriched = self._enrich_items(items_map, tags_map, item_tags_map, sched_counts)
        return enriched[item_id]

    def toggle_pin(self, item_id: str, is_pinned: bool | None = None, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainError("事项不存在", code="NOT_FOUND", status=404)
            target_pin = (1 if is_pinned else 0) if is_pinned is not None else (0 if row["is_pinned"] else 1)
            new_order = self._max_pool_order(conn, target_pin) + 1024.0
            conn.execute(
                """
                UPDATE items
                SET is_pinned = ?, pool_sort_order = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (target_pin, new_order, ts, item_id),
            )
            self._refresh_activity_with_ancestors(conn, item_id, ts)

        return self.get_item_detail(item_id)

    def move_to_top(self, item_id: str, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainError("事项不存在", code="NOT_FOUND", status=404)
            new_order = self._max_pool_order(conn, int(row["is_pinned"])) + 1024.0
            conn.execute(
                """
                UPDATE items
                SET pool_sort_order = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (new_order, ts, item_id),
            )
            self._refresh_activity_with_ancestors(conn, item_id, ts)

        return self.get_item_detail(item_id)

    def reorder_pool(
        self, ordered_ids: list[str], is_pinned: bool, moved_item_id: str | None = None, now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        if not isinstance(ordered_ids, list) or not ordered_ids:
            raise DomainError("排序列表不能为空", code="INVALID_ORDER")

        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)
        pin_int = 1 if is_pinned else 0

        with self.db.write_transaction(tz_name=tz_name) as conn:
            total = len(ordered_ids)
            for idx, iid in enumerate(ordered_ids):
                # Higher pool_sort_order appears closer to top
                order_val = float((total - idx) * 1024.0)
                conn.execute(
                    """
                    UPDATE items
                    SET is_pinned = ?, pool_sort_order = ?, updated_at = ?
                    WHERE id = ? AND status = 'todo'
                    """,
                    (pin_int, order_val, ts, iid),
                )
            if moved_item_id:
                self._refresh_activity_with_ancestors(conn, moved_item_id, ts)

        return {"ok": True, "ordered_ids": ordered_ids}

    def reorder_tree_siblings(self, parent_id: str | None, ordered_ids: list[str], now_dt: dt.datetime | None = None) -> dict[str, Any]:
        if not isinstance(ordered_ids, list) or not ordered_ids:
            raise DomainError("同级排序列表不能为空", code="INVALID_ORDER")
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            for idx, iid in enumerate(ordered_ids):
                conn.execute(
                    "UPDATE items SET tree_sort_order = ?, updated_at = ? WHERE id = ?",
                    (float((idx + 1) * 1024.0), ts, iid),
                )
        return {"ok": True}

    def set_item_status(
        self,
        item_id: str,
        target_status: str,
        completed_date: str | None = None,
        cascade: bool = False,
        only_ids: list[str] | None = None,
        now_dt: dt.datetime | None = None,
    ) -> dict[str, Any]:
        if target_status not in VALID_ITEM_STATUSES:
            raise DomainError(f"不支持的状态: {target_status}", code="INVALID_STATUS")

        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        today_str = today_date(tz_name, now_dt=now_dt).isoformat()
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainError("事项不存在", code="NOT_FOUND", status=404)
            prev = dict(row)
            affected_ids = [item_id]

            rows = conn.execute("SELECT id, parent_id, status, deleted_at FROM items").fetchall()
            parent_map = {r["id"]: r["parent_id"] for r in rows}
            status_map = {r["id"]: r["status"] for r in rows}
            deleted_at_map = {r["id"]: r["deleted_at"] for r in rows}
            children_map: dict[str, list[str]] = {}
            for r in rows:
                if r["parent_id"] is not None:
                    children_map.setdefault(r["parent_id"], []).append(r["id"])

            if target_status == "done":
                c_date = completed_date or today_str
                parse_ymd(c_date, "完成日期")
                # Recursively mark all non-deleted, non-done descendants as done as well
                desc = get_descendants(item_id, children_map)
                to_complete = [item_id] + [
                    d for d in desc if status_map.get(d) in ("todo", "shelved")
                ]
                affected_ids = list(dict.fromkeys(to_complete))
                for cid in affected_ids:
                    conn.execute(
                        """
                        UPDATE items
                        SET status = 'done', completed_date = ?, shelve_reason = NULL,
                            deleted_at = NULL, is_pinned = 0, version = version + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (c_date, ts, cid),
                    )
                    # Sync today's/completed_date's active schedule to done if exists
                    conn.execute(
                        """
                        UPDATE schedules
                        SET is_done = 1, updated_at = ?
                        WHERE item_id = ? AND plan_date = ? AND deleted_at IS NULL
                        """,
                        (ts, cid, c_date),
                    )
                self._refresh_activity_with_ancestors(conn, item_id, ts)

            elif target_status == "shelved":
                # Recursively shelve all active (todo) descendants as well
                desc = get_descendants(item_id, children_map)
                to_shelve = [item_id] + [
                    d for d in desc if status_map.get(d) == "todo"
                ]
                affected_ids = list(dict.fromkeys(to_shelve))
                for sid in affected_ids:
                    conn.execute(
                        """
                        UPDATE items
                        SET status = 'shelved', shelve_reason = 'manual', is_pinned = 0,
                            version = version + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (ts, sid),
                    )

            elif target_status == "deleted":
                # Soft delete ONLY (never physical delete)
                active_desc = [
                    d for d in get_descendants(item_id, children_map) if status_map.get(d) != "deleted"
                ]
                if active_desc and not cascade:
                    raise DomainError(
                        f"该事项下还有 {len(active_desc)} 个未删除子事项，请确认是否连同子项一并移入回收区",
                        code="HAS_ACTIVE_CHILDREN",
                        status=409,
                        extra={"active_children_count": len(active_desc)},
                    )
                to_delete = [item_id] + (active_desc if cascade else [])
                affected_ids = to_delete
                for did in to_delete:
                    conn.execute(
                        """
                        UPDATE items
                        SET status = 'deleted', deleted_at = ?, is_pinned = 0,
                            version = version + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (ts, ts, did),
                    )

            elif target_status == "todo":
                # Restore or un-complete -> back to top of unpinned pool & reset active timer
                new_order = self._max_pool_order(conn, 0) + 1024.0
                if only_ids:
                    to_restore = [iid for iid in only_ids if iid in status_map]
                else:
                    to_restore = [item_id]
                    # Ensure deleted ancestors are also restored to preserve tree integrity
                    for anc in compute_ancestor_chain(item_id, parent_map):
                        if status_map.get(anc) == "deleted":
                            to_restore.append(anc)
                    if cascade:
                        desc = get_descendants(item_id, children_map)
                        if prev["status"] == "deleted":
                            for d in desc:
                                if status_map.get(d) == "deleted" and deleted_at_map.get(d) == prev["deleted_at"]:
                                    to_restore.append(d)
                        elif prev["status"] in ("done", "shelved"):
                            for d in desc:
                                if status_map.get(d) == prev["status"]:
                                    to_restore.append(d)

                affected_ids = list(dict.fromkeys(to_restore))
                for idx, rid in enumerate(affected_ids):
                    conn.execute(
                        """
                        UPDATE items
                        SET status = 'todo', completed_date = NULL, shelve_reason = NULL,
                            deleted_at = NULL, is_pinned = 0, pool_sort_order = ?,
                            last_active_at = ?, version = version + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (new_order + idx * 10.0, ts, ts, rid),
                    )
                self._refresh_activity_with_ancestors(conn, item_id, ts)

        return {
            "item": self.get_item_detail(item_id),
            "previous_status": prev["status"],
            "affected_ids": affected_ids,
        }

    # ------------------------------------------------------------------
    # Schedule Operations
    # ------------------------------------------------------------------
    def add_schedule(
        self, item_id: str, plan_date: str, now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        """Drag from Todo pool to calendar date: adds a new schedule without modifying other days."""
        parse_ymd(plan_date, "排期日期")
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            item_row = conn.execute("SELECT id, status FROM items WHERE id = ?", (item_id,)).fetchone()
            if item_row is None:
                raise DomainError("事项不存在", code="NOT_FOUND", status=404)
            if item_row["status"] == "deleted":
                raise DomainError("回收区中的事项不能排期，请先恢复", code="ITEM_DELETED")

            dup = conn.execute(
                "SELECT id FROM schedules WHERE item_id = ? AND plan_date = ? AND deleted_at IS NULL",
                (item_id, plan_date),
            ).fetchone()
            if dup is not None:
                raise DomainError(
                    "该日期已存在此事项的排期",
                    code="DUPLICATE_SCHEDULE",
                    status=409,
                    extra={"existing_schedule_id": dup["id"]},
                )

            sched_id = generate_uuidv7()
            sched_order = self._max_day_schedule_order(conn, plan_date) + 1024.0
            conn.execute(
                """
                INSERT INTO schedules (id, item_id, plan_date, is_done, sort_order, deleted_at, created_at, updated_at)
                VALUES (?, ?, ?, 0, ?, NULL, ?, ?)
                """,
                (sched_id, item_id, plan_date, sched_order, ts, ts),
            )
            self._refresh_activity_with_ancestors(conn, item_id, ts)

        return self._get_enriched_schedule(sched_id)

    def move_schedule(
        self, schedule_id: str, target_date: str, now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        """Drag from calendar day A to day B: moves schedule so day A disappears; preserves is_done."""
        parse_ymd(target_date, "目标排期日期")
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute(
                "SELECT * FROM schedules WHERE id = ? AND deleted_at IS NULL",
                (schedule_id,),
            ).fetchone()
            if row is None:
                raise DomainError("排期记录不存在或已取消", code="NOT_FOUND", status=404)
            if row["plan_date"] == target_date:
                return self._get_enriched_schedule_in_conn(conn, schedule_id)

            dup = conn.execute(
                "SELECT id FROM schedules WHERE item_id = ? AND plan_date = ? AND deleted_at IS NULL",
                (row["item_id"], target_date),
            ).fetchone()
            if dup is not None:
                raise DomainError(
                    "目标日期已有该事项的排期，已保留原排期",
                    code="DUPLICATE_SCHEDULE",
                    status=409,
                    extra={"existing_schedule_id": dup["id"]},
                )

            next_order = self._max_day_schedule_order(conn, target_date) + 1024.0
            conn.execute(
                "UPDATE schedules SET plan_date = ?, sort_order = ?, updated_at = ? WHERE id = ?",
                (target_date, next_order, ts, schedule_id),
            )
            self._refresh_activity_with_ancestors(conn, row["item_id"], ts)

        return self._get_enriched_schedule(schedule_id)

    def reorder_day_schedules(
        self, plan_date: str, ordered_ids: list[str], now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        """Persist custom vertical ordering of schedules within a calendar day."""
        parse_ymd(plan_date, "排期日期")
        if not isinstance(ordered_ids, list) or not ordered_ids:
            raise DomainError("当日排期排序列表不能为空", code="INVALID_ORDER")

        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            for idx, sid in enumerate(ordered_ids):
                conn.execute(
                    """
                    UPDATE schedules
                    SET sort_order = ?, updated_at = ?
                    WHERE id = ? AND plan_date = ? AND deleted_at IS NULL
                    """,
                    (float((idx + 1) * 1024.0), ts, sid, plan_date),
                )
        return {"ok": True, "plan_date": plan_date, "ordered_ids": ordered_ids}

    def toggle_schedule_done(
        self, schedule_id: str, is_done: bool | None = None, now_dt: dt.datetime | None = None
    ) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute(
                "SELECT * FROM schedules WHERE id = ? AND deleted_at IS NULL",
                (schedule_id,),
            ).fetchone()
            if row is None:
                raise DomainError("排期记录不存在或已取消", code="NOT_FOUND", status=404)
            target = (1 if is_done else 0) if is_done is not None else (0 if row["is_done"] else 1)
            if target == 1:
                bottom_order = self._max_day_schedule_order(conn, row["plan_date"]) + 1024.0
                conn.execute(
                    "UPDATE schedules SET is_done = 1, sort_order = ?, updated_at = ? WHERE id = ?",
                    (bottom_order, ts, schedule_id),
                )
            else:
                conn.execute(
                    "UPDATE schedules SET is_done = 0, updated_at = ? WHERE id = ?",
                    (ts, schedule_id),
                )
            self._refresh_activity_with_ancestors(conn, row["item_id"], ts)

        return self._get_enriched_schedule(schedule_id)

    def cancel_schedule(self, schedule_id: str, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute(
                "SELECT * FROM schedules WHERE id = ? AND deleted_at IS NULL",
                (schedule_id,),
            ).fetchone()
            if row is None:
                raise DomainError("排期记录不存在或已取消", code="NOT_FOUND", status=404)
            conn.execute(
                "UPDATE schedules SET deleted_at = ?, updated_at = ? WHERE id = ?",
                (ts, ts, schedule_id),
            )
            return {
                "ok": True,
                "cancelled_schedule_id": schedule_id,
                "item_id": row["item_id"],
                "plan_date": row["plan_date"],
            }

    def restore_schedule(self, schedule_id: str, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
            if row is None:
                raise DomainError("排期记录不存在", code="NOT_FOUND", status=404)
            if row["deleted_at"] is None:
                return self._get_enriched_schedule_in_conn(conn, schedule_id)
            dup = conn.execute(
                "SELECT id FROM schedules WHERE item_id = ? AND plan_date = ? AND deleted_at IS NULL",
                (row["item_id"], row["plan_date"]),
            ).fetchone()
            if dup is not None:
                raise DomainError("该日期已重新存在此事项的排期，无法撤销恢复", code="DUPLICATE_SCHEDULE", status=409)
            conn.execute(
                "UPDATE schedules SET deleted_at = NULL, updated_at = ? WHERE id = ?",
                (ts, schedule_id),
            )
            self._refresh_activity_with_ancestors(conn, row["item_id"], ts)

        return self._get_enriched_schedule(schedule_id)

    def _get_enriched_schedule(self, schedule_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            return self._get_enriched_schedule_in_conn(conn, schedule_id)

    def _get_enriched_schedule_in_conn(self, conn: sqlite3.Connection, schedule_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        if row is None:
            raise DomainError("排期记录不存在", code="NOT_FOUND", status=404)
        items_map = self._load_all_items_map(conn)
        tags_map, item_tags_map = self._load_active_tags_map(conn)
        sched_counts = self._get_schedule_counts(conn)
        enriched = self._enrich_items(items_map, tags_map, item_tags_map, sched_counts)
        s = dict(row)
        s["is_done"] = bool(s["is_done"])
        it = enriched.get(s["item_id"])
        if it:
            s["item_title"] = it["title"]
            s["item_status"] = it["status"]
            s["item_deleted"] = it["status"] == "deleted"
            s["effective_color"] = it["effective_color"]
            s["parent_path"] = it["parent_path"]
            s["root_id"] = it["root_id"]
            s["effective_tag_ids"] = it["effective_tag_ids"]
            s["has_notes"] = it["has_notes"]
            s["links_count"] = it["links_count"]
        return s

    # ------------------------------------------------------------------
    # Tag Operations
    # ------------------------------------------------------------------
    def list_tags(self) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.name, t.created_at, t.updated_at,
                       COUNT(it.item_id) AS item_count
                FROM tags t
                LEFT JOIN item_tags it ON it.tag_id = t.id
                WHERE t.deleted_at IS NULL
                GROUP BY t.id
                ORDER BY LOWER(t.name) ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def create_tag(self, name: str, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        cleaned = str(name or "").strip()
        if not cleaned:
            raise DomainError("标签名称不能为空", code="EMPTY_TAG")
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)
        tag_id = generate_uuidv7()

        with self.db.write_transaction(tz_name=tz_name) as conn:
            dup = conn.execute(
                "SELECT id FROM tags WHERE LOWER(name) = LOWER(?) AND deleted_at IS NULL",
                (cleaned,),
            ).fetchone()
            if dup is not None:
                raise DomainError(f"标签「{cleaned}」已存在", code="DUPLICATE_TAG", status=409)
            conn.execute(
                "INSERT INTO tags (id, name, deleted_at, created_at, updated_at) VALUES (?, ?, NULL, ?, ?)",
                (tag_id, cleaned, ts, ts),
            )
            return {"id": tag_id, "name": cleaned, "item_count": 0, "created_at": ts, "updated_at": ts}

    def rename_tag(self, tag_id: str, name: str, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        cleaned = str(name or "").strip()
        if not cleaned:
            raise DomainError("标签名称不能为空", code="EMPTY_TAG")
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT id FROM tags WHERE id = ? AND deleted_at IS NULL", (tag_id,)).fetchone()
            if row is None:
                raise DomainError("标签不存在", code="NOT_FOUND", status=404)
            dup = conn.execute(
                "SELECT id FROM tags WHERE LOWER(name) = LOWER(?) AND id != ? AND deleted_at IS NULL",
                (cleaned, tag_id),
            ).fetchone()
            if dup is not None:
                raise DomainError(f"标签「{cleaned}」已存在", code="DUPLICATE_TAG", status=409)
            conn.execute("UPDATE tags SET name = ?, updated_at = ? WHERE id = ?", (cleaned, ts, tag_id))
            return {"id": tag_id, "name": cleaned, "updated_at": ts}

    def delete_tag(self, tag_id: str, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]
        ts = now_iso(tz_name, now_dt=now_dt)

        with self.db.write_transaction(tz_name=tz_name) as conn:
            row = conn.execute("SELECT id FROM tags WHERE id = ? AND deleted_at IS NULL", (tag_id,)).fetchone()
            if row is None:
                raise DomainError("标签不存在", code="NOT_FOUND", status=404)
            conn.execute("DELETE FROM item_tags WHERE tag_id = ?", (tag_id,))
            conn.execute("UPDATE tags SET deleted_at = ?, updated_at = ? WHERE id = ?", (ts, ts, tag_id))
            return {"ok": True, "deleted_tag_id": tag_id}

    # ------------------------------------------------------------------
    # Versioned Full JSON Export & Step-by-step Import
    # ------------------------------------------------------------------
    def export_backup(self, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            settings = self._get_settings_row(conn)
            tz_name = settings["timezone"]
            items = []
            for r in conn.execute("SELECT * FROM items ORDER BY created_at ASC, id ASC").fetchall():
                d = dict(r)
                d["links"] = json.loads(d.pop("links_json") or "[]")
                d["is_pinned"] = bool(d["is_pinned"])
                items.append(d)

            schedules = [
                {**dict(r), "is_done": bool(r["is_done"])}
                for r in conn.execute("SELECT * FROM schedules ORDER BY created_at ASC, id ASC").fetchall()
            ]
            tags = [
                dict(r)
                for r in conn.execute("SELECT * FROM tags ORDER BY created_at ASC, id ASC").fetchall()
            ]
            item_tags = [
                dict(r)
                for r in conn.execute("SELECT * FROM item_tags ORDER BY item_id ASC, tag_id ASC").fetchall()
            ]
            weekly_goals = [
                dict(r)
                for r in conn.execute(
                    "SELECT week_start_date, content, updated_at FROM weekly_goals ORDER BY week_start_date ASC"
                ).fetchall()
            ]

            return {
                "schema_version": BACKUP_SCHEMA_VERSION,
                "app": "work-calendar",
                "exported_at": now_iso(tz_name, now_dt=now_dt),
                "data": {
                    "settings": settings,
                    "items": items,
                    "schedules": schedules,
                    "tags": tags,
                    "item_tags": item_tags,
                    "weekly_goals": weekly_goals,
                },
            }

    def _validate_backup_payload(self, backup: Any) -> dict[str, Any]:
        if not isinstance(backup, dict):
            raise DomainError("备份文件顶层必须是 JSON 对象", code="INVALID_BACKUP")
        schema_version = backup.get("schema_version")
        if not isinstance(schema_version, int) or schema_version < 1 or schema_version > BACKUP_SCHEMA_VERSION:
            raise DomainError(
                f"不支持的备份格式版本: {schema_version}（当前支持最高版本 v{BACKUP_SCHEMA_VERSION}）",
                code="UNSUPPORTED_SCHEMA_VERSION",
            )
        data = backup.get("data")
        if not isinstance(data, dict):
            raise DomainError("备份缺少 data 字段", code="INVALID_BACKUP")

        errors: list[str] = []
        settings = data.get("settings")
        if settings is not None:
            if not isinstance(settings, dict):
                errors.append("settings 字段格式不正确")
            else:
                try:
                    get_zoneinfo(str(settings.get("timezone", "Asia/Shanghai")))
                except DomainError as e:
                    errors.append(e.message)
                ws = settings.get("week_start_day", 1)
                if ws not in VALID_WEEK_START_DAYS:
                    errors.append(f"非法周起始日: {ws}")
                asw = settings.get("auto_shelve_workdays", 7)
                if not isinstance(asw, int) or asw < 1 or asw > 365:
                    errors.append(f"非法自动搁置工作日数: {asw}")

        raw_items = data.get("items")
        raw_schedules = data.get("schedules")
        raw_tags = data.get("tags", [])
        raw_item_tags = data.get("item_tags", [])
        raw_weekly_goals = data.get("weekly_goals", [])
        if not isinstance(raw_items, list) or not isinstance(raw_schedules, list):
            raise DomainError("备份中 items 和 schedules 必须为数组", code="INVALID_BACKUP")
        if not isinstance(raw_tags, list) or not isinstance(raw_item_tags, list):
            raise DomainError("备份中 tags 和 item_tags 必须为数组", code="INVALID_BACKUP")
        if not isinstance(raw_weekly_goals, list):
            raise DomainError("备份中 weekly_goals 必须为数组", code="INVALID_BACKUP")

        item_ids: set[str] = set()
        normalized_items: list[dict[str, Any]] = []
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict) or not it.get("id") or not str(it.get("title", "")).strip():
                errors.append(f"items[{idx}] 缺少 id 或 title")
                continue
            iid = str(it["id"])
            if iid in item_ids:
                errors.append(f"存在重复事项 ID: {iid}")
                continue
            item_ids.add(iid)
            status = it.get("status", "todo")
            if status not in VALID_ITEM_STATUSES:
                errors.append(f"事项 {iid} 状态非法: {status}")
            shelve_reason = it.get("shelve_reason")
            if shelve_reason not in VALID_SHELVE_REASONS:
                errors.append(f"事项 {iid} 搁置原因非法: {shelve_reason}")
            if it.get("completed_date"):
                try:
                    parse_ymd(str(it["completed_date"]), f"事项 {iid} 完成日期")
                except DomainError as e:
                    errors.append(e.message)
            try:
                links = validate_links(it.get("links", []))
            except DomainError as e:
                errors.append(f"事项 {iid}: {e.message}")
                links = []
            try:
                color = validate_color(it.get("color"))
            except DomainError as e:
                errors.append(f"事项 {iid}: {e.message}")
                color = None

            normalized_items.append(
                {
                    "id": iid,
                    "title": str(it["title"]).strip(),
                    "notes_md": str(it.get("notes_md", "") or ""),
                    "links": links,
                    "parent_id": it.get("parent_id") or None,
                    "color": color,
                    "status": status,
                    "is_pinned": bool(it.get("is_pinned", False)),
                    "pool_sort_order": float(it.get("pool_sort_order", 0.0)),
                    "tree_sort_order": float(it.get("tree_sort_order", 0.0)),
                    "last_active_at": str(it.get("last_active_at") or it.get("updated_at") or now_iso()),
                    "completed_date": it.get("completed_date") or None,
                    "shelve_reason": shelve_reason,
                    "deleted_at": it.get("deleted_at") or None,
                    "version": int(it.get("version", 1)),
                    "created_at": str(it.get("created_at") or now_iso()),
                    "updated_at": str(it.get("updated_at") or now_iso()),
                }
            )

        # Tree validation (parent existence, acyclicity, max depth <= 3)
        if not errors:
            try:
                validate_full_tree(normalized_items)
            except DomainError as e:
                errors.append(e.message)

        # Validate tags
        tag_ids: set[str] = set()
        normalized_tags: list[dict[str, Any]] = []
        for idx, t in enumerate(raw_tags):
            if not isinstance(t, dict) or not t.get("id") or not str(t.get("name", "")).strip():
                errors.append(f"tags[{idx}] 缺少 id 或 name")
                continue
            tid = str(t["id"])
            if tid in tag_ids:
                errors.append(f"存在重复标签 ID: {tid}")
                continue
            tag_ids.add(tid)
            normalized_tags.append(
                {
                    "id": tid,
                    "name": str(t["name"]).strip(),
                    "deleted_at": t.get("deleted_at") or None,
                    "created_at": str(t.get("created_at") or now_iso()),
                    "updated_at": str(t.get("updated_at") or now_iso()),
                }
            )

        # Validate item_tags
        normalized_item_tags: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for idx, itg in enumerate(raw_item_tags):
            if not isinstance(itg, dict) or not itg.get("item_id") or not itg.get("tag_id"):
                errors.append(f"item_tags[{idx}] 缺少 item_id 或 tag_id")
                continue
            pair = (str(itg["item_id"]), str(itg["tag_id"]))
            if pair[0] not in item_ids:
                errors.append(f"item_tags[{idx}] 引用了不存在的事项 {pair[0]}")
                continue
            if pair[1] not in tag_ids:
                errors.append(f"item_tags[{idx}] 引用了不存在的标签 {pair[1]}")
                continue
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            normalized_item_tags.append(
                {
                    "item_id": pair[0],
                    "tag_id": pair[1],
                    "created_at": str(itg.get("created_at") or now_iso()),
                }
            )

        # Validate schedules & uniqueness per active (item_id, plan_date)
        sched_ids: set[str] = set()
        active_sched_pairs: set[tuple[str, str]] = set()
        normalized_schedules: list[dict[str, Any]] = []
        for idx, s in enumerate(raw_schedules):
            if not isinstance(s, dict) or not s.get("id") or not s.get("item_id") or not s.get("plan_date"):
                errors.append(f"schedules[{idx}] 缺少 id / item_id / plan_date")
                continue
            sid = str(s["id"])
            iid = str(s["item_id"])
            pdate = str(s["plan_date"])
            if sid in sched_ids:
                errors.append(f"存在重复排期 ID: {sid}")
                continue
            sched_ids.add(sid)
            if iid not in item_ids:
                errors.append(f"排期 {sid} 引用了不存在的事项 {iid}")
                continue
            try:
                parse_ymd(pdate, f"排期 {sid} 日期")
            except DomainError as e:
                errors.append(e.message)
                continue
            deleted_at = s.get("deleted_at") or None
            if deleted_at is None:
                pair = (iid, pdate)
                if pair in active_sched_pairs:
                    errors.append(f"事项 {iid} 在 {pdate} 存在重复有效排期")
                    continue
                active_sched_pairs.add(pair)

            normalized_schedules.append(
                {
                    "id": sid,
                    "item_id": iid,
                    "plan_date": pdate,
                    "is_done": bool(s.get("is_done", False)),
                    "sort_order": float(s.get("sort_order", 0.0)),
                    "deleted_at": deleted_at,
                    "created_at": str(s.get("created_at") or now_iso()),
                    "updated_at": str(s.get("updated_at") or now_iso()),
                }
            )

        normalized_weekly_goals: list[dict[str, Any]] = []
        seen_weeks: set[str] = set()
        for idx, wg in enumerate(raw_weekly_goals):
            if not isinstance(wg, dict) or not wg.get("week_start_date"):
                errors.append(f"weekly_goals[{idx}] 缺少 week_start_date")
                continue
            wsd = str(wg["week_start_date"])
            if wsd in seen_weeks:
                continue
            try:
                parse_ymd(wsd, f"周目标 {wsd} 日期")
            except DomainError as e:
                errors.append(e.message)
                continue
            seen_weeks.add(wsd)
            normalized_weekly_goals.append(
                {
                    "week_start_date": wsd,
                    "content": str(wg.get("content", "") or ""),
                    "updated_at": str(wg.get("updated_at") or now_iso()),
                }
            )

        return {
            "errors": errors,
            "settings": settings,
            "items": normalized_items,
            "schedules": normalized_schedules,
            "tags": normalized_tags,
            "item_tags": normalized_item_tags,
            "weekly_goals": normalized_weekly_goals,
        }

    def _item_equals(self, local: dict[str, Any], imp: dict[str, Any]) -> bool:
        keys = (
            "title",
            "notes_md",
            "links",
            "parent_id",
            "color",
            "status",
            "is_pinned",
            "completed_date",
            "shelve_reason",
            "deleted_at",
        )
        for k in keys:
            if local.get(k) != imp.get(k):
                return False
        return True

    def _schedule_equals(self, local: dict[str, Any], imp: dict[str, Any]) -> bool:
        return (
            local["item_id"] == imp["item_id"]
            and local["plan_date"] == imp["plan_date"]
            and bool(local["is_done"]) == bool(imp["is_done"])
            and local.get("deleted_at") == imp.get("deleted_at")
        )

    def preview_backup(self, backup: Any) -> dict[str, Any]:
        validated = self._validate_backup_payload(backup)
        if validated["errors"]:
            return {
                "valid": False,
                "errors": validated["errors"],
                "summary": {"added": 0, "unchanged": 0, "conflicts": 0},
                "conflicts": [],
            }

        with self.db.read_conn() as conn:
            local_items = self._load_all_items_map(conn)
            local_scheds = {
                r["id"]: {**dict(r), "is_done": bool(r["is_done"])}
                for r in conn.execute("SELECT * FROM schedules").fetchall()
            }
            local_tags = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT * FROM tags").fetchall()
            }

        added = 0
        unchanged = 0
        conflicts: list[dict[str, Any]] = []

        for imp in validated["items"]:
            loc = local_items.get(imp["id"])
            if loc is None:
                added += 1
            elif self._item_equals(loc, imp):
                unchanged += 1
            else:
                conflicts.append(
                    {
                        "entity": "item",
                        "id": imp["id"],
                        "label": imp["title"],
                        "local_summary": f"{loc['title']} ({loc['status']}, 更新于 {loc['updated_at']})",
                        "import_summary": f"{imp['title']} ({imp['status']}, 更新于 {imp['updated_at']})",
                    }
                )

        for imp in validated["schedules"]:
            loc = local_scheds.get(imp["id"])
            if loc is None:
                added += 1
            elif self._schedule_equals(loc, imp):
                unchanged += 1
            else:
                conflicts.append(
                    {
                        "entity": "schedule",
                        "id": imp["id"],
                        "label": f"排期 {imp['plan_date']}",
                        "local_summary": f"{loc['plan_date']} ({'完成' if loc['is_done'] else '未完成'})",
                        "import_summary": f"{imp['plan_date']} ({'完成' if imp['is_done'] else '未完成'})",
                    }
                )

        for imp in validated["tags"]:
            loc = local_tags.get(imp["id"])
            if loc is None:
                added += 1
            elif loc["name"] == imp["name"] and loc["deleted_at"] == imp["deleted_at"]:
                unchanged += 1
            else:
                conflicts.append(
                    {
                        "entity": "tag",
                        "id": imp["id"],
                        "label": f"标签 {imp['name']}",
                        "local_summary": loc["name"],
                        "import_summary": imp["name"],
                    }
                )

        return {
            "valid": True,
            "errors": [],
            "summary": {
                "added": added,
                "unchanged": unchanged,
                "conflicts": len(conflicts),
                "total_items": len(validated["items"]),
                "total_schedules": len(validated["schedules"]),
                "total_tags": len(validated["tags"]),
            },
            "conflicts": conflicts,
        }

    def import_backup(
        self,
        backup: Any,
        default_strategy: str = "keep_local",
        conflict_overrides: dict[str, str] | None = None,
        import_settings: bool = True,
    ) -> dict[str, Any]:
        if default_strategy not in ("keep_local", "use_import"):
            raise DomainError("冲突策略必须为 keep_local 或 use_import", code="INVALID_STRATEGY")

        validated = self._validate_backup_payload(backup)
        if validated["errors"]:
            raise DomainError(
                "备份数据校验失败，已完整回滚: " + "; ".join(validated["errors"][:5]),
                code="BACKUP_VALIDATION_FAILED",
                extra={"errors": validated["errors"]},
            )

        overrides = conflict_overrides or {}

        with self.db.read_conn() as conn:
            tz_name = self._get_settings_row(conn)["timezone"]

        with self.db.write_transaction(tz_name=tz_name) as conn:
            local_items = self._load_all_items_map(conn)
            local_scheds = {
                r["id"]: {**dict(r), "is_done": bool(r["is_done"])}
                for r in conn.execute("SELECT * FROM schedules").fetchall()
            }
            local_tags = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT * FROM tags").fetchall()
            }

            # Merge items first in memory to verify full resulting tree (depth <= 3, acyclic)
            merged_items: dict[str, dict[str, Any]] = dict(local_items)
            items_to_upsert: list[dict[str, Any]] = []
            for imp in validated["items"]:
                loc = local_items.get(imp["id"])
                if loc is None:
                    merged_items[imp["id"]] = imp
                    items_to_upsert.append(imp)
                elif not self._item_equals(loc, imp):
                    choice = overrides.get(f"item:{imp['id']}", overrides.get(imp["id"], default_strategy))
                    if choice == "use_import":
                        merged_items[imp["id"]] = imp
                        items_to_upsert.append(imp)

            # Secondary validation on merged tree BEFORE writing
            validate_full_tree(merged_items.values())

            # Insert/update items in topological parent-first order (satisfying FK parent_id)
            parent_map_merged = {iid: it["parent_id"] for iid, it in merged_items.items()}
            items_to_upsert.sort(key=lambda it: len(compute_ancestor_chain(it["id"], parent_map_merged)))

            for it in items_to_upsert:
                conn.execute(
                    """
                    INSERT INTO items (
                        id, title, notes_md, links_json, parent_id, color, status,
                        is_pinned, pool_sort_order, tree_sort_order, last_active_at,
                        completed_date, shelve_reason, deleted_at, version, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title = excluded.title,
                        notes_md = excluded.notes_md,
                        links_json = excluded.links_json,
                        parent_id = excluded.parent_id,
                        color = excluded.color,
                        status = excluded.status,
                        is_pinned = excluded.is_pinned,
                        pool_sort_order = excluded.pool_sort_order,
                        tree_sort_order = excluded.tree_sort_order,
                        last_active_at = excluded.last_active_at,
                        completed_date = excluded.completed_date,
                        shelve_reason = excluded.shelve_reason,
                        deleted_at = excluded.deleted_at,
                        version = excluded.version,
                        updated_at = excluded.updated_at
                    """,
                    (
                        it["id"],
                        it["title"],
                        it["notes_md"],
                        json.dumps(it["links"], ensure_ascii=False),
                        it["parent_id"],
                        it["color"],
                        it["status"],
                        1 if it["is_pinned"] else 0,
                        it["pool_sort_order"],
                        it["tree_sort_order"],
                        it["last_active_at"],
                        it["completed_date"],
                        it["shelve_reason"],
                        it["deleted_at"],
                        it["version"],
                        it["created_at"],
                        it["updated_at"],
                    ),
                )

            # Tags
            tags_applied = 0
            for imp in validated["tags"]:
                loc = local_tags.get(imp["id"])
                should_write = False
                if loc is None:
                    # Handle active name collision with another local tag ID
                    name_clash = conn.execute(
                        "SELECT id FROM tags WHERE LOWER(name) = LOWER(?) AND id != ? AND deleted_at IS NULL",
                        (imp["name"], imp["id"]),
                    ).fetchone()
                    if name_clash is not None and imp["deleted_at"] is None:
                        continue
                    should_write = True
                elif loc["name"] != imp["name"] or loc["deleted_at"] != imp["deleted_at"]:
                    choice = overrides.get(f"tag:{imp['id']}", overrides.get(imp["id"], default_strategy))
                    should_write = choice == "use_import"
                if should_write:
                    conn.execute(
                        """
                        INSERT INTO tags (id, name, deleted_at, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            name = excluded.name,
                            deleted_at = excluded.deleted_at,
                            updated_at = excluded.updated_at
                        """,
                        (imp["id"], imp["name"], imp["deleted_at"], imp["created_at"], imp["updated_at"]),
                    )
                    tags_applied += 1

            # Item-Tag associations (idempotent insert-ignore if both item & tag exist)
            for itg in validated["item_tags"]:
                has_tag = conn.execute("SELECT 1 FROM tags WHERE id = ?", (itg["tag_id"],)).fetchone()
                has_item = conn.execute("SELECT 1 FROM items WHERE id = ?", (itg["item_id"],)).fetchone()
                if has_tag and has_item:
                    conn.execute(
                        "INSERT OR IGNORE INTO item_tags (item_id, tag_id, created_at) VALUES (?, ?, ?)",
                        (itg["item_id"], itg["tag_id"], itg["created_at"]),
                    )

            # Schedules (check active uniqueness against local schedules on same item+plan_date)
            scheds_applied = 0
            for imp in validated["schedules"]:
                loc = local_scheds.get(imp["id"])
                should_write = False
                if loc is None:
                    should_write = True
                elif not self._schedule_equals(loc, imp):
                    choice = overrides.get(f"schedule:{imp['id']}", overrides.get(imp["id"], default_strategy))
                    should_write = choice == "use_import"
                if not should_write:
                    continue

                if imp["deleted_at"] is None:
                    clash = conn.execute(
                        "SELECT id FROM schedules WHERE item_id = ? AND plan_date = ? AND id != ? AND deleted_at IS NULL",
                        (imp["item_id"], imp["plan_date"], imp["id"]),
                    ).fetchone()
                    if clash is not None:
                        if default_strategy == "use_import":
                            conn.execute(
                                "UPDATE schedules SET deleted_at = ? WHERE id = ?",
                                (imp["updated_at"], clash["id"]),
                            )
                        else:
                            continue

                conn.execute(
                    """
                    INSERT INTO schedules (id, item_id, plan_date, is_done, sort_order, deleted_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        item_id = excluded.item_id,
                        plan_date = excluded.plan_date,
                        is_done = excluded.is_done,
                        sort_order = excluded.sort_order,
                        deleted_at = excluded.deleted_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        imp["id"],
                        imp["item_id"],
                        imp["plan_date"],
                        1 if imp["is_done"] else 0,
                        imp.get("sort_order", 0.0),
                        imp["deleted_at"],
                        imp["created_at"],
                        imp["updated_at"],
                    ),
                )
                scheds_applied += 1

            # Weekly goals (pure text per week_start_date)
            for wg in validated.get("weekly_goals", []):
                loc_wg = conn.execute(
                    "SELECT content FROM weekly_goals WHERE week_start_date = ?",
                    (wg["week_start_date"],),
                ).fetchone()
                if loc_wg is None or (loc_wg["content"] != wg["content"] and default_strategy == "use_import"):
                    conn.execute(
                        """
                        INSERT INTO weekly_goals (week_start_date, content, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(week_start_date) DO UPDATE SET
                            content = excluded.content,
                            updated_at = excluded.updated_at
                        """,
                        (wg["week_start_date"], wg["content"], wg["updated_at"]),
                    )

            # Settings
            if import_settings and validated["settings"]:
                s = validated["settings"]
                conn.execute(
                    """
                    UPDATE settings
                    SET timezone = ?, week_start_day = ?, auto_shelve_workdays = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        str(s.get("timezone", "Asia/Shanghai")),
                        int(s.get("week_start_day", 1)),
                        int(s.get("auto_shelve_workdays", 7)),
                        str(s.get("updated_at") or now_iso(tz_name)),
                    ),
                )

            return {
                "ok": True,
                "items_applied": len(items_to_upsert),
                "schedules_applied": scheds_applied,
                "tags_applied": tags_applied,
            }
