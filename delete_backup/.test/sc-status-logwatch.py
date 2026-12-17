#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Star Citizen Game.log 采集器 + 本地 Web 面板。

只读 Game.log：不注入游戏进程、不读游戏内存、不修改任何游戏文件。

用法:
  python logwatch.py --replay Game.log                  # 回放历史日志，打印最终状态
  python logwatch.py --follow Game.log                  # 实时监听，输出 JSON 行
  python logwatch.py --follow Game.log --jsonl out.jsonl
  python logwatch.py --serve                            # 启动 Web 面板（自动探测 Game.log）
  python logwatch.py --serve --log Game.log --port 9000
  python logwatch.py --selftest                         # 内置解析自检（不依赖日志文件）

解析规则基于实测的 4.10.x Game.log，格式变化时先跑 --selftest。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import string
import sys
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ---------- 行格式 ----------
# 实测一行: <ts> [Notice] <Source> message
# 但 level 可能是 [Notice] / [Error] / [Trace] / [SPAM 107][Error] / [+] [CIG] / [flow]
LINE_RE = re.compile(
    r"^<(?P<ts>[^>]+)>\s+"
    r"(?P<tags>(?:\[[^\]]*\]\s*)*)"
    r"(?:<(?P<src>[^>]+)>)?"
    r"\s*(?P<msg>.*)$"
)

# ---------- 字段规则（每一条都对真实日志验证过） ----------
HANDLE_RE = re.compile(r"Handle\[(?P<name>[^\]]+)\]")
PLAYER_RE = re.compile(r"\bPlayer\[(?P<name>[^\]]+)\]")
CHARNAME_RE = re.compile(r"\bname (?P<name>\S+) - state STATE_CURRENT")
SESSION_RE = re.compile(r"@session:\s*'(?P<s>[^']+)'")
JOIN_RE = re.compile(r"shard\[(?P<shard>[^\]]+)\].*?locationId\[(?P<loc>-?\d+)\]")
# 换服时客户端会打印「New Shard Id: xxx. Old Shard Id yyy」，这是当前分片的权威值
SHARD_UPDATE_RE = re.compile(r"New Shard Id:\s*(?P<shard>[^\s.]+)")
# CVehicleMovementBase::ClearDriver ... releasing control token for 'RSI_Perseus_123456789'
RELEASE_RE = re.compile(r"releasing control token for '(?P<ship>[A-Za-z0-9_]+)_\d+'")
# | NOT AUTH | RSI_Perseus_123456789[123456789]|CSCItemNavigation::GetStarmapRouteSegmentData
# 注意：这个实体是「发起路由查询的船」，可能是任意一艘（含终端里查看的），不参与状态判定
STARMAP_RE = re.compile(r"\|\s*(?P<ship>[A-Za-z0-9_]+)_\d+\[\d+\]\|CSCItemNavigation::")
DISCONNECT_RE = re.compile(r"Channel Disconnected.*?cause=(?P<code>\d+)")
NOTIFY_RE = re.compile(r'Added notification "(?P<text>[^"]+)"')
# 坐进飞船时会收到「你已加入 频道 'Origin M80 : TestPilot'」——上船的最早信号
CHANNEL_RE = re.compile(r"你已加入\s*频道\s*'(?P<label>[^']+)'")
# 下船时是「你退出了 频道 'RSI Skylark : TestPilot'」（注意多了个「了」）
CHANNEL_LEAVE_RE = re.compile(r"你退出\s*了?\s*频道\s*'(?P<label>[^']+)'")

# cause=30010 "Nub destroyed" 是前端 ↔ PU 切换/加载时必然出现的通道销毁，
# 30016 是「用户关闭应用」的正常退出，都不算掉线
BENIGN_DISCONNECT = {30010, 30016}


# 在线判定：日志超过这么久没有新行就认为不在游戏里（SystemQuit 会立即置 False）
ONLINE_TTL = 120.0

# 常见安装位置，--serve 不带 --log 时按顺序探测
LOG_CANDIDATES = (
    r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\Game.log",
    r"C:\Program Files\Roberts Space Industries\StarCitizen\PTU\Game.log",
    r"C:\Program Files\Roberts Space Industries\StarCitizen\EPTU\Game.log",
    r"D:\StarCitizen\LIVE\Game.log",
)

# 飞船 ID → 中文名（未知的按前缀回退，再不行显示 ID）
SHIP_NAMES = {
    # RSI
    "RSI_Perseus": "英仙座",
    "RSI_Polaris": "北极星",
    "RSI_Zeus": "宙斯",
    "RSI_Apollo": "阿波罗",
    "RSI_Mantis": "螳螂",
    "RSI_Constellation_Mk5_Centaurus": "星座·半人马座",
    "RSI_Constellation_Andromeda": "星座·仙女座",
    "RSI_Constellation_Aquila": "星座·天鹰座",
    "RSI_Constellation_Phoenix": "星座·凤凰座",
    "RSI_Constellation_Taurus": "星座·金牛座",
    "RSI_Constellation": "星座",
    "RSI_Scorpius": "天蝎座",
    "RSI_Salvation": "救赎",
    # Aegis
    "AEGS_Sabre": "军刀",
    "AEGS_Gladius": "短剑",
    "AEGS_Idris": "伊德里斯",
    "AEGS_Javelin": "标枪",
    "AEGS_Reclaimer": "回收者",
    "AEGS_Hammerhead": "锤头鲨",
    "AEGS_Avenger_Titan": "复仇者·泰坦",
    "AEGS_Avenger": "复仇者",
    "AEGS_Vanguard": "先锋",
    "AEGS_Redeemer": "救世主",
    "AEGS_Retaliator": "复仇者轰炸机",
    # Anvil
    "ANVL_Carrack": "克拉克",
    "ANVL_Arrow": "箭矢",
    "ANVL_Hornet_F7C": "大黄蜂 F7C",
    "ANVL_Hornet": "大黄蜂",
    "ANVL_Gladiator": "角斗士",
    "ANVL_Hurricane": "飓风",
    "ANVL_Valkyrie": "瓦尔基里",
    # Drake
    "DRAK_Cutlass_Black": "弯刀·黑",
    "DRAK_Cutlass": "弯刀",
    "DRAK_Corsair": "海盗船",
    "DRAK_Cutter": "切割者",
    "DRAK_Buccaneer": "海盗",
    "DRAK_Vulture": "秃鹫",
    "DRAK_Pitbull": "斗牛犬",
    "DRAK_Ironclad": "铁甲",
    "DRAK_Command_Module": "指挥模块",
    # MISC
    "MISC_Starfarer": "星际远航者",
    "MISC_Freelancer": "自由枪骑兵",
    "MISC_Prospector": "勘探者",
    "MISC_Hull_A": "船体 A",
    "MISC_Hull_B": "船体 B",
    "MISC_Hull_C": "船体 C",
    "MISC_Reliant": "信赖",
    "MISC_Razor": "剃刀",
    "MISC_Starlancer": "星际枪骑兵",
    # Crusader
    "CRUS_Spirit": "灵魂",
    "CRUS_Hercules": "大力神",
    "CRUS_Star_Runner": "星际跑者",
    # Origin
    "ORIG_300i": "300i",
    "ORIG_m50": "M50",
    "ORIG_m80": "M80",
    "ORIG_600i": "600i",
    "ORIG_890_Jump": "890 跃迁",
    # 其他
    "ARGO_RAFT": "筏式运输船",
    "ARGO_MOLE": "鼹鼠",
    "ARGO_SRV": "救援车",
    "CNOU_Mustang_Alpha": "野马 Alpha",
    "CNOU_Mustang_Beta": "野马 Beta",
    "CNOU_Mustang_Delta": "野马 Delta",
    "CNOU_Mustang_Gamma": "野马 Gamma",
    "CNOU_Mustang_Omega": "野马 Omega",
    "TMBL_Cyclone": "旋风",
    "TMBL_Storm": "风暴",
    "AOPOA_Nomad": "游牧者",
    "BANU_Defender": "捍卫者",
    "GRIN_STV": "STV",
    "GRIN_PTV": "PTV",
    "VNCL_Scythe": "镰刀",
}


# 频道里的英文显示名 → 中文（只在还没拿到实体 ID 时兜底）
LABEL_CN = {
    "RSI Skylark": "云雀",
    "Origin M80": "M80",
    "RSI Perseus": "英仙座",
    "RSI Polaris": "北极星",
    "RSI Zeus": "宙斯",
    "Drake Cutlass Black": "弯刀·黑",
    "Drake Corsair": "海盗船",
    "Aegis Sabre": "军刀",
    "Aegis Gladius": "短剑",
    "Anvil Carrack": "克拉克",
    "Anvil Arrow": "箭矢",
    "MISC Freelancer": "自由枪骑兵",
    "Crusader Spirit": "灵魂",
    "Drake Cutter": "切割者",
    "C.O. Mustang Alpha": "野马 Alpha",
}


# 由游戏汉化 ini 生成的完整名称表（sc_names.json）：339 艘船 + 275 个地点
NAMES_FILE = Path(__file__).resolve().parent / "data" / "sc_names.json"


def _load_names():
    try:
        return json.loads(NAMES_FILE.read_text(encoding="utf-8")).get("ships") or {}
    except (OSError, ValueError, AttributeError):
        return {}


SC_SHIPS = _load_names()


def display_ship(ship: str | None) -> str | None:
    """飞船 ID → 中文名：先查 ini 表（339 条），再回退手写表（72 条）。"""
    if not ship:
        return None
    if ship in SC_SHIPS:
        return SC_SHIPS[ship]
    best_key = ""
    for key in SC_SHIPS:
        if ship.startswith(key) and len(key) > len(best_key):
            best_key = key
    if best_key:
        return SC_SHIPS[best_key]
    if ship in SHIP_NAMES:
        return SHIP_NAMES[ship]
    best_key, best_name = "", None
    for key, name in SHIP_NAMES.items():
        if ship.startswith(key) and len(key) > len(best_key):
            best_key, best_name = key, name
    return best_name


def ship_matches_label(ship: str | None, label: str | None) -> bool:
    """ship ID 是否就是频道里那个显示名（品牌缩写、空格、下划线写法都不同）。

    ID 形如 ORIG_m80，频道里却是 "Origin M80"；RSI_Skylark 对 "RSI Skylark"。
    """
    if not ship or not label:
        return False

    def norm(s: str) -> str:
        return re.sub(r"[\s_\-]+", "", s).lower()

    haystack = norm(label)
    model = ship.split("_", 1)[-1]          # 去掉 ORIG_ / AEGS_ 这类品牌前缀
    if norm(model) and norm(model) in haystack:
        return True
    cn = display_ship(ship)
    return bool(cn) and norm(cn) in haystack


def local_time(ts: str) -> str:
    """日志里的 UTC 时间戳 → 本地 HH:MM:SS。"""
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
    except (ValueError, TypeError):
        return ""


def scan_for_log() -> Path | None:
    r"""兜底：在所有盘符的常见层级里找 StarCitizen 的 Game.log。

    覆盖形如 X:\StarCitizen\LIVE\Game.log 和 X:\Games\StarCitizen\LIVE\Game.log 的安装。
    命中多个时取最新修改的那个。
    """
    hits = []
    for letter in string.ascii_uppercase:
        root = Path(f"{letter}:\\")
        if not root.exists():
            continue
        for pattern in ("StarCitizen/*/Game.log", "*/StarCitizen/*/Game.log"):
            try:
                hits.extend(p for p in root.glob(pattern) if p.is_file())
            except OSError:
                continue
    if not hits:
        return None
    return max(hits, key=lambda p: p.stat().st_mtime)


def find_existing_log() -> Path | None:
    """只查找、不报错：环境变量 → 常见位置 → 扫描盘符。"""
    env = os.environ.get("SC_GAMELOG")
    for candidate in ((env,) if env else ()) + LOG_CANDIDATES:
        p = Path(candidate).expanduser()
        if p.exists():
            return p
    return scan_for_log()


def resolve_log(arg: str | None) -> Path:
    """确定日志路径：显式参数 → 环境变量 → 常见位置 → 扫描盘符。"""
    if arg:
        p = Path(arg).expanduser()
        if p.is_dir():
            p = p / "Game.log"
        if not p.exists():
            die(f"日志文件不存在：{p}")
        return p
    env = os.environ.get("SC_GAMELOG")
    for candidate in ((env,) if env else ()) + LOG_CANDIDATES:
        p = Path(candidate).expanduser()
        if p.exists():
            return p
    print("[探测] 常见位置没找到，正在扫描盘符…", file=sys.stderr)
    found = scan_for_log()
    if found:
        print(f"[探测] 找到 {found}", file=sys.stderr)
        return found
    die("找不到 Game.log。如果游戏还没启动，先开游戏再打开面板；"
        "或用 --log 指定路径、设置环境变量 SC_GAMELOG、把日志拖到 bat 上")


def die(msg: str) -> None:
    print(f"[错误] {msg}", file=sys.stderr)
    raise SystemExit(2)


class GameState:
    """把日志行折叠成外设/面板可用的状态（线程安全）。

    只使用日志里真实存在、且语义明确的信号：
      - Handle[...] / Player[...]         → 玩家
      - shard[...] locationId[...]        → 分片 / 位置 ID
      - releasing control token for 'X'   → 离开驾驶位
      - X_<id>|<CSCItemNavigation::      → 玩家正在操控的船
          刻意不猜的东西（真实日志里没有可靠信号）：船内/步行、量子旅行进度。
    """

    def __init__(self, log_path: Path | str | None = None):
        self._lock = threading.RLock()
        self.log_path = str(log_path) if log_path else None

        self.ts = None
        self.online = False
        self.player = None
        self.session = None
        self.shard = None
        self.location_id = None
        self.armistice = False      # 监管区域（安全区）
        self.no_fire = False        # 禁火区（禁止开火）
        self.ship = None
        self.ship_label = None      # 频道里的飞船显示名（如 "Origin M80"）
        self.in_ship = False        # 加入飞船通信频道 = 坐在船里
        self.last_control_release = None   # 最后一次「释放控制」的时间戳（驾驶位、炮塔位都算）

        self.disconnected = False
        self.last_disconnect_ts = None
        self.last_disconnect_cause = None

        self.last_activity = time.time()
        self.lines = 0
        self.events = 0
        self.counts = {}

    # ---------- 内部 ----------
    def _bump(self, kind: str) -> None:
        self.events += 1
        self.counts[kind] = self.counts.get(kind, 0) + 1

    def _emit(self, out: list, ts: str, text: str, kind: str) -> None:
        out.append({"time": local_time(ts), "text": text, "kind": kind})
        self._bump(kind)

    # ---------- 外部 ----------
    def touch(self) -> None:
        """日志有新数据时刷新活动时间。"""
        with self._lock:
            self.last_activity = time.time()

    def apply(self, line: str) -> list:
        """解析一行，更新状态并返回可读事件列表。"""
        m = LINE_RE.match(line)
        if not m:
            return []
        ts = m.group("ts")
        blob = f"{m.group('src') or ''} {m.group('msg')}"
        out: list = []
        with self._lock:
            self.ts = ts
            self.lines += 1
            self._detect(ts, blob, out)
        return out

    def _detect(self, ts: str, blob: str, out: list) -> None:
        # 1) 玩家（登录）
        hm = HANDLE_RE.search(blob)
        if hm:
            name = hm.group("name")
            if name != self.player:
                self.player = name
                self.online = True
                self._emit(out, ts, f"登录：{name}", "login")
            elif not self.online:
                self.online = True
        else:
            # 补充来源：Character 行、Attachment 行，只在还没有玩家名时采用
            if not self.player:
                cm = CHARNAME_RE.search(blob)
                if cm:
                    self.player = cm.group("name")
                else:
                    pm = PLAYER_RE.search(blob)
                    if pm:
                        self.player = pm.group("name")

        # 2) 会话
        sm = SESSION_RE.search(blob)
        if sm:
            s = sm.group("s")
            if s != self.session:
                self.session = s
                self._emit(out, ts, f"会话 {s[:8]}", "session")

        # 3) 加入宇宙
        jm = JOIN_RE.search(blob)
        if jm:
            shard = jm.group("shard")
            loc = int(jm.group("loc"))
            changed = shard != self.shard or loc != self.location_id
            self.shard, self.location_id = shard, loc
            self.online, self.disconnected = True, False
            if changed:
                self._emit(out, ts, f"加入宇宙 · 分片 {shard}", "join")

        # 3b) 分片变更（换服 / 服务器迁移）：以 Update Shard Id 为准
        su = SHARD_UPDATE_RE.search(blob)
        if su:
            new_shard = su.group("shard")
            if new_shard != self.shard:
                old_shard = self.shard
                self.shard = new_shard
                if old_shard:
                    self._emit(out, ts, f"切换分片 {new_shard}", "join")

        # 4) 退出游戏
        if "SystemQuit" in blob or "CSystem::Quit invoked" in blob:
            if self.online or self.in_ship:
                self.online = False
                self.in_ship = False
                self.disconnected = False     # 主动退出不算掉线
                self._emit(out, ts, "游戏退出（SystemQuit）", "quit")

        # 5) 释放驾驶控制：全日志里唯一带 ID 的船信号
        rm = RELEASE_RE.search(blob)
        if rm:
            name = rm.group("ship")
            if name != self.ship:
                self.ship = name
                # 频道里已经有这艘船的名字时，不再重复报「最后驾驶」
                if not ship_matches_label(name, self.ship_label):
                    self._emit(out, ts, f"最后驾驶：{display_ship(name) or name}", "ship")
            self.last_control_release = ts

        # 6) 星图 / 导航：只用来取路线，**不碰 ship**。
        #    玩家在驾驶位、船内、甚至终端里都能发起路由查询，实体可能是任意一艘船
        #    （实测：人在 MISC Starlite 里，星图行给的却是机库里的 DRAK_Corsair）。

        # 7) 上船：坐进飞船会加入「<飞船显示名> : <玩家名>」通信频道，
        #    这是比 ClearDriver 早得多的「已上船」信号
        cm = CHANNEL_RE.search(blob)
        if cm:
            label = cm.group("label").strip()
            name = label.split(" : ")[0].strip() or label
            if not self.in_ship or name != self.ship_label:
                self.in_ship = True
                self.ship_label = name
                # 换船后旧 ID 立刻作废，否则面板会一直显示上一艘船
                if not ship_matches_label(self.ship, name):
                    self.ship = None
                self._emit(out, ts, f"进入飞船：{LABEL_CN.get(name, name)}", "board")

        # 7b) 下船：退出飞船通信频道（同一艘船只报一次）
        lv = CHANNEL_LEAVE_RE.search(blob)
        if lv:
            label = lv.group("label").strip()
            name = label.split(" : ")[0].strip() or label
            if self.in_ship and name == self.ship_label:
                self.in_ship = False
                self._emit(out, ts, f"离开飞船：{LABEL_CN.get(name, name)}", "unboard")


        # 8) 区域 / 管制状态（游戏内中文通知）
        #    「正在远离禁火区」也含「禁火区」，必须先判离开，否则方向会反
        ntm = NOTIFY_RE.search(blob)
        if ntm:
            text = ntm.group("text").strip().rstrip(":： ")
            if "远离禁火区" in text or "离开禁火区" in text:
                if self.no_fire:
                    self.no_fire = False
                    self._emit(out, ts, "离开禁火区", "zone")
            elif "禁火区" in text:
                if not self.no_fire:
                    self.no_fire = True
                    self._emit(out, ts, "进入禁火区", "zone")
            elif "监管区域" in text:
                if not self.armistice:
                    self.armistice = True
                    self._emit(out, ts, "进入监管区域", "zone")


        # 9) 通道断开（30010 是切场景常态，只记录不报警）
        dm = DISCONNECT_RE.search(blob)
        if dm:
            code = int(dm.group("code"))
            self.last_disconnect_cause = code
            self.last_disconnect_ts = ts
            if code not in BENIGN_DISCONNECT:
                self.disconnected = True
                self._emit(out, ts, f"通道断开 cause={code}", "disconnect")

    def _ship_display(self) -> str | None:
        """面板/摘要统一用的飞船名。

        在船内时以通信频道为准——ship ID 可能来自终端里查看的另一艘船；
        不在船内时才退回 ID 的中文名。
        """
        label_cn = LABEL_CN.get(self.ship_label or "")
        if self.in_ship and self.ship_label:
            return label_cn or self.ship_label
        return display_ship(self.ship) or label_cn or self.ship_label or self.ship

    # ---------- 输出 ----------
    def snapshot(self) -> dict:
        with self._lock:
            age = max(0.0, time.time() - self.last_activity)
            return {
                "ts": self.ts,
                "online": bool(self.online) and age < ONLINE_TTL,
                "player": self.player,
                "session": self.session,
                "shard": self.shard,
                "location_id": self.location_id,
                "armistice": self.armistice,
                "no_fire": self.no_fire,
                "ship": self.ship,
                "ship_label": self.ship_label,
                "ship_name": display_ship(self.ship),
                # 面板只用这一个字段：在船内优先频道名，否则 ID 中文名
                "ship_display": self._ship_display(),
                "in_ship": self.in_ship,
                "last_control_release": (local_time(self.last_control_release)
                                         if self.last_control_release else None),
                "disconnected": self.disconnected,
                "last_disconnect_cause": self.last_disconnect_cause,
                "last_activity_age": round(age, 1),
                "lines": self.lines,
                "events": self.events,
                "counts": dict(self.counts),
                "log": self.log_path,
            }

    def summary(self) -> None:
        s = self.snapshot()
        ship = s["ship_display"]
        rows = (
            ("玩家", s["player"]),
            ("会话", s["session"]),
            ("分片", s["shard"]),
            ("位置 ID", s["location_id"]),
            ("管制", " · ".join(
                p for p in (("监管区" if s["armistice"] else ""),
                            ("禁火区" if s["no_fire"] else "")) if p
            ) or "无"),
            ("飞船", ship),
            ("在船内", "是" if s["in_ship"] else "否"),
            ("在线/断开", f"{s['online']} / {s['disconnected']}"),
            ("解析行数", s["lines"]),
            ("事件总数", s["events"]),
            ("分类统计", s["counts"]),
        )
        print("=== 解析结果 ===")
        for key, value in rows:
            print(f"{key}： {value}")


class EventLog:
    """最近事件环形缓冲，供 SSE 推送。"""

    def __init__(self, maxlen: int = 500):
        self._lock = threading.Lock()
        self._items = deque(maxlen=maxlen)
        self._version = 0

    def add(self, ev: dict) -> None:
        with self._lock:
            self._items.append(ev)
            self._version += 1

    def take(self, n: int = 30):
        """原子地取出「当前版本 + 最近 n 条」，避免首包与增量重复。"""
        with self._lock:
            return self._version, list(self._items)[-n:]

    def since(self, version: int):
        with self._lock:
            new_count = min(self._version - version, len(self._items))
            if new_count <= 0:
                return self._version, []
            return self._version, list(self._items)[-new_count:]

    def recent(self, n: int = 30) -> list:
        with self._lock:
            return list(self._items)[-n:]


class LogTailer:
    """增量读取只追加的日志文件。

    关键点：只把「已遇到换行」的内容当完整行，未写完的尾部留在缓冲区，
    否则游戏写入一半的行会被拆成两条垃圾行（还会切坏 UTF-8 中文）。
    """

    def __init__(self, path: Path | str, start_at_end: bool = True):
        self.path = Path(path)
        self.pos = 0
        self._buf = b""
        if start_at_end and self.path.exists():
            try:
                self.pos = self.path.stat().st_size
            except OSError:
                self.pos = 0

    def read_all(self) -> list:
        """一次性读完整个文件（回放用），末尾没有换行的残行也保留。"""
        try:
            data = self.path.read_bytes()
        except OSError:
            return []
        self.pos = len(data)
        lines = [ln.decode("utf-8", "replace").rstrip("\r") for ln in data.split(b"\n")]
        return [ln for ln in lines if ln]

    def read_lines(self) -> list:
        """读取自上次调用以来新增的完整行。"""
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:          # 日志被清空/重写
            self.pos = 0
            self._buf = b""
        if size == self.pos:
            return []
        try:
            with self.path.open("rb") as f:
                f.seek(self.pos)
                data = f.read()
                self.pos = f.tell()
        except OSError:
            return []
        if not data:
            return []
        self._buf += data
        if b"\n" not in self._buf:
            return []               # 只有半行，等下次
        head, _, self._buf = self._buf.rpartition(b"\n")
        return [ln.decode("utf-8", "replace").rstrip("\r") for ln in head.split(b"\n")]


def replay(path: Path) -> GameState:
    state = GameState(path)
    for line in LogTailer(path, start_at_end=False).read_all():
        state.apply(line)
    try:
        state.last_activity = path.stat().st_mtime
    except OSError:
        pass
    return state


def follow_loop(path: Path, state: GameState, events: EventLog, jsonl_path=None,
                interval: float = 0.5, stop: threading.Event | None = None):
    """从文件末尾开始 tail，解析新增行并写入事件日志。"""
    out = jsonl_path.open("a", encoding="utf-8") if jsonl_path else None
    tailer = LogTailer(path, start_at_end=True)
    last_push = 0.0
    print("[follow] 监听中（从文件末尾开始）...", file=sys.stderr)

    try:
        while not (stop and stop.is_set()):
            lines = tailer.read_lines()
            if not lines:
                time.sleep(interval)
                continue
            state.touch()
            for line in lines:
                for ev in state.apply(line):
                    events.add(ev)
                    print(json.dumps({"type": "event", "data": ev}, ensure_ascii=False), flush=True)
                # JSONL 按需推送，避免每行都写
                now = time.time()
                if out and now - last_push >= 0.2:
                    out.write(json.dumps(state.snapshot(), ensure_ascii=False) + "\n")
                    out.flush()
                    last_push = now
    finally:
        if out:
            out.close()


# ---------- Web 面板 ----------
class PanelHandler(BaseHTTPRequestHandler):
    state: GameState = None        # type: ignore
    events: EventLog = None        # type: ignore
    html: bytes = b""

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, self.html, "text/html; charset=utf-8")
        elif path == "/state":
            body = json.dumps(self.state.snapshot(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        elif path == "/events":
            self._sse()
        else:
            self._send(404, b"not found")

    def _sse_send(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.wfile.write(b"data: " + data + b"\n\n")

    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        version, backlog = self.events.take(30)
        try:
            for ev in backlog:
                self._sse_send({"type": "event", "data": ev})
            self.wfile.flush()

            last_sig = None
            last_ping = time.monotonic()
            while True:
                version, new_events = self.events.since(version)
                for ev in new_events:
                    self._sse_send({"type": "event", "data": ev})
                snap = self.state.snapshot()
                sig = json.dumps(snap, sort_keys=True, ensure_ascii=False)
                if sig != last_sig:
                    last_sig = sig
                    self._sse_send({"type": "state", "data": snap})
                now = time.monotonic()
                if now - last_ping > 15:      # 心跳，避免空闲连接被回收
                    self.wfile.write(b": ping\n\n")
                    last_ping = now
                self.wfile.flush()
                time.sleep(0.4)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class PanelServer(ThreadingHTTPServer):
    """Windows 默认的 SO_REUSEADDR 会让第二个实例也能绑定同一端口（请求被抢），
    这里禁掉复用，端口被占用时直接报错。"""
    allow_reuse_address = os.name != "nt"


def serve(log_path: Path, port: int = 8765, replay_first: bool = True,
          jsonl_path=None):
    state = GameState(log_path)
    events = EventLog()

    # 先占端口：被占用时立刻报错，不用等日志回放完
    try:
        server = PanelServer(("127.0.0.1", port), PanelHandler)
    except OSError as e:
        die(f"端口 {port} 无法监听（{e}），换个端口：--port {port + 1}")

    if replay_first and log_path.exists():
        print(f"[serve] 回放历史日志 {log_path} ...", file=sys.stderr)
        replayed = []
        for line in LogTailer(log_path, start_at_end=False).read_all():
            replayed.extend(state.apply(line))
        try:
            state.last_activity = log_path.stat().st_mtime
        except OSError:
            pass
        # 只把最近的关键事件放进事件流，避免历史刷屏
        for ev in replayed[-30:]:
            events.add(ev)
        print(f"[serve] 回放完成：{state.lines} 行 / {len(replayed)} 条事件", file=sys.stderr)

    stop = threading.Event()
    t = threading.Thread(
        target=follow_loop,
        args=(log_path, state, events),
        kwargs=dict(jsonl_path=jsonl_path, stop=stop),
        daemon=True,
    )
    t.start()

    panel_path = Path(__file__).with_name("panel.html")
    PanelHandler.html = panel_path.read_bytes() if panel_path.exists() else b"<h1>panel.html missing</h1>"
    PanelHandler.state = state
    PanelHandler.events = events

    print(f"[serve] 面板已启动: http://127.0.0.1:{port}", file=sys.stderr)
    print(f"[serve] 数据接口: http://127.0.0.1:{port}/state", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[serve] 已停止", file=sys.stderr)
    finally:
        stop.set()
        server.server_close()


# ---------- 自检 ----------
SAMPLE_LINES = [
    '<2026-10-29T13:33:39.898Z> [Trace] @session:      \'11111111-1111-1111-1111-111111111111\'',
    '<2026-10-29T13:34:11.708Z> [Notice] <Legacy login response> [CIG-net] User Login Success - Handle[TestPilot] - Time[371643064] [Team_GameServices][Login]',
    '<2026-10-29T13:34:31.406Z> [Notice] <Join PU> address[35.205.93.155] port[64317] shard[pub_test_1] locationId[-1] [Team_GameServices][GIM][Matchmaking]',
    '<2026-10-29T13:34:31.423Z> [Notice] <Channel Disconnected> cause=30010 reason="Nub destroyed" frame=830 isRemote=0 viewState=eCVS_InGame map="megamap" [Team_Network][Network]',
    '<2026-10-29T13:35:13.524Z> [Notice] <SHUDEvent_OnNotification> Added notification "已进入监管区域: " [0] to queue. New queue size: 1, MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: [] [Team_CoreGameplayFeatures][Missions][Comms]',
    '<2026-10-29T13:35:13.620Z> [Notice] <SHUDEvent_OnNotification> Added notification "正在进入禁火区 - 禁止一切战斗行为: " [1] to queue. New queue size: 2, MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: [] [Team_CoreGameplayFeatures][Missions][Comms]',
    '<2026-10-29T13:35:15.380Z> [Notice] <Local Route Guard - Server Rerouted> [CL][138260] | NULL ENTITY|CSCItemNavigation::PostInitialize::<lambda_1>::operator ()|FinalStop=3 [Team_CGP4][QuantumTravel]',
    '<2026-10-29T13:35:26.332Z> [Notice] <ATC_Reset_VehiclesBeingStoredCleared> ATC \'DRAK_Pitbull_ShipATCDataManager_878203552028\' [878203552028] clearing 0 entries from vehicles-being-stored list on Reset [Team_MissionFeatures][ATC]',
    '<2026-10-29T13:35:37.511Z> [Notice] <SHUDEvent_OnNotification> Added notification "已进入 微科公司 管辖区: " [2] to queue. New queue size: 3, MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: [] [Team_CoreGameplayFeatures][Missions][Comms]',
    '<2026-10-29T13:36:10.000Z> [Notice] <SHUDEvent_OnNotification> Added notification "正在远离禁火区 - 务必当心: " [3] to queue. New queue size: 1, MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: [] [Team_CoreGameplayFeatures][Missions][Comms]',
    '<2026-10-29T13:38:27.812Z> [Notice] <Failed to get starmap route data!> [ItemNavigation][CL][138260] | NOT AUTH | ORIG_m80_908019216565[908019216565]|CSCItemNavigation::GetStarmapRouteSegmentData|No Route loaded! [Team_CGP4][QuantumTravel]',
    '<2026-10-29T13:46:00.000Z> [Notice] <SHUDEvent_OnNotification> Added notification "你已加入 频道 \'Origin M80 : TestPilot\'。',
    '<2026-10-29T13:46:33.326Z> [Notice] <Vehicle Control Flow> CVehicleMovementBase::ClearDriver: Local client node [123456789] releasing control token for \'ORIG_m80_908019216565\' [908019216565] [Team_CGP4][Vehicle]',
    '<2026-10-29T13:50:00.000Z> [Notice] <SHUDEvent_OnNotification> Added notification "你退出了 频道 \'Origin M80 : TestPilot\'。',
    '<2026-10-29T14:00:51.088Z> [SPAM 116][Error] <Particle Emitter Rendered from multiple views!> [EPILEPSY WARNING] Particle emitter \'x\' is being rendered [Team_Graphics]',
    '<2026-10-29T14:18:07.243Z> [Notice] <SystemQuit> CSystem::Quit invoked with - cause=30016, reason=User closed the application, exitCode=0, thread id=132660, main thread id=132660 [Team_Unknown][System]',
]


def run_selftest() -> int:
    import tempfile

    failures: list[str] = []

    def check(cond, label, detail=""):
        if cond:
            print(f"  ok   {label}")
        else:
            print(f"  FAIL {label}  {detail}")
            failures.append(label)

    print("[1] 逐行解析")
    st = GameState()
    all_events = []
    board_snap = None
    for line in SAMPLE_LINES:
        evs = st.apply(line)
        all_events.extend(evs)
        if board_snap is None and any(e["kind"] == "board" for e in evs):
            board_snap = st.snapshot()
    snap = st.snapshot()
    kinds = {e["kind"] for e in all_events}
    check(snap["player"] == "TestPilot", "玩家名", snap["player"])
    check(snap["session"] == "11111111-1111-1111-1111-111111111111", "会话 ID", snap["session"])
    check(snap["shard"] == "pub_test_1", "分片", snap["shard"])
    check(snap["location_id"] == -1, "位置 ID", snap["location_id"])
    check(snap["armistice"] is True, "监管区域", snap["armistice"])
    check(snap["no_fire"] is False, "远离禁火区后解除", snap["no_fire"])
    check(snap["ship"] == "ORIG_m80", "飞船 ID", snap["ship"])
    check(snap["ship_display"] == "M80", "飞船显示名", snap["ship_display"])
    check(snap["ship_name"] == "M80", "飞船中文名", snap["ship_name"])
    check(board_snap is not None and board_snap["in_ship"] is True,
          "进飞船即 in_ship", board_snap and board_snap["in_ship"])
    check(board_snap is not None and board_snap["ship_label"] == "Origin M80",
          "频道里的船名", board_snap and board_snap["ship_label"])
    check(snap["in_ship"] is False, "退出频道后下船", snap["in_ship"])
    check("unboard" in kinds, "下船事件", kinds)
    check(st.last_disconnect_cause == 30010, "断开 cause 记录", st.last_disconnect_cause)
    check(snap["disconnected"] is False, "30010 不判定掉线", snap["disconnected"])
    check(snap["online"] is False, "SystemQuit 后离线", snap["online"])
    check(all(k != "mission" for k in st.counts), "不再有 Mission 关键字虚计数", st.counts)
    check(kinds <= {"session", "login", "join", "zone", "board", "unboard", "quit"},
          "事件种类收敛", kinds)
    check(len(all_events) <= 12, "15 行样例不刷屏", len(all_events))

    print("[2] 半行 / UTF-8 截断")
    tmpdir = Path(tempfile.mkdtemp(prefix="logwatch-selftest-"))
    log = tmpdir / "Game.log"
    log.write_bytes(b"")
    tailer = LogTailer(log, start_at_end=False)
    region_line = next(l for l in SAMPLE_LINES if "微科公司" in l)
    raw = region_line.encode("utf-8") + b"\n"
    cut = raw.index("微科".encode("utf-8")) + 1      # 切在多字节汉字中间
    with log.open("ab") as f:
        f.write(raw[:cut])
    check(tailer.read_lines() == [], "半行不解析", "应返回空")
    with log.open("ab") as f:
        f.write(raw[cut:])
    lines = tailer.read_lines()
    check(len(lines) == 1 and "微科公司" in lines[0], "补齐后正确解码", lines)

    print("[3] 追加 / 截断")
    with log.open("ab") as f:
        f.write(SAMPLE_LINES[3].encode("utf-8") + b"\n")
    check(len(tailer.read_lines()) == 1, "追加一行")
    log.write_bytes(b"")
    check(tailer.read_lines() == [], "清空后不吐旧行")
    with log.open("ab") as f:
        f.write(SAMPLE_LINES[1].encode("utf-8") + b"\n")
    check(len(tailer.read_lines()) == 1, "重写后继续读")

    print("[4] 真实日志回放（存在时）")
    real = find_existing_log()
    if real and real.exists():
        rst = replay(real)
        rsnap = rst.snapshot()
        if rsnap["lines"] < 500:
            # 游戏刚启动时日志只有几十行，这些断言无从谈起
            print(f"  skip 日志刚开始（{rsnap['lines']} 行）")
        else:
            check(rsnap["lines"] > 1000, "解析全部行", rsnap["lines"])
            check(rsnap["events"] < rsnap["lines"] / 2,
                  "事件数远少于行数（不刷屏）", f'{rsnap["events"]} / {rsnap["lines"]}')
            check(rsnap["player"] is not None, "识别玩家", rsnap["player"])
            # 陈旧日志必须判离线；活跃日志不强制（刚退出时 mtime 也是新的）
            stale = time.time() - real.stat().st_mtime > ONLINE_TTL
            check(rsnap["online"] is False if stale else isinstance(rsnap["online"], bool),
                  "在线判定", f"stale={stale} online={rsnap['online']}")
            check(isinstance(rsnap["in_ship"], bool) and isinstance(rsnap["no_fire"], bool),
                  "新字段类型正确", (rsnap["in_ship"], rsnap["no_fire"]))
    else:
        print(f"  skip 真实日志不在 {real}")

    for p in tmpdir.iterdir():
        try:
            p.unlink()
        except OSError:
            pass
    try:
        tmpdir.rmdir()
    except OSError:
        pass

    print()
    if failures:
        print(f"自检失败 {len(failures)} 项：{failures}")
        return 1
    print("自检全部通过。")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Star Citizen Game.log 采集器 + Web 面板",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  python logwatch.py --serve\n"
               "  python logwatch.py --replay \"C:\\...\\LIVE\\Game.log\"\n",
    )
    ap.add_argument("--replay", metavar="LOG", help="回放历史日志并打印状态摘要")
    ap.add_argument("--follow", metavar="LOG", help="实时监听日志（输出 JSON 事件行）")
    ap.add_argument("--serve", action="store_true", help="启动 Web 面板")
    ap.add_argument("--log", metavar="LOG", help="日志路径（serve/follow 用，省略则自动探测）")
    ap.add_argument("--port", type=int, default=8765, help="面板端口（默认 8765）")
    ap.add_argument("--no-replay-first", action="store_false", dest="replay_first",
                    help="serve 时不回放历史日志")
    ap.add_argument("--jsonl", metavar="FILE", help="状态快照追加写入 JSONL")
    ap.add_argument("--selftest", action="store_true", help="运行内置解析自检")
    args = ap.parse_args()

    # Windows 控制台默认 GBK，中文输出会炸，统一切 UTF-8
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass

    if args.selftest:
        raise SystemExit(run_selftest())

    if args.serve:
        log_path = resolve_log(args.log or args.follow)
        serve(
            log_path,
            args.port,
            args.replay_first,
            Path(args.jsonl) if args.jsonl else None,
        )
    elif args.replay:
        log_path = resolve_log(args.replay)
        replay(log_path).summary()
    elif args.follow:
        log_path = resolve_log(args.follow)
        follow_loop(
            log_path,
            GameState(log_path),
            EventLog(),
            Path(args.jsonl) if args.jsonl else None,
        )
    else:
        ap.print_help()
        raise SystemExit(1)


if __name__ == "__main__":
    main()
