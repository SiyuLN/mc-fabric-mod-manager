"""라이트 / 다크 테마: 색상표, 스타일시트, 팔레트."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from .config import ASSETS_DIR, DEFAULT_THEME
from .mods import Status

ACCENT = "#1bd96a"  # Modrinth 초록
ON_ACCENT = "#0d0f12"

# 테마별 색상. 스타일시트, 팔레트, 표의 상태 색이 모두 여기서 나옵니다.
THEMES: dict[str, dict] = {
    "dark": {
        "bg": "#15171c", "card": "#1d2027", "border": "#2a2e37",
        "input": "#262a33", "input_border": "#323743",
        "text": "#e4e6eb", "muted": "#8b929c", "field": "#b8bdc6", "check_text": "#c9ccd3",
        "strong": "#ffffff", "placeholder": "#6b717c", "disabled_text": "#6b717c",
        "btn": "#2a2f39", "btn_border": "#353b47", "btn_hover": "#333946", "btn_pressed": "#262a33",
        "btn_dis_text": "#5d636e", "btn_dis_bg": "#20232a",
        "primary_hover": "#3be583", "primary_pressed": "#17b95a",
        "primary_dis_bg": "#1e3b2b", "primary_dis_text": "#5f7d6b",
        "ind_border": "#4a5160", "ind_dis_bg": "#1f2229", "ind_dis_border": "#30353f",
        "alt_row": "#202430", "sel_bg": "#263a30", "sel_text": "#ffffff",
        "popup_sel_bg": "#2f5a42", "popup_sel_text": "#ffffff",
        "scroll": "#3a404c", "scroll_hover": "#4a5160", "tooltip_border": "#3a404c",
        "notice": "#f0a44b", "warn": "#ef6f6f", "warn_bg": "#3a2322", "warn_border": "#5c3330",
        "dep_bg": "#1f3350", "user_bg": "#35284d", "dep_mark": "#5b9cf5", "user_mark": "#a57cf0",
        "danger": "#e5484d", "danger_hover": "#f06368",
        "status": {Status.OUTDATED: "#f5a524", Status.CHANGE: "#b8bdc6", Status.UP_TO_DATE: ACCENT,
                   Status.INCOMPATIBLE: "#ef5f5f", Status.DUPLICATE: "#ef5f5f", Status.UNKNOWN: "#7d8590"},
    },
    "light": {
        "bg": "#f3f4f6", "card": "#ffffff", "border": "#e2e5ea",
        "input": "#ffffff", "input_border": "#d3d8df",
        "text": "#1f2328", "muted": "#6b7280", "field": "#374151", "check_text": "#374151",
        "strong": "#111827", "placeholder": "#9ca3af", "disabled_text": "#9ca3af",
        "btn": "#ffffff", "btn_border": "#d3d8df", "btn_hover": "#f0f2f5", "btn_pressed": "#e6e9ee",
        "btn_dis_text": "#a0a6b0", "btn_dis_bg": "#f3f4f6",
        "primary_hover": "#16c45f", "primary_pressed": "#13a851",
        "primary_dis_bg": "#c9eed8", "primary_dis_text": "#6a8f78",
        "ind_border": "#b6bcc6", "ind_dis_bg": "#eceef1", "ind_dis_border": "#d6dae0",
        "alt_row": "#f8f9fb", "sel_bg": "#dcf5e6", "sel_text": "#111827",
        "popup_sel_bg": "#dcf5e6", "popup_sel_text": "#111827",
        "scroll": "#c9ced6", "scroll_hover": "#aab1bb", "tooltip_border": "#d3d8df",
        "notice": "#d97706", "warn": "#c0392b", "warn_bg": "#fdecea", "warn_border": "#f5c2bd",
        "dep_bg": "#dbeafe", "user_bg": "#ede4fb", "dep_mark": "#3b82f6", "user_mark": "#8b5cf6",
        "danger": "#dc3545", "danger_hover": "#c82333",
        "status": {Status.OUTDATED: "#c47600", Status.CHANGE: "#374151", Status.UP_TO_DATE: "#0f9d4f",
                   Status.INCOMPATIBLE: "#d23c3c", Status.DUPLICATE: "#d23c3c", Status.UNKNOWN: "#7d8590"},
    },
}


def normalize(name: str) -> str:
    return name if name in THEMES else DEFAULT_THEME


def other(name: str) -> str:
    return "light" if name == "dark" else "dark"


def apply(app: QApplication, name: str) -> dict:
    """앱 전체에 테마를 적용하고 그 색상표를 돌려줍니다."""
    app.setPalette(_palette(name))
    app.setStyleSheet(_stylesheet(name))
    return THEMES[name]


def _palette(name: str) -> QPalette:
    """메시지 박스 등 스타일시트가 닿지 않는 부분용."""
    c = THEMES[name]
    p = QPalette()
    for role, color in {
        QPalette.Window: c["card"], QPalette.WindowText: c["text"], QPalette.Base: c["input"],
        QPalette.AlternateBase: c["alt_row"], QPalette.Text: c["text"], QPalette.Button: c["btn"],
        QPalette.ButtonText: c["text"], QPalette.Highlight: ACCENT, QPalette.HighlightedText: ON_ACCENT,
        QPalette.ToolTipBase: c["input"], QPalette.ToolTipText: c["text"],
        QPalette.PlaceholderText: c["placeholder"],
    }.items():
        p.setColor(role, QColor(color))
    return p


def _stylesheet(name: str) -> str:
    c = THEMES[name]
    check = (ASSETS_DIR / "check.svg").as_posix()
    arrow = (ASSETS_DIR / "arrow.svg").as_posix()
    return f"""
* {{ font-family: "Segoe UI", "Malgun Gothic"; font-size: 10pt; }}
QWidget#root {{ background: {c['bg']}; }}
QLabel {{ color: {c['text']}; }}
QLabel#title {{ font-size: 18pt; font-weight: 700; }}
QLabel#muted {{ color: {c['muted']}; }}
QLabel#field {{ color: {c['field']}; font-weight: 600; }}
QFrame#card {{ background: {c['card']}; border: 1px solid {c['border']}; border-radius: 10px; }}

QLineEdit, QComboBox {{
    background: {c['input']}; color: {c['text']}; border: 1px solid {c['input_border']};
    border-radius: 6px; padding: 6px 10px; selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus, QComboBox:on {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: {c['disabled_text']}; }}
QComboBox {{ combobox-popup: 0; }}  /* maxVisibleItems 적용 (Fusion은 기본적으로 무시) */
QComboBox QAbstractItemView::item {{ min-height: 26px; padding: 0 8px; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url("{arrow}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {c['input']}; color: {c['text']}; border: 1px solid {c['input_border']}; outline: 0;
    selection-background-color: {c['popup_sel_bg']}; selection-color: {c['popup_sel_text']}; padding: 4px;
}}

QPushButton {{
    background: {c['btn']}; color: {c['text']}; border: 1px solid {c['btn_border']};
    border-radius: 6px; padding: 7px 16px;
}}
QPushButton:hover {{ background: {c['btn_hover']}; }}
QPushButton:pressed {{ background: {c['btn_pressed']}; }}
QPushButton:disabled {{ color: {c['btn_dis_text']}; background: {c['btn_dis_bg']}; border-color: {c['border']}; }}
QPushButton#primary {{ background: {ACCENT}; color: {ON_ACCENT}; border: none; font-weight: 700; }}
QPushButton#primary:hover {{ background: {c['primary_hover']}; }}
QPushButton#primary:pressed {{ background: {c['primary_pressed']}; }}
QPushButton#primary:disabled {{ background: {c['primary_dis_bg']}; color: {c['primary_dis_text']}; }}
QPushButton#small {{ padding: 5px 12px; }}

QCheckBox {{ color: {c['check_text']}; spacing: 8px; }}
QCheckBox::indicator, QTableWidget::indicator, QTreeWidget::indicator, QListWidget::indicator {{
    width: 16px; height: 16px; border-radius: 4px; border: 1px solid {c['ind_border']}; background: {c['input']};
}}
QCheckBox::indicator:hover, QTableWidget::indicator:hover, QTreeWidget::indicator:hover, QListWidget::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked, QTableWidget::indicator:checked, QTreeWidget::indicator:checked, QListWidget::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT}; image: url("{check}");
}}
QCheckBox::indicator:disabled, QTableWidget::indicator:disabled, QTreeWidget::indicator:disabled, QListWidget::indicator:disabled {{
    background: {c['ind_dis_bg']}; border-color: {c['ind_dis_border']};
}}

QTableWidget, QTreeWidget, QListWidget {{
    background: {c['card']}; alternate-background-color: {c['alt_row']}; color: {c['text']};
    border: 1px solid {c['border']}; border-radius: 10px; gridline-color: transparent;
    selection-background-color: {c['sel_bg']}; selection-color: {c['sel_text']};
}}
QTableWidget::item {{ padding: 0 8px; border: none; }}
QTreeWidget::item {{ padding: 5px 2px; }}
QListWidget::item {{ padding: 6px 4px; }}
QTableWidget:disabled {{ color: {c['muted']}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: {c['card']}; color: {c['muted']}; border: none; border-bottom: 1px solid {c['border']};
    padding: 9px 8px; font-weight: 600;
}}
QTableCornerButton::section {{ background: {c['card']}; border: none; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px; }}
QScrollBar::handle:vertical {{ background: {c['scroll']}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {c['scroll_hover']}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; height: 0; width: 0;
}}

QProgressBar {{ background: {c['input']}; border: none; border-radius: 4px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}

QToolTip {{
    background: {c['input']}; color: {c['text']}; border: 1px solid {c['tooltip_border']}; padding: 6px;
}}
QMessageBox {{ background: {c['card']}; }}
QDialog {{ background: {c['bg']}; }}
QLabel#dialogTitle {{ font-size: 13pt; font-weight: 700; }}
QLabel#warn {{ color: {c['warn']}; }}
QFrame#warnBox {{ background: {c['warn_bg']}; border: 1px solid {c['warn_border']}; border-radius: 8px; }}
QPushButton#danger {{ background: {c['danger']}; color: #ffffff; border: none; font-weight: 700; }}
QPushButton#danger:hover {{ background: {c['danger_hover']}; }}
QMenu {{ background: {c['card']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c['popup_sel_bg']}; color: {c['popup_sel_text']}; }}
"""
