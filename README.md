# supern0va

Desktop app (Windows, Linux, macOS) for managing Starlight Fun Center (SES Wii) kiosk units over USB.
Built with Python and PySide6 (Qt 6).

    pip install -r requirements.txt
    python run.py

Linux, USB without root: `sudo cp 99-supern0va.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`,
then unplug and replug the board.

## What it does (v1.0.0)
| Page | Functions |
| --- | --- |
| Banks | List the games on the drive (read on connect), Send to Wii, Delete (clear a bank's title), Write title sector |
| Wii | Check the Wii slot, Send to Wii, Eject |
| Write a game | Build a Starlight bank from a retail ISO, a debug-signed ISO or an encrypted rip, and write it to the board |
| Board and firmware | Unit info, read state / ID block / bank count, unlock (0x13 or TEA), lock, verify board, dump flash |
| Log | Every command and its result |

Retail ISOs need GerbilSoft's **rvthtool** (not included) next to `run.py` or on PATH.

Options: `--no-connect` (do not look for a board on start), `--dev` (also show buttons and pages that are not
implemented yet; same as `SUPERN0VA_DEV=1`), `--screenshots` (save one PNG per page to `screenshots/`).

**Known issue:** Send to Wii is unreliable while the Wii is running.

## Linux: "Could not load the Qt platform plugin xcb"
Qt 6.5+ needs several X11 system libraries (libxcb-cursor0, libxkbcommon-x11-0, libxcb-icccm4, ...). `run.py` checks
them with `ldd` before starting Qt: on Wayland it switches to Wayland automatically, otherwise it prints the exact
`apt install` line for what is missing. Ubuntu, everything at once:

    sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-randr0 libxcb-xinerama0 libxcb-xinput0 libxcb-xkb1 libxcb-render-util0 libxcb-image0

## Parked commands
| Command | Status | Notes |
| --- | --- | --- |
| 0x6F "Read RAM at 0xBD4E" | Button removed in v0.4.1; code kept (`backend/board.py read_bd4e`, action `board.read_bd4e`) | Needs wLength exactly 4 (other lengths STALL, errno 32). Returns the 4 bytes at 0xBD4E and zeroes the word at 0xBCBA. On a real 0.76 board it gave nothing useful; what writes 0xBD4E is untraced. |

## Title sector fields over USB
On build A (0.76) the only title read, 0x0C, returns exactly 0x44 bytes ("SES:" + name). The block count (+0x50),
block sum (+0x4C), flags (+0x54..+0x5F) and bank byte (+0x60) are not returned. 0x69 (memory read, below) cannot
recover them: it copies into the same buffer the title lives in (0xB282), so the bytes past 0x81 of its reply
are overwritten while copying. Build C (1.40) has 0x53/0x54, which return the full 256-byte title.

## Flash dump
Board and firmware → **Dump flash…** reads the 512 KB NOR over USB with 0x69 (2,048 reads of 256 bytes), after a
test read of the ID page at 0x4000, and saves a .bin laid out like a hardware NOR dump. It then offers
to compare with an existing dump and logs the differing ranges. 0xE000-0xFFFF is never read:
there the C161's internal RAM and registers answer instead of the flash (reading them can upset the board), and the
flash is erased (FF) on every known dump, so the program fills it with FF. On unit 0895 the result matches the
hardware NOR dump byte for byte. High-speed port only. 

## Write a game (v0.6.0)
Source: a retail ISO, a debug-signed ISO (SES / RVT-H), a prepared `.bank` (+ optional `.title.bin`), or a
3DES-encrypted disc from older workflows that lacks the 0x8000 SDK header and the 0x18000 tail (or has the header
but no tail). Those are detected from the size (0x118240000 / dual-layer 0x1FB4E0000, optionally +0x8000) and the
decrypted disc header; Write adds the missing parts on the fly (data CRC from one decryption pass, zero tail), and
Build bank file saves a complete copy. Verified: the result is byte-identical to a bank built from the plain ISO.
- **Build bank file** encrypts the disc into a Starlight bank (`*.enc.bank` + `*.enc.bank.title.bin`). Retail ISOs are
  first re-signed with the debug keys by `rvthtool extract --recrypt=debug` (GerbilSoft's RVT-H Tool, not included:
  put the binary next to the program or on PATH, or give its path), and their update partition is removed.
- **Write to board** (builds first if needed) asks you to type the bank number, then: 0x13 unlock, 0x0E arm
  (clears that bank's title), 128 KiB blocks on bulk OUT 0x02, 0x0D title (first 256 bytes), 0x0F finish.
  Finish status: 0 written, 1 name empty, 2 block-sum mismatch, 3 not armed, 4 block-count mismatch.
  Cancel sends 0x32 (reset the write session); the bank is then left without a title.
Building a 4.4 GB bank takes a few minutes (single process); writing takes as long as USB 2.0 allows.
**Confirmed on hardware** (v0.6.5, unit 0895): a full bank written to bank 1 from a header-less encrypted rip.

## Wii
**Send to Wii** mounts the selected game (or one picked from a list) on slot 0 with 0x04 (unlocking first if needed;
on status 6, a protected bank, it clears the host token with 0x1D and retries). **Eject** is 0x05 on slot 0.

## Startup and readiness (v0.7.0)
On start (and on "Connected / click to refresh") the program looks for the board on USB for up to 30 s, then polls
0x02 every 0.5 s: 0 = drive not up (wait, up to 60 s), 1 = ready (then 0x64 must be 6), 2 = locked (unlock with 0x13),
4 = drive fault (stop), 5-8 = error pending (stop after 10 s). A banner on the Banks page shows "Initializing…" and any
problem; every 0x02 change is logged. Only then are the bank count, Wii status, ID block and games list read.

## Board checks and title edits (v0.7.0)
- **Verify board** (Board page): device authentication, 0x1C / 0x0D / 0x29. Changes nothing on the board.
- **Delete…** (Banks page): 0x10 clears the bank's title sector (ejects first if mounted). The game data stays; the
  bank comes back only by writing its title sector again.
- **Write title…** (Banks page): writes a title sector from a `.title.bin` (0x0D + 0x5B): restore a bank after a
  cancelled write or a delete, or rename / renumber it. The block count, block sum and flags come from the file and
  must match the data in that bank. 0x5B has no checks in the firmware; the program validates the file and asks you
  to type the bank number.

## Version
The version shows at the top of the sidebar, in the window title and in the status bar, as `v1.0.0 · <commit>`
(`*` after the commit = files changed locally). It is bumped on every pushed change.

## Development
Every button calls a named action (`supern0va/actions.py`); the code behind it is in `supern0va/impl.py` and
`supern0va/backend/`. Buttons whose action has no code yet are hidden unless `--dev` is given.

## Archive
The shell scripts this repository held before v1.0.0 (`supern0va.sh`, `n0va_dev.sh`, `AIO`, offsets, unlock and
decrypt examples) are in `archive/`, unchanged. Branch `archive-2026-12-18` holds the repository exactly as it was.
