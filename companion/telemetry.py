# Optional read of the game's local telemetry service.
# The game listens on 127.0.0.1:2942 only after the player turns Game Telemetry on.
# This module opens that one address, sends the passphrase the player pasted, and
# reads the stream. It never calls TriggerGameAction, never opens the port to the
# network, and never returns vitals, balance, or the player handle.

import json
import re
import socket
import struct
import threading
import time
from pathlib import Path

HOST = "127.0.0.1"
PORT = 2942
PATH = "/sc.game.telemetry.v1.GameTelemetryService/TelemetryStream"
PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"

# RFC 7541 Appendix A. Index 1 is the first entry.
STATIC = (
    (":authority", ""),
    (":method", "GET"),
    (":method", "POST"),
    (":path", "/"),
    (":path", "/index.html"),
    (":scheme", "http"),
    (":scheme", "https"),
    (":status", "200"),
    (":status", "204"),
    (":status", "206"),
    (":status", "304"),
    (":status", "400"),
    (":status", "404"),
    (":status", "500"),
    ("accept-charset", ""),
    ("accept-encoding", "gzip, deflate"),
    ("accept-language", ""),
    ("accept-ranges", ""),
    ("accept", ""),
    ("access-control-allow-origin", ""),
    ("age", ""),
    ("allow", ""),
    ("authorization", ""),
    ("cache-control", ""),
    ("content-disposition", ""),
    ("content-encoding", ""),
    ("content-language", ""),
    ("content-length", ""),
    ("content-location", ""),
    ("content-range", ""),
    ("content-type", ""),
    ("cookie", ""),
    ("date", ""),
    ("etag", ""),
    ("expect", ""),
    ("expires", ""),
    ("from", ""),
    ("host", ""),
    ("if-match", ""),
    ("if-modified-since", ""),
    ("if-none-match", ""),
    ("if-range", ""),
    ("if-unmodified-since", ""),
    ("last-modified", ""),
    ("link", ""),
    ("location", ""),
    ("max-forwards", ""),
    ("proxy-authenticate", ""),
    ("proxy-authorization", ""),
    ("range", ""),
    ("referer", ""),
    ("refresh", ""),
    ("retry-after", ""),
    ("server", ""),
    ("set-cookie", ""),
    ("strict-transport-security", ""),
    ("transfer-encoding", ""),
    ("user-agent", ""),
    ("vary", ""),
    ("via", ""),
    ("www-authenticate", ""),
)

# RFC 7541 Appendix B, 256 symbols: 4-byte code then one length byte.
HUFF = bytes.fromhex(
    "00001ff80d007fffd8170fffffe21c0fffffe31c0fffffe41c0fffffe51c0fffffe61c0fffffe71c"
    "0fffffe81c00ffffea183ffffffc1e0fffffe91c0fffffea1c3ffffffd1e0fffffeb1c0fffffec1c"
    "0fffffed1c0fffffee1c0fffffef1c0ffffff01c0ffffff11c0ffffff21c3ffffffe1e0ffffff31c"
    "0ffffff41c0ffffff51c0ffffff61c0ffffff71c0ffffff81c0ffffff91c0ffffffa1c0ffffffb1c"
    "0000001406000003f80a000003f90a00000ffa0c00001ff90d0000001506000000f808000007fa0b"
    "000003fa0a000003fb0a000000f908000007fb0b000000fa08000000160600000017060000001806"
    "00000000050000000105000000020500000019060000001a060000001b060000001c060000001d06"
    "0000001e060000001f060000005c07000000fb0800007ffc0f000000200600000ffb0c000003fc0a"
    "00001ffa0d00000021060000005d070000005e070000005f07000000600700000061070000006207"
    "00000063070000006407000000650700000066070000006707000000680700000069070000006a07"
    "0000006b070000006c070000006d070000006e070000006f07000000700700000071070000007207"
    "000000fc080000007307000000fd0800001ffb0d0007fff01300001ffc0d00003ffc0e0000002206"
    "00007ffd0f0000000305000000230600000004050000002406000000050500000025060000002606"
    "0000002706000000060500000074070000007507000000280600000029060000002a060000000705"
    "0000002b0600000076070000002c06000000080500000009050000002d0600000077070000007807"
    "00000079070000007a070000007b0700007ffe0f000007fc0b00003ffd0e00001ffd0d0ffffffc1c"
    "000fffe614003fffd216000fffe714000fffe814003fffd316003fffd416003fffd516007fffd917"
    "003fffd616007fffda17007fffdb17007fffdc17007fffdd17007fffde1700ffffeb18007fffdf17"
    "00ffffec1800ffffed18003fffd716007fffe01700ffffee18007fffe117007fffe217007fffe317"
    "007fffe417001fffdc15003fffd816007fffe517003fffd916007fffe617007fffe71700ffffef18"
    "003fffda16001fffdd15000fffe914003fffdb16003fffdc16007fffe817007fffe917001fffde15"
    "007fffea17003fffdd16003fffde1600fffff018001fffdf15003fffdf16007fffeb17007fffec17"
    "001fffe015001fffe115003fffe016001fffe215007fffed17003fffe116007fffee17007fffef17"
    "000fffea14003fffe216003fffe316003fffe416007ffff017003fffe516003fffe616007ffff117"
    "03ffffe01a03ffffe11a000fffeb140007fff113003fffe716007ffff217003fffe81601ffffec19"
    "03ffffe21a03ffffe31a03ffffe41a07ffffde1b07ffffdf1b03ffffe51a00fffff11801ffffed19"
    "0007fff213001fffe31503ffffe61a07ffffe01b07ffffe11b03ffffe71a07ffffe21b00fffff218"
    "001fffe415001fffe51503ffffe81a03ffffe91a0ffffffd1c07ffffe31b07ffffe41b07ffffe51b"
    "000fffec1400fffff318000fffed14001fffe615003fffe916001fffe715001fffe815007ffff317"
    "003fffea16003fffeb1601ffffee1901ffffef1900fffff41800fffff51803ffffea1a007ffff417"
    "03ffffeb1a07ffffe61b03ffffec1a03ffffed1a07ffffe71b07ffffe81b07ffffe91b07ffffea1b"
    "07ffffeb1b0ffffffe1c07ffffec1b07ffffed1b07ffffee1b07ffffef1b07fffff01b03ffffee1a"
)

STRUCT = re.compile(
    r"^(?:RR_[A-Za-z0-9_]{2,80}|(?:Stanton|Pyro|Nyx)\d+[a-z]?(?:_[A-Za-z0-9_]+)?)$"
)
SYSTEMS = {"stanton": "Stanton", "pyro": "Pyro", "nyx": "Nyx"}
_INDEX = None
_TRIE = None


class AuthError(Exception):
    pass


def clean_phrase(text):
    phrase = str(text or "").strip()
    if phrase.startswith("Bearer "):
        phrase = phrase[7:].strip()
    if not phrase or len(phrase) > 128:
        return ""
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in phrase):
        return ""
    return phrase


def norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def system_of(code):
    low = (code or "").lower()
    if low.startswith("pyro") or re.match(r"rr_p\d", low):
        return "Pyro"
    if low.startswith("nyx"):
        return "Nyx"
    if low.startswith("stanton") or re.match(r"rr_(hur|cru|arc|mic)", low):
        return "Stanton"
    return ""


def english(text):
    import names
    return names.speak("en", text or "")


def build_index(rows):
    by_tag = {}
    by_name = {}
    for row in rows:
        tag = norm(row.get("tag"))
        name = norm(row.get("n"))
        if tag:
            by_tag.setdefault(tag, []).append(row)
        if name:
            by_name.setdefault(name, []).append(row)
    return {"tag": by_tag, "name": by_name}


def load_index(root):
    found = []
    data = Path(root) / "data"
    for filename, sy in (
        ("sys-stanton.json", "stanton"),
        ("sys-pyro.json", "pyro"),
        ("sys-nyx.json", "nyx"),
    ):
        path = data / filename
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for obj in raw.get("objects") or []:
            if not isinstance(obj, dict) or obj.get("h"):
                continue
            name = str(obj.get("n") or "").strip()
            if not name:
                continue
            found.append({
                "n": name,
                "tag": str(obj.get("tag") or ""),
                "sy": sy,
                "k": str(obj.get("k") or ""),
            })
    return build_index(found)


def place_index(root):
    global _INDEX
    if _INDEX is None:
        _INDEX = load_index(root)
    return _INDEX


def _pick(rows, sy):
    body = [row for row in rows if row.get("k") != "star"]
    if not body:
        return None
    if sy:
        same = [row for row in body if (row.get("sy") or "").lower() == sy.lower()]
        return same[0] if len(same) == 1 else None
    return body[0] if len(body) == 1 else None


def _system_from(node, speak):
    for text in (node.get("id"), node.get("name"), speak(node.get("name") or "")):
        key = norm(text)
        if key in SYSTEMS:
            return SYSTEMS[key]
        if key.endswith("system") and key[:-6] in SYSTEMS:
            return SYSTEMS[key[:-6]]
    return ""


def _index_hit(node, index, sy, speak):
    ident = norm(node.get("id"))
    if ident and ident in index["tag"]:
        hit = _pick(index["tag"][ident], sy)
        if hit:
            return hit
    seen = set()
    for text in (node.get("id"), node.get("name"), speak(node.get("name") or "")):
        key = norm(text)
        if not key or key in seen:
            continue
        seen.add(key)
        if key in index["name"]:
            hit = _pick(index["name"][key], sy)
            if hit:
                return hit
    return None


def _as_place(hit, node, sy):
    ident = str(node.get("id") or "")
    code = ""
    if STRUCT.fullmatch(ident):
        got = system_of(ident)
        want = (hit.get("sy") or "").capitalize() or sy
        if not got or not want or got == want:
            code = ident
    if not code and re.fullmatch(r"(?:Stanton|Pyro|Nyx)\d+[a-z]?", hit.get("tag") or "", re.I):
        code = hit.get("tag") or ""
    location = (hit.get("n") or "")[:80]
    if not location and not code:
        return None
    return {
        "code": code[:80],
        "location": location or code[:80],
        "system": (hit.get("sy") or "").capitalize() or sy or system_of(code),
    }


def _bare(node, sy):
    ident = str(node.get("id") or "")
    if not STRUCT.fullmatch(ident):
        return None
    label = str(node.get("name") or "").strip()
    folded = norm(label)
    if not label or folded in SYSTEMS or folded.endswith("system"):
        label = ident
    return {
        "code": ident[:80],
        "location": label[:80],
        "system": system_of(ident) or sy,
    }


def match_nodes(nodes, index, speak=None, prefer=""):
    speak = speak or english
    nodes = [node for node in (nodes or []) if isinstance(node, dict)]
    sy = prefer or ""
    if nodes:
        found = _system_from(nodes[0], speak)
        if found:
            sy = found
    for node in reversed(nodes):
        hit = _index_hit(node, index, sy, speak)
        if hit:
            place = _as_place(hit, node, sy)
            if place:
                return place
        bare = _bare(node, sy)
        if bare:
            return bare
    return None


def interpret(view, index, memory, speak=None):
    # memory keeps the tracked title. The stream sends the full title once per revision.
    speak = speak or english
    view = view or {}
    out = {}
    actor = bool(view.get("actor"))
    if actor:
        crime = view.get("crime")
        if isinstance(crime, int) and 0 <= crime <= 5:
            out["crime"] = crime
        place = match_nodes(view.get("hierarchy") or [], index, speak)
        if place:
            out["place"] = place
        if view.get("located"):
            out["arm"] = bool(view.get("arm"))
        if "contract" in view:
            contract = view.get("contract")
            if not contract:
                memory["rev"] = None
                memory["title"] = ""
                out["track"] = ""
            else:
                if contract.get("title"):
                    memory["title"] = str(contract.get("title"))[:80]
                    memory["rev"] = contract.get("rev")
                out["track"] = memory.get("title") or ""
    ship = str(view.get("ship") or "").strip()
    if ship:
        out["ship"] = ship[:80]
    qt = view.get("qt")
    if isinstance(qt, dict):
        state = qt.get("state")
        dest = qt.get("dest") if isinstance(qt.get("dest"), dict) else None
        sy = ""
        nodes = view.get("hierarchy") or []
        if nodes:
            sy = _system_from(nodes[0], speak)
        hit = None
        if state in (3, 4) and dest:
            hit = match_nodes([dest], index, speak, prefer=sy)
        if hit:
            out["travel"] = {
                "mode": "aim",
                "from": "",
                "to": (hit.get("location") or hit.get("code") or "")[:80],
                "to_raw": (hit.get("code") or "")[:80],
            }
            out["travel_own"] = True
            memory["travel_own"] = True
        elif state not in (3, 4) and memory.get("travel_own"):
            out["travel"] = None
            out["travel_own"] = True
            memory["travel_own"] = False
    elif not actor and memory.get("travel_own"):
        out["travel"] = None
        out["travel_own"] = True
        memory["travel_own"] = False
    fps = view.get("fps")
    if isinstance(fps, (int, float)) and not isinstance(fps, bool):
        whole = int(fps)
        if 1 <= whole <= 1000:
            out["fps"] = whole
    shard = str(view.get("shard") or "")
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", shard):
        out["server"] = shard
    if view.get("down") in ("down", ""):
        out["down"] = view.get("down")
    return out


def _varint(blob, i):
    n = 0
    shift = 0
    while i < len(blob) and shift < 70:
        b = blob[i]
        i += 1
        n |= (b & 0x7F) << shift
        if b < 128:
            return n, i
        shift += 7
    raise ValueError("varint")


def _walk(blob):
    i = 0
    bags = {}
    while i < len(blob):
        key, i = _varint(blob, i)
        num, wt = key >> 3, key & 7
        if num <= 0:
            break
        if wt == 0:
            val, i = _varint(blob, i)
            bags.setdefault(num, []).append(val)
        elif wt == 2:
            n, i = _varint(blob, i)
            if n < 0 or i + n > len(blob):
                raise ValueError("len")
            bags.setdefault(num, []).append(blob[i:i + n])
            i += n
        elif wt == 5:
            if i + 4 > len(blob):
                raise ValueError("fixed")
            bags.setdefault(num, []).append(blob[i:i + 4])
            i += 4
        elif wt == 1:
            if i + 8 > len(blob):
                raise ValueError("fixed64")
            i += 8
        else:
            break
    return bags


def _text(blob):
    return blob.decode("utf-8", "replace")


def _name(blob):
    fields = _walk(blob)
    return {
        "id": _text(fields[1][0]) if 1 in fields and isinstance(fields[1][0], (bytes, bytearray)) else "",
        "name": _text(fields[2][0]) if 2 in fields and isinstance(fields[2][0], (bytes, bytearray)) else "",
    }


def parse_frame(blob):
    # Field numbers are the 5.0.4 telemetry frame. Ignored on purpose:
    # vitals, balance, player handle, weapons, force feedback, actions.
    root = _walk(blob)
    out = {}
    if 1 in root and isinstance(root[1][0], (bytes, bytearray)):
        header = _walk(root[1][0])
        if 1 in header and isinstance(header[1][0], int):
            out["seq"] = header[1][0]
    if 6 in root and isinstance(root[6][0], (bytes, bytearray)):
        actor = _walk(root[6][0])
        state_blob = actor.get(2, [b""])[0]
        if isinstance(state_blob, (bytes, bytearray)):
            state = _walk(state_blob)
            out["actor"] = True
            out["crime"] = state[8][0] if 8 in state and isinstance(state[8][0], int) else 0
            if 6 in state and isinstance(state[6][0], (bytes, bytearray)):
                loc = _walk(state[6][0])
                out["located"] = True
                out["arm"] = bool(loc[3][0]) if 3 in loc and isinstance(loc[3][0], int) else False
                out["hierarchy"] = [
                    _name(item) for item in loc.get(1, []) if isinstance(item, (bytes, bytearray))
                ]
            if 7 in state and isinstance(state[7][0], (bytes, bytearray)):
                contract = _walk(state[7][0])
                item = {"rev": contract[1][0] if 1 in contract and isinstance(contract[1][0], int) else 0}
                if 2 in contract and isinstance(contract[2][0], (bytes, bytearray)):
                    details = _walk(contract[2][0])
                    if 2 in details and isinstance(details[2][0], (bytes, bytearray)):
                        item["title"] = _text(details[2][0])[:80]
                out["contract"] = item
            else:
                out["contract"] = None
    if 3 in root and isinstance(root[3][0], (bytes, bytearray)):
        vehicle = _walk(root[3][0])
        state_blob = vehicle.get(2, [b""])[0]
        if isinstance(state_blob, (bytes, bytearray)):
            state = _walk(state_blob)
            if 1 in state and isinstance(state[1][0], (bytes, bytearray)):
                out["ship"] = _text(state[1][0])[:80]
            if 13 in state and isinstance(state[13][0], (bytes, bytearray)):
                qt = _walk(state[13][0])
                item = {"state": qt[1][0] if 1 in qt and isinstance(qt[1][0], int) else 0, "dest": None}
                if 4 in qt and isinstance(qt[4][0], (bytes, bytearray)):
                    item["dest"] = _name(qt[4][0])
                out["qt"] = item
    if 9 in root and isinstance(root[9][0], (bytes, bytearray)):
        game = _walk(root[9][0])
        if 5 in game and isinstance(game[5][0], (bytes, bytearray)):
            debug = _walk(game[5][0])
            if 1 in debug and isinstance(debug[1][0], (bytes, bytearray)) and len(debug[1][0]) == 4:
                out["fps"] = struct.unpack("<f", debug[1][0])[0]
            if 10 in debug and isinstance(debug[10][0], (bytes, bytearray)):
                out["shard"] = _text(debug[10][0])[:64]
    if 5 in root and isinstance(root[5][0], (bytes, bytearray)):
        events = _walk(root[5][0])
        down = None
        for item in events.get(1, []):
            if not isinstance(item, (bytes, bytearray)):
                continue
            kind = _walk(item).get(1, [0])[0]
            if kind == 6:
                down = "down"
            elif kind in (1, 5):
                down = ""
        if down is not None:
            out["down"] = down
    return out


def _trie():
    global _TRIE
    if _TRIE is not None:
        return _TRIE
    root = {}
    for sym in range(256):
        code = int.from_bytes(HUFF[sym * 5:sym * 5 + 4], "big")
        nbits = HUFF[sym * 5 + 4]
        node = root
        for bit_i in range(nbits - 1, -1, -1):
            bit = (code >> bit_i) & 1
            if bit_i == 0:
                node[bit] = sym
            else:
                nxt = node.get(bit)
                if not isinstance(nxt, dict):
                    nxt = {}
                    node[bit] = nxt
                node = nxt
    _TRIE = root
    return root


def huffman_decode(raw):
    node = _trie()
    out = []
    partial = 0
    ones = 0
    for byte in raw:
        for shift in range(7, -1, -1):
            bit = (byte >> shift) & 1
            partial += 1
            ones = ones + 1 if bit else 0
            if bit not in node:
                raise ValueError("huffman")
            node = node[bit]
            if isinstance(node, int):
                out.append(chr(node))
                node = _trie()
                partial = 0
                ones = 0
    if node is not _trie() and (ones != partial or partial >= 8):
        raise ValueError("huffman")
    return "".join(out)


def _enc_int(value, prefix, first):
    limit = (1 << prefix) - 1
    if value < limit:
        return bytes([first | value])
    out = bytearray([first | limit])
    value -= limit
    while value >= 128:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _dec_int(data, i, prefix):
    limit = (1 << prefix) - 1
    value = data[i] & limit
    i += 1
    if value < limit:
        return value, i
    shift = 0
    while i < len(data) and shift < 70:
        b = data[i]
        i += 1
        value += (b & 0x7F) << shift
        if b < 128:
            return value, i
        shift += 7
    raise ValueError("int")


def _enc_raw(text):
    raw = str(text).encode("ascii")
    return _enc_int(len(raw), 7, 0) + raw


def encode_literal(name, value):
    # Without indexing, new name: the 4-bit index is 0, then the name string, then the value.
    return _enc_int(0, 4, 0) + _enc_raw(name) + _enc_raw(value)


def _dec_str(data, i):
    huff = bool(data[i] & 0x80)
    length, i = _dec_int(data, i, 7)
    raw = data[i:i + length]
    i += length
    if huff:
        return huffman_decode(raw), i
    return raw.decode("ascii", "replace"), i


class Table:
    def __init__(self):
        self.dynamic = []
        self.max = 4096

    def _size(self):
        return sum(32 + len(name.encode()) + len(value.encode()) for name, value in self.dynamic)

    def get(self, index):
        if index <= 0:
            raise ValueError("index")
        if index <= len(STATIC):
            return STATIC[index - 1]
        dyn = index - len(STATIC) - 1
        if dyn < 0 or dyn >= len(self.dynamic):
            raise ValueError("index")
        return self.dynamic[dyn]

    def add(self, name, value):
        self.dynamic.insert(0, (name, value))
        self.evict()

    def evict(self):
        while self.dynamic and self._size() > self.max:
            self.dynamic.pop()

    def resize(self, size):
        self.max = max(0, int(size))
        self.evict()


def decode_block(data, table):
    i = 0
    headers = []
    while i < len(data):
        b = data[i]
        if b & 0x80:
            index, i = _dec_int(data, i, 7)
            headers.append(table.get(index))
        elif b & 0x40:
            index, i = _dec_int(data, i, 6)
            name, value, i = _literal(data, i, index, table)
            table.add(name, value)
            headers.append((name, value))
        elif b & 0x20:
            size, i = _dec_int(data, i, 5)
            table.resize(size)
        else:
            index, i = _dec_int(data, i, 4)
            name, value, i = _literal(data, i, index, table)
            headers.append((name, value))
    return headers


def _literal(data, i, index, table):
    if index == 0:
        name, i = _dec_str(data, i)
    else:
        name = table.get(index)[0]
    value, i = _dec_str(data, i)
    return name, value, i


def _frame(typ, flags, stream, payload):
    return (
        len(payload).to_bytes(3, "big")
        + bytes((typ, flags))
        + (stream & 0x7FFFFFFF).to_bytes(4, "big")
        + payload
    )


def _settings():
    body = b"".join(
        ident.to_bytes(2, "big") + val.to_bytes(4, "big")
        for ident, val in ((2, 0), (4, 16777215), (5, 65536))
    )
    return _frame(4, 0, 0, body)


def _request(phrase):
    block = b"".join(encode_literal(name, value) for name, value in (
        (":method", "POST"),
        (":scheme", "http"),
        (":path", PATH),
        (":authority", HOST + ":" + str(PORT)),
        ("content-type", "application/grpc"),
        ("te", "trailers"),
        ("authorization", "Bearer " + phrase),
    ))
    return _frame(1, 0x4, 1, block) + _frame(0, 0x1, 1, b"\x00\x00\x00\x00\x00")


def _apply_settings(table, payload):
    i = 0
    while i + 6 <= len(payload):
        ident = int.from_bytes(payload[i:i + 2], "big")
        val = int.from_bytes(payload[i + 2:i + 6], "big")
        i += 6
        if ident == 1:
            table.resize(val)


def _messages(buf):
    out = []
    while len(buf) >= 5:
        size = int.from_bytes(buf[1:5], "big")
        if size > 1_000_000:
            raise ValueError("big")
        if len(buf) < 5 + size:
            break
        if buf[0] != 0:
            raise ValueError("gzip")
        out.append(buf[5:5 + size])
        buf = buf[5 + size:]
    return out, buf


class _Reader:
    def __init__(self, sock, stopped):
        self.sock = sock
        self.stopped = stopped
        self.buf = b""

    def _exact(self, n):
        while len(self.buf) < n:
            if self.stopped():
                raise ConnectionError("stop")
            self.sock.settimeout(1.0)
            try:
                chunk = self.sock.recv(65536)
            except (TimeoutError, socket.timeout):
                continue
            if not chunk:
                raise EOFError
            self.buf += chunk
        out = self.buf[:n]
        self.buf = self.buf[n:]
        return out

    def frame(self):
        hdr = self._exact(9)
        length = int.from_bytes(hdr[:3], "big")
        if length > 1_000_000:
            raise ValueError("frame")
        payload = self._exact(length) if length else b""
        return hdr[3], hdr[4], int.from_bytes(hdr[5:9], "big") & 0x7FFFFFFF, payload


def _send(sock, payload):
    try:
        sock.sendall(payload)
    except OSError:
        pass


def _finish(code):
    if code in (0, None):
        return
    if code in (16, 8):
        raise AuthError()
    raise ConnectionError("status")


def frames(phrase, port, stopped):
    phrase = clean_phrase(phrase)
    if not phrase:
        raise AuthError()
    sock = socket.create_connection((HOST, port), timeout=3)
    got = False
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        reader = _Reader(sock, stopped)
        sock.sendall(PREFACE + _settings() + _frame(8, 0, 0, (16777215).to_bytes(4, "big")))
        sock.sendall(_request(phrase) + _frame(8, 0, 1, (16777215).to_bytes(4, "big")))
        table = Table()
        grpc_buf = b""
        header_buf = b""
        while True:
            if stopped():
                return
            try:
                typ, flags, stream, payload = reader.frame()
            except EOFError:
                if got:
                    return
                raise ConnectionError("eof")
            if typ == 4 and not (flags & 1):
                _apply_settings(table, payload)
                _send(sock, _frame(4, 1, 0, b""))
            elif typ == 6 and not (flags & 1):
                _send(sock, _frame(6, 1, 0, payload[:8]))
            elif typ == 7 or (typ == 3 and stream == 1):
                raise ConnectionError("closed")
            elif typ in (1, 9) and stream == 1:
                header_buf += payload
                if flags & 4:
                    headers = decode_block(header_buf, table)
                    header_buf = b""
                    http = ""
                    code = None
                    for name, value in headers:
                        if name == ":status":
                            http = value
                        elif name == "grpc-status":
                            try:
                                code = int(value)
                            except ValueError:
                                code = -1
                    if http and http != "200":
                        raise ConnectionError("http")
                    if code is not None:
                        _finish(code)
                        return
            elif typ == 0 and stream == 1:
                grpc_buf += payload
                msgs, grpc_buf = _messages(grpc_buf)
                for msg in msgs:
                    if not msg:
                        continue
                    got = True
                    yield parse_frame(msg)
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _sleep(stopped, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stopped():
            return True
        time.sleep(0.2)
    return bool(stopped())


def run(phrase, stopped, on_view, on_status):
    # Host stays 127.0.0.1. There is no setting to point this at another machine.
    phrase = clean_phrase(phrase)
    if not phrase:
        on_status("need")
        return
    while not stopped():
        delay = 3
        try:
            on_status("wait")
            live = False
            for view in frames(phrase, PORT, stopped):
                if stopped():
                    return
                if not live:
                    on_status("live")
                    live = True
                on_view(view)
            if stopped():
                return
            on_status("closed")
        except AuthError:
            on_status("denied")
            delay = 5
        except OSError:
            on_status("closed")
        except Exception:
            on_status("down")
        if _sleep(stopped, delay):
            return


def _enc_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _enc_field_bytes(field, blob):
    return _enc_varint((field << 3) | 2) + _enc_varint(len(blob)) + blob


def _enc_field_str(field, text):
    return _enc_field_bytes(field, str(text).encode("utf-8"))


def _enc_field_int(field, n):
    return _enc_varint((field << 3) | 0) + _enc_varint(n)


def _sample_frame():
    loc_name = _enc_field_str(1, "Lorville") + _enc_field_str(2, "Lorville")
    loc = _enc_field_bytes(1, loc_name)
    details = _enc_field_str(2, "Box job")
    contract = _enc_field_int(1, 4) + _enc_field_bytes(2, details)
    state = (
        _enc_field_int(4, 999111)
        + _enc_field_bytes(6, loc)
        + _enc_field_bytes(7, contract)
        + _enc_field_str(9, "PilotSecretHandle")
    )
    actor = _enc_field_bytes(2, state)
    dest = _enc_field_str(1, "Area18") + _enc_field_str(2, "Area18")
    qt = _enc_field_int(1, 3) + _enc_field_bytes(4, dest)
    vehicle_state = _enc_field_str(1, "RSI Aurora") + _enc_field_bytes(13, qt)
    vehicle = _enc_field_bytes(2, vehicle_state)
    debug = _enc_field_bytes(1, struct.pack("<f", 48.2)) + _enc_field_str(10, "pub_test_1")
    game = _enc_field_bytes(5, debug)
    event = _enc_field_int(1, 6)
    events = _enc_field_bytes(1, event)
    return (
        _enc_field_bytes(3, vehicle)
        + _enc_field_bytes(5, events)
        + _enc_field_bytes(6, actor)
        + _enc_field_bytes(9, game)
    )


def _serve(ready, holder, phrase, body, code):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, 0))
    holder.append(srv.getsockname()[1])
    srv.listen(1)
    srv.settimeout(5)
    ready.set()
    conn, _ = srv.accept()
    conn.settimeout(5)
    data = b""

    def take(n):
        nonlocal data
        while len(data) < n:
            chunk = conn.recv(65536)
            if not chunk:
                raise EOFError
            data += chunk
        out = data[:n]
        data = data[n:]
        return out

    try:
        if take(len(PREFACE)) != PREFACE:
            return
        seen = ""
        while True:
            hdr = take(9)
            length = int.from_bytes(hdr[:3], "big")
            payload = take(length) if length else b""
            typ, flags, stream = hdr[3], hdr[4], int.from_bytes(hdr[5:9], "big") & 0x7FFFFFFF
            if typ == 1 and stream == 1:
                headers = decode_block(payload, Table())
                for name, value in headers:
                    if name == "authorization":
                        seen = value
            if typ == 0 and stream == 1 and flags & 1:
                break
        if seen != "Bearer " + phrase:
            code = 16
            body = b""
        block = bytes([0x88]) + encode_literal("content-type", "application/grpc")
        conn.sendall(_frame(4, 0, 0, b"") + _frame(1, 0x4, 1, block))
        if body:
            payload = b"\x00" + len(body).to_bytes(4, "big") + body
            conn.sendall(_frame(0, 0, 1, payload))
        trail = encode_literal("grpc-status", str(code))
        conn.sendall(_frame(1, 0x5, 1, trail))
        conn.settimeout(1)
        try:
            while conn.recv(65536):
                pass
        except OSError:
            pass
    finally:
        conn.close()
        srv.close()


def check():
    sample = bytes.fromhex("828684418cf1e3c2e5f23a6ba0ab90f4ff")
    headers = decode_block(sample, Table())
    assert headers[0] == (":method", "GET"), headers
    assert headers[1] == (":scheme", "http")
    assert headers[2] == (":path", "/")
    assert headers[3] == (":authority", "www.example.com"), headers[3]
    assert clean_phrase("Bearer secret") == "secret"
    assert clean_phrase("bad\nphrase") == ""
    assert clean_phrase("ok-phrase") == "ok-phrase"
    rows = [
        {"n": "Stanton", "tag": "Stanton", "sy": "stanton", "k": "star"},
        {"n": "Hurston", "tag": "Stanton1", "sy": "stanton", "k": "planet"},
        {"n": "Mining Base", "tag": "Stanton1", "sy": "stanton", "k": "miningbase"},
        {"n": "Lorville", "tag": "Lorville", "sy": "stanton", "k": "city"},
        {"n": "Area18", "tag": "", "sy": "stanton", "k": "city"},
    ]
    index = build_index(rows)
    hit = match_nodes(
        [
            {"id": "Stanton", "name": "Stanton"},
            {"id": "Stanton1", "name": "Hurston"},
            {"id": "Lorville", "name": "Lorville"},
        ],
        index,
        speak=lambda text: text,
    )
    assert hit and hit["location"] == "Lorville" and hit["system"] == "Stanton", hit
    bare = match_nodes([{"id": "Stanton1", "name": "Stanton1"}], index, speak=lambda text: text)
    assert bare and bare["code"] == "Stanton1", bare
    assert match_nodes([{"id": "Stanton", "name": "Stanton"}], index, speak=lambda text: text) is None
    assert match_nodes([{"id": "HiddenRoom", "name": "Closet"}], index, speak=lambda text: text) is None
    rr = match_nodes([{"id": "RR_HUR_L1", "name": "HUR-L1"}], index, speak=lambda text: text)
    assert rr and rr["code"] == "RR_HUR_L1", rr
    parsed = parse_frame(_sample_frame())
    dumped = json.dumps(parsed)
    assert "PilotSecretHandle" not in dumped and "999111" not in dumped, parsed
    assert parsed["hierarchy"][0]["name"] == "Lorville", parsed
    assert parsed["arm"] is False and parsed["crime"] == 0 and parsed["ship"] == "RSI Aurora"
    assert parsed["contract"]["title"] == "Box job" and parsed["qt"]["state"] == 3
    assert parsed["down"] == "down" and int(parsed["fps"]) == 48 and parsed["shard"] == "pub_test_1"
    memory = {"rev": None, "title": "", "travel_own": False}
    applied = interpret(parsed, index, memory, speak=lambda text: text)
    assert applied["place"]["location"] == "Lorville", applied
    assert applied["arm"] is False and applied["crime"] == 0 and applied["track"] == "Box job"
    assert applied["travel"]["to"] == "Area18" and applied["ship"] == "RSI Aurora"
    assert "fps" in applied and applied["server"] == "pub_test_1" and applied["down"] == "down"
    kept = interpret(
        {"actor": True, "crime": 0, "located": True, "arm": True, "hierarchy": [], "contract": {"rev": 4}},
        index,
        memory,
        speak=lambda text: text,
    )
    assert kept["track"] == "Box job" and kept["arm"] is True and "place" not in kept
    idle = dict(parsed)
    idle["qt"] = {"state": 1, "dest": None}
    idle["contract"] = None
    cleared = interpret(idle, index, memory, speak=lambda text: text)
    assert cleared["track"] == "" and cleared["travel_own"] is True and cleared.get("travel") is None
    ready = threading.Event()
    holder = []
    threading.Thread(
        target=_serve,
        args=(ready, holder, "secret", _sample_frame(), 0),
        daemon=True,
    ).start()
    assert ready.wait(2) and holder
    end = time.monotonic() + 5
    views = list(frames("secret", holder[0], lambda: time.monotonic() > end))
    assert views and views[0]["hierarchy"][0]["id"] == "Lorville", views
    ready = threading.Event()
    holder = []
    threading.Thread(
        target=_serve,
        args=(ready, holder, "secret", b"", 16),
        daemon=True,
    ).start()
    assert ready.wait(2) and holder
    try:
        end = time.monotonic() + 5
        list(frames("other", holder[0], lambda: time.monotonic() > end))
    except AuthError:
        pass
    else:
        raise AssertionError("auth")
    root = Path(__file__).resolve().parent.parent
    live = load_index(root)
    if live["name"]:
        named = match_nodes([{"id": "Lorville", "name": "Lorville"}], live)
        assert named and named["location"] == "Lorville" and named["system"] == "Stanton", named
        assert match_nodes([{"id": "Nope", "name": "Not A Place"}], live) is None
    assert HOST == "127.0.0.1"
    assert "0.0.0.0" not in PATH
