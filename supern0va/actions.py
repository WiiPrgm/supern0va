"""Every button in the GUI calls an action by name through ActionRegistry.run().

No action is implemented yet: each one logs "not implemented" and returns None.
To implement one, put its code INSIDE the program, in supern0va/backend/
(ported from the matching script in ../starlight_usb/ or tool in supern0va_tools/;
the scripts stay as standalone test tools), then register it:

    registry.implement("bank.refresh", refresh_banks)

The table below is the single list of what the GUI can do; keep it in sync with
CUSTOM_TOOLS.md and starlight_usb/README.md.
"""
from dataclasses import dataclass


@dataclass
class Action:
    name: str
    label: str
    source: str          # the standalone script/tool its backend code is ported from
    destructive: bool = False
    fn: object = None    # set by implement()


ACTIONS = [
    # connection / board info
    Action("board.connect", "Connect to board", "starlight_usb/usbcore.py"),
    Action("board.disconnect", "Disconnect", "starlight_usb/usbcore.py"),
    Action("board.state", "Read board state", "starlight_usb/info/op64_get_state.py"),
    Action("board.bank_count", "Read bank count", "starlight_usb/info/op11_get_bank_count.py"),
    Action("board.slot_table", "Check Wii (slot table)", "starlight_usb/info/op03_get_slot_status.py"),
    Action("board.id_block", "Read ID block", "starlight_usb/info/op2B_read_id32.py"),
    Action("board.status_regs", "Read status bytes (0x01, 0x65, 0x6E; A/B 0x6F; C/D 0x4E, 0x52)", "starlight_usb/info/op01, op65, op6E, op6F; buildC/op4E, op52"),
    Action("board.unlock_magic", "Unlock (0x13)", "starlight_usb/auth/op13_magic_unlock.py"),
    Action("board.unlock_tea", "Unlock (TEA)", "starlight_usb/flows/unlock_tea.py"),
    Action("board.set_token", "Set host token", "starlight_usb/auth/op1D_set_token.py"),
    # board.read_bd4e (0x6F) removed from the UI in v0.4.1: returned nothing useful; see README "Parked commands"
    Action("board.read_bd4e", "Read RAM at 0xBD4E", "starlight_usb/info/op6F_read_ram_BD4E.py"),
    Action("board.lock", "Lock board", "starlight_usb/auth/op13_magic_unlock.py --value 0 --index 0"),
    Action("board.verify", "Verify board (device authentication)", "starlight_usb/auth/op1C + op29 (fw/odem_auth.py)"),
    Action("board.dump_flash", "Dump flash…", "starlight_usb/flows/dump_flash.py"),
    Action("board.patch_dongle", "Patch firmware (dongle check, Send to Wii lock, real eject)…", "nodongle.py (offline)"),
    Action("board.flash_firmware", "Flash firmware over USB…", "starlight_usb/flows/flash_firmware.py (0x09/0x0A/0x0B)", True),
    # banks
    Action("bank.refresh", "Refresh bank list", "starlight_usb/flows/list_banks.py"),
    Action("bank.query_protection", "Is bank protected?", "starlight_usb/titles/op1E_query_protection.py"),
    Action("bank.verify_sum", "Verify block sum", "starlight.py blocksum"),
    Action("bank.replace_art", "Replace box art", "starlight.py tpl-write", True),
    Action("bank.delete", "Delete bank (clear title)", "starlight_usb/write/op10_clear_title.py", True),
    Action("bank.write_title", "Write title sector…", "starlight_usb/write/op5B_raw_sector_write.py", True),
    Action("bank.restore_checks", "Restore a bank's block sum and count from its .irvl", "0x0D + 0x5B", True),
    Action("bank.add_game", "Add game…", "retail2starlight.py + starlight_usb/flows/write_bank.py", True),
    # slots
    Action("slot.mount", "Send to Wii (mount bank, slot 0)", "starlight_usb/slots/op04_mount_bank.py"),
    Action("slot.unmount", "Eject from Wii (unmount slot 0)", "starlight_usb/slots/op05_unmount_slot.py"),
    # writing
    Action("write.build_bank", "Build .grvl + .irvl", "starlight.py build"),
    Action("write.write_bank", "Write .grvl to board", "starlight_usb/flows/write_bank.py", True),
    Action("write.hdd_extract", "Extract .irvl + .grvl from an HDD image", "starlight.py rawextract"),
    Action("write.verify", "Verify a .grvl against its .irvl", "starlight.py blocksum"),
    Action("write.hdd_verify", "Verify HDD image banks against their table", "starlight.py blocksum HDD:BANK"),
    # menu and art
    Action("menu.open_disc", "Open a menu disc (read its version, config.txt and art)", "menurepack.py ls/check"),
    Action("menu.from_config", "Fill the game list from the menu's config.txt", "menurepack.py check"),
    Action("menu.from_unit", "Fill the game list from the connected unit's banks", "0x2B titles"),
    Action("menu.from_hdd", "Fill the game list from an HDD image's bank table", "starlight.py list"),
    Action("menu.add_channel", "Add a channel (WAD title) entry to the menu", "config.txt WADxxxxT_ + main.dol patch"),
    Action("menu.check_config", "Check a config.txt with each menu's own loader", "menucfg.py (loaders copied from main.dol)"),
    Action("menu.rebuild", "Build a menu .grvl + .irvl with the new game list", "menurepack.py mkconfig + build"),
    Action("menu.make_tpl", "Make box-art TPL from image", "ng3hdd.make_tpl / starlight.py"),
    # HDD image mode (offline: image files or an unlocked drive)
    Action("hdd.open", "Open an HDD image", "starlight.py list/info"),
    Action("hdd.open_drive", "Open a Starlight drive (Linux, read-only)", "starlight.py list on /dev/sdX"),
    Action("hdd.unlock", "Unlock a drive (ATA password from a NOR image)", "ata_unlock.py (backend/ataunlock.py)", True),
    Action("hdd.backup_table", "Back up the bank table", "dd bs=512 count=64"),
    Action("hdd.info", "Bank info", "starlight.py info"),
    Action("hdd.verify", "Verify a bank's block sum", "starlight.py blocksum HDD:BANK"),
    Action("hdd.extract", "Extract .irvl + .grvl", "starlight.py rawextract --full"),
    Action("hdd.export_art", "Export box art", "starlight.py tpl-extract --png"),
    Action("hdd.write_bank", "Write a .grvl into a slot", "starlight.py write", True),
    Action("hdd.rename", "Rename a bank", "title sector +0x00", True),
    Action("hdd.delete", "Delete a bank (clear its title sector)", "title sector", True),
    Action("hdd.clear_token", "Clear a bank's start token", "title sector +0x44", True),
    Action("hdd.checks_from_irvl", "Restore block sum/count from the .irvl", "title sector +0x4C/+0x50", True),
    Action("hdd.recompute", "Recompute a bank's block sum", "starlight.py blocksum", True),
    Action("hdd.replace_art", "Replace box art / rating screen", "starlight.py tpl-write", True),
    # raw usb
    Action("usb.send_raw", "Send USB command", "starlight_usb/<group>/opXX_*.py"),
]


class ActionRegistry:
    def __init__(self, log, ctx=None):
        self.log = log                      # callable(str)
        self.ctx = ctx                      # passed to every action (the MainWindow)
        self.by_name = {a.name: a for a in ACTIONS}

    def implement(self, name, fn):
        self.by_name[name].fn = fn

    def is_implemented(self, name):
        return self.by_name[name].fn is not None

    def run(self, name, ctx=None, **kw):
        a = self.by_name.get(name)
        if a is None:
            self.log(f"[error] unknown action {name}")
            return None
        if a.fn is None:
            self.log(f"[todo] {a.label} ({name}) is not implemented yet; will use {a.source}")
            return None
        c = ctx if ctx is not None else self.ctx
        if getattr(c, "busy", False):
            self.log(f"[busy] {a.label}: wait for the current operation to finish")
            return None
        self.log(f"[run] {a.label}")
        try:
            return a.fn(ctx if ctx is not None else self.ctx, **kw)
        except Exception as e:              # show the error, keep the GUI running
            self.log(f"[error] {a.label}: {e}")
            return None
