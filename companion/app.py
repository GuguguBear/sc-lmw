# Local place watcher for SC LMW.
# Read companion/README.md before running this. The whole behavior is in this
# file, desk.py, and telemetry.py. It tails one Game.log that you name, on this
# computer only, and can also read the game's telemetry on 127.0.0.1:2942 when
# you turn that on and paste the passphrase. It posts the place to the room you
# confirm. It does not attach to the game, read memory, sniff packets, press
# keys, or change game files.
#
#   Double-click Starfix.exe
#   or: python companion/app.py
#   A window opens. The browser stays closed.
#   127.0.0.1:8780 stays up only so the star map can hand over the room.

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import desk
import history
import telemetry
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

def frozen():
    return bool(getattr(sys, "frozen", False))


def packaged_app():
    # A Microsoft Store package cannot write beside the exe, and it must not
    # download a replacement from GitHub. Unpackaged builds keep both.
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentPackageFullName.argtypes = [ctypes.POINTER(ctypes.c_uint), ctypes.c_wchar_p]
        kernel.GetCurrentPackageFullName.restype = ctypes.c_ulong
        size = ctypes.c_uint(0)
        code = int(kernel.GetCurrentPackageFullName(ctypes.byref(size), None))
    except (AttributeError, OSError, ValueError):
        code = 15700
    if code == 122:
        return True
    exe = str(Path(sys.executable).resolve()) if frozen() else ""
    return "\\WindowsApps\\" in exe


def choose_data_dir(packaged, program_dir, local_app_data):
    if packaged:
        return Path(local_app_data) / "Starfix"
    return Path(program_dir)


def data_root():
    if packaged_app():
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = choose_data_dir(True, "", local)
        path.mkdir(parents=True, exist_ok=True)
        return path
    if frozen():
        return choose_data_dir(False, Path(sys.executable).resolve().parent, "")
    return choose_data_dir(False, Path(__file__).resolve().parent, "")


BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
DATA = data_root()
ROOT = BUNDLE if frozen() else BUNDLE.parent
RELEASE_API = "https://api.github.com/repos/GuguguBear/sc-lmw/releases/latest"
RELEASE_PAGE = "https://github.com/GuguguBear/sc-lmw/releases"
RELEASE_EXE = "https://github.com/GuguguBear/sc-lmw/releases/download/"


def read_version():
    # companion/VERSION is the number published as the starfix-1.2.3 release.
    for path in (BUNDLE / "VERSION", Path(__file__).resolve().parent / "VERSION"):
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if re.fullmatch(r"\d+\.\d+\.\d+", text):
            return text
    return "0.0.0"


VERSION = read_version()


def version_tuple(text):
    match = re.fullmatch(r"(?:starfix-)?(\d+)\.(\d+)\.(\d+)", str(text or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())
CONFIG = DATA / "config.json"
history.open_store(DATA / "history.jsonl")
HOST = "127.0.0.1"
PORT = 8780
# The star map calls this port from a live site or from a page on this
# computer. Any other website must not read the log path or change the room.
LIVE_ORIGINS = (
    "https://gugugubear.pythonanywhere.com",
    "https://sclmw.cltbbs.com",
)
DEFAULT_API = "https://sclmw.cltbbs.com"
# Earlier builds filled this in. A saved copy of it is the old default, not a
# choice the user typed, so the next start switches it to DEFAULT_API.
OLD_APIS = (
    "https://gugugubear.pythonanywhere.com",
    "http://127.0.0.1:8770",
    "http://localhost:8770",
)

TRANS = re.compile(
    r"Transitioning from zone (?P<from_zone>[\w.-]+) in (?P<from_system>[\w.-]+) "
    r"to zone (?P<to_zone>[\w.-]+) in (?P<to_system>[\w.-]+)",
    re.I,
)
CODE = re.compile(r"\b((?:RR|Stanton|Pyro|Nyx|Terra)[A-Za-z0-9_]{2,80})\b")
HINT = re.compile(r"zone|location|quantum|jump", re.I)
GEAR_RE = re.compile(
    r"Attachment\[[^,]+,\s*([A-Za-z0-9_]+),\s*[^\]]+\]\s+Status\[[^\]]+\]\s+Port\[(Armor_[A-Za-z0-9_]+)\]"
)
SHIP_RE = re.compile(
    r"\b((?:AEGS|ANVL|CRUS|MISC|ORIG|RSI|DRAK|BANU|XIAN|TMBL|GRIN|KRIG|CNOU|ESPR|GAMA|VNCL|MRAI)(?:_[A-Za-z][A-Za-z0-9]*)+)_\d{6,}"
)
SELECT_RE = re.compile(r"selected point LOC_RR_S([1-4])_L(\d)\b", re.I)
START_RE = re.compile(r"Projected Start Location is .*?\b(HUR|CRU|ARC|MIC)\s+L(\d)\b", re.I)
ARRIVE_RE = re.compile(r"arrived at final destination", re.I)
# The host id sits on the zone-load line. Startup labels such as shard1 or
# local_shard are this computer's session, not the shared game server.
HOST_RE = re.compile(
    r"\|\s*(?P<host>[A-Za-z0-9_.-]+)\s*\[(?P<host_id>\d{1,20})\]\s*\|\s*Transitioning\b",
    re.I,
)
# Matchmaking writes the shared server on the join line. local_shard is not that.
SHARD_RE = re.compile(
    r"<Join PU>.*?shard\[(?P<shard>pub_[A-Za-z0-9_]{4,64})\]",
    re.I,
)
MAKER_NAME = {
    "AEGS": "Aegis", "ANVL": "Anvil", "CRUS": "Crusader", "MISC": "MISC",
    "ORIG": "Origin", "RSI": "RSI", "DRAK": "Drake", "BANU": "Banu",
    "XIAN": "Aopoa", "TMBL": "Tumbril", "GRIN": "Greycat", "KRIG": "Kruger",
    "CNOU": "Consolidated", "ESPR": "Esperia", "GAMA": "Gatac",
    "VNCL": "Vanduul", "MRAI": "Mirai",
}
BODY_N = {"HUR": "1", "CRU": "2", "ARC": "3", "MIC": "4"}
PORT_ORDER = (
    "Armor_Undersuit", "Armor_Helmet", "Armor_Torso", "Armor_Arms",
    "Armor_Legs", "Armor_Backpack",
)
WORN = {}
WORN_CLS = {}
SHIP = ""
DEST = None
SERVER = ""
SERVER_KIND = ""
TRAVEL = None
LAST_SIG = ""
ARM = None
WATCH = None
CONTRACTS = {}
TRACK = ""
BOARD = None
CRIME = None
FPS = None
CRASH = ""
KILLS = 0
WRECKS = 0
DOWN = ""
NICK = ""
ZERO_MID = "00000000-0000-0000-0000-000000000000"
CHANNEL_RE = re.compile(r"你已加入\s*频道\s*'(?P<label>[^']+)'")
CHANNEL_LEAVE_RE = re.compile(r"你退出了?\s*频道\s*'(?P<label>[^']+)'")
RELEASE_RE = re.compile(r"releasing control token for '(?P<ship>[A-Za-z0-9_]+)_\d+'")
INV_RE = re.compile(r"RequestLocationInventory>.*?Location\[(?P<code>[A-Za-z0-9_]+)\]")
SHARD_UPDATE_RE = re.compile(r"New Shard Id:\s*(?P<shard>\S+)")
NICK_RE = re.compile(r'nickname="([^"]+)"')
FPS_RE = re.compile(r"CPU \(WholeFrame\)\s+:\s+([\d.]+) FPS")
KILL_RE = re.compile(r"CActor::Kill: '([^']+)' \[\d+\] in zone '[^']*' killed by '([^']+)'")
WRECK_RE = re.compile(r"advanced from destroy level \d to (?P<to>\d) caused by '([^']+)'")
ID_SUFFIX = re.compile(r"_\d{9,}$")
NOTE_ADD_RE = re.compile(
    r'Added notification "(?P<text>[^"]*)".*?MissionId: \[(?P<mid>[0-9a-f-]{36})\]',
    re.I,
)
END_CARD_RE = re.compile(
    r"MissionId\[(?P<mid>[0-9a-f-]{36})\].*?CompletionType\[(?P<end>Complete|Fail|Abandon)\]",
    re.I,
)

LOCK = threading.Lock()
STOP = threading.Event()
QUIT = threading.Event()
STATUS_LOCK = threading.Lock()
THREAD = None


def default_log():
    candidates = [
        Path(r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\Game.log"),
        Path(r"D:\Program Files\Roberts Space Industries\StarCitizen\LIVE\Game.log"),
        Path(r"D:\Roberts Space Industries\StarCitizen\LIVE\Game.log"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return str(candidates[0])


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def load_config():
    cfg = {
        "apiBase": DEFAULT_API,
        "room": "",
        "token": "",
        "logPath": default_log(),
        "theme": "compact",
        "lang": "",
        "telemetry": "",
        "telemetryPass": "",
    }
    existed = CONFIG.is_file()
    if existed:
        try:
            saved = json.loads(CONFIG.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: saved[k] for k in cfg if k in saved and isinstance(saved[k], str)})
        except (OSError, json.JSONDecodeError):
            existed = False
    base = str(cfg.get("apiBase") or "").strip().rstrip("/")
    if not base or base in OLD_APIS:
        cfg["apiBase"] = DEFAULT_API
        if existed and base in OLD_APIS:
            save_config(cfg)
    return cfg


STATE = {
    "running": False,
    "place": None,
    "sentAt": "",
    "error": "",
    "status": "stopped",
    "offset": 0,
}
LOG_SIZE = {"n": None}
LOG_PLACE = {"p": None}
PENDING = None
CFG = load_config()
TEL = {
    "status": "off",
    "live": False,
    "place": None,
    "arm": None,
    "crime": None,
    "track": None,
    "ship": "",
    "travel": None,
    "travel_own": False,
    "fps": None,
    "server": "",
    "down": None,
    "vitals": {},
}
TEL_MEM = {"rev": None, "title": "", "travel_own": False}
TEL_POST = {"at": 0.0, "fast": None}
TEL_GEN = 0
PUBLISH = threading.Lock()


def system_of(code, named=""):
    if named:
        low = named.lower()
        if low in ("stanton", "pyro", "nyx"):
            return named[:1].upper() + named[1:].lower()
    c = (code or "").lower()
    if c.startswith("pyro") or re.match(r"rr_p\d", c):
        return "Pyro"
    if c.startswith("nyx"):
        return "Nyx"
    if c.startswith("stanton") or re.match(r"rr_(hur|cru|arc|mic)", c):
        return "Stanton"
    return ""


def pretty_ship(code):
    parts = code.split("_")
    if "SCItem" in parts:
        parts = parts[: parts.index("SCItem")]
    maker = MAKER_NAME.get(parts[0], parts[0])
    rest = parts[1:]
    if rest and len(rest[-1]) == 1:
        body = " ".join(rest[:-1]) + "-" + rest[-1]
    else:
        body = " ".join(rest)
    return (maker + " " + body).strip()


def pretty_item(code):
    parts = code.split("_")
    while parts and parts[-1].isdigit():
        parts.pop()
    maker = MAKER_NAME.get(parts[0].upper(), parts[0].upper()) if parts else ""
    rest = " ".join(part.capitalize() for part in parts[1:])
    return (maker + " " + rest).strip()


def tidy_place(place):
    if not place:
        return place
    found = re.fullmatch(r"RR_(HUR|CRU|ARC|MIC)_L(\d)", place.get("code") or "", re.I)
    if not found:
        return place
    out = dict(place)
    out["code"] = "RR_%s_L%s" % (found.group(1).upper(), found.group(2))
    out["location"] = "%s-L%s" % (found.group(1).upper(), found.group(2))
    out["system"] = out.get("system") or "Stanton"
    return out


def contract_title(text):
    raw = (text or "").strip().rstrip(":：").strip()
    for prefix in ("已接受合约", "合约完成", "合约失败", "任务撤销", "新任务", "合约共享"):
        if raw.startswith(prefix):
            rest = raw[len(prefix):].lstrip(":：").strip().rstrip(":：").strip()
            return prefix, rest[:80]
    return "", raw[:80]


def drop_contract(mid):
    global TRACK
    if not mid or mid == ZERO_MID:
        return
    CONTRACTS.pop(mid, None)
    if TRACK == mid:
        TRACK = ""


def ship_label(raw):
    return (raw or "").split(" : ")[0].strip()[:80]


def note_ship(text):
    global SHIP, BOARD
    joined = CHANNEL_RE.search(text or "")
    if joined:
        raw = joined.group("label")
        if " : " not in raw:
            return
        label = ship_label(raw)
        if label:
            SHIP = label
            BOARD = True
        return
    left = CHANNEL_LEAVE_RE.search(text or "")
    if left:
        raw = left.group("label")
        if " : " not in raw:
            return
        label = ship_label(raw)
        if not SHIP or label == SHIP:
            BOARD = False
        return
    released = RELEASE_RE.search(text or "")
    if released and BOARD is not True:
        SHIP = pretty_ship(released.group("ship"))


def note_feed(text):
    global CRIME, FPS, CRASH, KILLS, WRECKS, DOWN, NICK
    raw = text or ""
    named = NICK_RE.search(raw)
    if named:
        NICK = named.group(1)
    if "Added notification" in raw:
        found = NOTE_ADD_RE.search(raw)
        title = (found.group("text") if found else "")[:80]
        if title and ("犯罪等级" in title or "CrimeStat" in title):
            digit = re.search(r"(\d)", title)
            CRIME = int(digit.group(1)) if digit else min(5, (CRIME or 0) + 1)
        if title and ("犯罪等级已清除" in title or "CrimeStat Cleared" in title):
            CRIME = 0
        if "医疗床" in title or "Medical Bed" in title:
            DOWN = ""
    fps = FPS_RE.search(raw)
    if fps:
        value = int(float(fps.group(1)))
        if 1 <= value <= 1000:
            FPS = value
    if "Is GPU crash: Yes" in raw:
        CRASH = "gpu"
    elif "Is Timeout: Yes" in raw:
        CRASH = "freeze"
    elif "Is out of system memory: Yes" in raw:
        CRASH = "ram"
    elif "Is out of video memory: Yes" in raw:
        CRASH = "vram"
    elif "Exception ACCESS_VIOLATION" in raw:
        CRASH = "fault"
    if "CSCActorCorpseUtils" in raw:
        DOWN = "down"
    killed = KILL_RE.search(raw)
    if killed and NICK:
        victim, killer = killed.group(1), killed.group(2)
        if killer == NICK and victim != NICK:
            KILLS += 1
        elif victim == NICK and killer != NICK:
            npc = bool(ID_SUFFIX.search(killer) or killer.startswith("PU_") or "NPC" in killer or "_AI_" in killer)
            DOWN = "npc" if npc else "player"
    wrecked = WRECK_RE.search(raw) if "<Vehicle Destruction>" in raw else None
    if wrecked and NICK and wrecked.group("to") == "2" and wrecked.group(2) == NICK:
        WRECKS += 1


def note_card(text):
    global ARM, WATCH, TRACK
    note_ship(text)
    note_feed(text)
    if "Added notification" in text:
        if "正在远离禁火区" in text:
            ARM = False
        elif "正在进入禁火区" in text:
            ARM = True
        if "离开监管区域" in text:
            WATCH = False
        elif "进入监管区域" in text:
            WATCH = True
        found = NOTE_ADD_RE.search(text)
        if found:
            prefix, title = contract_title(found.group("text"))
            mid = found.group("mid").lower()
            if mid and mid != ZERO_MID and prefix == "已接受合约" and title:
                CONTRACTS[mid] = title
                while len(CONTRACTS) > 12:
                    CONTRACTS.pop(next(iter(CONTRACTS)))
            elif prefix in ("合约完成", "合约失败", "任务撤销"):
                drop_contract(mid)
            elif prefix == "新任务" and mid and mid != ZERO_MID:
                TRACK = mid
    if "EndMission" in text or "Ending mission" in text:
        found = END_CARD_RE.search(text)
        if found:
            drop_contract(found.group("mid").lower())


def tel_copy():
    with LOCK:
        if not TEL.get("live"):
            return None
        return {
            "live": True,
            "place": TEL.get("place"),
            "arm": TEL.get("arm"),
            "crime": TEL.get("crime"),
            "track": TEL.get("track"),
            "ship": TEL.get("ship") or "",
            "travel_own": bool(TEL.get("travel_own")),
            "travel": TEL.get("travel"),
            "fps": TEL.get("fps"),
            "server": TEL.get("server") or "",
            "down": TEL.get("down"),
            "vitals": dict(TEL.get("vitals") or {}),
        }


CARD_NUMS = (
    ("hp", 0, 100), ("o2", 0, 100), ("spd", 0, 100000), ("alt", -10000, 10000000),
    ("hdg", 0, 359), ("fuel", 0, 100), ("qfuel", 0, 100), ("shd", 0, 100),
    ("hung", 0, 100), ("thirst", 0, 100), ("temp", -50, 80), ("hr", 0, 300),
    ("grav", 0, 2000), ("press", 0, 1000), ("intox", 0, 3), ("etemp", -200, 400),
    ("rad", 0, 100000), ("done", 0, 99), ("ctot", 0, 99), ("until", 1, 10**15),
    ("vhp", 0, 100), ("sf", 0, 100), ("sb", 0, 100), ("sl", 0, 100), ("sr", 0, 100),
    ("gf", 0, 500), ("ralt", -10000, 10000000), ("vs", -10000, 10000), ("boost", 0, 100),
    ("dens", 0, 100000), ("flare", 0, 999), ("noise", 0, 999), ("ready", 0, 64),
    ("guns_n", 0, 64), ("ping", 0, 5000), ("loss", 0, 100), ("sfps", 1, 1000),
    ("vram", 0, 100000), ("vbud", 0, 100000), ("spool", 0, 100), ("cal", 0, 100),
    ("eta", 0, 86400), ("left", 0, 10**12),
)
CARD_TEXT = (
    "law", "guns", "obj", "loco", "role", "seat", "mode", "giver", "maker", "vtype",
    "doors", "warn", "gear", "vtol", "fly", "pwr", "mm", "preset", "gs", "gmode",
    "shardn", "qt",
)
CARD_FLAG = ("air", "gnd", "lights", "booston", "pause", "nv", "dead")


def card_payload(tel=None):
    card = {}
    use = bool(tel and tel.get("live"))
    arm = tel.get("arm") if use and isinstance(tel.get("arm"), bool) else ARM
    if arm is True or arm is False:
        card["arm"] = arm
    if WATCH is True or WATCH is False:
        card["watch"] = WATCH
    names = []
    for title in CONTRACTS.values():
        if title and title not in names:
            names.append(title)
        if len(names) == 8:
            break
    if names:
        card["contracts"] = names
    if use and tel.get("track") is not None:
        tracked = tel.get("track") or ""
    else:
        tracked = CONTRACTS.get(TRACK) or ""
    if tracked:
        card["track"] = tracked
    board = BOARD
    if use and (tel.get("vitals") or {}).get("loco") in ("foot", "eva", "seat"):
        board = (tel.get("vitals") or {}).get("loco") == "seat"
    if board is True or board is False:
        card["board"] = board
    crime = CRIME
    if use and isinstance(tel.get("crime"), int) and 0 <= tel.get("crime") <= 5:
        crime = tel.get("crime")
    if isinstance(crime, int):
        card["crime"] = crime
    fps = FPS
    if use and isinstance(tel.get("fps"), int) and 1 <= tel.get("fps") <= 1000:
        fps = tel.get("fps")
    if isinstance(fps, int):
        card["fps"] = fps
    if CRASH:
        card["crash"] = CRASH
    if KILLS:
        card["kills"] = KILLS
    if WRECKS:
        card["wrecks"] = WRECKS
    down = DOWN
    if use and tel.get("down") is not None:
        down = tel.get("down") or ""
    if down:
        card["down"] = down
    vitals = tel.get("vitals") if use and isinstance(tel.get("vitals"), dict) else {}
    for key, lo, hi in CARD_NUMS:
        num = vitals.get(key)
        if isinstance(num, int) and not isinstance(num, bool) and lo <= num <= hi:
            card[key] = num
    for key in CARD_TEXT:
        text = str(vitals.get(key) or "").strip()[:80]
        if text:
            card[key] = text
    for key in CARD_FLAG:
        if isinstance(vitals.get(key), bool):
            card[key] = vitals[key]
    return card or None


def named_place(start):
    start = (start or "").strip()
    if not start:
        return None
    code, label = history.code_in_text(start)
    if code:
        return tidy_place({"code": code, "location": label or code, "system": "Stanton"})
    return {"code": "", "location": start[:80], "system": ""}


def lagrange_place(body, lag):
    if body in BODY_N:
        num = BODY_N[body]
        name = body
    else:
        num = str(body)
        name = {v: k for k, v in BODY_N.items()}.get(num, "")
    if not name:
        return None
    code = "RR_%s_L%s" % (name, lag)
    return {"code": code, "location": "%s-L%s" % (name, lag), "system": "Stanton"}


def gear_list():
    def row(key):
        item = {"port": key, "name": WORN[key]}
        cls = WORN_CLS.get(key) or ""
        if cls:
            item["cls"] = cls
        return item

    ordered = [row(key) for key in PORT_ORDER if key in WORN]
    ordered.extend(row(key) for key in WORN if key not in PORT_ORDER)
    return ordered[:12]


def host_of(line):
    found = HOST_RE.search(line or "")
    if not found:
        return ""
    return found.group("host_id")


def note_server(line):
    global SERVER, SERVER_KIND
    moved = SHARD_UPDATE_RE.search(line or "")
    if moved:
        SERVER = moved.group("shard").rstrip(".")
        SERVER_KIND = "shard"
        return
    found = SHARD_RE.search(line or "")
    if found:
        SERVER = found.group("shard")
        SERVER_KIND = "shard"
        return
    if SERVER_KIND == "shard":
        return
    host = host_of(line)
    if host:
        SERVER = host
        SERVER_KIND = "host"


def aim_travel(place):
    if not place:
        return None
    label = place.get("location") or ""
    raw = place.get("code") or ""
    if not label and not raw:
        return None
    return {"mode": "aim", "from": "", "to": label or raw, "to_raw": raw}


def jump_travel(found):
    start = (found.group(1) or "").strip()[:80]
    token = (found.group(2) or "").strip(".,)")
    dest, _kind, code = history.destination(token)
    label = dest or ""
    raw = code or ""
    if label.isdigit() or raw.isdigit():
        return None
    if not label and not raw:
        return None
    return {"mode": "jump", "from": start, "to": label or raw, "to_raw": raw}


def snapshot(place):
    tel = tel_copy()
    if tel and tel.get("place"):
        place = tel["place"]
    ship = (tel.get("ship") if tel else "") or SHIP
    if tel and tel.get("travel_own"):
        travel = dict(tel["travel"]) if tel.get("travel") else None
    else:
        travel = dict(TRAVEL) if TRAVEL else None
    server = (tel.get("server") if tel else "") or SERVER
    out = {
        "code": (place or {}).get("code") or "",
        "location": (place or {}).get("location") or "",
        "system": (place or {}).get("system") or "",
        "ship": ship,
        "gear": gear_list(),
        "travel": travel,
    }
    if server:
        out["server"] = server
    card = card_payload(tel)
    if card:
        out["card"] = card
    return out


def signature(payload):
    return json.dumps(
        [
            payload.get("code"),
            payload.get("location"),
            payload.get("system"),
            payload.get("ship"),
            payload.get("gear"),
            payload.get("server"),
            payload.get("travel"),
            payload.get("card"),
        ],
        ensure_ascii=False,
        sort_keys=True,
    )


def ingest(line):
    global SHIP, DEST, TRAVEL
    text = line or ""
    note_card(text)
    note_server(text)
    place = tidy_place(parse_line(text))
    if TRANS.search(text):
        TRAVEL = None
    for cls, port in GEAR_RE.findall(text):
        WORN[port] = pretty_item(cls)
        WORN_CLS[port] = cls
    stock = INV_RE.search(text)
    if stock and re.match(r"^(RR_|Stanton|Pyro|Nyx)", stock.group("code"), re.I):
        coded = tidy_place({
            "code": stock.group("code"),
            "location": stock.group("code"),
            "system": system_of(stock.group("code")),
        })
        if not place or not place.get("code"):
            place = coded
    if BOARD is not True and "CSCItemNavigation::" in text and ("OnPlayer" in text or "OnQuantumDriveArrived" in text):
        found = SHIP_RE.search(text)
        if found:
            SHIP = pretty_ship(found.group(1))
    selected = SELECT_RE.search(text)
    if selected:
        DEST = lagrange_place(selected.group(1), selected.group(2))
        aimed = aim_travel(DEST)
        if aimed:
            TRAVEL = aimed
    started = START_RE.search(text)
    if started:
        place = lagrange_place(started.group(1).upper(), started.group(2))
    jumped = history.JUMP_RE.search(text)
    if jumped:
        nxt = jump_travel(jumped)
        if nxt:
            TRAVEL = nxt
        named = named_place(jumped.group(1))
        if named and named.get("code"):
            place = named
        elif named and not (place and place.get("code")):
            place = named
    if ARRIVE_RE.search(text) and DEST:
        place = DEST
        TRAVEL = None
    return place


def parse_line(line):
    text = line or ""
    found = TRANS.search(text)
    host = host_of(text)
    if found:
        code = found.group("to_zone")
        system = system_of(code, found.group("to_system"))
        out = {"code": code, "location": code, "system": system}
        if host:
            out["server"] = host
        return out
    if not HINT.search(text):
        return None
    codes = CODE.findall(text)
    if not codes:
        return None
    code = codes[-1]
    out = {"code": code, "location": code, "system": system_of(code)}
    if host:
        out["server"] = host
    return out


def log_kind(path):
    if not path:
        return "missing"
    file = Path(path)
    try:
        if not file.is_file():
            return "missing"
        if file.stat().st_size <= 0:
            return "empty"
    except OSError:
        return "missing"
    return "ok"


def public_state():
    with LOCK:
        place = STATE["place"]
        log_path = CFG["logPath"]
        kind = log_kind(log_path)
        return {
            "apiBase": CFG["apiBase"],
            "room": CFG["room"],
            "tokenSet": bool(CFG["token"]),
            "logPath": log_path,
            "logExists": kind != "missing",
            "logKind": kind,
            "theme": CFG["theme"],
            "telemetryOn": CFG.get("telemetry") == "1",
            "telemetryStatus": TEL.get("status") or "off",
            "pendingRoom": PENDING["room"] if PENDING else "",
            "running": STATE["running"],
            "status": STATE["status"],
            "error": STATE["error"],
            "sentAt": STATE["sentAt"],
            "place": place,
        }


def apply_settings(body):
    theme = body.get("theme") if body.get("theme") in ("classic", "compact", "practical", "chassis", "scifi") else CFG["theme"]
    api = str(body.get("apiBase") or CFG["apiBase"]).strip().rstrip("/")
    if not api.startswith(("http://", "https://")):
        api = CFG["apiBase"]
    room = str(body.get("room") or "").strip().upper()
    token = str(body.get("token") or "").strip()
    with LOCK:
        CFG["apiBase"] = api
        if room:
            CFG["room"] = room
        if token:
            CFG["token"] = token
        if body.get("logPath"):
            CFG["logPath"] = str(body.get("logPath")).strip()
        CFG["theme"] = theme
        save_config(CFG)


def file_grew(prev, size):
    # The first look only remembers the length. A longer file means the game wrote again.
    return prev is not None and size > prev


def post_status(starfix, game, timeout=3):
    with STATUS_LOCK:
        if starfix and QUIT.is_set():
            return
        room = CFG["room"]
        token = CFG["token"]
        if not room or not token:
            return
        raw = json.dumps({"starfix": bool(starfix), "game": bool(game)}).encode("utf-8")
        url = CFG["apiBase"] + "/api/rooms/" + quote(room) + "/presence"
        req = urllib.request.Request(
            url,
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
                "User-Agent": "sc-lmw-companion",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()


def log_grew():
    with LOCK:
        running = bool(STATE.get("running"))
        path = Path(CFG.get("logPath") or "")
    if not running or not path.is_file():
        with LOCK:
            LOG_SIZE["n"] = None
        return False
    size = path.stat().st_size
    with LOCK:
        prev = LOG_SIZE["n"]
        LOG_SIZE["n"] = size
    return file_grew(prev, size)


def beat_loop():
    while not QUIT.is_set():
        try:
            if CFG.get("room") and CFG.get("token"):
                with LOCK:
                    live = bool(TEL.get("live"))
                    known = "play" in TEL
                    play = bool(TEL.get("play"))
                # log_grew takes LOCK itself. Calling it while this thread
                # already holds LOCK deadlocks the window on the next public_state.
                if live and known:
                    playing = play
                else:
                    playing = log_grew() or live
                post_status(True, playing)
        except Exception:
            pass
        if QUIT.wait(30):
            break


def leave_room():
    QUIT.set()
    try:
        post_status(False, False, timeout=2)
    except Exception:
        pass


def post_place(place, game=False):
    with STATUS_LOCK:
        if QUIT.is_set():
            return
        room = CFG["room"]
        token = CFG["token"]
        if not room or not token:
            raise RuntimeError("先在星图里点「连到这台电脑」，再回到这里确认")
        url = CFG["apiBase"] + "/api/rooms/" + quote(room) + "/presence"
        body = dict(place)
        body["starfix"] = True
        body["game"] = bool(game)
        raw = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
                "User-Agent": "sc-lmw-companion",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read()
    with LOCK:
        STATE["place"] = place
        STATE["sentAt"] = time.strftime("%H:%M:%S")
        STATE["error"] = ""
        STATE["status"] = "sent " + (place.get("code") or place.get("location") or "card")


def worth_sending(payload):
    return bool(payload.get("code") or payload.get("location") or payload.get("card"))


def tel_fast(payload):
    card = payload.get("card") or {}
    return (
        payload.get("code"),
        payload.get("location"),
        payload.get("system"),
        payload.get("ship"),
        payload.get("travel"),
        card.get("arm"),
        card.get("watch"),
        card.get("crime"),
        card.get("track"),
        card.get("board"),
        card.get("down"),
        card.get("law"),
        card.get("obj"),
        card.get("guns"),
        card.get("contracts"),
    )


def tel_room_due(payload):
    fast = tel_fast(payload)
    now = time.time()
    if fast != TEL_POST["fast"] or now - TEL_POST["at"] >= 1.0:
        TEL_POST["fast"] = fast
        TEL_POST["at"] = now
        return True
    return False


def emit(place, send, hold=False):
    global LAST_SIG
    with PUBLISH:
        with LOCK:
            remembered = LOG_PLACE.get("p") or {}
        if place and (place.get("code") or place.get("location")):
            base = place
        elif remembered.get("code") or remembered.get("location"):
            base = remembered
        else:
            base = None
        payload = snapshot(base or {})
        if not worth_sending(payload):
            if not send:
                with LOCK:
                    STATE["place"] = payload
            return None
        sig = signature(payload)
        with LOCK:
            STATE["place"] = payload
        if sig == LAST_SIG:
            return payload
        if send and hold and not tel_room_due(payload):
            return payload
        LAST_SIG = sig
        if send:
            playing = True
            with LOCK:
                if TEL.get("live") and "play" in TEL:
                    playing = bool(TEL.get("play"))
            post_place(payload, playing)
        else:
            with LOCK:
                STATE["error"] = ""
        return payload


def consider(line, send):
    history.note(line)
    place = ingest(line)
    if place and (place.get("code") or place.get("location")):
        with LOCK:
            LOG_PLACE["p"] = place
        return emit(place, send)
    return emit(None, send)


def scan_tail():
    path = Path(CFG["logPath"])
    if not path.is_file():
        with LOCK:
            STATE["error"] = "找不到这份日志"
            STATE["status"] = "no log"
        return None
    data = path.read_bytes()
    text = data[-8_000_000:].decode("utf-8", "replace")
    found = None
    for line in text.splitlines():
        place = ingest(line)
        if place and (place.get("code") or place.get("location")):
            found = place
    with LOCK:
        LOG_PLACE["p"] = found
        STATE["offset"] = path.stat().st_size
    payload = emit(found, False) or {}
    with LOCK:
        mark = payload.get("code") or payload.get("location")
        if mark:
            STATE["error"] = ""
            STATE["status"] = "seen " + mark
        elif payload.get("card"):
            STATE["error"] = ""
            STATE["status"] = "seen card"
        else:
            STATE["status"] = "no place in the recent log"
    return payload if worth_sending(payload) else None


def watch():
    history.backfill(CFG["logPath"])
    while not STOP.is_set():
        path = Path(CFG["logPath"])
        if not path.is_file():
            with LOCK:
                STATE["error"] = "找不到这份日志"
                STATE["status"] = "waiting for log"
            STOP.wait(2)
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(STATE["offset"] or path.stat().st_size)
                with LOCK:
                    STATE["offset"] = handle.tell()
                    STATE["status"] = "watching"
                    STATE["error"] = ""
                while not STOP.is_set():
                    line = handle.readline()
                    if not line:
                        if path.stat().st_size < handle.tell():
                            history.LIVE["saw_legacy"] = ""
                            break
                        STOP.wait(1)
                        continue
                    with LOCK:
                        STATE["offset"] = handle.tell()
                    try:
                        consider(line, True)
                    except Exception as exc:
                        with LOCK:
                            STATE["error"] = str(exc)[:180]
                            STATE["status"] = "send failed"
        except OSError as exc:
            with LOCK:
                STATE["error"] = str(exc)[:180]
            STOP.wait(2)


def offer_pair(body):
    global PENDING
    room = str(body.get("room") or "").strip().upper()
    token = str(body.get("token") or "").strip()
    api = str(body.get("apiBase") or "").strip().rstrip("/")
    if not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", room):
        raise RuntimeError("房间码不对")
    if not re.fullmatch(r"[A-Za-z0-9]{16,128}", token):
        raise RuntimeError("令牌不对")
    if not api.startswith(("http://", "https://")):
        raise RuntimeError("地址不对")
    with LOCK:
        PENDING = {"room": room, "token": token, "apiBase": api}


def accept_pair():
    global PENDING
    with LOCK:
        pending = PENDING
        if not pending:
            raise RuntimeError("没有待确认的连接")
        CFG["room"] = pending["room"]
        CFG["token"] = pending["token"]
        CFG["apiBase"] = pending["apiBase"]
        PENDING = None
        save_config(CFG)


def decline_pair():
    global PENDING
    with LOCK:
        PENDING = None


def note_tel_events(events):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    rows = []
    for kind in events:
        if kind in ("seat", "unseat", "dead", "spawn", "respawn"):
            rows.append(history.event(stamp, kind))
    if rows:
        history.remember(rows)


def note_view(view, gen):
    if gen != TEL_GEN or STOP.is_set():
        return
    try:
        overlay = telemetry.interpret(view, telemetry.place_index(ROOT), TEL_MEM)
    except Exception:
        return
    with LOCK:
        if gen != TEL_GEN:
            return
        actor = bool(view.get("actor"))
        TEL["live"] = True
        TEL["status"] = "live"
        TEL["place"] = overlay.get("place") if actor else None
        TEL["arm"] = overlay.get("arm") if "arm" in overlay else None
        TEL["crime"] = overlay.get("crime") if "crime" in overlay else None
        TEL["track"] = overlay.get("track") if "track" in overlay else None
        TEL["ship"] = overlay.get("ship") or ""
        if "travel_own" in overlay:
            TEL["travel_own"] = bool(overlay.get("travel_own"))
            TEL["travel"] = overlay.get("travel")
        TEL["fps"] = overlay.get("fps") if "fps" in overlay else None
        TEL["server"] = overlay.get("server") or ""
        if "down" in overlay:
            TEL["down"] = overlay.get("down") or ""
        TEL["vitals"] = overlay.get("vitals") or {}
        TEL["play"] = (overlay.get("vitals") or {}).get("gs") == "play"
        events = list(overlay.get("ev") or [])
    if events:
        note_tel_events(events)
    try:
        emit(None, True, hold=True)
    except Exception as exc:
        with LOCK:
            STATE["error"] = str(exc)[:180]
            STATE["status"] = "send failed"


def on_tel_status(name, gen):
    if gen != TEL_GEN:
        return
    with LOCK:
        TEL["status"] = name
        if name != "live":
            TEL["live"] = False
            TEL["vitals"] = {}
    if name == "live":
        return
    try:
        emit(None, True)
    except Exception as exc:
        with LOCK:
            STATE["error"] = str(exc)[:180]
            STATE["status"] = "send failed"


def restart_telemetry():
    global TEL_GEN
    with LOCK:
        TEL_GEN += 1
        gen = TEL_GEN
        phrase = CFG.get("telemetryPass") or ""
        enabled = CFG.get("telemetry") == "1"
        running = bool(STATE.get("running"))
        TEL["live"] = False
        TEL["vitals"] = {}
        if enabled and running and not phrase:
            TEL["status"] = "need"
        elif not (enabled and running):
            TEL["status"] = "off"
        wanted = enabled and running and bool(phrase)
    if not wanted:
        return

    def runner():
        telemetry.run(
            phrase,
            lambda: gen != TEL_GEN or STOP.is_set() or QUIT.is_set(),
            lambda view: note_view(view, gen),
            lambda name: on_tel_status(name, gen),
        )

    threading.Thread(target=runner, daemon=True).start()


def set_telemetry(on, phrase):
    phrase = telemetry.clean_phrase(phrase)
    with LOCK:
        changed = (CFG.get("telemetry") == "1") != bool(on) or (CFG.get("telemetryPass") or "") != phrase
        CFG["telemetry"] = "1" if on else ""
        CFG["telemetryPass"] = phrase
        if changed:
            save_config(CFG)
    if changed:
        restart_telemetry()


def set_running(on):
    global THREAD
    if on:
        if THREAD and THREAD.is_alive():
            return
        STOP.clear()
        path = Path(CFG["logPath"])
        with LOCK:
            STATE["running"] = True
            STATE["offset"] = path.stat().st_size if path.is_file() else 0
            LOG_SIZE["n"] = STATE["offset"] if path.is_file() else None
            STATE["status"] = "watching"
            STATE["error"] = ""
        scan_tail()
        with LOCK:
            place = STATE.get("place") or {}
        if worth_sending(place) and CFG.get("token") and CFG.get("room"):
            try:
                post_place(place)
            except Exception as exc:
                with LOCK:
                    STATE["error"] = str(exc)[:180]
                    STATE["status"] = "send failed"
        THREAD = threading.Thread(target=watch, daemon=True)
        THREAD.start()
        restart_telemetry()
        return
    STOP.set()
    with LOCK:
        STATE["running"] = False
        STATE["status"] = "stopped"
        LOG_SIZE["n"] = None
    restart_telemetry()


def origin_allowed(origin):
    if not origin:
        return True
    if origin.rstrip("/") in LIVE_ORIGINS:
        return True
    parsed = urlparse(origin)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "http" and host in ("127.0.0.1", "localhost")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def cors(self):
        origin = self.headers.get("Origin")
        if not origin or not origin_allowed(origin):
            return
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")

    def rejected_origin(self):
        origin = self.headers.get("Origin")
        if not origin or origin_allowed(origin):
            return False
        raw = b'{"error":"origin"}'
        self.send_response(403)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)
        return True

    def send_json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self):
        if self.rejected_origin():
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.cors()
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if n <= 0 or n > 100_000:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        if self.rejected_origin():
            return
        path = unquote(urlparse(self.path).path)
        if path == "/api/status":
            self.send_json(200, public_state())
            return
        if path == "/api/history":
            self.send_json(200, {"events": history.public()})
            return
        if path in ("/", "/index.html"):
            self.file(BUNDLE / "index.html", "text/html; charset=utf-8")
            return
        if path == "/css/starmap.css":
            css = BUNDLE / "css" / "starmap.css" if frozen() else ROOT / "css" / "starmap.css"
            self.file(css, "text/css; charset=utf-8")
            return
        self.send_error(404)

    def file(self, path, mime):
        if not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.rejected_origin():
            return
        path = unquote(urlparse(self.path).path)
        body = self.read_json()
        try:
            if path == "/api/pair":
                offer_pair(body)
                self.send_json(200, public_state())
                return
            if path == "/api/pair/yes":
                accept_pair()
                self.send_json(200, public_state())
                return
            if path == "/api/pair/no":
                decline_pair()
                self.send_json(200, public_state())
                return
            if path == "/api/quit":
                self.send_json(200, {"ok": True})
                request_stop()
                return
            if path == "/api/focus":
                shown = raise_window()
                self.send_json(200, {"ok": True, "shown": bool(shown)})
                return
            if path == "/api/settings":
                apply_settings(body)
                self.send_json(200, public_state())
                return
            if path == "/api/watch":
                apply_settings(body)
                set_running(bool(body.get("on")))
                self.send_json(200, public_state())
                return
            if path == "/api/scan":
                apply_settings(body)
                found = scan_tail()
                out = public_state()
                out["found"] = found
                self.send_json(200, out)
                return
            if path == "/api/try":
                place = parse_line(str(body.get("line") or ""))
                sent = False
                if place and body.get("send"):
                    apply_settings(body)
                    post_place(place)
                    sent = True
                elif place:
                    with LOCK:
                        STATE["place"] = place
                        STATE["error"] = ""
                        STATE["status"] = "parsed " + place["code"]
                self.send_json(200, {"place": place, "sent": sent, "state": public_state()})
                return
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:180]
            self.send_json(200, {"error": "房间服务返回 %s %s" % (exc.code, detail), "state": public_state()})
            return
        except Exception as exc:
            self.send_json(200, {"error": str(exc)[:180], "state": public_state()})
            return
        self.send_json(404, {"error": "not found"})


HTTPD = None
RAISE = None
PAGE = "http://%s:%d/" % (HOST, PORT)


def port_open():
    try:
        with urllib.request.urlopen(PAGE + "api/status", timeout=0.4) as resp:
            return resp.status == 200
    except (OSError, urllib.error.URLError):
        return False


def tell(text):
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, "Starfix", 0x40)
    else:
        print(text)


def _update_lang():
    try:
        return desk.canon_lang(CFG.get("lang")) or desk.windows_lang()
    except Exception:
        return "zh-Hans"


def unreachable_text():
    page = RELEASE_PAGE
    lang = _update_lang()
    if lang == "zh-Hant":
        return "偵測到您的網路可能無法存取軟體更新伺服器 Github，建議手動前往查看是否有更新版本\n" + page
    if lang == "en":
        return "This network may be unable to reach the update server (GitHub). Check the releases page yourself for a newer version.\n" + page
    if lang == "de":
        return "Dieses Netzwerk erreicht den Update-Server (GitHub) möglicherweise nicht. Bitte prüfe die Releases-Seite selbst.\n" + page
    return "检测到您的网络可能无法访问软件更新服务器 Github，建议手动前往查看是否有更新版本\n" + page


def update_ready_text(version):
    lang = _update_lang()
    if lang == "zh-Hant":
        return "發現新版本 %s。要現在更新嗎？\n\n選「否」會繼續使用目前的版本。" % version
    if lang == "en":
        return "Version %s is available. Update now?\n\nChoose No to keep this version." % version
    if lang == "de":
        return "Version %s ist da. Jetzt aktualisieren?\n\nNein behält diese Version." % version
    return "发现新版本 %s。要现在更新吗？\n\n选“否”会继续使用当前版本。" % version


def update_failed_text():
    lang = _update_lang()
    if lang == "zh-Hant":
        return "新版本沒能換上目前的程式。請再打開 Starfix。目錄裡仍然只有原來的那一個。"
    if lang == "en":
        return "The new version did not replace this program. Open Starfix again. The folder still has the one program."
    if lang == "de":
        return "Die neue Version hat dieses Programm nicht ersetzt. Starfix erneut öffnen. Im Ordner liegt weiterhin nur das eine Programm."
    return "新版本没能换上当前程序。请再打开 Starfix。目录里仍然只有原来的那一个。"


class GitHubError(OSError):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def release_tag(url):
    match = re.search(r"/tag/(starfix-\d+\.\d+\.\d+)/?(?:[?#].*)?$", str(url or ""), re.I)
    if not match:
        return None
    return match.group(1)


def _github_fail(exc):
    if isinstance(exc, urllib.error.HTTPError):
        limited = exc.code == 429
        if not limited and exc.code == 403:
            try:
                limited = "rate limit" in exc.read(800).decode("utf-8", "replace").lower()
            except (OSError, UnicodeError):
                limited = False
        return GitHubError("limit" if limited else "http")
    return GitHubError("network")


def _github_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Starfix/" + VERSION,
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(1_000_000)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise _github_fail(exc)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise GitHubError("network")
    try:
        data = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        raise GitHubError("http")
    return data if isinstance(data, dict) else None


def _latest_tag_from_page():
    # The API allows few anonymous checks. The releases page still redirects
    # to the current tag, and that answer means GitHub itself was reached.
    found = {}

    class Stop(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            found["url"] = newurl
            return None

    opener = urllib.request.build_opener(Stop)
    req = urllib.request.Request(RELEASE_PAGE + "/latest", headers={"User-Agent": "Starfix/" + VERSION})
    try:
        opener.open(req, timeout=12)
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308) or not found.get("url"):
            raise _github_fail(exc)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise GitHubError("network")
    return release_tag(found.get("url"))


def _release_choice(tag, mine, url):
    theirs = version_tuple(tag)
    if not theirs or theirs <= mine or not url:
        return None
    return {"version": "%d.%d.%d" % theirs, "url": url}


def newer_release():
    mine = version_tuple(VERSION)
    if not mine:
        return None
    api_error = None
    try:
        data = _github_json(RELEASE_API)
    except GitHubError as exc:
        api_error = exc
        data = None
    if isinstance(data, dict):
        url = ""
        for item in data.get("assets") or []:
            if not isinstance(item, dict) or item.get("name") != "Starfix.exe":
                continue
            link = str(item.get("browser_download_url") or "")
            if link.startswith(RELEASE_EXE):
                url = link
                break
        if version_tuple(data.get("tag_name")):
            return _release_choice(data.get("tag_name"), mine, url)
    try:
        tag = _latest_tag_from_page()
    except GitHubError as exc:
        if api_error is not None and api_error.kind == "network" and exc.kind == "network":
            raise GitHubError("network")
        return None
    if not tag:
        return None
    return _release_choice(tag, mine, RELEASE_EXE + tag + "/Starfix.exe")


def download_release(url, dest, on_progress=None):
    req = urllib.request.Request(url, headers={"User-Agent": "Starfix/" + VERSION})
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
            try:
                expected = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                expected = 0
            if on_progress:
                on_progress(0, expected)
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 80_000_000:
                    raise OSError("github")
                out.write(chunk)
                if on_progress:
                    on_progress(total, expected)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise OSError("github")
    if total < 1_000_000:
        raise OSError("github")


def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def update_spawn_flags():
    # Break away from the packaged exe. Otherwise the helper is closed
    # the moment Starfix exits, and the downloaded file is never swapped in.
    return 0x01000000 | 0x00000008 | 0x00000200 | 0x08000000


def staged_update_path(folder, version):
    # The download stays out of the program folder. After the swap, that
    # folder still contains one Starfix program.
    safe = re.sub(r"[^0-9A-Za-z._-]", "", str(version)) or "next"
    return Path(folder) / ("Starfix-%s.exe" % safe)


def update_download_path(version):
    folder = os.environ.get("TEMP") or os.environ.get("TMP") or str(Path.home())
    return staged_update_path(folder, version)


def next_exe_name(current_name, version):
    # A copy named Starfix 1.0.6.exe stays that name unless the version in the
    # filename is replaced. Starfix.exe keeps its name.
    if re.search(r"\d+\.\d+\.\d+", str(current_name)):
        return re.sub(r"\d+\.\d+\.\d+", version, str(current_name), count=1)
    return str(current_name)


def update_script(src, dest, pid, fail_text, version):
    # Windows PowerShell's Move-Item -Force does not replace an existing file,
    # so the old program stayed in place and the next launch asked again.
    final = str(Path(dest).with_name(next_exe_name(Path(dest).name, version)))
    return (
        "$ErrorActionPreference = 'Continue'\n"
        "$src = %s\n$dst = %s\n$final = %s\n$procId = %d\n"
        "$deadline = (Get-Date).AddSeconds(45)\n"
        "while ((Get-Process -Id $procId -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) { Start-Sleep -Milliseconds 200 }\n"
        "Start-Sleep -Milliseconds 600\n"
        "$moved = $false\n"
        "foreach ($try in 1..120) {\n"
        "  try {\n"
        "    [System.IO.File]::Copy($src, $final, $true)\n"
        "    $moved = $true\n"
        "    break\n"
        "  } catch { Start-Sleep -Milliseconds 250 }\n"
        "}\n"
        "$legacy = Join-Path (Split-Path -Parent $final) 'Starfix.update.exe'\n"
        "$legacy2 = Join-Path (Split-Path -Parent $final) 'Starfix_update.exe'\n"
        "if ($moved) {\n"
        "  if ($final -ne $dst) { Remove-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue }\n"
        "  if ($src -ne $final) { Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue }\n"
        "  foreach ($extra in @($legacy, $legacy2)) {\n"
        "    if ($extra -ne $final -and $extra -ne $dst) { Remove-Item -LiteralPath $extra -Force -ErrorAction SilentlyContinue }\n"
        "  }\n"
        "  Start-Process -FilePath $final -WorkingDirectory (Split-Path -Parent $final)\n"
        "} else {\n"
        "  if ($src -ne $dst -and $src -ne $final) { Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue }\n"
        "  Add-Type -AssemblyName System.Windows.Forms\n"
        "  [System.Windows.Forms.MessageBox]::Show(%s, 'Starfix') | Out-Null\n"
        "}\n"
        % (_ps_quote(src), _ps_quote(dest), _ps_quote(final), int(pid), _ps_quote(fail_text))
    )


def _create_breakaway(cmdline):
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    info = STARTUPINFO()
    info.cb = ctypes.sizeof(info)
    proc = PROCESS_INFORMATION()
    buf = ctypes.create_unicode_buffer(cmdline)
    ok = kernel32.CreateProcessW(
        None, buf, None, None, False, update_spawn_flags(), None, None,
        ctypes.byref(info), ctypes.byref(proc),
    )
    if not ok:
        return False
    kernel32.CloseHandle(proc.hProcess)
    kernel32.CloseHandle(proc.hThread)
    return True


def spawn_detached(argv):
    if sys.platform != "win32":
        raise OSError("update")
    cmdline = subprocess.list2cmdline(list(argv))
    if _create_breakaway(cmdline):
        return
    command = (
        "$created = ([wmiclass]'Win32_Process').Create(%s); "
        "if (-not $created -or [int]$created.ReturnValue -ne 0) { exit 1 }"
        % _ps_quote(cmdline)
    )
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True,
            creationflags=0x08000000,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        done = None
    if done is not None and done.returncode == 0:
        return
    subprocess.Popen(list(argv), creationflags=update_spawn_flags(), close_fds=True)


def spawn_independent(argv):
    # Win32_Process.Create is not a child of this process. A helper started
    # the ordinary way is closed when the packaged exe exits, so the new
    # file never replaces Starfix.exe.
    if sys.platform != "win32":
        raise OSError("update")
    cmdline = subprocess.list2cmdline(list(argv))
    command = (
        "$created = ([wmiclass]'Win32_Process').Create(%s); "
        "if (-not $created -or [int]$created.ReturnValue -ne 0) { exit 1 }"
        % _ps_quote(cmdline)
    )
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True,
            creationflags=0x08000000,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise OSError("update")
    if done.returncode != 0:
        raise OSError("update")


def swap_and_exit(src, dest, version):
    if sys.platform != "win32":
        tell(update_failed_text())
        return
    script = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".") / ("starfix-update-%d.ps1" % os.getpid())
    script.write_text(
        update_script(src, dest, os.getpid(), update_failed_text(), version),
        encoding="utf-8-sig",
    )
    helper = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script)]
    try:
        spawn_independent(helper)
    except OSError:
        tell(update_failed_text())
        try:
            Path(src).unlink()
        except OSError:
            pass
        return
    os._exit(0)


def finish_pending_install():
    # An older Starfix can download the new exe but not replace itself.
    # Opening Starfix.update.exe finishes that: copy over Starfix.exe and start it.
    # The Store package is updated by the Store, so this path stays closed.
    if packaged_app() or sys.platform != "win32" or not frozen():
        return False
    me = Path(sys.executable).resolve()
    if me.name.lower() != "starfix.update.exe":
        return False
    folder = me.parent
    versioned = [
        path for path in folder.glob("Starfix*.exe")
        if path.name.lower() != "starfix.update.exe" and re.search(r"\d+\.\d+\.\d+", path.name)
    ]
    if versioned:
        dest = folder / next_exe_name(versioned[0].name, VERSION)
    else:
        dest = folder / "Starfix.exe"
    copied = False
    for _ in range(120):
        try:
            shutil.copy2(me, dest)
            copied = True
            break
        except OSError:
            time.sleep(0.25)
    if not copied:
        tell(update_failed_text())
        return False
    for old in versioned:
        if old.resolve() == dest.resolve():
            continue
        try:
            old.unlink()
        except OSError:
            pass
    try:
        spawn_detached([str(dest)])
    except OSError:
        tell(update_failed_text())
        return False
    os._exit(0)


def clear_update_file():
    if packaged_app() or not frozen():
        return
    me = Path(sys.executable).resolve()
    if me.name.lower() in ("starfix.update.exe", "starfix_update.exe"):
        return
    for name in ("Starfix.update.exe", "Starfix_update.exe"):
        leftover = me.with_name(name)
        for _ in range(20):
            try:
                leftover.unlink()
                break
            except FileNotFoundError:
                break
            except OSError:
                time.sleep(0.25)


def maybe_update():
    # Only the unpackaged exe replaces itself from GitHub.
    # The Microsoft Store copy is updated by the Store.
    if packaged_app() or not frozen():
        return
    try:
        found = newer_release()
    except GitHubError as exc:
        if exc.kind == "network":
            tell(unreachable_text())
        return
    if not found:
        clear_update_file()
        return
    if not ask_yes(update_ready_text(found["version"])):
        clear_update_file()
        return
    dest = Path(sys.executable).resolve()
    src = update_download_path(found["version"])
    prog = None
    try:
        prog = desk.open_update_progress(CFG.get("theme"), _update_lang(), found["version"])
    except Exception:
        prog = None

    def tick(done, expected):
        if prog:
            prog.set_progress(done, expected)
            prog.pump()

    try:
        download_release(found["url"], src, tick)
    except OSError:
        if prog:
            prog.close()
        try:
            src.unlink()
        except OSError:
            pass
        tell(unreachable_text())
        return
    if prog:
        prog.set_phase("swap")
        end = time.time() + 0.7
        while time.time() < end:
            prog.pump()
            time.sleep(0.03)
        prog.close()
    swap_and_exit(src, dest, found["version"])


def raise_window():
    if desk.request_front():
        return True
    fn = RAISE
    if fn:
        fn()
        return True
    return False


def parse_tasklist_pids(text):
    found = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line.startswith('"'):
            continue
        parts = [part.strip().strip('"') for part in line.split('","')]
        if len(parts) < 2 or parts[0].lower() != "starfix.exe":
            continue
        try:
            found.append(int(parts[1]))
        except ValueError:
            continue
    return found


def other_starfix_pids():
    if sys.platform != "win32":
        return []
    try:
        done = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Starfix.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            creationflags=0x08000000,
        )
    except OSError:
        return []
    text = done.stdout.decode("mbcs", "replace")
    skip = {os.getpid()}
    try:
        skip.add(os.getppid())
    except OSError:
        pass
    return [pid for pid in parse_tasklist_pids(text) if pid not in skip and pid > 0]


def end_starfix_pids(pids):
    if sys.platform != "win32":
        return
    me = os.getpid()
    try:
        parent = os.getppid()
    except OSError:
        parent = 0
    for pid in pids:
        if pid <= 0 or pid in (me, parent):
            continue
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                creationflags=0x08000000,
            )
        except OSError:
            pass


def foreground_pid():
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def allow_foreground(pids):
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    for pid in pids:
        user32.AllowSetForegroundWindow(int(pid))


def ask_yes(text):
    if sys.platform != "win32":
        return False
    import ctypes
    # Yes/No, question icon, topmost, and allowed to take the foreground.
    flags = 0x00000004 | 0x00000020 | 0x00040000 | 0x00010000
    return ctypes.windll.user32.MessageBoxW(0, text, "Starfix", flags) == 6


def already_running_text():
    lang = _update_lang()
    if lang == "zh-Hant":
        return "已經有一個 Starfix 在執行，所以這次沒有打開新視窗。\n\n要結束舊行程並重新打開嗎？"
    if lang == "en":
        return "Starfix is already running, so this launch did not open another window.\n\nClose the old one and open this copy?"
    if lang == "de":
        return "Starfix läuft bereits, darum hat dieser Start kein neues Fenster geöffnet.\n\nDas alte Programm beenden und dieses öffnen?"
    return "已经有一个 Starfix 在运行，所以这次没有打开新窗口。\n\n要结束旧进程并重新打开吗？"


def still_running_text():
    lang = _update_lang()
    if lang == "zh-Hant":
        return "舊的 Starfix 沒有退出，這次沒有打開新視窗。"
    if lang == "en":
        return "The old Starfix did not exit, so this copy did not open."
    if lang == "de":
        return "Das alte Starfix wurde nicht beendet, darum öffnet diese Kopie nicht."
    return "旧的 Starfix 没有退出，这次没有打开新窗口。"


def post_focus():
    try:
        req = urllib.request.Request(
            PAGE + "api/focus",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            raw = resp.read(10_000)
        data = json.loads(raw.decode("utf-8"))
        return bool(isinstance(data, dict) and data.get("ok"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, UnicodeError):
        return False


def wait_until(pred, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.1)
    return bool(pred())


def claim_single_instance():
    # A second double-click used to exit quietly. Bring the open window forward.
    # If it never appears, ask before ending the old Starfix.exe.
    if not port_open():
        return True
    if sys.platform != "win32" or not frozen():
        if not post_focus():
            tell("Starfix 已经在运行。")
        return False
    others = other_starfix_pids()
    allow_foreground(others)
    for _ in range(2):
        post_focus()
        if wait_until(lambda: foreground_pid() in others, 0.6):
            return False
    if others and ask_yes(already_running_text()):
        end_starfix_pids(others)
        if wait_until(lambda: not port_open(), 5):
            return True
        tell(still_running_text())
    elif not others:
        tell(already_running_text().split("\n")[0])
    return False


def request_stop():
    STOP.set()
    QUIT.set()

    def _stop():
        time.sleep(0.2)
        if HTTPD is not None:
            HTTPD.shutdown()

    threading.Thread(target=_stop, daemon=True).start()


def main():
    global HTTPD
    if not claim_single_instance():
        return
    finish_pending_install()
    maybe_update()
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = None
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        httpd = None
    if httpd:
        HTTPD = httpd
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        threading.Thread(target=beat_loop, daemon=True).start()
    threading.Thread(target=lambda: history.backfill(CFG["logPath"]), daemon=True).start()
    try:
        desk.open_window(sys.modules[__name__])
    finally:
        leave_room()
        request_stop()
        if httpd:
            httpd.server_close()
        if frozen():
            end_starfix_pids(other_starfix_pids())


if __name__ == "__main__":
    import sys

    if "--check" in sys.argv:
        sample = (
            "<2026-10-27T07:00:00.000Z> [Notice] <Requesting Transition> "
            "Loading | Ready | Stanton | host [1] | "
            "Transitioning from zone Stanton3 in Stanton to zone RR_HUR_Lorville in Stanton [Team][Loading]"
        )
        assert file_grew(None, 10) is False
        assert file_grew(10, 10) is False
        assert file_grew(10, 12) is True
        assert file_grew(12, 4) is False
        got = parse_line(sample)
        assert got and got["code"] == "RR_HUR_Lorville" and got["system"] == "Stanton", got
        assert got.get("server") == "1", got
        assert host_of("[SessionIDManager] shard id: shard1") == ""
        assert host_of("[Trace] @host_session: 'local_shard'") == ""
        assert host_of(
            "Ready | Stanton | pub-sc-alpha-1 [48291] | Transitioning from zone A in Stanton"
        ) == "48291"
        loaded = ingest(sample)
        assert loaded and loaded["code"] == "RR_HUR_Lorville" and SERVER == "1", (loaded, SERVER)
        ingest("<Join PU> address[1.2.3.4] port[8000] shard[pub_ape1a_1_100] locationId[5]")
        assert SERVER == "pub_ape1a_1_100", SERVER
        ingest(sample)
        note_server("[Trace] @host_session: 'local_shard'")
        assert SERVER == "pub_ape1a_1_100", SERVER
        assert parse_line("ordinary engine line without a place") is None
        worn = ingest(
            "Player[Pilot] Attachment[item_1, rrs_specialist_heavy_core_04_03_01, 1] "
            "Status[persistent] Port[Armor_Torso]"
        )
        assert worn is None and WORN["Armor_Torso"].startswith("RRS ")
        assert version_tuple("1.2.3") == (1, 2, 3)
        assert version_tuple("starfix-1.2.3") == (1, 2, 3)
        assert version_tuple("starfix-" + "a" * 40) is None
        assert version_tuple("1.0.1") > version_tuple("1.0.0")
        assert version_tuple(VERSION) is not None
        assert origin_allowed("https://gugugubear.pythonanywhere.com")
        assert origin_allowed("https://sclmw.cltbbs.com/")
        assert not origin_allowed("https://evil.example")
        assert DEFAULT_API == "https://sclmw.cltbbs.com"
        assert "https://gugugubear.pythonanywhere.com" in OLD_APIS
        assert next_exe_name("Starfix 1.0.6.exe", "1.0.8") == "Starfix 1.0.8.exe"
        assert next_exe_name("Starfix.exe", "1.0.8") == "Starfix.exe"
        staged = staged_update_path(r"C:\Users\a\AppData\Local\Temp", "1.0.8")
        assert staged.name == "Starfix-1.0.8.exe"
        assert staged.parent == Path(r"C:\Users\a\AppData\Local\Temp")
        script = update_script(str(staged), r"C:\Starfix\Starfix.exe", 99, "failed", "1.0.8")
        assert "[System.IO.File]::Copy($src, $final, $true)" in script, script
        assert "Starfix.exe" in script and "Move-Item -LiteralPath $src -Destination $dst -Force" not in script
        assert "$procId = 99" in script and "foreach ($try in 1..120)" in script
        assert "Starfix.update.exe" in script and "Starfix_update.exe" in script
        assert "Remove-Item -LiteralPath $src" in script
        assert release_tag("https://github.com/GuguguBear/sc-lmw/releases/tag/starfix-1.0.12") == "starfix-1.0.12"
        assert release_tag("https://github.com/example/releases/latest") is None
        assert _release_choice("starfix-1.0.12", (1, 0, 13), "https://example/Starfix.exe") is None
        assert _release_choice("starfix-1.0.14", (1, 0, 13), RELEASE_EXE + "starfix-1.0.14/Starfix.exe")["version"] == "1.0.14"
        assert desk.tray_click_kind(0x0202) == "show"
        assert desk.tray_click_kind(0x0205) == "menu"
        assert desk.tray_click_kind(0x0201) == ""
        assert desk.tray_menu_place(400, 700) == (400, 532, False)
        assert desk.tray_menu_place(20, 40)[1] == 68
        assert desk.tray_menu_place(20, 40)[2] is True
        assert update_spawn_flags() & 0x01000000
        assert parse_tasklist_pids('"Starfix.exe","4321","Console","1","12,345 K"\nINFO: none\n') == [4321]
        assert parse_tasklist_pids('"notepad.exe","1","Console","1","1 K"') == []
        assert log_kind("") == "missing"
        assert log_kind(r"D:\no-such-starfix-log.log") == "missing"
        assert WORN_CLS["Armor_Torso"] == "rrs_specialist_heavy_core_04_03_01"
        assert gear_list()[0]["cls"] == "rrs_specialist_heavy_core_04_03_01"
        here = ingest(
            "CSCItemNavigation::CalculateRoute|Projected Start Location is HUR L4 for route"
        )
        assert here and here["code"] == "RR_HUR_L4", here
        ship_line = (
            "AEGS_Idris_M_876820722641|CSCItemNavigation::OnPlayerSelectedQuantumTarget|"
            "selected point LOC_RR_S1_L2"
        )
        ingest(ship_line)
        assert SHIP == "Aegis Idris-M", SHIP
        assert DEST and DEST["code"] == "RR_HUR_L2", DEST
        assert TRAVEL and TRAVEL["mode"] == "aim" and TRAVEL["to_raw"] == "RR_HUR_L2", TRAVEL
        aimed = snapshot(DEST)
        assert aimed["travel"]["to"] == "HUR-L2" and aimed["server"] == "pub_ape1a_1_100", aimed
        ingest(
            "<2026-10-26T00:20:00.000Z> AEGS_Idris_M_903672034572|CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 赫 HUR L3 for pilot to destination LOC_RR_S1_L4"
        )
        assert TRAVEL["mode"] == "jump" and TRAVEL["to"] == "HUR-L4" and TRAVEL["to_raw"] == "RR_HUR_L4", TRAVEL
        assert "HUR L3" in TRAVEL["from"]
        ingest("OnQuantumDriveArrived arrived at final destination")
        assert TRAVEL is None
        trail = history.new_state()
        bought = history.parse(
            "<2026-10-27T10:53:23.969Z> SendShopBuyRequest shopName[SCShop_LiveFire_Truckstop02-001] "
            "client_price[400.000000] itemName[nvtc_optics_rdot_x1_s1] quantity[1]",
            trail,
        )
        assert bought == [] and trail["buy"]["item"] == "nvtc_optics_rdot_x1_s1"
        done = history.parse(
            "<2026-10-27T10:53:24.579Z> RmShopFlowResponse result[Success] type[Buying]",
            trail,
        )
        assert done and done[0]["kind"] == "buy" and done[0]["qty"] == 1 and done[0]["price"] == 400
        jumped = history.parse(
            "<2026-10-26T00:20:00.000Z> AEGS_Idris_M_903672034572|CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 赫 HUR L3 for pilot to destination LOC_RR_S1_L4",
            trail,
        )
        jump = next(row for row in jumped if row["kind"] == "jump")
        assert jump["start"] == "赫 HUR L3" and jump["code"] == "RR_HUR_L4" and jump["dest"] == "HUR-L4"
        assert jump["ship"] == "Aegis Idris-M"
        nearby = history.new_state()
        history.parse(
            "<2026-12-19T09:54:22.053Z> CRUS_Starfighter_Ion_1001918034778|"
            "CSCItemNavigation::CalculateRoute|Projected Start Location is 尼克斯 I (Nyx I) "
            "for route to destination 990892384965",
            nearby,
        )
        assert nearby["ship"] == "Crusader Starfighter Ion", nearby
        assert history.parse(
            "<2026-12-19T09:22:33.520Z> ANVL_Carrack_1001605733765|"
            "CSCItemNavigation::PostInitialize|FinalStop=-1",
            nearby,
        ) == []
        assert nearby["ship"] == "Crusader Starfighter Ion", nearby
        assert history.parse(
            "<2026-12-19T09:52:44.726Z> DRAK_Golem_BTALA_1001951813020|"
            "CSCItemNavigation::OnQuantumDriveArrived|Quantum Drive has arrived at final destination",
            nearby,
        ) == []
        left = history.parse(
            "<2026-12-19T09:57:11.938Z> CVehicleMovementBase::ClearDriver: Local client node "
            "[204767762817] releasing control token for 'CRUS_Starfighter_Ion_1001918034778'",
            nearby,
        )
        assert left and left[-1]["kind"] == "unseat", left
        beacon = history.parse(
            "<2026-10-26T00:22:00.000Z> AEGS_Idris_M_903672034572|CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 赫 HUR L5 for pilot to destination MISSION_QT_Quantum_Beacon_ShortRange_Salvage_1",
            trail,
        )
        beacon_jump = next(row for row in beacon if row["kind"] == "jump")
        assert beacon_jump["destKind"] == "beacon" and beacon_jump["code"] == ""
        asset = history.parse(
            "<2026-10-27T11:30:23.000Z> RSI_Constellation_Mk5_Centaurus_904444518961|"
            "CSCItemNavigation::CalculateRoute|Projected Start Location is 赫 HUR L4 for pilot "
            "to destination arccorp_cluster_001_frost_{C4F29ABD-9E68-4FD7-9A70-A0522884BF50}.socpak",
            trail,
        )
        asset_jump = next(row for row in asset if row["kind"] == "jump")
        assert asset_jump["dest"] == "" and asset_jump["code"] == ""
        rough = history.parse(
            "<2026-10-26T01:32:16.000Z> AEGS_Idris_M_903672034572|CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 赫 HUR L1 for pilot to destination ab_collector_gas_Stanton1",
            trail,
        )
        rough_jump = next(row for row in rough if row["kind"] == "jump")
        assert rough_jump["dest"] == "" and rough_jump["start"] == "赫 HUR L1"
        numbered = history.new_state()
        history.parse(
            "<2026-12-19T11:49:47.109Z> Planet 'nyx1' (entity 990834575174) first update",
            numbered,
        )
        history.parse(
            "<2026-12-19T11:49:55.696Z> Paired with NavPoint: MISSION_QT_Bounty_Beacon_989833725596[989833725596]",
            numbered,
        )
        planet_jump = history.parse(
            "<2026-12-19T12:00:20.871Z> CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 尼克斯 for route to destination 990834575174",
            numbered,
        )
        assert planet_jump and planet_jump[0]["dest"] == "Nyx I", planet_jump
        beacon_jump = history.parse(
            "<2026-12-19T11:51:29.442Z> CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 尼克斯 I (Nyx I) for route to destination 989833725596",
            numbered,
        )
        assert beacon_jump and beacon_jump[0]["destKind"] == "beacon" and not str(beacon_jump[0]["dest"]).isdigit(), beacon_jump
        late = history.new_state()
        pending = history.parse(
            "<2026-12-19T12:00:37.273Z> CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 尼克斯 I (Nyx I) for route to destination 990892384965",
            late,
        )
        assert pending and pending[0]["dest"] == "990892384965", pending
        history.parse(
            "<2026-12-19T12:01:53.127Z> Harvestable Slot Host "
            "[location_ht_a_extraction_m_hubremote_001 (Spooner's Operations)][990892384965] has sucessfully found metadata",
            late,
        )
        assert late["marks"]["990892384965"][0] == "Spooner's Operations", late["marks"]
        unknown = history.parse(
            "<2026-12-19T12:02:00.000Z> CSCItemNavigation::CalculateRoute|"
            "Projected Start Location is 尼克斯 I (Nyx I) for route to destination 990836946323",
            late,
        )
        assert unknown and unknown[0]["dest"] == "990836946323", unknown
        assert history.destination("990836946323", late["marks"]) == ("", "raw", "")
        mission = history.parse(
            '<2026-10-26T00:21:00.000Z> Notification "新任务：返回 赫-L1 绿色林地站:" , Action: Next',
            trail,
        )
        assert mission and mission[0]["kind"] == "mission" and mission[0]["code"] == "RR_HUR_L1"
        assert history.parse(
            '<2026-10-26T00:21:01.000Z> Notification "飞船启动: 找到按钮" , Action: Next',
            trail,
        ) == []
        assert history.parse(
            "<2026-10-26T00:18:39.366Z> Legacy login success",
            trail,
        )[0]["kind"] == "online"
        joined = history.new_state()
        assert history.parse(
            "<2026-12-19T09:11:23.457Z> <Join PU> shard[pub_test]",
            joined,
        )[0]["kind"] == "online"
        history.parse("<2026-12-13T15:32:19.429Z> Legacy login success", joined)
        assert history.parse(
            "<2026-12-13T15:32:45.210Z> <Join PU> shard[pub_test]",
            joined,
        ) == []
        failed = history.parse(
            "<2026-10-31T07:09:33.113Z> <EndMission> Ending mission for player. "
            "MissionId[501fb222-f563-4a62-9d75-45ffe5191d85] CompletionType[Fail]",
            trail,
        )
        assert failed and failed[0]["kind"] == "contract" and failed[0]["result"] == "fail"
        shared = history.parse(
            '<2026-10-31T08:10:33.922Z> Notification "合约共享：RSI 探索月：清剿犯罪据点:" , Action: Next',
            trail,
        )
        assert shared and shared[0]["kind"] == "mission" and shared[0]["say"].startswith("合约共享")
        target = history.parse(
            "<2026-10-31T07:02:08.000Z> Generated Locations - variablename: LocationsToScan_BP, "
            "locations: (赫斯顿洞穴 [4237976551] [Cave_Unoccupied_Stanton1]) contract: Shubin_RG",
            trail,
        )
        assert target and target[0]["say"] == "赫斯顿洞穴"
        named = ingest(
            "CSCItemNavigation::CalculateRoute|Projected Start Location is 赫-L4 旋律领域站 "
            "for route to destination MISSION_QT_Distress_Beacon_1"
        )
        assert named and named["code"] == "RR_HUR_L4", named
        moon = ingest(
            "CSCItemNavigation::CalculateRoute|Projected Start Location is 玛格达 "
            "for route to destination NavPoint_Dynamic_1"
        )
        assert moon and moon["location"] == "玛格达" and moon["code"] == "", moon
        ingest(
            'Added notification "正在进入禁火区 - 禁止一切战斗行为: " [1] to queue. '
            "MissionId: [00000000-0000-0000-0000-000000000000]"
        )
        ingest(
            'Added notification "进入监管区域: " [2] to queue. '
            "MissionId: [00000000-0000-0000-0000-000000000000]"
        )
        ingest(
            'Added notification "已接受合约：RSI 探索月：拿下帮派领袖: " [3] to queue. '
            "MissionId: [147e6324-1797-4c59-b552-190e0c43e732]"
        )
        ingest(
            'Added notification "新任务：抵达 一个废弃前哨站: " [4] to queue. '
            "MissionId: [147e6324-1797-4c59-b552-190e0c43e732]"
        )
        card = snapshot(moon)["card"]
        assert card["arm"] is True and card["watch"] is True, card
        assert card["contracts"] == ["RSI 探索月：拿下帮派领袖"], card
        assert card["track"] == "RSI 探索月：拿下帮派领袖", card
        ingest(
            "<EndMission> MissionId[147e6324-1797-4c59-b552-190e0c43e732] CompletionType[Complete]"
        )
        gone = snapshot(moon).get("card") or {}
        assert "contracts" not in gone and "track" not in gone, gone
        assert gone["arm"] is True
        boarded = ingest('Added notification "你已加入 频道 \'Origin M80 : Pilot\'。"')
        assert boarded is None and BOARD is True and SHIP == "Origin M80", (BOARD, SHIP)
        ingest("releasing control token for 'AEGS_Idris_M_123456789'")
        assert SHIP == "Origin M80", SHIP
        ingest('Added notification "你退出了 频道 \'Origin M80 : Pilot\'。"')
        assert BOARD is False, BOARD
        stocked = ingest(
            "RequestLocationInventory> Player[Pilot] requested inventory for Location[RR_HUR_L2]"
        )
        assert stocked and stocked["code"] == "RR_HUR_L2", stocked
        ingest("New Shard Id: pub_ape1a_1_200.")
        assert SERVER == "pub_ape1a_1_200", SERVER
        ingest('nickname="Pilot"')
        ingest(
            "CActor::Kill: 'Bandit_123456789' [1] in zone 'RR_HUR_L2' killed by 'Pilot' [2] "
            "using 'gun' [Class gun] with damage type 'Bullet'"
        )
        ingest("CSCActorCorpseUtils created")
        ingest("CPU (WholeFrame) : 48.0 FPS ( 20.83 ms)| 10%| 20%")
        ingest("Is GPU crash: Yes")
        ingest(
            'Added notification "犯罪等级 2" [9] to queue. '
            "MissionId: [00000000-0000-0000-0000-000000000000]"
        )
        live = snapshot(stocked)["card"]
        assert live["board"] is False and live["kills"] == 1 and live["down"] == "down", live
        assert live["fps"] == 48 and live["crash"] == "gpu" and live["crime"] == 2, live
        grouped = history.group_days([
            {"t": "2026-01-01T02:00:00.000Z", "kind": "online"},
            {"t": "2026-01-01T03:00:00.000Z", "kind": "place", "code": "RR_HUR_L1"},
            {"t": "2026-01-03T02:00:00.000Z", "kind": "online"},
            {"t": "2026-01-03T04:00:00.000Z", "kind": "ship", "ship": "Aegis Cutter"},
        ])
        assert len(grouped) == 2, grouped
        assert grouped[0]["day"] == history.local_day("2026-01-03T02:00:00.000Z")
        assert grouped[1]["day"] == history.local_day("2026-01-01T02:00:00.000Z")
        assert grouped[0]["day"] != grouped[1]["day"]
        assert grouped[0]["sessions"][0]["ships"] == ["Aegis Cutter"]
        assert grouped[1]["sessions"][0]["places"] == ["RR_HUR_L1"]
        stamps = [
            "2026-11-16T12:00:00.000Z",
            "2026-11-20T12:00:00.000Z",
            "2026-10-30T12:00:00.000Z",
            "2026-11-17T12:00:00.000Z",
        ]
        scrambled = history.group_days([{"t": stamp, "kind": "online"} for stamp in stamps])
        want = sorted({history.local_day(stamp) for stamp in stamps}, reverse=True)
        assert [day["day"] for day in scrambled] == want, [day["day"] for day in scrambled]
        same = history.group_days([
            {"t": "2026-11-20T13:00:00.000Z", "kind": "online"},
            {"t": "2026-11-20T12:00:00.000Z", "kind": "online"},
        ])
        assert len(same) == 1 and same[0]["sessions"][0]["start"] < same[0]["sessions"][1]["start"]
        crossed = history.group_days([
            {"t": "2026-12-13T02:00:00.000Z", "kind": "online"},
            {"t": "2026-12-13T03:00:00.000Z", "kind": "place", "code": "RR_HUR_L1"},
            {"t": "2026-12-19T02:00:00.000Z", "kind": "place", "code": "Nyx"},
        ])
        assert [day["day"] for day in crossed] == [
            history.local_day("2026-12-19T02:00:00.000Z"),
            history.local_day("2026-12-13T02:00:00.000Z"),
        ], crossed
        rated = history.parse(
            '<2026-01-03T05:00:00.000Z> Added notification "犯罪等级 2" [9] to queue.',
            trail,
        )
        assert rated and rated[-1]["kind"] == "crime" and rated[-1]["level"] == 2, rated
        told = history.parse(
            '<2026-01-03T06:00:00.000Z> Added notification "已接受合约：运送补给:" [9] to queue.',
            trail,
        )
        assert any(row.get("kind") == "pact" and row.get("phase") == "accept" for row in told), told
        quiet = history.parse(
            '<2026-01-03T06:01:00.000Z> Added notification "正在进入禁火区 - 禁止一切战斗行为:" [9] to queue.',
            trail,
        )
        assert any(row.get("kind") == "armistice" and row.get("side") == "in" for row in quiet), quiet
        assert history.parse(
            '<2026-01-03T06:02:00.000Z> Added notification "正在进入禁火区 - 禁止一切战斗行为:" [9] to queue.',
            trail,
        ) == []
        telemetry.check()
        saved_tel = dict(TEL)
        saved_arm, saved_watch, saved_crime = ARM, WATCH, CRIME
        TEL["live"] = True
        TEL["place"] = {"code": "", "location": "Lorville", "system": "Stanton"}
        TEL["arm"] = False
        TEL["crime"] = 0
        TEL["track"] = "Box job"
        TEL["ship"] = "RSI Aurora"
        TEL["travel_own"] = False
        TEL["down"] = None
        ARM = True
        WATCH = True
        CRIME = 3
        shown = snapshot({"code": "LOG", "location": "LOG", "system": "Stanton"})
        assert shown["location"] == "Lorville" and shown["ship"] == "RSI Aurora", shown
        assert shown["card"]["arm"] is False and shown["card"]["watch"] is True, shown
        assert shown["card"]["crime"] == 0 and shown["card"]["track"] == "Box job", shown
        TEL["vitals"] = {"hp": 82, "o2": 91, "spd": 120, "alt": 1500, "hdg": 90, "fuel": 50, "qfuel": 25, "shd": 80, "law": "UEE", "guns": "CF-227 Badger", "obj": "Deliver the box"}
        shown = snapshot({"code": "LOG", "location": "LOG", "system": "Stanton"})
        assert shown["card"]["hp"] == 82 and shown["card"]["spd"] == 120 and shown["card"]["obj"] == "Deliver the box", shown
        assert shown["card"]["law"] == "UEE" and shown["card"]["guns"] == "CF-227 Badger", shown
        assert "PilotSecretHandle" not in json.dumps(shown)
        TEL["place"] = None
        kept_log = snapshot({"code": "RR_HUR_L1", "location": "HUR-L1", "system": "Stanton"})
        assert kept_log["code"] == "RR_HUR_L1", kept_log
        TEL.clear()
        TEL.update(saved_tel)
        TEL["live"] = False
        ARM, WATCH, CRIME = saved_arm, saved_watch, saved_crime
        planted = CFG.get("telemetryPass")
        CFG["telemetryPass"] = "phrase-should-stay-local"
        try:
            leaked = json.dumps(public_state())
            assert "phrase-should-stay-local" not in leaked
            assert "telemetryPass" not in leaked
        finally:
            CFG["telemetryPass"] = planted
        assert packaged_app() is False
        assert choose_data_dir(True, r"C:\app", r"C:\Users\a\AppData\Local") == Path(r"C:\Users\a\AppData\Local\Starfix")
        assert choose_data_dir(False, r"C:\app", r"C:\Users\a\AppData\Local") == Path(r"C:\app")
        print("parser ok", got, SHIP, WORN["Armor_Torso"])
    else:
        main()
