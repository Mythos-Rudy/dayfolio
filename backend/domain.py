from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import time
from typing import Any, Iterable

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python 3.8 fallback
    from backports.zoneinfo import ZoneInfo  # type: ignore


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

VALID_ITEM_STATUSES = ("todo", "done", "shelved", "deleted")
VALID_SHELVE_REASONS = (None, "manual", "auto_7wd")
VALID_WEEK_START_DAYS = (1, 7)  # 1 = Monday, 7 = Sunday

DEFAULT_ITEM_COLOR = "#111111"

CURATED_COLORS = (
    "#111111",  # 默认黑色
    "#E53935",  # 鲜红
    "#F4511E",  # 活力橙
    "#E6A100",  # 琥珀黄
    "#16A34A",  # 翠绿
    "#0891B2",  # 青蓝
    "#2563EB",  # 宝蓝
    "#7C3AED",  # 亮紫
    "#DB2777",  # 玫红
    "#8D4E2A",  # 焦糖棕
)

MAX_TREE_DEPTH = 3


class DomainError(Exception):
    def __init__(self, message: str, code: str = "VALIDATION_ERROR", status: int = 400, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra or {}


def generate_uuidv7() -> str:
    """Generate a time-ordered UUIDv7 string using only standard library."""
    unix_ts_ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = secrets.randbits(12)
    rand_b = secrets.randbits(62)
    value = (
        (unix_ts_ms << 80)
        | (0x7 << 76)
        | (rand_a << 64)
        | (0x2 << 62)
        | rand_b
    )
    hex_str = f"{value:032x}"
    return f"{hex_str[0:8]}-{hex_str[8:12]}-{hex_str[12:16]}-{hex_str[16:20]}-{hex_str[20:32]}"


def get_zoneinfo(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except Exception as exc:
        raise DomainError(f"无效的时区设置: {tz_name}", code="INVALID_TIMEZONE") from exc


def now_iso(tz_name: str = "Asia/Shanghai", now_dt: dt.datetime | None = None) -> str:
    tz = get_zoneinfo(tz_name)
    current = now_dt.astimezone(tz) if now_dt is not None else dt.datetime.now(tz)
    return current.replace(microsecond=0).isoformat()


def today_date(tz_name: str = "Asia/Shanghai", now_dt: dt.datetime | None = None) -> dt.date:
    tz = get_zoneinfo(tz_name)
    current = now_dt.astimezone(tz) if now_dt is not None else dt.datetime.now(tz)
    return current.date()


def parse_ymd(value: str, field_name: str = "日期") -> dt.date:
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise DomainError(f"{field_name}格式必须为 YYYY-MM-DD", code="INVALID_DATE")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise DomainError(f"{field_name}不是合法日期: {value}", code="INVALID_DATE") from exc


def parse_iso_date_in_tz(iso_str: str, tz_name: str = "Asia/Shanghai") -> dt.date:
    tz = get_zoneinfo(tz_name)
    text = iso_str.strip()
    if DATE_RE.match(text):
        return dt.date.fromisoformat(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.date()
    return parsed.astimezone(tz).date()


def count_workdays_between(start_date: dt.date, end_date: dt.date) -> int:
    """Count weekdays (Mon-Fri) strictly after start_date up to and including end_date."""
    if end_date <= start_date:
        return 0
    total_days = (end_date - start_date).days
    full_weeks, remainder = divmod(total_days, 7)
    workdays = full_weeks * 5
    start_wd = start_date.weekday()  # Mon=0 .. Sun=6
    for offset in range(1, remainder + 1):
        if (start_wd + offset) % 7 < 5:
            workdays += 1
    return workdays


def validate_links(links: Any) -> list[dict[str, str]]:
    if links is None:
        return []
    if not isinstance(links, list):
        raise DomainError("链接列表格式不正确", code="INVALID_LINKS")
    cleaned: list[dict[str, str]] = []
    for entry in links:
        if not isinstance(entry, dict):
            raise DomainError("链接条目格式不正确", code="INVALID_LINKS")
        url = str(entry.get("url", "")).strip()
        title = str(entry.get("title", "")).strip()
        if not url:
            raise DomainError("链接 URL 不能为空", code="INVALID_LINKS")
        lower = url.lower()
        if not (
            lower.startswith("http://")
            or lower.startswith("https://")
            or lower.startswith("feishu://")
            or lower.startswith("vscode://")
            or lower.startswith("obsidian://")
            or lower.startswith("/")
        ):
            raise DomainError(f"不支持的链接协议: {url}", code="INVALID_LINKS")
        cleaned.append({"title": title or url, "url": url})
    return cleaned


def validate_color(color: Any) -> str | None:
    if color is None or color == "":
        return None
    if not isinstance(color, str) or not re.match(r"^#[0-9A-Fa-f]{6}$", color.strip()):
        raise DomainError("色标必须为 6 位十六进制颜色值，如 #C85A32", code="INVALID_COLOR")
    return color.strip().upper()


def compute_ancestor_chain(item_id: str, parent_map: dict[str, str | None]) -> list[str]:
    """Return [parent, grandparent, ...] starting from immediate parent; raises on cycle."""
    chain: list[str] = []
    seen = {item_id}
    cur = parent_map.get(item_id)
    while cur is not None:
        if cur in seen:
            raise DomainError("项目树检测到循环引用", code="TREE_CYCLE")
        seen.add(cur)
        chain.append(cur)
        cur = parent_map.get(cur)
    return chain


def compute_subtree_height(item_id: str, children_map: dict[str, list[str]]) -> int:
    """Height of subtree rooted at item_id (leaf = 1)."""
    visited: set[str] = set()

    def dfs(node_id: str) -> int:
        if node_id in visited:
            raise DomainError("项目树检测到循环引用", code="TREE_CYCLE")
        visited.add(node_id)
        kids = children_map.get(node_id, [])
        if not kids:
            return 1
        return 1 + max(dfs(k) for k in kids)

    return dfs(item_id)


def validate_tree_move(
    item_id: str,
    new_parent_id: str | None,
    parent_map: dict[str, str | None],
    status_map: dict[str, str] | None = None,
) -> None:
    """Validate reparenting item_id under new_parent_id (depth <= 3, acyclic)."""
    if new_parent_id is None:
        return
    if new_parent_id == item_id:
        raise DomainError("不能将事项移动到自身节点下", code="TREE_CYCLE")
    if new_parent_id not in parent_map:
        raise DomainError("目标父节点不存在", code="PARENT_NOT_FOUND")
    if status_map is not None and status_map.get(new_parent_id) == "deleted":
        raise DomainError("不能将事项移动到回收区节点下", code="PARENT_DELETED")

    # Build children map for subtree height & descendant cycle check
    children_map: dict[str, list[str]] = {}
    for nid, pid in parent_map.items():
        if pid is not None:
            children_map.setdefault(pid, []).append(nid)

    # Check if new_parent_id is a descendant of item_id
    stack = list(children_map.get(item_id, []))
    seen = {item_id}
    while stack:
        cur = stack.pop()
        if cur == new_parent_id:
            raise DomainError("不能将父节点移动到其子节点下（会形成循环）", code="TREE_CYCLE")
        if cur not in seen:
            seen.add(cur)
            stack.extend(children_map.get(cur, []))

    # Depth of new_parent_id itself (root = 1)
    ancestors_of_parent = compute_ancestor_chain(new_parent_id, parent_map)
    new_parent_depth = 1 + len(ancestors_of_parent)
    subtree_height = compute_subtree_height(item_id, children_map)
    if new_parent_depth + subtree_height > MAX_TREE_DEPTH:
        raise DomainError(
            f"移动后树深度将超过 {MAX_TREE_DEPTH} 级限制（当前目标父级深度 {new_parent_depth}，子树高度 {subtree_height}）",
            code="TREE_DEPTH_EXCEEDED",
        )


def validate_full_tree(items: Iterable[dict[str, Any]]) -> None:
    """Validate an entire set of items for referential integrity, acyclicity, and max depth <= 3."""
    item_list = list(items)
    parent_map: dict[str, str | None] = {}
    for it in item_list:
        parent_map[it["id"]] = it.get("parent_id")

    for it in item_list:
        pid = it.get("parent_id")
        if pid is not None and pid not in parent_map:
            raise DomainError(f"事项 {it['id']} 的父节点 {pid} 不存在", code="ORPHAN_PARENT")

    for it in item_list:
        ancestors = compute_ancestor_chain(it["id"], parent_map)
        depth = 1 + len(ancestors)
        if depth > MAX_TREE_DEPTH:
            raise DomainError(
                f"事项 {it.get('title') or it['id']} 的层级深度为 {depth}，超出最大 {MAX_TREE_DEPTH} 级限制",
                code="TREE_DEPTH_EXCEEDED",
            )


def get_descendants(root_id: str, children_map: dict[str, list[str]]) -> list[str]:
    result: list[str] = []
    stack = list(children_map.get(root_id, []))
    seen = {root_id}
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        result.append(cur)
        stack.extend(children_map.get(cur, []))
    return result
