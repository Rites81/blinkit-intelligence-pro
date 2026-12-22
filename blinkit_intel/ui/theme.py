"""Visual identity: bright green / dark green / yellow accent on white & light grey."""

GREEN = "#0C831F"
GREEN_BRIGHT = "#1AA33A"
DARK_GREEN = "#08551A"
YELLOW = "#F8CB46"
BG = "#F5F7F6"
CARD = "#FFFFFF"
TEXT = "#1C2B22"
MUTED = "#6B7A71"
BORDER = "#E3E8E5"
RED = "#D8402F"
ORANGE = "#E8892B"
GREY = "#8A8F8C"

STATUS_COLORS = {
    "In Stock": GREEN, "Out of Stock": RED, "Product Unavailable": ORANGE, "Unserviceable": GREY,
    "Serviceable": GREEN, "Invalid PIN Code": RED, "Location Verification Failed": ORANGE,
    "Temporary Platform Error": "#B58B00",
}

DARK = {"BG": "#141A17", "CARD": "#1E2622", "TEXT": "#E7EFEA", "MUTED": "#9AA9A0", "BORDER": "#2E3833"}


def stylesheet(theme: str = "light") -> str:
    bg, card, text, muted, border = (BG, CARD, TEXT, MUTED, BORDER) if theme != "dark" else \
        (DARK["BG"], DARK["CARD"], DARK["TEXT"], DARK["MUTED"], DARK["BORDER"])
    return f"""
* {{ font-family: 'Segoe UI', 'Inter', sans-serif; font-size: 10pt; color: {text}; }}
QMainWindow, QWidget#Content {{ background: {bg}; }}
QWidget#Sidebar {{ background: {DARK_GREEN}; }}
QWidget#Sidebar QPushButton {{
    color: #DDEFE2; background: transparent; border: none; text-align: left;
    padding: 10px 18px; border-radius: 10px; font-size: 10.5pt; margin: 1px 10px; }}
QWidget#Sidebar QPushButton:hover {{ background: rgba(255,255,255,0.08); color: white; }}
QWidget#Sidebar QPushButton:checked {{ background: {GREEN_BRIGHT}; color: white; font-weight: 600; }}
QLabel#Logo {{ color: white; font-size: 15pt; font-weight: 800; padding: 18px 18px 4px 18px; }}
QLabel#LogoSub {{ color: {YELLOW}; font-size: 8.5pt; font-weight: 600; padding: 0 18px 14px 18px; }}
QWidget#TopBar {{ background: {card}; border-bottom: 1px solid {border}; }}
QLabel#PageTitle {{ font-size: 16pt; font-weight: 700; }}
QLabel#Muted, QLabel[muted="true"] {{ color: {muted}; }}
QFrame#Card {{ background: {card}; border: 1px solid {border}; border-radius: 14px; }}
QLabel#KpiValue {{ font-size: 20pt; font-weight: 800; color: {GREEN}; }}
QLabel#KpiLabel {{ color: {muted}; font-size: 9pt; }}
QLabel#SectionTitle {{ font-size: 11.5pt; font-weight: 700; }}
QLabel#Banner {{ background: #FFF6D6; border: 1px solid {YELLOW}; border-radius: 10px; padding: 10px; color: #5B4500; }}
QLabel#Pill {{ border-radius: 10px; padding: 3px 10px; color: white; font-weight: 600; }}
QPushButton {{ background: {card}; border: 1px solid {border}; border-radius: 9px; padding: 7px 14px; }}
QPushButton:hover {{ border-color: {GREEN}; }}
QPushButton:disabled {{ color: {muted}; background: {bg}; }}
QPushButton#Primary {{ background: {GREEN}; color: white; border: none; font-weight: 600; }}
QPushButton#Primary:hover {{ background: {GREEN_BRIGHT}; }}
QPushButton#Primary:disabled {{ background: #9CC7A6; }}
QPushButton#Danger {{ background: {RED}; color: white; border: none; font-weight: 600; }}
QPushButton#Accent {{ background: {YELLOW}; color: #3A2E00; border: none; font-weight: 600; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit {{
    background: {card}; border: 1px solid {border}; border-radius: 8px; padding: 6px; selection-background-color: {GREEN}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border: 1px solid {GREEN}; }}
QTableView, QTableWidget, QListWidget, QTreeWidget {{ background: {card}; border: 1px solid {border}; border-radius: 10px;
    gridline-color: {border}; alternate-background-color: {'#F7FBF8' if theme != 'dark' else '#222B26'};
    selection-background-color: #D6F0DC; selection-color: {TEXT}; }}
QHeaderView::section {{ background: {GREEN}; color: white; font-weight: 600; border: none; padding: 6px; }}
QProgressBar {{ border: none; background: {border}; border-radius: 7px; height: 14px; text-align: center; color: {text}; }}
QProgressBar::chunk {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {GREEN}, stop:1 {GREEN_BRIGHT}); border-radius: 7px; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; padding: 8px 16px; border-bottom: 2px solid transparent; color: {muted}; }}
QTabBar::tab:selected {{ color: {GREEN}; border-bottom: 2px solid {GREEN}; font-weight: 600; }}
QGroupBox {{ border: 1px solid {border}; border-radius: 12px; margin-top: 14px; padding: 12px; background: {card}; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {GREEN}; }}
QScrollArea {{ border: none; background: transparent; }}
QToolTip {{ background: {DARK_GREEN}; color: white; border: none; padding: 6px; }}
"""
