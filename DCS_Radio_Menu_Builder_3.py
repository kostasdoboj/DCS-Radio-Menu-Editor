# Copyright (C) 2024-2026 kostasdoboj (=GR= Jackal)
# SPDX-License-Identifier: GPL-3.0-only
# Free software under the GNU GPL v3, with no warranty. See the LICENSE file.
"""DCS Radio Menu Builder v3.0 - created by =GR= Jackal

Layout of this file:
    1. Data model      (Menu, Command, Project)
    2. Lua generation  (generate_lua) - no GUI code, can be tested on its own
    3. Load / save     (project_to_data, project_from_data)
    4. GUI             (MainWindow)
"""
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import List, Optional

from PyQt5.QtCore import QPointF, QRectF, QRegularExpression, QSettings, QSize, Qt, pyqtSignal
from PyQt5.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QPalette,
    QPen, QPixmap, QPolygonF, QSyntaxHighlighter, QTextCharFormat,
)
from PyQt5.QtWidgets import (
    QAction, QApplication, QButtonGroup, QComboBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QShortcut, QSplitter, QStackedWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

APP_NAME = "DCS Radio Menu Builder"
APP_VERSION = "3.0"
MAX_ENTRIES = 10  # the DCS radio menu only has F1-F10 for entries

TARGETS = [("blue", "Blue"), ("red", "Red"), ("all", "Everyone"), ("group", "One group")]
TARGET_LABELS = dict(TARGETS)


# ---------------------------------------------------------------------------
# 1. Data model
# ---------------------------------------------------------------------------
@dataclass(eq=False)
class Command:
    name: str
    action: str = "flag"  # "flag" or "code"
    flag: str = ""
    value: int = 1
    code: str = ""
    parent: Optional["Menu"] = field(default=None, repr=False)


@dataclass(eq=False)
class Menu:
    menu_id: str
    name: str
    target: str = "blue"  # only used on top-level menus, submenus inherit it
    group: str = ""       # group name, when target is "group"
    children: list = field(default_factory=list)
    parent: Optional["Menu"] = field(default=None, repr=False)


class Project:
    """A tree of menus and commands. Children are kept in F-key order."""

    def __init__(self):
        self.root = Menu("", "")

    def add(self, node, parent):
        node.parent = parent
        parent.children.append(node)

    def remove(self, node):
        node.parent.children.remove(node)
        node.parent = None

    def reparent(self, node, parent):
        if node.parent is not parent:
            self.remove(node)
            self.add(node, parent)

    def can_move(self, node, step):
        position = node.parent.children.index(node) + step
        return 0 <= position < len(node.parent.children)

    def move(self, node, step):
        siblings = node.parent.children
        i = siblings.index(node)
        siblings[i], siblings[i + step] = siblings[i + step], siblings[i]

    def menus(self, start=None, skip=None) -> List[Menu]:
        """All menus in tree order. `skip` leaves out one whole branch."""
        found = []
        for child in (start or self.root).children:
            if isinstance(child, Menu) and child is not skip:
                found.append(child)
                found.extend(self.menus(child, skip))
        return found

    def top_menu(self, menu):
        while menu.parent is not self.root:
            menu = menu.parent
        return menu

    def id_in_use(self, menu_id, ignore=None):
        return any(m.menu_id == menu_id and m is not ignore for m in self.menus())


def is_inside(node, branch):
    """True if node is `branch` or sits anywhere below it."""
    while node is not None:
        if node is branch:
            return True
        node = node.parent
    return False


# ---------------------------------------------------------------------------
# 2. Lua generation
# ---------------------------------------------------------------------------
LUA_KEYWORDS = set(
    "and break do else elseif end false for function goto if in local nil not or "
    "repeat return then true until while".split()
)
# A menu variable with one of these names would hide something scripts rely on.
DCS_GLOBALS = set(
    "missionCommands trigger timer coalition world env land atmosphere coord country "
    "net AI Group Unit Airbase StaticObject Object Weapon Spot Controller "
    "string table math os io _G self type pairs ipairs next print tostring tonumber "
    "pcall error assert select unpack require setmetatable getmetatable mist".split()
)


def menu_id_problem(menu_id):
    """Explain why a menu ID can't be a Lua variable name, or return None."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", menu_id):
        return "Use only English letters, digits and _, and don't start with a digit."
    if menu_id in LUA_KEYWORDS or menu_id in DCS_GLOBALS or menu_id.startswith("rmb_"):
        return f"'{menu_id}' is reserved by Lua, DCS or this tool."
    return None


def suggest_menu_id(text):
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_") or "menu"
    if cleaned[0].isdigit():
        cleaned = "menu_" + cleaned
    return cleaned + "_menu" if menu_id_problem(cleaned) else cleaned


def lua_string(text):
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    text = text.replace("\r", "\\r").replace("\n", "\\n").replace("\0", "\\0")
    return f'"{text}"'


def lua_flag(flag):
    return str(int(flag)) if re.fullmatch(r"[0-9]+", flag) else lua_string(flag)


GROUP_HELPER = """\
-- Adds a menu to one group: now if it is already in the mission,
-- otherwise as soon as one of its units spawns.
local function rmb_addGroupMenu(groupName, build)
    local added = {}
    local function try(group)
        if group and group:isExist() and group:getName() == groupName then
            local id = group:getID()
            if not added[id] then
                added[id] = true
                build(id)
            end
        end
    end
    try(Group.getByName(groupName))
    world.addEventHandler({
        onEvent = function(_, event)
            if event.id == world.event.S_EVENT_BIRTH and event.initiator and event.initiator.getGroup then
                try(event.initiator:getGroup())
            end
        end
    })
end

"""


def _lua_calls(target):
    """Return (submenu function, command function, first argument)."""
    if target == "all":
        return "addSubMenu", "addCommand", ""
    if target == "group":
        return "addSubMenuForGroup", "addCommandForGroup", "rmb_groupId, "
    return ("addSubMenuForCoalition", "addCommandForCoalition",
            f"coalition.side.{target.upper()}, ")


def _lua_command(command, menu_id, target):
    _, add_command, first = _lua_calls(target)
    start = f"missionCommands.{add_command}({first}{lua_string(command.name)}, {menu_id}, function()"
    if command.action == "code":
        # Own lines, so a trailing "-- comment" can't swallow the closing "end)".
        return f"{start}\n{command.code}\nend)\n"
    flag = lua_flag(command.flag)
    return (f"{start} trigger.action.setUserFlag({flag}, {command.value}); "
            f"timer.scheduleFunction(function() trigger.action.setUserFlag({flag}, 0) end, "
            f"nil, timer.getTime() + 1) end)\n")


def _lua_menu(menu, parent_id, target):
    add_menu, _, first = _lua_calls(target)
    code = f"local {menu.menu_id} = missionCommands.{add_menu}({first}{lua_string(menu.name)}, {parent_id})\n"
    for child in menu.children:
        if isinstance(child, Menu):
            code += _lua_menu(child, menu.menu_id, target)
        else:
            code += _lua_command(child, menu.menu_id, target)
    return code


def generate_lua(project):
    tops = project.root.children
    lua = f"-- Radio Menu Structure\n-- Generated by {APP_NAME} v{APP_VERSION}\n\n"
    if any(menu.target == "group" for menu in tops):
        lua += GROUP_HELPER
    lua += "-- Menus\n"
    for menu in tops:
        body = _lua_menu(menu, "nil", menu.target)
        if menu.target == "group":
            body = f"rmb_addGroupMenu({lua_string(menu.group)}, function(rmb_groupId)\n{body}end)\n"
        lua += body
    return lua


def find_warnings(project):
    warnings = []
    for menu in project.menus():
        if len(menu.children) > MAX_ENTRIES:
            warnings.append(f"'{menu.name}' has {len(menu.children)} entries. "
                            f"DCS has keys for {MAX_ENTRIES}, so move some into a submenu.")
    for side in ("blue", "red"):
        count = sum(1 for m in project.root.children if m.target in (side, "all"))
        if count > MAX_ENTRIES:
            warnings.append(f"{side.capitalize()} has {count} top-level menus. "
                            f"DCS has keys for {MAX_ENTRIES}.")
    return warnings


# ---------------------------------------------------------------------------
# 3. Load / save
# ---------------------------------------------------------------------------
def project_to_data(project):
    def pack(node):
        if isinstance(node, Command):
            data = {"kind": "command", "name": node.name, "action": node.action}
            if node.action == "flag":
                data.update(flag=node.flag, value=node.value)
            else:
                data["code"] = node.code
            return data
        data = {"kind": "menu", "id": node.menu_id, "name": node.name}
        if node.parent is project.root:
            data["target"] = node.target
            if node.target == "group":
                data["group"] = node.group
        data["children"] = [pack(child) for child in node.children]
        return data

    return {"version": APP_VERSION, "items": [pack(m) for m in project.root.children]}


def project_from_data(data):
    """Build a project from loaded JSON. Returns (project, notes, is_old_format).

    Raises ValueError if the file isn't a menu file. Notes list anything repaired.
    """
    if not isinstance(data, dict):
        raise ValueError("This isn't a radio menu file.")
    try:
        if isinstance(data.get("items"), list):
            project, notes = _load_current(data)
            return project, notes, False
        if isinstance(data.get("menus"), list) and isinstance(data.get("commands"), list):
            project, notes = _load_v20(data)
            return project, notes, True
    except (KeyError, TypeError, AttributeError, IndexError) as error:
        raise ValueError(f"The file is damaged or incomplete ({error!r}).")
    raise ValueError("This isn't a radio menu file.")


def _safe_menu_id(project, menu_id, notes):
    menu_id = str(menu_id)
    fixed = suggest_menu_id(menu_id) if menu_id_problem(menu_id) else menu_id
    base, n = fixed, 2
    while project.id_in_use(fixed):
        fixed, n = f"{base}_{n}", n + 1
    if fixed != menu_id:
        notes.append(f"Menu ID '{menu_id}' was changed to '{fixed}' so the Lua is valid.")
    return fixed


def _check_target(target):
    if target not in TARGET_LABELS:
        raise ValueError(f"Unknown coalition '{target}' in the file.")
    return target


def _load_current(data):
    project, notes = Project(), []

    def unpack(item, parent):
        if item["kind"] == "command":
            if parent is project.root:
                raise ValueError("The file has a command outside any menu.")
            if item["action"] == "flag":
                node = Command(str(item["name"]), "flag", str(item["flag"]), int(item["value"]))
            else:
                node = Command(str(item["name"]), "code", code=str(item["code"]))
            project.add(node, parent)
            return
        menu = Menu(_safe_menu_id(project, item["id"], notes), str(item["name"]),
                    _check_target(item.get("target", "blue")), str(item.get("group", "")))
        project.add(menu, parent)
        for child in item["children"]:
            unpack(child, menu)

    for entry in data["items"]:
        unpack(entry, project.root)
    return project, notes


def _load_v20(data):
    """Read a v2.0 file: a flat list of menus plus a flat list of commands."""
    project, notes = Project(), []
    used_menus, used_commands = set(), set()

    def build(old_id, parent):
        for i, (menu_id, name, parent_id, coalition) in enumerate(data["menus"]):
            if parent_id != old_id or i in used_menus:
                continue
            used_menus.add(i)
            menu = Menu(_safe_menu_id(project, menu_id, notes), str(name), _check_target(coalition))
            project.add(menu, parent)
            top = project.top_menu(menu)
            if top.target != coalition:
                notes.append(f"Submenu '{name}' was {coalition} inside a {top.target} menu. "
                             f"It is now {top.target}.")
            # v2.0 put commands before submenus in the Lua, so keep that F-key order.
            for j, command in enumerate(data["commands"]):
                if command["menu_id"] != menu_id or j in used_commands:
                    continue
                used_commands.add(j)
                if command["type"] == "Set Flag":
                    node = Command(str(command["name"]), "flag", str(command["flag"]), int(command["value"]))
                else:
                    node = Command(str(command["name"]), "code", code=str(command["code"]))
                project.add(node, menu)
            build(menu_id, menu)

    build("nil", project.root)
    for i, menu in enumerate(data["menus"]):
        if i not in used_menus:
            notes.append(f"Menu '{menu[1]}' was left out: its parent menu no longer exists.")
    for j, command in enumerate(data["commands"]):
        if j not in used_commands:
            notes.append(f"Command '{command['name']}' was left out: its menu no longer exists.")
    return project, notes


# ---------------------------------------------------------------------------
# 4. GUI
# ---------------------------------------------------------------------------
def resource_path(name):
    """Find a bundled file, both from source and from a PyInstaller build."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name).replace("\\", "/")


STYLE = """
* { font-family: 'Segoe UI', 'Noto Sans', Arial, sans-serif; font-size: 13px; color: #1f2d3a; }
QMainWindow, QMessageBox { background: #e9edf1; }
QMenuBar { background: #1c2b39; padding: 2px 6px; }
QMenuBar::item { color: #d8e1e9; background: transparent; padding: 5px 10px; border-radius: 4px; }
QMenuBar::item:selected { background: #31465a; }
QMenu { background: white; border: 1px solid #c3ccd5; padding: 4px; }
QMenu::item { padding: 6px 28px 6px 14px; border-radius: 4px; }
QMenu::item:selected { background: #dcebf7; }
QMenu::separator { height: 1px; background: #e0e5ea; margin: 4px 6px; }

#header { background: #1c2b39; }
#appTitle { color: white; font-size: 19px; font-weight: 600; }
#appCredit { color: #a9b8c6; font-size: 12px; }

#panel { background: white; border: 1px solid #cfd7df; border-radius: 8px; }
#panelTitle { font-size: 15px; font-weight: 600; }
#hint { color: #5b6b7a; }
#error { color: #b3261e; }
#warning { color: #6b4300; background: #fff3d6; border: 1px solid #ecc979; border-radius: 5px; padding: 8px 10px; }

#formScroll, #formPage { background: white; }
#segments { background: #e4e9ee; border-radius: 7px; }
QPushButton[kind="segment"] {
    background: transparent; border: 1px solid transparent; color: #4c5c6b; padding: 6px 8px;
}
QPushButton[kind="segment"]:hover { color: #1f2d3a; }
QPushButton[kind="segment"]:focus { border-color: #8798a7; }
QPushButton[kind="segment"]:checked { background: white; border-color: #c3ccd5; color: #1f2d3a; }
#editBanner { background: #dcebf7; border-radius: 5px; font-weight: 600; }

#radio {
    background: #0f1820; color: #e6edf2; border: 1px solid #33414e; border-radius: 5px;
    padding: 8px 4px; outline: none; font-family: Consolas, 'DejaVu Sans Mono', monospace; font-size: 14px;
}
#radio::item { color: #e6edf2; padding: 5px 8px; border-radius: 4px; }
#radio::item:hover { background: #1d2c39; }
#radio::item:selected { background: #2a4257; color: white; }

QScrollBar:vertical { background: transparent; width: 11px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 0; }
QScrollBar::handle { background: #b5c0ca; border-radius: 3px; margin: 2px; }
QScrollBar::handle:vertical { min-height: 28px; }
QScrollBar::handle:horizontal { min-width: 28px; }
QScrollBar::handle:hover { background: #8798a7; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QAbstractScrollArea::corner { background: transparent; }

QLineEdit, QComboBox, QPlainTextEdit {
    background: white; border: 1px solid #b5c0ca; border-radius: 5px;
    selection-background-color: #14639f; selection-color: white;
}
QLineEdit, QComboBox { padding: 6px 9px; min-height: 18px; }
QLineEdit:hover, QComboBox:hover { border-color: #8798a7; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus { border: 1px solid #14639f; }
QComboBox:disabled { background: #f1f4f6; color: #6d7b88; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url(@ARROW@); width: 10px; height: 6px; }
QComboBox QAbstractItemView {
    background: white; border: 1px solid #b5c0ca; outline: none;
    selection-background-color: #dcebf7; selection-color: #1f2d3a;
}
#code { font-family: Consolas, 'DejaVu Sans Mono', monospace; background: #fafbfc; }

QPushButton {
    background: white; border: 1px solid #b5c0ca; border-radius: 5px;
    padding: 7px 13px; font-weight: 600;
}
QPushButton:hover { background: #f0f4f7; border-color: #8798a7; }
QPushButton:pressed { background: #e1e8ee; }
QPushButton:focus { border-color: #14639f; }
QPushButton:disabled { color: #9aa6b1; background: #f6f8f9; border-color: #dbe1e6; }
QPushButton[kind="primary"] { background: #14639f; border-color: #14639f; color: white; }
QPushButton[kind="primary"]:hover { background: #105385; }
QPushButton[kind="primary"]:pressed { background: #0c416a; }
QPushButton[kind="primary"]:disabled { background: #dbe1e6; border-color: #dbe1e6; color: #7d8994; }
QPushButton[kind="danger"] { color: #b3261e; }
QPushButton[kind="danger"]:hover { background: #fdeceb; border-color: #b3261e; }
QPushButton[kind="danger"]:disabled { color: #9aa6b1; }
QPushButton[kind="header"] { background: #2b3f52; border-color: #465c70; color: white; }
QPushButton[kind="header"]:hover { background: #3a5269; }

QTreeWidget { background: white; border: 1px solid #cfd7df; border-radius: 5px; outline: none; selection-background-color: #cfe4f5; }
QTreeWidget::item { padding: 5px 2px; }
QTreeWidget::item:hover { background: #f0f5f9; }
QTreeWidget::item:selected { background: #cfe4f5; color: #1f2d3a; }
QHeaderView::section {
    background: #f4f6f8; color: #5b6b7a; border: none;
    border-bottom: 1px solid #cfd7df; padding: 6px; font-weight: 600;
}
QSplitter::handle { background: transparent; }
QStatusBar { background: #e9edf1; color: #40505f; }
QToolTip { background: #1c2b39; color: white; border: none; padding: 5px; }
"""


# Dark mode swaps each light colour for its partner. Colours not listed stay the same.
DARK = {
    "#e9edf1": "#131a21", "#1f2d3a": "#dde5ec", "#1c2b39": "#0c1218", "#31465a": "#263645",
    "#2b3f52": "#1f2d39", "#465c70": "#3a4b5a", "#3a5269": "#2d4050",
    "#c3ccd5": "#3d4d5b", "#cfd7df": "#2d3a46", "#b5c0ca": "#445565", "#dbe1e6": "#2a3641",
    "#e0e5ea": "#2d3a46", "#8798a7": "#6c7f90", "#5b6b7a": "#9badbc", "#4c5c6b": "#a5b5c3",
    "#40505f": "#9badbc", "#14639f": "#2677b8", "#105385": "#2f86cb", "#0c416a": "#1d5f94",
    "#dcebf7": "#233d52", "#cfe4f5": "#27455e", "#f0f5f9": "#232f3a", "#f0f4f7": "#293642",
    "#e1e8ee": "#324150", "#fafbfc": "#151e26", "#f1f4f6": "#18222b", "#f6f8f9": "#1a242d",
    "#f4f6f8": "#18222b", "#e4e9ee": "#121a21", "#b3261e": "#ff9087", "#fdeceb": "#46231f",
    "#6b4300": "#ffd88a", "#fff3d6": "#3a2e14", "#ecc979": "#6b5420", "#9aa6b1": "#667685",
    "#6d7b88": "#8495a3", "#7d8994": "#8092a0", "#9a5b00": "#ffc65c", "#4a5b6a": "#a5b5c3",
    "#8a4b08": "#f0b070", "#1d7044": "#8ed3a4", "#667683": "#8296a6", "#145c94": "#7fc0f2",
}
SURFACE_DARK = "#1b252e"
TARGET_COLORS = {"blue": "#2f7fd0", "red": "#d5483f", "all": "#8593a0", "group": "#c98a1b"}


def theme_color(color, dark):
    return QColor(DARK.get(color, color) if dark else color)


def build_style(dark):
    style = STYLE
    if dark:
        style = style.replace("background: white", f"background: {SURFACE_DARK}")
        style = re.sub(r"#[0-9a-f]{6}", lambda m: DARK.get(m.group(), m.group()), style)
    return style.replace("@ARROW@", make_arrow_icon(dark))


def build_palette(dark):
    """Covers the few parts of Qt that stylesheets don't reach."""
    palette = QPalette()
    surface = QColor(SURFACE_DARK if dark else "#ffffff")
    text = theme_color("#1f2d3a", dark)
    for role in (QPalette.Base, QPalette.Button, QPalette.AlternateBase):
        palette.setColor(role, surface)
    palette.setColor(QPalette.Window, theme_color("#e9edf1", dark))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        palette.setColor(role, text)
    palette.setColor(QPalette.PlaceholderText, theme_color("#5b6b7a", dark))
    palette.setColor(QPalette.Highlight, theme_color("#14639f", dark))
    palette.setColor(QPalette.HighlightedText, QColor("white"))
    return palette


def make_arrow_icon(dark):
    """Draw the dropdown arrow to a temp file, because Qt styles need an image file."""
    import tempfile
    pixmap = QPixmap(20, 12)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(theme_color("#4a5b6a", dark), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPolyline(QPolygonF([QPointF(3, 2), QPointF(10, 9), QPointF(17, 2)]))
    painter.end()
    path = os.path.join(tempfile.gettempdir(), f"dcs_radio_menu_arrow_{'dark' if dark else 'light'}.png")
    pixmap.save(path)
    return path.replace("\\", "/")


def make_item_icon(kind, color):
    """Tree icons: a coloured folder for menus, a flag or < > for commands."""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    color = QColor(color)
    if kind == "menu":
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(3, 6, 13, 10), 3, 3)
        painter.drawRoundedRect(QRectF(3, 10, 26, 17), 3, 3)
    else:
        painter.setPen(QPen(color, 2.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if kind == "flag":
            painter.drawLine(QPointF(9, 5), QPointF(9, 27))
            painter.setBrush(color)
            painter.drawPolygon(QPolygonF([QPointF(9, 6), QPointF(24, 11), QPointF(9, 17)]))
        else:
            painter.drawPolyline(QPolygonF([QPointF(11, 9), QPointF(4, 16), QPointF(11, 23)]))
            painter.drawPolyline(QPolygonF([QPointF(21, 9), QPointF(28, 16), QPointF(21, 23)]))
    painter.end()
    return QIcon(pixmap)


class LuaHighlighter(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        # Strings and comments share one pattern, so "--" in a string isn't a comment.
        self.text_rule = QRegularExpression(r""""(\\.|[^"\\])*"|'(\\.|[^'\\])*'|--.*""")
        self.set_dark(False)

    def set_dark(self, dark):
        def style(color, bold=False):
            text_format = QTextCharFormat()
            text_format.setForeground(theme_color(color, dark))
            if bold:
                text_format.setFontWeight(QFont.Bold)
            return text_format

        keywords = r"\b(" + "|".join(sorted(LUA_KEYWORDS)) + r")\b"
        self.rules = [
            (QRegularExpression(r"\b[0-9]+(\.[0-9]+)?\b"), style("#8a4b08")),
            (QRegularExpression(keywords), style("#145c94", bold=True)),
        ]
        self.string_style = style("#1d7044")
        self.comment_style = style("#667683")
        self.rehighlight()

    def highlightBlock(self, text):
        for pattern, text_format in self.rules:
            matches = pattern.globalMatch(text)
            while matches.hasNext():
                match = matches.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), text_format)
        matches = self.text_rule.globalMatch(text)
        while matches.hasNext():
            match = matches.next()
            is_comment = match.captured().startswith("--")
            self.setFormat(match.capturedStart(), match.capturedLength(),
                           self.comment_style if is_comment else self.string_style)


def make_button(text, callback, kind="", tip=""):
    button = QPushButton(text)
    button.clicked.connect(lambda: callback())
    if kind:
        button.setProperty("kind", kind)
    if tip:
        button.setToolTip(tip)
    return button


def make_label(text, name, wrap=False):
    label = QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(wrap)
    return label


def make_panel():
    panel = QFrame()
    panel.setObjectName("panel")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(14, 12, 14, 14)
    layout.setSpacing(10)
    return panel, layout


def make_form():
    page = QWidget()
    form = QFormLayout(page)
    form.setRowWrapPolicy(QFormLayout.WrapAllRows)
    form.setContentsMargins(2, 14, 2, 0)
    form.setVerticalSpacing(8)
    return page, form


def make_code_box(read_only=False):
    box = QPlainTextEdit()
    box.setObjectName("code")
    box.setReadOnly(read_only)
    box.setLineWrapMode(QPlainTextEdit.NoWrap)
    box.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
    box.setTabStopDistance(box.fontMetrics().horizontalAdvance(" ") * 4)
    box.highlighter = LuaHighlighter(box.document())
    return box


def select_node(combo, node):
    """Select the entry holding `node`. Returns False if it isn't there."""
    for i in range(combo.count()):
        if combo.itemData(i) is node:
            combo.setCurrentIndex(i)
            return True
    return False


class SegmentedPages(QWidget):
    """A full-width switch with one page per segment."""

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        bar = QFrame()
        bar.setObjectName("segments")
        self.bar_layout = QHBoxLayout(bar)
        self.bar_layout.setContentsMargins(3, 3, 3, 3)
        self.bar_layout.setSpacing(3)
        self.group = QButtonGroup(self)
        self.pages = QStackedWidget()
        self.group.idClicked.connect(self.pages.setCurrentIndex)
        layout.addWidget(bar)
        layout.addWidget(self.pages, 1)

    def addTab(self, page, text):
        button = QPushButton(text)
        button.setProperty("kind", "segment")
        button.setCheckable(True)
        index = self.pages.addWidget(page)
        self.group.addButton(button, index)
        self.bar_layout.addWidget(button, 1)  # equal widths, so labels can't collide
        button.setChecked(index == 0)

    def setCurrentIndex(self, index):
        self.group.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)


class RadioList(QListWidget):
    """Reports the clicked entry as a key number."""
    key_chosen = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName("radio")
        self.setWordWrap(True)
        self.itemClicked.connect(self.choose)

    def choose(self, item):
        key = item.data(Qt.UserRole) if item else None
        if key:
            self.key_chosen.emit(key)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.choose(self.currentItem())
        else:
            super().keyPressEvent(event)


class RadioPreview(QWidget):
    """Lets you click through the menu the way a pilot would under F10 Other."""

    def __init__(self):
        super().__init__()
        self.project = Project()
        self.path = []  # the menus opened so far
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(QLabel("View as"))
        self.viewer = QComboBox()
        self.viewer.currentIndexChanged.connect(self.restart)
        row.addWidget(self.viewer, 1)
        layout.addLayout(row)
        self.list = RadioList()
        self.list.key_chosen.connect(self.press)
        # Work anywhere in the window, but only while this preview is showing.
        for key in range(1, 13):
            shortcut = QShortcut(QKeySequence(f"F{key}"), self)
            shortcut.activated.connect(lambda key=key: self.press(key))
        layout.addWidget(self.list, 1)
        self.result = make_label("", "hint", wrap=True)
        layout.addWidget(self.result)

    def set_project(self, project):
        self.project = project
        chosen = self.viewer.currentData()
        viewers = [("blue", "Blue pilot"), ("red", "Red pilot")]
        groups = {m.group for m in project.root.children if m.target == "group"}
        viewers += [(f"group:{g}", f"Group {g}") for g in sorted(groups)]
        self.viewer.blockSignals(True)
        self.viewer.clear()
        for key, label in viewers:
            self.viewer.addItem(label, key)
        self.viewer.setCurrentIndex(max(0, self.viewer.findData(chosen)))
        self.viewer.blockSignals(False)
        # Step back out of any menu that was moved, hidden or deleted.
        for depth, menu in enumerate(self.path):
            if menu not in self.entries(self.path[:depth]):
                self.path = self.path[:depth]
                break
        self.show_page()

    def entries(self, path):
        if path:
            return path[-1].children
        viewer = self.viewer.currentData() or "blue"
        if viewer.startswith("group:"):
            return [m for m in self.project.root.children
                    if m.target == "all" or (m.target == "group" and m.group == viewer[6:])]
        return [m for m in self.project.root.children if m.target in (viewer, "all")]

    def restart(self, *_):
        self.path = []
        self.show_page()

    def show_page(self, result=""):
        self.list.clear()

        def add(text, key=None):
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, key)
            if key is None:
                item.setFlags(Qt.NoItemFlags)
                item.setForeground(QColor("#93a7b8"))
            self.list.addItem(item)

        add(" > ".join(["F10. Other"] + [m.name for m in self.path]))
        entries = self.entries(self.path)
        for key, node in enumerate(entries[:MAX_ENTRIES], 1):
            add(f"F{key}. {node.name}{' ...' if isinstance(node, Menu) else ''}", key)
        if not entries:
            add("(empty)")
        if len(entries) > MAX_ENTRIES:
            add(f"({len(entries) - MAX_ENTRIES} more without a key)")
        if self.path:
            add("F11. Previous menu", 11)
        add("F12. Exit", 12)
        hint = "Click an entry or press F1-F12."
        if (self.viewer.currentData() or "").startswith("group:"):
            hint += " In DCS, this group also sees its coalition's menus."
        self.result.setText(result or hint)

    def press(self, key):
        entries = self.entries(self.path)[:MAX_ENTRIES]
        if key == 12:
            self.path = []
            self.show_page("Radio menu closed. The preview is back at F10 Other.")
        elif key == 11:
            self.path = self.path[:-1]
            self.show_page()
        elif key <= len(entries):
            node = entries[key - 1]
            if isinstance(node, Menu):
                self.path = self.path + [node]
                self.show_page()
            elif node.action == "flag":
                self.show_page(f"'{node.name}' sets flag {node.flag} to {node.value}.")
            else:
                self.show_page(f"'{node.name}' runs your custom Lua.")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.project = Project()
        self.file_path = None       # where "Save" writes
        self.suggested_path = ""    # starting name for "Save as"
        self.editing_menu = None
        self.editing_command = None

        self.resize(1280, 780)
        self.setMinimumSize(1040, 700)
        self.settings = QSettings("GR Jackal", APP_NAME)
        self.dark = self.settings.value("dark", False, type=bool)

        self._build_menu_bar()
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())

        self.splitter = splitter = QSplitter(Qt.Horizontal)
        splitter.setContentsMargins(12, 12, 12, 4)
        splitter.setHandleWidth(10)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_editor_panel())
        splitter.addWidget(self._build_tree_panel())
        splitter.addWidget(self._build_lua_panel())
        splitter.setSizes([320, 490, 430])
        for i, stretch in enumerate((0, 3, 2)):
            splitter.setStretchFactor(i, stretch)
        outer.addWidget(splitter, 1)

        for key, restore in (("geometry", self.restoreGeometry), ("splitter", splitter.restoreState)):
            if self.settings.value(key) is not None:
                restore(self.settings.value(key))
        self.apply_theme()
        self.set_clean()
        self.notify("Ready. Add a menu to start, or open a saved one.")

    # ----- building the window -----
    def _build_menu_bar(self):
        file_menu = self.menuBar().addMenu("&File")
        for text, shortcut, callback in (
            ("&New", "Ctrl+N", self.new_project),
            ("&Open...", "Ctrl+O", self.open_project),
            ("&Save", "Ctrl+S", self.save_project),
            ("Save &as...", "Ctrl+Shift+S", self.save_project_as),
            (None, None, None),
            ("&Export Lua...", "Ctrl+E", self.export_lua),
            (None, None, None),
            ("E&xit", "Ctrl+Q", self.close),
        ):
            if text is None:
                file_menu.addSeparator()
                continue
            action = file_menu.addAction(text)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(lambda _checked, run=callback: run())

        view_menu = self.menuBar().addMenu("&View")
        self.dark_action = view_menu.addAction("&Dark mode")
        self.dark_action.setCheckable(True)
        self.dark_action.setChecked(self.dark)
        self.dark_action.setShortcut(QKeySequence("Ctrl+D"))
        self.dark_action.toggled.connect(self.set_dark)

    def set_dark(self, dark):
        self.dark = dark
        self.settings.setValue("dark", dark)
        self.apply_theme()

    def apply_theme(self):
        QApplication.instance().setPalette(build_palette(self.dark))
        self.setStyleSheet(build_style(self.dark))
        for box in (self.code_input, self.lua_output):
            box.highlighter.set_dark(self.dark)
        muted = theme_color("#5b6b7a", self.dark)
        self.icons = {key: make_item_icon("menu", color) for key, color in TARGET_COLORS.items()}
        self.icons["flag"] = make_item_icon("flag", muted)
        self.icons["code"] = make_item_icon("code", muted)
        for i in range(self.target_combo.count()):
            self.target_combo.setItemIcon(i, self.icons[self.target_combo.itemData(i)])
        self.refresh()

    def _build_header(self):
        header = QFrame()
        header.setObjectName("header")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(18, 10, 18, 12)
        layout.setSpacing(12)

        logo = QPixmap(resource_path("logo.png"))
        if not logo.isNull():
            self.setWindowIcon(QIcon(logo))
            ratio = self.devicePixelRatioF()
            size = int(48 * ratio)
            logo = logo.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            logo.setDevicePixelRatio(ratio)
            logo_label = QLabel()
            logo_label.setPixmap(logo)
            layout.addWidget(logo_label)

        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(make_label(APP_NAME, "appTitle"))
        titles.addWidget(make_label(f"v{APP_VERSION}, created by =GR= Jackal", "appCredit"))
        layout.addLayout(titles)
        layout.addStretch()
        layout.addWidget(make_button("New", self.new_project, "header", "Start an empty menu (Ctrl+N)"))
        layout.addWidget(make_button("Open", self.open_project, "header", "Open a saved menu (Ctrl+O)"))
        layout.addWidget(make_button("Save", self.save_project, "header", "Save this menu (Ctrl+S)"))
        return header

    def _build_editor_panel(self):
        panel, layout = make_panel()
        panel.setMinimumWidth(290)
        self.tabs = SegmentedPages()
        scroll = QScrollArea()  # keeps the form usable in a short window
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self._build_menu_form())
        scroll.setObjectName("formScroll")
        scroll.widget().setObjectName("formPage")
        self.tabs.addTab(scroll, "Menu")
        self.tabs.addTab(self._build_command_form(), "Command")
        layout.addWidget(self.tabs)
        return panel

    def _build_menu_form(self):
        page, form = make_form()
        self.menu_heading = make_label("", "panelTitle", wrap=True)
        self.menu_name_input = QLineEdit()
        self.menu_name_input.setPlaceholderText("What pilots see, e.g. Tanker Requests")
        self.menu_id_input = QLineEdit()
        self.menu_id_input.setPlaceholderText("Name in the Lua, e.g. tankerMenu")
        self.menu_id_input.setToolTip("English letters, digits and _ only. Must be unique.")
        self.menu_parent_combo = QComboBox()
        self.menu_parent_combo.currentIndexChanged.connect(self.update_target_fields)
        self.target_combo = QComboBox()
        for key, label in TARGETS:
            self.target_combo.addItem(label, key)
        self.target_combo.currentIndexChanged.connect(self.update_target_fields)
        self.group_label = QLabel("Group name")
        self.group_input = QLineEdit()
        self.group_input.setPlaceholderText("Exactly as in the Mission Editor")
        self.target_hint = make_label("Submenus use the same setting as their top-level menu.", "hint", wrap=True)
        self.menu_error = make_label("", "error", wrap=True)
        self.menu_save_button = make_button("Add menu", self.submit_menu, "primary")
        self.menu_cancel_button = make_button("Cancel edit", self.cancel_menu_edit)

        form.addRow(self.menu_heading)
        form.addRow("Menu name", self.menu_name_input)
        form.addRow("Menu ID", self.menu_id_input)
        form.addRow("Parent menu", self.menu_parent_combo)
        form.addRow("Visible to", self.target_combo)
        form.addRow(self.target_hint)
        form.addRow(self.group_label, self.group_input)
        form.addRow(self.menu_error)
        form.addRow(self.menu_save_button)
        form.addRow(self.menu_cancel_button)
        for field_widget in (self.menu_name_input, self.menu_id_input, self.group_input):
            field_widget.returnPressed.connect(self.submit_menu)
        return page

    def _build_command_form(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        top, form = make_form()
        self.command_heading = make_label("", "panelTitle", wrap=True)
        self.command_name_input = QLineEdit()
        self.command_name_input.setPlaceholderText("What pilots see, e.g. Request Texaco")
        self.command_parent_combo = QComboBox()
        self.action_combo = QComboBox()
        self.action_combo.addItem("Set a flag", "flag")
        self.action_combo.addItem("Run custom Lua", "code")
        form.addRow(self.command_heading)
        form.addRow("Command name", self.command_name_input)
        form.addRow("In menu", self.command_parent_combo)
        form.addRow("Action", self.action_combo)
        outer.addWidget(top)

        flag_page, flag_form = make_form()
        flag_form.setContentsMargins(2, 0, 2, 0)
        self.flag_input = QLineEdit()
        self.flag_input.setPlaceholderText("Flag name or number")
        self.value_input = QLineEdit()
        self.value_input.setPlaceholderText("Whole number, e.g. 1")
        flag_form.addRow("Flag", self.flag_input)
        flag_form.addRow("Value", self.value_input)

        code_page = QWidget()
        code_layout = QVBoxLayout(code_page)
        code_layout.setContentsMargins(2, 0, 2, 0)
        code_layout.addWidget(QLabel("Lua code"))
        self.code_input = make_code_box()
        self.code_input.setPlaceholderText("trigger.action.outText('Hello', 10)")
        self.code_input.setTabChangesFocus(False)
        code_layout.addWidget(self.code_input, 1)

        self.action_pages = QStackedWidget()
        self.action_pages.addWidget(flag_page)
        self.action_pages.addWidget(code_page)
        self.action_combo.currentIndexChanged.connect(self.action_pages.setCurrentIndex)
        outer.addWidget(self.action_pages, 1)

        self.command_error = make_label("", "error", wrap=True)
        self.command_save_button = make_button("Add command", self.submit_command, "primary")
        self.command_cancel_button = make_button("Cancel edit", self.cancel_command_edit)
        outer.addWidget(self.command_error)
        outer.addWidget(self.command_save_button)
        outer.addWidget(self.command_cancel_button)
        for field_widget in (self.command_name_input, self.flag_input, self.value_input):
            field_widget.returnPressed.connect(self.submit_command)
        return page

    def _build_tree_panel(self):
        panel, layout = make_panel()
        panel.setMinimumWidth(410)
        layout.addWidget(make_label("Menu structure", "panelTitle"))

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Item", "Key", "Details"])
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.Interactive)
        self.tree.header().setStretchLastSection(False)
        self.tree.setColumnWidth(2, 125)
        self.tree.setIndentation(16)
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit_selected())
        self.tree.currentItemChanged.connect(lambda *_: self.on_selection_changed())
        self.tree.setIconSize(QSize(16, 16))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.show_tree_menu)
        for shortcut, callback in (
            ("Del", self.delete_selected), ("Return", self.edit_selected),
            ("Alt+Up", lambda: self.move_selected(-1)), ("Alt+Down", lambda: self.move_selected(1)),
        ):
            action = QAction(self.tree)
            action.setShortcut(QKeySequence(shortcut))
            action.setShortcutContext(Qt.WidgetShortcut)
            action.triggered.connect(lambda _checked, run=callback: run())
            self.tree.addAction(action)

        self.empty_hint = make_label(
            "No menus yet.\nFill in the form on the left and press \"Add menu\".", "hint")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.tree_pages = QStackedWidget()
        self.tree_pages.addWidget(self.empty_hint)
        self.tree_pages.addWidget(self.tree)
        layout.addWidget(self.tree_pages, 1)

        self.warning_label = make_label("", "warning", wrap=True)
        layout.addWidget(self.warning_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.edit_button = make_button("Edit", self.edit_selected, tip="Edit the selected item (double-click)")
        self.up_button = make_button("Move up", lambda: self.move_selected(-1), tip="Alt+Up")
        self.down_button = make_button("Move down", lambda: self.move_selected(1), tip="Alt+Down")
        self.delete_button = make_button("Delete", self.delete_selected, "danger", "Del")
        for button in (self.edit_button, self.up_button, self.down_button):
            row.addWidget(button)
        row.addStretch()
        row.addWidget(self.delete_button)
        layout.addLayout(row)
        return panel

    def _build_lua_panel(self):
        panel, layout = make_panel()
        panel.setMinimumWidth(280)
        self.lua_output = make_code_box(read_only=True)
        self.preview = RadioPreview()
        self.output_tabs = SegmentedPages()
        self.output_tabs.addTab(self.preview, "In-game preview")
        self.output_tabs.addTab(self.lua_output, "Generated Lua")
        layout.addWidget(self.output_tabs, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.copy_button = make_button("Copy Lua", self.copy_lua, "primary")
        self.export_button = make_button("Export .lua file", self.export_lua, tip="Ctrl+E")
        row.addWidget(self.copy_button)
        row.addWidget(self.export_button)
        row.addStretch()
        layout.addLayout(row)
        return panel

    # ----- keeping the window in step with the project -----
    def notify(self, text):
        self.statusBar().showMessage(text, 8000)

    def set_clean(self):
        self.setWindowModified(False)
        name = os.path.basename(self.file_path or self.suggested_path) or "Untitled"
        self.setWindowTitle(f"{name}[*] - {APP_NAME} {APP_VERSION}")

    def changed(self, message, select=None):
        """Call after every change to the project."""
        self.setWindowModified(True)
        self.refresh(select)
        self.notify(message)

    def refresh(self, select=None):
        self.refresh_tree(select or self.selected_node())
        self.refresh_parent_lists()
        self.refresh_form_modes()
        self.lua_output.setPlainText(generate_lua(self.project))
        self.preview.set_project(self.project)
        warnings = find_warnings(self.project)
        self.warning_label.setText("\n".join(warnings))
        self.warning_label.setVisible(bool(warnings))
        has_menus = bool(self.project.root.children)
        self.tree_pages.setCurrentIndex(1 if has_menus else 0)
        self.copy_button.setEnabled(has_menus)
        self.export_button.setEnabled(has_menus)
        self.on_selection_changed()

    def refresh_tree(self, select):
        collapsed = set()

        def note_collapsed(item):
            for i in range(item.childCount()):
                child = item.child(i)
                if child.childCount() and not child.isExpanded():
                    collapsed.add(child.data(0, Qt.UserRole))
                note_collapsed(child)

        note_collapsed(self.tree.invisibleRootItem())
        self.tree.blockSignals(True)
        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        muted, amber = (QBrush(theme_color(c, self.dark)) for c in ("#5b6b7a", "#9a5b00"))
        selected_item = None

        def add_items(menu, parent_item):
            nonlocal selected_item
            for position, node in enumerate(menu.children, 1):
                item = QTreeWidgetItem(parent_item)
                item.setData(0, Qt.UserRole, node)
                item.setText(0, node.name)
                item.setToolTip(0, node.name)
                item.setForeground(2, muted)
                if menu is not self.project.root:
                    fits = position <= MAX_ENTRIES
                    item.setText(1, f"F{position}" if fits else "No key")
                    item.setForeground(1, muted if fits else amber)
                if isinstance(node, Menu):
                    item.setIcon(0, self.icons[self.project.top_menu(node).target])
                    item.setFont(0, bold)
                    details = node.menu_id
                    if menu is self.project.root:
                        who = f"Group {node.group}" if node.target == "group" else TARGET_LABELS[node.target]
                        details = f"{who}, {node.menu_id}"
                    add_items(node, item)
                    item.setExpanded(node not in collapsed)
                else:
                    item.setIcon(0, self.icons[node.action])
                    details = f"Flag {node.flag} = {node.value}" if node.action == "flag" else "Custom Lua"
                item.setText(2, details)
                item.setToolTip(2, details)
                if node is select:
                    selected_item = item

        add_items(self.project.root, self.tree.invisibleRootItem())
        self.tree.blockSignals(False)
        if selected_item is not None:
            self.tree.setCurrentItem(selected_item)
            self.tree.scrollToItem(selected_item)

    def refresh_parent_lists(self):
        """Refill both parent lists, keeping what was chosen if it still exists."""
        def fill(combo, menus, first, fallback):
            chosen = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            if first:
                combo.addItem(first, self.project.root)
            for menu in menus:
                combo.addItem(f"{menu.name} ({menu.menu_id})", menu)
            if not select_node(combo, chosen) and fallback is not None:
                select_node(combo, fallback)
            combo.blockSignals(False)

        editing = self.editing_menu
        # A menu being edited can't go inside itself, so leave its branch out.
        fill(self.menu_parent_combo, self.project.menus(skip=editing), "None (top level)",
             editing.parent if editing else None)
        fill(self.command_parent_combo, self.project.menus(), None,
             self.editing_command.parent if self.editing_command else None)
        self.update_target_fields()

    def refresh_form_modes(self):
        menu, command = self.editing_menu, self.editing_command
        self.menu_heading.setText(f"Editing: {menu.name}" if menu else "New menu")
        self.menu_save_button.setText("Update menu" if menu else "Add menu")
        self.menu_cancel_button.setVisible(menu is not None)
        self.command_heading.setText(f"Editing: {command.name}" if command else "New command")
        self.command_save_button.setText("Update command" if command else "Add command")
        self.command_cancel_button.setVisible(command is not None)
        for heading, editing in ((self.menu_heading, menu), (self.command_heading, command)):
            heading.setObjectName("editBanner" if editing else "panelTitle")
            heading.style().unpolish(heading)
            heading.style().polish(heading)
            heading.setMargin(8 if editing else 0)
        self.menu_error.hide()
        self.command_error.hide()

    def update_target_fields(self, *_):
        """Submenus show their top-level menu's target, greyed out."""
        parent = self.menu_parent_combo.currentData()
        is_top = parent is None or parent is self.project.root
        if not is_top:
            target = self.project.top_menu(parent).target
            self.target_combo.blockSignals(True)
            self.target_combo.setCurrentIndex(self.target_combo.findData(target))
            self.target_combo.blockSignals(False)
        self.target_combo.setEnabled(is_top)
        self.target_hint.setVisible(not is_top)
        show_group = is_top and self.target_combo.currentData() == "group"
        self.group_label.setVisible(show_group)
        self.group_input.setVisible(show_group)

    def selected_node(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def on_selection_changed(self):
        node = self.selected_node()
        self.edit_button.setEnabled(node is not None)
        self.delete_button.setEnabled(node is not None)
        self.up_button.setEnabled(node is not None and self.project.can_move(node, -1))
        self.down_button.setEnabled(node is not None and self.project.can_move(node, 1))
        # New commands go into the selected menu by default.
        if node is not None and self.editing_command is None:
            select_node(self.command_parent_combo, node if isinstance(node, Menu) else node.parent)

    # ----- menu form -----
    def show_error(self, label, text, focus=None):
        label.setText(text)
        label.show()
        if focus is not None:
            focus.setFocus()

    def submit_menu(self):
        name = self.menu_name_input.text().strip()
        menu_id = self.menu_id_input.text().strip()
        parent = self.menu_parent_combo.currentData()
        target = self.target_combo.currentData()
        group = self.group_input.text().strip() if target == "group" else ""
        if not name:
            return self.show_error(self.menu_error, "Enter a menu name.", self.menu_name_input)
        if not menu_id:
            return self.show_error(self.menu_error, "Enter a menu ID.", self.menu_id_input)
        problem = menu_id_problem(menu_id)
        if problem:
            return self.show_error(self.menu_error, f"{problem} Try {suggest_menu_id(menu_id)}.",
                                   self.menu_id_input)
        if self.project.id_in_use(menu_id, ignore=self.editing_menu):
            return self.show_error(self.menu_error, f"The ID '{menu_id}' is already used by another menu.",
                                   self.menu_id_input)
        if parent is not self.project.root:
            top = self.project.top_menu(parent)
            target, group = top.target, top.group
        elif target == "group" and not group:
            return self.show_error(self.menu_error, "Enter the group name.", self.group_input)

        menu, is_new = self.editing_menu, self.editing_menu is None
        if is_new:
            menu = Menu(menu_id, name, target, group)
            self.project.add(menu, parent)
        else:
            menu.menu_id, menu.name, menu.target, menu.group = menu_id, name, target, group
            self.project.reparent(menu, parent)
        self.editing_menu = None
        self.clear_menu_form()
        self.changed(f"Menu '{name}' {'added' if is_new else 'updated'}.", select=menu)
        self.menu_name_input.setFocus()

    def clear_menu_form(self):
        for widget in (self.menu_name_input, self.menu_id_input, self.group_input):
            widget.clear()
        self.target_combo.setCurrentIndex(0)
        self.menu_parent_combo.setCurrentIndex(0)

    def cancel_menu_edit(self):
        self.editing_menu = None
        self.clear_menu_form()
        self.refresh_parent_lists()
        self.refresh_form_modes()

    # ----- command form -----
    def submit_command(self):
        name = self.command_name_input.text().strip()
        parent = self.command_parent_combo.currentData()
        action = self.action_combo.currentData()
        if parent is None:
            return self.show_error(self.command_error, "Add a menu first. Commands go inside menus.")
        if not name:
            return self.show_error(self.command_error, "Enter a command name.", self.command_name_input)
        new = Command(name, action)
        if action == "flag":
            new.flag = self.flag_input.text().strip()
            value = self.value_input.text().strip()
            if not new.flag:
                return self.show_error(self.command_error, "Enter a flag.", self.flag_input)
            if not re.fullmatch(r"-?[0-9]+", value):
                return self.show_error(self.command_error, "The value must be a whole number.", self.value_input)
            new.value = int(value)
        else:
            new.code = self.code_input.toPlainText()
            if not new.code.strip():
                return self.show_error(self.command_error, "Enter some Lua code.", self.code_input)

        command, is_new = self.editing_command, self.editing_command is None
        if is_new:
            command = new
            self.project.add(command, parent)
        else:
            command.name, command.action = new.name, new.action
            command.flag, command.value, command.code = new.flag, new.value, new.code
            self.project.reparent(command, parent)
        self.editing_command = None
        self.clear_command_form()
        self.changed(f"Command '{name}' {'added' if is_new else 'updated'}.", select=command)
        self.command_name_input.setFocus()

    def clear_command_form(self):
        for widget in (self.command_name_input, self.flag_input, self.value_input, self.code_input):
            widget.clear()

    def cancel_command_edit(self):
        self.editing_command = None
        self.clear_command_form()
        self.refresh_form_modes()

    # ----- actions on the selected item -----
    def edit_selected(self):
        node = self.selected_node()
        if isinstance(node, Menu):
            self.editing_menu = node
            self.tabs.setCurrentIndex(0)
            self.refresh_parent_lists()
            self.menu_name_input.setText(node.name)
            self.menu_id_input.setText(node.menu_id)
            self.group_input.setText(node.group)
            self.target_combo.setCurrentIndex(self.target_combo.findData(node.target))
            select_node(self.menu_parent_combo, node.parent)
            self.update_target_fields()
            self.menu_name_input.setFocus()
        elif isinstance(node, Command):
            self.editing_command = node
            self.tabs.setCurrentIndex(1)
            self.command_name_input.setText(node.name)
            select_node(self.command_parent_combo, node.parent)
            self.action_combo.setCurrentIndex(self.action_combo.findData(node.action))
            self.flag_input.setText(node.flag)
            self.value_input.setText(str(node.value) if node.action == "flag" else "")
            self.code_input.setPlainText(node.code)
            self.command_name_input.setFocus()
        self.refresh_form_modes()

    def show_tree_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None:
            return
        self.tree.setCurrentItem(item)
        self.build_tree_menu().exec_(self.tree.viewport().mapToGlobal(position))

    def build_tree_menu(self):
        node = self.selected_node()
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.addAction("Edit", self.edit_selected)
        if isinstance(node, Menu):
            menu.addAction("Add command here", lambda: self.start_command_in(node))
            menu.addAction("Add submenu here", lambda: self.start_menu_in(node))
        menu.addSeparator()
        up = menu.addAction("Move up", lambda: self.move_selected(-1))
        down = menu.addAction("Move down", lambda: self.move_selected(1))
        up.setEnabled(self.project.can_move(node, -1))
        down.setEnabled(self.project.can_move(node, 1))
        menu.addSeparator()
        menu.addAction("Delete", self.delete_selected)
        return menu

    def start_command_in(self, menu):
        if self.editing_command is not None:
            self.cancel_command_edit()
        self.tabs.setCurrentIndex(1)
        select_node(self.command_parent_combo, menu)
        self.command_name_input.setFocus()

    def start_menu_in(self, menu):
        if self.editing_menu is not None:
            self.cancel_menu_edit()
        self.tabs.setCurrentIndex(0)
        select_node(self.menu_parent_combo, menu)
        self.menu_name_input.setFocus()

    def move_selected(self, step):
        node = self.selected_node()
        if node is not None and self.project.can_move(node, step):
            self.project.move(node, step)
            self.changed(f"'{node.name}' moved {'up' if step < 0 else 'down'}.", select=node)

    def delete_selected(self):
        node = self.selected_node()
        if node is None:
            return
        question = f"Delete '{node.name}'?"
        if isinstance(node, Menu) and node.children:
            question = f"Delete '{node.name}' and everything inside it?"
        if QMessageBox.question(self, "Delete", question, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        if is_inside(self.editing_menu, node):
            self.cancel_menu_edit()
        if is_inside(self.editing_command, node):
            self.cancel_command_edit()
        parent = node.parent
        self.project.remove(node)
        self.changed(f"'{node.name}' deleted.", select=parent)

    # ----- files -----
    def confirm_discard(self):
        """Offer to save unsaved changes. Returns False if the user cancels."""
        if not self.isWindowModified():
            return True
        answer = QMessageBox.question(
            self, "Unsaved changes", "Save your changes first?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if answer == QMessageBox.Save:
            return self.save_project()
        return answer == QMessageBox.Discard

    def load_into_window(self, project, path, suggested=""):
        self.project = project
        self.file_path, self.suggested_path = path, suggested
        self.editing_menu = self.editing_command = None
        self.refresh_parent_lists()  # drop references to the old project first
        self.clear_menu_form()
        self.clear_command_form()
        self.tree.clear()
        self.refresh()
        self.set_clean()

    def new_project(self):
        if self.confirm_discard():
            self.load_into_window(Project(), None)
            self.tabs.setCurrentIndex(0)
            self.notify("Started a new menu.")

    def open_project(self):
        if not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open menu", "", "Menu files (*.json);;All files (*)")
        if path:
            self.open_path(path)

    def open_path(self, path):
        try:
            with open(path, "r", encoding="utf-8-sig") as file:
                project, notes, is_old = project_from_data(json.load(file))
        except (OSError, ValueError, RecursionError) as error:
            QMessageBox.critical(self, "Couldn't open the file", str(error))
            return
        if is_old:
            # Don't overwrite a v2.0 file by accident: "Save" will ask for a name.
            self.load_into_window(project, None, os.path.splitext(path)[0] + f"_v{APP_VERSION}.json")
        else:
            self.load_into_window(project, path)
        self.notify(f"Opened {os.path.basename(path)}.")
        if notes:
            self.setWindowModified(True)
            box = QMessageBox(QMessageBox.Information, "Menu opened with changes",
                              "Some items were adjusted. Your original file hasn't been changed.",
                              QMessageBox.Ok, self)
            box.setInformativeText("\n".join(notes[:12]))
            if len(notes) > 12:
                box.setDetailedText("\n".join(notes))
            box.exec_()

    def save_project(self):
        return self.write_project(self.file_path) if self.file_path else self.save_project_as()

    def save_project_as(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Save menu", self.file_path or self.suggested_path or "menu.json",
            "Menu files (*.json);;All files (*)")
        return self.write_project(path) if path else False

    def write_project(self, path):
        text = json.dumps(project_to_data(self.project), indent=4, ensure_ascii=False)
        if not self.write_text(path, text):
            return False
        self.file_path = path
        self.set_clean()
        self.notify(f"Saved {os.path.basename(path)}.")
        return True

    def write_text(self, path, text):
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(text)
            return True
        except OSError as error:
            QMessageBox.critical(self, "Couldn't save the file", str(error))
            return False

    def copy_lua(self):
        QApplication.clipboard().setText(generate_lua(self.project))
        self.notify("Lua copied to the clipboard.")

    def export_lua(self):
        if not self.project.root.children:
            self.notify("Nothing to export yet. Add a menu first.")
            return
        base = os.path.splitext(self.file_path or self.suggested_path or "menu")[0]
        path, _ = QFileDialog.getSaveFileName(self, "Export Lua", base + ".lua",
                                              "Lua files (*.lua);;All files (*)")
        if path and self.write_text(path, generate_lua(self.project)):
            self.notify(f"Exported {os.path.basename(path)}.")

    def closeEvent(self, event):
        if self.confirm_discard():
            self.settings.setValue("geometry", self.saveGeometry())
            self.settings.setValue("splitter", self.splitter.saveState())
            event.accept()
        else:
            event.ignore()


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()