# Personal timeline parsed from Game.log on this computer.
# Events stay in history.jsonl on this computer. They are not posted to a room.
# The Store package keeps that file under LocalAppData. The GitHub exe keeps it beside itself.

import json
import re
import threading
from datetime import datetime
from pathlib import Path

MAKER_NAME = {
    "AEGS": "Aegis", "ANVL": "Anvil", "CRUS": "Crusader", "MISC": "MISC",
    "ORIG": "Origin", "RSI": "RSI", "DRAK": "Drake", "BANU": "Banu",
    "XIAN": "Aopoa", "TMBL": "Tumbril", "GRIN": "Greycat", "KRIG": "Kruger",
    "CNOU": "Consolidated", "ESPR": "Esperia", "GAMA": "Gatac",
    "VNCL": "Vanduul", "MRAI": "Mirai",
}
BODY_N = {"1": "HUR", "2": "CRU", "3": "ARC", "4": "MIC"}
MISSION_PREFIX = ("已接受合约", "新任务", "任务完成", "合约完成", "合约失败", "任务撤销", "合约共享")
KEEP = 12000

TIME_RE = re.compile(r"<(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)>")
SHIP_RE = re.compile(
    r"\b((?:AEGS|ANVL|CRUS|MISC|ORIG|RSI|DRAK|BANU|XIAN|TMBL|GRIN|KRIG|CNOU|ESPR|GAMA|VNCL|MRAI)(?:_[A-Za-z][A-Za-z0-9]*)+)_\d{6,}"
)
BUY_RE = re.compile(
    r"SendShop(Buy|Sell)Request\b.*?shopName\[([^\]]*)\].*?client_price\[([0-9.]+)\].*?itemName\[([^\]]*)\].*?quantity\[(\d+)\]"
)
FLOW_RE = re.compile(r"RmShopFlowResponse\b.*?result\[(\w+)\].*?type\[(Buying|Selling)\]")
NOTE_RE = re.compile(r'Notification "(.*?)"')
JUMP_RE = re.compile(r"Projected Start Location is (.+?) for .+? to destination (\S+)")
PLANET_RE = re.compile(r"Planet '([^']+)' \(entity (\d+)\)")
NAV_RE = re.compile(r"NavPoint:\s+(\S+)\[(\d+)\]")
HOST_RE = re.compile(r"Harvestable Slot Host \[([^\]]+)\]\[(\d+)\]")
OM_RE = re.compile(r"OM Nav Point Registering> OM (\d+) parent (\d+)")
PLANET_NAME = {
    "nyx1": "Nyx I", "manfred1": "Nyx I",
    "nyx2": "Nyx II", "manfred2": "Nyx II",
    "nyx3": "Nyx III", "manfred3": "Nyx III",
    "stanton1": "Hurston", "stanton2": "Crusader", "stanton3": "ArcCorp", "stanton4": "microTech",
    "stanton1a": "Arial", "stanton1b": "Aberdeen", "stanton1c": "Magda", "stanton1d": "Ita",
    "stanton2a": "Cellin", "stanton2b": "Daymar", "stanton2c": "Yela",
    "stanton3a": "Lyria", "stanton3b": "Wala",
    "stanton4a": "Calliope", "stanton4b": "Clio", "stanton4c": "Euterpe",
    "pyro1": "Pyro I", "pyro2": "Monox", "pyro3": "Bloom", "pyro4": "Pyro IV",
    "pyro5": "Pyro V", "pyro5a": "Ignis", "pyro5b": "Vatra", "pyro5c": "Adir",
    "pyro5d": "Fairo", "pyro5e": "Fuego", "pyro5f": "Vuur", "pyro6": "Terminus",
    "delamar": "Delamar",
}
LAG_RE = re.compile(r"\bLOC_RR_S([1-4])_L(\d+)\b", re.I)
LAG_WORD = re.compile(r"\b(HUR|CRU|ARC|MIC)\s*[- ]?\s*L(\d+)\b", re.I)
TRANS = re.compile(
    r"Transitioning from zone [\w.-]+ in [\w.-]+ to zone ([\w.-]+) in [\w.-]+",
    re.I,
)
END_RE = re.compile(r"CompletionType\[(Complete|Abandon|Fail)\]")
GEN_RE = re.compile(r"Generated Locations - .*?\(([^\[\]()]{1,40}) \[\d+\] \[[A-Za-z0-9_]+\]\)")

NICK_RE = re.compile(r'nickname="([^"]+)"')
KILL_RE = re.compile(r"CActor::Kill: '([^']+)' \[\d+\] in zone '[^']*' killed by '([^']+)'")
WRECK_RE = re.compile(r"advanced from destroy level \d to (?P<to>\d) caused by '([^']+)'")
ID_SUFFIX = re.compile(r"_\d{9,}$")
CRASH_HOW = (
    ("Is GPU crash: Yes", "gpu"),
    ("Is Timeout: Yes", "freeze"),
    ("Is out of system memory: Yes", "ram"),
    ("Is out of video memory: Yes", "vram"),
    ("Exception ACCESS_VIOLATION", "fault"),
)

LOCK = threading.Lock()
EVENTS = []
SEEN = set()
STORE = None
REV = 0


def new_state():
    return {
        "buy": None, "ship": "", "dest": "", "destKind": "", "destCode": "",
        "armistice": "", "watch": "", "law": "", "universe": False, "hurt": False,
        "saw_legacy": "", "marks": {}, "oms": {},
    }


LIVE = new_state()


def reset():
    global LIVE, EVENTS, SEEN, STORE, REV
    with LOCK:
        LIVE = new_state()
        EVENTS = []
        SEEN = set()
        STORE = None
        REV += 1


def open_store(path):
    global STORE, EVENTS, SEEN
    file = Path(path)
    rows = []
    seen = set()
    if file.is_file():
        try:
            for line in file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and row.get("id"):
                    rows.append(row)
                    seen.add(row["id"])
        except OSError:
            rows = []
            seen = set()
    with LOCK:
        STORE = file
        EVENTS = rows[-KEEP:]
        SEEN = seen


def public(limit=400):
    with LOCK:
        rows = EVENTS[-limit:]
    out = []
    for row in reversed(rows):
        item = {k: v for k, v in row.items() if k != "id"}
        out.append(item)
    return out


def note(line, state=None):
    st = state if state is not None else LIVE
    if st is None:
        return []
    before = len(st.get("marks") or {})
    found = []
    for row in parse(line or "", st):
        sig = row["kind"] + "|" + json.dumps(
            {k: v for k, v in row.items() if k not in ("id", "t")},
            ensure_ascii=False, sort_keys=True,
        )
        if st.get("echo") == sig:
            continue
        st["echo"] = sig
        found.append(row)
    if found:
        remember(found)
    if len(st.get("marks") or {}) != before:
        repair_marks(st.get("marks") or {})
    return found


def backfill(log_path):
    path = Path(log_path) if log_path else None
    files = []
    if path is not None:
        folder = path.parent / "logbackups"
        if folder.is_dir():
            try:
                files.extend(sorted(folder.glob("*.log"), key=lambda item: item.stat().st_mtime))
            except OSError:
                pass
        if path.is_file():
            files.append(path)
    state = new_state()
    count = 0
    for file in files:
        # Each log file is one launch. The old login line and the later join line
        # both mean the same session, so the join line must not open a second one.
        state["saw_legacy"] = ""
        state["marks"] = {}
        state["oms"] = {}
        try:
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        start = end = ""
        for line in lines:
            note_mark(line, state)
            when = TIME_RE.search(line)
            if when:
                if not start:
                    start = when.group(1)
                end = when.group(1)
        repair_marks(state.get("marks") or {}, start, end)
        for line in lines:
            count += len(note(line, state))
    if path is not None and path.is_file():
        LIVE["marks"] = dict(state.get("marks") or {})
        LIVE["oms"] = dict(state.get("oms") or {})
    reconcile(log_path)
    return count


TRAVEL_KINDS = ("ship", "jump", "arrive", "aim")


def _log_files(log_path):
    path = Path(log_path) if log_path else None
    files = []
    if path is None:
        return files
    folder = path.parent / "logbackups"
    if folder.is_dir():
        try:
            files.extend(sorted(folder.glob("*.log"), key=lambda item: item.stat().st_mtime))
        except OSError:
            pass
    if path.is_file():
        files.append(path)
    return files


def _replay_travel(log_path):
    fresh = []
    start = end = ""
    state = new_state()
    for file in _log_files(log_path):
        state["saw_legacy"] = ""
        state["marks"] = {}
        state["oms"] = {}
        state["echo"] = ""
        try:
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        file_start = file_end = ""
        for line in lines:
            note_mark(line, state)
            when = TIME_RE.search(line)
            if when:
                stamp = when.group(1)
                if not file_start:
                    file_start = stamp
                file_end = stamp
                if not start or stamp < start:
                    start = stamp
                if not end or stamp > end:
                    end = stamp
        batch = []
        for line in lines:
            for row in parse(line, state):
                sig = row["kind"] + "|" + json.dumps(
                    {k: v for k, v in row.items() if k not in ("id", "t")},
                    ensure_ascii=False, sort_keys=True,
                )
                if state.get("echo") == sig:
                    continue
                state["echo"] = sig
                if row.get("kind") in TRAVEL_KINDS:
                    batch.append(row)
        marks = state.get("marks") or {}
        for row in batch:
            dest = str(row.get("dest") or "")
            if row.get("kind") in ("jump", "arrive", "aim") and dest.isdigit() and dest in marks:
                name, kind, code = marks[dest]
                row["dest"] = "" if kind == "beacon" else name
                row["destKind"] = kind
                row["code"] = code
                fields = {k: v for k, v in row.items() if k not in ("id", "t", "kind")}
                row["id"] = event(row.get("t") or "", row.get("kind") or "", **fields)["id"]
            fresh.append(row)
    return fresh, start, end


def reconcile(log_path):
    fresh, start, end = _replay_travel(log_path)
    if not start or not end:
        return 0
    global EVENTS, SEEN, REV
    with LOCK:
        kept = []
        for row in EVENTS:
            stamp = str(row.get("t") or "")
            if row.get("kind") in TRAVEL_KINDS and stamp and start <= stamp <= end:
                continue
            kept.append(row)
        seen = {row.get("id") for row in kept if row.get("id")}
        added = 0
        for row in fresh:
            if row.get("id") in seen:
                continue
            kept.append(row)
            seen.add(row["id"])
            added += 1
        kept.sort(key=lambda row: row.get("t") or "")
        EVENTS = kept[-KEEP:]
        SEEN = {row["id"] for row in EVENTS if row.get("id")}
        REV += 1
        if STORE is not None:
            try:
                STORE.write_text(
                    "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in EVENTS),
                    encoding="utf-8",
                )
            except OSError:
                pass
    return added


def remember(rows):
    global EVENTS, SEEN, REV
    with LOCK:
        added = False
        for row in rows:
            if row["id"] in SEEN:
                continue
            SEEN.add(row["id"])
            EVENTS.append(row)
            added = True
            REV += 1
            if STORE is not None:
                try:
                    with STORE.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                except OSError:
                    pass
        if added and len(EVENTS) > KEEP:
            EVENTS = EVENTS[-KEEP:]
            SEEN = {row["id"] for row in EVENTS}
            if STORE is not None:
                try:
                    STORE.write_text(
                        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in EVENTS),
                        encoding="utf-8",
                    )
                except OSError:
                    pass


def parse(line, state):
    when = TIME_RE.search(line)
    stamp = when.group(1) if when else ""
    rows = []
    note_mark(line, state)
    if "Legacy login success" in line:
        state["saw_legacy"] = stamp or "1"
        state["ship"] = ""
        rows.append(event(stamp, "online"))
    elif "<Join PU>" in line and not state.get("saw_legacy"):
        # Star Citizen 5.0 no longer writes "Legacy login success".
        state["ship"] = ""
        rows.append(event(stamp, "online"))
    zone = TRANS.search(line)
    if zone:
        rows.append(event(stamp, "place", code=zone.group(1)))
    end = END_RE.search(line)
    if end and "EndMission" in line:
        rows.append(event(stamp, "contract", result=end.group(1).lower()))
    gen = GEN_RE.search(line)
    if gen:
        site = gen.group(1).strip()
        if site and site != state.get("target"):
            state["target"] = site
            rows.append(event(stamp, "mission", say=site[:180], code=""))
    if "Action: Next" in line:
        note = NOTE_RE.search(line)
        if note:
            say = note.group(1).strip().rstrip(":：").strip()
            if say.startswith(MISSION_PREFIX):
                code, _label = code_in_text(say)
                rows.append(event(stamp, "mission", say=say[:180], code=code))
    buy = BUY_RE.search(line)
    if buy:
        kind = "buy" if buy.group(1).lower() == "buy" else "sell"
        try:
            price = float(buy.group(3))
        except ValueError:
            price = 0
        state["buy"] = {
            "t": stamp,
            "kind": kind,
            "shop": buy.group(2)[:80],
            "price": int(price) if price == int(price) else price,
            "item": buy.group(4)[:80],
            "qty": int(buy.group(5)),
        }
    flow = FLOW_RE.search(line)
    pending = state.get("buy")
    if flow and pending:
        result, flow_kind = flow.group(1), flow.group(2)
        same = (pending["kind"] == "buy" and flow_kind == "Buying") or (
            pending["kind"] == "sell" and flow_kind == "Selling"
        )
        if same and result == "Success":
            rows.append(event(
                pending["t"] or stamp,
                pending["kind"],
                shop=pending["shop"],
                price=pending["price"],
                item=pending["item"],
                qty=pending["qty"],
            ))
        state["buy"] = None
    if "CSCItemNavigation::" in line:
        found = SHIP_RE.search(line)
        ship = pretty_ship(found.group(1)) if found else ""
        arrived = "arrived at final destination" in line.lower()
        # Nearby ships write the same navigation lines. Only a line from this
        # player's own route, or an arrival of the ship already confirmed, counts.
        foreign = bool(ship and state.get("ship") and ship != state.get("ship") and not _own_route(line))
        if not foreign:
            if _own_route(line) and ship and ship != state.get("ship"):
                jumping = "Projected Start Location is " in line or arrived
                if not jumping:
                    rows.append(event(stamp, "ship", ship=ship))
                state["ship"] = ship
            lag = LAG_RE.search(line)
            if lag and "selected point" in line.lower() and _own_route(line):
                code, label = lagrange(lag.group(1), lag.group(2))
                state["dest"], state["destKind"], state["destCode"] = label, "place", code
                rows.append(event(stamp, "aim", dest=label, destKind="place", code=code, ship=state.get("ship") or ""))
            jump = JUMP_RE.search(line)
            if jump and _own_route(line):
                start = jump.group(1).strip()[:80]
                token = jump.group(2).strip(".,)")
                dest, dest_kind, dest_code = destination(token, state.get("marks"))
                # Keep an unresolved entity id in the record so a later log line can name it.
                # The window never shows that number.
                if dest_kind == "beacon":
                    stored = ""
                else:
                    stored = dest or (token if token.isdigit() else "")
                state["dest"], state["destKind"], state["destCode"] = stored, dest_kind, dest_code
                rows.append(event(
                    stamp, "jump",
                    start=start, dest=stored, destKind=dest_kind,
                    code=dest_code, ship=state.get("ship") or "",
                ))
            if arrived and (not ship or (state.get("ship") and ship == state.get("ship"))):
                rows.append(event(
                    stamp, "arrive",
                    dest=state.get("dest") or "",
                    destKind=state.get("destKind") or "",
                    code=state.get("destCode") or "",
                    ship=state.get("ship") or "",
                ))
    named = NICK_RE.search(line)
    if named:
        state["nick"] = named.group(1)[:80]
    if "Added notification" in line or 'Notification "' in line:
        quoted = re.search(r'notification "(.*?)"', line, re.I)
        title = quoted.group(1) if quoted else ""
        rows.extend(hud(title, stamp, state))
    if "CSystem::Quit invoked" in line:
        state["universe"] = False
        rows.append(event(stamp, "leave"))
    if "{Join PU}" in line and not state.get("universe"):
        state["universe"] = True
        rows.append(event(stamp, "universe"))
    if "ClearDriver:" in line and "Local client" in line:
        found = SHIP_RE.search(line)
        ship = pretty_ship(found.group(1)) if found else ""
        if ship and ship != state.get("ship"):
            rows.append(event(stamp, "ship", ship=ship))
            state["ship"] = ship
        rows.append(event(stamp, "unseat"))
    if "Perform surgery event Success" in line:
        state["hurt"] = False
        rows.append(event(stamp, "heal"))
    for marker, how in CRASH_HOW:
        if marker in line:
            rows.append(event(stamp, "crash", how=how))
            break
    nick = state.get("nick") or ""
    killed = KILL_RE.search(line)
    if killed and nick:
        victim, killer = killed.group(1), killed.group(2)
        if killer == nick and victim != nick:
            rows.append(event(stamp, "strike"))
        elif victim == nick and killer != nick:
            npc = bool(ID_SUFFIX.search(killer) or killer.startswith("PU_") or "NPC" in killer or "_AI_" in killer)
            rows.append(event(stamp, "down", by="npc" if npc else "player"))
    if "<Vehicle Destruction>" in line and nick:
        wrecked = WRECK_RE.search(line)
        if wrecked and wrecked.group("to") == "2" and wrecked.group(2) == nick:
            rows.append(event(stamp, "wreck"))
    return rows


def _named(title, prefixes):
    for prefix in prefixes:
        if title.startswith(prefix):
            name = title[len(prefix):].strip().lstrip(":：").strip()
            if name.endswith(":") or name.endswith("："):
                name = name[:-1].strip()
            return name[:80]
    return ""


def _pact(state, stamp, phase, title):
    # The HUD repeats the same contract line. One beat per minute is the trip.
    sig = phase + "|" + title
    minute = (stamp or "")[:16]
    if state.get("pact") == sig and state.get("pact_t") == minute:
        return []
    state["pact"] = sig
    state["pact_t"] = minute
    return [event(stamp, "pact", phase=phase, title=title)]


def _changed(state, key, value):
    if state.get(key) == value:
        return False
    state[key] = value
    return True


def hud(title, stamp, state):
    # The HUD title is the player's own client text. Names of other people
    # are not taken from it. A repeated status is kept once until it changes.
    rows = []
    if not title:
        return rows
    if "犯罪等级已清除" in title or "CrimeStat Cleared" in title:
        rows.append(event(stamp, "crime", level=0))
    elif "犯罪等级" in title or title.startswith("CrimeStat"):
        digit = re.search(r"(\d)", title)
        rows.append(event(stamp, "crime", level=int(digit.group(1)) if digit else 1))
    accepted = _named(title, ("已接受合约", "Contract Accepted"))
    finished = _named(title, ("合约完成", "Contract Complete"))
    failed = _named(title, ("合约失败", "Contract Failed"))
    shared = _named(title, ("合约共享", "Contract Shared"))
    if accepted:
        rows.extend(_pact(state, stamp, "accept", accepted))
    elif finished:
        rows.extend(_pact(state, stamp, "done", finished))
    elif failed:
        rows.extend(_pact(state, stamp, "fail", failed))
    elif shared:
        rows.extend(_pact(state, stamp, "share", shared))
    compact = title.replace(" ", "")
    law = re.match(r"^(?:已)?进入(.+?)管辖区", compact)
    if not law:
        law = re.match(r"^Entered(.+?)Jurisdiction", title, re.I)
    if law and _changed(state, "law", law.group(1).strip()[:40]):
        rows.append(event(stamp, "law", where=law.group(1).strip()[:40]))
    if "禁火区" in compact or "Armistice" in title:
        side = "out" if ("远离" in compact or "Leaving" in title) else "in"
        if _changed(state, "armistice", side):
            rows.append(event(stamp, "armistice", side=side))
    elif "监管区域" in compact or "Monitored Space" in title:
        side = "out" if ("离开" in compact or "Exited" in title) else "in"
        if _changed(state, "watch", side):
            rows.append(event(stamp, "watch", side=side))
    if compact.startswith("机库出入申请已批准"):
        rows.append(event(stamp, "hangar", step="ask"))
    elif compact.startswith("机库请求已完成") or title.startswith("Hangar Request Completed"):
        rows.append(event(stamp, "hangar", step="ready"))
    if compact.startswith("局部瘫痪") or title.startswith("Incapacitated"):
        if not state.get("hurt"):
            state["hurt"] = True
            rows.append(event(stamp, "hurt"))
    return rows


def revision():
    with LOCK:
        return REV


def local_day(stamp):
    if not stamp:
        return ""
    text = stamp[:-1] + "+00:00" if str(stamp).endswith("Z") else str(stamp)
    try:
        return datetime.fromisoformat(text).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return str(stamp)[:10]


def _pack_session(events, index):
    places = []
    ships = []
    contracts = {"complete": 0, "fail": 0, "abandon": 0}
    bought = 0
    sold = 0
    missions = 0
    for row in events:
        if row.get("kind") == "place" and row.get("code") and row["code"] not in places:
            places.append(row["code"])
        ship = row.get("ship") or ""
        if ship and ship not in ships:
            ships.append(ship)
        if row.get("kind") == "contract":
            result = row.get("result") or "complete"
            if result not in contracts:
                result = "complete"
            contracts[result] += 1
        if row.get("kind") == "buy":
            bought += 1
        if row.get("kind") == "sell":
            sold += 1
        if row.get("kind") == "mission":
            missions += 1
    start = events[0].get("t") or ""
    kept = []
    for row in events:
        if row.get("kind") == "mission":
            say = row.get("say") or ""
            if say.startswith(MISSION_PREFIX) or say.startswith("新的任务") or say.startswith("New Objective"):
                continue
        kept.append(row)
    shown = kept if len(kept) <= 400 else [kept[0]] + kept[-399:]
    visible = [{k: v for k, v in row.items() if k != "id"} for row in shown]
    return {
        "key": "%s|%s" % (index, start),
        "day": local_day(start),
        "start": start,
        "end": events[-1].get("t") or start,
        "places": places[:8],
        "ships": ships,
        "contracts": contracts,
        "bought": bought,
        "sold": sold,
        "missions": missions,
        "count": len(events),
        "events": visible,
    }


def group_days(rows):
    sessions = []
    current = None
    current_day = ""
    ordered = sorted(
        (row for row in rows if isinstance(row, dict)),
        key=lambda row: row.get("t") or "",
    )
    for row in ordered:
        day = local_day(row.get("t") or "")
        # A launch with no login line still belongs to the day it happened.
        # Older builds only split when the log wrote "Legacy login success".
        if current is None or row.get("kind") == "online" or (day and current_day and day != current_day):
            current = []
            sessions.append(current)
            current_day = day
        elif day and not current_day:
            current_day = day
        current.append(row)
    buckets = {}
    order = []
    for index, events in enumerate(sessions):
        if not events:
            continue
        packed = _pack_session(events, index)
        day = packed["day"] or "?"
        if day not in buckets:
            buckets[day] = []
            order.append(day)
        buckets[day].append(packed)
    def day_key(day):
        text = str(day or "")
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            return text
        return ""
    order.sort(key=day_key, reverse=True)
    for day in order:
        buckets[day].sort(key=lambda sess: sess.get("start") or "")
    return [{"day": day, "sessions": buckets[day]} for day in order]


def days():
    with LOCK:
        rows = list(EVENTS)
    return group_days(rows)


def planet_label(raw):
    key = str(raw or "").strip()
    low = key.lower()
    if low in PLANET_NAME:
        return PLANET_NAME[low]
    if "_" in key:
        tail = key.split("_")[-1]
        if tail and not tail.isdigit():
            return PLANET_NAME.get(tail.lower(), tail)[:80]
    return key[:80]


def host_label(raw):
    text = str(raw or "").strip()
    named = re.search(r"\(([^)]+)\)\s*$", text)
    if named and named.group(1).strip():
        return named.group(1).strip()[:80]
    return text[:80]


def remember_mark(state, ident, dest, kind, code=""):
    if not ident or not dest:
        return
    marks = state.setdefault("marks", {})
    marks[str(ident)] = (str(dest)[:80], kind, str(code or "")[:80])
    for om, parent in list((state.get("oms") or {}).items()):
        if parent == str(ident) and om not in marks:
            marks[om] = marks[str(ident)]


def note_mark(line, state):
    planet = PLANET_RE.search(line or "")
    if planet:
        remember_mark(state, planet.group(2), planet_label(planet.group(1)), "place")
    nav = NAV_RE.search(line or "")
    if nav:
        name, ident = nav.group(1), nav.group(2)
        if name.startswith("MISSION_"):
            remember_mark(state, ident, "beacon", "beacon")
        else:
            dest, kind, code = destination(name, {})
            if dest:
                remember_mark(state, ident, dest, kind, code)
    host = HOST_RE.search(line or "")
    if host:
        remember_mark(state, host.group(2), host_label(host.group(1)), "place")
    om = OM_RE.search(line or "")
    if om:
        state.setdefault("oms", {})[om.group(1)] = om.group(2)
        parent = (state.get("marks") or {}).get(om.group(2))
        if parent:
            remember_mark(state, om.group(1), parent[0], parent[1], parent[2])


def destination(token, marks=None):
    token = str(token or "")
    if marks is None:
        marks = LIVE.get("marks") or {}
    lag = LAG_RE.fullmatch(token)
    if lag:
        code, label = lagrange(lag.group(1), lag.group(2))
        return label, "place", code
    if token.startswith("MISSION_"):
        return "", "beacon", ""
    if token.isdigit():
        hit = marks.get(token)
        if hit:
            dest, kind, code = hit
            if kind == "beacon":
                return "", "beacon", ""
            return dest, kind, code
        return "", "raw", ""
    if "{" in token or ".soc" in token or "_" in token:
        return "", "raw", ""
    if token.startswith("OOC_"):
        return token.split("_")[-1][:80], "raw", ""
    return token[:80], "raw", ""


def repair_marks(marks, start="", end=""):
    global EVENTS, SEEN, REV
    if not marks:
        return 0
    changed = 0
    with LOCK:
        for row in EVENTS:
            if row.get("kind") not in ("jump", "arrive", "aim"):
                continue
            dest = str(row.get("dest") or "")
            if not dest.isdigit():
                continue
            stamp = str(row.get("t") or "")
            if start and stamp and stamp < start:
                continue
            if end and stamp and stamp > end:
                continue
            hit = marks.get(dest)
            if not hit:
                continue
            name, kind, code = hit
            row["dest"] = "" if kind == "beacon" else name
            row["destKind"] = kind
            row["code"] = code
            fields = {k: v for k, v in row.items() if k not in ("id", "t", "kind")}
            old = row.get("id")
            row["id"] = event(row.get("t") or "", row.get("kind") or "", **fields)["id"]
            if old:
                SEEN.discard(old)
            SEEN.add(row["id"])
            changed += 1
        if changed:
            REV += 1
            if STORE is not None:
                try:
                    STORE.write_text(
                        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in EVENTS),
                        encoding="utf-8",
                    )
                except OSError:
                    pass
    return changed


def lagrange(body, lag):
    name = BODY_N.get(str(body), str(body).upper())
    if name not in ("HUR", "CRU", "ARC", "MIC"):
        return "", ""
    return "RR_%s_L%s" % (name, lag), "%s-L%s" % (name, lag)


def code_in_text(text):
    found = LAG_WORD.search(text or "")
    if found:
        return lagrange(found.group(1).upper(), found.group(2))
    if "赫" in (text or ""):
        found = re.search(r"L(\d+)", text)
        if found:
            return lagrange("HUR", found.group(1))
    return "", ""


def _own_route(line):
    low = (line or "").lower()
    return (
        "player has selected" in low
        or "player has requested" in low
        or "onplayer" in low
        or "projected start location is " in low
    )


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


def event(stamp, kind, **fields):
    row = {"t": stamp, "kind": kind}
    row.update(fields)
    row["id"] = stamp + "|" + kind + "|" + json.dumps(fields, ensure_ascii=False, sort_keys=True)
    return row
