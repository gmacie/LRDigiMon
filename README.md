# LRDigiMon

Watches your FT8/FT4 decodes and tells you, out loud, when a station you still need shows up.

LRDigiMon reads your log and the `ALL.TXT` file your digital program writes. It never changes either one, and it sends nothing off your PC.

## Works with

| Decoding | Logging |
|---|---|
| JTDX | Logger32 |
| WSJT-X | Log4OM 2 (SQLite logbooks) |
| WSJT-X Improved, and WS (its new name) | N3FJP Amateur Contact Log |
| | Any ADIF file |

JTDX with Logger32 is the best-tested combination. Support for the others is new, so reports are welcome.

## What it alerts on

- New or unconfirmed DXCC entities
- Entities not confirmed on digital
- New and unconfirmed band slots
- Entities not worked yet this year
- New 6m grids

LoTW and paper cards count as confirmed. eQSL doesn't, because it doesn't count for DXCC.

## Seeing it in WSJT-X

With **Color calls in WSJT-X** on, stations you need are colored in WSJT-X itself. In WSJT-X, turn on **Accept UDP requests** under Settings > Reporting. You don't need to change the UDP server or port, and it works alongside a logger that already uses them.

This works with WSJT-X, WSJT-X Improved, WS and JTDX Improved. Other versions of JTDX may not support it, and nothing changes there if so.

## Install

**The easy way:** download `LRDigiMon.exe` from the [latest release](https://github.com/gmacie/LRDigiMon/releases), put it in a folder of its own, and run it. You don't need Python. The program isn't code-signed, so Windows may say "Windows protected your PC". If so, click **More info**, then **Run anyway**.

**From source:**

1. Install [Python](https://www.python.org/downloads/) 3.9 or newer on Windows. No extra packages are needed.
2. Download this repository and keep `lrdigimon.pyw` and `lrdigimon_engine.py` in the same folder.
3. Double-click `lrdigimon.pyw`.

Either way, start by choosing your program and logger, and entering your callsign.

If you don't use Logger32, LRDigiMon needs a `cty.dat` country file. It looks in the JTDX and WSJT-X data folders. If there isn't one, get it from [country-files.com](https://www.country-files.com/) and put it in the same folder as LRDigiMon.

**Logger32 users:** Logger32 locks its database while it's open. Close it once with LRDigiMon running, and LRDigiMon saves a copy to use alongside Logger32's audit trail.

## Troubleshooting

- **The window doesn't open:** run `python lrdigimon.pyw` from a command prompt to see the error.
- **No decodes:** check that your program is set to write `ALL.TXT`.
- **Sounds like another program:** pick a different voice from the list beside **Voice**.
- **No voice:** click **Test sound**, or run `python lrdigimon_engine.py --test`.

Settings and the log copy are stored in LRDigiMon's own folder.

## License

[MIT](LICENSE)
