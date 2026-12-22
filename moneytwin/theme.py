# Дизайн «Графит» (13 декабря 2026, по референсам с Pinterest): почти чёрная тёмная тема и светлая на белом,
# крупные карточки со скруглением 16 px, переключатели-пилюли, меню с группами. Акцентный цвет пользователь выбирает
# в «Профиле» (ACCENTS); доходы и расходы при любом акценте остаются зелёными и красными.

BASES = {
    'dark': dict(app='#09090B', panel='#111113', sidebar='#0C0C0E', raised='#18181B', text='#F4F4F5', muted='#A1A1AA',
                 border='#232327', control='#63636D', good='#4ADE80', danger='#F87171', warning='#FBBF24',
                 chart_other='#52525B', deficit_fill='#3B1518', heat_low='#18181B', field='#121215', track='#232327'),
    'light': dict(app='#F4F4F5', panel='#FFFFFF', sidebar='#FAFAFA', raised='#F4F4F5', text='#09090B', muted='#52525B',
                  border='#E4E4E7', control='#8A8A94', good='#15803D', danger='#B91C1C', warning='#B45309',
                  chart_other='#A1A1AA', deficit_fill='#FEE2E2', heat_low='#F4F4F5', field='#FFFFFF', track='#E4E4E7'),
}

# Акцент: название, затем для тёмной и светлой темы — цвет акцента (текст, иконки, линии) и цвет кнопки (фон под белым
# или тёмным текстом on_action). Контраст подобран под WCAG AA: текст на кнопке не ниже 4,5 : 1.
ACCENTS = {
    'graphite': ('Графит', dict(accent='#F4F4F5', action='#F4F4F5', hover='#D4D4D8', on_action='#09090B'),
                 dict(accent='#18181B', action='#18181B', hover='#3F3F46', on_action='#FFFFFF')),
    'violet': ('Фиолетовый', dict(accent='#A78BFA', action='#7C3AED', hover='#8B5CF6', on_action='#FFFFFF'),
               dict(accent='#6D28D9', action='#6D28D9', hover='#5B21B6', on_action='#FFFFFF')),
    'blue': ('Синий', dict(accent='#60A5FA', action='#2563EB', hover='#3B82F6', on_action='#FFFFFF'),
             dict(accent='#1D4ED8', action='#1D4ED8', hover='#1E40AF', on_action='#FFFFFF')),
    'teal': ('Бирюзовый', dict(accent='#2DD4BF', action='#0F766E', hover='#0D9488', on_action='#FFFFFF'),
             dict(accent='#0F766E', action='#0F766E', hover='#115E59', on_action='#FFFFFF')),
    'orange': ('Оранжевый', dict(accent='#FB923C', action='#C2410C', hover='#EA580C', on_action='#FFFFFF'),
               dict(accent='#B23C0A', action='#B23C0A', hover='#9A3412', on_action='#FFFFFF')),
    'red': ('Красный', dict(accent='#FB7185', action='#BE123C', hover='#E11D48', on_action='#FFFFFF'),
            dict(accent='#BE123C', action='#BE123C', hover='#9F1239', on_action='#FFFFFF')),
    'pink': ('Розовый', dict(accent='#F472B6', action='#BE185D', hover='#DB2777', on_action='#FFFFFF'),
             dict(accent='#BE185D', action='#BE185D', hover='#9D174D', on_action='#FFFFFF')),
}
DEFAULT_ACCENT = 'graphite'


def mix(color, base, share):
    """Цвет color, наложенный на base с долей share (0…1)."""
    a = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
    return '#' + ''.join(f'{round(y + (x - y) * share):02X}' for x, y in zip(a, b))


def palette(theme='dark', accent=DEFAULT_ACCENT):
    dark = theme == 'dark'
    base = BASES['dark' if dark else 'light']
    name = accent if accent in ACCENTS else DEFAULT_ACCENT
    tone = ACCENTS[name][1 if dark else 2]
    graphite = name == 'graphite'
    p = dict(base, **tone)
    p['accent_name'] = name
    # Фон активного пункта меню и выделения: у графита — нейтральный, у цветных акцентов — лёгкий оттенок акцента.
    p['active'] = ('#1C1C20' if dark else '#E9E9EC') if graphite else mix(tone['accent'], base['panel'], .16 if dark else .10)
    # Рамка фокуса у кнопок: у графита белая/чёрная рамка слишком резкая, поэтому серая.
    p['focus'] = base['muted'] if graphite else tone['accent']
    p['heat_high'] = ('#3F3F46' if dark else '#C4C4CC') if graphite else mix(tone['accent'], base['panel'], .30 if dark else .28)
    p['ring'] = [tone['accent'], '#A1A1AA' if dark else '#52525B', '#71717A', '#D4D4D8' if dark else '#27272A',
                 '#52525B' if dark else '#A1A1AA', '#3F3F46' if dark else '#D4D4D8']
    return p


DARK = palette('dark')
LIGHT = palette('light')

# Шрифт: 26 px (700) — заголовок экрана, 24 px (700) — суммы в карточках, 14 px — основной текст, 12 px — подписи.
# Скругления: 16 px — карточки, 10 px — поля и пункты меню, 18 px — кнопки-пилюли.
FONT_FAMILY = 'Segoe UI Variable Text'


def stylesheet(p):
    return f'''
    QWidget {{ color:{p['text']}; font-size:14px; }}
    QMainWindow, QWidget#window, QWidget#canvas, QDialog {{ background:{p['app']}; }}
    QFrame[panel="true"], QFrame#authCard {{ background:{p['panel']}; border:1px solid {p['border']}; border-radius:16px; }}
    QFrame#tourBubble {{ border-color:{p['control']}; }}
    QFrame#sidebar {{ background:{p['sidebar']}; border:0; border-right:1px solid {p['border']}; border-radius:0; }}
    QFrame#header {{ background:{p['app']}; border:0; border-bottom:1px solid {p['border']}; border-radius:0; }}
    QFrame[notice="true"] {{ background:{p['active']}; border:1px solid {p['border']}; border-radius:12px; }}
    QLabel[role="title"] {{ font-size:26px; font-weight:700; }}
    QLabel[role="money"] {{ font-size:24px; font-weight:700; }}
    QLabel[role="brand"] {{ font-size:19px; font-weight:700; color:{p['text']}; }}
    QLabel[role="heading"] {{ font-weight:600; font-size:15px; }}
    QLabel[role="muted"], QLabel[role="caption"] {{ color:{p['muted']}; }}
    QLabel[role="caption"] {{ font-size:12px; }}
    QLabel[role="group"] {{ font-size:12px; color:{p['muted']}; padding:10px 10px 4px 10px; }}
    QLabel[role="error"] {{ color:{p['danger']}; font-weight:600; }}
    QLabel[role="pill"] {{ background:{p['raised']}; color:{p['muted']}; border:1px solid {p['border']}; border-radius:11px;
        padding:3px 10px; font-size:12px; }}
    QLabel[role="pill"][tone="good"] {{ color:{p['good']}; }}
    QLabel[role="pill"][tone="danger"] {{ color:{p['danger']}; }}
    QLabel[role="strong"] {{ font-weight:600; }}
    QLabel[role="name"] {{ font-size:20px; font-weight:700; }}
    QLabel[role="avatar"] {{ background:{p['action']}; color:{p['on_action']}; border-radius:32px; font-size:22px; font-weight:700; }}
    QLabel[role="avatarSmall"] {{ background:{p['active']}; color:{p['accent']}; border-radius:18px; font-size:13px; font-weight:700; }}
    QLabel[role="tile"] {{ background:{p['active']}; border-radius:9px; }}
    QPushButton {{ background:{p['field']}; border:1px solid {p['control']}; border-radius:18px;
                  padding:8px 16px; min-height:20px; font-weight:500; color:{p['text']}; }}
    QPushButton:hover {{ background:{p['raised']}; border-color:{p['text']}; }}
    QPushButton:focus, QTabBar::tab:focus {{ border:1px solid {p['focus']}; }}
    QCheckBox:focus {{ color:{p['accent']}; }}
    QPushButton:disabled {{ color:{p['muted']}; background:{p['raised']}; border-color:{p['border']}; }}
    QPushButton[variant="primary"] {{ color:{p['on_action']}; background:{p['action']}; border-color:{p['action']}; font-weight:600; }}
    QPushButton[variant="primary"]:hover {{ background:{p['hover']}; border-color:{p['hover']}; }}
    QPushButton[variant="primary"]:focus {{ border-color:{p['text']}; }}
    QPushButton[variant="primary"]:disabled {{ color:{p['muted']}; background:{p['raised']}; border-color:{p['border']}; }}
    QPushButton[variant="danger"] {{ color:{p['danger']}; }}
    QPushButton[variant="danger"]:disabled {{ color:{p['muted']}; }}
    QPushButton[variant="accent"] {{ color:{p['accent']}; background:{p['active']}; border-color:{p['accent']}; font-weight:600; }}
    QPushButton[variant="link"] {{ background:transparent; border-color:transparent; color:{p['accent']}; padding:8px 8px; font-weight:600; }}
    QPushButton[variant="link"]:hover {{ background:{p['active']}; border-color:transparent; }}
    QPushButton[variant="link"]:focus {{ border-color:{p['accent']}; }}
    QPushButton[variant="chip"] {{ background:{p['field']}; border:1px solid {p['border']}; border-radius:14px;
                                  padding:5px 12px; min-height:18px; font-size:12px; color:{p['muted']}; }}
    QPushButton[variant="chip"]:hover {{ background:{p['active']}; color:{p['text']}; }}
    QPushButton[variant="icon"] {{ background:{p['field']}; border-color:{p['border']}; padding:8px; min-width:20px; border-radius:18px; }}
    QPushButton[variant="icon"]:hover {{ background:{p['active']}; border-color:{p['control']}; }}
    QPushButton[variant="nav"] {{ background:transparent; border-color:transparent; text-align:left; padding:9px 12px;
        color:{p['muted']}; border-radius:10px; }}
    QPushButton[variant="nav"]:hover {{ background:{p['raised']}; border-color:transparent; color:{p['text']}; }}
    QPushButton[variant="nav"]:focus {{ border-color:{p['control']}; }}
    QPushButton[variant="nav"][current="true"] {{ background:{p['active']}; color:{p['accent']}; font-weight:600; }}
    QPushButton[variant="tab"] {{ background:transparent; border-color:transparent; color:{p['muted']}; border-radius:16px; padding:7px 15px; }}
    QPushButton[variant="tab"]:hover {{ background:{p['raised']}; border-color:transparent; color:{p['text']}; }}
    QPushButton[variant="tab"][current="true"] {{ background:{p['action']}; color:{p['on_action']}; font-weight:600; }}
    QFrame#slidePill {{ background:{p['active']}; border:0; border-radius:10px; }}
    QFrame#slidePill[variant="tab"] {{ background:{p['action']}; border-radius:16px; }}
    QPushButton[variant="nav"][current="true"][sliding="true"], QPushButton[variant="nav"][current="true"][sliding="near"] {{ background:transparent; }}
    QPushButton[variant="tab"][current="true"][sliding="true"] {{ background:transparent; color:{p['text']}; }}
    QPushButton[variant="tab"][current="true"][sliding="near"] {{ background:transparent; }}
    QPushButton[variant="swatch"] {{ border-radius:16px; padding:0; min-width:28px; max-width:28px; min-height:28px; max-height:28px;
        border:2px solid {p['panel']}; }}
    QPushButton[variant="swatch"][current="true"] {{ border:2px solid {p['text']}; }}
    QLineEdit, QComboBox, QDateEdit, QSpinBox, QTextEdit {{
        background:{p['field']}; border:1px solid {p['control']}; border-radius:10px; color:{p['text']};
        padding:7px 10px; min-height:20px; selection-background-color:{p['action']}; selection-color:{p['on_action']};
    }}
    QLineEdit:hover, QComboBox:hover, QDateEdit:hover {{ border-color:{p['text']}; }}
    QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QTextEdit:focus {{ border:2px solid {p['accent']}; padding:6px 9px; }}
    QComboBox::drop-down, QDateEdit::drop-down {{ width:26px; border:0; }}
    QTableWidget#quickTable QLineEdit {{ border:2px solid {p['accent']}; border-radius:0; padding:0 7px; min-height:0;
        background:{p['panel']}; color:{p['text']}; }}
    QListView#cellPopup {{ background:{p['panel']}; color:{p['text']}; border:1px solid {p['control']}; outline:0; }}
    QListView#cellPopup::item {{ padding:5px 10px; }}
    QListView#cellPopup::item:hover {{ background:{p['active']}; }}
    QListView#cellPopup::item:selected {{ background:{p['active']}; color:{p['accent']}; }}
    QPushButton#monthPicker {{ font-weight:600; padding:8px 16px; background:{p['field']}; border:1px solid {p['border']}; }}
    QPushButton#monthPicker:hover {{ border-color:{p['control']}; background:{p['raised']}; }}
    QPushButton#monthPicker:focus {{ border-color:{p['control']}; }}
    QFrame#balanceCard:hover {{ border-color:{p['control']}; }}
    QPushButton#monthPicker::menu-indicator, QPushButton#profileMenu::menu-indicator {{ image:none; width:0; }}
    QComboBox QAbstractItemView, QMenu {{ background:{p['panel']}; color:{p['text']}; selection-background-color:{p['active']};
        selection-color:{p['accent']}; border:1px solid {p['control']}; outline:0; }}
    QMenu {{ border:1px solid {p['border']}; border-radius:10px; padding:4px; }}
    QMenu::item {{ padding:7px 15px; border-radius:6px; }} QMenu::item:selected {{ background:{p['active']}; }}
    QCalendarWidget QWidget {{ background:{p['panel']}; color:{p['text']}; }}
    QCalendarWidget QWidget#qt_calendar_navigationbar {{ background:{p['panel']}; border-bottom:1px solid {p['border']}; padding:4px; }}
    QCalendarWidget QToolButton {{ background:transparent; color:{p['text']}; border:0; border-radius:8px;
                                   padding:6px 10px; font-weight:600; }}
    QCalendarWidget QToolButton:hover {{ background:{p['active']}; color:{p['accent']}; }}
    QCalendarWidget QToolButton::menu-indicator {{ image:none; width:0; }}
    QCalendarWidget QSpinBox {{ border:1px solid {p['control']}; padding:2px 6px; }}
    QCalendarWidget QAbstractItemView {{ background:{p['panel']}; color:{p['text']}; outline:0;
        selection-background-color:{p['action']}; selection-color:{p['on_action']}; font-size:14px; }}
    QCalendarWidget QAbstractItemView:disabled {{ color:{p['muted']}; }}
    QScrollArea {{ border:0; background:transparent; }}
    QTableWidget {{ background:{p['panel']}; alternate-background-color:{p['panel']}; border:0; gridline-color:{p['border']}; }}
    QHeaderView {{ background:{p['panel']}; }}
    QTableCornerButton::section {{ background:{p['raised']}; border:0; }}
    QHeaderView::section {{ background:{p['raised']}; color:{p['muted']}; border:0; padding:8px 10px; font-size:12px; font-weight:500; }}
    QTableWidget::item {{ padding:4px 10px; border-bottom:1px solid {p['border']}; }}
    QListWidget {{ background:{p['panel']}; color:{p['text']}; border:1px solid {p['border']}; border-radius:12px; padding:4px; }}
    QListWidget::item {{ padding:6px 8px; border-radius:6px; }}
    QTableWidget::item:selected {{ background:{p['active']}; color:{p['text']}; }}
    QTabBar::tab {{ background:transparent; color:{p['muted']}; border:1px solid {p['border']}; border-radius:15px; padding:6px 14px;
        margin-right:4px; font-weight:600; }}
    QTabBar::tab:selected {{ color:{p['on_action']}; background:{p['action']}; border-color:{p['action']}; }}
    QTabWidget::pane {{ border:0; }}
    QProgressBar {{ border:0; border-radius:4px; background:{p['track']}; min-height:8px; max-height:8px; }}
    QProgressBar::chunk {{ background:{p['accent']}; border-radius:4px; }}
    QScrollBar:vertical {{ width:10px; background:transparent; }}
    QScrollBar::handle:vertical {{ background:{p['control']}; border-radius:4px; min-height:24px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
    QScrollBar:horizontal {{ height:10px; background:transparent; }}
    QScrollBar::handle:horizontal {{ background:{p['control']}; border-radius:4px; min-width:24px; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width:0; }}
    QToolTip {{ background:{p['raised']}; color:{p['text']}; border:1px solid {p['control']}; padding:6px; }}
    QStatusBar {{ font-size:12px; }}
    QLabel#toast {{ background:{p['text']}; color:{p['app']}; border-radius:18px; padding:10px 20px; font-weight:500; }}
    QLabel#emptyIcon {{ background:{p['raised']}; border:1px solid {p['border']}; border-radius:24px; }}
    QLabel[role="trend"] {{ font-size:12px; color:{p['muted']}; }}
    QLabel[role="trend"][tone="good"] {{ color:{p['good']}; }}
    QLabel[role="trend"][tone="danger"] {{ color:{p['danger']}; }}
    QPushButton[variant="nav"][compact="true"] {{ text-align:center; padding:9px 0; }}
    QLabel#shortcutHint {{ font-size:11px; color:{p['muted']}; }}
    QCheckBox {{ spacing:8px; }}
    QCheckBox::indicator {{ width:16px; height:16px; border:1px solid {p['control']}; border-radius:5px; background:{p['field']}; }}
    QCheckBox::indicator:checked {{ background:{p['action']}; border-color:{p['action']}; }}
    QCheckBox::indicator:disabled {{ background:{p['raised']}; }}
    '''
