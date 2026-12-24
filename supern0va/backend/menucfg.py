"""How each Starlight menu reads config.txt, byte for byte.

This copies the loaders in main.dol (1.01 0x80009BE0, 2.00 0x8000CD68, 3.00 0x80009BE0, 4.02 0x8000A3F4) and was
checked against the real code run under emulation. Use it to check a config before it goes on a disc.

The tokenizer, the same in every version:
  - A '/' at the start of a token skips to the next CR or LF.
  - A token ends at CR, LF or space only. There's no NUL check, and tab is part of the token.
  - CR, LF and spaces after a token are skipped. Nothing is skipped before the first token of the file.
  - A token that reaches the end of the file runs on into whatever follows it in memory ("overrun").

The loader:
  1. The first token must start with "[S" (only two characters are checked), or the menu panics with
     "Missing [SPLASHSCREENS]".
  2. The next token is splash screen 1, whatever it is. The one after is splash screen 2, unless it starts with
     '['; then it is dropped and read again as the next token. So 1 or 2 splash names, never 0 or 3.
  3. 4.02 stops here: its games come from the drive.
  4. The next token must start with "[G", or the menu panics with "Missing [GAMES]".
  5. Games, until a token that starts with '['. A closing token such as [END] is therefore required.
     - 1.01 and 2.00 read one name per entry. Entry i boots bank i + 2, and channel entries count too.
     - 3.00 reads a number token (atoi), then a name token. The entry boots bank N. A missing number shifts every
       later pair.
     - In 1.01 and 3.00, a name starting with "WAD" is a channel 00010001-<name[3:7]>. 2.00 has no channels.
  BOX_<name>.tpl fills a 0xFF-byte field, so names longer than 246 characters run into the next field.
  The list has no length check: past 255 entries it overwrites the splash screen names.
"""
import re

VERSIONS = ("1.01", "2.00", "3.00", "4.02")
SEP = (0x0D, 0x0A, 0x20)
NAME_MAX = 246                       # BOX_<name>.tpl + NUL must fit in 0xFF bytes
SPLASH_MAX = 244                     # SPLASH_<name>.tpl + NUL must fit in 0x100 bytes
ENTRY_MAX = 255                      # entry 256 runs into the splash screen names
TOKBUF = 0x400                       # the loader's token buffer on the stack (about 0x418 bytes)
# where each loader keeps its list: (entry stride, BOX field, ESRB field, words cleared before the sprintf calls, splash)
LAYOUT = {
    "1.01": (0x218, 0x18, 0x117, (0x218,), (0x215F0, 0x216F0)),
    "2.00": (0x204, 0x04, 0x103, (0x204,), (0x20200, 0x20300)),
    "3.00": (0x218, 0x18, 0x117, (0x218,), (0x215F0, 0x216F0)),
    "4.02": (0x218, 0x18, 0x117, (0x218,), (0x215F0, 0x216F0)),
}
STATE_SIZE = 0x40000


class _Overrun(Exception):
    pass


class _Panic(Exception):
    pass


def _cstr(b):
    return bytes(b).split(b"\0")[0].decode("latin-1")


class _Reader:
    def __init__(self, data):
        self.b, self.n, self.pos = data, len(data), 0
        self.buf = bytearray(TOKBUF + 1)             # reused between tokens, as the menu's stack buffer is

    def tok(self, pos=None):
        """Read the token at pos (default: the current position). Returns the token's text and the position after it."""
        b, n = self.b, self.n
        i = self.pos if pos is None else pos
        while True:
            if i >= n:
                raise _Overrun
            if b[i] != 0x2F:
                break
            while True:                              # comment: skip to CR or LF
                if i >= n:
                    raise _Overrun
                if b[i] in (0x0D, 0x0A):
                    break
                i += 1
            while i < n and b[i] in SEP:
                i += 1
        j = i
        while True:
            if j >= n:
                raise _Overrun
            if b[j] in SEP:
                break
            j += 1
        t = b[i:j]
        if len(t) >= TOKBUF:
            raise _Overrun                           # would overflow the stack buffer; treat as a crash
        self.buf[0:len(t)] = t
        self.buf[len(t)] = 0
        while j < n and b[j] in SEP:
            j += 1
        return _cstr(self.buf), j

    def first(self):
        return self.buf[0]


def _s8(x):
    return x - 256 if x >= 0x80 else x


def _tid(buf):
    """Title ID as the 1.01/3.00 entry builder makes it, sign extension included."""
    hi, lo = 0x00010001, 0
    for k, sh in ((3, 24), (4, 16), (5, 8), (6, 0)):
        v = (_s8(buf[k]) << sh) & 0xFFFFFFFF
        lo |= v
        if v & 0x80000000:
            hi |= 0xFFFFFFFF
    return (hi << 32) | lo


def _atoi(s):
    m = re.match(r"[ \t\n\v\f\r]*([+-]?)(\d*)", s)
    if not m or not m.group(2):
        return 0
    v = int(m.group(2))
    v = -v if m.group(1) == "-" else v
    return max(-0x80000000, min(0x7FFFFFFF, v))


def _put(mem, at, text):
    b = text.encode("latin-1") + b"\0"
    if at + len(b) <= len(mem):
        mem[at:at + len(b)] = b


def _get(mem, at):
    return _cstr(mem[at:at + 0x400])


def parse(version, text):
    """{'splash': [files], 'entries': [{'name','box','esrb','wad','tid','bank','slot'}], 'panic': str|None,
    'overrun': bool}. The strings are read back from a model of the menu's memory, so an over-long name shows
    up the way the menu sees it. On a panic or an overrun, 'entries' holds what was read before it."""
    if version not in VERSIONS:
        raise ValueError("menu %s has no config.txt loader" % version)
    data = text.encode("latin-1") if isinstance(text, str) else bytes(text)
    stride, fbox, fesrb, zeros, spl = LAYOUT[version]
    mem = bytearray(STATE_SIZE)
    r = _Reader(data)
    meta = []                                        # (base, wad, tid, idx, name) per entry
    res = {"version": version, "splash": [], "entries": [], "panic": None, "overrun": False}
    try:
        t, r.pos = r.tok()
        if not (r.buf[0] == 0x5B and r.buf[1] == 0x53):
            raise _Panic("Missing [SPLASHSCREENS] in config.txt")
        t, p1 = r.tok()
        _put(mem, spl[0], "SPLASH_%s.tpl" % t)
        t, p2 = r.tok(p1)
        _put(mem, spl[1], "SPLASH_%s.tpl" % t)
        if r.buf[0] == 0x5B:
            mem[spl[1]] = 0
            r.pos = p1
        else:
            r.pos = p2
        if version == "4.02":
            return _done(res, mem, spl, meta, version)
        t, r.pos = r.tok()
        if not (r.buf[0] == 0x5B and r.buf[1] == 0x47):
            raise _Panic("Missing [GAMES] in config.txt")
        t, r.pos = r.tok()
        while r.buf[0] != 0x5B:
            n = len(meta)
            if version == "3.00":
                x = (_atoi(t) - 2) & 0xFFFFFFFF
                t, r.pos = r.tok()
                idx = x - (1 << 32) if x & 0x80000000 else x
            else:
                idx = n
            base = n * stride
            wad = version != "2.00" and r.buf[0:3] == b"WAD"
            tid = _tid(r.buf) if wad else 0
            if version != "2.00" and base + 0x220 <= STATE_SIZE:
                mem[base + 0x21C:base + 0x220] = (idx & 0xFFFFFFFF).to_bytes(4, "big")
            for z in zeros:
                if base + z + 4 <= STATE_SIZE:
                    mem[base + z:base + z + 4] = bytes(4)
            if version != "2.00" and base + 0x18 <= STATE_SIZE:
                mem[base + 8:base + 12] = int(wad).to_bytes(4, "big")
                mem[base + 0x10:base + 0x18] = tid.to_bytes(8, "big")
            _put(mem, base + fbox, "BOX_%s.tpl" % t)
            _put(mem, base + fesrb, "ESRB_%s.tpl" % t)
            meta.append((base, t))
            mem[0:4] = (len(meta)).to_bytes(4, "big")
            t, r.pos = r.tok()
    except _Panic as e:
        res["panic"] = str(e)
    except _Overrun:
        res["overrun"] = True
    return _done(res, mem, spl, meta, version)


def _done(res, mem, spl, meta, version):
    stride, fbox, fesrb = LAYOUT[version][:3]
    for base, name in meta:
        e = {"name": name, "box": _get(mem, base + fbox), "esrb": _get(mem, base + fesrb), "wad": 0, "tid": None}
        if version == "2.00":
            e["bank"] = e["slot"] = base // stride + 2
        else:
            e["wad"] = int.from_bytes(mem[base + 8:base + 12], "big")
            idx = int.from_bytes(mem[base + 0x21C:base + 0x220], "big", signed=True)
            if e["wad"]:
                e["tid"] = "%016X" % int.from_bytes(mem[base + 0x10:base + 0x18], "big")
            e["slot"] = idx + 2                      # the bank number the line gives, channels included
            e["bank"] = None if e["wad"] else idx + 2
        res["entries"].append(e)
    res["splash"] = [s for s in (_get(mem, a) for a in spl) if s]
    return res


def problems(version, text, ladder=(2, 28)):
    """Plain-language problems that would stop the menu or boot the wrong thing; empty if the config is clean."""
    r = parse(version, text)
    out = []
    if r["panic"]:
        out.append("the menu stops with \"%s\"" % r["panic"])
    if r["overrun"]:
        out.append("the menu reads past the end of config.txt: the list needs a closing [END] line, and the file "
                   "must end with a line break")
    ents = r["entries"]
    for e in ents:
        if len(e["name"]) > NAME_MAX:
            out.append("%s...: names longer than %d characters overflow the menu's box-art field" % (e["name"][:20], NAME_MAX))
        if "\t" in e["name"]:
            out.append("%r: tab isn't a separator, so it's part of the name" % e["name"])
    off = [e for e in ents if not e["wad"] and not ladder[0] <= e["bank"] <= ladder[1]]
    if off:
        out.append("%d entr%s boot%s a bank outside the board's ladder (%d-%d), so %s won't start: %s" % (
            len(off), "y" if len(off) == 1 else "ies", "s" if len(off) == 1 else "", ladder[0], ladder[1],
            "it" if len(off) == 1 else "they", ", ".join("%s (bank %d)" % (e["name"][:30], e["bank"]) for e in off[:6])
            + (", ..." if len(off) > 6 else "")))
    if len(ents) > ENTRY_MAX:
        out.append("%d entries: past %d the list overwrites the splash screen names" % (len(ents), ENTRY_MAX))
    if version == "3.00":
        bad = next((e for e in ents if e["name"].isdigit() or e["name"].startswith("[")), None)
        if bad:
            out.append("entry %r: a 3.00 line is 'N Name'; a line with only a name or only a number shifts every "
                       "later entry" % bad["name"])
    elif version in ("1.01", "2.00"):
        nums = [e for e in ents if e["name"].lstrip("+-").isdigit()]
        if nums:
            out.append("%d entr%s named only by a number (%s): this looks like a 3.00 list ('N Name'); %s shows each "
                       "number as a box of its own" % (len(nums), "y is" if len(nums) == 1 else "ies are",
                                                       ", ".join(e["name"] for e in nums[:5]), version))
    if version == "2.00" and any(e["name"].startswith("WAD") for e in ents):
        out.append("2.00 has no channel entries: a WAD... name is shown as a game box and boots its bank")
    return out


# ----------------------------------------------------------------------------- writing
NAME_OK = re.compile(r"[!-~]+")       # printable ASCII, no space


def name_problem(name, limit=NAME_MAX):
    """Why a menu can't use this name, or None."""
    if not name:
        return "empty name"
    if not NAME_OK.fullmatch(name):
        return "use printable ASCII without spaces or tabs (the menu splits names at spaces, and a tab or other " \
               "byte becomes part of the file name)"
    if name[0] in "/[":
        return "a name can't start with '/' (comment) or '[' (end of the list)"
    if len(name) > limit:
        return "%d characters; the menu's file name field holds %d" % (len(name), limit)
    return None


def _splash_block(old):
    """(lines of the base's [SPLASHSCREENS] section after its header, names in them)."""
    lines = old.split("\n")
    start = next((k for k, l in enumerate(lines) if l.strip().startswith("[S")), None)
    if start is None:
        return [], []
    keep, names = [], []
    for l in lines[start + 1:]:
        s = l.strip()
        if s.startswith("["):
            break
        toks = []
        for t in s.split(" "):
            if t.startswith("/"):
                break
            if t:
                toks.append(t)
        keep.append((l.rstrip(), toks))
        names += toks
    return keep, names


def write_config(version, items, base_text="", comment=None, splash=None, fallback=None):
    """config.txt text for a 1.01 / 2.00 / 3.00 menu, and notes.

    items: [(bank, name, kind)] in list order; kind 'game', 'game_dl' (3.00: bank+1 is the second layer) or 'filler'.
    The base's [SPLASHSCREENS] section is kept with its comments (extra names are commented out), and so are the
    comment lines of its '//ALL GAMES' reference block. splash: names that replace the base's; fallback: names to
    use when the base has none. The text always closes the list with [END] and a line break. It is checked with
    parse() and raises ValueError if this menu would read it differently."""
    if version not in ("1.01", "2.00", "3.00"):
        raise ValueError("menu %s has no game list in config.txt" % version)
    notes = []
    old = (base_text or "").replace("\r\n", "\n").replace("\r", "\n")
    keep, names = _splash_block(old)
    if splash:
        keep, names = [(n, [n]) for n in splash], list(splash)
    elif not names and fallback:
        keep = keep + [(n, [n]) for n in fallback[:2]]
        names = list(fallback[:2])
        notes.append("the base config.txt names no splash screen; using %s" % ", ".join(names))
    if not names:
        raise ValueError("config.txt needs one or two splash screen names (SPLASH_<name>.tpl)")
    out, used = ["[SPLASHSCREENS]"], []
    for line, toks in keep:
        if not toks:
            out.append(line)
            continue
        for t in toks:
            if len(used) == 2:
                out.append("//%s   (the menu reads at most two splash screens)" % t)
                notes.append("splash screen %s commented out: the menu reads at most two" % t)
                continue
            p = name_problem(t, SPLASH_MAX)
            if p:
                raise ValueError("splash screen %r: %s" % (t, p))
            used.append(t)
            out.append(line if len(toks) == 1 else t)
    while len(out) > 1 and not out[-1].strip():
        out.pop()
    out += ["", "[GAMES]"]
    if comment:
        out.append("//" + comment)
    for bank, name, kind in items:
        p = name_problem(name)
        if p:
            raise ValueError("%s: %s" % (name if len(name) <= 40 else name[:40] + "...", p))
        if version == "3.00":
            out.append("%d %s" % (bank, name))
            if kind == "game_dl":
                out.append("//%d (second layer of %s)" % (bank + 1, name))
        else:
            out.append(name)
    k = old.find("//ALL GAMES")
    if k >= 0:
        ref = []
        for l in old[k:].split("\n"):
            s = l.strip()
            if s.startswith("["):
                break
            if s.startswith("/"):
                ref.append(l.rstrip())
        out += [""] + ref
    out += ["[END]", "", ""]
    text = "\n".join(out)
    _verify(version, text, items, used)
    return text, notes


def _verify(version, text, items, splash):
    r = parse(version, text)
    if r["panic"] or r["overrun"]:
        raise ValueError("internal error: the menu would %s" % (r["panic"] or "read past the end of the file"))
    got = [(e["slot"], e["name"]) for e in r["entries"]]
    if version == "3.00":
        want = [(b, n) for b, n, k in items]
    else:
        want = [(i + 2, n) for i, (b, n, k) in enumerate(items)]
        if any(b != i + 2 for i, (b, n, k) in enumerate(items)):
            raise ValueError("menu %s boots by position: entry %d is bank %d, not the bank given" %
                             (version, next(i for i, (b, n, k) in enumerate(items) if b != i + 2) + 2,
                              next(i for i, (b, n, k) in enumerate(items) if b != i + 2) + 2))
    if got != want:
        raise ValueError("internal error: the menu would list %r instead of %r" % (got[:5], want[:5]))
    if r["splash"] != ["SPLASH_%s.tpl" % s for s in splash]:
        raise ValueError("internal error: the menu would show splash screens %r" % r["splash"])


# ----------------------------------------------------------------------------- command line
def describe(version, text):
    r = parse(version, text)
    out = ["menu %s reads this config.txt as:" % version]
    out.append("  splash screens: %s" % (", ".join(r["splash"]) or "none"))
    if version != "4.02":
        out.append("  %d entr%s:" % (len(r["entries"]), "y" if len(r["entries"]) == 1 else "ies"))
        for i, e in enumerate(r["entries"]):
            what = ("channel %s" % e["tid"]) if e["wad"] else "boots bank %d" % e["bank"]
            out.append("    %3d  %-36s %s" % (i + 1, e["name"][:36], what))
    for p in problems(version, text):
        out.append("  PROBLEM: " + p)
    if not problems(version, text):
        out.append("  no problems")
    return "\n".join(out)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Show how a Starlight menu reads a config.txt (the loader in main.dol, "
                                             "copied byte for byte).")
    ap.add_argument("config", help="config.txt")
    ap.add_argument("--version", "-v", choices=VERSIONS + ("all",), default="all",
                    help="menu version (default: all four)")
    a = ap.parse_args(argv)
    text = open(a.config, "rb").read()
    for v in (VERSIONS if a.version == "all" else (a.version,)):
        print(describe(v, text))
        print()


if __name__ == "__main__":
    main()
