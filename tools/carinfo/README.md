# Car Info → LibreHU (work in progress)

Reads a **jadx "fallback" listing** of the stock Car Info app (never runs the app) and replays its code in a small
interpreter, to learn what each decoder does and write LibreHU profiles from it. The tools hold nothing of the app;
the repository keeps the app's archive (`tools/Car_Info_1.0.3991.2026-10-21-09-47.3259086a7.7z`, its publisher's, outside
the repository's licence) as the version they were first checked against. The published profiles come from 1.0.4025
(2026-11-12), the version Jancar's update server gives (`../jancar_ota_downloader_decrypt.py`).

```bash
jadx -m fallback --no-res --no-inline-anonymous --no-move-inner-classes --no-inline-methods -d carinfo-fb Car_Info.apk
python3 -I resolve.py carinfo-fb <apk assets>/protocol <apk assets>/canbus_us.db unlisted.json resolve.json   # decoder of every car
python3 -I infer.py carinfo-fb com.autoai.canbus.psa.protocol.RePsaProtocol 0x38   # signals of one message
python3 -I receive.py carinfo-fb resolve.json receive.json                # framings each decoder takes from the box
RX_BOX=receive.json python3 -I batch.py carinfo-fb resolve.json out 4     # every decoder, one JSON each
python3 -I generate.py out resolve.json profiles --src carinfo-fb --brands ../../brands --receive receive.json --coverage coverage.json
java -jar librehu-car-tool.jar check ../../boxes profiles                 # checked by the real engine
```

| File | Role |
|---|---|
| `jvm.py` | interpreter of the listing: registers, Java int widths, float bits, arrays, objects, calls, if / goto / switch, lists / maps / sets and their iterators (Java's iteration order), `StringBuilder`, `TextUtils` |
| `resolve.py` | reads the car lists (`protocol/*.xml`, then `canbus_us.db`, the menu the app really shows, then `unlisted.json`; first one wins) and replays `ProtocolUtils.getProtocolBean(CanDescribe)` per car (box id = (catalogue id − 1) × 3 + 1, car code in hex) |
| `names.json` | the name a car is sold under, for the cars only `canbus_us.db` lists and names badly (« Lbiza », « Rambler », Chinese names) |
| `unlisted.json` | cars of the app's code that neither of its lists shows, with the decoder it picks for them |
| `samebox.json` | cars missing in Car Info, found in another head unit maker's car list by the reference of their box |
| `xyauto.py`, `xyauto.json` | the cars only XY Auto's CAN app reads: its modules replayed (doors, radar, keys, steering, A/C), one profile per make, box maker and set of signals; the json gives each car its make, model, years, box reference and protocol number |
| `probe.py` | builds frames with the decoder's own `getPacket` (the command where its `parseRegisterCmdId` reads it: argument, first data byte, second argument or the byte written over), feeds `handlePacket`, or `handlePacket2` with the callback the decoder registered for that command (`isSupportHandlePacketV2`, Car Info's second way in), records what it reports |
| `infer.py` | bit flips on the bytes the decoder reads → which value moves; fits raw / signed / sign-magnitude / endian / factor / clamp, or a table; then, message by message (`details`), what flips alone do not tell: the name of each key pressed on its own, and the full table (256 raw values) of the set temperatures and of the radar steps, with the limits Car Info draws them by |
| `batch.py` | all decoders in parallel (`RX_BOX=receive.json`: frames built as the box sends them for the box types getPacket does not build, each accepted framing in turn until one gives messages); a decoder stopped by the time limit keeps the messages it had; an output made before `details` existed gets only that part |
| `receive.py` | the box → head unit direction: frames of each candidate framing handed to the decoder's own deframer (`parsePacket`, with its `isPacketHeader` / `parsePacketLength` / `isValidPacket`); accepted = the whole frame taken |
| `generate.py` | one LibreHU profile per decoder: box type from its own frame (checksum checked) when its deframer takes it from the box too (`--receive`), else the one it takes, or a framing of its own with an `out` (`OWN_FRAMINGS`: Besturn X80, Haima S5); cars as variants with the car type replayed per car (`buildCarTypePacket`, `getCarTypeIntervalTime`), Car Info values mapped to LibreHU roles, steering wheel keys with their names (the wheel's message before the front panel's, which goes to `"keys"`), set temperatures and radar steps from their tables, examples, two of them from Car Info's own tables; noise dropped, what is left out counted in the report; decoders of the hand-made profiles left out; « NEVER TRIED ON A CAR » in each description; report next to the folder |
| `dbg.py` | call trace of one car's resolution |

State (2026-11-08): resolution gives a decoder for 6 658 of 6 970 catalogue entries (532 decoders); the 312 others have
none in Car Info itself (checked on Alfa MiTo / Raise: `AlfaRaiseManager` knows models 0, 4 and 6 only). Same result as
the hand analyses for PSA (111 / 111) and VW (174 / 174). Probing: **528 of 532 decoders give messages**. Mazda
(`ReMazdaProtocol`, Raise): its decoder reads every frame whose length byte is 0 or 12..120 as A/C info, whatever the
command; the generator now drops a field read at the same place on most commands, and keeps a field found on many
commands only where its place is its own: A/C 0x21, outside temperature 0x27, doors 0x40, radar, keys. Box → head unit
(`receive.py`, every decoder): 502 of the 503 published profiles verified; Haima S5 fixed (its box sends `FC LEN CMD`,
not `FD`); 6 framings the engine 2.7 reads (box types `cyt-55-fixed`, `cyt-55`, `simple-aa55-len`, X80's own). Generator:
**510 profiles, 5 356 cars** (6 115 with the hand-made ones, 111 makes), all checked by the engine 2.7 (`check`:
528 / 528). Left out: `KlydeRentProtocol` (scooters), 7 decoders with nothing LibreHU reads (`ReBaicM20Protocol` and
`Panoramic360SerialProtocol` empty, `HangDaoProtocol`, `ReJacProtocolSingle`, `OdJacShaiLingProtocol`, two rear
screens / machines), 4 series that are no cars. Cars Car Info has no decoder for (95 car models, 310 catalogue entries): Car Info's catalogue still names each one's
protocol document (the box maker's spec, « 睿志诚_菲亚特车系_串口通信协议 »…); they go to the decoder written for that
document, or another version of it, marked « (same protocol) » (all 95 models). The few entries whose document no
decoder implements (Honda A/C board protocols) go to the make's decoder for the same box maker, « (guessed) ». No car
type sent for them. Coverage, rear screens, machines and scooters left out: 1 785 car models, 1 690 by their own
decoder, 95 by the decoder of their protocol document. Values: Car Info's « general info » (`CarinfoGeneralBean`: rpm, speed, odometer, turn signals,
reverse, handbrake, park, lights, ACC) mapped to LibreHU roles, and twelve A/C values LibreHU has no role for shown with
their label (airflow mode, max A/C, rear A/C…): 9 337 signals in 2 058 messages (engine rpm in 120 profiles, speed in
118, odometer in 54). Make names: from the protocol documents Car Info lists (« 东风风神 » → Dongfeng Aeolus…), `MAKES`
in `generate.py`. Never tried on a car.

Second reading (2026-12-22), for what the first one lost without a word: a field with a table of more than 64 values was
dropped, and a key's name was taken for one that depends on other bytes. Now 511 profiles, 5 605 cars, 11 846 signals in
2 435 messages:

| What | Before | After |
|---|---|---|
| Profiles whose steering wheel keys have names | 188 | 481 |
| Profiles with the set A/C temperature | 68 | 352 |
| Profiles with the radar steps (0 to 100 %, 100 = nearest) | 0 | 327 |
| Profiles with the keys of the front panel as well (engine 2.4) | 0 | 13 |
| Signals stuck on one value (factor 0) | 36 | 0 |

- Every raw value (0 to 255) of each set temperature and radar step was read by the real engine and compared with Car
  Info's own table. What differs on purpose: half degrees some decoders cut off are given back, and a radar byte at 00
  that is another step than the nearest means « nothing there ».
- An outside temperature outside -50…70 °C is no value (a decoder's byte overflows: 24 °C shown as -104), nor is 00 on the
  scales that start at -40 °C or below: a box that has none yet sends 00.
- A car whose set temperature is a step of its knob (1 to 7, 1 to 16) gets « temp step », without a unit nor a role.
- Left out, for want of a sure reading: radars whose maximum is sent by the car (10 decoders), airflow modes given by a
  table, most front panels' keys.

Third reading (2026-12-26): the cars no list showed. Now 800 profiles (789 generated), 8 902 cars:

- **The menu the app really shows is a database** (`assets/canbus_us.db` in English, `canbus.db` in Chinese), not the
  `protocol/*.xml` files read until then: 1 953 models against 1 797. `resolve.py` reads both. A model's ids in the database are
  those of the xml files; the names already published are kept (a head unit keeps its car by its name), and `ids_of()` keeps
  each published profile's id and folder.
- **Cars only the code knows**: the choice of the decoder replayed on every make, box and model number gave 122 entries absent
  from the xml lists. 110 are in the database; the other 12 (and 11 more) are in `unlisted.json`, named after their decoder, its
  protocol document and the app's own constants. All 122 now have a name and a profile.
- **1.0.4025 (2026-11-12) read instead of 1.0.3991**: 542 decoders give a profile. Older copies of the app, from two head units'
  systems, have none that 1.0.4025 lacks.
- **Three faults of these tools corrected**, all of them in what was published before:
  - The car type a head unit sends to its box was built with one decoder object for all the cars of a profile; some decoders read
    the car once, when they are made. 1 208 cars sent the type of another car, 257 had none. Each car now has its own decoder
    object, and the types equal those of the hand-made profiles (257 of 257). Where the app itself sends none (Cadillac under its
    second make number, Chevrolet by Binary…), none is written.
  - `jvm.py` took a static method called without its class name (`isRuiHu3()`) and `~x` as unknown, without a word: two-byte
    values were lost in 169 decoders, and so were the radar of Hiworld's Chery and the tyre pressures of its Hongqi.
  - The same fault hid the decoder of 14 entries: Opel and Fiat vans and cars built with Peugeot and Citroën (Corsa F, Combo E,
    Vivaro, Grandland, Scudo, Doblo) are read by the Hiworld PSA decoder.
- **Front panel keys** (`keys`, home, power, menus…) kept when their message comes after the wheel's one as well: 192 profiles have them,
  13 before.
- **The hand-made profiles** also get the cars only the database names, with their car type.
- **Cars Car Info does not list, by their box**: XY Auto's CanBus app (2.01, 2026-08-04) lists 7 261 cars with the reference printed
  on their box. When the cars that share a box and that both apps know are all read by one decoder, the box's other cars get it
  too (`samebox.json`, 223 cars; the 121 whose model the profile did not have are marked « (same box) »). Tried by hiding each known car in turn: 720 right, 9 wrong (98.8 %).
- **Cars only XY Auto reads**: `xyauto.py` replays XY Auto's own modules (one small app per make and box maker) with the same
  interpreter, for 384 car models of `xyauto.json`: **249 profiles, 470 cars** (ids with `-xy-`). 26 entries have nothing in their
  module; panels, upgrades and camera boxes are left out.

The two apps come from different makers, so the cars both know check the reading (`xyauto.py` against the profiles drawn from
Car Info, 1 297 XY protocols):

| Value | Same message, byte and bit |
|---|---|
| Doors, hood, boot | 5 139 of 5 324 (96.5 %) |
| Parking radar | 6 746 of 6 834 (98.7 %) |
| Steering angle | 445 of 448 |
| A/C (on, auto, recirculation, defrost, fan, set temperatures) | 3 073 of 3 106 (98.9 %) |

Of 7 238 on / off bits, 5 are read the other way round (recirculation), and the radar steps grow the same way in 6 646 of 6 746. The steering angle does not:
XY Auto counts it the other way, so `xyauto.py` turns the sign to follow the profiles drawn from Car Info. Which side is right
is for a car to tell.

```bash
jadx -m fallback --no-res --no-inline-anonymous --no-move-inner-classes --no-inline-methods -d listings/7_22 plugin/7/22/P2_101.apk   # each module
python3 -I xyauto.py listings plugin xyauto.json ../../brands
```

Still never tried on a car.
