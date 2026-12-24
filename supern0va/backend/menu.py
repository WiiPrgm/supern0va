"""Menu builder: rewrite the game list (config.txt) and box art of a 1.01 / 2.00 / 3.00 menu disc and
make a new bank-1 .grvl + .irvl from it.

Pipeline (each step streams; needs about 2 x 4.4 GB free next to the output):
  1. plain copy of the menu disc: a debug-signed ISO is copied, a scrambled one (.grvl / .img) is descrambled
  2. menurepack: replace config.txt, add BOX_/ESRB_ TPLs, re-hash and re-sign (debug CP00000007, debug common key)
  3. write.build: scramble into OUT.grvl + OUT.irvl (bank 1); the plain copy is deleted

config.txt rules per menu (see FORMAT.md "Menus"; menucfg.py copies each menu's loader byte for byte):
  1.01, 2.00: names only; the Nth name boots bank N+1 (position + 2). Gaps need a filler entry, which shows
              a box and boots that bank. Dual-layer games aren't allowed: these menus number banks by position,
              which doesn't handle a game that takes two banks.
  3.00:       "N Name" lines; dual-layer games just leave out bank N+1.
  1.02 has no config.txt; 4.02 lists games from the drive itself (nothing to build).
"""
import contextlib, hashlib, io, os, re, shutil, sys, tempfile
from . import hdd, menucfg, menurepack as mr, write as bw
from .write import Abort

DOL_MD5 = {
    "2798430318cff7f98772be55afadad2f": "1.01",     # Hotel / LPM 1.01
    "5c42dafd926d275c8f159004d2208e70": "2.00",     # STARLIGHT LIST 20080515
    "364811569cef2a0edc6a3b8b2c485a67": "3.00",     # funmenu 3.00 20080813 / Foxwoods 1.01
    "686f4f79792c647bacf8b55401060156": "1.02",
    "6de21f38628dec9d205fa3158a21271f": "4.02",
}
SUPPORTED = ("1.01", "2.00", "3.00")
CHANNELS = ("1.01", "3.00")        # menus with channel (WAD) entries
DUAL_LAYER = ("3.00",)              # menus whose config.txt handles dual-layer games (bank numbers, not positions)
TITLE_TYPES = {1: "downloaded channel (WiiWare, Homebrew Channel, Internet Channel)",
               2: "system channel (Photo, Mii, Shop, Forecast, News...)", 8: "hidden title"}
# well-known channels; the region letter of some (E = USA) differs per console
CHANNEL_PRESETS = [
    ("Homebrew Channel", 1, "LULZ"), ("Photo Channel", 2, "HAAA"), ("Mii Channel", 2, "HACA"),
    ("Wii Shop Channel", 2, "HABA"), ("Forecast Channel (USA)", 2, "HAFE"), ("News Channel (USA)", 2, "HAGE"),
    ("Internet Channel (USA)", 1, "HADE"),
]
LADDER_MAX = 28                    # the board's boot-seek ladder covers banks 2-28
FILLER = "Empty"


class _Exit(Exception):
    pass


@contextlib.contextmanager
def _guard(log):
    """Run menurepack code: its prints go to LOG, its sys.exit becomes Abort."""
    if log is print:                              # printing into the redirected stdout would loop
        out = sys.stdout
        log = lambda m: out.write(m + "\n")
    buf = _LineLog(log)
    try:
        with contextlib.redirect_stdout(buf):
            yield
    except SystemExit as e:
        raise Abort(str(e.code))
    finally:
        buf.flush()


class _LineLog(io.TextIOBase):
    def __init__(self, log):
        self.log, self.part = log, ""

    def write(self, s):
        self.part += s
        while "\n" in self.part:
            line, self.part = self.part.split("\n", 1)
            if line.strip():
                self.log("[menu] " + line.strip())
        return len(s)

    def flush(self):
        if self.part.strip():
            self.log("[menu] " + self.part.strip())
        self.part = ""


def _close(d):
    """Close a menurepack Disc and its cached reader (Windows can't delete open files)."""
    for f in (getattr(d, "f", None), getattr(getattr(getattr(d, "_p", None), "disc", None), "f", None)):
        try:
            f and f.close()
        except Exception:
            pass


def parse_title_id(text):
    """'HAAA', '00010002-HAAA', '0001000248414141' -> (type or None, 'HAAA')."""
    t = text.strip().upper().replace(" ", "")
    m = re.fullmatch(r"(?:(0001000[0-9A-F])[-:]?)?([0-9A-Z]{4})", t)
    if m:
        return (int(m.group(1), 16) & 0xF if m.group(1) else None), m.group(2)
    m = re.fullmatch(r"(0001000[0-9A-F])([0-9A-F]{8})", t)
    if m:
        code = bytes.fromhex(m.group(2)).decode("latin-1")
        if re.fullmatch(r"[0-9A-Z]{4}", code):
            return int(m.group(1), 16) & 0xF, code
    raise Abort("title ID %r: give the 4-character code (HAAA), 00010002-HAAA or 0001000248414141" % text)


def wad_name(ttype, code, label):
    """Config name of a channel entry: WAD + code + type digit + _label (the digit needs the patched menu)."""
    label = re.sub(r"[^A-Za-z0-9_]", "", label) or "Channel"
    return "WAD%s%d_%s" % (code, ttype, label)


def parse_wad_name(name):
    """(type, code) of a channel entry name; type 1 when there's no digit (stock menu behaviour)."""
    if not name.startswith("WAD") or len(name) < 7:
        return None
    t = name[7] if len(name) > 7 else ""
    return (int(t) if t.isdigit() else 1), name[3:7]


def token(title):
    """Config name from a title: 'SES:Super Smash Bros. Brawl' -> 'SuperSmashBrosBrawl'."""
    t = title[4:] if title.startswith("SES:") else title
    words = re.findall(r"[A-Za-z0-9]+", t)
    s = "".join(w[:1].upper() + w[1:] for w in words)
    return s or "Game"


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def same_game(config_name, title):
    a, b = _norm(config_name), _norm(title[4:] if title.startswith("SES:") else title)
    return bool(a and b) and (a in b or b in a)


# ------------------------------------------------------------------ source
def source_info(path):
    """Check the menu source: a full-size single-layer menu disc (plain debug-signed ISO or scrambled)."""
    info = bw.inspect(path)
    if info["kind"] == "iso_retail":
        raise Abort("this is a retail disc, not a Starlight menu")
    if info.get("short"):
        raise Abort("short (512 MiB) menu banks aren't supported; they are 4.02 menus, which need no game list")
    if info["dual"]:
        raise Abort("a menu disc is single-layer; this is a dual-layer image")
    return info


def make_plain(src, info, out, log=print, progress=None, cancelled=None):
    """OUT = the plain (Wii-encrypted, debug-signed) menu disc."""
    if info["kind"] == "iso_debug":
        log("[menu] copying the menu disc")
        chunks, total = bw._copy_chunks(src, 0, os.path.getsize(src)), os.path.getsize(src)
        dec = False
    else:
        log("[menu] descrambling the menu disc")
        chunks, total, dec = bw._copy_chunks(src, info["disc_at"], hdd.DISC_SIZE), hdd.DISC_SIZE, True
    done = 0
    with open(out, "wb") as f:
        for d in chunks:
            if cancelled and cancelled():
                raise Abort("cancelled")
            f.write(hdd.decrypt(d) if dec else d)
            done += len(d)
            if progress:
                progress(done, total, "plain copy")
    return out


def read_menu(plain, log=print):
    """{'version', 'config', 'files' (lowercase names on disc), 'splash', 'games' [(bank, name)]}."""
    with _guard(log):
        d = mr.Disc(plain)
        try:
            dol = d.read_path("sys/main.dol")
            orig = [p.split("/")[-1] for p, n in mr.walk(d.root) if not n.is_dir]
            names = {x.lower() for x in orig}
            _, cfg, _ = mr.find(d.root, "config.txt")
            text = d.read(cfg.offset, cfg.size).decode("latin-1") if cfg else ""
        finally:
            _close(d)
    v = DOL_MD5.get(hashlib.md5(dol).hexdigest())
    if not v:
        v = "3.00" if b"funmenu_ver_3" in dol else (mr.guess_version(text) if text else None)
        log("[menu] unknown main.dol (md5 %s); guessing menu %s from its contents" % (hashlib.md5(dol).hexdigest(), v))
    splash, games, issues = [], [], []
    if text and v in ("1.01", "2.00", "3.00", "4.02"):
        r = menucfg.parse(v, text)
        splash = [s[7:-4] for s in r["splash"]]
        games = [(e["slot"], e["name"]) for e in r["entries"]]
        issues = menucfg.problems(v, text)
        for p in issues:
            log("[menu] this menu's own config.txt: " + p)
    elif text:
        splash, toks = mr.config_games(text)
        games = [(i + 2, t) for i, t in enumerate(toks)]
    on_disc = sorted(x[7:-4] for x in orig if x.lower().startswith("splash_") and x.lower().endswith(".tpl"))
    return {"version": v, "config": text, "files": names, "splash": splash, "games": games, "problems": issues,
            "splash_files": on_disc}


def open_menu(src, log=print, progress=None, cancelled=None):
    """(write.inspect info, read_menu result) for a menu source. A scrambled source is descrambled only as far
    as its game partition reaches, into a temporary file."""
    info = source_info(src)
    if info["kind"] == "iso_debug":
        return info, read_menu(src, log)
    parts = [p for p in hdd.DiscView(src, info["disc_at"], encrypted=True).partitions() if p["type"] == 0]
    if not parts:
        raise Abort("no game partition on this disc")
    end = max(p["data_off"] + p["data_size"] for p in parts)
    end = -(-end // hdd.CHUNK) * hdd.CHUNK
    fd, tmp = tempfile.mkstemp(prefix="supern0va-menu-", suffix=".iso")
    os.close(fd)
    try:
        done = 0
        with open(tmp, "wb") as f:
            for d in bw._copy_chunks(src, info["disc_at"], min(end, hdd.DISC_SIZE)):
                if cancelled and cancelled():
                    raise Abort("cancelled")
                f.write(hdd.decrypt(d)); done += len(d)
                if progress:
                    progress(done, end, "reading the menu")
        return info, read_menu(tmp, log)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ------------------------------------------------------------------ config
def layout(version, rows):
    """Final entry list [(bank, name, kind)] with fillers, and warnings. kind: 'game', 'filler'.
    rows: [{'bank', 'name', 'dl'}]."""
    warn, used = [], {}
    rows = sorted(rows, key=lambda r: r["bank"])
    dl = [r["name"] for r in rows if r["dl"]]
    if dl and version not in DUAL_LAYER:
        raise Abort("menu %s can't take dual-layer games (%s): it numbers banks by position in config.txt, which "
                    "doesn't handle a game that takes two banks. Remove them, or use a 3.00 menu." % (version, ", ".join(dl)))
    for r in rows:
        p = menucfg.name_problem(r["name"] or "")
        if p:
            nm = r["name"] or ""
            raise Abort("bad name %r: %s" % (nm if len(nm) <= 40 else nm[:40] + "...", p))
        if r["name"].startswith("WAD") and not parse_wad_name(r["name"]):
            raise Abort("%s: 1.01 and 3.00 treat every name starting with WAD as a channel (WAD + 4-character "
                        "title code + _label); rename the game" % r["name"])
        for b in (r["bank"], r["bank"] + 1) if r["dl"] else (r["bank"],):
            if b in used:
                raise Abort("bank %d is used twice (%s and %s)" % (b, used[b], r["name"]))
            used[b] = r["name"] + (" (2nd layer)" if b != r["bank"] else "")
        if r["bank"] < 2:
            raise Abort("%s: games start at bank 2 (bank 1 is the menu)" % r["name"])
        wad = parse_wad_name(r["name"])
        if wad:
            if version not in CHANNELS:
                raise Abort("%s: menu %s can't launch channels (only 1.01 and 3.00 can)" % (r["name"], version))
            if r["dl"]:
                raise Abort("%s: a channel can't be dual-layer" % r["name"])
            if not re.fullmatch(r"[0-9A-Z]{4}", wad[1]):
                raise Abort("%s: the 4 characters after WAD must be the title code (A-Z, 0-9)" % r["name"])
        elif r["bank"] > LADDER_MAX:
            warn.append("%s is in bank %d: the board only boots banks 2-%d, so it won't start" % (r["name"], r["bank"], LADDER_MAX))
    out = []
    if version == "3.00":
        for r in rows:
            out.append((r["bank"], r["name"], "game_dl" if r["dl"] else "game"))
        return out, warn
    pos = 2
    for r in rows:
        while pos < r["bank"]:
            why = used.get(pos, "")
            out.append((pos, FILLER, "filler"))
            warn.append("bank %d: filler entry (%s), because %s counts banks by position; its box boots bank %d "
                        "(a channel entry placed there would fill it instead)" % (pos, why or "empty bank", version, pos))
            pos += 1
        out.append((r["bank"], r["name"], "game"))
        pos = r["bank"] + 1
    return out, warn


def make_config(version, entries, base_text="", comment=None, splash=None, warn=None):
    """config.txt text. Keeps the base's [SPLASHSCREENS] section (comments too; at most two names) and the comment
    lines of its '//ALL GAMES' block, and always closes the list with [END]. splash: names to use if the base has
    none. Checked against the menu's own loader (menucfg); notes go to warn."""
    try:
        text, notes = menucfg.write_config(version, entries, base_text, comment, fallback=splash)
    except ValueError as e:
        raise Abort(str(e))
    if warn is not None:
        warn.extend(notes)
    return text


def disc_splash(menu):
    """A splash screen name from the SPLASH_*.tpl files on a menu disc, for a base config.txt that names none."""
    return (menu.get("splash_files") or [])[:1] if menu else []


def filler_tpls(tmpdir):
    """Plain dark box and rating images for filler entries."""
    from PIL import Image, ImageDraw
    paths = {}
    for kind, size in (("box", (256, 256)), ("rating", (854, 480))):
        im = Image.new("RGB", size, (24, 26, 32))
        dr = ImageDraw.Draw(im)
        dr.rectangle([4, 4, size[0] - 5, size[1] - 5], outline=(70, 74, 84), width=3)
        p = os.path.join(tmpdir, "filler_%s.png" % kind)
        im.save(p)
        paths[kind] = p
    return paths


# ------------------------------------------------------------------ build
def build_menu(src, info, out, version, rows, title, base_text="", log=print, progress=None, cancelled=None,
               keep_iso=None):
    """Make OUT (.grvl) + .irvl for bank 1. rows: [{'bank','name','dl','box','rating'}]; box/rating = image/TPL
    path, or None to keep the disc's BOX_/ESRB_<name>.tpl. Returns (grvl, irvl, warnings).
    keep_iso: also keep the rebuilt plain (debug-signed) menu ISO at this path, e.g. to boot it in Dolphin."""
    if version not in SUPPORTED:
        raise Abort("menu %s has no game list to build (only 1.01, 2.00 and 3.00 do)" % version)
    entries, warn = layout(version, rows)
    outdir = os.path.dirname(os.path.abspath(out))
    need = (3 if keep_iso else 2) * hdd.DISC_SIZE
    if shutil.disk_usage(outdir).free < need:
        raise Abort("not enough space: about %.1f GB needed in %s" % (need / 1e9, outdir))
    tmp = tempfile.mkdtemp(prefix="supern0va-menu-", dir=outdir)
    plain = os.path.join(tmp, "menu.iso")
    try:
        make_plain(src, info, plain, log, progress, cancelled)
        menu = read_menu(plain, log)
        puts, missing = [], []
        cfg = os.path.join(tmp, "config.txt")
        with open(cfg, "w", encoding="latin-1", newline="\r\n") as f:
            f.write(make_config(version, entries, base_text or menu["config"], "built by supern0va",
                                splash=disc_splash(menu), warn=warn))
        puts.append(("config.txt", cfg, "replace"))
        fill = None
        by_name = {r["name"]: r for r in rows}
        for bank, name, kind in entries:
            if kind == "filler":
                if fill is None:
                    fill = filler_tpls(tmp)
                srcs = {"BOX": fill["box"], "ESRB": fill["rating"]}
            else:
                r = by_name[name]
                srcs = {"BOX": r.get("box"), "ESRB": r.get("rating")}
            for pre, p in srcs.items():
                fname = "%s_%s.tpl" % (pre, name)
                if p:
                    tp = os.path.join(tmp, fname)
                    with open(tp, "wb") as f:
                        f.write(bw.load_art(p, "box" if pre == "BOX" else "rating"))
                    puts.append((fname, tp, "put"))
                elif fname.lower() not in menu["files"] and not (pre == "ESRB" and name.startswith("WAD")):
                    missing.append("%s (bank %d)" % (fname, bank))
        seen = set()
        puts = [p for p in puts if not (p[0].lower() in seen or seen.add(p[0].lower()))]
        if missing:
            warn.append("no art for: %s; the menu will draw garbage for those boxes" % ", ".join(missing))
        log("[menu] menu %s: %d entries, %d file(s) to put on the disc" % (version, len(entries), len(puts)))
        types = {parse_wad_name(n)[0] for _, n, k in entries if k != "filler" and parse_wad_name(n)}
        with _guard(log):
            d = mr.Disc(plain, "r+b")
            ranges, used_end, report = mr.plan(d, puts, [])
            for line in report:
                log("[menu]   " + line)
            if types - {1}:
                from . import wadpatch
                fo, code = wadpatch.patch_for(version, d.read_path("sys/main.dol"))
                ranges.append((d.dol_off + fo, code))
                log("[menu] main.dol patched so channel entries can launch title types %s (not only 00010001)" %
                    ", ".join("0001000%X" % t for t in sorted(types)))
            if used_end > d.w.nclusters * mr.CD:
                end_raw = d.w._raw(-(-used_end // mr.CD))
                if end_raw > os.path.getsize(plain):
                    raise Abort("the new files don't fit on the menu disc")
            groups, old_n, new_n, csize = d.w.apply(ranges, used_end)
            d.f.close()
            log("[menu] re-hashed %d group(s), clusters %d -> %d, TMD re-signed (debug)" % (len(groups), old_n, new_n))
            dd = mr.Disc(plain)
            try:
                mr.check(dd, version)
            finally:
                _close(dd)
        grvl, irvl, _ = bw.build(plain, out, title, 1, log=log, progress=progress)
        if keep_iso:
            os.replace(plain, keep_iso)
            log("[menu] plain menu ISO kept: %s (boot it in Dolphin to check the menu)" % keep_iso)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for w in warn:
        log("[menu] note: " + w)
    return grvl, irvl, warn
