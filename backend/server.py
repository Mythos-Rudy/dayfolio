from __future__ import annotations

import json
import mimetypes
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .auth import AuthManager
from .config import AppConfig, load_config
from .db import Database
from .domain import DomainError
from .service import CalendarService


MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class CalendarApp:
    def __init__(self, config: AppConfig):
        self.config = config
        self.db = Database(
            db_path=config.db_path,
            snapshots_dir=config.snapshots_dir,
            snapshot_keep_days=config.snapshot_keep_days,
        )
        self.service = CalendarService(self.db)
        self.auth = AuthManager(password=config.password, secret=config.session_secret)


def make_handler_class(app: CalendarApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Dayfolio/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            # Quiet standard stderr noise during tests unless explicitly running
            sys.stderr.write(f"[calendar] {self.address_string()} - {format % args}\n")

        def _send_json(
            self,
            data: Any,
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length == 0:
                return {}
            if length > 20 * 1024 * 1024:
                raise DomainError("请求体过大（上限 20MB）", code="PAYLOAD_TOO_LARGE", status=413)
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise DomainError("请求体不是合法的 JSON", code="INVALID_JSON") from exc
            if not isinstance(parsed, dict):
                raise DomainError("请求 JSON 顶层必须是对象", code="INVALID_JSON")
            return parsed

        def _require_auth(self) -> bool:
            ok = app.auth.is_request_authenticated(
                self.headers.get("Cookie"),
                self.headers.get("Authorization"),
            )
            if not ok:
                self._send_json(
                    {"error": "需要登录后访问", "code": "UNAUTHORIZED"},
                    status=HTTPStatus.UNAUTHORIZED,
                )
            return ok

        def _serve_static(self, rel_path: str) -> None:
            frontend_root = app.config.frontend_dir.resolve()
            clean = rel_path.lstrip("/") or "index.html"
            target = (frontend_root / clean).resolve()
            if not str(target).startswith(str(frontend_root)):
                self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
                return
            if not target.exists() or target.is_dir():
                # SPA fallback for top-level routes
                target = frontend_root / "index.html"
                if not target.exists():
                    self.send_error(HTTPStatus.NOT_FOUND, "Frontend not found")
                    return
            suffix = target.suffix.lower()
            ctype = MIME_OVERRIDES.get(suffix) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _handle_api(self, method: str) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            def q1(name: str, default: str | None = None) -> str | None:
                vals = qs.get(name)
                return vals[0] if vals else default

            def qbool(name: str, default: bool = False) -> bool:
                v = q1(name)
                if v is None:
                    return default
                return v.lower() in ("1", "true", "yes")

            try:
                # Public auth & health endpoints
                if path == "/api/health" and method == "GET":
                    self._send_json({"ok": True, "version": "3.0-P0"})
                    return

                if path == "/api/auth/status" and method == "GET":
                    authed = app.auth.is_request_authenticated(
                        self.headers.get("Cookie"),
                        self.headers.get("Authorization"),
                    )
                    self._send_json({"auth_enabled": app.auth.enabled, "authenticated": authed})
                    return

                if path == "/api/auth/login" and method == "POST":
                    body = self._read_json_body()
                    if not app.auth.verify_password(body.get("password", "")):
                        self._send_json(
                            {"error": "访问密码不正确", "code": "INVALID_PASSWORD"},
                            status=HTTPStatus.UNAUTHORIZED,
                        )
                        return
                    token = app.auth.issue_token()
                    self._send_json(
                        {"ok": True, "authenticated": True},
                        extra_headers={"Set-Cookie": app.auth.make_set_cookie_header(token)},
                    )
                    return

                if path == "/api/auth/logout" and method == "POST":
                    self._send_json(
                        {"ok": True},
                        extra_headers={"Set-Cookie": app.auth.make_clear_cookie_header()},
                    )
                    return

                # Everything else under /api requires auth if enabled
                if not self._require_auth():
                    return

                # Bootstrap
                if path == "/api/bootstrap" and method == "GET":
                    data = app.service.get_bootstrap(
                        start_date=q1("start_date"),
                        end_date=q1("end_date"),
                    )
                    self._send_json(data)
                    return

                # Settings
                if path == "/api/settings":
                    if method == "GET":
                        self._send_json(app.service.get_settings())
                        return
                    if method in ("PUT", "PATCH"):
                        body = self._read_json_body()
                        self._send_json(app.service.update_settings(body))
                        return

                # Snapshots
                if path == "/api/snapshots":
                    if method == "GET":
                        self._send_json({"snapshots": app.db.list_snapshots()})
                        return
                    if method == "POST":
                        tz_name = app.service.get_settings()["timezone"]
                        created = app.db.ensure_daily_snapshot(tz_name=tz_name, force=True)
                        self._send_json(
                            {
                                "ok": True,
                                "created": created.name if created else None,
                                "snapshots": app.db.list_snapshots(),
                            }
                        )
                        return

                # Items collection
                if path == "/api/items":
                    if method == "GET":
                        items = app.service.list_items(
                            status=q1("status"),
                            q=q1("q"),
                            root_id=q1("root_id"),
                            tag_id=q1("tag_id"),
                            include_shelved=qbool("include_shelved", True),
                            include_deleted=qbool("include_deleted", False),
                        )
                        self._send_json({"items": items})
                        return
                    if method == "POST":
                        body = self._read_json_body()
                        item = app.service.create_item(body)
                        self._send_json(item, status=HTTPStatus.CREATED)
                        return

                if path == "/api/items/quick-on-date" and method == "POST":
                    body = self._read_json_body()
                    res = app.service.quick_create_on_date(body)
                    self._send_json(res, status=HTTPStatus.CREATED)
                    return

                if path == "/api/items/reorder-pool" and method == "POST":
                    body = self._read_json_body()
                    res = app.service.reorder_pool(
                        ordered_ids=body.get("ordered_ids", []),
                        is_pinned=bool(body.get("is_pinned", False)),
                        moved_item_id=body.get("moved_item_id"),
                    )
                    self._send_json(res)
                    return

                if path == "/api/items/reorder-tree" and method == "POST":
                    body = self._read_json_body()
                    res = app.service.reorder_tree_siblings(
                        parent_id=body.get("parent_id"),
                        ordered_ids=body.get("ordered_ids", []),
                    )
                    self._send_json(res)
                    return

                # Single item routes
                m_item = re.match(r"^/api/items/([^/]+)$", path)
                if m_item:
                    item_id = m_item.group(1)
                    if method == "GET":
                        self._send_json(app.service.get_item_detail(item_id))
                        return
                    if method in ("PATCH", "PUT"):
                        body = self._read_json_body()
                        self._send_json(app.service.update_item(item_id, body))
                        return

                m_item_act = re.match(r"^/api/items/([^/]+)/(pin|move-to-top|status)$", path)
                if m_item_act and method == "POST":
                    item_id, action = m_item_act.group(1), m_item_act.group(2)
                    body = self._read_json_body()
                    if action == "pin":
                        is_pinned = body.get("is_pinned") if "is_pinned" in body else None
                        self._send_json(app.service.toggle_pin(item_id, is_pinned=is_pinned))
                        return
                    if action == "move-to-top":
                        self._send_json(app.service.move_to_top(item_id))
                        return
                    if action == "status":
                        res = app.service.set_item_status(
                            item_id=item_id,
                            target_status=str(body.get("status", "")),
                            completed_date=body.get("completed_date"),
                            cascade=bool(body.get("cascade", False)),
                            only_ids=body.get("only_ids"),
                        )
                        self._send_json(res)
                        return

                # Schedules
                if path == "/api/schedules":
                    if method == "GET":
                        schedules = app.service.list_schedules(
                            start_date=q1("start_date"),
                            end_date=q1("end_date"),
                        )
                        self._send_json({"schedules": schedules})
                        return
                    if method == "POST":
                        body = self._read_json_body()
                        sched = app.service.add_schedule(
                            item_id=str(body.get("item_id", "")),
                            plan_date=str(body.get("plan_date", "")),
                        )
                        self._send_json(sched, status=HTTPStatus.CREATED)
                        return

                if path == "/api/schedules/reorder-day" and method == "POST":
                    body = self._read_json_body()
                    res = app.service.reorder_day_schedules(
                        plan_date=str(body.get("plan_date", "")),
                        ordered_ids=body.get("ordered_ids", []),
                    )
                    self._send_json(res)
                    return

                m_sched = re.match(r"^/api/schedules/([^/]+)$", path)
                if m_sched and method == "DELETE":
                    res = app.service.cancel_schedule(m_sched.group(1))
                    self._send_json(res)
                    return

                m_sched_act = re.match(r"^/api/schedules/([^/]+)/(move|toggle-done|restore)$", path)
                if m_sched_act:
                    sched_id, action = m_sched_act.group(1), m_sched_act.group(2)
                    if action == "move" and method in ("PATCH", "POST"):
                        body = self._read_json_body()
                        self._send_json(app.service.move_schedule(sched_id, str(body.get("target_date", ""))))
                        return
                    if action == "toggle-done" and method == "POST":
                        body = self._read_json_body()
                        is_done = body.get("is_done") if "is_done" in body else None
                        self._send_json(app.service.toggle_schedule_done(sched_id, is_done=is_done))
                        return
                    if action == "restore" and method == "POST":
                        self._send_json(app.service.restore_schedule(sched_id))
                        return

                # Weekly Goals (independent plain-text weekly notes)
                if path == "/api/weekly-goals" and method == "GET":
                    goals = app.service.list_weekly_goals(
                        start_date=q1("start_date"),
                        end_date=q1("end_date"),
                    )
                    self._send_json({"weekly_goals": goals})
                    return

                m_wg = re.match(r"^/api/weekly-goals/(\d{4}-\d{2}-\d{2})$", path)
                if m_wg and method in ("PUT", "PATCH", "POST"):
                    body = self._read_json_body()
                    res = app.service.upsert_weekly_goal(
                        week_start_date=m_wg.group(1),
                        content=body.get("content", ""),
                    )
                    self._send_json(res)
                    return

                # Tags
                if path == "/api/tags":
                    if method == "GET":
                        self._send_json({"tags": app.service.list_tags()})
                        return
                    if method == "POST":
                        body = self._read_json_body()
                        self._send_json(app.service.create_tag(body.get("name", "")), status=HTTPStatus.CREATED)
                        return

                m_tag = re.match(r"^/api/tags/([^/]+)$", path)
                if m_tag:
                    tag_id = m_tag.group(1)
                    if method in ("PATCH", "PUT"):
                        body = self._read_json_body()
                        self._send_json(app.service.rename_tag(tag_id, body.get("name", "")))
                        return
                    if method == "DELETE":
                        self._send_json(app.service.delete_tag(tag_id))
                        return

                # Backup & Restore
                if path == "/api/backup/export" and method == "GET":
                    backup = app.service.export_backup()
                    extra = {}
                    if qbool("download", False):
                        day = backup["exported_at"][:10]
                        extra["Content-Disposition"] = f'attachment; filename="work-calendar-backup-{day}.json"'
                    self._send_json(backup, extra_headers=extra)
                    return

                if path == "/api/backup/preview" and method == "POST":
                    body = self._read_json_body()
                    backup_obj = body.get("backup", body)
                    self._send_json(app.service.preview_backup(backup_obj))
                    return

                if path == "/api/backup/import" and method == "POST":
                    body = self._read_json_body()
                    backup_obj = body.get("backup", body)
                    res = app.service.import_backup(
                        backup=backup_obj,
                        default_strategy=str(body.get("default_strategy", "keep_local")),
                        conflict_overrides=body.get("conflict_overrides") or {},
                        import_settings=bool(body.get("import_settings", True)),
                    )
                    self._send_json(res)
                    return

                self._send_json({"error": f"未找到接口: {method} {path}", "code": "NOT_FOUND"}, status=HTTPStatus.NOT_FOUND)

            except DomainError as de:
                payload: dict[str, Any] = {"error": de.message, "code": de.code}
                if de.extra:
                    payload.update(de.extra)
                self._send_json(payload, status=de.status)
            except Exception as exc:
                sys.stderr.write(f"[calendar] Unhandled error on {method} {path}: {exc!r}\n")
                self._send_json(
                    {"error": f"服务器内部错误: {exc}", "code": "INTERNAL_ERROR"},
                    status=HTTPStatus.INTERNAL_SERVER_ERROR,
                )

        def do_GET(self) -> None:
            if self.path.startswith("/api/"):
                self._handle_api("GET")
            else:
                parsed = urlparse(self.path)
                self._serve_static(parsed.path)

        def do_POST(self) -> None:
            self._handle_api("POST")

        def do_PUT(self) -> None:
            self._handle_api("PUT")

        def do_PATCH(self) -> None:
            self._handle_api("PATCH")

        def do_DELETE(self) -> None:
            self._handle_api("DELETE")

    return Handler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def create_server(config: AppConfig | None = None) -> tuple[ThreadingHTTPServer, CalendarApp]:
    cfg = config or load_config()
    app = CalendarApp(cfg)
    handler_cls = make_handler_class(app)
    httpd = ReusableThreadingHTTPServer((cfg.host, cfg.port), handler_cls)
    return httpd, app


def main() -> None:
    cfg = load_config()
    httpd, app = create_server(cfg)
    auth_desc = "已开启密码保护" if app.auth.enabled else "未设置密码（可设环境变量 CALENDAR_PASSWORD 开启）"
    print(f"Dayfolio（纸墨工作日历）已启动 -> http://{cfg.host}:{cfg.port}")
    print(f"数据目录: {cfg.data_dir}")
    print(f"访问鉴权: {auth_desc}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
