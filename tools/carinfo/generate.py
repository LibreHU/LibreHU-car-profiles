"""Generates LibreHU car profiles (format 2) from the probe of Car Info's decoders (batch.py output) and its catalogue
(resolve.py output): one profile per decoder, its cars as variants (with the car type its box needs, replayed by
jvm.py when the listing is given), the values it reports mapped to LibreHU roles, its steering wheel keys with their
names. Nothing of the app is run. Every profile says it was generated and never tried on a car.

    python3 -I generate.py <probe dir> <resolve.json> <out dir> [--src <jadx fallback dir>] [--brands <brands dir>]

The box type comes from the decoder's own frames (Hiworld 5A A5 / AA 55, Raise 2E, Raise FD with an 8- or 16-bit
sum); a decoder with another framing is left out (report.json says which): its box type is to be described first
(boxes/). Decoders of the hand-made profiles (brands/) are left out too. Probe output that looks like noise (the same
fields on every command, absurd factors) is dropped. Writes <out dir>/<make>/<id>.json and <out dir>-report.json.
"""
import collections
import json
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import infer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ENGINE = ">=2.0"
APP = "Car Info 1.0.4025 (com.can.activity)"

# --- Box types, from the decoder's frame for command 0x55 and data 01 02 03 (batch.py "frame_example") ---------------


def box_type(f):
    """The LibreHU box type of a frame built by the decoder (checked with its checksum), or None."""
    if not f or any(b is None for b in f):
        return None
    d = [1, 2, 3]
    if f[:2] == [0x5A, 0xA5] and len(f) == 8 and f[2] == 3 and f[3] == 0x55 and f[4:7] == d:
        return "hiworld" if f[7] == (((3 + 0x55 + 6) & 0xFF) - 1) & 0xFF else None
    if f[:2] == [0xAA, 0x55] and len(f) == 8 and f[2] == 3 and f[3] == 0x55 and f[4:7] == d:
        return "hiworld-aa55" if f[7] == (((3 + 0x55 + 6) & 0xFF) - 1) & 0xFF else None
    if f[0] == 0x2E and len(f) == 7 and f[1] == 0x55 and f[2] == 3 and f[3:6] == d:
        return "raise" if f[6] == ((0x55 + 3 + 6) ^ 0xFF) & 0xFF else None
    if f[0] == 0xFD and len(f) == 7 and f[1] == 6 and f[2] == 0x55 and f[3:6] == d:
        return "raise-fd" if f[6] == (6 + 0x55 + 6) & 0xFF else None
    if f[0] == 0xFD and len(f) == 8 and f[1] == 7 and f[2] == 0x55 and f[3:6] == d:
        s = 7 + 0x55 + 6
        return "raise-fd2" if f[6:8] == [(s >> 8) & 0xFF, s & 0xFF] else None
    return None


def unframe(box, f):
    """(cmd, data) of a frame of [box], or None."""
    f = [b & 0xFF for b in f]
    if box in ("hiworld", "hiworld-aa55") and len(f) >= 5:
        n = f[2]
        return (f[3], f[4:4 + n]) if len(f) >= 5 + n else None
    if box == "raise" and len(f) >= 4:
        n = f[2]
        return (f[1], f[3:3 + n]) if len(f) >= 4 + n else None
    if box in ("raise-fd", "raise-fd2") and len(f) >= 4:
        n = f[1] - (3 if box == "raise-fd" else 4)
        return (f[2], f[3:3 + n]) if n >= 0 and len(f) >= 3 + n else None
    # HEAD CMD LEN data CS (out of CYT's BYD box and of the Besturn X80), CMD LEN data (CYT's Ford box), 55 AA LEN data CS.
    if box in ("cyt-55-fixed", "raise-fd-x80") and len(f) >= 4:
        n = f[2]
        return (f[1], f[3:3 + n]) if len(f) >= 4 + n else None
    if box == "cyt-55" and len(f) >= 2:
        n = f[1]
        return (f[0], f[2:2 + n]) if len(f) >= 2 + n else None
    if box == "simple-aa55-len" and len(f) >= 4:
        n = f[2]
        return (n, f[3:3 + n]) if len(f) >= 4 + n else None
    return None


# Box types whose frames from the box differ from getPacket's (receive.py: the decoder's own deframer, parsePacket).
RX_BOXES = {"cyt-55-fixed", "cyt-55", "simple-aa55-len"}

_FD_SUM = {"algo": "sum", "over": "len,cmd,data", "size": 1, "add": 0, "xor": 0}
# Decoders whose box sends with another framing than the head unit's, read in their code: the profile describes both
# ("framing" from the box, its "out" to the box). unframe() reads the "out" side as [1].
OWN_FRAMINGS = {
    # ReBentengProtocolX80: from the box FD LEN CMD data CS (isPacketHeader FD, parsePacketLength = LEN + 1), to it
    # FD CMD LEN data CS (getPacket), CS = sum of what follows FD.
    "ReBentengProtocolX80": ("raise-fd", "raise-fd-x80", {
        "head": "FD", "order": "len,cmd", "len_offset": 3, "checksum": _FD_SUM, "no_ack_for": [], "box_answers": [],
        "out": {"head": "FD", "order": "cmd,len", "len_offset": 0, "checksum": {**_FD_SUM, "over": "cmd,len,data"}}}),
    # ReHaimaS5Protocol: from the box FC LEN CMD data CS (isPacketHeader FC; FD = its old 6-byte frames, left out), to
    # it FD LEN CMD data CS (getPacket, Raise FD).
    "ReHaimaS5Protocol": ("raise-fd", "raise-fd", {
        "head": "FC", "order": "len,cmd", "len_offset": 3, "checksum": _FD_SUM, "no_ack_for": [], "box_answers": [],
        "out": {"head": "FD", "order": "len,cmd", "len_offset": 3, "checksum": _FD_SUM}}),
}
# What a head-less box type's frames start with (the only commands it can receive).
STARTS = {"cyt-55-fixed": {0x55}, "cyt-55": {0x55, 0x57}}


# --- Car Info's values → LibreHU roles (CanRoles) -------------------------------------------------------------------

ROLES = {
    "DDef$BaseInfo.mLeftFrontDoor": "door.front_left", "DDef$BaseInfo.mRightFrontDoor": "door.front_right",
    "DDef$BaseInfo.mLeftBackDoor": "door.rear_left", "DDef$BaseInfo.mRightBackDoor": "door.rear_right",
    "DDef$BaseInfo.mTailBoxDoor": "door.trunk", "DDef$BaseInfo.mFrontBoxDoor": "door.hood",
    "DDef$BaseInfo.mBackCarState": "gear.reverse", "DDef$BaseInfo.mREV": "gear.reverse", "DDef$BaseInfo.mPark": "gear.park",
    "DDef$BaseInfo.mPStopBlockState": "handbrake", "DDef$BaseInfo.mACC": "ignition.acc", "DDef$BaseInfo.mIG": "ignition.on",
    "DDef$BaseInfo.mILLLight": "lights.parking", "DDef$BaseInfo.mLeftSafetyBelt": "seatbelt.driver",
    "DDef$BaseInfo.mSafetyBelt": "seatbelt.driver", "DDef$BaseInfo.mSpeed": "vehicle.speed", "DDef$BaseInfo.mEngineSpeed": "engine.rpm",
    "DDef$MiscInfo.speed": "vehicle.speed", "DDef$MiscInfo.ambientTemp": "outside.temp", "DDef$MiscInfo.rotationRate": "engine.rpm",
    "DDef$MiscInfo.cruisingRange": "fuel.range", "DDef$MiscInfo.instFuelCont": "fuel.instant", "DDef$MiscInfo.avgFuelCont": "fuel.average",
    "DDef$MiscInfo.odo": "vehicle.odometer", "DDef$MiscInfo.coolantTemp": "engine.coolant_temp", "DDef$MiscInfo.engineOilTemp": "engine.oil_temp",
    "DDef$MiscInfo.fuelPercentage": "fuel.level", "DDef$MiscInfo.throttlePos": "engine.throttle",
    "DDef$MiscInfo.mLeftFrontDoor": "door.front_left", "DDef$MiscInfo.mRightFrontDoor": "door.front_right",
    "DDef$MiscInfo.mLeftBackDoor": "door.rear_left", "DDef$MiscInfo.mRightBackDoor": "door.rear_right", "DDef$MiscInfo.mTailBoxDoor": "door.trunk",
    "DDef$MiscInfo.mLeftSafetyBelt": "seatbelt.driver",
    "DDef$CarInfo.mCurrentSpeed": "vehicle.speed", "DDef$CarInfo.mRotationlSpeed": "engine.rpm", "DDef$CarInfo.mTotalMileage": "vehicle.odometer",
    "DDef$CarInfo.mLeftFrontDoor": "door.front_left", "DDef$CarInfo.mRightFrontDoor": "door.front_right",
    "DDef$CarInfo.mLeftBackDoor": "door.rear_left", "DDef$CarInfo.mRightBackDoor": "door.rear_right",
    "DDef$CarInfo.mTailBoxDoor": "door.trunk", "DDef$CarInfo.mHoodBoxDoor": "door.hood", "DDef$CarInfo.mHandbrake": "handbrake",
    "DDef$CarInfo.mLeftTurnLight": "turn.left", "DDef$CarInfo.mRightTurnLight": "turn.right", "DDef$CarInfo.mFCoolantTemp": "engine.coolant_temp",
    "DDef$CarInfo.miOilTemp": "engine.oil_temp", "DDef$CarInfo.mBatteryVoltage": "battery.voltage", "DDef$CarInfo.mfVoltage": "battery.voltage",
    "DDef$CarInfo.mSafetyBelt": "seatbelt.driver",
    "HvacInfo.outsideTemp": "outside.temp", "HvacInfo.acOnOff": "hvac.ac", "HvacInfo.airOnOff": "hvac.power",
    "HvacInfo.airRecircOnOff": "hvac.recirculation", "HvacInfo.frontDefrostOnOff": "hvac.defrost_front",
    "HvacInfo.rearDefrostOnOff": "hvac.defrost_rear", "HvacInfo.dualOnOff": "hvac.dual", "HvacInfo.autoLight1": "hvac.auto",
    "HvacInfo.frontLeftTemp": "hvac.temp_left", "HvacInfo.frontRightTemp": "hvac.temp_right", "HvacInfo.frontWindLevel": "hvac.fan",
    "HvacInfo.flSeatWarmerLevel": "hvac.seat_heat_left", "HvacInfo.frSeatWarmerLevel": "hvac.seat_heat_right",
    "DDef$OutTemputerInfo.mOutCTemp": "outside.temp",
    "SteerWheelInfo.eps": "steering.angle",
    "LightInfo.leftDirectionIndicator": "turn.left", "LightInfo.rightDirectionIndicator": "turn.right",
    "DDef$VerInfo.mVersion": "box.version",
}
for pos, car in (("front_left", "frontLeft"), ("front_right", "frontRight"), ("rear_left", "rearLeft"), ("rear_right", "rearRight")):
    ROLES[f"TpmsInfo.{car}TirePreValue"] = f"tpms.{pos}.pressure"
    ROLES[f"TpmsInfo.{car}TireTempValue"] = f"tpms.{pos}.temperature"
ROLES["RadarInfo.radarShowOnOff"] = "radar.shown"
# CarinfoGeneralBean (Car Info's « general info », about a hundred decoders): the same values as DDef$CarInfo's.
ROLES.update({
    "CarinfoGeneralBean.mRotationlSpeed": "engine.rpm", "CarinfoGeneralBean.mCurrentSpeed": "vehicle.speed",
    "CarinfoGeneralBean.mLeftTurnLight": "turn.left", "CarinfoGeneralBean.mRightTurnLight": "turn.right",
    "CarinfoGeneralBean.mREV": "gear.reverse", "CarinfoGeneralBean.mBackState": "gear.reverse",
    "CarinfoGeneralBean.mHandbrake": "handbrake", "CarinfoGeneralBean.mPark": "gear.park",
    "CarinfoGeneralBean.mILLLight": "lights.parking", "CarinfoGeneralBean.mACC": "ignition.acc",
    "CarinfoGeneralBean.mTotalMileage": "vehicle.odometer",
    "CarinfoGeneralBean.mRemainingMileage": "fuel.range", "CarinfoGeneralBean.mOutCarTemp": "outside.temp",
})

# Car Info's radar gives a distance step, 0 the nearest ring, the maximum and more = nothing drawn (its RadarView);
# LibreHU's radar roles are a proximity in %: level_signal. Kept with their label only when that maximum is not known.
RADAR_ROLES = {f"{z}{c}Distance": f"radar.{z}.{r}" for z in ("front", "rear")
               for c, r in (("Left", "left"), ("LeftMid", "left_center"), ("RightMid", "right_center"), ("Right", "right"))}
RADAR_ROLES.update({f"{z}{c}Distance": f"radar.{z}.{r}" for z in ("left", "right")
                    for c, r in (("Front", "front"), ("FrontMid", "front_center"), ("RearMid", "rear_center"), ("Rear", "rear"))})
TEMP_ROLES = {"frontLeftTemp": "hvac.temp_left", "frontRightTemp": "hvac.temp_right"}
SET_TEMP = (14, 33)
LABEL_ONLY = {f"RadarInfo.{z}{c}Distance" for z in ("front", "rear") for c in ("Left", "LeftMid", "RightMid", "Right")} | \
    {f"RadarInfo.{z}{c}Distance" for z in ("left", "right") for c in ("Front", "FrontMid", "RearMid", "Rear")}
# Electric power steering state (JAC Shuailing's only value), shown with its label.
LABEL_ONLY |= {"DDef$CarInfo.mbyEPAS"}
# A/C values LibreHU has no role for, shown with their label in the CAN tab (read by many decoders).
LABEL_ONLY |= {f"HvacInfo.{f}" for f in ("frontWindMode", "maxACOnOff", "maxDefrostOnOff", "rearAirOnOff", "autoRecircOnOff",
                                          "syncOnOff", "ecoOnOff", "rearTemp", "rearWindLevel", "rearWindMode",
                                          "flSeatBlowingLevel", "frSeatBlowingLevel")}

# An electric car's values: no LibreHU role yet (« battery.voltage » is the 12 V battery's), shown with their label and unit.
EV = {"mSocPercent": ("battery charge", "%"), "mBatteryVoltage": ("drive battery voltage", "V"),
      "mBatteryCurrent": ("drive battery current", "A"), "mBatteryAvgTemp": ("drive battery temperature", "°C"),
      "mRemainingChargingTime": ("charging time left", "min"), "mAvgFuelCont": ("average consumption", None),
      "mAirPower": ("A/C power", None), "mMotorSpeed": ("motor speed", "rpm"), "mMotorTorque": ("motor torque", "N·m")}
LABEL_ONLY |= {f"CarinfoGeneralBean.{f}" for f in EV}

UNITS = {"vehicle.speed": "km/h", "engine.rpm": "rpm", "outside.temp": "°C", "engine.coolant_temp": "°C", "engine.oil_temp": "°C",
         "fuel.range": "km", "vehicle.odometer": "km", "fuel.instant": "L/100 km", "fuel.average": "L/100 km", "fuel.level": "%",
         "engine.throttle": "%", "battery.voltage": "V", "steering.angle": "°", "hvac.temp_left": "°C", "hvac.temp_right": "°C"}

# Car Info's key names (mstrKeyCode) → the names LibreHU's profiles use (TWRP and the service read them).
KEYS = {
    "Volume_add": "volume +", "Volume_del": "volume -", "Volume_mute": "mute", "Media_next": "next", "Media_pre": "previous",
    "Src_mode": "mode", "Speech": "voice", "Phone_dial": "answer", "Phone_hang": "hang up", "Up": "up", "Down": "down",
    "Left": "left", "Right": "right", "Src_home": "home", "Src_navi": "navigation", "Power": "power", "Back": "back",
    "Enter": "enter", "Ok": "ok", "Media_play": "play / pause", "Media_pause": "play / pause", "Menu": "menu",
    "Src_radio": "radio", "Src_music": "music", "Src_phone": "phone", "Src_setting": "settings", "Src_bt": "bluetooth",
    "Src_set": "settings", "Set": "settings", "Src_eq": "EQ", "Src_info": "info", "Src_aux": "AUX", "Src_usb": "USB",
    "Src_dvd": "DVD", "Src_video": "video", "Radio_fm": "FM", "Radio_am": "AM", "Radio_as": "store stations",
    "Radio_step_next": "tune up", "Radio_step_pre": "tune down", "Seek_next": "seek up", "Seek_pre": "seek down",
    "Phone_PickHang": "answer / hang up", "Pickup_Mute": "answer / mute", "Phone_mute": "phone mute", "Phone_hold": "hold call",
    "Tv_power": "TV", "Air_Set": "climate", "ScreenOff": "screen off", "Blacklight": "backlight", "driving_set": "driving settings",
    "Center_Set": "car menu", "KEY_BackCar": "rear camera", "Avm": "around view", "avm_sw": "around view",
    "panorama_ui": "around view", "right_video": "right camera", "right_video_ui": "right camera", "right_video_cmd": "right camera",
    "Page_sw": "trip computer page", "Media_shuffle": "random", "Media_repeat": "repeat", "CAN_mute": "mute",
    **{f"Num{i}": str(i) for i in range(10)},
}
# A name on more codes than this is what the decoder answers for the codes it does not know.
MAX_CODES_PER_NAME = 8

# Car Info's file names (one per series) → the make. The Chinese makes are named from the protocol documents Car Info lists
# for them (« 东风风神 » for dffs…).
MAKES = {"citroen": "Citroën", "benz": "Mercedes-Benz", "vw": "Volkswagen", "volkswagen": "Volkswagen", "bmw": "BMW", "gmc": "GMC",
         "ds": "DS", "mg": "MG", "byd": "BYD", "baic": "BAIC", "jac": "JAC", "faw": "FAW", "gac": "GAC", "saic": "SAIC",
         "alfa": "Alfa Romeo", "landrover": "Land Rover", "mini": "MINI", "ssangyong": "SsangYong", "kia": "Kia",
         "amico": "AMICO", "bba": "BMW, Mercedes-Benz, Audi", "bj": "BAIC", "bjev": "BAIC BJEV", "cnhtc": "Sinotruk",
         "dffd": "Dongfeng Fengdu", "dffg": "Dongfeng Fengguang", "dffs": "Dongfeng Aeolus", "dffx": "Dongfeng Forthing",
         "dftl": "Dongfeng Tianlong", "gio": "GAC Trumpchi", "gpatton": "George Patton", "greatwall": "Great Wall",
         "hezhong": "Neta", "hongyan": "SAIC Hongyan", "ikco": "IKCO", "jiefang": "FAW Jiefang", "jmc": "JMC",
         "kinglong": "King Long", "knowbeans": "Zhidou", "leepmotor": "Leapmotor", "maple": "Maple", "nlmmotor": "New Longma",
         "oushang": "Changan Oshan", "phantom": "BAIC Huansu", "racing": "Ruichi", "saipa": "SAIPA", "samsung": "Renault Samsung",
         "senova": "BAIC Senova", "southeast": "Soueast", "swm": "SWM", "trumpchi": "GAC Trumpchi", "uaz": "UAZ",
         "vinfast": "VinFast", "yuejin": "SAIC Yuejin", "besturn": "FAW Bestune", "jinbei": "Jinbei", "haval": "Haval", "weiwang": "BAIC Weiwang", "man": "MAN", "gaz": "GAZ", "renaulttrucks": "Renault", "weltmeister": "WM Motor", "zhonghua": "Brilliance"}

# The folder of brands/ (one pack per folder) when LibreHU groups the makes.
FOLDERS = {"hyundai": "hyundai-kia", "kia": "hyundai-kia", "peugeot": "psa", "citroen": "psa", "ds": "psa", "vw": "volkswagen",
           "skoda": "volkswagen", "seat": "volkswagen"}

# Makes built on another make's platform: when Car Info has no decoder for a car, that make's decoder for the same box.
FAMILIES = {"lada": "renault", "dacia": "renault", "samsung": "renault", "cadillac": "chevrolet", "buick": "chevrolet",
            "gmc": "chevrolet", "hummer": "chevrolet", "lincoln": "ford", "baic": "bj", "bjev": "bj", "isuzu": "jmc"}

# Not cars: Car Info's rear seat screens, site machines and scooters.
NOT_CARS = {"other", "reardisplay", "klyde", "default"}


# The cars only canbus_us.db lists: the name each is sold under (names.json).
NAMES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "names.json"), encoding="utf-8"))
# Cars Car Info does not list, found through the box's reference in another maker's car list (samebox.json).
SAME_BOX = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "samebox.json"), encoding="utf-8"))
DB_TRIMS = {"all": "all trims", "high": "high trim", "low": "low trim", "medium": "medium trim", "medium low": "medium-low trim",
            "medium & low": "medium-low trim", "medium high": "medium-high trim", "top": "top trim", "compatible": "all trims"}


# What the English menu writes otherwise than the rest of the catalogue.
DB_WORDS = [(r"\s*[（(]\s*", " ("), (r"\s*[）)]", ")"), (r"reserved? (the )?host and dsp", "factory unit and DSP kept"),
            (r"do not reserve (the )?host|dismantle (the )?host", "factory unit removed"), (r"reserved? (the )?host", "factory unit kept"),
            (r"\bkepp cd\b", "CD player kept"), (r"\boversea\b", "export"), (r"\bhvac\b", "A/C"), (r"\bAIRCORSS\b", "Aircross"),
            (r"(\d)\s*[~\-_]\s*(now|present|至今)", r"\1-now"), ("~", "-")]


def db_text(t):
    for a, b in DB_WORDS:
        t = re.sub(a, b, t or "", flags=re.I)
    return t.strip()


def named(rows, known):
    """Rows of canbus_us.db: the model's name from names.json, its make when the app files it under another one's."""
    for r in rows:
        if not r.get("db"):
            continue
        k = f"{r['xml'].rsplit('.', 1)[0].lower()}:{r['model']}"
        box = f"{k}:{(r.get('boxName') or '').lower()}"
        n = NAMES.get(f"{box}:{r['year']}") or NAMES.get(box) or NAMES.get(k)
        if n and (r["series"], r["model"]) not in known:
            if isinstance(n, list):
                r["make"], n = n
                if make_of(r["xml"])[0] in NOT_CARS:
                    r["xml"] = r["make"]
            r["modelName"] = n
        make = make_of(r.get("make") or r["xml"])[1]
        m = db_text(r["modelName"])
        m = re.sub(rf"^({re.escape(make)}|{re.escape(r['seriesName'])})\s+(?=\S)", "", m, flags=re.I)  # « Audi Audi Q5 »
        r["modelName"] = "(any model)" if m.lower() == "compatible" else m
        r["yearName"] = re.sub(r"compati?a?ble|current", "", db_text(r.get("yearName")), flags=re.I).strip()
        r["configName"] = DB_TRIMS.get(re.sub(r"[\s\-]+", " ", (r.get("configName") or "").strip().lower()), db_text(r.get("configName")))
    return rows


def make_of(xml):
    k = xml.rsplit(".", 1)[0].lower()
    if k.endswith("ver") and k != "landrover":  # the second file of a make (« nissanver.xml »)
        k = k[:-3]
    k = {"ssongyong": "ssangyong"}.get(k, k)
    return k, MAKES.get(k, k[:1].upper() + k[1:])


def trim(name):
    n = (name or "").strip()
    t = {"cfg_all": "all trims", "cfg_high": "high trim", "cfg_low": "low trim", "cfg_medium": "medium trim",
         "cfg_medium_low": "medium-low trim", "cfg_medium_high": "medium-high trim", "兼容": "all trims"}
    return t.get(n.lower(), t.get(n, n.replace("_", " ")))


def variant_name(row):
    k, make = make_of(row.get("make") or row["xml"])
    model = (row.get("modelName") or "").replace("_", " ").strip()
    if k == "bba":  # one box for the three German makes: NTG (Mercedes-Benz), A4L / Q3 (Audi), CCC / CIC / NBT / EVO (BMW)
        make = "Mercedes-Benz" if model.lower().startswith("ntg") else "Audi" if model.lower().startswith("a") else "BMW"
    if k == "besturn" and not row.get("db"):
        make = "Besturn"  # the names already published: a head unit keeps its car by its name
    year = (row.get("yearName") or "").replace("_", "-").strip()
    name = re.sub(r"\s+", " ", f"{make} {model} {year}, {trim(row.get('configName'))}").strip(" ,")
    return name.replace(" ,", ",") if row.get("db") else name


# --- One message of the probe → LibreHU signals ---------------------------------------------------------------------


def noisy(spec):
    """No real scale: a slope found in noise, or none at all (a value that never moves)."""
    return abs(spec.get("factor", 1.0)) < 1e-3


def num(x):
    x = round(float(x), 4)
    return int(x) if x == int(x) else x


def signal_of(role, spec, label):
    """A LibreHU signal from a probe spec, or None when the engine cannot read it the same way."""
    s = {"start_byte": int(spec.get("start_byte", 0))}
    kind = spec.get("kind")
    if kind == "complex":
        return None
    if kind == "flag" or (kind == "table" and set(map(str, spec.get("values", {}).values())) <= {"0", "1", "True", "False"} and "bit" in spec):
        bit = int(spec.get("bit", 0))
        if bit not in range(8):
            return None
        s["bits"] = {label: ({"bit": bit, "role": role} if role else bit)}
        return s
    if kind == "table":
        vals = {str(k): v for k, v in spec.get("values", {}).items()}
        if not vals or len(vals) > 64:
            return None
        if "mask" in spec and spec["mask"] not in (255,):
            s["mask"] = "0x%X" % int(spec["mask"])
        elif 0 < int(spec.get("bit_length") or 8) < 8:
            # The table is keyed by these bits, not by the whole byte.
            s["start_bit"], s["bit_length"] = int(spec.get("bit", 0)), int(spec["bit_length"])
        nums = [v for v in vals.values() if isinstance(v, (int, float))]
        if len(nums) == len(vals):
            # Numbers by raw value: kept when they are the raw value (a plain byte), else as labels.
            if all(float(v) == float(k) for k, v in vals.items()):
                if role:
                    s["role"] = role
                s["label"] = label
                return s
        s["values"] = {k: str(v) for k, v in vals.items()}
        s["label"] = label
        return s
    size = int(spec.get("size", 1))
    if size not in range(1, 9):
        return None
    if size > 1:
        s["size"] = size
        if spec.get("endian") == "little":
            s["endian"] = "little"
    bl = spec.get("bit_length")
    if bl and bl != size * 8:
        s["start_bit"] = int(spec.get("bit", 0))
        s["bit_length"] = int(bl)
    if noisy(spec):
        return None
    if spec.get("factor", 1.0) != 1.0:
        s["factor"] = round(float(spec["factor"]), 6)
    if spec.get("offset", 0.0):
        s["offset"] = round(float(spec["offset"]), 4)
    if spec.get("signed"):
        s["signed"] = True
    if spec.get("sign_magnitude"):
        s["sign_magnitude"] = True
    if "max_raw" in spec:
        # The engine compares the value, not the raw byte.
        s["max_value" if spec.get("factor", 1.0) > 0 else "min_value"] = \
            num(spec["max_raw"] * float(spec.get("factor", 1.0)) + float(spec.get("offset", 0.0)))
    if role == "outside.temp":
        outside_temp(s, size, bl)
    if role in TEMP_ROLES.values():
        # Read without its table (level_signals): only what a car's knob can be set to, codes and °F left out.
        s["min_value"], s["max_value"] = SET_TEMP
        ends = [x * float(spec.get("factor", 1.0)) + float(spec.get("offset", 0.0)) for x in (0, 2 ** (bl or size * 8) - 1)]
        if not s.get("signed") and min(max(ends), SET_TEMP[1]) - max(min(ends), SET_TEMP[0]) < 5:
            return None  # two bits (0 to 3): no temperature a car can be set to
    if role:
        s["role"] = role
        if UNITS.get(role):
            s["unit"] = UNITS[role]
    s["label"] = label
    return s


# Outside temperatures no car shows: the byte says something else (not received yet, no sensor).
OUTSIDE = (-50, 70)


def outside_temp(s, size, bl):
    """The limits of an outside temperature, on the signal [s] of [size] bytes ([bl] bits)."""
    f, o = s.get("factor", 1.0), s.get("offset", 0.0)
    if s.get("signed") and o <= -30:
        # The sign and the offset both: Car Info's byte overflows (24 °C shown as -104), the box counts from the offset up.
        del s["signed"]
    lo, hi = s.get("min_value"), s.get("max_value")
    if hi is not None and hi < 45:
        hi = None  # Car Info stops at 23 °C (its byte overflows, or a limit made for another factor): the box does not
    s["min_value"] = OUTSIDE[0] if lo is None else max(lo, OUTSIDE[0])
    s["max_value"] = OUTSIDE[1] if hi is None else min(hi, OUTSIDE[1])
    if size == 1 and f > 0 and -50 <= o <= -40 and "signed" not in s and "sign_magnitude" not in s:
        s["invalid"] = [0]  # the bottom of the scale: a box that has no temperature yet sends 00


# --- Set temperatures and radar steps, from the value of each raw byte (infer.details) -------------------------------


def line_of(pts):
    """(a, b, raws on it) of the line y = a*raw + b most of the points {raw: y} are on; None without 3 of them on one."""
    xs = sorted(pts)
    votes = collections.Counter()
    for x1, x2 in zip(xs, xs[1:]):
        a = (pts[x2] - pts[x1]) / (x2 - x1)
        if abs(a) > 1e-6:
            votes[(round(a, 4), round(pts[x1] - a * x1, 3))] += 1
    for (a, b), _ in votes.most_common(1):
        on = [x for x in xs if abs(a * x + b - pts[x]) < 0.02]
        if len(on) >= 3:
            return a, b, on
    return None


def condition(when):
    """The other bytes a value was read with, as a formula; None when too many count (a whole byte, a type: for one)."""
    if sum(bin(m).count("1") if m != 255 else 1 for _, m, _ in when) > 4:
        return None
    return " && ".join(f"D{b} == {v}" if m == 255 else f"(D{b} & {m}) == {v}" for b, m, v in when)


def raw_of(mask):
    return "raw" if mask == 255 else f"(raw & {mask})"


def table_values(t):
    """(mask, {raw: value or None}) of a table of infer.levels, one line per value of the bits that count."""
    vals = {r: None for r in range(256)}
    vals.update({int(k): float(v) for k, v in t["values"].items()})
    mask = 255
    for bit in (1 << b for b in range(8)):
        if all((vals[r] or 0) == (vals[r ^ bit] or 0) for r in range(256)):
            mask &= ~bit
    return mask, {r: vals[r] if vals[r] is not None else vals[r | 255 & ~mask] for r in range(256) if r & ~mask == 0}


def longest(raws, on):
    """The longest run of [raws] (sorted) that are in [on], a hole of 4 at most between two of them."""
    best, run, hole = [], [], 0
    for r in raws:
        if r in on:
            run, hole = run + [r], 0
        elif run:
            hole += 1
            if hole > 4:
                run = []
        if len(run) > len(best):
            best = run
    return best


def half_bit(vals, w0, w1):
    """(formula, {number of the formula: value}, {that number: raw byte}) when one bit of the byte adds a constant (half a degree) to the others."""
    for k in range(7, -1, -1):
        bit = 1 << k
        both = [(r, vals[r | bit] - y) for r, y in vals.items()
                if not r & bit and y is not None and vals.get(r | bit) is not None and w0 <= y <= w1 and w0 <= vals[r | bit] <= w1]
        line = line_of({r: vals[r] for r, _ in both}) if len(both) >= 8 else None
        if line and all(abs(h - both[-1][1]) < 0.02 for _, h in both):
            up = both[-1][1] / line[0]
            if 0 < abs(up) < 1:
                rest = 255 & ~bit
                back = {(r & rest) + bool(r & bit) * num(up): r for r in vals}
                return f"(raw & {rest}) + bit(raw, {k}) * {num(up)}", {n: vals[r] for n, r in back.items()}, back
    return None


def pieces(want):
    """{raw: whole number or None} as a formula by ranges of raw values, a line or one number on each; None when too many."""
    out, x, last = [], 0, max(want)
    while x <= last:
        e = x
        if want[x] is None:
            while e < last and want[e + 1] is None:
                e += 1
            f = "0"
        else:
            k = want[x + 1] - want[x] if x < last and want[x + 1] is not None else 0
            k = k if k in (0, 1, 2) else 0
            while e < last and want[e + 1] is not None and want[e + 1] - want[e] == k:
                e += 1
            c = want[x] - k * x
            f = str(c) if not k or e == x else ("raw" if k == 1 else f"raw * {k}") + (f" {'+' if c > 0 else '-'} {abs(c)}" if c else "")
            f = str(want[x]) if e == x else f
        out.append(f"raw <= {e} ? {f}" if e < last else f)
        x = e + 1
    return " : ".join(out) if len(out) <= 12 else None


def temp_pieces(vals, code, t, cond, raw):
    """The signal of a scale in several parts (GM's codes after its scale, two scales in one byte): halves of a degree."""
    w0, w1 = max(t.get("min", 18.0), 14.0), min(t.get("max", 26.0), 33.0)
    count = collections.Counter(vals.values())
    want = {x: int(2 * y) if y and w0 <= y <= w1 and count[y] <= 4 and 2 * y == int(2 * y) and x not in code else None for x, y in vals.items()}
    on = [y for y in want.values() if y is not None]
    lo, hi = min(on) - 1, max(on) + 1
    want.update({x: lo if n == "LO" else hi for x, n in code.items()})
    expr = pieces(want) if len(want) == max(want) + 1 else None
    if not expr:
        return None
    s = {"start_byte": int(t["byte"]), "expr": re.sub(r"\braw\b", raw, expr)}
    if cond:
        s["when"] = cond
    used = set(code.values())
    s.update(factor=0.5, min_value=num((lo if "LO" in used else min(on)) / 2), max_value=num((hi if "HI" in used else max(on)) / 2))
    if used:
        s["values"] = {str(k): n for k, n in ((lo, "LO"), (hi, "HI")) if n in used}
    return s


def temp_signal(t, role):
    """(signal, None) or (None, why not) of a set temperature: Car Info's number, « LO » and « HI » as it shows them."""
    mask, vals = table_values(t)
    lo, hi = t.get("min", 18.0), t.get("max", 26.0)
    step = hi <= 17  # a step of the car's knob (1 to 7, 1 to 16), not degrees
    # The limits of a decoder that sets none (18 to 26 °C) are narrower than cars': a little room around.
    r0, r1 = (lo, hi) if step else (max(lo, 15.0), min(hi, 33.0))
    w0, w1 = (lo, hi) if step else (max(min(lo, 15.0), 14.0) - 1, min(max(hi, 32.0), 33.0) + 1)
    raw, back = raw_of(mask), {}
    half = None if step else half_bit(vals, w0, w1)
    if half:
        raw, vals, back = half  # from here the formula's number stands for the raw byte: whole ones and halves
    raws = sorted(vals)
    pairs = [] if step or half else [(vals[x], vals.get(x + 1)) for x in raws if x % 2 == 0 and vals[x] and w0 <= vals[x] <= w1]
    if len(pairs) > 8 and sum(y == z == int(y) for y, z in pairs) >= len(pairs) - 1:
        # The decoder cuts the half degree off (raw / 2 in whole numbers): given back.
        vals = {x: y + 0.5 if y and x % 2 and w0 <= y <= w1 else y for x, y in vals.items()}
    line = line_of({x: y for x, y in vals.items() if y is not None and w0 <= y <= w1})
    if line is None or line[0] < 0:
        return None, "set temperature not on one line"
    a, b, on = line
    on = longest(raws, set(on))
    first, last = a * on[0] + b, a * on[-1] + b
    if last - first < 0.6 * (r1 - r0):
        return None, "set temperature not on one line"
    cond = condition(t.get("when") or [])
    if cond is None:
        return None, "set temperature that depends on too many other bits"
    code = {}
    for x, y in vals.items():
        if x not in on and y and not step and abs(a * x + b - y) >= 0.02 and not lo <= y <= hi:
            code[x] = "LO" if y < lo else "HI"
    for name in ("LO", "HI"):
        mine = [x for x, n in code.items() if n == name]
        # Too many: what the decoder answers for every other value. Below and above the scale: only its own side.
        if len(mine) > 4:
            mine = []
        elif min(mine, default=0) < on[0] and max(mine, default=0) > on[-1]:
            mine = [x for x in mine if (x < on[0]) == (name == "LO")]
        code = {x: n for x, n in code.items() if n != name or x in mine}
    # A « LO » or « HI » code reads as the number Car Info gives it (LO = 14.0), so that number and text agree; as the
    # step after the end of the scale when that number is a real temperature, or far from the scale.
    seen, expr, texts = [first, last], "", {}
    for x, name in sorted(code.items()):
        to = round((vals[x] - b) / a)
        if to in on and 15.5 < vals[x] < 32 or not first - 2 <= vals[x] <= last + 2:
            to = round(((first - a if name == "LO" else last + a) - b) / a)
        seen.append(a * to + b)
        texts[to] = name
        if to != x:
            expr += f"{'raw' if back else raw} == {back.get(x, x)} ? {to} : "
    if not step and not half:
        # Values of the scale the line does not give, or that it says « LO » or « HI » for: by parts.
        count = collections.Counter(vals.values())
        w = max(lo, 14.0), min(hi, 33.0)
        if any(y and w[0] <= y <= w[1] and count[y] <= 4 and x not in code and (x in texts or not first <= a * x + b <= last
                                                                               or abs(a * x + b - y) >= 0.02) for x, y in vals.items()):
            s = temp_pieces(vals, code, t, cond, raw)
            if s:
                s.update(role=role, unit="°C")
                return s, None
    none = [x for x in raws if x not in on and x not in code and x not in texts and min(seen) - 0.01 <= a * x + b <= max(seen) + 0.01
            and not (vals[x] and abs(a * x + b - vals[x]) < 0.02)]
    if len(none) > 16 or any(x != int(x) for x in none):
        return None, "set temperature with too many codes without a value"
    s = {"start_byte": int(t["byte"])}
    if expr or back:
        s["expr"] = expr + raw
    elif mask != 255:
        s["mask"] = "0x%X" % mask
    if cond:
        s["when"] = cond
    if a != 1:
        s["factor"] = num(a)
    if b:
        s["offset"] = num(b)
    s["min_value"], s["max_value"] = num(min(seen)), num(max(seen))
    if none:
        s["invalid"] = [int(x) for x in none]
    if texts:
        s["values"] = {str(k): texts[k] for k in sorted(texts)}
    if not step:
        s.update(role=role, unit="°C")
    return s, None


def level_signal(t, role):
    """(signal, None) or (None, why not) of a radar step: its proximity in %, 0 when Car Info draws nothing."""
    top = t.get("max")
    if not top or top < 2:
        return None, "radar without its maximum"
    mask, vals = table_values(t)
    raws = sorted(vals)
    near = {x: y for x, y in vals.items() if y is not None and 0 <= y < top}
    # The step most raw values have is what the decoder answers for those it does not know: kept once, after the others.
    usual, n = collections.Counter(near.values()).most_common(1)[0] if near else (None, 0)
    if n >= len(raws) / 2:
        known = [x for x in near if near[x] != usual]
        after = [x for x in raws if known and x > known[-1] and near.get(x) == usual][:1]
        near = {x: near[x] for x in sorted(known + after)}
    # 00 is no obstacle where 01 is the nearest step and 00 another one (0 cm where the decoder says the nearest for both),
    # and so are the last codes of the byte, after values nothing is drawn for.
    if len(raws) > 2 and near.get(raws[1]) == 0 and near.get(0):
        del near[0]
    if mask == 255 and 253 not in near:
        near = {x: y for x, y in near.items() if x < 254}
    steps = set(near.values())
    if len(steps) < min(3, top) or max(steps) < top / 2 - 1:
        return None, "radar without enough steps"
    cond = condition(t.get("when") or [])
    if cond is None:
        return None, "radar that depends on too many other bits"
    raw, xs = raw_of(mask), sorted(near)
    a = (near[xs[1]] - near[xs[0]]) / (xs[1] - xs[0])
    b = near[xs[0]] - a * xs[0]
    # (Levels in the high bits, 1/64 a step: a stair, no factor to round.)
    if a and num(a) == a and xs == raws[raws.index(xs[0]):raws.index(xs[-1]) + 1] and all(abs(a * x + b - near[x]) < 0.02 for x in xs):
        # On one line: 100 % at step 0, 0 % at the maximum.
        k, base = num(a * 100 / top), num(100 - b * 100 / top)
        if k == int(k) and base == int(base):
            pct = (f"{base} " if base else "") + ("- " if k > 0 else "+ " if base else "") + f"{raw} * {abs(k)}"
        else:
            level = raw if a == 1 else f"{raw} * {num(a)}"
            level = f"({num(b)} - {raw})" if a == -1 else f"({level} {'+' if b > 0 else '-'} {num(abs(b))})" if b else level
            pct = f"100 - {level} * 100 / {num(top)}"
        test = f"{raw} >= {xs[0]} && {raw} <= {xs[-1]} ? {pct} : 0"
    else:
        # A stair (a distance cut into steps): one test per step.
        stairs = []
        for x in raws:
            pct = num(round(100 - near[x] * 100 / top, 1)) if x in near else 0
            if stairs and stairs[-1][1] == pct:
                stairs[-1][0] = x
            else:
                stairs.append([x, pct])
        if len(stairs) > 18:
            return None, "radar steps not in order"
        test = "".join(f"{raw} <= {x} ? {pct} : " for x, pct in stairs[:-1]) + str(stairs[-1][1])
    s = {"start_byte": int(t["byte"]), "expr": test, "role": role, "unit": "%"}
    if cond and any(m == 255 for _, m, _ in t["when"]):
        s["when"] = cond  # another kind of message: no value
    elif cond:
        s["expr"] = f"{cond} ? ({test}) : 0"  # sensors off: nothing seen
    return s, None


def wheel_keys(cmd, m, names=None):
    """The steering wheel (or front panel) keys of a message; [names]: Car Info's name of each code (infer.key_names)."""
    code = next((v for k, v in m.items() if k.endswith("WheelKeyInfo.mKeyCode")), None)
    if not code or code.get("kind") == "complex":
        return None
    wk = {"cmd": "0x%02X" % cmd, "code_byte": int(code.get("start_byte", 0))}
    st = next((v for k, v in m.items() if k.endswith("WheelKeyInfo.mKeyStatus")), None)
    if st and st.get("kind") == "table" and int(st.get("start_byte", -1)) != wk["code_byte"]:
        pressed = sorted(int(k) for k, v in st.get("values", {}).items() if v in (1, True, "1"))
        if pressed and len(pressed) < 255:
            wk["state_byte"] = int(st["start_byte"])
            wk["pressed"] = pressed[:8]
    names = {int(k): v for k, v in (names or {}).items()}
    count = collections.Counter(names.values())
    out = {str(k): KEYS.get(v, v.replace("_", " ").lower()) for k, v in sorted(names.items()) if count[v] <= MAX_CODES_PER_NAME}
    if out:
        wk["names"] = out
    return wk


def label_of(field):
    f = re.sub(r"^m(by|b|i|f|str)?(?=[A-Z])", "", field)
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", f).lower()


def engine_of(partial_frames, msgs, panel=None):
    """The engine a profile asks for: 2.7 for the frames without all their parts, 2.4 for a second key message, 2.1 for formulas."""
    formulas = any("expr" in s or isinstance(s.get("when"), str) for m in msgs.values() for s in m["signals"].values())
    return ">=2.7" if partial_frames else ">=2.4" if panel else ">=2.1" if formulas else ENGINE


def cmd_of(key):
    """A command of the probe ("0x38"; a Java byte the decoder registered signed: "0x-10" = 0xF0)."""
    return int(key.replace("0x-", "-0x"), 16) & 0xFF


def level_signals(m, det, drops):
    """{role: signal} of a message's set temperatures and radar steps; why the others are not there goes to [drops]."""
    out = {}
    for kind, roles, make in (("temps", TEMP_ROLES, temp_signal), ("radar", RADAR_ROLES, level_signal)):
        for f, t in det.get(kind, {}).items():
            top = infer.RADAR.get(f, (None, None))[1]
            if top and any(k.endswith("RadarInfo." + top) for k in m):
                sig, why = None, "radar whose maximum moves"
            else:
                sig, why = make(t, roles[f])
            if sig:
                sig["label"] = label_of(f) + ("" if "role" in sig else " step")
                out[roles[f]] = sig
            else:
                drops[why] += 1
    return out


def is_wheel(keys):
    """A steering wheel's message: codes 1 and 2 are the volume in nearly every box; a panel's 1 is its power button."""
    n = keys.get("names", {})
    return n.get("1") == "volume +" and n.get("2") == "volume -"


def messages_of(probe, drops=None):
    """(messages, the steering wheel's keys, the key message the wheel's took the place of, examples from Car Info's own
    tables: one set temperature, one radar step) of a probed decoder."""
    drops = collections.Counter() if drops is None else drops
    details = probe.get("details") or {}
    msgs, keys, panel, used, shown = {}, None, None, collections.Counter(), {}
    raw = {k: v for k, v in (probe.get("messages") or {}).items() if isinstance(v, dict) and "undecided" not in v}
    # Noise: a field read at the same place whatever the command, on most commands (Mazda's Raise decoder reads every
    # frame whose length byte is 0 or 12..120 as A/C info): dropped from every command, the command's own fields kept.
    def where(f, spec):
        return (f,) + tuple(spec.get(x) for x in ("start_byte", "size", "bit", "bit_length", "kind")) if isinstance(spec, dict) else (f,)

    seen = collections.Counter(where(f, spec) for v in raw.values() for f, spec in v.items())
    noise = {w for w, n in seen.items() if n > 32}
    # A field found on many commands (more than 8) is kept only where it is read at a place no other command has
    # (Mazda's outside temperature: 0x27 only, its other 28 places are the A/C info noise).
    names = collections.Counter(f for v in raw.values() for f in v)
    noise |= {w for w, n in seen.items() if n > 1 and names[w[0]] > 8}
    raw = {k: {f: spec for f, spec in v.items() if where(f, spec) not in noise} for k, v in raw.items()}
    raw = {k: v for k, v in raw.items() if v}
    for key, m in sorted(raw.items(), key=lambda kv: cmd_of(kv[0])):
        cmd = cmd_of(key)
        if keys and is_wheel(keys) and panel is None:
            # A front panel's message after the wheel's (Hiworld: 0x11 the wheel, 0x21 the panel).
            found = wheel_keys(cmd, m, details.get(key, {}).get("keys"))
            if found and not is_wheel(found) and len(found.get("names", {})) >= 3:
                panel = found
        if keys is None or not is_wheel(keys):
            # The first message with keys, or the wheel's when that one is the front panel's (kept: « keys »).
            found = wheel_keys(cmd, m, details.get(key, {}).get("keys"))
            if keys is None:
                keys = found
            elif found and is_wheel(found):
                keys, panel = found, keys
                if 0 < len(panel.get("names", {})) < 3:
                    panel = None  # a knob's: its codes come with a number of steps, up or down
        signals = {}
        levels = level_signals(m, details.get(key, {}), drops)
        # Two fields with the same role: always the same one, first the one whose « no value » codes are known.
        for fk, spec in sorted(m.items(), key=lambda kv: ("max_raw" not in kv[1], kv[0].rsplit(".", 1)[-1], kv[0])):
            if not isinstance(spec, dict):
                continue
            field = fk.split(":", 1)[-1]
            role = ROLES.get(field)
            if role is None and field.startswith("RadarInfo.") and RADAR_ROLES.get(field[10:]) in levels:
                role = RADAR_ROLES[field[10:]]
            if role is None and field not in LABEL_ONLY:
                continue
            what = role or field
            if used[(cmd, what)]:
                continue
            name = re.sub(r"[^a-z0-9_]", "_", (role or label_of(field.split(".", 1)[-1])).replace(".", "_").replace(" ", "_"))
            sig = levels.get(role) or signal_of(role, spec, label_of(field.split(".", 1)[-1]))
            if sig and role in levels and "role" not in sig:
                name = sig["label"].replace(" ", "_")
            if sig is None:
                drops[f"{role or field}: " + ("no scale" if spec.get("kind") is None else spec["kind"])] += 1
                continue
            used[(cmd, what)] += 1
            ev = EV.get(field.split(".", 1)[-1]) if field.startswith("CarinfoGeneralBean.") else None
            if ev:
                sig["label"], name = ev[0], ev[0].replace(" ", "_").replace("/", "").lower()
                if ev[1]:
                    sig["unit"] = ev[1]
            signals[name] = sig
            kind = "temps" if role in TEMP_ROLES.values() else "radar"
            if role in levels and kind not in shown:
                f = next(f for f, x in (TEMP_ROLES if kind == "temps" else RADAR_ROLES).items() if x == role)
                e = table_example("0x%02X" % cmd, name, sig, details[key][kind][f])
                if e:
                    shown[kind] = e
        if signals:
            msgs["0x%02X" % cmd] = {"name": "Message 0x%02X" % cmd, "signals": signals}
    return msgs, keys, panel, list(shown.values())


# --- Examples: a frame per message and what the engine must read in it ---------------------------------------------


def table_example(cmd, name, sig, t):
    """A set temperature or a radar step of Car Info's table (infer.levels), as an example the engine must read the same."""
    vals = {int(k): v for k, v in t["values"].items() if v is not None}
    if sig.get("unit") == "%":
        near = [x for x, v in vals.items() if v == 0]
        if not near or len(near) > 128:
            return None
        raw, value = near[-1], 100
    else:
        lo, hi = max(t.get("min", 18.0), sig["min_value"]), min(t.get("max", 26.0), sig["max_value"])
        inside = [x for x, v in sorted(vals.items()) if lo < v < hi and list(vals.values()).count(v) == 1]
        if not inside:
            return None
        raw = inside[len(inside) // 2]
        value = vals[raw]
    data = [0] * (max([int(t["byte"])] + [b for b, _, _ in t.get("when") or []]) + 1)
    for b, _, v in t.get("when") or []:
        data[b] |= v
    data[int(t["byte"])] = raw
    return {"cmd": cmd, "data": " ".join("%02X" % x for x in data), "expect": {name: num(round(value, 2))}}


def example_of(cmd, msg):
    for name, s in msg["signals"].items():
        if "expr" in s or "when" in s:
            continue
        if "bits" in s:
            label, b = next(iter(s["bits"].items()))
            bit = b["bit"] if isinstance(b, dict) else b
            data = [0] * (s["start_byte"] + 1)
            data[s["start_byte"]] = 1 << bit
            return {"cmd": cmd, "data": " ".join("%02X" % x for x in data), "expect": {label: True}}
        if "values" in s and "mask" not in s and "start_bit" not in s and s.get("size", 1) == 1:
            # A table: one of its raw values and the label the engine gives.
            k, v = next(iter(s["values"].items()))
            raw = int(k)
            if raw not in range(256):
                continue
            data = [0] * (s["start_byte"] + 1)
            data[s["start_byte"]] = raw
            return {"cmd": cmd, "data": " ".join("%02X" % x for x in data), "expect": {name: str(v)}}
        if "start_bit" in s and "values" not in s and "mask" not in s:
            # A bit field: its lowest bit set, the rest 0.
            size = s.get("size", 1)
            raw = 1 << s["start_bit"]
            data = [0] * (s["start_byte"] + size)
            bs = raw.to_bytes(size, "little" if s.get("endian") == "little" else "big")
            data[s["start_byte"]:s["start_byte"] + size] = list(bs)
            v = 1 * s.get("factor", 1.0) + s.get("offset", 0.0)
            if s.get("signed") and s["bit_length"] == 1 or 1 in s.get("invalid", []) or \
                    not s.get("min_value", v) <= v <= s.get("max_value", v):
                continue
            return {"cmd": cmd, "data": " ".join("%02X" % x for x in data), "expect": {name: round(v, 2)}}
        if "values" in s or "start_bit" in s or "mask" in s:
            continue
        size = s.get("size", 1)
        raw = 0x12 if size == 1 else 0x0123
        data = [0] * (s["start_byte"] + size)
        bs = raw.to_bytes(size, "little" if s.get("endian") == "little" else "big")
        data[s["start_byte"]:s["start_byte"] + size] = list(bs)
        v = raw * s.get("factor", 1.0) + s.get("offset", 0.0)
        if raw in s.get("invalid", []) or not s.get("min_value", v) <= v <= s.get("max_value", v):
            continue
        return {"cmd": cmd, "data": " ".join("%02X" % x for x in data), "expect": {name: round(v, 2)}}
    return None


# --- Car types, replayed by jvm.py (buildCarTypePacket of the decoder, for each car) -------------------------------


def car_types(src, cls, rows, box):
    """car name → data of the car type message, and that message's command and interval; ({}, None, None) without."""
    if not src:
        return {}, None, None
    import jvm
    import probe
    import resolve as R

    idx = INDEX.get(src) or INDEX.setdefault(src, jvm.Index(src))
    out, cmds, every = {}, collections.Counter(), None
    for row in rows:
        try:
            # A decoder of its own for each car: some read the car once, when they are made (HdToyotaProtocol), others at
            # each call, from the head unit's description.
            car = (row["box"], row["series"], row["model"], row["year"], row["config"], row["code"])
            d = probe.Decoder(idx, cls, R.describe(R.CarVM(idx, {}), *car))
            d.vm.current = R.describe(d.vm, *car)
            d.vm.steps = 0
            f = d.vm.invoke(d.obj, "buildCarTypePacket", [])
            if every is None:
                try:
                    d.vm.steps = 0
                    every = d.vm.invoke(d.obj, "getCarTypeIntervalTime", [])
                except Exception:
                    every = 0
        except Exception:
            continue
        if not isinstance(f, jvm.JArray):
            continue
        u = unframe(box, [x if isinstance(x, int) else 0 for x in f.items])
        if not u:
            continue
        cmds[u[0]] += 1
        out[variant_name(row)] = (u[0], u[1])
    if not cmds:
        return {}, None, None
    cmd = cmds.most_common(1)[0][0]
    return {k: d for k, (c, d) in out.items() if c == cmd}, cmd, every if isinstance(every, int) and every > 0 else None


def new_cars(src, prof, rows):
    """The cars only the app's database or code names, added to a hand-made profile with their car type; how many."""
    have = {v["name"].lower() for v in prof["variants"]}
    rows = [r for r in rows if variant_name(r).lower() not in have]
    by_cls = collections.defaultdict(list)
    for r in rows:
        by_cls[r["protocol"]].append(r)
    send = next((s for s in prof.get("link", {}).get("send", []) if s["name"] == "car type"), None)
    new = {}
    for cls, crow in by_cls.items():
        types, cmd, _ = car_types(src, cls, crow, prof["box"]) if send else ({}, None, None)
        for n in {variant_name(r) for r in crow}:
            new[n] = {"name": n}
            if n in types and cmd == int(send["cmd"], 16):
                new[n]["send"] = {"car type": " ".join("%02X" % x for x in types[n])}
    prof["variants"] += [new[n] for n in sorted(new)]
    return len(new)


INDEX = {}
# What the end of a car's name means, said in its profile's description.
MARKS = {"same protocol": "have no decoder in Car Info: their box maker's protocol document is the one this decoder implements.",
         "guessed": "have no decoder in Car Info: this one is their make's with the same box maker, never checked for them.",
         "same box": "are not in Car Info: another maker's car list gives them the box of cars this decoder reads."}


# --- Main -----------------------------------------------------------------------------------------------------------


def hand_made(brands):
    """Decoder classes the hand-made profiles already cover (named in their descriptions)."""
    out = {"HdRenaultProtocolLNP002"}
    if brands and os.path.isdir(brands):
        for root, _, files in os.walk(brands):
            for f in files:
                if f.endswith(".json"):
                    t = json.load(open(os.path.join(root, f), encoding="utf-8")).get("description", "")
                    if t.startswith("Generated by"):
                        continue  # one of ours: written again
                    out.update(re.findall(r"\b([A-Z][A-Za-z0-9]*Protocol[A-Za-z0-9_]*)\b", t))
    return out


def ids_of(brands):
    """Decoder → (id, folder) of the generated profiles already published: a head unit keeps its car by the profile's id."""
    out = {}
    for root, _, files in os.walk(brands or ""):
        for f in files:
            if f.endswith(".json"):
                p = json.load(open(os.path.join(root, f), encoding="utf-8"))
                m = re.match(r"Generated by .*? from the decoder (\S+) of ", p.get("description", ""))
                if m:
                    out[m[1]] = (p["id"], os.path.relpath(root, brands))
    return out


def main():
    a = sys.argv[1:]
    probe_dir, resolve_json, out_dir = a[0], a[1], a[2]
    src = a[a.index("--src") + 1] if "--src" in a else None
    brands = a[a.index("--brands") + 1] if "--brands" in a else None
    receive = json.load(open(a[a.index("--receive") + 1], encoding="utf-8")) if "--receive" in a else {}
    all_rows = json.load(open(resolve_json, encoding="utf-8"))
    named(all_rows, {(r["series"], r["model"]) for r in all_rows if not r.get("db")})
    out_profiles = {}
    rows = [r for r in all_rows if r.get("protocol")]
    by_cls = collections.defaultdict(list)
    for r in rows:
        by_cls[r["protocol"]].append(r)
    skip = hand_made(brands)
    published = ids_of(brands)
    report = collections.defaultdict(list)
    drops = collections.Counter()
    made = 0
    cars = 0
    for f in sorted(os.listdir(probe_dir)):
        if not f.endswith(".json"):
            continue
        p = json.load(open(os.path.join(probe_dir, f), encoding="utf-8"))
        cls = p["class"]
        short = cls.rsplit(".", 1)[-1]
        if short in skip:
            report["hand-made profile"].append(short)
            continue
        # The box type: the one of getPacket's frames when the decoder's deframer also takes it from the box (receive.py),
        # else the one it takes; a framing of its own when the box sends otherwise than the head unit (OWN_FRAMINGS).
        box = box_type(p.get("frame_example"))
        accepts = receive.get(cls, {}).get("accepts")
        own = None
        if short in OWN_FRAMINGS:
            box, out_box, own = OWN_FRAMINGS[short]
        elif accepts and box not in accepts:
            box = p["rx"] if p.get("rx") in accepts else accepts[0]
        if box is None:
            report["framing without a LibreHU box type"].append(short)
            continue
        msgs, keys, panel, shown = messages_of(p, drops)
        if box in STARTS:
            # A head-less box only frames the commands it starts with (CYT's Ford box: 55, 57).
            msgs = {k: m for k, m in msgs.items() if int(k, 16) in STARTS[box]}
            if keys and int(str(keys["cmd"]), 16) not in STARTS[box]:
                keys = None
            panel = None
        if not msgs and not keys:
            report["nothing LibreHU reads"].append(short)
            continue
        crow = by_cls.get(cls, [])
        if not crow:
            report["no car in the catalogue"].append(short)
            continue
        mk = collections.Counter(make_of(r.get("make") or r["xml"])[0] for r in crow).most_common(1)[0][0]
        if mk in NOT_CARS:
            report["not a car"].append(short)
            continue
        pid, folder = published.get(short) or (None, FOLDERS.get(mk, mk))
        pid = pid or re.sub(r"[^a-z0-9-]", "", f"{mk}-{short.lower().replace('protocol', '').strip('_')}")[:60]
        bauds = collections.Counter(r.get("baudrate") for r in crow if r.get("baudrate") in (9600, 19200, 38400, 57600, 115200))
        baud = bauds.most_common(1)[0][0] if bauds else 38400
        types, tcmd, every = car_types(src, cls, crow, out_box if own else box)
        link = {"ack": box in ("hiworld", "raise"), "send": []}
        if box in ("raise", "raise-fd"):
            link["send"].append({"name": "connect", "cmd": "0x81", "data": "01", "first_ms": 500, "every_ms": 0})
        if tcmd is not None and types:
            link["send"].append({"name": "car type", "cmd": "0x%02X" % tcmd, "data": "", "first_ms": 1000,
                                 "every_ms": int(every) if every and every >= 500 else (30000 if box == "hiworld" else 1000)})
        names = sorted({variant_name(r) for r in crow})
        variants = []
        for n in names:
            v = {"name": n}
            if n in types:
                v["send"] = {"car type": " ".join("%02X" % x for x in types[n])}
            variants.append(v)
        profile = {
            "format": "librehu-can-vehicle", "version": 2, "engine": engine_of(own or box in RX_BOXES, msgs, panel), "id": pid,
            "name": f"{make_of(crow[0].get('make') or crow[0]['xml'])[1]} ({short})",
            "description": f"Generated by LibreHU-car-profiles tools/carinfo from the decoder {short} of {APP}, replayed without "
                           f"running the app. NEVER TRIED ON A CAR: check every value before relying on it. Box: {box}.",
            "box": box, "baud": baud, "link": link, "variants": variants, "messages": msgs,
        }
        if all("unlisted" in r for r in crow):
            profile["description"] += (" Car Info has this decoder and offers it for no car: "
                                       + ("its cars are read in its name and code." if crow[0].get("forced") else "its code picks it for these."))
        if own:
            profile["framing"] = {**own, "baud": baud}
            profile["description"] += " Framing of its own (from the box / to it): read in the decoder's code."
        if keys:
            profile["wheel_keys"] = keys
            if panel:
                profile["keys"] = [panel]
            # The key message as a value too (the CAN tab shows it, the example checks it), as the hand-made PSA profile.
            ws = {"start_byte": keys["code_byte"], "label": "wheel key"}
            if keys.get("names"):
                ws["values"] = keys["names"]
            msgs.setdefault(keys["cmd"], {"name": "Wheel key", "signals": {}})["signals"].setdefault("wheel_key", ws)
        ex = [e for e in (example_of(k, m) for k, m in msgs.items()) if e][:4] + [e for e in shown if e["cmd"] in msgs]
        if not ex:
            report["no example possible"].append(short)
            continue
        profile["examples"] = ex
        out_profiles[short] = (os.path.join(out_dir, folder, pid + ".json"), profile)
        made += 1
        cars += len(variants)
        report["generated"].append(f"{folder}/{pid} ({len(variants)} cars, {len(msgs)} messages{', keys' if keys else ''}{', car types' if types else ''})")
    # Cars Car Info has no decoder for (or only one that reads nothing). First the decoder written for the same protocol
    # document (Car Info's catalogue names, for each car, the box maker's document: « 睿志诚_菲亚特车系_串口通信协议 »…),
    # the same document or another version of it, marked « (same protocol) »; else the decoder of the same make with the
    # same box maker, marked « (guessed) ». No car type sent for them (Car Info builds none for these cars).
    short_of = lambda r: (r.get("protocol") or "").rsplit(".", 1)[-1]

    def doc_key(doc):
        d = re.sub(r"\.(pdf|docx?|xlsx?)$", "", (doc or "").strip(), flags=re.I)
        d = re.sub(r"[_\s\-—]*[Vv]\d+(\.\d+)*[A-Za-z]?", "", d)
        d = re.sub(r"[_\s\-—]*\d{4}[.\-年]?\d{1,2}[.\-月]?\d{1,2}日?", "", d)
        return re.sub(r"[\s_\-—]+", "_", d).strip("_").lower()
    # The hand-made profiles take guessed cars too (their file in --brands, written back to the same place in out_dir).
    if brands and os.path.isdir(brands):
        for root, _, files in os.walk(brands):
            for f in files:
                if not f.endswith(".json"):
                    continue
                prof = json.load(open(os.path.join(root, f), encoding="utf-8"))
                t = prof.get("description", "")
                if t.startswith("Generated by"):
                    continue
                # Written again from scratch: the cars and sentences a previous run added go first.
                prof["variants"] = [v for v in prof.get("variants", []) if not v["name"].endswith((" (guessed)", " (same protocol)", " (same box)"))]
                prof["description"] = re.sub(r" Cars marked « \((guessed|same protocol|same box)\) ».*?(?= Cars marked|$)", "", t)
                for name in re.findall(r"\b([A-Z][A-Za-z0-9]*Protocol[A-Za-z0-9_]*)\b", t):
                    if name in skip and name not in out_profiles:
                        out_profiles[name] = (os.path.join(out_dir, os.path.relpath(os.path.join(root, f), brands)), prof)
                        n = new_cars(src, prof, [r for r in rows if short_of(r) == name and (r.get("db") or "unlisted" in r)])
                        cars += n
                        if n:
                            report["cars added to a hand-made profile"].append(f"{prof['id']}: {n}")
    cand = collections.defaultdict(collections.Counter)
    docs, doc_keys = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    for r in all_rows:
        if short_of(r) in out_profiles:
            mk0 = make_of(r["xml"])[0]
            cand[(mk0, (r.get("boxName") or "").lower())][short_of(r)] += 1
            if r.get("doc"):
                docs[r["doc"]][(short_of(r), mk0)] += 1
                doc_keys[doc_key(r["doc"])][(short_of(r), mk0)] += 1
    guessed = collections.defaultdict(set)
    by_doc = collections.defaultdict(set)
    for r in all_rows:
        mk = make_of(r["xml"])[0]
        if short_of(r) in out_profiles or mk in NOT_CARS:
            continue
        box = (r.get("boxName") or "").lower()
        # The decoder of the same protocol document: the one of the same make when several implement it.
        hits = docs.get(r.get("doc")) or doc_keys.get(doc_key(r.get("doc")))
        if hits:
            same = collections.Counter({d: n for (d, m), n in hits.items() if m in (mk, FAMILIES.get(mk))})
            pick = same or collections.Counter({d: n for (d, m), n in hits.items()})
            s = pick.most_common(1)[0][0]
            prof = out_profiles[s][1]
            n = variant_name(r) + " (same protocol)"
            if all(v["name"] != n for v in prof["variants"]):
                prof["variants"].append({"name": n})
                cars += 1
            by_doc[s].add(f"{r['series']}:{r['model']}")
            continue
        best = cand.get((mk, box)) or cand.get((FAMILIES.get(mk), box))
        if not best:
            # A rare box maker: the make's decoder for the box makers of the same framing (Hiworld's, or Raise's 2E).
            fam = "hiworld" if box in ("hiworld", "wy") else "raise"
            best = collections.Counter()
            for (m, b), c in cand.items():
                if m in (mk, FAMILIES.get(mk)) and ("hiworld" if b in ("hiworld", "wy") else "raise") == fam:
                    best.update(c)
        if not best:
            report["no decoder and none of the same make and box"].append(variant_name(r) + f" ({box})")
            continue
        s = best.most_common(1)[0][0]
        prof = out_profiles[s][1]
        n = variant_name(r) + " (guessed)"
        if all(v["name"] != n for v in prof["variants"]):
            prof["variants"].append({"name": n})
            cars += 1
        guessed[s].add(f"{r['series']}:{r['model']}")
    # Cars of samebox.json: another head unit maker's car list gives them the same box, by its reference, as cars whose
    # decoder is known here. Left out when the profile already has the model. No car type sent either.
    plain = lambda t: re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower())
    same_box = collections.defaultdict(set)
    for r in SAME_BOX:
        s = short_of(r)
        if s not in out_profiles:
            report["same box, no profile"].append(f"{r['xml'][:-4]} {r['modelName']} ({s})")
            continue
        prof = out_profiles[s][1]
        known = plain(f"{make_of(r['xml'])[1]} {r['modelName']}")
        if any(plain(v["name"]).startswith(known) for v in prof["variants"]):
            continue
        prof["variants"].append({"name": f"{make_of(r['xml'])[1]} {r['modelName']} {r['yearName']}".strip() + " (same box)"})
        cars += 1
        same_box[s].add(known)
    # A car once published stays in its profile, whatever the lists say since: a head unit keeps its car by that name.
    # Only a marked one goes, once Car Info picks another decoder for that very car and box maker; when it picks this one,
    # the marked name takes the car type of the plain one.
    exact, makers = collections.defaultdict(set), collections.defaultdict(set)
    for r in all_rows:
        if short_of(r) in out_profiles:
            exact[(variant_name(r), r.get("boxName"))].add(short_of(r))
            makers[short_of(r)].add(r.get("boxName"))
    old = {}
    for root, _, files in os.walk(brands or ""):
        for f in files:
            if f.endswith(".json"):
                p = json.load(open(os.path.join(root, f), encoding="utf-8"))
                old[p["id"]] = p.get("variants", [])
    for s, (_, prof) in out_profiles.items():
        have = {v["name"]: v for v in prof["variants"]}
        for v in old.get(prof["id"], []):
            if v["name"] not in have:
                base = re.sub(r" \((%s)\)$" % "|".join(MARKS), "", v["name"])
                picked = set().union(*(exact.get((base, b), ()) for b in makers[s])) if base != v["name"] else set()
                if picked and s not in picked:
                    report["published guess replaced"].append(f"{prof['id']}: {v['name']}")
                    continue
                if s in picked and base in have:
                    v = {**have[base], "name": v["name"]}
                prof["variants"].append(v)
                cars += 1
                report["published name kept"].append(f"{prof['id']}: {v['name']}")
        for mark, why in MARKS.items():
            if any(v["name"].endswith(f" ({mark})") for v in prof["variants"]):
                prof["description"] += f" Cars marked « ({mark}) » {why}"
    report["same box cars"] = [f"{s}: {len(k)} models" for s, k in sorted(same_box.items())]
    report["same protocol cars"] = [f"{s}: {len(k)} models" for s, k in sorted(by_doc.items())]
    report["guessed cars"] = [f"{s}: {len(k)} models" for s, k in sorted(guessed.items())]
    for path, profile in out_profiles.values():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(profile, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if "--coverage" in a:
        # The catalogue side of the site's bars (tools/build_packs.py, dist/index.json « coverage »): numbers only, no
        # names: each model (series:model) with its box makers, each decoder with its models, the guessed models of
        # each decoder, the models that are no cars.
        models, decoders, not_cars = collections.defaultdict(set), collections.defaultdict(set), set()
        for r in all_rows:
            key = f"{r['series']}:{r['model']}"
            models[key].add((r.get("boxName") or "").lower())
            if r.get("protocol"):
                decoders[short_of(r)].add(key)
            if make_of(r["xml"])[0] in NOT_CARS:
                not_cars.add(key)
        json.dump({"source": APP, "models": {k: sorted(v) for k, v in sorted(models.items())},
                   "decoders": {k: sorted(v) for k, v in sorted(decoders.items())},
                   "by_doc": {k: sorted(v) for k, v in sorted(by_doc.items())},
                   "guessed": {k: sorted(v) for k, v in sorted(guessed.items())}, "not_cars": sorted(not_cars)},
                  open(a[a.index("--coverage") + 1], "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    rep = {k: v for k, v in report.items()}
    rep["left out"] = dict(drops.most_common())
    rep["summary"] = {"profiles": made, "cars": cars}
    # Next to the profiles' folder, not in it (the car tool checks every .json below it).
    json.dump(rep, open(out_dir.rstrip("/") + "-report.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{made} profiles, {cars} cars")
    for k, v in report.items():
        print(f"  {k}: {len(v)}")


if __name__ == "__main__":
    main()
