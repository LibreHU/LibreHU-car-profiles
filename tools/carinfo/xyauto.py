"""Reads the CAN modules of XY Auto's « CanBus » app (one small app per make and box maker) and writes one profile per
box reference, for the cars Car Info does not know. Nothing of the app is executed: the module's own code is replayed by
jvm.py on its jadx "fallback" listing, and its JSON descriptions (assets/car_door_<protocol>.json…) are read as they are.
Usage: python3 -I xyauto.py <listings dir> <modules dir> <cars.json> <out dir> [--jobs n]"""
import collections
import glob
import json
import os
import re
import sys
import zipfile
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jvm
import generate as G
from jvm import JArray, JObject, Undecidable

APP = "XY Auto CanBus 2.01 (com.kyhero.car.myplugin)"
P = "com.kyhero.car.myplugin.canbus."
J = "com.kyhero.car.myplugin.json."
TOOL = "com.canbus.utils.ToolClass"
N = 24  # data bytes of a probed frame

# getBaudRate() names the framing as much as the speed (CanbusSerial.RxData): number → (box type, real speed).
BOXES = {38400: ("raise", 38400), 38401: ("hiworld", 38400), 38403: ("hiworld-aa55", 38400), 19205: ("hiworld-aa55", 19200),
         19200: ("raise-fd", 19200), 19201: ("raise-fd2", 19200), 19202: ("raise-fd", 19200), 38405: ("raise-fd2", 38400), 115200: ("raise", 115200), 9600: ("raise", 9600), 57600: ("raise", 57600)}
DOORS = {0: ("door.front_left", "left front door"), 1: ("door.front_right", "right front door"), 2: ("door.rear_left", "left back door"),
         3: ("door.rear_right", "right back door"), 4: ("door.hood", "hood"), 5: ("door.trunk", "tail box door"),
         6: ("seatbelt.driver", "driver seat belt")}
RADAR = ("radar.front.left", "radar.front.left_center", "radar.front.right_center", "radar.front.right",
         "radar.rear.left", "radar.rear.left_center", "radar.rear.right_center", "radar.rear.right")
# ENUM_KEY → the names LibreHU's profiles use.
KEYS = {1: "power", 2: "up", 3: "down", 4: "radio", 5: "mute", 6: "play / pause", 7: "mode", 8: "navigation", 9: "info",
        10: "next", 11: "previous", 12: "volume +", 13: "volume -", 14: "eject", 15: "answer", 16: "hang up", 17: "home",
        18: "phone", 19: "TV", 21: "music", 22: "scan all", 23: "backlight", 24: "EQ", 25: "sound", 26: "fast forward", 27: "rewind",
        28: "stop", 30: "rear camera", 32: "page up", 33: "page down", 36: "AUX", 37: "ok", 40: "video", 41: "home", 42: "back",
        46: "settings", 48: "turn right", 49: "turn left", 80: "voice", 115: "back", 116: "back", 117: "home",
        # sendKey(): 100 to 104 and up go out as Android digits, 7 to 16.
        **{100 + i: str(i) for i in range(10)}}
BOOLS = {"Ac": ("hvac.ac", "ac on off"), "Auto": ("hvac.auto", "auto on off"), "Cycle": ("hvac.recirculation", "air recirc on off"),
         "Dual": ("hvac.dual", "dual on off"), "WindowFront": ("hvac.defrost_front", "front defrost on off"),
         "WindowRear": ("hvac.defrost_rear", "rear defrost on off"), "Switch": ("hvac.power", "air on off")}
JSON_BOOLS = {"ac": "Ac", "auto": "Auto", "cycle": "Cycle", "dual": "Dual", "window_front": "WindowFront", "window_rear": "WindowRear",
              "switch": "Switch"}
ON = {"ac_on", "auto_on", "cycle_internal", "dual_on", "window_front_on", "window_rear_on", "switch_on", "on"}
OFF = {"ac_off", "auto_off", "cycle_external", "dual_off", "window_front_off", "window_rear_off", "switch_off", "off"}


def signed(b):
    return b - 256 if b > 127 else b


class XyVM(jvm.VM):
    """The module's code with what it shows recorded: the climate view's setters, the switches of the user's settings at 0."""

    def __init__(self, index, natives, got):
        super().__init__(index, natives)
        self.got = got

    def invoke(self, this, name, args, fqn=None, sup=False, static_cls=None):
        cls = this.cls if isinstance(this, JObject) else (static_cls or fqn)
        if cls == "com.canbus.view.AirSmallBoxView":
            if name.startswith("set"):
                self.got.append(("air", name[3:], tuple(args)))
                return None
            return 0
        if cls == "com.canbus.params.CanbusParams":
            return 0
        if cls and cls.startswith("android.") and not name.startswith("<"):
            return self.outside(cls, name, this, args)
        return super().invoke(this, name, args, fqn, sup, static_cls)


class Module:
    def __init__(self, listing, apk, pid):
        self.pid = pid
        self.got = []
        self.asked = set()
        self.reads = []
        self.maxlen = {}
        z = zipfile.ZipFile(apk)
        self.assets = {n[7:]: z.read(n) for n in z.namelist() if n.startswith("assets/car_") and n.endswith(".json")}
        self.vm = XyVM(jvm.Index(listing), self._natives(), self.got)
        try:
            b = self.call(None, "getBaudRate", [], P + "CanbusConfig_P")
        except Undecidable:
            b = 38400
        self.baud = b if isinstance(b, int) else 38400
        self.objs = {}
        for c in ("CanbusDoor_P", "CanbusRadar_P", "CanbusKey_P", "CanbusBack_P", "CanbusAircon_P"):
            o = JObject(P + c)
            o.fields.update(distances=JArray([0] * 8, "int"), mAirSmallBoxView=JObject("com.canbus.view.AirSmallBoxView"),
                            mTrajectoryView=JObject("com.canbus.view.TrajectoryView"), mParkRadarView=JObject("com.canbus.view.RadarView"),
                            mRadarView=JObject("com.canbus.view.RadarView"), dataList=JObject("java.util.ArrayList", native="list"))
            self.objs[c] = o

    # --- what the module calls outside of the code replayed --------------------------------------------------------
    def _natives(self):
        got, out = self.got, {}
        view = lambda vm, t, a: None
        out[("com.canbus.status.CanbusStatus", "getUser")] = lambda vm, t, a: self.pid
        out[("com.canbus.status.CanbusStatus", "getBaudRate")] = lambda vm, t, a: self.baud

        def passes(vm, t, a):
            self.asked.add((a[2], a[1]))
            return 1 if a[2] == self.cmd else 0
        out[(TOOL, "isDataPass")] = passes
        out[(TOOL, "getDataType")] = lambda vm, t, a: self.cmd

        def byte(i):
            if not isinstance(i, int) or not 0 <= i < N:
                raise Undecidable("data byte out of the frame")
            if i not in self.reads:
                self.reads.append(i)
            return self.data[i]
        out[(TOOL, "getByte")] = lambda vm, t, a: signed(byte(a[1]))
        out[(TOOL, "getState", 2)] = lambda vm, t, a: byte(a[1])

        def bits(vm, t, a):
            b, s, e = byte(a[1]), a[2], a[3]
            return 0 if not 0 <= s <= e <= 7 else b >> s & (1 << e - s + 1) - 1
        out[(TOOL, "getState", 4)] = bits
        two = lambda a: (byte(a[1]) << 8 | byte(a[2])) if len(a) == 3 else ((a[0] & 255) << 8 | a[1] & 255)
        out[(TOOL, "byteToShort")] = lambda vm, t, a: (two(a) ^ 0x8000) - 0x8000
        out[(TOOL, "byteToUnsignedShort")] = lambda vm, t, a: two(a)
        for c, name in (("JsonDoor", "refreshDoor"), ("JsonRadar", "refreshView"), ("JsonKey", "rxKeyData"),
                        ("JsonTrajectory", "RxTrajectoryData"), ("JsonAircon", "refreshView")):
            out[(J + c, name)] = lambda vm, t, a, c=c: got.append(("json", c))
        out[(J + "JsonAircon", "isLegalData")] = lambda vm, t, a: (got.append(("json", "JsonAircon")), 0)[1]
        out[(J + "JsonAircon", "updateViewBySeat")] = view
        out[(J + "JsonAircon", "storeDataAndCompare")] = lambda vm, t, a: 1
        out[(P + "CanbusDoor_P", "showDoor")] = lambda vm, t, a: got.append(("door", a[0]))
        out[(P + "CanbusRadar_P", "drawRadarView")] = lambda vm, t, a: got.append(("radar", list(a[1].items), a[2]) if isinstance(a[1], JArray) else ("?",))
        out[(P + "CanbusBack_P", "drawTrajectoryView")] = lambda vm, t, a: got.append(("steer", a[0]))
        out[(P + "CanbusKey_P", "sendKey")] = lambda vm, t, a: got.append(("key", a[0], a[1]))
        first = lambda x: next((k for k in (x.items if isinstance(x, JArray) else [x]) if k), 0)
        out[(P + "CanbusKey_P", "statusReuse")] = lambda vm, t, a: first(a[0]) if a[-1] == 1 else 0
        out[(P + "CanbusAircon_P", "showAirconView")] = view
        out[(P + "CanbusAircon_P", "storeDataAndCompare")] = lambda vm, t, a: 1
        out[(P + "CanbusAircon_P", "isAllowEject")] = lambda vm, t, a: 0
        for c in ("CanbusDoor_P", "CanbusRadar_P", "CanbusKey_P", "CanbusBack_P", "CanbusAircon_P", "CanbusService_P"):
            out[(P + c, "getInstance")] = lambda vm, t, a, c=c: self.objs.get(c)
        out[("com.canbus.view.TrajectoryView", "setMaxProtocolValue")] = lambda vm, t, a: got.append(("max", a[0]))
        out[("*", "sendBroadcast")] = view
        return out

    def call(self, this, name, args, cls=None):
        self.vm.steps = 0
        self.vm.depth = 0
        return self.vm.invoke(this, name, args, None, False, cls) if this is None else self.vm.invoke(this, name, args)

    ENTRY = {"door": ("CanbusDoor_P", "RxData"), "radar": ("CanbusRadar_P", "refreshRadarView"), "key": ("CanbusKey_P", "RxKey"),
             "steer": ("CanbusBack_P", "RxData"), "air": ("CanbusAircon_P", "RxAirconDisplay")}

    def run(self, kind, cmd, data):
        """What the module does with one message: the events recorded, None when its code could not be followed."""
        self.cmd, self.data = cmd, (list(data) + [0] * N)[:N]
        self.got.clear()
        self.reads = []
        cls, name = self.ENTRY[kind]
        o = self.objs[cls]
        frame = JArray([0] * 4 + [signed(b) for b in self.data], "byte")
        args = {"radar": [o.fields["mParkRadarView"], frame], "air": [frame, 1]}.get(kind, [frame])
        if kind == "radar":
            o.fields["distances"].items[:] = [0] * 8
        try:
            self.call(o, name, args)
        except (Undecidable, RecursionError, TypeError, IndexError, KeyError, AttributeError, ValueError):
            if not self.got:
                return None
        want = {"steer": ("steer", "json"), "door": ("door", "json"), "radar": ("radar", "json"), "key": ("key", "json"), "air": ("air", "json")}[kind]
        return [g for g in self.got if g[0] in want and not (g[0] == "json" and kind == "steer" and g[1] != "JsonTrajectory")]

    def cmds(self, kind):
        """The messages the module's code reads for [kind], with the data length it asks; and whether it reads the JSON."""
        self.asked = set()
        json_used, done = False, set()
        todo = [-1]
        while todo:
            c = todo.pop()
            done.add(c)
            for fill in (0, 1):
                r = self.run(kind, c, [fill] * N)
                json_used |= any(g[0] == "json" for g in r or [])
            todo += [t for t, _ in self.asked if t not in done and t not in todo and isinstance(t, int)]
        size = {}
        for t, n in self.asked:
            if isinstance(t, int) and isinstance(n, int) and 0 <= t < 256:
                size[t] = max(size.get(t, 0), n)
        return size, json_used

    def json(self, kind):
        """The JSON description the module picks for this protocol (CanbusJson_P): its own, else the module's general one."""
        name = next((n for n in sorted(self.assets) if n.startswith(f"car_{kind}_") and str(self.pid) in n), f"car_{kind}.json")
        try:
            return json.loads(self.assets[name].decode("utf-8-sig"))
        except (KeyError, ValueError):  # none, or one with a comma missing (the app cannot read it either)
            return None


# --- one kind at a time --------------------------------------------------------------------------------------------

def doors(m):
    out, (size, js) = [], m.cmds("door")
    d = m.json("door") if js else None
    if d:
        for x in d["carDoors"]:
            out.append((int(x["dataType"], 16), int(x["dataIndex"]), int(x["bit"]), int(x["name"]), False))
    for c in size:
        one = lambda data: next((g[1] for g in reversed(m.run("door", c, data) or []) if g[0] == "door" and isinstance(g[1], int)), None)
        base = one([0] * N)
        if base is None:
            continue
        for b in list(m.reads):
            for k in range(8):
                v = one([1 << k if i == b else 0 for i in range(N)])
                for n in range(8):
                    if v is not None and (v ^ base) >> n & 1:
                        out.append((c, b, k, n, bool(base >> n & 1)))
    # A door two bits open: left to the first; one bit for the hood and the boot: the boot.
    seen, res = set(), []
    boot = {(c, b, k) for c, b, k, n, _ in out if n == 5}
    for c, b, k, n, inv in out:
        if n in DOORS and n not in seen and not (n == 4 and (c, b, k) in boot):
            seen.add(n)
            res.append({"cmd": c, "byte": b, "bit": k, "door": n, "inverted": inv})
    return res


def radar(m):
    out, (size, js) = {}, m.cmds("radar")
    d = m.json("radar") if js else None
    if d and d.get("cmds"):
        codes = [int(x, 16) for x in d["cmds"]]
        for x in d["carRadars"]:
            t = {v: codes.index(v) - 1 for v in range(256) if v in codes and codes.index(v) > 0}
            out.setdefault(int(x["type"]), {"cmd": int(x["dataType"], 16), "byte": int(x["dataIndex"]), "max": len(codes) - 1, "values": t})
    for c in size:
        def one(data):
            g = next((g for g in reversed(m.run("radar", c, data) or []) if g[0] == "radar"), None)
            return g and (g[1], g[2])
        base = one([0] * N)
        if not base:
            continue
        for b in list(m.reads):
            tab = [one([v if i == b else 0 for i in range(N)]) for v in range(256)]
            for i in range(8):
                col = [t[0][i] if t and i < len(t[0]) and isinstance(t[0][i], int) else 0 for t in tab]
                if len(set(col)) < 3 or i in out or not isinstance(base[1], int):
                    continue
                out[i] = {"cmd": c, "byte": b, "max": base[1], "values": {v: x - 1 for v, x in enumerate(col) if 0 < x <= base[1]}}
    return {k: v for k, v in out.items() if k < 8}


def keys(m):
    size, js = m.cmds("key")
    best = []
    d = m.json("key") if js else None
    if d:
        by = collections.defaultdict(dict)
        for x in d["carKeys"]:
            down = d["keyState"]["down"]
            if x.get("state", down) == down or int(x["stateIndex"]) < 0:
                by[(int(x["dataType"], 16), int(x["typeIndex"]), int(x["stateIndex"]))].setdefault(int(x["type"], 16), x["key"])
        best += [(c, i, j, d["keyState"]["down"], n) for (c, i, j), n in by.items()]
    for c in size:
        m.run("key", c, [1] * N)
        reads = [i for i in m.reads if i < N][:6]
        for i in reads:
            for j in [r for r in reads if r != i] + [-1]:
                names = {}
                for v in range(1, 256):
                    data = [0] * N
                    data[i] = v
                    if j >= 0:
                        data[j] = 1
                    g = next((g for g in m.run("key", c, data) or [] if g[0] == "key" and isinstance(g[1], int) and g[1] > 0), None)
                    if g and (g[2] == 1 or j < 0):
                        names[v] = g[1]
                if names:
                    best.append((c, i, j, 1, names))
    # A key the code reads as « none » for every other value: left out. The message with the most keys wins.
    res = []
    for c, i, j, down, names in best:
        n = collections.Counter(names.values())
        names = {k: v for k, v in names.items() if n[v] <= G.MAX_CODES_PER_NAME}
        if names:
            res.append({"cmd": c, "code_byte": i, "state_byte": j, "down": down, "names": names})
    res.sort(key=lambda r: (-len(r["names"]), -r["state_byte"]))
    one = []
    for r in res:  # one reading per message: the one with the most keys
        if all(r["cmd"] != o["cmd"] for o in one):
            one.append(r)
    # The steering wheel's: codes 1 and 2 are the volume in nearly every box; else a message with both volume keys.
    one.sort(key=lambda r: (r["names"].get(1) != 12 or r["names"].get(2) != 13, not {12, 13} <= set(r["names"].values()), -len(r["names"])))
    return one


def steering(m):
    size, js = m.cmds("steer")
    d = m.json("trajectory") if js else None
    if d:
        hi, lo, mx, mn = int(d["highBitIndex"]), int(d["lowBitIndex"]), int(d["max"]), int(d["min"])
        if hi < 0 or lo < 0 or mx <= mn or d.get("hasDirection") or abs(hi - lo) != 1:
            return None
        off = (mx + mn) // 2
        return {"cmd": int(d["dataType"], 16), "hi": hi, "lo": lo, "signed": bool(d["isComplement"]), "offset": off, "max": mx - off,
                "sign": 1 if d["isLeftNegative"] else -1}
    m.got.clear()
    try:
        m.call(m.objs["CanbusBack_P"], "setMaxProtocolValue", [])
    except Undecidable:
        pass
    top = next((g[1] for g in m.got if g[0] == "max" and isinstance(g[1], int)), None)
    if not top:
        return None
    for c in size:
        def one(data):
            r = [g[1] for g in m.run("steer", c, data) or [] if g[0] == "steer" and isinstance(g[1], (int, float))]
            return r[-1] if r else None
        if one([0] * N) is None:
            continue
        reads = list(m.reads)
        for hi in reads:
            for lo in (hi - 1, hi + 1):
                if lo not in reads:
                    continue
                pts = []
                for v in (0x0000, 0x0001, 0x0010, 0x0123, 0x0400, 0x1000, 0xFFFF, 0xFFF0, 0xFEDC, 0xFC00):
                    data = [0] * N
                    data[hi], data[lo] = v >> 8, v & 255
                    pts.append((v, one(data)))
                if any(y is None for _, y in pts):
                    continue
                for sg in (True, False):
                    x = [((v ^ 0x8000) - 0x8000 if sg else v, y) for v, y in pts]
                    s = x[1][1] - x[0][1]
                    if s in (1, -1) and all(abs(s * a + x[0][1] - y) < 0.01 for a, y in x):
                        return {"cmd": c, "hi": hi, "lo": lo, "signed": sg, "offset": -s * x[0][1], "max": top, "sign": s}
    return None


def field(values, zero=0):
    """The bits of a byte that give a whole number: (first bit, how many) when values[raw] is that field, else None."""
    for n in range(1, 9):
        for s in range(0, 9 - n):
            if all(v is None or v == (raw >> s & (1 << n) - 1) for raw, v in values.items()) and any(values.values()):
                return s, n
    return None


def climate(m):
    out, (size, js) = {}, m.cmds("air")
    d = m.json("aircon") if js else None
    if d:
        for x in (d if isinstance(d, list) else d.get("seatAircons") or [d])[0].get("airconStatuses", []):
            name, c, b = x["name"], int(x["rxDataType"], 16), int(x["rxDataIndex"])
            s, e = int(x["rxStartBit"]), int(x["rxEndBit"])
            vals = {int(v["data"], 16): v["value"] for v in x.get("rxValues", []) if v.get("data") not in (None, "")}
            tab = {raw: vals.get(raw >> s & (1 << e - s + 1) - 1) for raw in range(256)}
            if name in JSON_BOOLS and s == e:
                on = [v for v, t in vals.items() if str(t).lower() in ON]
                if len(on) == 1:
                    out.setdefault(JSON_BOOLS[name], {"cmd": c, "byte": b, "bit": s, "inverted": on[0] == 0})
            elif name == "wind_speed" and all(str(t).lstrip("-").isdigit() for t in vals.values()):
                out.setdefault("fan", {"cmd": c, "byte": b, "values": {r: int(t) if t is not None else None for r, t in tab.items()}})
            elif name in ("temp", "left_temp", "right_temp"):
                t = {}
                for r, v in tab.items():
                    try:
                        t[r] = float(v)
                    except (TypeError, ValueError):
                        t[r] = {"LO": 14.0, "HI": 33.0}.get(str(v).upper())
                for side in (("left", "right") if name == "temp" else (name.split("_")[0],)):
                    out.setdefault(side, {"cmd": c, "byte": b, "values": t})
    for c in size:
        base = m.run("air", c, [0] * N)
        if not base or not any(g[0] == "air" for g in base):
            continue
        shown = lambda evs: {g[1] + ("" if len(g[2]) < 3 else "°"): g[2] for g in evs or [] if g[0] == "air"}
        for b in list(m.reads):
            tab = [shown(m.run("air", c, [v if i == b else 0 for i in range(N)])) for v in range(256)]
            full = [shown(m.run("air", c, [v if i == b else 255 for i in range(N)])) for v in (0, 255)]
            for name in {k for t in tab for k in t}:
                col = {v: t.get(name) for v, t in enumerate(tab)}
                if len({repr(x) for x in col.values()}) < 2:
                    continue
                if name.endswith("Status") and name[:-6] in BOOLS and name[:-6] not in out:
                    one = {v: x[0] if x else None for v, x in col.items()}
                    for k in range(8):
                        for inv in (False, True):
                            if all(isinstance(x, int) and bool(x) == (bool(v >> k & 1) != inv) for v, x in one.items()):
                                f0, f1 = (f.get(name) for f in full)
                                if f0 and f1 and bool(f0[0]) != bool(f1[0]):
                                    out[name[:-6]] = {"cmd": c, "byte": b, "bit": k, "inverted": inv}
                elif name == "WindSpeed" and "fan" not in out:
                    out["fan"] = {"cmd": c, "byte": b, "values": {v: x[0] if x and isinstance(x[0], int) else None for v, x in col.items()}}
                elif name in ("Temperature°", "LeftTemperature°", "RightTemperature°"):
                    t = {v: (x[1] if x[0] == 0 else {1: 14.0, 2: 33.0}.get(x[0])) if x and isinstance(x[1], (int, float)) else None for v, x in col.items()}
                    if sum(isinstance(x, (int, float)) and 15 <= x <= 32 for x in t.values()) >= 8:
                        for side in (("left", "right") if name[0] == "T" else (name[:-12].lower(),)):
                            out.setdefault(side, {"cmd": c, "byte": b, "values": t})
    return out


def read(job):
    listing, apk, pid = job
    try:
        m = Module(listing, apk, pid)
        s = {"baud": m.baud}
        for k, f in (("doors", doors), ("radar", radar), ("keys", keys), ("steering", steering), ("climate", climate)):
            try:
                s[k] = f(m)
            except (Undecidable, ValueError, KeyError, TypeError) as x:  # a field left empty in a JSON description
                s[k] = None
                s.setdefault("undecided", {})[k] = str(x)[:150]
        return pid, s
    except Exception as x:  # a module of another build: said, not fatal
        return pid, {"crash": f"{type(x).__name__}: {x}"[:300]}


# --- signals → profile ---------------------------------------------------------------------------------------------

def profile(s, pid, name, desc, variants):
    box, baud = BOXES.get(s["baud"], (None, None))
    if box is None:
        return None
    msgs = {}

    def put(cmd, sig, spec):
        msgs.setdefault("0x%02X" % cmd, {"name": "Message 0x%02X" % cmd, "signals": {}})["signals"][sig] = spec

    def bit(x, role, label):
        spec = {"start_byte": x["byte"], "bits": {label: {"bit": x["bit"], "role": role}}}
        if x["inverted"]:  # on when the bit is 0
            spec = {"start_byte": x["byte"], "start_bit": x["bit"], "bit_length": 1, "expr": "raw == 0 ? 1 : 0", "role": role, "label": label}
        put(x["cmd"], role.replace(".", "_"), spec)
    for x in s.get("doors") or []:
        bit(x, *DOORS[x["door"]])
    tables = []
    for i, x in sorted((s.get("radar") or {}).items(), key=lambda t: int(t[0])):
        role = RADAR[int(i)]
        t = {"byte": x["byte"], "max": x["max"], "values": {str(k): v for k, v in x["values"].items()}}
        sig, _ = G.level_signal(t, role)
        if sig:
            sig["label"] = role.replace("radar.", "").replace("_", " ").replace(".", " ") + " distance"
            put(x["cmd"], role.replace(".", "_"), sig)
            tables.append((x["cmd"], role.replace(".", "_"), sig, t))
    st = s.get("steering")
    if st:
        sig = {"start_byte": min(st["hi"], st["lo"]), "size": 2}
        if st["lo"] < st["hi"]:
            sig["endian"] = "little"
        sig["factor"] = G.num(round(540 / st["max"] * STEER_SIGN * st["sign"], 4))
        if st["offset"]:
            sig["offset"] = G.num(round(-st["offset"] * sig["factor"], 2))
        if st["signed"]:
            sig["signed"] = True
        sig.update(role="steering.angle", unit="°", label="steering angle")
        put(st["cmd"], "steering_angle", sig)
    air = s.get("climate") or {}
    for k, (role, label) in BOOLS.items():
        if k in air:
            bit(air[k], role, label)
    if "fan" in air:
        x = {int(k): v for k, v in air["fan"]["values"].items()}
        f = field({k: v if v is None or v >= 0 else None for k, v in x.items()})
        if f:
            sig = {"start_byte": air["fan"]["byte"]}
            if f != (0, 8):
                sig.update(start_bit=f[0], bit_length=f[1])
            put(air["fan"]["cmd"], "hvac_fan", {**sig, "role": "hvac.fan", "label": "front wind level"})
    for side in ("left", "right"):
        if side in air:
            t = {"byte": air[side]["byte"], "min": 16.0, "max": 32.0, "values": {str(k): v for k, v in air[side]["values"].items() if v is not None}}
            sig, _ = G.temp_signal(t, f"hvac.temp_{side}")
            if sig:
                sig["label"] = f"front {side} temp"
                put(air[side]["cmd"], f"hvac_temp_{side}", sig)
                tables.append((air[side]["cmd"], f"hvac_temp_{side}", sig, t))
    wk, panel = None, None
    for x in s.get("keys") or []:
        names = {str(k): KEYS[v] for k, v in sorted((int(k), v) for k, v in x["names"].items()) if v in KEYS}
        if len(names) < 3 and (wk or len(s["keys"]) > 1) or not names or panel:
            continue
        k = {"cmd": "0x%02X" % x["cmd"], "code_byte": x["code_byte"]}
        if x["state_byte"] >= 0:
            k.update(state_byte=x["state_byte"], pressed=[x["down"]])
        k["names"] = names
        if wk:
            panel = k
        else:
            wk = k
            msgs.setdefault(k["cmd"], {"name": "Wheel key", "signals": {}})["signals"].setdefault(
                "wheel_key", {"start_byte": x["code_byte"], "label": "wheel key", "values": names})
    if not msgs:
        return None
    link = {"ack": box in ("hiworld", "raise"), "send": []}
    if box in ("raise", "raise-fd"):
        link["send"].append({"name": "connect", "cmd": "0x81", "data": "01", "first_ms": 500, "every_ms": 0})
    p = {"format": "librehu-can-vehicle", "version": 2, "engine": G.engine_of(False, msgs, panel), "id": pid, "name": name, "description": desc,
         "box": box, "baud": baud, "link": link, "variants": [{"name": v} for v in variants], "messages": msgs}
    if wk:
        p["wheel_keys"] = wk
        if panel:
            p["keys"] = [panel]
    ex = [e for e in (G.example_of(k, x) for k, x in msgs.items()) if e][:4]
    kinds = set()
    for cmd, sig, spec, t in tables:
        if spec["unit"] not in kinds:
            e = G.table_example("0x%02X" % cmd, sig, spec, t)
            if e:
                kinds.add(spec["unit"])
                ex.append(e)
    if not ex:
        return None
    p["examples"] = ex
    return p


STEER_SIGN = -1  # checked against Car Info: its angle grows the other way


# Makes and folders generate.py does not have.
MAKES = {"lexus": "Lexus", "genesis": "Genesis", "wey": "Wey", "ora": "Ora", "aion": "GAC Aion", "ram": "Ram", "gaz": "GAZ", "man": "MAN",
         "karry": "Karry", "cowin": "Cowin", "exeed": "Exeed", "saturn": "Saturn", "srm": "SRM", "zxauto": "ZX Auto", "seres": "Seres",
         "xcmg": "XCMG", "modern": "Modern Auto", "hawtai": "Hawtai", "acura": "Acura"}
FOLDERS = {"lexus": "toyota", "genesis": "hyundai-kia", "hawtai": "hyundai-kia", "wey": "greatwall", "ora": "greatwall", "aion": "trumpchi",
           "ram": "dodge", "karry": "chery", "cowin": "chery", "exeed": "chery", "saturn": "chevrolet", "maple": "geely", "dacia": "renault",
           "seres": "dffg", "srm": "jinbei", "modern": "skyworth"}
MAKERS = {"raise": "Raise", "hiworld": "Hiworld", "oudi": "Oudi", "simple": "Simple Soft", "luzheng": "LuZheng", "binary": "Binary",
          "dogen": "DaoJun", "bsj": "BSJ", "xinbas": "XinBas", "keyichuang": "KYC", "cyt": "CYT", "baogood": "Baogood", "xfy": "XFY"}
G.MAKES.update(MAKES)
G.FOLDERS.update(FOLDERS)


def car_name(c):
    n = f"{G.make_of(c['make'])[1]} {c['model']} {c.get('years', '')}".strip()
    return n + (f", {c['trim']}" if c.get("trim") else "")


def write(rows, sig, out):
    """One profile per make's folder, box maker and set of signals; returns {path: profile} and what was left out."""
    groups, left = collections.OrderedDict(), collections.defaultdict(list)
    for r in rows:
        s = sig.get(r["protocol"])
        why = "no module" if s is None else "crash" if "crash" in s else "framing not known" if s["baud"] not in BOXES else None
        if s and not why and not any(s.get(k) for k in ("doors", "radar", "keys", "steering", "climate")):
            why = "nothing in the module"
        if why:
            left[why] += [car_name(c) for c in r["cars"]]
            continue
        for c in r["cars"]:
            mk = G.make_of(c["make"])[0]
            k = (G.FOLDERS.get(mk, mk), r["maker"], json.dumps(s, sort_keys=True))
            g = groups.setdefault(k, {"sig": s, "protocol": r["protocol"], "cars": [], "boxes": [], "makes": []})
            for f, x in (("cars", car_name(c)), ("boxes", r.get("box")), ("makes", mk)):
                if x and x not in g[f]:
                    g[f].append(x)
    done, ids = {}, set()
    for (folder, maker, _), g in groups.items():
        # A box reference is printed on the box: it names the profile when there is one.
        ref = re.sub(r"[^a-z0-9]+", "-", (g["boxes"] or [""])[0].split(",")[0].split("/")[0].lower()).strip("-")
        pid = f"{collections.Counter(g['makes']).most_common(1)[0][0]}-xy-{maker}-{ref or g['protocol']}"
        if pid in ids:
            pid += f"-{g['protocol']}"
        refs = ", ".join(g["boxes"])
        names = " / ".join(G.make_of(m)[1] for m in g["makes"][:3])
        p = profile(g["sig"], pid, f"{names} ({MAKERS[maker]}{' ' + refs if refs else ''})",
                    f"Generated by LibreHU-car-profiles tools/carinfo/xyauto.py from {APP}, replayed without running the app: cars Car Info "
                    f"does not list. NEVER TRIED ON A CAR: check every value before relying on it. Box: {BOXES[g['sig']['baud']][0]}, made by "
                    f"{MAKERS[maker]}" + (f", reference {refs}." if refs else "."), sorted(g["cars"]))
        if p is None:
            left["nothing LibreHU reads"] += g["cars"]
            continue
        ids.add(pid)
        done[os.path.join(out, folder, pid + ".json")] = p
    for path, p in done.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(p, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return done, left


def jobs_of(listings, modules, pids):
    out = []
    for pid in sorted(pids):
        p = str(pid).zfill(7)
        mod = f"{int(p[:-6])}_{int(p[-6:-3])}"
        apk = glob.glob(os.path.join(modules, mod.replace("_", "/"), "*.apk"))
        src = os.path.join(listings, mod)
        if apk and os.path.isdir(src):
            out.append((src, apk[0], int(p)))
    return out


def main():
    a = sys.argv[1:]
    listings, modules, cars, out = a[:4]
    rows = json.load(open(cars, encoding="utf-8"))
    cache = out.rstrip("/") + "-signals.json"
    sig = {int(k): v for k, v in json.load(open(cache)).items()} if os.path.exists(cache) else {}
    jobs = [j for j in jobs_of(listings, modules, {r["protocol"] for r in rows}) if j[2] not in sig]
    with Pool(int(a[a.index("--jobs") + 1]) if "--jobs" in a else 2) as pool:
        for pid, s in pool.imap_unordered(read, jobs, chunksize=4):
            sig[pid] = json.loads(json.dumps(s))
    json.dump({str(k): v for k, v in sorted(sig.items())}, open(cache, "w"))
    done, left = write(rows, sig, out)
    print(f"{len(done)} profiles, {sum(len(p['variants']) for p in done.values())} cars")
    for why, names in left.items():
        print(f"  {why}: {len(names)}: {', '.join(names)}")


if __name__ == "__main__":
    main()
