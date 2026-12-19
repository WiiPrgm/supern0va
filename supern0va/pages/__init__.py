from .banks import BanksPage
from .slots import SlotsPage
from .write import WritePage
from .menuart import MenuArtPage
from .board import BoardPage
from .usbcmds import UsbCommandsPage
from .log import LogPage

PAGES = [  # (sidebar label, class)
    ("Banks", BanksPage),
    ("Wii", SlotsPage),
    ("Write a game", WritePage),
    ("Menu and box art", MenuArtPage),
    ("Board and firmware", BoardPage),
    ("USB commands", UsbCommandsPage),
    ("Log", LogPage),
]
