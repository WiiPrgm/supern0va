# supern0va

Desktop app (Windows, Linux, macOS) for managing Starlight Fun Center (SES Wii) kiosk units over USB.
Built with Python and PySide6 (Qt 6).

    pip install -r requirements.txt
    python run.py

Linux, USB without root: `sudo cp 99-supern0va.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`,
then unplug and replug the board.

## What it does
| Page | Functions |
| --- | --- |
| Banks | List the games on the drive (read on connect), Send to Wii, Delete (clear a bank's title), Write title sector, Restore checks |
| Wii | Check the Wii slot, Send to Wii, Eject |
| Write a game | Build a .grvl (bank) + .irvl (title sector) from a debug-signed ISO or a scrambled rip, optionally with box art; verify them; extract and verify banks of an HDD image; write to the board |
| Menu builder | New game list and box art for a 1.01 / 1.02 / 2.00 / 3.00 menu disc (1.02: its disc-root box/rating files by position), built into a bank-1 .grvl + .irvl; 3.00 Wii Remote shortcuts; check any config.txt with each menu's own loader |
| Board and firmware | Unit info, read state / ID block / bank count / status bytes (0x01, 0x6E; A/B 0x65, 0x6F decoded; C/D 0x4E, 0x52), unlock (0x13 or TEA), lock, verify board, dump flash, patch firmware (dongle check, Send to Wii lock, real eject; NOR image), flash firmware over USB |
| HDD image | Open an HDD image (or, on Linux, an unlocked drive): list every slot, bank info, verify, extract .irvl + .grvl, export box art; with "Allow changes": write a bank, rename, delete, clear token, restore checks, replace box art. Unlock a locked drive (ATA password from a NOR image) |
| Log | Every command and its result |

Retail-signed discs must be re-signed with the debug keys first (for example with GerbilSoft's rvthtool).

Options: `--no-connect` (do not look for a board on start), `--dev` (also show buttons and pages that are not
implemented yet; same as `SUPERN0VA_DEV=1`), `--screenshots` (save one PNG per page to `screenshots/`).

**Send to Wii and a running Wii:** a running Wii doesn't notice the swap; press RESET on the Wii after Send to
Wii (see Wii below, v1.10.0).

## Linux: "Could not load the Qt platform plugin xcb"
Qt 6.5+ needs several X11 system libraries (libxcb-cursor0, libxkbcommon-x11-0, libxcb-icccm4, ...). `run.py` checks
them with `ldd` before starting Qt: on Wayland it switches to Wayland automatically, otherwise it prints the exact
`apt install` line for what is missing. Ubuntu, everything at once:

    sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-randr0 libxcb-xinerama0 libxcb-xinput0 libxcb-xkb1 libxcb-render-util0 libxcb-image0

## Firmware 1.40 / 1.28 (builds C/D) and memory reads
C/D firmware has no 0x2D, 0x65, 0x69 (memory read) or 0x6F; they STALL. So on a C/D board Dump flash refuses (use a
programmer), Read status bytes skips 0x65, and Flash firmware over USB asks for the unit's programmer dump as the
backup instead of reading the flash first (v1.12.1).

**0x6F (A/B)**, decoded by Read status bytes since v1.12.0: the 4 bytes at 0xBD4E are the last value written there,
either the block count of the last title read (0x1000 = the menu, about 0x8C24 = a game) or a dongle-handshake step
(1-3; 4 = passed). It needs wLength exactly 4 and zeroes the word at 0xBCBA.

## Title sector fields over USB
On build A (0.76) the only title read, 0x0C, returns exactly 0x44 bytes ("SES:" + name). The block count (+0x50),
block sum (+0x4C), flags (+0x54..+0x5F) and bank byte (+0x60) are not returned. 0x69 (memory read, below) cannot
recover them: it copies into the same buffer the title lives in (0xB282), so the bytes past 0x81 of its reply
are overwritten while copying. Build C (1.40) has 0x53/0x54, which return the full 256-byte title.

## Flash dump
Board and firmware → **Dump flash…** (0.76/0.70 boards; C/D have no 0x69) reads the 512 KB NOR over USB with 0x69 (2,048 reads of 256 bytes), after a
test read of the ID page at 0x4000, and saves a .bin laid out like a hardware NOR dump. It then offers
to compare with an existing dump and logs the differing ranges. 0xE000-0xFFFF is never read:
there the C161's internal RAM and registers answer instead of the flash (reading them can upset the board), and the
flash is erased (FF) on every known dump, so the program fills it with FF. On unit 0895 the result matches the
hardware NOR dump byte for byte. High-speed port only. 

## Write a game (v1.1.0)
Two file types, both exactly as stored on a Starlight drive:
- **`.grvl`**: the bank itself, scrambled (3DES): 0x8000 SDK header + disc + 0x18000 tail, optionally + box art and
  rating TPLs.
- **`.irvl`**: the bank's 0x200-byte title sector (name, block sum, block count) from the table at the start of the drive.

**Build .grvl + .irvl** takes:
- a plain **retail** Wii ISO, which it re-signs with the debug keys while scrambling it (v1.4.0, below);
- a plain **debug-signed** (dev-signed) Wii ISO, which it scrambles;
- a **scrambled** disc from older workflows, with or without the SDK header and tail; the missing parts are added;
- a **.grvl**: Build makes its .irvl, or, with art ticked, a new .grvl with the art appended (replacing any old art).

The source is checked for scrambling (by decrypting its start) and for signing (the game partition's ticket issuer).

**Retail discs (v1.4.0, no rvthtool needed).** Starlight units only boot debug-signed discs. A partition's data is
encrypted with its own title key, and the common key only wraps that key in the ticket, so re-signing changes only
the partition headers: the title key is re-wrapped from the retail to the debug common key, the ticket and TMD get the
debug issuers and are re-signed (debug XS00000006 / CP00000007, the public keys rvthtool also carries), the
certificate chain becomes the debug one, and the retail update partition is zeroed and dropped. This happens on the
fly while the ISO is scrambled, in one pass with no extra disk space; the game data and its hashes are untouched.
The first cluster is decrypted with the new key as a check, which also catches a wrong retail key.
Needs the **retail common key** and the **debug common key** (16-byte files, not included; picked up automatically as
`retail_common_key.bin` / `common_key.bin` and `debug_common_key.bin` next to the program or one folder up).
Korean-key discs aren't supported. A scrambled retail disc is refused (load the plain ISO).
Tested on a retail-converted copy of an SES disc: ticket and TMD come out identical to the SES original apart from
the signatures, both signatures verify, and the built .grvl verifies. Not yet booted on a unit.

**IOS check (v1.5.0).** Every Wii game names the IOS it runs on, and a Starlight Wii only has the IOS versions
installed at the factory (SES discs carry only a placeholder update partition, so discs can't install new ones). The
source line shows the IOS a disc needs, and warns when no Starlight game we've seen uses it. Games on three Starlight
drives use IOS 9, 17, 21, 28, 33, 35, 36, 53, 55 and 56. For plain ISOs (retail or debug) the **IOS** box can change it,
as rvthtool's `--ios` does: the TMD gets the new IOS and is re-signed with the debug key. Some games run fine on a
nearby IOS; others need features only their own IOS has. Keep the original ISO.

Tick **Append box art and rating screen** to add the TPLs (any image is converted: box 256x256, rating 854x480).
The default file name gets " (art)", so you can keep both versions side by side.

**From an HDD image**: choose an image of a Starlight drive, tick banks, and **Extract** writes `NN Name.irvl` (table
entry N at N x 0x200) and `NN Name.grvl` (the bank at 0x100000 + N x 0x118C30000, its stored length) for each.

**Write to board** sends the .grvl (building it first if needed) and a title sector made from its .irvl, renamed and
renumbered for the target bank. It asks you to type the bank number, then: 0x13 unlock, 0x0E arm (clears that
bank's title), 128 KiB blocks on bulk OUT 0x02, 0x0D title (first 256 bytes), 0x0F finish.
Finish status: 0 written, 1 name empty, 2 block-sum mismatch, 3 not armed, 4 block-count mismatch.
Cancel sends 0x32 (reset the write session); the bank is then left without a title.
**Skip the board's checks after writing** (v1.3.0): two checkboxes send the title with the **block sum** (+0x4C)
and/or the **block count** (+0x50) set to 0, which makes the board skip that check at finish. The board stores the
title as sent, so the zero stays on the drive:
- a blank checksum is harmless (no menu reads it);
- a blank block count hides the game from menu 4.02 (it lists banks by their count; the program warns when the unit
  looks like 4.02: bank 1's name says 4.x, or firmware 1.40), and isn't allowed for dual-layer games (the board
  needs the count to know).
**Restore checks…** (Banks page) writes the real values back from the game's .irvl, keeping the bank's name. When
the .grvl is built on the fly from a scrambled disc, the real title sector is saved next to it as .irvl for that.

**Verify .grvl** recomputes the block sum and count of a .grvl and compares them with its .irvl (and checks that it
decrypts to a Wii disc and how it's signed). **Verify** in the HDD image section does the same for ticked banks of an
image against its table. Confirmed on the SESWIIFC002463 drive image (menu 4.02 bank and a game bank: OK).
A scrambled disc missing its header or tail can also be written directly; the missing parts are added on the fly.
Building a 4.4 GB bank takes a few minutes; writing takes as long as USB 2.0 allows.
**Confirmed on hardware** (v0.6.5, unit 0895): a full bank written to bank 1 from a header-less scrambled rip.
.grvl/.irvl building and HDD extraction (v1.1.0) are tested on synthetic images, not yet on hardware.

## Menu builder (v1.3.0)
Menus 1.01, 2.00 and 3.00 take their game list and box art from `config.txt` and `BOX_`/`ESRB_<name>.tpl` files on the
menu disc (bank 1). The Menu builder rewrites them:
1. **Source**: the menu as a debug-signed ISO, a scrambled rip or a .grvl, then **Open**. The version is detected
   from its main.dol (4.02 lists games from the drive, so it doesn't need this; 1.02 is below).
2. **Debug common key**: `debug_common_key.bin` (16 bytes; not included). Needed to re-sign the disc.
3. **Games**: fill from the menu's own config, the connected unit's banks, or an HDD image's table, then edit.
   Names have no spaces; a name that matches the old config keeps its art on the disc. Tick Dual-layer for
   dual-layer games (the unit doesn't report it over USB; an HDD image does). Choose box art / rating images for
   new games (any image; converted to TPL).
4. The preview shows the exact `config.txt`. 3.00 uses `N Name` lines and simply leaves out a dual-layer game's
   second bank. 1.01 and 2.00 count banks by position, so gaps get a plain "Empty" filler box (which boots that
   bank), and they **don't take dual-layer games** (v1.6.1: refused; use a 3.00 menu). Only banks 2-28 boot.
   **Add channel…** adds a channel (WAD title) entry, for menus 1.01 and 3.00 (2.00 and 1.02 have none; 4.02 has
   the code but nothing reaches it). It asks for the title ID (`HAAA`, `00010002-HAAA` or 16 hex digits; presets for
   the Homebrew, Photo, Mii, Shop, Forecast, News and Internet channels), the type, a name and box art (channels
   have no rating screen). The entry becomes `WAD<code><type>_<name>`, e.g. `WADHAAA2_PhotoChannel`. Stock menus
   only launch type 00010001 (downloaded channels: Homebrew Channel, WiiWare); for system channels (00010002) or
   hidden titles (00010008) Build patches 22 instructions of the menu's main.dol so the digit after the code picks
   the type (names without a digit still launch 00010001). The channel must already be installed on the unit's Wii;
   the menu only launches it (Nintendo's OSLaunchTitle). In 1.01 a channel uses up its bank's place in the list,
   so it can fill a gap instead of an Empty box.
5. **Build menu .grvl + .irvl** copies or descrambles the disc, replaces config.txt and the art, re-hashes and
   re-signs it (debug CP00000007), and scrambles it into a bank-1 .grvl + .irvl. Tick **Also keep the plain ISO**
   (v1.7.0) to keep the rebuilt, debug-signed menu disc as `<name> (plain).iso` too, so you can boot it in Dolphin
   before writing it to a unit. Needs about 9 GB free. It can then
   be opened on the Write a game page (bank 1).
Tested on the real 3.00 (Foxwoods) disc: the rebuilt partition passes every cluster hash, H3 and the debug TMD
signature. Not yet booted in Dolphin or on a unit; keep the old menu's .grvl to write back.

**Menu 1.02 (v1.11.1).** 1.02 has no config.txt and opens no list file. Its boxes and rating screens are
`BOX_*.tpl` / `ESRB_*.tpl` files on the disc root, named by a fixed 34-entry table in main.dol and picked by
display position. main.dol also sets the box count: 23. The builder works the way 1.02 does:
- Open a 1.02 disc and the table starts with its 23 stock boxes; edit as usual.
- **Box art:** your image, or the disc's `BOX_<name>.tpl`, is copied into the file the table names for that
  position. A stock game left in its own place isn't touched. With neither, that position keeps its stock box,
  and the preview says so.
- **Rating screens:** the same, with the `ESRB_` table. Positions 10 and 25 share one file in both tables
  (MarioParty8 is listed twice).
- **Boot:** a box boots bank position + 2, so gaps get filler boxes, as in 1.01. There are no dual-layer games or
  channels.
- **Box count:** for a count other than 23 (1–33), one main.dol instruction is changed (`li r0,0x18` at
  `0x8000DA10`, count byte = boxes + 1).
- **2–6 boxes:** 1.02 repeats them to fill its carousel, and a repeated box boots the wrong bank, so the builder
  pads the list to 7.
- **"1.02 list"** chooses where the list goes. **Disc files** is the default and is what 1.02 normally does. The
  two **drive mode** choices use a leftover from the GameCube side, which reads an encrypted list and raw art from
  deep in the game partition. It needs R held on GameCube controller 1 at power-on, or a main.dol patch for
  "always on" (`0x8000D918` → `nop`).
- **Checks:** the count patch was run through 1.02's own list code under emulation for 1–33 boxes, and the
  build steps were tested in all three modes against the real 1.02 main.dol. Not yet built from a real 1.02 disc
  or booted.
- **Standalone:** `menurepack.py build SRC OUT --replace BOX_x.tpl=new.tpl --count102 N`; `check` reports a 1.02
  disc's list.

**3.00 Wii Remote shortcuts (v1.11.0).** 3.00 contains a button check that ships switched off. Tick **3.00: Wii
Remote shortcuts** and holding these on Wii Remote 1 for about 1.5 s, from anywhere in the menu, boots a bank:
- − + 1 + 2 (default bank 20);
- − + 1 (default bank 21);
- − + 2 (default bank 22).

You can choose the three banks (2–28). It's a five-word main.dol patch (`remotekeys.py`). It was checked frame
by frame under emulation, stock and patched; not yet on a unit. Standalone:
`python3 remotekeys.py main.dol out.dol --banks 20,21,22`.

**config.txt check (v1.10.0).** `menucfg.py` is a byte-for-byte copy of each menu's config.txt loader (1.01
`0x80009BE0`, 2.00 `0x8000CD68`, 3.00 `0x80009BE0`, 4.02 `0x8000A3F4`). It agrees with the real main.dol code, run under
emulation, on 100,000 random configs. Every config.txt the builder writes is checked with it before it goes on
the disc, and **Check a config.txt…** shows how each menu reads any file (Cancel = the open menu's own). The rules
that matter:
- The list must end with a line that starts with `[` (`[END]`), and the file must end with a line break. Before
  v1.10.0 the builder only had `[END]` if the old config had a `//ALL GAMES` block; without one, the menu read past
  the end of the file.
- `[SPLASHSCREENS]` takes 1 or 2 names. With 0 or 3, the menu stops with "Missing [GAMES]". The builder keeps the
  first two and comments out the rest. If the old config names none, it uses a `SPLASH_` file from the disc.
- Names: printable ASCII, no spaces or tabs (a tab is part of the name), not starting with `/` or `[`, at most
  246 characters (`BOX_<name>.tpl` fills a 255-byte field). 1.01 and 3.00 treat any name starting with `WAD` as a
  channel, so a game can't be called that.
- Standalone: `python3 menucfg.py config.txt [-v 3.00]` in starlight_tools.

**Fixed in v1.3.0:** plain SES ISOs (0x118258000 / 0x118260000 bytes: disc + zero padding) were taken for
dual-layer discs, so Build made an 8.5 GB bank. They are single-layer now.

## Patch firmware: dongle check (v1.8.0), Send to Wii lock and real eject (v1.10.0)
**Board and firmware → Patch firmware…** (was Patch out dongle check…) reads a 512 KiB NOR image (a Dump flash file or a programmer dump) and
writes a `-NODONGLE` copy that serves the menu and games without the dongle (controller-select PCB). Standalone:
`python3 nodongle.py NOR.bin` in starlight_tools.

Every firmware build has one RAM byte that the 27 Wii drive-command handlers test before serving (0 = serve,
nonzero = refuse with error 0xAC). Only the dongle handshake writes it, and it sets it to 1 with `MOVB RL4,#1`. The patch
turns each of those into `MOVB RL4,#0` and keeps the checksums valid. Nothing else changes: HDD unlock, X-Wall 3DES key
and serving code are untouched.

Checksums (v1.9.0): C/D have one header (0x30000), which is rewritten. A/B have two: 0x10000 (checked by the boot loader
at power-on) and 0x20000 (checked when a USB firmware update finishes). SES keeps the 0x20000 region summing to 0 with
balance bytes at the end of the NOR; the patch does the same (the last byte, 0x7FFFF, gets 0x50 on A and 0x40 on B), so
the 0x10000 checksum doesn't change and both stay valid. v1.8.0 instead rewrote the 0x10000 checksum and left 0x20000
stale: that works with a programmer but not for Flash firmware over USB. Patching such an image again converts it (056's
old NODONGLE file converts to exactly the new output).

| Build | Firmware | Units | Flag | `=1` stores patched | Checksum header |
|---|---|---|---|---|---|
| A | 0.76 | 056, 175, 628, 895, 1192 | 0xBAC3 | 5 (0x2495C, 0x249B0, 0x24C74, 0x24CE4, 0x24D26) | 0x10000 |
| B | 0.70 | 085 | 0xBAC3 | 4 (0x24650, 0x24968, 0x249D8, 0x24A1A) | 0x10000 |
| C | 1.40 | 1327, 1443 | 0xBAF9 | 6 (0x360B6, 0x360DE, 0x36130, 0x363C2, 0x36432, 0x36472) | 0x30000 |
| D | 1.28 | HT081 | 0xBACD | 6 (0x352B8, 0x352E0, 0x35332, 0x355C4, 0x35634, 0x35674) | 0x30000 |

Safety rules built in: only images whose code matches one of these builds byte for byte are patched (anything else
is refused); the checksum must be valid before patching; already-patched images are recognised; the original file is
never changed. Flash the copy **to the same unit** (the ID block holds its serial) with a hardware programmer or with
Flash firmware over USB, and keep the original. Not tested on hardware yet.

On builds A, C and D the dongle flag also holds HDD start-up (the drive is never identified while the flag is set),
so on 1.40/1.28 boards with no dongle the HDD never comes up. The patch removes that too. The `FD00.10` tests in C and D
are not a second dongle check: in C the bit means "drive init finished", in D it is the drive-timeout restart bit.
(v1.8.1)

**Two more patches (v1.10.0).** Patch firmware… now asks which patches to apply; already-applied ones are greyed
out. Dongle check is ticked by default. Output is `-NODONGLE.bin` for the dongle patch alone, otherwise `-PATCHED.bin`;
checksums are kept as above. Both new patches need ID byte `0x401F` = 1 (every known unit) and are refused otherwise.
- **Send to Wii lock:** the USB 0x04 mount sets the grace counter to 0xAC, as a Wii-side ladder mount does, so a Wii
  reset within about 20 s boots the sent game instead of the menu. It replaces the unmount call before the mount
  (a no-op on these units) with `MOV R4,#0xAC; MOV [grace],R4`.
- **Real eject:** 0x05 calls the unmount routine past its `0x401F` test, so the slot's disc line really drops.

| Build | Grace counter | Send to Wii lock site(s) | Unmount routine | Eject call |
|---|---|---|---|---|
| A | 0xBC2A | 0x23926, 0x2394A, 0x2396E | 0x25454 | 0x22AE4 |
| B | 0xBC24 | 0x23682 | 0x2512E | 0x22928 |
| C | 0xB83C | 0x358D6 | 0x372DE | 0x34570 |
| D | 0xB812 | 0x34F94 | 0x365BA | 0x33C7C |

Standalone: `python3 nodongle.py NOR.bin [--sendlock] [--eject] [--no-dongle]`.

## Flash firmware over USB (v1.9.0)
**Board and firmware → Flash firmware over USB…** writes a NOR image's application area with the board's own updater,
the protocol the LodgeNet GameCube unit uses (BeginFlashUpdate / ProgramFlashBlock / EndFlashUpdate), traced in all four
builds (FORMAT.md, "Firmware update over USB"). Standalone: `starlight_usb/flows/flash_firmware.py` (`--simulate`
runs the whole thing against the simulator).

1. 0.76/0.70: reads the whole flash first and saves it next to the image as `<serial>-NOR-before-usbflash-<time>.bin`.
   1.40/1.28 can't read their flash over USB, so it asks for this unit's programmer dump instead (v1.12.1).
2. Checks the image: a known build (original or dongle-patched), the board's build, this unit's ID block, valid
   checksums, and identical to the board everywhere the update doesn't rewrite. Asks you to type the serial.
3. **0x09** (wValue 0x1234): the app hands over and the updater erases the update area, then answers 0.
4. **0x0A** × N: 256-byte blocks, written in order (the block number is ignored). On 0.76/0.70 every block is read back
   with 0x69.
5. **0x0B**: the updater checks the checksum and starts the new firmware. supern0va reconnects; then Dump flash and
   compare with the image.

| Build | Who writes | Area | Final check | Read-back | Update mode (0x02) |
|---|---|---|---|---|---|
| 0.76 / 0.70 | updater stage in the app image (0x10000-0x1FFFF, never erased) | 0x20000-0x7FFFF | header 0x20000 | yes | 9 |
| 1.40 / 1.28 | boot loader | 0x30000-0x7FFFF | header 0x30000 | no | 3 |

If anything fails after the erase, the board stays in update mode: Connect says so, and running Flash firmware again
(with the backup file) erases and rewrites from the start. If power is lost mid-update, a 1.40/1.28 board's boot loader
loads the FPGA itself and comes back on the same connector as **1398:0051**, where Flash firmware works too. A 0.76/0.70
board's boot loader only uses the C161's own USB port (also 1398:0051); whether that port reaches a connector is
unknown, so keep the programmer and the backup at hand. Tested end to end (GUI included) against a simulator of the
traced protocol with all nine NOR dumps, including failed writes, dropped blocks, cancel and retry; **never run on a
real board**.

## HDD image (v1.9.0)
A page that works on an HDD image file, or on Linux a Starlight drive, with no board involved. **Open image…** /
**Open drive…** (read-only; drives need root). The list shows every slot up to the last that fits, with name, block
count, block sum, flags, token and notes (menu, box art, dual-layer and its second slot, token, blank checks, past the
end of the image).

- Read-only: Info (SDK header, disc ID and title, partitions with signer and IOS, art present), Verify (block sum and
  count against the table), Extract (.irvl + .grvl exactly as stored, art included), Export art (.tpl + .png).
- With **Allow changes**: Write bank here (a .grvl, with its .irvl if it's next to it, otherwise a name), Rename,
  Delete (clears the title sector; data stays), Clear token, Checks from .irvl, Recompute sum, Replace art.
- Every change copies the whole 0x8000-byte table first (`<image>.table-<time>.bin`, drives: `~/supern0va-table-backups`).
  Writing a bank clears its title sector(s) first and writes the new one last, so a cancelled write leaves the slot
  empty; with an .irvl, the data's block sum must match it or no title is written. Drives need you to type WRITE.
- **Unlock drive…** (Linux, root, native SATA/PATA port): sends ATA SECURITY UNLOCK as the board does (user password,
  the 32 bytes before the 3DES key in any Starlight NOR image, identical in all four builds). It shows the drive's
  security state first and refuses to send if the drive is frozen or out of attempts; one attempt per click.
  Standalone: `ataunlock.py /dev/sdX status|unlock NOR.bin` in starlight_tools.

Tested on synthetic sparse images (all operations, plus refusals and cancel); not yet on a real drive.

## Wii
**Send to Wii** mounts the selected game (or one picked from a list) on slot 0 with 0x04 (unlocking first if needed;
on status 6, a protected bank, it clears the host token with 0x1D and retries). **Eject** is 0x05 on slot 0.

**Why a running Wii doesn't see it (traced in all four builds, v1.10.0).** The mount only changes which bank the
board serves. On every known unit (ID byte `0x401F` = 1) eject is a no-op and nothing tells the Wii the disc changed,
so a game that's already running keeps going. After a Wii reset the next thing to load sends the "menu return"
five-seek pattern, which mounts bank 1 (the menu) again unless a Wii-side ladder mount happened in the last
0xAC ticks (20-35 s). A USB mount never starts that grace period. Since v1.10.0 Send to Wii sends 0x05, waits
2 s, then mounts. The mode byte in 0x04's wValue is ignored by every build.

To have the game boot, press RESET on the Wii after Send to Wii. On a stock board the menu comes back. With the
**Send to Wii lock** patch (Board and firmware → Patch firmware…), a USB mount starts the same grace period, so
the game boots if you press RESET within about 20 s. The **real eject** patch makes 0x05 drop the slot's disc
line (FPGA register 0x24, bit 12 + slot) as units with `0x401F` = 0 do. Both are offline NOR patches. Neither has
been tried on hardware yet.

## Startup and readiness (v0.7.0)
On start (and on "Connected / click to refresh") the program looks for the board on USB for up to 30 s, then polls
0x02 every 0.5 s: 0 = drive not up (wait, up to 60 s), 1 = ready (then 0x64 must be 6), 2 = locked (unlock with 0x13),
4 = drive fault (stop), 5-8 = error pending (stop after 10 s). A banner on the Banks page shows "Initializing…" and any
problem; every 0x02 change is logged. Only then are the bank count, Wii status, ID block and games list read.

## Board checks and title edits (v0.7.0)
- **Verify board** (Board page): device authentication, 0x1C / 0x0D / 0x29. Changes nothing on the board.
- **Delete…** (Banks page): 0x10 clears the bank's title sector (ejects first if mounted). The game data stays; the
  bank comes back only by writing its title sector again.
- **Write title…** (Banks page): writes a title sector from a `.irvl` (or old `.title.bin`) (0x0D + 0x5B): restore a bank after a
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
