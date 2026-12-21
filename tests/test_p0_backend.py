from __future__ import annotations

import datetime as dt
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.config import AppConfig
from backend.db import Database
from backend.domain import DomainError, count_workdays_between
from backend.server import create_server
from backend.service import CalendarService

TZ_SH = dt.timezone(dt.timedelta(hours=8))


class TestP0DomainAndService(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.db = Database(self.data_dir / "calendar.sqlite", self.data_dir / "snapshots")
        self.svc = CalendarService(self.db)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_workdays_counter(self) -> None:
        # Mon 2026-12-07 -> Wed 2026-12-16 = 7 workdays (skipping Sat Dec 12, Sun Dec 13)
        self.assertEqual(count_workdays_between(dt.date(2026, 12, 7), dt.date(2026, 12, 15)), 6)
        self.assertEqual(count_workdays_between(dt.date(2026, 12, 7), dt.date(2026, 12, 16)), 7)
        # Weekend adds 0 workdays
        self.assertEqual(count_workdays_between(dt.date(2026, 12, 11), dt.date(2026, 12, 13)), 0)
        self.assertEqual(count_workdays_between(dt.date(2026, 12, 11), dt.date(2026, 12, 14)), 1)

    def test_drag_semantics_add_vs_move_and_duplicate_guard(self) -> None:
        item = self.svc.create_item({"title": "接口性能优化"})
        # Pool -> yesterday & today: adds two schedules pointing to the SAME item
        s_yest = self.svc.add_schedule(item["id"], "2026-12-07")
        s_today = self.svc.add_schedule(item["id"], "2026-12-08")
        self.assertEqual(s_yest["item_id"], item["id"])
        self.assertEqual(s_today["item_id"], item["id"])

        # Duplicate drop on same day raises 409 DUPLICATE_SCHEDULE
        with self.assertRaises(DomainError) as ctx:
            self.svc.add_schedule(item["id"], "2026-12-08")
        self.assertEqual(ctx.exception.code, "DUPLICATE_SCHEDULE")

        # Toggle yesterday done without marking whole item done
        toggled = self.svc.toggle_schedule_done(s_yest["id"], True)
        self.assertTrue(toggled["is_done"])
        self.assertEqual(self.svc.get_item_detail(item["id"])["status"], "todo")

        # Move yesterday schedule to tomorrow -> yesterday disappears, tomorrow has it & preserves is_done
        moved = self.svc.move_schedule(s_yest["id"], "2026-12-09")
        self.assertEqual(moved["plan_date"], "2026-12-09")
        self.assertTrue(moved["is_done"])

        all_scheds = self.svc.list_schedules("2026-12-01", "2026-12-31")
        dates = sorted(s["plan_date"] for s in all_scheds)
        self.assertEqual(dates, ["2026-12-08", "2026-12-09"])

        # Moving today's schedule onto tomorrow (collision) keeps original intact
        with self.assertRaises(DomainError) as ctx2:
            self.svc.move_schedule(s_today["id"], "2026-12-09")
        self.assertEqual(ctx2.exception.code, "DUPLICATE_SCHEDULE")
        self.assertEqual(
            sorted(s["plan_date"] for s in self.svc.list_schedules("2026-12-01", "2026-12-31")),
            ["2026-12-08", "2026-12-09"],
        )

    def test_quick_create_on_date_syncs_pool_and_calendar(self) -> None:
        res = self.svc.quick_create_on_date(
            {
                "title": "排查线上告警",
                "plan_date": "2026-12-08",
                "notes_md": "**根因**：连接池耗尽\n- 调整超时配置",
                "is_done": True,
            }
        )
        item = res["item"]
        sched = res["schedule"]
        self.assertIsNone(item["parent_id"])
        self.assertEqual(item["status"], "todo")
        self.assertTrue(sched["is_done"])
        self.assertEqual(sched["plan_date"], "2026-12-08")

        # Verify appears at top of todo pool and maps 1:1 to calendar
        pool_items = self.svc.list_items(status="todo")
        self.assertEqual(pool_items[0]["id"], item["id"])
        self.svc.update_item(item["id"], {"notes_md": "更新后的结论", "expected_version": item["version"]})
        self.assertEqual(self.svc.get_item_detail(item["id"])["notes_md"], "更新后的结论")

    def test_unified_three_level_tree_and_tag_inheritance(self) -> None:
        tag_core = self.svc.create_tag("核心交付")
        tag_perf = self.svc.create_tag("性能专项")

        l1 = self.svc.create_item(
            {"title": "数据平台", "color": "#3B6285", "tag_ids": [tag_core["id"]]}
        )
        l2 = self.svc.create_item({"title": "报表系统", "parent_id": l1["id"]})
        l3 = self.svc.create_item({"title": "导出优化", "parent_id": l2["id"]})

        # Now l2 is a parent node so it can hold a tag too
        self.svc.update_item(l2["id"], {"tag_ids": [tag_perf["id"]]})

        l3_detail = self.svc.get_item_detail(l3["id"])
        self.assertEqual(l3_detail["depth"], 3)
        self.assertEqual(l3_detail["effective_color"], "#3B6285")
        self.assertEqual(l3_detail["parent_path"], ["数据平台", "报表系统"])
        self.assertIn(tag_core["id"], l3_detail["effective_tag_ids"])
        self.assertIn(tag_perf["id"], l3_detail["effective_tag_ids"])

        # Leaf child cannot directly hold tags
        with self.assertRaises(DomainError) as leaf_ctx:
            self.svc.update_item(l3["id"], {"tag_ids": [tag_core["id"]]})
        self.assertEqual(leaf_ctx.exception.code, "TAG_ONLY_ON_PARENT_OR_ROOT")

        # Filtering by parent tag hits all 3 levels
        hits_core = {it["id"] for it in self.svc.list_items(tag_id=tag_core["id"])}
        self.assertEqual(hits_core, {l1["id"], l2["id"], l3["id"]})

        hits_perf = {it["id"] for it in self.svc.list_items(tag_id=tag_perf["id"])}
        self.assertEqual(hits_perf, {l2["id"], l3["id"]})

        # Creating level 4 fails
        with self.assertRaises(DomainError) as depth_ctx:
            self.svc.create_item({"title": "四级超限", "parent_id": l3["id"]})
        self.assertEqual(depth_ctx.exception.code, "TREE_DEPTH_EXCEEDED")

        # Moving parent under its own child (cycle) fails
        with self.assertRaises(DomainError) as cycle_ctx:
            self.svc.update_item(l1["id"], {"parent_id": l2["id"]})
        self.assertEqual(cycle_ctx.exception.code, "TREE_CYCLE")

    def test_karpathy_ordering_and_7_workday_auto_shelve(self) -> None:
        t0 = dt.datetime(2026, 12, 7, 10, 0, tzinfo=TZ_SH)  # Monday
        a = self.svc.create_item({"title": "旧事项A"}, now_dt=t0)
        b = self.svc.create_item({"title": "置顶事项B", "is_pinned": True}, now_dt=t0)
        c = self.svc.create_item({"title": "未来排期C"}, now_dt=t0)
        d = self.svc.create_item({"title": "到期排期D"}, now_dt=t0)
        parent = self.svc.create_item({"title": "父项目P"}, now_dt=t0)
        child = self.svc.create_item({"title": "活跃子项P1", "parent_id": parent["id"]}, now_dt=t0)

        # Schedule C on Dec 20 (future) and D on Dec 11 (reaches date before Dec 16!)
        self.svc.add_schedule(c["id"], "2026-12-20", now_dt=t0)
        self.svc.add_schedule(d["id"], "2026-12-11", now_dt=t0)

        # Verify ordering: pinned first, then unpinned newest-on-top
        todos = self.svc.list_items(status="todo")
        self.assertEqual(todos[0]["id"], b["id"])
        self.assertEqual(todos[1]["id"], child["id"])

        # Advance 6 workdays -> Tue Dec 15 (still < 7 workdays): nobody shelved
        t_day6 = dt.datetime(2026, 12, 15, 10, 0, tzinfo=TZ_SH)
        res6 = self.svc.run_auto_shelve(now_dt=t_day6)
        self.assertEqual(res6["shelved_ids"], [])

        # Refresh child on Dec 15 -> must also refresh parent P's last_active_at!
        self.svc.update_item(child["id"], {"notes_md": "推进中"}, now_dt=t_day6)

        # Advance to Wed Dec 16 = 7 workdays after Mon Dec 7
        t_day7 = dt.datetime(2026, 12, 16, 10, 0, tzinfo=TZ_SH)
        res7 = self.svc.run_auto_shelve(now_dt=t_day7)
        # Only A should be auto-shelved!
        # B is pinned; C has future schedule Dec 20; D had schedule Dec 11 (only 3 workdays since Dec 11);
        # child & parent were refreshed on Dec 15!
        self.assertEqual(res7["shelved_ids"], [a["id"]])
        a_detail = self.svc.get_item_detail(a["id"])
        self.assertEqual(a_detail["status"], "shelved")
        self.assertEqual(a_detail["shelve_reason"], "auto_7wd")

        # Restore A -> back to top of unpinned and resets timer
        self.svc.set_item_status(a["id"], "todo", now_dt=t_day7)
        todos_after = [x for x in self.svc.list_items(status="todo") if not x["is_pinned"]]
        self.assertEqual(todos_after[0]["id"], a["id"])
        self.assertIsNone(self.svc.get_item_detail(a["id"])["shelve_reason"])

    def test_soft_delete_only_undo_and_cascade(self) -> None:
        parent = self.svc.create_item({"title": "父项目"})
        child = self.svc.create_item({"title": "子事项", "parent_id": parent["id"]})
        sched = self.svc.add_schedule(child["id"], "2026-12-08")

        # Cancel schedule + undo restore
        self.svc.cancel_schedule(sched["id"])
        self.assertEqual(len(self.svc.list_schedules("2026-12-08", "2026-12-08")), 0)
        self.svc.restore_schedule(sched["id"])
        self.assertEqual(len(self.svc.list_schedules("2026-12-08", "2026-12-08")), 1)

        # Deleting parent with active child requires cascade confirmation
        with self.assertRaises(DomainError) as ctx:
            self.svc.set_item_status(parent["id"], "deleted", cascade=False)
        self.assertEqual(ctx.exception.code, "HAS_ACTIVE_CHILDREN")

        # Cascade soft delete preserves schedule with item_deleted=True (zero FK loss)
        self.svc.set_item_status(parent["id"], "deleted", cascade=True)
        scheds = self.svc.list_schedules("2026-12-08", "2026-12-08")
        self.assertEqual(len(scheds), 1)
        self.assertTrue(scheds[0]["item_deleted"])

        # Restore parent with cascade brings both back with hierarchy intact
        self.svc.set_item_status(parent["id"], "todo", cascade=True)
        self.assertEqual(self.svc.get_item_detail(child["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(child["id"])["parent_id"], parent["id"])

    def test_recursive_complete_shelve_and_restore_preserves_tree(self) -> None:
        l1 = self.svc.create_item({"title": "总项目"})
        l2 = self.svc.create_item({"title": "子模块", "parent_id": l1["id"]})
        l3_a = self.svc.create_item({"title": "子任务A", "parent_id": l2["id"]})
        l3_b = self.svc.create_item({"title": "子任务B", "parent_id": l2["id"]})
        s_a = self.svc.add_schedule(l3_a["id"], "2026-12-12")

        # Complete L3_b alone first -> ancestor_ids keeps full direct parent path [l1, l2]
        self.svc.set_item_status(l3_b["id"], "done", completed_date="2026-12-11")
        l3_b_detail = self.svc.get_item_detail(l3_b["id"])
        self.assertEqual(l3_b_detail["status"], "done")
        self.assertEqual(l3_b_detail["ancestor_ids"], [l1["id"], l2["id"]])

        # Shelve L1 -> recursively shelves todo descendants L2 and L3_a, while keeping L3_b done!
        res_shelve = self.svc.set_item_status(l1["id"], "shelved")
        self.assertEqual(set(res_shelve["affected_ids"]), {l1["id"], l2["id"], l3_a["id"]})
        self.assertEqual(self.svc.get_item_detail(l1["id"])["status"], "shelved")
        self.assertEqual(self.svc.get_item_detail(l2["id"])["status"], "shelved")
        self.assertEqual(self.svc.get_item_detail(l3_a["id"])["status"], "shelved")
        self.assertEqual(self.svc.get_item_detail(l3_b["id"])["status"], "done")

        # Restore L1 with cascade=True -> brings L1, L2, L3_a back to todo, keeps L3_b done
        self.svc.set_item_status(l1["id"], "todo", cascade=True)
        self.assertEqual(self.svc.get_item_detail(l1["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(l2["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(l3_a["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(l3_b["id"])["status"], "done")

        # Complete L1 -> recursively completes L2 & L3_a and syncs L3_a's schedule on 2026-12-12
        res_done = self.svc.set_item_status(l1["id"], "done", completed_date="2026-12-12")
        self.assertEqual(set(res_done["affected_ids"]), {l1["id"], l2["id"], l3_a["id"]})
        self.assertEqual(self.svc.get_item_detail(l2["id"])["status"], "done")
        self.assertEqual(self.svc.get_item_detail(l3_a["id"])["status"], "done")
        scheds = self.svc.list_schedules("2026-12-12", "2026-12-12")
        self.assertTrue(next(s for s in scheds if s["id"] == s_a["id"])["is_done"])

        # Exact undo via only_ids restores L1, L2, L3_a back to todo, leaving L3_b done
        self.svc.set_item_status(l1["id"], "todo", only_ids=res_done["affected_ids"])
        self.assertEqual(self.svc.get_item_detail(l1["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(l2["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(l3_a["id"])["status"], "todo")
        self.assertEqual(self.svc.get_item_detail(l3_b["id"])["status"], "done")

    def test_default_black_and_recursive_color_propagation(self) -> None:
        l1 = self.svc.create_item({"title": "无色根项目"})
        l2 = self.svc.create_item({"title": "子项目", "parent_id": l1["id"]})
        l3 = self.svc.create_item({"title": "孙项目", "parent_id": l2["id"]})
        other = self.svc.create_item({"title": "外部独立任务"})

        # Default color is black (#111111) unless manually set
        for it in (l1, l2, l3, other):
            self.assertIsNone(it["color"])
            self.assertEqual(it["effective_color"], "#111111")

        # Manually setting color on L1 recursively applies to L2 & L3
        self.svc.update_item(l1["id"], {"color": "#3B6285"})
        for iid in (l1["id"], l2["id"], l3["id"]):
            d = self.svc.get_item_detail(iid)
            self.assertEqual(d["color"], "#3B6285")
            self.assertEqual(d["effective_color"], "#3B6285")

        # New child created under colored L2 inherits #3B6285 automatically
        l3_new = self.svc.create_item({"title": "新子项", "parent_id": l2["id"]})
        self.assertEqual(l3_new["color"], "#3B6285")
        self.assertEqual(l3_new["effective_color"], "#3B6285")

        # Moving black task under colored L1 inherits #3B6285
        self.svc.update_item(other["id"], {"parent_id": l1["id"]})
        self.assertEqual(self.svc.get_item_detail(other["id"])["color"], "#3B6285")

        # Resetting L1 back to default black (None) recursively resets all descendants
        self.svc.update_item(l1["id"], {"color": None})
        for iid in (l1["id"], l2["id"], l3["id"], l3_new["id"], other["id"]):
            d = self.svc.get_item_detail(iid)
            self.assertIsNone(d["color"])
            self.assertEqual(d["effective_color"], "#111111")

    def test_append_child_to_done_project_restores_direct_ancestors_only(self) -> None:
        l1 = self.svc.create_item({"title": "已完成根项目"})
        l2_a = self.svc.create_item({"title": "子模块A", "parent_id": l1["id"]})
        l2_b = self.svc.create_item({"title": "子模块B", "parent_id": l1["id"]})
        l3_old = self.svc.create_item({"title": "旧子项", "parent_id": l2_a["id"]})

        # Complete L1 -> whole tree becomes done
        self.svc.set_item_status(l1["id"], "done", completed_date="2026-12-10")
        for iid in (l1["id"], l2_a["id"], l2_b["id"], l3_old["id"]):
            self.assertEqual(self.svc.get_item_detail(iid)["status"], "done")

        # Append a new child under completed L2_A -> restores ONLY direct ancestors (L2_A and L1) to todo!
        l3_new = self.svc.create_item({"title": "追加新需求", "parent_id": l2_a["id"]})
        self.assertEqual(l3_new["status"], "todo")
        self.assertEqual(set(l3_new["restored_ancestor_ids"]), {l2_a["id"], l1["id"]})
        self.assertEqual(self.svc.get_item_detail(l1["id"])["status"], "todo")
        self.assertIsNone(self.svc.get_item_detail(l1["id"])["completed_date"])
        self.assertEqual(self.svc.get_item_detail(l2_a["id"])["status"], "todo")
        self.assertIsNone(self.svc.get_item_detail(l2_a["id"])["completed_date"])
        # Sibling completed items stay done!
        self.assertEqual(self.svc.get_item_detail(l2_b["id"])["status"], "done")
        self.assertEqual(self.svc.get_item_detail(l3_old["id"])["status"], "done")

        # Moving an existing todo item under completed L2_B also restores L2_B to todo
        extra = self.svc.create_item({"title": "移入B的任务"})
        moved = self.svc.update_item(extra["id"], {"parent_id": l2_b["id"]})
        self.assertIn(l2_b["id"], moved["restored_ancestor_ids"])
        self.assertEqual(self.svc.get_item_detail(l2_b["id"])["status"], "todo")

    def test_calendar_day_schedule_reorder_and_done_moves_to_bottom(self) -> None:
        i1 = self.svc.create_item({"title": "事项1"})
        i2 = self.svc.create_item({"title": "事项2"})
        i3 = self.svc.create_item({"title": "事项3"})
        s1 = self.svc.add_schedule(i1["id"], "2026-12-14")
        s2 = self.svc.add_schedule(i2["id"], "2026-12-14")
        s3 = self.svc.add_schedule(i3["id"], "2026-12-14")

        # Custom vertical reorder within the same day: [s3, s1, s2]
        self.svc.reorder_day_schedules("2026-12-14", [s3["id"], s1["id"], s2["id"]])
        ordered = self.svc.list_schedules("2026-12-14", "2026-12-14")
        self.assertEqual([s["id"] for s in ordered], [s3["id"], s1["id"], s2["id"]])

        # Completing s3 bumps its sort_order below s1 & s2
        self.svc.toggle_schedule_done(s3["id"], True)
        after_done = self.svc.list_schedules("2026-12-14", "2026-12-14")
        self.assertEqual([s["id"] for s in after_done], [s1["id"], s2["id"], s3["id"]])

    def test_weekly_goals_independent_persistence_and_backup(self) -> None:
        raw_text = "[ ] 完成架构评审\n  [x] 整理接口文档\n  [ ] 同步前端方案\n[x] 发布版本"
        saved = self.svc.upsert_weekly_goal("2026-12-21", raw_text)
        self.assertEqual(saved["week_start_date"], "2026-12-21")
        self.assertEqual(saved["content"], raw_text)

        # Completely decoupled from Todo items and schedules
        self.assertEqual(len(self.svc.list_items(include_deleted=True)), 0)
        self.assertEqual(len(self.svc.list_schedules("2026-12-01", "2026-12-31")), 0)

        # Returned in list_weekly_goals and get_bootstrap
        goals = self.svc.list_weekly_goals("2026-12-01", "2026-12-31")
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0]["content"], raw_text)
        boot = self.svc.get_bootstrap("2026-12-01", "2026-12-31")
        self.assertEqual(len(boot["weekly_goals"]), 1)

        # Export & import into fresh DB preserves weekly_goals
        backup = self.svc.export_backup()
        self.assertEqual(len(backup["data"]["weekly_goals"]), 1)
        tmp2 = tempfile.TemporaryDirectory()
        try:
            db2 = Database(Path(tmp2.name) / "wg2.sqlite", Path(tmp2.name) / "snaps")
            svc2 = CalendarService(db2)
            svc2.import_backup(backup)
            restored = svc2.list_weekly_goals("2026-12-01", "2026-12-31")
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0]["content"], raw_text)
        finally:
            tmp2.cleanup()

    def test_optimistic_lock_version_conflict(self) -> None:
        item = self.svc.create_item({"title": "双电脑编辑事项"})
        v1 = item["version"]
        updated = self.svc.update_item(item["id"], {"notes_md": "家里电脑修改", "expected_version": v1})
        self.assertEqual(updated["version"], v1 + 1)

        # Company PC tries to save with stale v1 -> rejected with 409 VERSION_CONFLICT
        with self.assertRaises(DomainError) as ctx:
            self.svc.update_item(item["id"], {"notes_md": "公司旧页面覆写", "expected_version": v1})
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "VERSION_CONFLICT")
        self.assertEqual(self.svc.get_item_detail(item["id"])["notes_md"], "家里电脑修改")

    def test_backup_export_preview_import_idempotent_and_rollback(self) -> None:
        tag = self.svc.create_tag("季度重点")
        root = self.svc.create_item({"title": "主项目", "color": "#C85A32", "tag_ids": [tag["id"]]})
        sub = self.svc.create_item({"title": "子任务", "parent_id": root["id"], "notes_md": "**关键** `code`"})
        del_item = self.svc.create_item({"title": "回收区事项"})
        self.svc.set_item_status(del_item["id"], "deleted")
        self.svc.add_schedule(sub["id"], "2026-12-08")

        backup = self.svc.export_backup()
        self.assertEqual(backup["schema_version"], 1)

        # Restore into a fresh empty DB
        tmp2 = tempfile.TemporaryDirectory()
        try:
            db2 = Database(Path(tmp2.name) / "c2.sqlite", Path(tmp2.name) / "snaps")
            svc2 = CalendarService(db2)

            prev = svc2.preview_backup(backup)
            self.assertTrue(prev["valid"])
            self.assertEqual(prev["summary"]["conflicts"], 0)
            self.assertGreaterEqual(prev["summary"]["added"], 4)

            res1 = svc2.import_backup(backup)
            self.assertTrue(res1["ok"])
            self.assertEqual(len(svc2.list_items(include_deleted=True)), 3)
            self.assertEqual(len(svc2.list_schedules("2026-12-01", "2026-12-31")), 1)
            self.assertEqual(svc2.get_item_detail(sub["id"])["notes_md"], "**关键** `code`")

            # Repeat import is 100% idempotent
            prev2 = svc2.preview_backup(backup)
            self.assertEqual(prev2["summary"]["added"], 0)
            self.assertEqual(prev2["summary"]["conflicts"], 0)
            svc2.import_backup(backup)
            self.assertEqual(len(svc2.list_items(include_deleted=True)), 3)
            self.assertEqual(len(svc2.list_schedules("2026-12-01", "2026-12-31")), 1)

            # Invalid backup (broken FK + bad date) fails and rolls back cleanly
            bad_backup = json.loads(json.dumps(backup))
            bad_backup["data"]["schedules"].append(
                {"id": "bad-sched", "item_id": "nonexistent", "plan_date": "2026-99-99", "is_done": False}
            )
            bad_preview = svc2.preview_backup(bad_backup)
            self.assertFalse(bad_preview["valid"])
            with self.assertRaises(DomainError):
                svc2.import_backup(bad_backup)
            self.assertEqual(len(svc2.list_schedules("2026-12-01", "2026-12-31")), 1)
        finally:
            tmp2.cleanup()

    def test_daily_snapshot_created_on_write(self) -> None:
        self.svc.create_item({"title": "触发快照"})
        snaps = self.db.list_snapshots()
        self.assertGreaterEqual(len(snaps), 1)

    def test_five_year_dataset_performance(self) -> None:
        # Insert 1,200 items & 2,500 schedules spanning 5 years directly in one batch, then benchmark queries
        now = "2026-12-08T10:00:00+08:00"
        with self.db.write_transaction(create_snapshot=False) as conn:
            for i in range(1200):
                conn.execute(
                    """
                    INSERT INTO items (
                        id, title, notes_md, links_json, parent_id, color, status,
                        is_pinned, pool_sort_order, tree_sort_order, last_active_at,
                        version, created_at, updated_at
                    ) VALUES (?, ?, ?, '[]', NULL, '#3B6285', ?, 0, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        f"perf-item-{i}",
                        f"历史工作事项 {i}",
                        f"详细记录第 {i} 条性能优化与复盘备注",
                        "todo" if i < 80 else "done",
                        float(i * 10),
                        float(i * 10),
                        now,
                        now,
                        now,
                    ),
                )
            base_day = dt.date(2022, 1, 1)
            for j in range(2500):
                d = (base_day + dt.timedelta(days=(j * 3) % 1825)).isoformat()
                iid = f"perf-item-{j % 1200}"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO schedules (id, item_id, plan_date, is_done, deleted_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (f"perf-sched-{j}", iid, d, j % 2, now, now),
                )

        t0 = time.perf_counter()
        scheds = self.svc.list_schedules("2025-06-01", "2025-06-30")
        t_month = time.perf_counter() - t0
        self.assertGreater(len(scheds), 0)
        self.assertLess(t_month, 0.5, f"Month schedule query too slow: {t_month:.3f}s")

        t1 = time.perf_counter()
        hits = self.svc.list_items(q="第 500 条")
        t_search = time.perf_counter() - t1
        self.assertEqual(len(hits), 1)
        self.assertLess(t_search, 0.5, f"Search too slow: {t_search:.3f}s")


class TestHTTPServerAndAuth(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(__file__).resolve().parent.parent
        cfg = AppConfig(
            host="127.0.0.1",
            port=0,
            data_dir=Path(self.tmp.name),
            db_path=Path(self.tmp.name) / "calendar.sqlite",
            snapshots_dir=Path(self.tmp.name) / "snapshots",
            password="secret-pass-2026",
            session_secret="test-secret",
            snapshot_keep_days=14,
            frontend_dir=root / "frontend",
        )
        self.httpd, self.app = create_server(cfg)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None, cookie: str | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        with urlopen(req) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))

    def test_auth_and_end_to_end_api(self) -> None:
        # Unauthenticated API call returns 401
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/bootstrap")
        self.assertEqual(ctx.exception.code, 401)

        # Wrong password rejected
        with self.assertRaises(HTTPError) as ctx2:
            self._req("/api/auth/login", "POST", {"password": "wrong"})
        self.assertEqual(ctx2.exception.code, 401)

        # Correct password returns Set-Cookie
        status, headers, data = self._req("/api/auth/login", "POST", {"password": "secret-pass-2026"})
        self.assertEqual(status, 200)
        self.assertTrue(data["authenticated"])
        cookie = headers["Set-Cookie"].split(";")[0]

        # Authenticated bootstrap & quick-create
        status, _, boot = self._req("/api/bootstrap", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("today", boot)

        status, _, created = self._req(
            "/api/items/quick-on-date",
            "POST",
            {"title": "HTTP 端到端测试事项", "plan_date": "2026-12-08"},
            cookie=cookie,
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["item"]["title"], "HTTP 端到端测试事项")

        # Weekly goal HTTP PUT & GET
        status, _, wg = self._req(
            "/api/weekly-goals/2026-12-21",
            "PUT",
            {"content": "[x] 周一目标\n  [ ] 子任务"},
            cookie=cookie,
        )
        self.assertEqual(status, 200)
        self.assertEqual(wg["week_start_date"], "2026-12-21")
        status, _, wg_list = self._req(
            "/api/weekly-goals?start_date=2026-12-01&end_date=2026-12-31",
            "GET",
            cookie=cookie,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(wg_list["weekly_goals"]), 1)


if __name__ == "__main__":
    unittest.main()
