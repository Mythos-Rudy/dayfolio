# Dayfolio · 纸墨工作日历

一款面向个人桌面端日常使用的轻量工作梳理与月历排期工具。采用「纸墨工坊 · Warm Atelier Editorial」视觉设计，**零外部第三方依赖**（Python 3 标准库 + SQLite WAL + 原生 ES Modules），单实例部署即可在公司电脑与家里电脑间无缝切换。

---

## 核心特性

- **左项目待办树 + 右长文档月视图**：
  - 项目与任务数据结构完全统一（最多支持 3 级父子层级），左侧 Todo 栏单行紧凑展示、支持展开/收起、行内追加子项目、拖拽排序与拖入其他项目成为子项目。
  - 单击项目名打开非阻塞右侧详情栏，双击项目名直接行内改名；拖到右侧月历为「新增排期」，月历内跨日拖动为「移动排期」，同日上下拖动可自定义排期顺序。
  - 月视图每日任务全量展示不折叠、像长文档一样滚轮与侧边拖动条顺畅浏览；完成一项自动沉至当日最底部，顶部支持一键勾选 **「仅看已完成」**。
- **独立「周目标」首列**：
  - 每周首列配备完全独立于 Todo List 的纯文本周目标栏，一行一个任务、自带勾选框与子任务缩进（`Enter` 换行、`Tab`/`Shift+Tab` 缩进、支持切换纯文本批量编辑），同步联动「仅看已完成」。
- **Karpathy 式自然聚焦**：
  - 顶部追加、置顶聚焦、非置顶且连续 **7 个工作日（跳过周末）** 无进度自动静默移入「已搁置」，排期到期或子节点活跃自动刷新祖先活跃时间。
- **递归状态、颜色与标签继承**：
  - 任一级项目完成/搁置自动递归同步子项目；已完成/已搁置/回收区均完整保留原树结构与直系父节点；向已完成项目追加子项目时自动在待办中复原所有直系父任务。
  - 未设色默认纯黑，手动设色递归同步全部子项目；标签挂载在父节点/根节点并向下继承筛选。
- **事项内轻量 Markdown & 三层防丢保障**：
  - 事项详情内置自由轻量 Markdown 备注（安全转义防 XSS）与纯链接列表，防抖自动保存。
  - 支持 5 秒撤销浮条、纯软删除回收区（永不物理删除）、SQLite WAL 单事务与按日自动热快照、以及带差异预览与冲突合并的版本化全量 JSON 导入导出。
  - 支持单用户密码鉴权（HttpOnly 签名会话）、浏览器切页自动静默刷新与乐观锁防双电脑覆盖。

---

## 快速启动

依赖要求：Python 3.9+（推荐 Python 3.12+）与现代桌面浏览器，无需安装任何第三方包。

```bash
chmod +x start.sh
./start.sh
```

默认监听 `http://127.0.0.1:8765`，SQLite 数据文件保存在 `./data/calendar.sqlite`，每日滚动热备份保存在 `./data/snapshots/`。

### 双电脑访问部署（公司 + 家里）

部署在双端均可访问的个人服务器 / NAS / 内网穿透节点上时，建议指定监听地址并开启个人访问密码：

```bash
CALENDAR_HOST=0.0.0.0 \
CALENDAR_PORT=8765 \
CALENDAR_PASSWORD="your-personal-password" \
CALENDAR_DATA_DIR="./data" \
./start.sh
```

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CALENDAR_HOST` | `127.0.0.1` | 绑定监听地址（远程访问可设为 `0.0.0.0`） |
| `CALENDAR_PORT` | `8765` | HTTP 服务端口 |
| `CALENDAR_PASSWORD` | 空（不鉴权） | 设置后启用单用户密码登录与 HttpOnly HMAC 签名会话 |
| `CALENDAR_SESSION_SECRET` | 自动派生 | 可选，自定义会话签名密钥 |
| `CALENDAR_DATA_DIR` | `./data` | SQLite 数据与每日快照存储目录 |
| `CALENDAR_SNAPSHOT_KEEP_DAYS` | `14` | 按日滚动快照保留天数 |
| `CALENDAR_PYTHON` | 自动检测 | 可选，指定 Python 解释器路径 |

---

## 目录结构

```text
dayfolio/
├── backend/          # Python 标准库后端（SQLite WAL、领域规则、REST API、轻量鉴权）
├── frontend/         # 原生 ES Modules + Warm Atelier CSS 桌面端界面
├── tests/            # 单元测试与 HTTP 端到端测试
├── start.sh          # 一键启动脚本
├── LICENSE           # MIT License
└── README.md
```

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](./LICENSE)
