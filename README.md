# Kanban · 个人任务看板

轻量的本地任务看板，用来管理任务、记录变更与跟踪任务进展，也可以通过 MCP 交给 Codex 等 Agent 操作。

- **任务管理**：创建、编辑、复制、搜索、归档、恢复、删除任务；标题必填，支持项目/工作区、目标、备注、截止日期、自定义状态、优先级及状态主题色。
- **看板视图**：按状态分列展示任务，支持按任务期限筛选已逾期 / 未逾期，另有归档箱。
- **历史记录**：自动记录任务变更和归档操作；支持类型、时间、关键词筛选及确认后清理。Agent 还可追加独立的进展记录。
- **自动更新**：页面定时检测数据变化并自动刷新，Agent 或其它窗口的改动无需手动刷新。
- **数据导出**：备份为 JSON 文件，保存在本地 `backup/` 目录。
- **Agent 集成**：内置 stdio MCP 适配层，支持任务查询、创建、编辑、状态更新、进展记录、归档与恢复，不提供任务删除。

## 技术栈与架构

| 组件 | 技术 | 职责 |
| --- | --- | --- |
| Web 前端 | HTML、CSS、原生 JavaScript | 页面展示、交互与 HTTP API 调用；无需前端框架或构建步骤 |
| 后端 | Python 标准库 `ThreadingHTTPServer` | 本机 HTTP API、任务及日志业务逻辑 |
| 数据层 | 本地 `data.json` | 任务、状态和操作历史的持久化 |
| MCP 适配层 | Python、MCP SDK、stdio | 向 Codex 等 Agent 提供任务工具，并复用后端 HTTP API |
| Windows 启动器 | VBScript | 启动/复用后端，再以本机 pywebview / WebView2 桌面窗口加载本机页面，原生图标和置顶由桌面壳管理 |

```text
浏览器（普通网页 / --app 独立窗口）      Codex 等 Agent
             │                              │
             │ HTTP                         │ stdio
             │                              ▼
             │                         MCP Server
             │                              │ HTTP
             └──────────────┬───────────────┘
                            ▼
                  Python HTTP Server
                            │
                            ▼
                        data.json
```

## 快速开始

面向 Windows 本地使用，要求安装 Python（看板本身只依赖 Python 标准库）。

```powershell
git clone https://github.com/l1105927155-creator/kanban.git
cd kanban
py server.py
```

打开 <http://127.0.0.1:8737/>。如果端口被占用，服务会依次尝试 8738–8746，实际端口记录在 `port.txt`。

Windows 也可以双击项目中的 `launch_board.vbs` 启动并打开应用窗口。启动器会尝试复用已运行的看板服务；关闭浏览器窗口不等于停止后台服务。

启动器会先确认远程服务可用（配置 remote-url.txt 时），或启动/复用本地服务，再打开桌面窗口。无需安装 Chrome 网页应用；桌面依赖及图标说明见文末「本机桌面前端」。

## 工作区目录选择

「项目/工作区」表示任务的目标工作目录，让 Agent 明确接下来在哪里工作：任务填写了该字段时，Agent 应在该目录中工作，其优先级高于当前会话的默认工作区，避免产物散落在默认目录；字段为空且会话工作区中没有任务相关内容时，Agent 应先向用户确认目标位置。

任务的「项目/工作区」输入框支持三种填法，Linux 绝对路径保留前导斜杠，Windows 路径写入时会统一格式（盘符大写、分隔符统一为 `\`、去掉末尾多余分隔符），避免同一目录出现多种写法：

- 直接输入或从历史候选（下拉）中挑选；
- **服务器…**：逐级浏览**看板后端服务所在主机**的目录，不要求后端有图形界面；后端运行在 Windows 或 Linux 均可。根目录默认为运行后端服务的账号的主目录，可用环境变量 `TASK_BOARD_FS_ROOT` 指定；只能选择该根目录内的路径；
- **本机…**：弹出**当前前端所在电脑**的系统目录对话框，取回该电脑上的绝对路径，不是后端主机路径。此功能需要前端电脑有可用图形界面：Windows 桌面启动器会自动启动本机小助手，Linux/macOS 等环境可手动运行：

```powershell
python3 tools/dir_picker.py   # 保持窗口运行；Windows 或双击 tools/dir_picker.vbs 无窗口运行
```

浏览器出于安全限制无法直接获取本地路径，因此由本机小助手（`tools/dir_picker.py`，依赖 tkinter；Linux 需安装 python3-tk）提供系统目录对话框。助手只监听 `127.0.0.1:8799`，仅对同一台前端机器上的浏览器可用；页面首次调用时，Chrome 可能提示「允许访问本地网络」，需选择允许。助手未运行时，「本机…」会提示启动方式，手动输入与服务器浏览不受影响。

前后端可以运行在同一台主机，也可以分处两台主机：同一台主机时两个入口指向同一文件系统，但「服务器…」仍只允许浏览 `TASK_BOARD_FS_ROOT` 根目录内的路径，「本机…」走操作系统原生目录对话框。

创建时状态留空使用配置中的首个状态，优先级留空表示未设置，未知名称返回 HTTP 400。编辑只提交变动字段，同一字段以后保存的值为准。

启动时若无 data.json 会初始化新看板。运行中无法读取文件、JSON 损坏或核心数据结构异常时，数据接口返回 HTTP 503，保留原文件。请先备份异常文件，再检查权限或恢复有效备份。

## 截止日期与期限筛选

新建和编辑任务时可填写可选的「截止日期」，只记录年月日，不填表示未设置。日期选择器的日历只能选择今天及以后；快捷选项「当天」「3日内」「一周内」均包含当天，分别填入今天、今天 +2 天、今天 +6 天。已有逾期任务编辑时可原样保留过去的截止日期，也可改为今天及以后或清空。

截止当天不算逾期，过了当天 24 点才算逾期。看板标签栏下方的「任务期限」筛选提供「全部 / 已逾期 / 未逾期」，默认「全部」，仅对看板任务生效；未设置截止日期或已处于「已完成」状态的任务只在「全部」中显示，已完成任务不再提示逾期。任务卡片和详情会展示截止日期，未完成任务逾期时突出显示，截止当天提示「今天截止」。HTTP API 与 MCP 创建/更新任务均支持该字段，具体参数见 [MCP 接入说明](mcp/README.md)。

点击任务期限右侧箭头展开筛选面板，可多选状态、优先级或指定截止日期范围（含起止日）。同类选项满足任一即可，不同条件与标题搜索同时生效。「未完成」排除「已完成」。折叠保留筛选，导出当前筛选结果时沿用这些条件。

创建或改名时，标题不能与任何任务重名，包括已归档任务。归档后只读，编辑、追加进展或删除前请先恢复。

任务详情底部提供「复制任务」：复制当前任务并在标题后追加 `-copy`，其余内容与原任务一致；重名时自动追加序号。复制完成后关闭当前详情并打开新任务的编辑页。HTTP API 使用 `POST /api/tasks/{id}/duplicate`，保留原任务业务字段（包括已有逾期截止日期），新任务为未归档状态并记录新增日志。

「待处理」「进行中」「已完成」是三个核心状态：始终存在，状态名不可编辑，也不可删除；它们的说明文字与主题色仍可修改。其他状态可自由新增、重命名和删除。

## 连接 Codex（MCP）

MCP 是可选功能，安装依赖不会影响普通看板的使用。Python 3.11+ 环境下执行：

```powershell
py -3.11 -m pip install "mcp>=1.28,<2"
```

在 Codex 的 `config.toml` 中添加（替换实际绝对路径）：

```toml
[mcp_servers.kanban]
command = "C:\\Path\\To\\Python311\\python.exe"
args = ["C:\\Path\\To\\kanban\\mcp\\server.py"]
```

重启 Codex 后，即可让 Agent 查找任务、阅读目标与历史记录、追加进展，并在满足验收条件后更新状态。例如：

> 查找看板中的“登录鉴权”任务，阅读目标、备注和操作日志，跟进实现并记录进展。只有用户明确验收通过后才设为“已完成”。

MCP 默认通过本机 HTTP API 访问看板；如果看板未启动，会尝试自动启动。它不会自主派工或在没有 Agent 会话时持续处理任务。

MCP 可通过 `archive_task` / `restore_task` 归档或恢复任务，但**不开放任务删除接口**；删除任务仅在看板页面人工确认后操作。

完整的工具清单、路径配置和使用边界见 [MCP 接入说明](mcp/README.md)。

## 数据与测试

任务、状态和日志保存在项目目录下的 `data.json`，不会提交到 Git；导出备份位于 `backup/`。建议定期备份重要任务数据。清理日志和删除任务属于不可逆操作，操作前请确认范围。

```powershell
py tools/test_logs.py
py tools/selftest.py
```

`selftest.py` 默认启动独立测试实例，使用临时数据目录，不会修改日常看板数据。手动为其传入服务地址则会直接操作该地址的数据，务必谨慎。

## 项目结构

```text
app/                 Web 前端
server.py            本地 HTTP 服务及数据存储
launch_board.vbs     Windows 启动器
mcp/server.py        MCP stdio 适配层
tools/               测试及辅助脚本（含本机选目录助手 dir_picker.py）
使用说明.md           更详细的界面使用说明
```

## 已知问题

### 启动器报「无效字符 800A0408」

`launch_board.vbs` 必须保持 **ANSI/GBK（无 BOM）** 编码。Windows Script Host 按系统代码页解析无 BOM 的 `.vbs`（简体中文系统为 936），一旦该文件被改为 UTF-8 保存，其中的中文注释与提示信息会被解析成非法字符，双击启动器即弹出编译错误、无法打开看板：

    脚本: ...\launch_board.vbs
    错误: 无效字符
    代码: 800A0408

修复：将该文件转回 GBK 编码（保持原有文本内容与换行），不要以 UTF-8 覆盖保存。

## 适用范围

这是面向个人本机使用的工具，HTTP 服务默认绑定 `127.0.0.1`，支持显式配置局域网地址与客户端白名单，无账户体系，也不是可直接部署公网的多用户服务。多个 Agent 可以通过各自的 MCP 进程共享同一看板，但并发编辑同一任务时仍需自行协调。

更多日常操作及故障排查见 [使用说明](使用说明.md)。

## MCP 调用体积优化

续办任务优先通过 `task_brief(title)` 按完整标题精确定位；已知 ID 直接 `get_task`，两者均读取完整目标、备注及全部有效历史，不截断进展。`list_tasks` 用于系列和多条件查询，默认摘要并分页，`detail=True` 显式读取完整任务字段；看板状态和优先级通过 `get_board_config` 读取。

写入返回精简确认，进展可与同一时点的状态变化原子提交；可选 request_id 支持跨重启去重。进展只简短记录阶段结果、关键结论变化、阻塞和验收，避免琐碎流水账。历史数据不裁剪或改写。

`GET /api/tasks` 和 `GET /api/state` 共用筛选参数。重复传入 status、exclude_status、priority 表示多选，priority= 匹配未设置。keyword 按标题包含匹配，due_from、due_to 包含边界，due_filter 可选 all、overdue、not_overdue。`/api/state` 保留完整 tasks，另返回符合筛选的未归档任务 ID 数组 matchedTaskIds。传 matches_only=1 时仅返回该数组所在的对象。

后端新增 `GET /api/config`、`GET /api/tasks`（筛选/分页）、`GET /api/tasks/{id}?include_logs=1`（完整有效历史），以及 `/api/logs?taskId=…` 定向查询；现有 Web 接口默认返回兼容。进度 POST 可选 status、request_id，先全部验证再一次保存。后端仍使用 JSON 文件存储，定向查询减少传输，不代表避免全文件读取。

真实 stdio 集成测试：`python tools/test_mcp.py --snapshot data.json`，仅操作临时数据副本并确认隔离模式。现有 selftest、test_lan 也明确开启隔离，不随根目录 remote-url.txt 转发到实际后端。运行测试时不要传生产服务地址给 selftest。

远端部署需先更新实际后端，再重启 MCP 连接加载新工具；本地源代码更新不会自动部署到远端。详细接口、去重及测试说明见 [MCP 文档](mcp/README.md)。返回体节省不直接等于模型账单节省。


## 局域网后端（Linux / Windows）

后端仍只依赖 Python 标准库，前端由同一服务提供。默认保持本机模式。
例如在局域网主机上运行（请替换为实际的固定地址、网段与目录）：

```sh
TASK_BOARD_HOST=192.168.1.10 TASK_BOARD_PORT=8737 TASK_BOARD_ALLOWED_CLIENTS=192.168.1.20/32,192.168.1.10/32 python3 server.py
```

TASK_BOARD_DATA_DIR 可指定数据目录。显式指定端口时，占用会报错，不顺延。
只绑定指定网卡；所有页面和 API 均检查客户端白名单及 Host，写入还校验同源 Origin 与 X-Board-Request。
`TASK_BOARD_ALLOWED_CLIENTS` 接受逗号分隔的 CIDR，默认仅 `127.0.0.1/32`；`127.0.0.1` 与 `::1` 回环调用始终允许。局域网部署由使用者按自己的客户端地址配置，不依赖固定端口。
这是受信局域网部署，不提供账户、TLS 或公网发布能力。

客户端打开 http://192.168.1.10:8737/。本机 MCP 设置环境变量 TASK_BOARD_URL=http://192.168.1.10:8737，
或在项目根目录放置 remote-url.txt（仅一行该 URL，末尾不加斜线）。Windows 启动器也读取该文件，直接打开远端页面。
远端不可用时明确报错，不自动启动本机后端，避免产生两份数据。
MCP 本身保持 stdio，无须额外开放 MCP 网络端口；工具通过局域网 HTTP API 操作同一个后端。
已有 MCP 进程需重启后载入新代码；仅修改 URL 文件时每次调用都会重新读取。

迁移前备份原 data.json，停止旧后端写入，将完整数据文件复制到远端数据目录，再切换客户端。
回退时先停远端并把最新 data.json 复制回本机，再移除 remote-url.txt，避免丢失迁移后写入。

本机保留的 127.0.0.1 服务在配置 remote-url.txt 后仅转发请求，不再写入本机 data.json；旧书签和已启动的 MCP 也访问远端同一份数据。远端主机可用用户级 `task-board.service` 设置开机运行（`Linger=yes`），通过 `systemctl --user status/restart task-board.service` 管理；`tools/task-board.service` 仅为示例，使用时按实际路径与地址修改。

## 本机桌面前端

安装 `py -m pip install -r requirements-desktop.txt` 及 WebView2 Runtime 后，双击 `launch_board.vbs`。
`shell.py` 在回环地址提供本机 `app/` 页面，将 `/api/` 请求转发至 `remote-url.txt` 配置的服务；远端后端无需重复部署前端文件。
置顶通过 pywebview 桥操作当前原生窗口，不调用远程窗口控制接口。普通浏览器中隐藏置顶按钮。
窗口图标通过 WinForms 原生 ICO 解码加载，优先使用 `%LOCALAPPDATA%\TaskBoard\app-icon.ico`。
启动错误写入 `shell-error.log` 并弹窗显示。独立测试：`py tools/test_desktop.py`。

### 看板状态排序

拖动状态标题左侧的六点手柄，松开自动保存。聚焦手柄后也可用方向键移动。排序仅影响看板显示，所有客户端共享，新建任务默认状态和 MCP 状态列表顺序保持不变。

`GET /api/state` 返回 `boardOrder`。网页通过 `POST /api/statuses/order` 提交原顺序 `previous` 和新顺序 `boardOrder`（完整状态名称数组）。原顺序过期或状态集合不符时返回 409。

网页状态管理通过 `POST /api/config/batch` 提交状态和优先级变更。请求体含 operations 数组，每项包含配置接口 path 与参数对象 body。全部操作验证成功后一次保存，失败不保留部分变更。MCP 单项修改状态说明仍使用原接口。
