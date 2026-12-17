# 星际公民状态监测 · 精简版

只读 Star Citizen 的 `Game.log`，把状态推到本地网页面板。不注入、不读内存、不改游戏文件。

## 运行

双击 `启动面板.bat`，浏览器打开 http://127.0.0.1:8765。

或者手动：

```powershell
python logwatch.py --serve
```

**日志不在默认位置**时，任选一种：

- 把 `Game.log` 拖到 `启动面板.bat` 图标上（拖图标，不是拖窗口；不会记住，下次要重拖）
- `setx SC_GAMELOG "D:\...\StarCitizen\LIVE\Game.log"`（执行后重开窗口生效，一次配好长期有效）
- 改 bat 里的默认路径
- `python logwatch.py --serve --log "路径"`

不指定时，程序按这个顺序找：

1. `--log` 参数
2. 环境变量 `SC_GAMELOG`
3. 常见安装路径：`C:\Program Files\Roberts Space Industries\StarCitizen\{LIVE,PTU,EPTU}`、`D:\StarCitizen\...`
4. 扫描所有盘符（前面都失败才扫）：
   - 匹配 `X:\StarCitizen\<版本>\Game.log`
   - 和 `X:\<任意目录>\StarCitizen\<版本>\Game.log`（两层以内）
   - 命中多个时取**修改时间最新**的（同时装了 LIVE 和 PTU 时，会选正在玩的那个）
   - 实测耗时通常不到 0.1 秒

装在三层以上的目录（如 `D:\Games\SC\Installs\StarCitizen\LIVE`）扫不到，用拖放或环境变量指定。

## 面板

六张卡片：

| 卡片 | 内容 | 来源 |
|---|---|---|
| 当前玩家 | 角色名、会话 ID | `Handle[...]` |
| 在线状态 | 在线 / 离线 / 断开 | `SystemQuit` + 日志活跃度（120 秒无写入判离线） |
| 区域 | 监管区、禁火区（是/否） | 游戏内通知 |
| 服务器分片 | 分片 ID、位置 ID | `Join PU` / `Update Shard Id` |
| 飞船 | 中文名 + 实体 ID | 上船时的通信频道、`ClearDriver` |
| 人物状态 | 在船内 / 步行、上次离开控制位 | 频道加入退出、`ClearDriver` |

下方实时事件流：登录、会话、加入、管制、上船/下船、飞船、掉线、退出。
右上角可以清空，或一键隐藏/显示。

中文船名来自 `data/sc_names.json`（339 艘），查不到显示英文 ID。

## 能识别什么

| 内容 | 可靠性 | 说明 |
|---|---|---|
| 玩家、会话、分片、位置 ID | 每次必有 | 登录和进宇宙时各写一次 |
| 监管区 / 禁火区 | 高 | 进、出都有通知，方向不会反 |
| 在船内 / 步行 | 高 | 上下船各一条频道通知 |
| 飞船（中文名 + ID） | 高 | 上船即显示，ID 来自离开控制位 |
| 离开控制位时间 | 高 | 驾驶位、炮塔位都算 |
| 掉线 | 中 | 区分正常切场景（30010/30016）和真掉线 |

## 做不到的

日志里没有这些信号，硬做就是编数据：

- 是否在驾驶位（只有「离开」，没有「进入」）
- 量子航行状态（跃迁期间日志一行不写）
- 打开/关闭任何界面、菜单、MFD
- 战斗、击杀、交易、aUEC、货舱
- 玩家坐标、具体空间站/建筑
- FPS、网络延迟

## 命令行

| 命令 | 作用 |
|---|---|
| `--serve` | 启动面板（默认 8765，`--port` 可改） |
| `--replay Game.log` | 回放历史日志，打印解析结果 |
| `--follow Game.log` | 只监听，输出 JSON 行 |
| `--selftest` | 解析自检（29 项，不需要游戏） |
| `--jsonl out.jsonl` | 状态快照落盘 |

## 接口

- `/state`：当前状态 JSON（21 字段，带 CORS）
- `/events`：SSE 推送（状态变化 + 事件）

关键字段：`player`、`shard`、`armistice`、`no_fire`、`ship_display`、`in_ship`、
`last_control_release`、`events`。

## 名称表

`data/sc_names.json` 内置 339 艘飞船中文名，缺失时回退内置 72 条。
想更新就生成同样格式的 JSON（`{"ships": {"飞船ID": "中文名"}}`）覆盖。

## 常见问题

**显示离线？** 日志 120 秒没新行就判离线，挂机或停在菜单属于正常。

**分片每次不同？** 每次进游戏分配不同实例（`_410`、`_420`），中途被迁移会用 `Update Shard Id` 更新。

**事件区被隐藏了？** 点右上角「显示事件」恢复。

**面板打不开？** 确认 bat 的黑窗口还开着；端口被占用时 bat 会自动换，看窗口打印的地址。

## 合规说明

先说清楚：**本工具不是官方工具，也没有得到 RSI 的明确授权。**

RSI [EULA 第一节](https://robertsspaceindustries.com/eula)禁止：

> Use any unauthorized third party software that intercepts, "mines", or otherwise collects
> information from or through the Game or the Website, including without limitation any software
> that reads areas of RAM used by the Game to store information about a character or the game
> environment; provided, however, that RSII may, at its sole and absolute discretion, allow the
> use of certain third party user interfaces

「以其他方式从游戏获取信息」这句话，字面上能覆盖「读 `Game.log`」——读内存只是他们举的例子。
所以本工具落在**灰区**，不是"明确允许"。

实际边界：

| 项目 | 情况 |
|---|---|
| 读内存 / 注入 / Hook | 没有 |
| 修改游戏文件 | 没有 |
| 提供游戏内优势 | 没有，只是把日志整理成面板 |
| 商业化 / 收费 | 没有 |

RSI 对这类工具长期**容忍但不背书**：同类数据站、DPS 计算器、覆盖层、汉化包都公开存在多年，
目前没有「读日志被封」的公开案例。执法对象一直是读内存、注入、改文件、漏洞刷资源。

**能用不能用、会不会受影响，解释权完全在 RSI。本说明不构成任何保证。**

> 非官方粉丝工具，与 Cloud Imperium Games / Roberts Space Industries 无关。使用风险自负。
