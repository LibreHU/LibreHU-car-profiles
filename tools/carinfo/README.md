# Car Info → LibreHU (work in progress)

Reads a **jadx "fallback" listing** of the stock Car Info app (never runs the app) and replays its code in a small
interpreter, to learn what each decoder does and write LibreHU profiles from it. The tools hold nothing of the app;
the repository keeps the app's archive (`tools/Car_Info_1.0.3991.2026-10-21-09-47.3259086a7.7z`, its publisher's, outside
the repository's licence) as the version they were checked against.

```bash
jadx -m fallback --no-res --no-inline-anonymous --no-move-inner-classes --no-inline-methods -d carinfo-fb Car_Info.apk
python3 -I resolve.py carinfo-fb <apk assets>/protocol resolve.json      # decoder chosen for every catalogue car
python3 -I infer.py carinfo-fb com.autoai.canbus.psa.protocol.RePsaProtocol 0x38   # signals of one message
python3 -I receive.py carinfo-fb resolve.json receive.json                # framings each decoder takes from the box
RX_BOX=receive.json python3 -I batch.py carinfo-fb resolve.json out 4     # every decoder, one JSON each
python3 -I generate.py out resolve.json profiles --src carinfo-fb --brands ../../brands --receive receive.json --coverage coverage.json
java -jar librehu-car-tool.jar check ../../boxes profiles                 # checked by the real engine
```

| File | Role |
|---|---|
| `jvm.py` | interpreter of the listing: registers, Java int widths, float bits, arrays, objects, calls, if / goto / switch, lists / maps / sets and their iterators (Java's iteration order), `StringBuilder`, `TextUtils` |
| `resolve.py` | replays `ProtocolUtils.getProtocolBean(CanDescribe)` per car (box id = (catalogue id − 1) × 3 + 1, car code in hex) |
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
