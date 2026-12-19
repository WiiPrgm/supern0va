from .base import Page
from ..widgets import action_button


class LogPage(Page):
    title = "Log"

    def __init__(self, registry, state, log_widget=None):
        super().__init__(registry, state)
        self.lay.addWidget(state.log_widget, 1)
