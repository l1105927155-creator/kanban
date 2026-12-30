# Kanban MCP（Codex / DSH 接入）

MCP 通过 stdio 接入 Codex 与 DSH，调用看板现有的本地 HTTP API。它会查找运行中的本地看板，必要时自动启动 `server.py`，不直接写入 `data.json`。

## 安装

使用 Python 3.11+。在看板所在电脑的终端运行：

```powershell
py -3.11 -m pip install "mcp>=1.28,<2"
```

如果使用虚拟环境，依赖应安装在启动 MCP 所用的同一个 Python 解释器中。

## Codex 配置

编辑 `~/.codex/config.toml`（Windows 通常为 `%USERPROFILE%\.codex\config.toml`），添加：

```toml
[mcp_servers.kanban]
command = "C:\\Path\\To\\Python311\\python.exe"
args = ["C:\\Path\\To\\kanban\\mcp\\server.py"]
```

把两处路径替换为实际绝对路径。可以运行 `py -3.11 -c "import sys; print(sys.executable)"` 获得 Python 路径。然后重新打开 Codex，并执行 `codex mcp list` 检查注册情况。

例如告诉 Codex：**“请通过 kanban 工具查找任务‘登录鉴权’，阅读目标、备注及日志，开始跟进。未通过验收不要标记已完成。”**

## DSH 配置

DSH 内置 MCP 连接器 `@deepseek-ai/dsh-mcp-client`，无需额外安装即可接入 stdio MCP；安装 `dsh-mcp-connector` 面板插件后可在侧边栏「MCP连接器」中用图形界面管理连接。

### 方式一：面板插件（推荐）

```powershell
dsh plugin --profile desktop add dsh-mcp-connector
```

安装后**完全重启** DeepSeek Harness Desktop，侧边栏出现「MCP连接器」。在其中新建 stdio 连接，把下列路径替换为实际绝对路径：

- 名称：`kanban`
- 命令：`C:\Path\To\Python311\python.exe`
- 参数：`C:\Path\To\kanban\mcp\server.py`
- 工作目录：`C:\Path\To\kanban`
- 环境变量：`TEMP` 与 `TMP` 均设为 `C:\Path\To\Temp`

面板会把该连接转换为运行时的 `@deepseek-ai/dsh-mcp-client` 条目，工具名形如 `mcp__kanban__list_tasks`。

### 方式二：直接写 Cordis 补丁

在 profile 的 `cordis.patch.yml`（Windows 通常为 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml`）中新增一行。新条目必须用 `insert:`，直接写 `- id:` 不会匹配到已有行，会被跳过：

```yaml
- insert:
    - id: mcp-kanban
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: kanban
        transport: stdio
        command: 'C:\Path\To\Python311\python.exe'
        args: ['C:\Path\To\kanban\mcp\server.py']
        cwd: 'C:\Path\To\kanban'
        env:
          TEMP: 'C:\Path\To\Temp'
          TMP: 'C:\Path\To\Temp'
```

`serverName` 决定工具名前缀（`mcp__<serverName>__<工具名>`），只允许 `[A-Za-z0-9_-]`，长度 1–32。

两种方式都要求启动 MCP 的解释器中已安装 `mcp`（见「安装」一节）。可以运行 `py -3.11 -c "import sys; print(sys.executable)"` 获得解释器路径。

## 工具

- `task_brief(title, include_archived=False)`：按用户提供的完整标题精确定位，一次读取完整任务和全部有效历史；不自动降级为模糊检索。归档任务需显式开启 include_archived。
- `list_tasks` 用于系列查询和组合筛选。例如「未完成的 ABC 系列任务」传 `{"keyword":"ABC","exclude_status":["已完成"]}`。keyword 仅匹配标题，忽略大小写。status 可传单个状态或数组，exclude_status 为排除状态数组，priority 为优先级数组（`[""]` 匹配未设置）。同类多选取并集，条件间取交集。
  - due_from、due_to 为可单独指定的 YYYY-MM-DD，含边界。due_filter 默认 all，overdue 和 not_overdue 都排除已完成及无截止日期的任务，今天截止属于未逾期。
  - 默认排除归档，include_archived=True 包含归档。摘要含 id、title、status、priority、workspace、dueDate、updatedAt、archived。detail=True 返回完整任务字段，不含日志。limit 默认 20，范围 1–100。将 nextCursor 作为下一页 cursor，保持其他参数不变，空字符串表示结束。数据变化导致游标失效时从第一页重查。
- `get_task(task_id)`：已知 ID 时直接读取完整目标、备注、字段及全部有效历史，不必先列举任务。续办和归档恢复均不截断历史；仅排除纯 view 事件，保留创建、进展、变更前后值、归档/恢复等内容。日志按新到旧排列，logCount 为全部有效日志数。
- `get_board_config()`：读取实际状态、状态说明和优先级选项，不硬编码默认状态名。
- `create_task(title, goal, note, status, priority, workspace, due_date="")`：创建任务。状态为空时使用首个配置状态，优先级为空时不设置。不存在的状态或优先级会被拒绝，请核对回执。workspace 为任务目标工作目录（可选）：填写后 Agent 在该目录工作，优先于会话默认工作区，避免产物落在默认目录。due_date 为可选截止日期，格式 `YYYY-MM-DD`，只能填今天及以后；空值表示未设置。
- `update_task(task_id, title, goal, note, status, priority, workspace, due_date=None)`：省略或 null 表示保留原值，空字符串清除可选文本、优先级或截止日期。可变更状态、优先级与截止日期；goal/note 仅在用户明确要求时修改。workspace 语义同 create_task。due_date 为 `YYYY-MM-DD`，`""` 表示清除；已有逾期日期可原样保留，改成新日期只能填今天及以后。
- `archive_task(task_id)`：归档任务，不删除，可随时恢复；仅在用户明确要求归档时调用。归档后只读，修改前须先恢复。按 ID 可直接读取，按标题或列表查询需 `include_archived=True`。
- `restore_task(task_id)`：从归档箱恢复任务；仅在用户明确要求恢复时调用。恢复后任务重新出现在默认列表与看板中。
- `add_progress(task_id, text, status=None, request_id="")`：简短记录阶段成果、结论变化、阻塞或验收结果；可同时原子变更状态，不覆盖备注。开始执行和出现阻塞时及时更新状态，不将它们延迟到最终成果上报。
- `set_status_description(name, description)`：修改状态说明，空字符串清除。

写入成功只回精简确认，不再回显整条任务/日志。create_task 返回 task_id 及实际 title/status/priority/workspace/dueDate/updatedAt（创建、改名与已有标题冲突时返回 409，归档标题也占用）；update_task 返回 changed、传入字段的服务端 values 与 updatedAt；archive_task/restore_task 返回 task_id、archived、changed 与 updatedAt；add_progress 返回 task_id/log_id/at/status。错误以 MCP isError 传递。

成功响应同时提供一致的 structuredContent 与紧凑 JSON TextContent，避免 JSON 字符串被二次包装；客户端是否重复注入这两份表示需由该客户端验证，不能按网络字节直接换算模型费用。

request_id 为可选的不超过 128 字符的请求标识。同一次进度提交需要重试时复用它；不同请求用不同标识。后端将请求摘要及短确认持久化到 data.json 的 progressRequests 元数据中，重启后仍去重；同一标识用于不同内容返回冲突，不自动重试。恢复较旧备份会回退去重记录。原子合并先验证全部字段，再一次保存；非法状态不会只写进度或只改状态。

## 记录原则

看板用于了解任务**做了什么、当前状态、下一步是什么**，而非存放 Agent 的完整工作报告。

- **目标（goal）**：预期成果；**备注（note）**：长期有效的背景、约束、注意事项。不要不断将阶段进展追加到备注中。
- **严禁篡改任务的需求（goal）与备注（note）**：仅用户明确要求时方可修改；不擅自改写、补充、删减，也不以新进展或新背景覆盖既有内容。
- **进展（add_progress）**：优先一句话描述实际成果、关键发现或阻塞；必要时说明下一步。例：「已建立旧版行为基线，进入运行时重构」「已修复开机自启状态异常，待实机验收」。
- 默认省略本地路径、文件列表、提交编号、命令、测试条数、详细技术方案及排查过程。这些信息应留在代码仓库、测试报告或 Agent 会话；仅当它们是后续决策或交接的必要依据时才写入。
- 关键结论发生变化、发现需要用户处理的阻塞、验收未通过时，应明确记录；不为凑日志而记录每一个操作步骤。
- 仅在阶段成果、关键结论变化、阻塞和验收时记录，不为每次命令、文件修改或测试单独写进展。
- 仅约束 Agent 的记录方式，不裁剪用户主动填写的内容，也不改写历史数据。

工具不会主动监控任务或在后台执行编码工作；需要由 Codex 或 DSH 会话发起调用。

## 使用边界

- stdio MCP 可与后端分机运行；通过 TASK_BOARD_URL 或 remote-url.txt 指向局域网后端。
- 状态名来自看板配置，更新状态必须使用实际存在的状态值。
- 「待处理 / 进行中 / 已完成」是核心状态，名称不可重命名、不可删除；`set_status_description` 仍可修改它们的说明文字。MCP 不提供状态增删、改名或主题色管理工具。
- 「项目/工作区」是 Agent 的目标工作目录：任务填写该字段时优先于会话默认工作区，Agent 应在该目录工作；字段为空且会话工作区不含任务内容时，应先向用户确认目标位置。
- 截止日期 `dueDate` 为可选 `YYYY-MM-DD`；截止当天不算逾期，过了当天 24 点才算逾期；已完成任务不参与期限逾期判定。设置新日期只能选今天及以后，未设置时为空字符串。
- 页面「复制任务」调用后端 `POST /api/tasks/{id}/duplicate`：标题追加 `-copy`（重名自动编号），其余业务字段与原任务一致，新任务为未归档状态；MCP 不提供复制工具。
- 只有用户明确验收通过，Agent 才可设为「已完成」。可交付时使用已配置的「待验收」，没有该状态则保持原状态并请用户验收。
- MCP 不提供删除任务接口，也不得通过后端 `DELETE /api/tasks/{id}` 绕过；删除任务仅限看板页面人工确认操作。Agent 需要收尾时按用户明确要求使用 `archive_task`，需要恢复时使用 `restore_task`。
- MCP 使用已有的 `X-Board-Request: 1` 本地写入接口保护，不向外网开放服务。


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

更新本次后端与 MCP 代码时，应先更新实际运行的后端，再重启 MCP 连接；旧后端不提供新增查询接口，不能只替换客户端。客户端若另外保存了“先 list 再 get”的规则，也应改成完整标题优先 task_brief、已知 ID 直接 get_task。已开始的会话可能仍持有旧工具清单，新会话验证新工具可见后使用。

## 隔离验证

使用安装了本项目 MCP SDK 的同一 Python：

```powershell
python tools/test_mcp.py --snapshot data.json --report mcp-test-result.json
python tools/selftest.py
python tools/test_logs.py
python tools/test_titles.py
python tools/test_lan.py
```

test_mcp.py 只读源文件，复制到随机临时目录，启动随机 loopback 端口的独立 HTTP 后端，再通过真实 MCP stdio ClientSession 执行 initialize、tools/list、tools/call；不使用现有生产 MCP 连接，不接受生产服务 URL。源文件不存在时使用空数据；可传脱敏快照。测试验证完整历史、精确标题、分页、合并写入、错误与跨重启去重，并比较源文件与连接配置哈希。临时进程和数据自动清理，报告只含检查名称与统计量。

TASK_BOARD_ISOLATED=1 为显式测试隔离开关：后端必须设置独立 TASK_BOARD_DATA_DIR，忽略项目 remote-url.txt；MCP 必须显式指定带端口的 http://127.0.0.1 TASK_BOARD_URL，不扫描/自动启动或回退到生产连接。测试先确认 health.isolated 后才执行写入。日常运行不要设置该开关。

需要排查调用延迟时，可对 MCP 进程设置 TASK_BOARD_TRACE=1，在 stderr 输出地址定位和 HTTP 耗时；不记录请求正文或查询关键词，不污染 stdio 协议。该计时不覆盖客户端排队与模型生成。

迁移前备份原 data.json，停止旧后端写入，将完整数据文件复制到远端数据目录，再切换客户端。
回退时先停远端并把最新 data.json 复制回本机，再移除 remote-url.txt，避免丢失迁移后写入。

本机保留的 127.0.0.1 服务在配置 remote-url.txt 后仅转发请求，不再写入本机 data.json；旧书签和已启动的 MCP 也访问远端同一份数据。远端主机可用用户级 `task-board.service` 设置开机运行（`Linger=yes`），通过 `systemctl --user status/restart task-board.service` 管理；`tools/task-board.service` 仅为示例，使用时按实际路径与地址修改。

### 看板状态排序

拖动状态标题左侧的六点手柄，松开自动保存。聚焦手柄后也可用方向键移动。排序仅影响看板显示，所有客户端共享，新建任务默认状态和 MCP 状态列表顺序保持不变。

`GET /api/state` 返回 `boardOrder`。网页通过 `POST /api/statuses/order` 提交原顺序 `previous` 和新顺序 `boardOrder`（完整状态名称数组）。原顺序过期或状态集合不符时返回 409。

网页状态管理通过 `POST /api/config/batch` 提交状态和优先级变更。请求体含 operations 数组，每项包含配置接口 path 与参数对象 body。全部操作验证成功后一次保存，失败不保留部分变更。MCP 单项修改状态说明仍使用原接口。
