"""Retail ISO -> debug-signed ISO helpers (copy of supernova_tools/retail2starlight.py; keep both in step)."""
#!/usr/bin/env python3
"""
retail2starlight.py - turn a retail Wii disc image into a Starlight Fun Center HDD bank.

Pipeline:
  1. Inspect the input ISO (must be a single-layer Wii image).
  2. rvthtool extract --recrypt=debug   (GerbilSoft's RVT-H Tool)
       - re-encrypts every partition with the debug common key
       - re-signs ticket + TMD with the debug keys (real signatures, not fakesigned)
       - removes the update partition from the partition table
  3. Strip the update partition data: rvthtool only drops the table entry, so the
     retail update partition bytes (retail IOS / System Menu) are zeroed here.
     Optionally put back a debug update partition taken from an SES image
     (--update-from), so the layout matches the images Nintendo put on the HDDs.
  4. Wrap it in the HDD format: SDK header + disc + padding (+ TPLs), 3DES-encrypted
     (starlight.py build).
  5. Optionally write it into an HDD image/device slot and add the table entry.

Example:
  python3 retail2starlight.py "Wii Sports (USA).iso" WiiSports.enc.bank \\
      --update-from SESWIIFC001443.img:2 --tpl1 files/BOX_WiiSports.tpl

  python3 starlight.py write HDD_COPY.img 25 WiiSports.enc.bank --name "Wii Sports 1.0" --yes
"""
import argparse, os, shutil, struct, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
from . import hdd as sl  # noqa: E402

PTBL = 0x40000


def find_rvthtool(path):
    cands = [path] if path else [os.path.join(HERE, 'rvthtool'), os.path.join(HERE, 'rvthtool.exe'),
                                 shutil.which('rvthtool') or '']
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise SystemExit('rvthtool not found; pass --rvthtool PATH')


def open_view(spec):
    """An ISO path, or HDD:BANK for a bank inside a Starlight HDD image."""
    if ':' in spec and not os.path.exists(spec):
        hdd, bank = spec.rsplit(':', 1)
        return sl.DiscView(hdd, sl.bank_offset(int(bank)) + sl.PRE_SIZE, encrypted=True)
    return sl.DiscView(spec)


def extent(p):
    return p['offset'], p['data_off'] + p['data_size']


def write_ptable(f, parts):
    """Rewrite the 4-group partition table at 0x40000 with entries packed from 0x40020."""
    groups = [[p for p in parts if p['group'] == g] for g in range(4)]
    hdr, body = bytearray(0x20), bytearray()
    pos = PTBL + 0x20
    for g, ps in enumerate(groups):
        if ps:
            struct.pack_into('>II', hdr, g * 8, len(ps), pos >> 2)
            for p in ps:
                body += struct.pack('>II', p['offset'] >> 2, p['type'])
            pos += len(ps) * 8
    f.seek(PTBL)
    f.write(bytes(hdr) + bytes(body) + bytes(max(0, 0x100 - len(body))))


def strip_update(debug_iso, orig_parts):
    """Zero the update partition(s) of the original image inside the rvthtool output."""
    view = sl.DiscView(debug_iso)
    kept = view.partitions()
    if any(p['type'] == 1 for p in kept):
        # Older/other rvthtool builds may leave the entry; drop it here.
        kept = [p for p in kept if p['type'] != 1]
        with open(debug_iso, 'r+b') as f:
            write_ptable(f, kept)
    zeroed = 0
    with open(debug_iso, 'r+b') as f:
        for p in orig_parts:
            if p['type'] != 1:
                continue
            lo, hi = extent(p)
            for k in kept:
                klo, khi = extent(k)
                if klo < hi and lo < khi:
                    raise SystemExit('update partition overlaps a kept partition; refusing to zero it')
            f.seek(lo)
            left = hi - lo
            while left:
                n = min(left, 8 << 20)
                f.write(bytes(n))
                left -= n
            zeroed += hi - lo
            print(f'  zeroed retail update partition {lo:#x}-{hi:#x}')
    return kept, zeroed


def transplant_update(debug_iso, src_spec, kept):
    src = open_view(src_spec)
    ups = [p for p in src.partitions() if p['type'] == 1]
    if not ups:
        raise SystemExit(f'{src_spec} has no update partition')
    up = ups[0]
    if 'CA00000002' not in up['issuer']:
        raise SystemExit(f'update partition in {src_spec} is not debug-signed ({up["issuer"]})')
    lo, hi = extent(up)
    for k in kept:
        klo, khi = extent(k)
        if klo < hi and lo < khi:
            raise SystemExit(f'SES update partition {lo:#x}-{hi:#x} would overlap partition at {klo:#x}')
    with open(debug_iso, 'r+b') as f:
        pos = lo
        while pos < hi:
            n = min(8 << 20, hi - pos)
            f.seek(pos)
            f.write(src.read(pos, n))
            pos += n
        new = [dict(up, group=0)] + kept
        write_ptable(f, new)
    print(f'  copied debug update partition {lo:#x}-{hi:#x} (tid {up["title_id"]}, IOS{up["ios"]}) from {src_spec}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('iso', help='retail Wii disc image (plain .iso/.gcm, single layer)')
    ap.add_argument('out', help='output encrypted bank file')
    ap.add_argument('--rvthtool', help='path to rvthtool (default: next to this script, then PATH)')
    ap.add_argument('--debug-iso', help='where to keep the debug-signed intermediate ISO '
                                        '(default: OUT.debug.iso, deleted at the end unless --keep)')
    ap.add_argument('--keep', action='store_true', help='keep the debug-signed intermediate ISO')
    ap.add_argument('--resume', action='store_true', help='reuse an existing --debug-iso and skip rvthtool')
    ap.add_argument('--update-from', metavar='ISO|HDD:BANK',
                    help='copy the debug update partition from an SES image instead of leaving none')
    ap.add_argument('--ios', type=int, help='force IOS version in the TMD (rvthtool --ios)')
    ap.add_argument('--header', default='new', help="SDK header: 'new' (checksum 0), a 0x8000 file, or HDD:BANK")
    ap.add_argument('--checksum', help='force the SDK header data CRC (u16 at 0x832); normally computed')
    ap.add_argument('--name', help='menu name: also write OUT.sdkheader.bin / .sdkheader.enc.bin / .title.bin')
    ap.add_argument('--bank', type=int, default=0, help='bank number recorded in the title sector')
    ap.add_argument('--tpl1', help='box art: .tpl, any image (made 256x256), or HDD:BANK to copy one')
    ap.add_argument('--tpl2', help='rating screen: .tpl, any image (made 854x480), or HDD:BANK to copy one')
    ap.add_argument('--padding', help='0x18000-byte file to use as the padding (default: zeros)')
    ap.add_argument('--verify', action='store_true', help='run rvthtool verify on the debug ISO (slow)')
    ap.add_argument('--debug-only', action='store_true',
                    help='stop after making the stripped, debug-signed ISO (written to OUT, no HDD wrapping)')
    ap.add_argument('-j', '--jobs', type=int)
    a = ap.parse_args()

    debug_iso = a.out if a.debug_only else (a.debug_iso or a.out + '.debug.iso')

    print(f'[1/4] input: {a.iso}')
    size = os.path.getsize(a.iso)
    view = sl.DiscView(a.iso)
    h = view.header()
    if not h['magic_ok']:
        raise SystemExit('not a Wii disc image (no Wii magic at 0x18). WBFS/CISO/RVZ: convert to plain ISO first.')
    sl.describe_disc(view)
    orig_parts = view.partitions()
    dual = size > sl.DISC_SIZE or any(p['data_off'] + p['data_size'] > sl.DISC_SIZE for p in orig_parts)
    if size > sl.DL_DISC_SIZE:
        raise SystemExit(f'image is {size:#x} bytes, larger than a dual-layer disc')
    if dual:
        print('  dual-layer: the bank takes two consecutive slots; TPLs, if given, go in the second slot '
              '(+0x118270000, where firmware 1.40 serves them to menu 4.02)')
    if not any(p['type'] == 0 for p in orig_parts):
        raise SystemExit('no game partition found')

    if a.resume and os.path.exists(debug_iso):
        print(f'[2/4] reusing {debug_iso}')
    else:
        rt = find_rvthtool(a.rvthtool)
        cmd = [rt, 'extract', '--recrypt=debug']
        if a.ios:
            cmd.append(f'--ios={a.ios}')
        cmd += [a.iso, debug_iso]
        print('[2/4] ' + ' '.join(cmd))
        if os.path.exists(debug_iso):
            os.remove(debug_iso)
        r = subprocess.run(cmd)
        if r.returncode != 0 or not os.path.exists(debug_iso):
            raise SystemExit(f'rvthtool failed (exit {r.returncode})')
        full = sl.DL_DISC_SIZE if dual else sl.DISC_SIZE
        if os.path.getsize(debug_iso) < full:
            with open(debug_iso, 'r+b') as f:   # scrubbed/short input: pad to full size
                f.truncate(full)

    print('[3/4] update partition')
    kept, _ = strip_update(debug_iso, orig_parts)
    if a.update_from:
        transplant_update(debug_iso, a.update_from, kept)
    dv = sl.DiscView(debug_iso)
    sl.describe_disc(dv)
    not_debug = [p for p in dv.partitions() if 'CA00000002' not in p['issuer']]
    if not_debug:
        raise SystemExit(f'partitions still not debug-signed: {[hex(p["offset"]) for p in not_debug]}')
    if a.verify:
        rt = find_rvthtool(a.rvthtool)
        subprocess.run([rt, 'verify', debug_iso], check=False)

    if a.debug_only:
        print(f'done: debug-signed ISO without retail update partition: {debug_iso}')
        return

    print('[4/4] building HDD bank')
    hdr = sl.load_template_header(a.header)
    t1, t2 = sl._tpl_arg(a.tpl1, 'box', a), sl._tpl_arg(a.tpl2, 'rating', a)
    pad = open(a.padding, 'rb').read() if a.padding else None
    i = sl.build_bank(a.out, debug_iso, hdr, t1, t2, pad, a.jobs,
                      data_crc=int(a.checksum, 0) if a.checksum else None, dual_layer=dual)
    print(f'done: {a.out} ({i.length:#x} bytes, {i.count:#x} blocks)')
    sl.print_bank_info(i, a.name, a.bank)
    if a.name:
        prefix = a.out[:-len('.enc.bank')] if a.out.endswith('.enc.bank') else (a.out[:-len('.bank')] if a.out.endswith('.bank') else a.out)
        for pth in sl.write_header_files(prefix, i, a.name, a.bank):
            print(f'  wrote {pth}')
    if not (a.keep or a.debug_iso):
        os.remove(debug_iso)
    print('next: python3 starlight.py write <HDD copy> <slot> "%s" --name "<menu name>" --yes' % a.out)


if __name__ == '__main__':
    main()
