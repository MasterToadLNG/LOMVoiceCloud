# -*- coding: utf-8 -*-
"""Theme tokens and ttk styles for the light and dark desktop UI."""


DEFAULT_THEME = 'light'
THEME_LABELS = (
    ('浅色', 'light'),
    ('深色', 'dark'),
)

THEMES = {
    'light': {
        'bg': '#f6f3ec',
        'header': '#fffdf8',
        'card': '#ffffff',
        'input': '#f7f4ed',
        'border': '#e2dccd',
        'text': '#26352f',
        'muted': '#75827a',
        'primary': '#2f6657',
        'primary_hover': '#28584b',
        'primary_pressed': '#21483e',
        'primary_text': '#ffffff',
        'secondary': '#edf2ee',
        'secondary_hover': '#e2ebe5',
        'secondary_text': '#315b4e',
        'gold': '#f2e4c8',
        'gold_hover': '#ead7b2',
        'gold_text': '#775622',
        'tab_bg': '#e9e4d9',
        'tab_selected': '#ffffff',
        'tab_text': '#68766f',
        'disabled_bg': '#e0ddd5',
        'disabled_text': '#9ca49f',
        'log_bg': '#18221f',
        'log_fg': '#d8e2dc',
        'log_current_bg': '#e9c978',
        'log_current_fg': '#17201d',
        'project_bg': '#fffdf8',
        'project_fg': '#26352f',
        'link': '#1d7194',
    },
    'dark': {
        'bg': '#101821',
        'header': '#15212b',
        'card': '#1a2833',
        'input': '#111c25',
        'border': '#2b3d49',
        'text': '#e8f0eb',
        'muted': '#93a79c',
        'primary': '#57a48e',
        'primary_hover': '#65b59e',
        'primary_pressed': '#478d7a',
        'primary_text': '#081713',
        'secondary': '#223541',
        'secondary_hover': '#2b4250',
        'secondary_text': '#d1dfd8',
        'gold': '#d2a65d',
        'gold_hover': '#dfb56c',
        'gold_text': '#251a08',
        'tab_bg': '#17242e',
        'tab_selected': '#223541',
        'tab_text': '#a1b2a9',
        'disabled_bg': '#202c35',
        'disabled_text': '#60736a',
        'log_bg': '#0b1218',
        'log_fg': '#d8e5df',
        'log_current_bg': '#c7a45c',
        'log_current_fg': '#101820',
        'project_bg': '#14212b',
        'project_fg': '#dfeae4',
        'link': '#70c7e5',
    },
}


def normalize_theme(value, default=DEFAULT_THEME):
    raw = str(value or '').strip().lower()
    aliases = {
        'dark': 'dark',
        'night': 'dark',
        '深色': 'dark',
        '暗色': 'dark',
        'light': 'light',
        'day': 'light',
        '浅色': 'light',
        '亮色': 'light',
    }
    return aliases.get(raw, default)


def detect_theme(config=None, environ=None):
    values = environ if environ is not None else {}
    raw = values.get('HUOXIA_UI_THEME') or (config or {}).get('ui_theme')
    return normalize_theme(raw, default=DEFAULT_THEME)


def theme_label(theme):
    normalized = normalize_theme(theme)
    for label, value in THEME_LABELS:
        if value == normalized:
            return label
    return THEME_LABELS[0][0]


def theme_from_label(label):
    for value, theme in THEME_LABELS:
        if str(label or '').strip() == value:
            return theme
    return DEFAULT_THEME


def apply_ttk_theme(root, theme):
    """Apply the selected palette to ttk and return the palette."""
    from tkinter import ttk

    name = normalize_theme(theme)
    palette = dict(THEMES[name])
    root.configure(background=palette['bg'])
    style = ttk.Style(root)
    try:
        style.theme_use('clam')
    except Exception:
        pass
    style.configure(
        '.', background=palette['bg'], foreground=palette['text'],
        font=('Microsoft YaHei UI', 10))
    style.configure('TFrame', background=palette['bg'])
    style.configure('Header.TFrame', background=palette['header'])
    style.configure('Card.TFrame', background=palette['card'])
    style.configure(
        'TLabel', background=palette['bg'], foreground=palette['text'])
    style.configure(
        'Header.TLabel', background=palette['header'],
        foreground=palette['text'])
    style.configure(
        'Card.TLabel', background=palette['card'],
        foreground=palette['text'])
    style.configure(
        'HeaderMuted.TLabel', background=palette['header'],
        foreground=palette['muted'])
    style.configure(
        'CardMuted.TLabel', background=palette['card'],
        foreground=palette['muted'])
    style.configure(
        'PaidBadge.TLabel', background=palette['card'],
        foreground=palette['primary'],
        font=('Microsoft YaHei UI', 9, 'bold'))
    style.configure(
        'PaidPrice.TLabel', background=palette['card'],
        foreground=palette['text'],
        font=('SimSun', 18, 'bold'))
    style.configure(
        'Link.TLabel', background=palette['card'],
        foreground=palette['link'],
        font=('Microsoft YaHei UI', 10, 'bold'))
    style.configure('Notice.TFrame', background=palette['gold'])
    style.configure(
        'Notice.TLabel', background=palette['gold'],
        foreground=palette['gold_text'])
    style.configure(
        'NoticeLink.TLabel', background=palette['gold'],
        foreground=palette['link'],
        font=('Microsoft YaHei UI', 9, 'bold'))
    style.configure(
        'Muted.TLabel', background=palette['bg'],
        foreground=palette['muted'])
    style.configure(
        'Title.TLabel', background=palette['header'],
        foreground=palette['text'],
        font=('SimSun', 20, 'bold'))
    style.configure(
        'Subtitle.TLabel', background=palette['header'],
        foreground=palette['muted'],
        font=('Microsoft YaHei UI', 9))
    style.configure(
        'BrandMark.TLabel', background=palette['primary'],
        foreground=palette['primary_text'],
        font=('SimSun', 18, 'bold'), padding=(9, 5))
    style.configure(
        'TLabelframe', background=palette['card'],
        bordercolor=palette['border'], relief='solid', borderwidth=1)
    style.configure(
        'TLabelframe.Label', background=palette['card'],
        foreground=palette['text'],
        font=('Microsoft YaHei UI', 10, 'bold'))
    style.configure(
        'TButton', background=palette['secondary'],
        foreground=palette['secondary_text'],
        bordercolor=palette['border'], relief='flat',
        padding=(11, 6), font=('Microsoft YaHei UI', 9, 'bold'))
    style.map(
        'TButton',
        background=[
            ('disabled', palette['disabled_bg']),
            ('pressed', palette['secondary_hover']),
            ('active', palette['secondary_hover']),
        ],
        foreground=[('disabled', palette['disabled_text'])])
    style.configure(
        'Primary.TButton', background=palette['primary'],
        foreground=palette['primary_text'], bordercolor=palette['primary'],
        relief='flat', padding=(13, 7),
        font=('Microsoft YaHei UI', 9, 'bold'))
    style.map(
        'Primary.TButton',
        background=[
            ('disabled', palette['disabled_bg']),
            ('pressed', palette['primary_pressed']),
            ('active', palette['primary_hover']),
        ],
        foreground=[('disabled', palette['disabled_text'])])
    style.configure(
        'Gold.TButton', background=palette['gold'],
        foreground=palette['gold_text'], bordercolor=palette['gold'],
        relief='flat', padding=(12, 7),
        font=('Microsoft YaHei UI', 9, 'bold'))
    style.map(
        'Gold.TButton',
        background=[
            ('disabled', palette['disabled_bg']),
            ('pressed', palette['gold_hover']),
            ('active', palette['gold_hover']),
        ],
        foreground=[('disabled', palette['disabled_text'])])
    style.configure(
        'TCheckbutton', background=palette['card'],
        foreground=palette['text'])
    style.map('TCheckbutton', background=[('active', palette['card'])])
    style.configure(
        'TEntry', fieldbackground=palette['input'],
        foreground=palette['text'], bordercolor=palette['border'],
        insertcolor=palette['text'], padding=(8, 6))
    style.configure(
        'TCombobox', fieldbackground=palette['input'],
        background=palette['input'], foreground=palette['text'],
        arrowcolor=palette['muted'], bordercolor=palette['border'],
        padding=(8, 5))
    style.map(
        'TCombobox',
        fieldbackground=[('readonly', palette['input'])],
        foreground=[('readonly', palette['text'])],
        selectbackground=[('readonly', palette['input'])],
        selectforeground=[('readonly', palette['text'])])
    style.configure(
        'TNotebook', background=palette['bg'], borderwidth=0,
        tabmargins=(0, 2, 0, 0))
    style.configure(
        'TNotebook.Tab', background=palette['tab_bg'],
        foreground=palette['tab_text'], padding=(20, 9),
        font=('Microsoft YaHei UI', 9, 'bold'), borderwidth=0)
    style.map(
        'TNotebook.Tab',
        background=[('selected', palette['tab_selected'])],
        foreground=[('selected', palette['primary'])],
        padding=[('selected', (20, 10))])
    style.configure(
        'TScale', background=palette['card'],
        troughcolor=palette['border'])
    style.configure(
        'Horizontal.TProgressbar', background=palette['primary'],
        troughcolor=palette['border'])
    return palette
