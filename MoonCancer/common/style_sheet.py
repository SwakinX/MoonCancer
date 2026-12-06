# coding: utf-8
from enum import Enum

from qfluentwidgets import StyleSheetBase, Theme, qconfig


class StyleSheet(StyleSheetBase, Enum):

    LINK_CARD = "link_card"
    SAMPLE_CARD = "sample_card"
    HOME_INTERFACE = "home_interface"
    SETTING_INTERFACE = "setting_interface"
    CHEAT_INTERFACE = "cheat_interface"
    LOG_DOCK = "log_dock"
    BANNER_WIDGET = "banner_widget"
    IMAGE_PREVIEW_WINDOW = "image_preview_window"
    CONFIG_TAB_BAR = "config_tab_bar"

    def path(self, theme=Theme.AUTO):
        theme = qconfig.theme if theme == Theme.AUTO else theme
        qss_path = f":/qss/{theme.value.lower()}/{self.value}.qss"
        return qss_path
