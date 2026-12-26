"""The theme model (spec §7.1): the only place colours, fonts and metrics live.

Typed, frozen fields instead of a dict: a typo fails at import, and a theme can't
be half-changed. ``LIGHT_THEME`` and ``DARK_THEME`` each set every token; neither
derives from the other. Each git status has its own field even where a theme gives
two the same colour, so another theme can tell them apart. A colour is always a
token; a size becomes a ``ThemeMetrics`` field only when it's used in more than one
place or another theme would plausibly change it. A font kind's size of None means
``default_point_size``.

The colour-blind variants replace only the tokens that tell kinds apart
(statuses, graph lanes, diff added and removed, line buttons, Push's count,
warning, the version badge) with one blue-and-orange palette (Okabe–Ito). The minimum contrasts and
ΔE distances each token must keep, under simulated colour vision too, are
``tests/test_app_theme.py``'s. The upstream counts are a blue and a violet, not
the diff's green and red, which read as added and deleted.
"""

from __future__ import annotations

import dataclasses
import sys
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from PySide6.QtGui import QColor, QFont, QPalette

from rzgit.ui.theme.theme_stylesheet import build_stylesheet


@dataclass(frozen=True)
class ThemeColors:
    # chrome
    menubar_bg: str
    menubar_text: str
    menubar_hover: str
    toolbar_bg: str
    tab_bg: str
    header_bg: str  # a panel's section header, above it in a split
    sidebar_bg: str
    content_bg: str
    border: str
    border_light: str
    tree_guide: str  # the indent guides of a folder tree (file panels)
    column_header_bg: str  # a list's column labels (ColumnHeader, spec §5.2)
    column_header_text: str
    column_header_text_hover: str
    column_header_separator: str  # the inset line between two labels
    column_header_border: str  # the line under the row of labels
    group_header_bg: str  # a group heading in a list (GroupedTree, spec §5.1, RZG-53)
    group_header_text: str
    row_alt_bg: str  # every second row of a striped list (History's commits)
    # a control floating over a list (History's Back to top, spec §5.4)
    floating_button_bg: str
    floating_button_hover: str
    floating_button_text: str
    floating_button_border: str
    floating_button_shadow: str  # drawn translucent
    # text
    text: str
    text_muted: str
    placeholder: str
    warning: str  # text past a soft limit, e.g. a long commit subject
    # interaction
    hover: str
    content_hover: str
    selection: str
    content_selection: str
    text_selection: str
    accent: str
    accent_text: str
    button_bg: str
    button_hover: str
    button_pressed: str
    scroll_handle: str
    scroll_handle_hover: str
    tooltip_bg: str
    # diff (for the diff view)
    diff_added_bg: str
    diff_added_word: str
    diff_removed_bg: str
    diff_removed_word: str
    diff_added_selected_bg: str  # a selected line: a stronger shade of its own colour
    diff_removed_selected_bg: str
    diff_find_match: str  # every Find match (RZG-74), under the text
    diff_find_current: str  # the outline of the current Find match
    # A double-clicked word's other occurrences (RZG-184), under the text and Find's
    # matches: subtler than those, and the same for every vision.
    diff_occurrence: str
    diff_filler_bg: str
    diff_gutter_text: str
    diff_hunk_bg: str  # the "@@ -1,4 +1,5 @@" row
    diff_hunk_text: str
    diff_line_button: str  # the Stage / Unstage button on a changed line
    diff_line_button_hover: str  # ... with the pointer on it
    diff_line_button_border: str
    diff_line_button_text: str
    diff_overview_bg: str  # the overview bar beside the scroll bar (RZG-105)
    diff_overview_added: str  # its marks: each at least 4.5:1 on its background
    diff_overview_removed: str
    diff_overview_view: str  # the outline of the rows on screen
    diff_overview_occurrence: str  # a word's occurrences, across the bar (RZG-184)
    # Code coloured by its language (RZG-108): 4.5:1 on every line background, 3:1 on
    # the changed words' highlights.
    syntax_keyword: str
    syntax_string: str
    syntax_comment: str
    syntax_number: str
    syntax_name: str  # a function's or class's name where it's defined
    syntax_operator: str
    # the counts on Pull and Push (spec §5.4, RZG-94): ≥ 4.5:1 on the bar, hover and pressed
    upstream_behind: str  # Pull's ↓n: commits to bring in
    upstream_ahead: str  # Push's ↑n: commits to send
    # the status bar's version badge (RZG-182): a white glyph on a circle, ≥ 3:1
    update_current: str  # the check: the newest version is running
    update_available: str  # the arrow: a newer one is out
    update_unknown: str  # the "?": no answer, yet or from the last check (RZG-185)
    update_glyph: str


@dataclass(frozen=True)
class StatusColors:
    """One colour per git status (porcelain X/Y letter)."""

    modified: str
    added: str
    deleted: str
    renamed: str
    copied: str
    type_changed: str
    conflict: str
    untracked: str

    def for_code(self, code: str) -> str | None:
        """Colour for a porcelain status letter, or None for an unknown one."""
        attr = _STATUS_CODES.get(code)
        return getattr(self, attr) if attr else None


_STATUS_CODES = MappingProxyType({
    "M": "modified",
    "A": "added",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "T": "type_changed",
    "U": "conflict",
    "?": "untracked",
})


@dataclass(frozen=True)
class GraphColors:
    """History's branch graph (RZG-58): the lane colours, taken in turn by new lanes;
    and its ref labels (RZG-77)."""

    lanes: tuple[str, ...]
    tag_fill: str  # a tag's label: neutral, so it doesn't read as a lane
    tag_border: str
    stash_fill: str  # a stash's label (its border is dashed)
    stash_border: str
    label_fill_alpha: int  # a branch label's tint of its lane colour, 0-255


class FontKind(StrEnum):
    """A kind of text with its own size; the value names its ThemeFonts field."""

    UI = "ui"  # buttons, labels, fields, text boxes: the application font
    MENU = "menu"
    STATUS_BAR = "status_bar"
    LIST = "list"  # item views: History, the file lists, Branches
    COLUMN_HEADER = "column_header"
    TAB = "tab"
    TOOLTIP = "tooltip"
    SECTION_HEADER = "section_header"
    SEGMENT_HEADER = "segment_header"  # a segment's strip inside a panel
    MONO = "mono"  # the diff, SHAs


@dataclass(frozen=True)
class ThemeFonts:
    """Point sizes per kind of text: None is ``default_point_size``; a theme sets one
    only to override that kind."""

    default_point_size: float = 10
    # Windows has no "monospace" alias; Consolas is part of it.
    mono_family: str = "Consolas" if sys.platform == "win32" else "monospace"
    ui_point_size: float | None = None
    menu_point_size: float | None = None
    status_bar_point_size: float | None = None
    list_point_size: float | None = None
    column_header_point_size: float | None = None
    tab_point_size: float | None = None
    tooltip_point_size: float | None = None
    section_header_point_size: float | None = None
    segment_header_point_size: float | None = None
    mono_point_size: float | None = None

    def point_size(self, kind: FontKind) -> float:
        size = getattr(self, f"{kind.value}_point_size")
        return self.default_point_size if size is None else size


@dataclass(frozen=True)
class ThemeMetrics:
    """Sizes used in more than one place, or that another theme would change."""

    splitter_width: int = 1
    scrollbar_width: int = 10
    diff_overview_width: int = 10  # the Diff view's overview bar (RZG-105)
    row_padding: int = 2
    row_min_height: int = 18
    graph_lane_width: int = 14  # History's branch graph (RZG-58)
    graph_line_width: float = 1.6
    graph_dot_radius: float = 3.5
    ref_label_max_width: int = 160  # History's ref labels (RZG-77)
    ref_label_padding: int = 5  # left and right of a label's text
    ref_label_gap: int = 3  # between labels, and before the first
    ref_label_radius: float = 3
    icon_size: int = 16  # a flat tool button's icon (set_flat)
    tree_indent: int = 10  # px per level: rows under a heading, a folder's files
    bar_margins: tuple[int, int, int, int] = (8, 2, 4, 2)  # a panel's thin bar: Diff's path, Find


@dataclass(frozen=True)
class AppTheme:
    name: str
    colors: ThemeColors
    status: StatusColors
    graph: GraphColors
    fonts: ThemeFonts = field(default_factory=ThemeFonts)
    metrics: ThemeMetrics = field(default_factory=ThemeMetrics)
    dark: bool = False  # the colour scheme Qt is told, so its own drawing matches (§7.3)

    def status_color(self, code: str) -> str:
        """Colour for a porcelain status letter, falling back to plain text."""
        return self.status.for_code(code) or self.colors.text

    def stylesheet(self) -> str:
        return build_stylesheet(self)

    def palette(self) -> QPalette:
        c = self.colors
        p = QPalette()
        role = QPalette.ColorRole

        for r, value in (
            (role.Window, c.toolbar_bg),
            (role.WindowText, c.text),
            (role.Base, c.content_bg),
            (role.AlternateBase, c.sidebar_bg),
            (role.Text, c.text),
            (role.PlaceholderText, c.placeholder),
            (role.Button, c.button_bg),
            (role.ButtonText, c.text),
            (role.Highlight, c.text_selection),
            (role.HighlightedText, c.text),
            (role.ToolTipBase, c.tooltip_bg),
            (role.ToolTipText, c.text),
            (role.Link, c.accent),
        ):
            p.setColor(r, QColor(value))

        for r in (role.Text, role.WindowText, role.ButtonText):
            p.setColor(QPalette.ColorGroup.Disabled, r, QColor(c.text_muted))

        if self.dark:
            # Qt's defaults for the bevel roles are a light theme's: Fusion would
            # draw light frames and arrows. Shade them from the button colour.
            button = QColor(c.button_bg)

            for r, value in (
                (role.Light, button.lighter(150)),
                (role.Midlight, button.lighter(125)),
                (role.Mid, button.darker(120)),
                (role.Dark, button.darker(150)),
                (role.Shadow, QColor(c.sidebar_bg).darker(200)),
            ):
                p.setColor(r, value)

        return p

    def mono_font(self) -> QFont:
        font = QFont(self.fonts.mono_family)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSizeF(self.fonts.point_size(FontKind.MONO))
        return font


LIGHT_THEME = AppTheme(
    name="Light",
    colors=ThemeColors(
        menubar_bg="#33363a",
        menubar_text="#e6e6e6",
        menubar_hover="#4a4e54",
        toolbar_bg="#d9d9d9",
        tab_bg="#dedede",
        header_bg="#dedede",  # same as tab_bg: a header and a tab bar look alike
        sidebar_bg="#e9e9e9",
        content_bg="#ffffff",
        border="#c6c6c6",
        border_light="#e4e4e4",
        tree_guide="#cdcdcd",
        column_header_bg="#f3f3f3",  # between the lists' white and grey, lighter than header_bg
        column_header_text="#2b2b2b",
        column_header_text_hover="#000000",
        column_header_separator="#c6c6c6",
        column_header_border="#c6c6c6",
        group_header_bg="#dde1e8",  # ΔE ≥ 3 from both list backgrounds: a row of its own
        group_header_text="#2b2b2b",
        row_alt_bg="#eeeef2",  # ΔE 4 from content_bg (RZG-66); content_hover stays bluer
        floating_button_bg="#dadde3",  # a step darker than the rows, stripes and hover included
        floating_button_hover="#cbcfd7",
        floating_button_text="#2b2b2b",
        floating_button_border="#a1a8b3",
        floating_button_shadow="#000000",
        text="#2b2b2b",
        text_muted="#8a8a8a",
        placeholder="#a8a8a8",
        warning="#c0640a",
        hover="#dcdcdc",
        content_hover="#e8f0fa",  # ΔE ≥ 3.9 from both row backgrounds
        selection="#cbcbcb",
        content_selection="#bcd3ec",
        text_selection="#b5d0f0",
        accent="#4a7fc1",
        accent_text="#ffffff",
        button_bg="#d2d2d2",
        button_hover="#c6c6c6",
        button_pressed="#b9b9b9",
        scroll_handle="#c4c4c4",
        scroll_handle_hover="#a9a9a9",
        tooltip_bg="#fbfbfb",
        diff_added_bg="#c8efc0",
        diff_added_word="#9fe08f",
        diff_removed_bg="#f2c4c4",
        diff_removed_word="#e79a9a",
        diff_added_selected_bg="#b0e6a5",
        diff_removed_selected_bg="#ecaeae",
        diff_find_match="#b98cf5",
        diff_find_current="#3b1478",
        diff_occurrence="#c4c4d0",
        diff_filler_bg="#f0f0f0",
        diff_gutter_text="#9a9a9a",
        diff_hunk_bg="#e8eef6",
        diff_hunk_text="#5a6f8a",
        diff_line_button="#21803d",
        diff_line_button_hover="#1a6a32",
        diff_line_button_border="#145226",  # dark green: white would vanish on the light gutter
        diff_line_button_text="#ffffff",
        diff_overview_bg="#f0f0f0",
        diff_overview_added="#187a34",
        diff_overview_removed="#c0362c",
        diff_overview_view="#767676",
        diff_overview_occurrence="#4d4d58",
        syntax_keyword="#752192",
        syntax_string="#125725",
        syntax_comment="#4b4b4b",
        syntax_number="#793900",
        syntax_name="#154b8d",
        syntax_operator="#00555c",
        upstream_behind="#0a4a8a",  # dark blue: 4.5:1 even on a pressed button
        upstream_ahead="#58289a",  # violet
        update_current="#2e8b47",  # green
        update_available="#c45f00",  # orange
        update_unknown="#6e7781",  # grey: no answer
        update_glyph="#ffffff",
    ),
    status=StatusColors(
        modified="#4a7fc1",
        added="#3d9a3d",
        deleted="#c44b4b",
        renamed="#8a5cc2",
        copied="#8a5cc2",
        type_changed="#4a7fc1",
        conflict="#d9822b",
        untracked="#3a9a9a",
    ),
    graph=GraphColors(lanes=(
        "#0969da", "#c4520a", "#1a7f37", "#8250df", "#cf222e", "#0a7f86", "#bf3989", "#8a6100",
    ), tag_fill="#e6e8eb", tag_border="#8c959f", stash_fill="#f1f1f1", stash_border="#8c959f",
        label_fill_alpha=48),
)


DARK_THEME = AppTheme(
    name="Dark",
    dark=True,
    colors=ThemeColors(
        menubar_bg="#24252b",  # the sidebar's: the menu bar blends into the window
        menubar_text="#eaeaf2",
        menubar_hover="#363840",
        toolbar_bg="#24252b",
        tab_bg="#363840",
        header_bg="#363840",  # same as tab_bg, as in the light theme
        sidebar_bg="#24252b",
        content_bg="#2c2d34",
        border="#41424d",
        border_light="#36373f",
        tree_guide="#41424d",
        column_header_bg="#303139",  # between the sidebar and content, darker than header_bg
        column_header_text="#eaeaf2",
        column_header_text_hover="#ffffff",
        column_header_separator="#5b5d6a",  # a step lighter than border: a 1 px line needs ~2:1
        column_header_border="#41424d",
        group_header_bg="#3a3c47",  # ΔE ≥ 3 from both list backgrounds, as in the light theme
        group_header_text="#eaeaf2",
        row_alt_bg="#212226",  # ΔE 4 darker than content_bg (RZG-66): lighter would be too near content_hover
        floating_button_bg="#42444f",  # a step lighter than the rows and their hover
        floating_button_hover="#4f5160",
        floating_button_text="#eaeaf2",
        floating_button_border="#62646f",
        floating_button_shadow="#000000",
        text="#eaeaf2",
        text_muted="#aaabb1",
        placeholder="#757783",
        warning="#f0bf00",
        hover="#303139",
        content_hover="#373842",  # ΔE ≥ 3.9 from both row backgrounds
        selection="#44454e",
        content_selection="#44454e",
        text_selection="#2f4a6e",
        accent="#4ea7fc",
        accent_text="#111216",  # dark on the light blue: white would be hard to read
        button_bg="#363840",
        button_hover="#41424d",
        button_pressed="#4b4d59",
        scroll_handle="#44454e",
        scroll_handle_hover="#5b5d6a",
        tooltip_bg="#363840",
        diff_added_bg="#253a2f",
        diff_added_word="#2f5c42",
        diff_removed_bg="#43272b",
        diff_removed_word="#6e333b",
        diff_added_selected_bg="#2d4b3a",
        diff_removed_selected_bg="#552f35",
        diff_find_match="#6e4e9c",
        diff_find_current="#eadcff",
        diff_occurrence="#5c5d6b",
        diff_filler_bg="#27282e",
        diff_gutter_text="#757783",
        diff_hunk_bg="#2f3447",
        diff_hunk_text="#93a6cc",
        diff_line_button="#2b8452",
        diff_line_button_hover="#33985f",
        diff_line_button_border="#ffffff",
        diff_line_button_text="#ffffff",
        diff_overview_bg="#212226",  # row_alt_bg: ΔE 4 from the text beside it
        diff_overview_added="#3fb950",
        diff_overview_removed="#f2645a",
        diff_overview_view="#8b8d98",
        diff_overview_occurrence="#d8d8e0",
        syntax_keyword="#cca0ff",
        syntax_string="#8fd19e",
        syntax_comment="#b0b5bd",
        syntax_number="#f0b070",
        syntax_name="#7fbfff",
        syntax_operator="#6fd6d6",
        upstream_behind="#8cc8ff",  # light blue
        upstream_ahead="#d8b4ff",  # light violet
        update_current="#2e8b47",  # the light theme's: white needs a dark circle
        update_available="#c45f00",
        update_unknown="#6e7781",  # the light theme's: white needs a dark circle
        update_glyph="#ffffff",
    ),
    status=StatusColors(
        modified="#4ea7fc",
        added="#4cb782",
        deleted="#f27474",
        renamed="#bb87fc",
        copied="#bb87fc",
        type_changed="#4ea7fc",
        conflict="#f0bf00",
        untracked="#2ebdc9",
    ),
    graph=GraphColors(lanes=(
        "#58a6ff", "#f0883e", "#3fb950", "#bc8cff", "#ff7b72", "#39c5cf", "#f778ba", "#d29922",
    ), tag_fill="#3d4049", tag_border="#7d8590", stash_fill="#33353c", stash_border="#7d8590",
        label_fill_alpha=64),
)


# Colour-blind friendly variants (RZG-33): the base theme with the colours that tell kinds
# apart swapped for blue and orange (Okabe–Ito) in place of green and red. Every other
# token is the base's. Checked under simulated deuteranopia, protanopia and tritanopia.

def _colour_blind_variant(base: AppTheme, status: StatusColors, graph: GraphColors,
                          **colors: str) -> AppTheme:
    return dataclasses.replace(base, name=f"{base.name}, colour-blind", status=status,
                               graph=graph, colors=dataclasses.replace(base.colors, **colors))


LIGHT_CB_THEME = _colour_blind_variant(
    LIGHT_THEME,
    StatusColors(
        modified="#8f6a00",  # dark gold
        added="#0072b2",  # blue
        deleted="#b84c00",  # vermillion
        renamed="#8250df",  # violet
        copied="#8250df",
        type_changed="#8f6a00",
        conflict="#7a1010",  # dark red: apart from gold and violet by lightness
        untracked="#007079",
    ),
    dataclasses.replace(LIGHT_THEME.graph, lanes=(  # the ref labels' tokens are the base's
        "#0072b2", "#c75400", "#5a5a5a", "#b0428a", "#0b8a6c", "#8f6a00", "#3d4fd6", "#a03800",
    )),
    warning="#b84c00",
    diff_added_bg="#c6e1fb",
    diff_added_word="#9fc8f2",
    diff_added_selected_bg="#b0d4f7",
    diff_removed_bg="#fbe0c4",
    diff_removed_word="#f5bd85",
    diff_removed_selected_bg="#f7cc9f",
    diff_line_button="#0a6ab0",
    diff_line_button_hover="#08568f",
    diff_line_button_border="#063e68",
    diff_overview_added="#0072b2",
    diff_overview_removed="#b84c00",
    upstream_ahead="#7a3400",  # dark orange, beside behind's blue
    update_current="#009e73",  # Okabe–Ito bluish green
    update_available="#d55e00",  # Okabe–Ito vermillion (its orange is too light for white)
)


DARK_CB_THEME = _colour_blind_variant(
    DARK_THEME,
    StatusColors(
        modified="#f0e442",  # yellow
        added="#56b4e9",  # sky blue
        deleted="#e69f00",  # orange
        renamed="#c58cff",  # violet
        copied="#c58cff",
        type_changed="#f0e442",
        conflict="#ff7a45",  # vermillion
        untracked="#2ebdc9",
    ),
    dataclasses.replace(DARK_THEME.graph, lanes=(
        "#56b4e9", "#e69f00", "#c8c8c8", "#e07ab8", "#2fbf9a", "#f0e442", "#8a9bff", "#ff7a45",
    )),
    warning="#f0e442",
    diff_added_bg="#12364e",
    diff_added_word="#1d5479",
    diff_added_selected_bg="#18435f",
    diff_removed_bg="#42301c",
    diff_removed_word="#6b4a1f",
    diff_removed_selected_bg="#533c22",
    diff_line_button="#2a73b8",
    diff_line_button_hover="#3080c4",
    diff_overview_added="#56b4e9",
    diff_overview_removed="#e69f00",
    upstream_ahead="#f2b54a",  # orange
    update_current="#009e73",  # as in the light variant: white needs a dark circle
    update_available="#d55e00",
)


def colour_blind_theme(base: AppTheme) -> AppTheme:
    """The colour-blind variant of a base theme; any other theme is returned as is."""
    for plain, variant in ((LIGHT_THEME, LIGHT_CB_THEME), (DARK_THEME, DARK_CB_THEME)):
        if base == plain:
            return variant

    return base
