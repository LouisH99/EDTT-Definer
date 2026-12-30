from __future__ import annotations

import re
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QFont,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .conversion import (
    RaceVehicle,
    VehicleConversionPlan,
    apply_vehicle_conversion,
    build_vehicle_conversion,
    conversion_preview,
)
from .course_view import CourseViewPanel
from .edsm import EdsmRadiusClient
from .geometry import calculate_gate, great_circle_distance_m, spherical_midpoint
from .help_text import HELP_TEXT, PLAYER_STATE_ITEM_HELP, set_help, set_help_text
from .live import (
    LiveFileWatcher,
    LiveLocationReader,
    LiveResult,
    LiveState,
    LocationSnapshot,
)
from .model import (
    EntryKind,
    EventDocument,
    Position,
    SectionNode,
    SectionType,
    Stage,
)
from .parser import _entry_from_line, load_document
from .project import (
    AltitudeMode,
    ProjectData,
    StageMetadata,
    apply_maximum_altitude,
    decimal_value,
    inferred_altitude_mode,
    inferred_maximum_altitude,
    format_saved_at,
    load_project,
    project_from_document,
    save_project,
    save_project_export,
    serialize_project_export,
)
from .radius import BodyRadiusCache, normalize_name
from .theme import ThemeMode, apply_theme, semantic_color
from .trace import (
    TraceRecorder,
    TraceState,
    load_trace_csv,
    load_trace_json,
    save_trace_csv,
    save_trace_json,
)
from .updates import GitHubUpdateClient, ReleaseInfo, is_newer_release
from .validator import (
    KNOWN_FIELDS,
    Severity,
    StartVehicleMismatch,
    ValidationIssue,
    has_errors,
    start_vehicle_mismatch,
    validate_project,
)
from .widgets import CollapsibleSection, DelayedTooltipFilter, WheelSafeComboBox


APP_NAME = "EDTT Definer"
SETTINGS_APP_NAME = "Elite Dangerous Time Trial Creator"
_version_parts = __version__.removesuffix(".dev0").split(".")
if __version__.endswith(".dev0"):
    DISPLAY_VERSION = f"{'.'.join(_version_parts)}-dev"
else:
    DISPLAY_VERSION = ".".join(_version_parts)
APP_DISPLAY_NAME = f"{APP_NAME} v{DISPLAY_VERSION}"
PLAYER_STATES = [
    "Ship", "ShipFlyingStart", "ShipPass", "FighterFlyingStart", "Fighter", "SRV", "OnFoot",
]
START_PLAYER_STATES = ["Ship", "ShipFlyingStart", "FighterFlyingStart", "SRV", "OnFoot"]
ROUTE_PLAYER_STATES = ["Ship", "ShipPass", "Fighter", "SRV", "OnFoot"]

REPOSITORY_URL = "https://github.com/LouisH99/EDTT-Definer"
ISSUES_URL = f"{REPOSITORY_URL}/issues"
RELEASES_URL = f"{REPOSITORY_URL}/releases"
NAV_DIVIDER_ROLE = int(Qt.ItemDataRole.UserRole) + 1
NAV_TARGET_ROLE = int(Qt.ItemDataRole.UserRole) + 2
NAV_SECTION_OWNER_ROLE = int(Qt.ItemDataRole.UserRole) + 3
VALIDATION_GROUP_ROLE = int(Qt.ItemDataRole.UserRole) + 10
VALIDATION_GROUP_KEY_ROLE = int(Qt.ItemDataRole.UserRole) + 11


def _editable_combo(values: list[str]) -> QComboBox:
    combo = WheelSafeComboBox()
    combo.setEditable(True)
    combo.addItems(values)
    return combo


class SimpleListEditor(QWidget):
    changed = Signal()

    def __init__(self, placeholder: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        add = QPushButton("Add / update")
        remove = QPushButton("Remove")
        add.clicked.connect(self._add_or_update)
        remove.clicked.connect(self._remove)
        self.edit.returnPressed.connect(self._add_or_update)
        self.list.currentItemChanged.connect(self._selected)
        row = QHBoxLayout()
        row.addWidget(self.edit, 1)
        row.addWidget(add)
        row.addWidget(remove)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list)
        layout.addLayout(row)
        set_help(self, "restrictions")
        set_help(self.list, "restrictions")
        set_help(self.edit, "restrictions")
        set_help(add, "list_add")
        set_help(remove, "list_remove")

    def values(self) -> list[str]:
        return [self.list.item(index).text() for index in range(self.list.count())]

    def set_values(self, values: list[str]) -> None:
        blocker = QSignalBlocker(self.list)
        self.list.clear()
        self.list.addItems(values)
        del blocker
        self.edit.clear()

    def _selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current:
            self.edit.setText(current.text())

    def _add_or_update(self) -> None:
        value = self.edit.text().strip()
        if not value:
            return
        item = self.list.currentItem()
        if item:
            item.setText(value)
        else:
            self.list.addItem(value)
        self.list.clearSelection()
        self.edit.clear()
        self.changed.emit()

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)
            self.edit.clear()
            self.changed.emit()


class InstructionEditor(QWidget):
    changed = Signal()

    TERSE_PREFIX = "Terse:"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.edit = QPlainTextEdit()
        self.edit.setMinimumHeight(110)
        self.edit.setPlaceholderText(
            "One instruction per line. Prefix a line with Terse: for EDCoPilot's shorter speech mode."
        )
        self.terse_button = QPushButton("Insert Terse:")
        self.terse_button.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(self.terse_button)
        controls.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(controls)
        layout.addWidget(self.edit)
        self.edit.textChanged.connect(self.changed)
        self.terse_button.clicked.connect(self._insert_terse)
        set_help(self, "instructions")
        set_help(self.edit, "instructions")
        set_help(self.terse_button, "terse")

    def values(self) -> list[str]:
        return [
            line
            for line in self.edit.toPlainText().splitlines()
            if line.strip()
        ]

    def set_values(self, values: list[str]) -> None:
        blocker = QSignalBlocker(self.edit)
        self.edit.setPlainText("\n".join(values))
        del blocker

    def _insert_terse(self) -> None:
        cursor = self.edit.textCursor()
        document = self.edit.document()
        prefix_length = len(self.TERSE_PREFIX)

        if not cursor.hasSelection():
            block = cursor.block()
            if block.text().strip():
                if block.text().lstrip().startswith(self.TERSE_PREFIX):
                    self.edit.setFocus()
                    return
                insertion_position = block.position()
                original_position = cursor.position()
                edit_cursor = QTextCursor(document)
                edit_cursor.beginEditBlock()
                edit_cursor.setPosition(insertion_position)
                edit_cursor.insertText(self.TERSE_PREFIX)
                edit_cursor.endEditBlock()
                cursor.setPosition(original_position + prefix_length)
                self.edit.setTextCursor(cursor)
            else:
                cursor.insertText(self.TERSE_PREFIX)
                self.edit.setTextCursor(cursor)
            self.edit.setFocus()
            return

        selection_start = cursor.selectionStart()
        selection_end = cursor.selectionEnd()
        block = document.findBlock(selection_start)
        final_block = document.findBlock(max(selection_start, selection_end - 1))
        insertion_positions: list[int] = []
        while block.isValid():
            text = block.text()
            if text.strip() and not text.lstrip().startswith(self.TERSE_PREFIX):
                insertion_positions.append(block.position())
            if block == final_block:
                break
            block = block.next()

        if insertion_positions:
            edit_cursor = QTextCursor(document)
            edit_cursor.beginEditBlock()
            for position in reversed(insertion_positions):
                edit_cursor.setPosition(position)
                edit_cursor.insertText(self.TERSE_PREFIX)
            edit_cursor.endEditBlock()

            adjusted_start = selection_start + prefix_length * sum(
                position <= selection_start for position in insertion_positions
            )
            adjusted_end = selection_end + prefix_length * sum(
                position < selection_end for position in insertion_positions
            )
            cursor.setPosition(adjusted_start)
            cursor.setPosition(adjusted_end, QTextCursor.MoveMode.KeepAnchor)
            self.edit.setTextCursor(cursor)
        self.edit.setFocus()


class ConditionEditor(QWidget):
    changed = Signal()

    PARAMETERLESS = {
        "OnlyStateMaxAltitudeOnMiss",
        "NoAltitudeSpikeFilter",
        "NoCrossWaypointInstruction",
        "HandBrakeOn",
        "Salute",
        "InsideBuilding",
        "OnBuilding",
    }

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.list = QListWidget()
        self.kind = WheelSafeComboBox()
        self.kind.addItems([
            "Custom", "DirectionLimit", "HeadingLimit", "SupercruiseDestinationDrop",
            *sorted(self.PARAMETERLESS),
        ])
        self.value = QLineEdit()
        self.value.setPlaceholderText("Condition value")
        add = QPushButton("Add / update")
        remove = QPushButton("Remove")
        self.kind.currentTextChanged.connect(self._kind_changed)
        self.list.currentItemChanged.connect(self._selected)
        add.clicked.connect(self._add_or_update)
        remove.clicked.connect(self._remove)
        row = QHBoxLayout()
        row.addWidget(self.kind)
        row.addWidget(self.value, 1)
        row.addWidget(add)
        row.addWidget(remove)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list)
        layout.addLayout(row)
        self._kind_changed("Custom")
        set_help(self, "conditions")
        set_help(self.list, "conditions")
        set_help(self.kind, "conditions")
        set_help(self.value, "condition_value")
        set_help(add, "list_add")
        set_help(remove, "list_remove")

    def values(self) -> list[str]:
        return [self.list.item(index).text() for index in range(self.list.count())]

    def set_values(self, values: list[str]) -> None:
        self.list.clear()
        self.list.addItems(values)
        self.value.clear()
        self.kind.setCurrentText("Custom")

    def _kind_changed(self, kind: str) -> None:
        self.value.setEnabled(kind not in self.PARAMETERLESS)
        placeholders = {
            "DirectionLimit": "Example: (90,180)",
            "HeadingLimit": "Example: (90,180)",
            "SupercruiseDestinationDrop": "Journal type:description",
            "Custom": "Complete condition value",
        }
        self.value.setPlaceholderText(placeholders.get(kind, "No value required"))

    def _selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if not current:
            return
        condition = current.text()
        if condition in self.PARAMETERLESS:
            self.kind.setCurrentText(condition)
            self.value.clear()
            return
        for prefix in ("DirectionLimit", "HeadingLimit", "SupercruiseDestinationDrop"):
            marker = f"{prefix}=" if prefix in {"DirectionLimit", "HeadingLimit"} else f"{prefix}:"
            if condition.startswith(marker):
                self.kind.setCurrentText(prefix)
                self.value.setText(condition[len(marker):])
                return
        self.kind.setCurrentText("Custom")
        self.value.setText(condition)

    def _condition_value(self) -> str:
        kind = self.kind.currentText()
        value = self.value.text().strip()
        if kind in self.PARAMETERLESS:
            return kind
        if kind in {"DirectionLimit", "HeadingLimit"}:
            return f"{kind}={value}" if value else ""
        if kind == "SupercruiseDestinationDrop":
            return f"{kind}:{value}" if value else ""
        return value

    def _add_or_update(self) -> None:
        condition = self._condition_value()
        if not condition:
            return
        item = self.list.currentItem()
        if item:
            item.setText(condition)
        else:
            self.list.addItem(condition)
        self.list.clearSelection()
        self.value.clear()
        self.kind.setCurrentText("Custom")
        self.changed.emit()

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)
            self.changed.emit()


class AdvancedEditor(QWidget):
    changed = Signal()
    count_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.section: SectionNode | None = None
        self.known: set[str] = set()
        self.entries: list = []
        self.list = QListWidget()
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Raw line or FutureField=value")
        update = QPushButton("Add / update")
        remove = QPushButton("Remove")
        self.list.currentItemChanged.connect(self._selected)
        update.clicked.connect(self._update)
        remove.clicked.connect(self._remove)
        row = QHBoxLayout()
        row.addWidget(self.edit, 1)
        row.addWidget(update)
        row.addWidget(remove)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list)
        layout.addLayout(row)
        set_help(self, "advanced")
        set_help(self.list, "advanced")
        set_help(self.edit, "advanced")
        set_help(update, "list_add")
        set_help(remove, "list_remove")

    def set_section(self, section: SectionNode, known: set[str]) -> None:
        self.section = section
        self.known = known
        self._reload()

    def _reload(self) -> None:
        self.entries = []
        self.list.clear()
        if self.section is None:
            return
        for entry in self.section.entries:
            unknown_key = entry.kind is EntryKind.KEY_VALUE and entry.key and entry.key.casefold() not in self.known
            if entry.kind is EntryKind.RAW or unknown_key:
                self.entries.append(entry)
                self.list.addItem(entry.raw)
        self.count_changed.emit(len(self.entries))

    def _selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current:
            self.edit.setText(current.text())

    def _update(self) -> None:
        if self.section is None:
            return
        raw = self.edit.text()
        if not raw.strip():
            return
        row = self.list.currentRow()
        replacement = _entry_from_line(raw)
        if row >= 0:
            old = self.entries[row]
            index = self.section.entries.index(old)
            self.section.entries[index] = replacement
        else:
            self.section.entries.append(replacement)
        self.edit.clear()
        self._reload()
        self.changed.emit()

    def _remove(self) -> None:
        if self.section is None:
            return
        row = self.list.currentRow()
        if row >= 0:
            self.section.entries.remove(self.entries[row])
            self._reload()
            self.changed.emit()


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setMinimumWidth(520)

        title = QLabel(APP_DISPLAY_NAME)
        title.setObjectName("sectionTitle")
        description = QLabel(
            "Create, edit, validate, and export EDCoPilot time-trial definitions.<br>"
            "This is an independent community tool for Elite Dangerous and EDCoPilot."
        )
        description.setWordWrap(True)

        links = QLabel(
            f'<a href="{REPOSITORY_URL}">GitHub repository</a> &nbsp;•&nbsp; '
            f'<a href="{ISSUES_URL}">Report a bug or request a feature</a><br>'
            f'<a href="{RELEASES_URL}">Releases</a> &nbsp;•&nbsp; '
            '<a href="https://www.edsm.net/">EDSM</a> &nbsp;•&nbsp; '
            f'<a href="{REPOSITORY_URL}/blob/main/THIRD_PARTY_NOTICES.md">Third-party notices</a>'
        )
        links.setObjectName("aboutLinks")
        links.setOpenExternalLinks(True)
        links.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)

        disclosure = QLabel(
            "Licensed under the MIT License.\n\n"
            "Course-view presentation is inspired by RaceViz and adapted with the author's explicit "
            "permission; see THIRD_PARTY_NOTICES.md.\n\n"
            "Network disclosure: automatic update checks contact the public GitHub Releases API and can be "
            "disabled from the Help menu. EDSM is contacted only after permission is given.\n\n"
            "AI development disclosure: This project was “vibe-coded” with OpenAI Codex. "
            "The project owner directed the requirements, supplied examples, tested the application, "
            "and made the release decisions; Codex generated and revised most of the code, tests, "
            "and documentation."
        )
        disclosure.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.clicked.connect(self.close)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(description)
        layout.addSpacing(8)
        layout.addWidget(links)
        layout.addSpacing(8)
        layout.addWidget(disclosure)
        layout.addWidget(buttons)


class DetachedCourseWindow(QDialog):
    dock_requested = Signal()
    fit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("EDTT Definer — Course view")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1000, 700)
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        # Window managers can deliver the maximized resize after the window is shown.
        self._fit_timer.setInterval(100)
        self._fit_timer.timeout.connect(self.fit_requested)

    def fit_after_resize(self) -> None:
        self._fit_timer.start()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._fit_timer.isActive():
            self._fit_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._fit_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.dock_requested.emit()
        event.ignore()


class RaceConversionDialog(QDialog):
    def __init__(self, document: EventDocument, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document = document
        self.setWindowTitle("Convert whole race")
        self.setMinimumSize(620, 430)

        heading = QLabel("Convert the race vehicle")
        heading.setObjectName("sectionTitle")
        description = QLabel(
            "This changes RaceType plus PlayerState in Start, every Waypoint, and End. "
            "Review every change before applying it."
        )
        description.setWordWrap(True)

        self.target = WheelSafeComboBox()
        for vehicle in RaceVehicle:
            self.target.addItem(vehicle.label, vehicle.value)
        event = document.event_info
        current_race_type = event.get("RaceType") if event else ""
        current_index = self.target.findData(current_race_type)
        if current_index >= 0:
            self.target.setCurrentIndex(current_index)
        set_help(self.target, "convert_race")

        target_form = QFormLayout()
        target_form.addRow("Target vehicle", self.target)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("Consolas", 9))
        self.preview.setAccessibleName("Vehicle conversion preview")

        note = QLabel(
            "Positions, instructions, conditions, restrictions, altitude rules, waypoint names, "
            "advanced entries, and Maximum ship size are not changed. Review vehicle-specific "
            "conditions and Maximum ship size after conversion."
        )
        note.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self.apply_button.setText("Apply conversion")
        self.apply_button.setDefault(False)
        self.apply_button.setAutoDefault(False)
        self.cancel_button.setDefault(True)
        self.cancel_button.setAutoDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(description)
        layout.addLayout(target_form)
        layout.addWidget(QLabel("Changes to be made:"))
        layout.addWidget(self.preview, 1)
        layout.addWidget(note)
        layout.addWidget(buttons)

        self.target.currentIndexChanged.connect(self._refresh_preview)
        self._refresh_preview()

    def conversion_plan(self) -> VehicleConversionPlan:
        return build_vehicle_conversion(
            self.document,
            RaceVehicle(str(self.target.currentData())),
        )

    def _refresh_preview(self, *_args) -> None:
        plan = self.conversion_plan()
        self.preview.setPlainText(conversion_preview(plan))
        self.apply_button.setEnabled(bool(plan.changes))


class EventInfoForm(QWidget):
    changed = Signal()
    convert_race_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.section: SectionNode | None = None
        self.loading = False
        title = QLabel("Event information")
        title.setObjectName("sectionTitle")
        self.event_ref = QLineEdit()
        self.event_state = _editable_combo(["AUTHOR", "ALPHA", "PROD", "DELETE"])
        self.name = QLineEdit()
        self.short_desc = QTextEdit()
        self.short_desc.setMaximumHeight(80)
        self.max_ship_size = _editable_combo(["N/A", "S", "M", "L"])
        self.game_type = _editable_combo(["BOTH", "ODYSSEY", "HORIZONS"])
        self.game_type.setCurrentText("ODYSSEY")
        self.race_type = _editable_combo(["SHIP", "SRV", "FIGHTER", "ONFOOT"])
        self.convert_race_button = QPushButton("Convert whole race…")
        self.convert_race_button.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.time_penalty = QLineEdit()
        self.max_penalties = QLineEdit()
        self.pause_resume = QCheckBox("Allow PauseResume")
        self.restrictions = SimpleListEditor("Restriction, e.g. NoHullRepair")
        self.restrictions.setMinimumHeight(130)
        self.advanced = AdvancedEditor()
        self.advanced_section = CollapsibleSection(
            "Advanced / unrecognized entries", expanded=False
        )
        self.advanced_section.add_widget(self.advanced)
        self.advanced.count_changed.connect(self.advanced_section.set_item_count)

        form = QFormLayout()
        form.addRow("Event reference*", self.event_ref)
        form.addRow("State*", self.event_state)
        form.addRow("Name*", self.name)
        form.addRow("Short description*", self.short_desc)
        form.addRow("Maximum ship size", self.max_ship_size)
        form.addRow("Game type*", self.game_type)
        race_type_editor = QWidget()
        race_type_layout = QHBoxLayout(race_type_editor)
        race_type_layout.setContentsMargins(0, 0, 0, 0)
        race_type_layout.addWidget(self.race_type, 1)
        race_type_layout.addWidget(self.convert_race_button)
        form.addRow("Race type*", race_type_editor)
        form.addRow("Time penalty", self.time_penalty)
        form.addRow("Maximum penalties", self.max_penalties)
        form.addRow("Event condition", self.pause_resume)
        restrictions_group = QGroupBox("Restrictions")
        restrictions_layout = QVBoxLayout(restrictions_group)
        restrictions_layout.addWidget(self.restrictions)
        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addLayout(form)
        layout.addWidget(restrictions_group)
        layout.addWidget(self.advanced_section)
        layout.addStretch(1)

        for widget in (self.event_ref, self.name, self.time_penalty, self.max_penalties):
            widget.textChanged.connect(self._emit_changed)
        for combo in (self.event_state, self.max_ship_size, self.game_type, self.race_type):
            combo.currentTextChanged.connect(self._emit_changed)
        self.short_desc.textChanged.connect(self._emit_changed)
        self.pause_resume.toggled.connect(self._emit_changed)
        self.restrictions.changed.connect(self._emit_changed)
        self.advanced.changed.connect(self._emit_changed)
        self.convert_race_button.clicked.connect(self.convert_race_requested)

        for widget, help_key in (
            (self.event_ref, "event_ref"),
            (self.event_state, "event_state"),
            (self.name, "event_name"),
            (self.short_desc, "short_desc"),
            (self.max_ship_size, "max_ship_size"),
            (self.game_type, "game_type"),
            (self.race_type, "race_type"),
            (self.convert_race_button, "convert_race"),
            (self.time_penalty, "time_penalty"),
            (self.max_penalties, "max_penalties"),
            (self.pause_resume, "pause_resume"),
            (self.restrictions, "restrictions"),
            (self.advanced, "advanced"),
        ):
            set_help(widget, help_key)

    def set_section(self, section: SectionNode) -> None:
        self.loading = True
        self.section = section
        self.event_ref.setText(section.value("EventRef"))
        self.event_state.setCurrentText(section.value("EventState"))
        self.name.setText(section.value("Name"))
        self.short_desc.setPlainText(section.value("ShortDesc"))
        self.max_ship_size.setCurrentText(section.value("MaxShipSize"))
        self.game_type.setCurrentText(section.value("GameType"))
        self.race_type.setCurrentText(section.value("RaceType"))
        self.time_penalty.setText(section.value("TimePenalty"))
        self.max_penalties.setText(section.value("MaxPenalties"))
        self.pause_resume.setChecked("PauseResume" in section.values("Condition"))
        self.restrictions.set_values(section.values("Restriction"))
        self.advanced.set_section(section, KNOWN_FIELDS["eventinfo"])
        self.loading = False

    def apply(self) -> None:
        if self.section is None:
            return
        values = {
            "EventRef": self.event_ref.text(),
            "EventState": self.event_state.currentText(),
            "Name": self.name.text(),
            "ShortDesc": self.short_desc.toPlainText().replace("\n", " "),
            "MaxShipSize": self.max_ship_size.currentText(),
            "GameType": self.game_type.currentText(),
            "RaceType": self.race_type.currentText(),
            "TimePenalty": self.time_penalty.text(),
            "MaxPenalties": self.max_penalties.text(),
        }
        for key, value in values.items():
            self.section.set_value(key, value)
        self.section.set_values("Restriction", self.restrictions.values())
        other_conditions = [value for value in self.section.values("Condition") if value != "PauseResume"]
        if self.pause_resume.isChecked():
            other_conditions.append("PauseResume")
        self.section.set_values("Condition", other_conditions)

    def _emit_changed(self, *_args) -> None:
        if not self.loading:
            self.apply()
            self.changed.emit()


class StageForm(QWidget):
    changed = Signal()
    metadata_changed = Signal()
    capture_a_requested = Signal()
    capture_b_requested = Signal()
    calculate_gate_requested = Signal()
    convert_gate_requested = Signal()
    gate_parameters_changed = Signal()
    find_radius_requested = Signal()
    body_radius_manually_edited = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.section: SectionNode | None = None
        self.metadata = StageMetadata()
        self.loading = False
        self.position_touched = False
        self.title = QLabel("Stage")
        self.title.setObjectName("sectionTitle")
        self.waypoint_name = QLineEdit()
        self.waypoint_name.setPlaceholderText("Optional stage alias used by EDTT Definer")
        self.player_state = _editable_combo(PLAYER_STATES)
        self.system = QLineEdit()
        self.body = QLineEdit()
        self.body_radius = QLineEdit()
        self.find_radius_button = QPushButton("Find radius")
        self.body_radius_source = QLabel("Source: —")
        self.body_radius_source.setWordWrap(True)
        self.station = QLineEdit()
        self.position_mode = WheelSafeComboBox()
        self.position_mode.addItems(["Point", "Gate"])
        self.lat_a = QLineEdit()
        self.lon_a = QLineEdit()
        self.lat_b = QLineEdit()
        self.lon_b = QLineEdit()
        self.gate_width = QLineEdit("2000")
        self.gate_forward_offset = QLineEdit("0")
        self.proximity = QLineEdit()
        self.altitude = QLineEdit()
        self.altitude_proximity = QLineEdit()
        self.altitude_mode = WheelSafeComboBox()
        self.altitude_mode.addItem("No altitude restriction", AltitudeMode.NONE.value)
        self.altitude_mode.addItem("Maximum height", AltitudeMode.MAXIMUM.value)
        self.altitude_mode.addItem("Target altitude ± tolerance", AltitudeMode.TARGET.value)
        self.maximum_altitude = QLineEdit()
        self.maximum_altitude.setPlaceholderText("Maximum height above the surface")
        self.altitude_locked = QCheckBox("Lock altitude during live capture")
        self.altitude_locked.setChecked(True)
        self.start_orientation_instructions = InstructionEditor()
        self.start_instructions = InstructionEditor()
        self.next_instructions = InstructionEditor()
        self.end_instructions = InstructionEditor()
        # Kept as an alias for callers written against the original form.
        self.instructions = self.next_instructions
        self.enter_system_instruction = QTextEdit()
        self.enter_system_instruction.setMaximumHeight(70)
        self.approach_body_instruction = QTextEdit()
        self.approach_body_instruction.setMaximumHeight(70)
        self.last_leg_message = QTextEdit()
        self.last_leg_message.setMaximumHeight(70)
        self.max_speed = QLineEdit()
        self.max_speed_warning_distance = QLineEdit()
        self.max_speed_warning_instruction = QTextEdit()
        self.max_speed_warning_instruction.setMaximumHeight(70)
        self.max_speed_exceeded_instruction = QTextEdit()
        self.max_speed_exceeded_instruction.setMaximumHeight(70)
        self.max_speed_warning_trigger = QLineEdit()
        self.conditions = ConditionEditor()
        self.advanced = AdvancedEditor()

        self.capture_a_button = QPushButton("Capture A")
        self.capture_b_button = QPushButton("Capture B")
        self.calculate_gate_button = QPushButton("Create gate from live heading")
        self.convert_gate_button = QPushButton("Gate → center point")
        self.convert_gate_button.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.capture_a_button.clicked.connect(self.capture_a_requested)
        self.capture_b_button.clicked.connect(self.capture_b_requested)
        self.calculate_gate_button.clicked.connect(self.calculate_gate_requested)
        self.convert_gate_button.clicked.connect(self.convert_gate_requested)
        self.position_box = QGroupBox("Position")
        position_grid = QGridLayout(self.position_box)
        position_grid.addWidget(QLabel("Mode"), 0, 0)
        position_grid.addWidget(self.position_mode, 0, 1)
        position_grid.addWidget(
            self.convert_gate_button,
            0,
            3,
            1,
            2,
            Qt.AlignmentFlag.AlignRight,
        )
        position_grid.addWidget(QLabel("Latitude A"), 1, 0)
        position_grid.addWidget(self.lat_a, 1, 1)
        position_grid.addWidget(QLabel("Longitude A"), 1, 2)
        position_grid.addWidget(self.lon_a, 1, 3)
        position_grid.addWidget(self.capture_a_button, 1, 4)
        position_grid.addWidget(QLabel("Latitude B"), 2, 0)
        position_grid.addWidget(self.lat_b, 2, 1)
        position_grid.addWidget(QLabel("Longitude B"), 2, 2)
        position_grid.addWidget(self.lon_b, 2, 3)
        position_grid.addWidget(self.capture_b_button, 2, 4)
        position_grid.addWidget(QLabel("Gate width (m)"), 3, 0)
        position_grid.addWidget(self.gate_width, 3, 1)
        position_grid.addWidget(QLabel("Distance ahead (m)"), 3, 2)
        position_grid.addWidget(self.gate_forward_offset, 3, 3)
        position_grid.addWidget(self.calculate_gate_button, 3, 4)
        self.gate_distance_label = QLabel("Measured A–B distance: —")
        self.gate_distance_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        position_grid.addWidget(self.gate_distance_label, 4, 0, 1, 5)

        form = QFormLayout()
        self.waypoint_name_label = QLabel("Stage name (editor only)")
        form.addRow(self.waypoint_name_label, self.waypoint_name)
        form.addRow("Player state*", self.player_state)
        form.addRow("System", self.system)
        form.addRow("Body", self.body)
        radius_editor = QWidget()
        radius_editor_layout = QVBoxLayout(radius_editor)
        radius_editor_layout.setContentsMargins(0, 0, 0, 0)
        radius_row = QHBoxLayout()
        radius_row.setContentsMargins(0, 0, 0, 0)
        radius_row.addWidget(self.body_radius, 1)
        radius_row.addWidget(self.find_radius_button)
        radius_editor_layout.addLayout(radius_row)
        radius_editor_layout.addWidget(self.body_radius_source)
        form.addRow("Body radius (km)", radius_editor)
        form.addRow("Station", self.station)
        form.addRow("Proximity (m)", self.proximity)
        self.altitude_box = QGroupBox("Altitude rule")
        altitude_form = QFormLayout(self.altitude_box)
        altitude_form.addRow("Mode", self.altitude_mode)
        self.maximum_altitude_label = QLabel("Maximum height (m)")
        altitude_form.addRow(self.maximum_altitude_label, self.maximum_altitude)
        self.altitude_label = QLabel("Target altitude (m)")
        altitude_form.addRow(self.altitude_label, self.altitude)
        self.altitude_proximity_label = QLabel("Tolerance (m)")
        altitude_form.addRow(self.altitude_proximity_label, self.altitude_proximity)
        altitude_form.addRow(self.altitude_locked)
        navigation_content = QWidget()
        navigation_form = QFormLayout(navigation_content)
        navigation_form.addRow("Enter system", self.enter_system_instruction)
        navigation_form.addRow("Approach body", self.approach_body_instruction)
        self.last_leg_label = QLabel("Last-leg message")
        navigation_form.addRow(self.last_leg_label, self.last_leg_message)
        self.travel_box = CollapsibleSection("Travel instructions", expanded=True)
        self.travel_box.add_widget(navigation_content)

        self.start_orientation_box = QGroupBox("Start orientation instructions")
        QVBoxLayout(self.start_orientation_box).addWidget(self.start_orientation_instructions)
        self.start_instructions_box = QGroupBox("Start instructions")
        QVBoxLayout(self.start_instructions_box).addWidget(self.start_instructions)
        self.next_instructions_box = QGroupBox("Next instructions")
        QVBoxLayout(self.next_instructions_box).addWidget(self.next_instructions)
        self.end_instructions_box = QGroupBox("End instructions")
        QVBoxLayout(self.end_instructions_box).addWidget(self.end_instructions)

        speed_content = QWidget()
        speed_form = QFormLayout(speed_content)
        speed_form.addRow("Maximum speed", self.max_speed)
        speed_form.addRow("Warning distance(s)", self.max_speed_warning_distance)
        speed_form.addRow("Warning trigger speed(s)", self.max_speed_warning_trigger)
        speed_form.addRow("Warning instruction", self.max_speed_warning_instruction)
        speed_form.addRow("Exceeded instruction", self.max_speed_exceeded_instruction)
        self.max_speed_warning_distance.setPlaceholderText("One value or comma-separated values")
        self.max_speed_warning_trigger.setPlaceholderText("One value or comma-separated values")
        self.speed_box = CollapsibleSection("Maximum-speed rule", expanded=False)
        self.speed_box.add_widget(speed_content)
        self.conditions_box = CollapsibleSection("Conditions", expanded=True)
        self.conditions_box.add_widget(self.conditions)
        self.advanced_section = CollapsibleSection(
            "Advanced / unrecognized entries", expanded=False
        )
        self.advanced_section.add_widget(self.advanced)
        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addLayout(form)
        layout.addWidget(self.position_box)
        layout.addWidget(self.altitude_box)
        layout.addWidget(self.travel_box)
        layout.addWidget(self.start_orientation_box)
        layout.addWidget(self.start_instructions_box)
        layout.addWidget(self.next_instructions_box)
        layout.addWidget(self.end_instructions_box)
        layout.addWidget(self.speed_box)
        layout.addWidget(self.conditions_box)
        layout.addWidget(self.advanced_section)
        layout.addStretch(1)

        for widget in (
            self.system, self.body, self.body_radius, self.station, self.proximity,
            self.altitude, self.altitude_proximity, self.maximum_altitude, self.max_speed,
            self.max_speed_warning_distance, self.max_speed_warning_trigger,
        ):
            widget.textChanged.connect(self._emit_changed)
        self.waypoint_name.textChanged.connect(self._emit_metadata_changed)
        self.altitude_locked.toggled.connect(self._emit_metadata_changed)
        self.altitude_mode.currentIndexChanged.connect(self._altitude_mode_changed)
        self.player_state.currentTextChanged.connect(self._emit_changed)
        for editor in (
            self.enter_system_instruction, self.approach_body_instruction,
            self.last_leg_message, self.max_speed_warning_instruction,
            self.max_speed_exceeded_instruction,
        ):
            editor.textChanged.connect(self._emit_changed)
        for editor in (
            self.start_orientation_instructions, self.start_instructions,
            self.next_instructions, self.end_instructions,
        ):
            editor.changed.connect(self._emit_changed)
        self.conditions.changed.connect(self._emit_changed)
        self.advanced.changed.connect(self._emit_changed)
        self.advanced.count_changed.connect(self.advanced_section.set_item_count)
        for widget in (self.lat_a, self.lon_a, self.lat_b, self.lon_b):
            widget.textChanged.connect(self._position_changed)
        self.position_mode.currentTextChanged.connect(self._position_changed)
        self.position_mode.currentTextChanged.connect(self._update_gate_fields)
        self.gate_width.textChanged.connect(self.gate_parameters_changed)
        self.gate_forward_offset.textChanged.connect(self.gate_parameters_changed)
        self.find_radius_button.clicked.connect(self.find_radius_requested)
        self.body_radius.textEdited.connect(self.body_radius_manually_edited)
        for widget in (self.lat_a, self.lon_a, self.lat_b, self.lon_b, self.body_radius):
            widget.textChanged.connect(self._update_gate_distance)
        self.position_mode.currentTextChanged.connect(self._update_gate_distance)
        for editor in (
            self.enter_system_instruction,
            self.approach_body_instruction,
            self.last_leg_message,
            self.max_speed_warning_instruction,
            self.max_speed_exceeded_instruction,
        ):
            editor.textChanged.connect(self._update_collapsible_counts)
        for widget in (
            self.max_speed,
            self.max_speed_warning_distance,
            self.max_speed_warning_trigger,
        ):
            widget.textChanged.connect(self._update_collapsible_counts)
        self.conditions.changed.connect(self._update_collapsible_counts)

        for index in range(self.player_state.count()):
            value = self.player_state.itemText(index)
            self.player_state.setItemData(
                index,
                PLAYER_STATE_ITEM_HELP.get(value, HELP_TEXT["player_state"]),
                Qt.ItemDataRole.ToolTipRole,
            )
        for widget, help_key in (
            (self.waypoint_name, "waypoint_name"),
            (self.player_state, "player_state"),
            (self.system, "system"),
            (self.body, "body"),
            (self.body_radius, "body_radius"),
            (self.find_radius_button, "find_radius"),
            (self.station, "station"),
            (self.position_mode, "position_mode"),
            (self.lat_a, "latitude_a"),
            (self.lon_a, "longitude_a"),
            (self.lat_b, "latitude_b"),
            (self.lon_b, "longitude_b"),
            (self.capture_a_button, "capture_a"),
            (self.capture_b_button, "capture_b"),
            (self.gate_width, "gate_width"),
            (self.gate_forward_offset, "gate_offset"),
            (self.calculate_gate_button, "calculate_gate"),
            (self.convert_gate_button, "convert_gate"),
            (self.gate_distance_label, "gate_distance"),
            (self.proximity, "proximity"),
            (self.altitude_mode, "altitude_mode"),
            (self.maximum_altitude, "maximum_altitude"),
            (self.altitude, "target_altitude"),
            (self.altitude_proximity, "altitude_tolerance"),
            (self.altitude_locked, "altitude_lock"),
            (self.enter_system_instruction, "enter_system"),
            (self.approach_body_instruction, "approach_body"),
            (self.last_leg_message, "last_leg"),
            (self.start_orientation_instructions, "instructions"),
            (self.start_instructions, "instructions"),
            (self.next_instructions, "instructions"),
            (self.end_instructions, "instructions"),
            (self.max_speed, "max_speed"),
            (self.max_speed_warning_distance, "max_speed_distance"),
            (self.max_speed_warning_trigger, "max_speed_trigger"),
            (self.max_speed_warning_instruction, "max_speed_warning"),
            (self.max_speed_exceeded_instruction, "max_speed_exceeded"),
            (self.conditions, "conditions"),
            (self.advanced, "advanced"),
        ):
            set_help(widget, help_key)
        for section, help_key in (
            (self.travel_box, "enter_system"),
            (self.speed_box, "max_speed"),
            (self.conditions_box, "conditions"),
            (self.advanced_section, "advanced"),
        ):
            set_help(section.header, help_key)

    def _set_player_state_options(self, values: list[str], current: str) -> None:
        blocker = QSignalBlocker(self.player_state)
        self.player_state.clear()
        self.player_state.addItems(values)
        for index in range(self.player_state.count()):
            value = self.player_state.itemText(index)
            self.player_state.setItemData(
                index,
                PLAYER_STATE_ITEM_HELP.get(value, HELP_TEXT["player_state"]),
                Qt.ItemDataRole.ToolTipRole,
            )
        # Keep an imported unsupported/context-inappropriate value visible without
        # silently adding it back to the list of choices.
        self.player_state.setEditText(current)
        del blocker

    def set_section(
        self,
        section: SectionNode,
        label: str,
        metadata: StageMetadata,
        *,
        allow_flying_start: bool,
    ) -> None:
        self.loading = True
        self.position_touched = False
        self.section = section
        self.metadata = metadata
        self.title.setText(label)
        self.waypoint_name.setText(metadata.display_name)
        if section.section_type is SectionType.START:
            player_states = START_PLAYER_STATES
        elif allow_flying_start:
            player_states = PLAYER_STATES
        else:
            player_states = ROUTE_PLAYER_STATES
        self._set_player_state_options(player_states, section.value("PlayerState"))
        self.system.setText(section.value("System"))
        self.body.setText(section.value("Body"))
        self.body_radius.setText(section.value("BodyRadius"))
        self.station.setText(section.value("Station"))
        position = Position.parse(section.value("Position"))
        self.position_mode.setCurrentText("Gate" if position.is_gate else "Point")
        self.lat_a.setText(position.latitude_a)
        self.lon_a.setText(position.longitude_a)
        self.lat_b.setText(position.latitude_b)
        self.lon_b.setText(position.longitude_b)
        self.proximity.setText(section.value("Proximity"))
        self.altitude.setText(section.value("Altitude"))
        self.altitude_proximity.setText(section.value("AltitudeProximity"))
        mode = inferred_altitude_mode(section, metadata)
        mode_index = self.altitude_mode.findData(mode.value)
        self.altitude_mode.setCurrentIndex(max(mode_index, 0))
        self._displayed_altitude_mode = mode
        self.maximum_altitude.setText(
            inferred_maximum_altitude(section, metadata) if mode is AltitudeMode.MAXIMUM else metadata.maximum_altitude
        )
        self.altitude_locked.setChecked(metadata.altitude_locked)
        self.enter_system_instruction.setPlainText(section.value("EnterSystemInstruction"))
        self.approach_body_instruction.setPlainText(section.value("ApproachBodyInstruction"))
        self.last_leg_message.setPlainText(section.value("LastLegMessage"))
        self.start_orientation_instructions.set_values(section.values("StartOrientationInstruction"))
        self.start_instructions.set_values(section.values("StartInstruction"))
        self.next_instructions.set_values(section.values("NextInstruction"))
        self.end_instructions.set_values(section.values("EndInstruction"))
        self.max_speed.setText(section.value("MaxSpeed"))
        self.max_speed_warning_distance.setText(section.value("MaxSpeedWarningDistance"))
        self.max_speed_warning_trigger.setText(section.value("MaxSpeedWarningTrigger"))
        self.max_speed_warning_instruction.setPlainText(section.value("MaxSpeedWarningInstruction"))
        self.max_speed_exceeded_instruction.setPlainText(section.value("MaxSpeedExceededInstruction"))
        self.conditions.set_values(section.values("Condition"))
        is_start = section.section_type is SectionType.START
        is_waypoint = section.section_type is SectionType.WAYPOINT
        is_end = section.section_type is SectionType.END
        if is_start:
            self.waypoint_name_label.setText("Start name (editor only)")
        elif is_end:
            self.waypoint_name_label.setText("End name (editor only)")
        else:
            self.waypoint_name_label.setText("Waypoint name (editor only)")
        self.waypoint_name.setVisible(True)
        self.waypoint_name_label.setVisible(True)
        self.start_orientation_box.setVisible(is_start)
        self.start_instructions_box.setVisible(is_start)
        self.next_instructions_box.setVisible(is_start or is_waypoint)
        self.end_instructions_box.setVisible(is_end)
        self.last_leg_message.setVisible(is_end)
        self.last_leg_label.setVisible(is_end)
        self.speed_box.setVisible(is_waypoint or is_end)
        known = KNOWN_FIELDS.get(section.name.casefold(), set())
        self.advanced.set_section(section, known)
        self._update_gate_fields(self.position_mode.currentText())
        self._update_altitude_fields(mode)
        self._update_gate_distance()
        self._update_collapsible_counts()
        self.position_touched = False
        self.loading = False

    def apply(self) -> None:
        if self.section is None:
            return
        values = {
            "PlayerState": self.player_state.currentText(),
            "System": self.system.text(),
            "Body": self.body.text(),
            "BodyRadius": self.body_radius.text(),
            "Station": self.station.text(),
            "Proximity": self.proximity.text(),
            "EnterSystemInstruction": self.enter_system_instruction.toPlainText().replace("\n", " "),
            "ApproachBodyInstruction": self.approach_body_instruction.toPlainText().replace("\n", " "),
        }
        for key, value in values.items():
            self.section.set_value(key, value)
        mode = self.current_altitude_mode()
        if mode is AltitudeMode.NONE:
            self.section.set_value("Altitude", "")
            self.section.set_value("AltitudeProximity", "")
        elif mode is AltitudeMode.MAXIMUM:
            apply_maximum_altitude(self.section, self.maximum_altitude.text())
        else:
            self.section.set_value("Altitude", self.altitude.text())
            self.section.set_value("AltitudeProximity", self.altitude_proximity.text())
        if self.position_touched:
            self.section.set_value(
                "Position",
                Position(
                    self.lat_a.text().strip(), self.lon_a.text().strip(),
                    self.lat_b.text().strip(), self.lon_b.text().strip(),
                    self.position_mode.currentText() == "Gate",
                ).format(),
            )
        if self.section.section_type is SectionType.START:
            self.section.set_values("StartOrientationInstruction", self.start_orientation_instructions.values())
            self.section.set_values("StartInstruction", self.start_instructions.values())
            self.section.set_values("NextInstruction", self.next_instructions.values())
        elif self.section.section_type is SectionType.WAYPOINT:
            self.section.set_values("NextInstruction", self.next_instructions.values())
            self._apply_speed_fields()
        elif self.section.section_type is SectionType.END:
            self.section.set_values("EndInstruction", self.end_instructions.values())
            self.section.set_value("LastLegMessage", self.last_leg_message.toPlainText().replace("\n", " "))
            self._apply_speed_fields()
        self.section.set_values("Condition", self.conditions.values())

    def _apply_speed_fields(self) -> None:
        if self.section is None:
            return
        values = {
            "MaxSpeed": self.max_speed.text(),
            "MaxSpeedWarningDistance": self.max_speed_warning_distance.text(),
            "MaxSpeedWarningTrigger": self.max_speed_warning_trigger.text(),
            "MaxSpeedWarningInstruction": self.max_speed_warning_instruction.toPlainText().replace("\n", " "),
            "MaxSpeedExceededInstruction": self.max_speed_exceeded_instruction.toPlainText().replace("\n", " "),
        }
        for key, value in values.items():
            self.section.set_value(key, value)

    def set_captured_point(self, latitude: str, longitude: str, endpoint: str = "a") -> None:
        if endpoint == "b":
            self.position_mode.setCurrentText("Gate")
            self.lat_b.setText(latitude)
            self.lon_b.setText(longitude)
        else:
            self.lat_a.setText(latitude)
            self.lon_a.setText(longitude)

    def set_gate_parameters(self, width_m: str, forward_offset_m: str) -> None:
        width_blocker = QSignalBlocker(self.gate_width)
        offset_blocker = QSignalBlocker(self.gate_forward_offset)
        self.gate_width.setText(width_m)
        self.gate_forward_offset.setText(forward_offset_m)
        del width_blocker, offset_blocker

    def set_body_radius_value(self, value: str, source: str) -> None:
        blocker = QSignalBlocker(self.body_radius)
        self.body_radius.setText(value)
        del blocker
        self.set_body_radius_source(source)
        self._update_gate_distance()

    def set_body_radius_source(self, source: str | None) -> None:
        if not self.body_radius.text().strip():
            self.body_radius_source.setText("Source: —")
        else:
            self.body_radius_source.setText(f"Source: {source or 'Manual / imported'}")

    def _update_gate_distance(self, *_args) -> None:
        is_gate = self.position_mode.currentText() == "Gate"
        self.gate_distance_label.setVisible(is_gate)
        self.convert_gate_button.setVisible(is_gate)
        midpoint_values = (
            self.lat_a.text().strip(),
            self.lon_a.text().strip(),
            self.lat_b.text().strip(),
            self.lon_b.text().strip(),
        )
        midpoint_available = False
        if is_gate and all(midpoint_values):
            try:
                spherical_midpoint(*midpoint_values)
                midpoint_available = True
            except ValueError:
                pass
        self.convert_gate_button.setEnabled(midpoint_available)
        if not is_gate:
            return
        values = (
            self.lat_a.text().strip(),
            self.lon_a.text().strip(),
            self.lat_b.text().strip(),
            self.lon_b.text().strip(),
            self.body_radius.text().strip(),
        )
        if not all(values):
            self.gate_distance_label.setText("Measured A–B distance: —")
            set_help_text(
                self.gate_distance_label,
                "Enter or capture both gate endpoints and a body radius to measure the gate."
            )
            return
        try:
            distance_m = great_circle_distance_m(*values)
        except ValueError as exc:
            self.gate_distance_label.setText("Measured A–B distance: unavailable")
            set_help_text(self.gate_distance_label, str(exc))
            return
        if distance_m >= 1000:
            text = f"{distance_m / 1000:,.3f} km ({distance_m:,.1f} m)"
        else:
            text = f"{distance_m:,.1f} m"
        self.gate_distance_label.setText(f"Measured A–B distance: {text}")
        set_help_text(
            self.gate_distance_label,
            "Great-circle surface distance calculated from endpoints A and B and Body radius."
        )

    def _update_collapsible_counts(self, *_args) -> None:
        travel_values = (
            self.enter_system_instruction.toPlainText().strip(),
            self.approach_body_instruction.toPlainText().strip(),
            self.last_leg_message.toPlainText().strip()
            if self.section and self.section.section_type is SectionType.END
            else "",
        )
        speed_values = (
            self.max_speed.text().strip(),
            self.max_speed_warning_distance.text().strip(),
            self.max_speed_warning_trigger.text().strip(),
            self.max_speed_warning_instruction.toPlainText().strip(),
            self.max_speed_exceeded_instruction.toPlainText().strip(),
        )
        self.travel_box.set_item_count(sum(bool(value) for value in travel_values))
        self.speed_box.set_item_count(sum(bool(value) for value in speed_values))
        self.conditions_box.set_item_count(len(self.conditions.values()))

    def current_altitude_mode(self) -> AltitudeMode:
        data = self.altitude_mode.currentData()
        try:
            return AltitudeMode(str(data))
        except ValueError:
            return AltitudeMode.NONE

    def metadata_snapshot(self) -> StageMetadata:
        return StageMetadata(
            display_name=self.waypoint_name.text().strip(),
            altitude_mode=self.current_altitude_mode(),
            maximum_altitude=self.maximum_altitude.text().strip(),
            altitude_locked=self.altitude_locked.isChecked(),
            separator_before=self.metadata.separator_before,
        )

    def _update_altitude_fields(self, mode: AltitudeMode) -> None:
        maximum = mode is AltitudeMode.MAXIMUM
        target = mode is AltitudeMode.TARGET
        self.maximum_altitude_label.setVisible(maximum)
        self.maximum_altitude.setVisible(maximum)
        self.altitude_label.setVisible(target)
        self.altitude.setVisible(target)
        self.altitude_proximity_label.setVisible(target)
        self.altitude_proximity.setVisible(target)

    def _altitude_mode_changed(self, *_args) -> None:
        mode = self.current_altitude_mode()
        if self.loading:
            self._update_altitude_fields(mode)
            self._displayed_altitude_mode = mode
            return
        previous = getattr(self, "_displayed_altitude_mode", AltitudeMode.NONE)
        if mode is AltitudeMode.MAXIMUM and previous is AltitudeMode.TARGET:
            altitude = decimal_value(self.altitude.text())
            tolerance = decimal_value(self.altitude_proximity.text())
            maximum = format(altitude + tolerance, "f") if altitude is not None and tolerance is not None else ""
            blocker = QSignalBlocker(self.maximum_altitude)
            self.maximum_altitude.setText(maximum)
            del blocker
        elif mode is AltitudeMode.TARGET and previous is AltitudeMode.MAXIMUM:
            maximum = decimal_value(self.maximum_altitude.text())
            half = format(maximum / Decimal("2"), "f") if maximum is not None and maximum > 0 else ""
            altitude_blocker = QSignalBlocker(self.altitude)
            tolerance_blocker = QSignalBlocker(self.altitude_proximity)
            self.altitude.setText(half)
            self.altitude_proximity.setText(half)
            del altitude_blocker, tolerance_blocker
        self._displayed_altitude_mode = mode
        self._update_altitude_fields(mode)
        self._emit_changed()

    def _emit_metadata_changed(self, *_args) -> None:
        if not self.loading:
            self.metadata_changed.emit()

    def _position_changed(self, *_args) -> None:
        if not self.loading:
            self.position_touched = True
            self.apply()
            self.changed.emit()

    def _update_gate_fields(self, mode: str) -> None:
        enabled = mode == "Gate"
        self.lat_b.setEnabled(enabled)
        self.lon_b.setEnabled(enabled)
        self._update_gate_distance()

    def _emit_changed(self, *_args) -> None:
        if not self.loading:
            self.apply()
            self.changed.emit()


class MainWindow(QMainWindow):
    def __init__(
        self,
        edsm_client: EdsmRadiusClient | None = None,
        update_client: GitHubUpdateClient | None = None,
        settings: QSettings | None = None,
    ):
        super().__init__()
        # Keep the pre-release settings key so existing testers retain their
        # window layout, recent files, and journal-directory override.
        self.settings = settings if settings is not None else QSettings("EDTT Creator", SETTINGS_APP_NAME)
        self.theme_mode = ThemeMode.from_setting(
            self.settings.value("appearance/theme", ThemeMode.SYSTEM.value, str)
        )
        apply_theme(self.theme_mode)
        configured_dir = self.settings.value("journal_directory", "", str)
        radius_cache = BodyRadiusCache.from_json(
            self.settings.value("body_radius_cache", "", str)
        )
        self.live_reader = LiveLocationReader(configured_dir or None, radius_cache=radius_cache)
        self.live_watcher = LiveFileWatcher(self.live_reader.journal_directory, self)
        self.edsm_client = edsm_client or EdsmRadiusClient(self)
        self.edsm_client.succeeded.connect(self._edsm_radius_succeeded)
        self.edsm_client.failed.connect(self._edsm_radius_failed)
        self.update_client = update_client or GitHubUpdateClient(self)
        self.update_client.succeeded.connect(self._update_check_succeeded)
        self.update_client.failed.connect(self._update_check_failed)
        self._update_check_is_manual = False
        self._radius_lookup_targets: dict[tuple[str, str], set[str]] = {}
        self._radius_explicit_requests: set[tuple[str, str]] = set()
        self._radius_prompted: set[tuple[str, str]] = set()
        self._radius_lookup_attempted: set[tuple[str, str]] = set()
        self._edsm_permission_prompt_active = False
        self._collapsed_route_sections: set[str] = set()
        self._expanded_validation_groups: set[str] = set()
        self.live_result = LiveResult(LiveState.MISSING, None, "Waiting for game data.")
        self._last_live_map_snapshot: LocationSnapshot | None = None
        self.trace_recorder = TraceRecorder()
        self.project = ProjectData.new()
        self.project_path: Path | None = None
        self.dirty = False
        self.current_section_id: str | None = None
        self.recent_menu = None
        self.course_window: DetachedCourseWindow | None = None
        self._course_detached = False
        self.setWindowTitle(APP_DISPLAY_NAME)
        self.resize(1480, 880)
        self._build_actions()
        self._build_ui()
        self._bind_collapsible_settings()
        self.tooltip_filter = DelayedTooltipFilter(self, delay_ms=1800)
        self.tooltip_filter.register_existing(self)
        QApplication.instance().styleHints().colorSchemeChanged.connect(
            self._system_color_scheme_changed
        )
        self._restore_settings()
        self._set_project(ProjectData.new(), None, dirty=False)
        self.live_change_timer = QTimer(self)
        self.live_change_timer.setSingleShot(True)
        self.live_change_timer.setInterval(40)
        self.live_change_timer.timeout.connect(self._scheduled_live_update)
        self.live_watcher.changed.connect(self.live_change_timer.start)
        # Compatibility alias for existing UI extensions and tests. It is a
        # one-shot filesystem-change debounce, not a polling timer.
        self.poll_timer = self.live_change_timer
        self.live_stale_timer = QTimer(self)
        self.live_stale_timer.setSingleShot(True)
        self.live_stale_timer.timeout.connect(self._mark_live_stale)
        self.live_change_timer.start()
        self.update_timer = QTimer(self)
        self.update_timer.setSingleShot(True)
        self.update_timer.timeout.connect(self._automatic_update_check)
        if self.automatic_update_action.isChecked():
            self.update_timer.start(1800)

    def _build_actions(self) -> None:
        self.new_action = QAction("&New", self, shortcut="Ctrl+N", triggered=self.new_project)
        # QAction.triggered emits a checked boolean. Do not pass that value to
        # open_file(), where it would be mistaken for an explicit path and
        # prevent the file picker from opening.
        self.open_action = QAction("&Open…", self, shortcut="Ctrl+O", triggered=lambda: self.open_file())
        self.save_action = QAction("Save Editable Project (.json)", self, shortcut="Ctrl+S", triggered=self.save_project)
        self.save_as_action = QAction("Save Editable Project &As…", self, shortcut="Ctrl+Shift+S", triggered=self.save_project_as)
        self.export_action = QAction("&Create EDCoPilot TXT…", self, shortcut="Ctrl+E", triggered=self.export_file)
        self.exit_action = QAction("E&xit", self, triggered=self.close)
        self.about_action = QAction(f"About v{DISPLAY_VERSION}", self, triggered=self.show_about)
        self.check_updates_action = QAction(
            "Check for &Updates…", self, triggered=lambda: self.check_for_updates(manual=True)
        )
        self.automatic_update_action = QAction(
            "Check for updates automatically", self, checkable=True
        )
        self.automatic_update_action.setChecked(
            self.settings.value("updates/check_at_startup", True, bool)
        )
        self.automatic_update_action.toggled.connect(self._set_automatic_update_checks)
        self.reset_edsm_action = QAction(
            "Reset EDSM radius permission", self, triggered=self.reset_edsm_permission
        )
        menu = self.menuBar().addMenu("&File")
        for action in (self.new_action, self.open_action):
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(self.export_action)
        menu.addSeparator()
        menu.addAction(self.save_action)
        menu.addAction(self.save_as_action)
        self.recent_menu = menu.addMenu("Recent Files")
        menu.addSeparator()
        menu.addAction(self.exit_action)
        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction(self.check_updates_action)
        help_menu.addAction(self.automatic_update_action)
        help_menu.addSeparator()
        help_menu.addAction(self.reset_edsm_action)
        help_menu.addSeparator()
        help_menu.addAction(self.about_action)
        appearance_menu = self.menuBar().addMenu("&Appearance")
        self.theme_action_group = QActionGroup(self)
        self.theme_action_group.setExclusive(True)
        self.theme_actions: dict[ThemeMode, QAction] = {}
        for mode, label in (
            (ThemeMode.SYSTEM, "Follow Windows"),
            (ThemeMode.LIGHT, "Light"),
            (ThemeMode.DARK, "Dark"),
        ):
            action = QAction(label, self, checkable=True)
            action.setChecked(mode is self.theme_mode)
            action.triggered.connect(lambda _checked=False, selected=mode: self.set_theme(selected))
            self.theme_action_group.addAction(action)
            appearance_menu.addAction(action)
            self.theme_actions[mode] = action
        toolbar = QToolBar("Main")
        toolbar.setMovable(False)
        for action in (self.new_action, self.open_action, self.export_action):
            toolbar.addAction(action)
        self.addToolBar(toolbar)
        self._rebuild_recent_menu()
        action_help = {
            self.new_action: "action_new",
            self.open_action: "action_open",
            self.save_action: "action_save",
            self.save_as_action: "action_save_as",
            self.export_action: "action_export",
            self.exit_action: "action_exit",
            self.check_updates_action: "action_update",
            self.automatic_update_action: "action_auto_update",
            self.reset_edsm_action: "action_reset_edsm",
            self.about_action: "action_about",
        }
        for action, help_key in action_help.items():
            set_help(action, help_key)

    def _build_ui(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("Race structure"))
        self.project_version_label = QLabel("Time trial not saved yet")
        self.project_version_label.setWordWrap(True)
        self.project_version_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        set_help_text(
            self.project_version_label,
            "The editable time trial's saved revision. Every successful project Save or "
            "Save As creates the next version; creating an EDCoPilot TXT does not.",
        )
        left_layout.addWidget(self.project_version_label)
        self.navigation = QListWidget()
        self.navigation.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.navigation.currentItemChanged.connect(self._navigation_changed)
        self.navigation.itemSelectionChanged.connect(
            self._navigation_selection_changed
        )
        self.navigation.itemDoubleClicked.connect(
            self._navigation_item_double_clicked
        )
        set_help(self.navigation, "navigation")
        left_layout.addWidget(self.navigation, 1)
        waypoint_row = QGridLayout()
        buttons = [
            ("Add", self.add_waypoint, "add_waypoint"),
            ("Capture + add", self.capture_and_add, "capture_add"),
            ("Duplicate", self.duplicate_waypoint, "duplicate_waypoint"),
            ("Delete", self.delete_waypoint, "delete_waypoint"),
            ("Move up", lambda: self.move_waypoint(-1), "move_up"),
            ("Move down", lambda: self.move_waypoint(1), "move_down"),
            ("Section…", self.edit_section_separator, "section_separator"),
            ("Reverse", self.reverse_selected_waypoints, "reverse_waypoints"),
        ]
        self.waypoint_buttons: dict[str, QPushButton] = {}
        for index, (text, callback, help_key) in enumerate(buttons):
            button = QPushButton(text)
            button.clicked.connect(callback)
            set_help(button, help_key)
            self.waypoint_buttons[text] = button
            waypoint_row.addWidget(button, index // 2, index % 2)
        left_layout.addLayout(waypoint_row)

        self.form_stack = QStackedWidget()
        self.event_form = EventInfoForm()
        self.stage_form = StageForm()
        self.event_form.changed.connect(self._document_changed)
        self.event_form.convert_race_requested.connect(self.convert_whole_race)
        self.stage_form.changed.connect(self._document_changed)
        self.stage_form.metadata_changed.connect(self._stage_metadata_changed)
        self.stage_form.capture_a_requested.connect(lambda: self.capture_selected("a"))
        self.stage_form.capture_b_requested.connect(lambda: self.capture_selected("b"))
        self.stage_form.calculate_gate_requested.connect(self.calculate_gate_from_live)
        self.stage_form.convert_gate_requested.connect(self.convert_gate_to_point)
        self.stage_form.gate_parameters_changed.connect(self._update_capture_buttons)
        self.stage_form.find_radius_requested.connect(self.find_radius_for_selected)
        self.stage_form.body_radius_manually_edited.connect(self._body_radius_manually_edited)
        self.form_stack.addWidget(self.event_form)
        self.stage_scroll = QScrollArea()
        self.stage_scroll.setWidgetResizable(True)
        self.stage_scroll.setWidget(self.stage_form)
        self.form_stack.addWidget(self.stage_scroll)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        live_box = QGroupBox("Live game location")
        live_layout = QVBoxLayout(live_box)
        self.live_status = QLabel("Waiting for game data")
        self.live_status.setWordWrap(True)
        live_layout.addWidget(self.live_status)
        live_form = QFormLayout()
        self.live_labels: dict[str, QLabel] = {}
        for key, label in (
            ("system", "System"), ("body", "Body"), ("station", "Station"),
            ("body_radius_km", "Body radius"),
            ("latitude", "Latitude"), ("longitude", "Longitude"),
            ("altitude", "Altitude"), ("heading", "Heading"),
        ):
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.live_labels[key] = value
            live_form.addRow(label, value)
        live_layout.addLayout(live_form)
        live_buttons = QHBoxLayout()
        self.capture_button = QPushButton("Capture into selected")
        self.capture_add_button = QPushButton("Capture + add waypoint")
        self.journal_folder_button = QPushButton("Journal folder…")
        self.capture_button.clicked.connect(lambda: self.capture_selected(None))
        self.capture_add_button.clicked.connect(self.capture_and_add)
        self.journal_folder_button.clicked.connect(self.choose_journal_directory)
        set_help(self.capture_button, "capture_selected")
        set_help(self.capture_add_button, "capture_add")
        set_help(self.journal_folder_button, "journal_folder")
        live_buttons.addWidget(self.capture_button)
        live_buttons.addWidget(self.capture_add_button)
        live_buttons.addWidget(self.journal_folder_button)
        live_layout.addLayout(live_buttons)
        right_layout.addWidget(live_box)

        tabs = QTabWidget()
        self.right_tabs = tabs
        self.validation_list = QListWidget()
        self.validation_list.itemDoubleClicked.connect(self._jump_to_issue)
        set_help(self.validation_list, "validation")
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("Consolas", 9))
        set_help(self.preview, "preview")
        tabs.addTab(self.validation_list, "Validation")
        tabs.addTab(self.preview, "File preview")
        self.course_page = QWidget()
        self.course_page_layout = QVBoxLayout(self.course_page)
        self.course_page_layout.setContentsMargins(0, 0, 0, 0)
        self.course_view = CourseViewPanel()
        self.course_view.stage_selected.connect(self._select_section_from_course)
        self.course_view.pop_out_requested.connect(self._toggle_course_view_window)
        self.course_view.trace_record_requested.connect(self.start_trace_recording)
        self.course_view.trace_pause_requested.connect(self.toggle_trace_pause)
        self.course_view.trace_stop_requested.connect(self.stop_trace_recording)
        self.course_view.trace_clear_requested.connect(self.clear_trace)
        self.course_view.trace_open_requested.connect(self.open_trace)
        self.course_view.trace_save_requested.connect(self.save_trace)
        self.course_page_layout.addWidget(self.course_view, 1)
        self.course_placeholder = QWidget()
        placeholder_layout = QVBoxLayout(self.course_placeholder)
        placeholder_layout.addStretch(1)
        placeholder_label = QLabel("Course view is open in a separate window.")
        placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder_layout.addWidget(placeholder_label)
        self.course_dock_button = QPushButton("Dock course view")
        self.course_dock_button.clicked.connect(self._dock_course_view)
        set_help(self.course_dock_button, "course_dock")
        placeholder_layout.addWidget(
            self.course_dock_button, 0, Qt.AlignmentFlag.AlignHCenter
        )
        placeholder_layout.addStretch(1)
        self.course_placeholder.setVisible(False)
        self.course_page_layout.addWidget(self.course_placeholder, 1)
        tabs.addTab(self.course_page, "Course view")
        right_layout.addWidget(tabs, 1)

        splitter.addWidget(left)
        splitter.addWidget(self.form_stack)
        splitter.addWidget(right)
        splitter.setSizes([260, 690, 520])
        self.setCentralWidget(splitter)
        self.splitter = splitter
        self._apply_theme_styles()

    def _bind_collapsible_settings(self) -> None:
        sections = (
            (self.event_form.advanced_section, "event_advanced", False),
            (self.stage_form.travel_box, "stage_travel", True),
            (self.stage_form.speed_box, "stage_speed", False),
            (self.stage_form.conditions_box, "stage_conditions", True),
            (self.stage_form.advanced_section, "stage_advanced", False),
        )
        for section, key, default in sections:
            expanded = self.settings.value(
                f"editor_sections/{key}", default, bool
            )
            section.set_expanded(expanded)
            section.toggled.connect(
                lambda open_state, setting_key=key: self.settings.setValue(
                    f"editor_sections/{setting_key}", open_state
                )
            )

    def set_theme(self, mode: ThemeMode) -> None:
        self.theme_mode = ThemeMode(mode)
        self.settings.setValue("appearance/theme", self.theme_mode.value)
        apply_theme(self.theme_mode)
        action = self.theme_actions.get(self.theme_mode)
        if action is not None:
            action.setChecked(True)
        self._apply_theme_styles()
        self.refresh_validation_and_preview()
        self._refresh_live_status_style()
        self.course_view.refresh_theme()

    def _system_color_scheme_changed(self, *_args) -> None:
        if self.theme_mode is ThemeMode.SYSTEM:
            self._apply_theme_styles()
            self.refresh_validation_and_preview()
            self._refresh_live_status_style()
            self.course_view.refresh_theme()

    def _apply_theme_styles(self) -> None:
        error = semantic_color("error", self).name()
        self.setStyleSheet(
            "QLabel#sectionTitle { font-size: 18px; font-weight: 600; margin-bottom: 8px; }"
            "QGroupBox { font-weight: 600; margin-top: 8px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }"
            "QToolButton#collapsibleHeader { font-weight: 600; text-align: left; "
            "padding: 5px 4px; border-bottom: 1px solid palette(mid); }"
            f"QToolButton#collapsibleHeader[hasValidationError=\"true\"] {{ "
            f"color: {error}; border: 1px solid {error}; }}"
        )

    def _restore_settings(self) -> None:
        geometry = self.settings.value("window_geometry")
        if geometry:
            self.restoreGeometry(geometry)
        state = self.settings.value("window_state")
        if state:
            self.restoreState(state)

    def _set_project(self, project: ProjectData, path: Path | None, *, dirty: bool) -> None:
        self.trace_recorder.clear()
        self._collapsed_route_sections.clear()
        self._expanded_validation_groups.clear()
        self.project = project
        self.project_path = path
        self.dirty = dirty
        self.refresh_navigation()
        live_snapshot = self._map_snapshot_for_result(self.live_result)
        self.course_view.set_project(
            project,
            selected_section_id=self.current_section_id,
            live_snapshot=live_snapshot,
            radius_cache=self.live_reader.radius_cache,
        )
        self.course_view.set_trace(self.trace_recorder.trace)
        self._refresh_trace_status()
        self.refresh_validation_and_preview()
        self._update_title()

    def refresh_navigation(
        self,
        select_id: str | None = None,
        selected_ids: list[str] | set[str] | None = None,
        select_divider_for: str | None = None,
    ) -> None:
        requested_select_id = select_id
        current_item = self.navigation.currentItem()
        if (
            select_divider_for is None
            and requested_select_id is None
            and self._is_navigation_divider(current_item)
        ):
            select_divider_for = current_item.data(NAV_TARGET_ROLE)
        select_id = select_id or self.current_section_id
        if requested_select_id is not None and select_divider_for is None:
            section_owner = self._route_section_owner(select_id)
            if section_owner is not None:
                self._collapsed_route_sections.discard(section_owner)
        selected_set = set(selected_ids or ())
        if not selected_set and select_id and select_divider_for is None:
            selected_set.add(select_id)
        blocker = QSignalBlocker(self.navigation)
        self.navigation.clear()
        waypoint_number = 0
        selected_row = 0
        selected_divider_row: int | None = None
        route_section_owner: str | None = None
        for section in self.project.document.sections():
            kind = section.section_type
            metadata = self.project.stage_metadata.get(
                section.node_id, StageMetadata()
            )
            name = metadata.display_name.strip()
            if kind is SectionType.EVENTINFO:
                label = "Event Info"
            elif kind is SectionType.START:
                label = "Start" + (f" — {name}" if name else "")
            elif kind is SectionType.END:
                label = "End" + (f" — {name}" if name else "")
            elif kind is SectionType.WAYPOINT:
                waypoint_number += 1
                separator = metadata.separator_before.strip()
                if separator:
                    route_section_owner = section.node_id
                    collapsed = route_section_owner in self._collapsed_route_sections
                    arrow = "▸" if collapsed else "▾"
                    divider = QListWidgetItem(f"{arrow} ─── {separator} ───")
                    divider.setData(NAV_DIVIDER_ROLE, True)
                    divider.setData(NAV_TARGET_ROLE, section.node_id)
                    divider.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    divider_font = divider.font()
                    divider_font.setBold(True)
                    divider.setFont(divider_font)
                    divider.setData(
                        Qt.ItemDataRole.AccessibleTextRole,
                        f"Section divider: {separator}; "
                        f"{'collapsed' if collapsed else 'expanded'}",
                    )
                    divider.setToolTip(
                        "Double-click to collapse or expand this editor-only section. "
                        "Select it and use Section… to rename it, Duplicate section to copy "
                        "all of its waypoints, or Delete section to remove only the divider. "
                        "The divider is not exported to EDCoPilot."
                    )
                    self.navigation.addItem(divider)
                    if section.node_id == select_divider_for:
                        selected_divider_row = self.navigation.count() - 1
                label = f"Waypoint {waypoint_number}"
                if name:
                    label += f" — {name}"
            else:
                label = f"Unknown: {section.name}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, section.node_id)
            if kind is SectionType.WAYPOINT:
                item.setData(NAV_SECTION_OWNER_ROLE, route_section_owner)
            self.navigation.addItem(item)
            if kind is SectionType.WAYPOINT:
                item.setHidden(
                    route_section_owner in self._collapsed_route_sections
                )
            if section.node_id == select_id:
                selected_row = self.navigation.count() - 1
        if selected_divider_row is not None:
            selected_row = selected_divider_row
        if self.navigation.count():
            self.navigation.setCurrentRow(selected_row)
            for row in range(self.navigation.count()):
                item = self.navigation.item(row)
                item.setSelected(
                    item.data(Qt.ItemDataRole.UserRole) in selected_set
                )
            selected_item = self.navigation.item(selected_row)
            if not selected_item.isSelected():
                selected_item.setSelected(True)
        del blocker
        if self.navigation.count():
            self._show_section(
                self._navigation_node_id(self.navigation.item(selected_row))
            )

    @staticmethod
    def _is_navigation_divider(item: QListWidgetItem | None) -> bool:
        return bool(item and item.data(NAV_DIVIDER_ROLE))

    @staticmethod
    def _navigation_node_id(item: QListWidgetItem | None) -> str | None:
        if item is None:
            return None
        if item.data(NAV_DIVIDER_ROLE):
            return item.data(NAV_TARGET_ROLE)
        return item.data(Qt.ItemDataRole.UserRole)

    def _navigation_label_for(self, node_id: str) -> str:
        for row in range(self.navigation.count()):
            item = self.navigation.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == node_id:
                return item.text()
        section = self.project.document.section_by_id(node_id)
        return section.name.title() if section is not None else "Stage"

    def _route_section_owner(self, waypoint_id: str) -> str | None:
        owner: str | None = None
        for waypoint in self.project.document.waypoints:
            section = waypoint.section
            if self.project.metadata_for(section.node_id).separator_before.strip():
                owner = section.node_id
            if section.node_id == waypoint_id:
                return owner
        return None

    def _route_section_waypoints(self, divider_id: str) -> list[SectionNode]:
        members: list[SectionNode] = []
        collecting = False
        for waypoint in self.project.document.waypoints:
            section = waypoint.section
            has_divider = bool(
                self.project.metadata_for(section.node_id).separator_before.strip()
            )
            if section.node_id == divider_id and has_divider:
                collecting = True
            elif collecting and has_divider:
                break
            if collecting:
                members.append(section)
        return members

    def _navigation_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current:
            node_id = self._navigation_node_id(current)
            if node_id:
                self._show_section(node_id)

    def _navigation_item_double_clicked(self, item: QListWidgetItem) -> None:
        if self._is_navigation_divider(item):
            self.toggle_selected_section_collapsed()

    def _navigation_selection_changed(self) -> None:
        self._update_waypoint_action_buttons()

    def _show_section(self, node_id: str) -> None:
        section = self.project.document.section_by_id(node_id)
        if section is None:
            return
        self.current_section_id = node_id
        if section.section_type is SectionType.EVENTINFO:
            self.event_form.set_section(section)
            self.form_stack.setCurrentIndex(0)
        else:
            label = self._navigation_label_for(node_id)
            first_waypoint = next(iter(self.project.document.waypoints), None)
            allow_flying_start = (
                section.section_type is SectionType.START
                or (
                    section.section_type is SectionType.WAYPOINT
                    and first_waypoint is not None
                    and first_waypoint.section.node_id == section.node_id
                )
            )
            self.stage_form.set_section(
                section,
                label,
                self.project.metadata_for(section.node_id),
                allow_flying_start=allow_flying_start,
            )
            gate_metadata = self.project.capture_metadata.get(section.node_id, {}).get("calculated_gate")
            if isinstance(gate_metadata, dict):
                self.stage_form.set_gate_parameters(
                    str(gate_metadata.get("width_m", "2000")),
                    str(gate_metadata.get("forward_offset_m", "0")),
                )
            radius_metadata = self.project.capture_metadata.get(section.node_id, {})
            source = radius_metadata.get("body_radius_source")
            self.stage_form.set_body_radius_source(
                str(source) if source else "Manual / imported"
            )
            self.form_stack.setCurrentIndex(1)
        self._update_capture_buttons()
        self.course_view.set_selected_section(node_id)
        self._update_collapsible_validation(
            getattr(self, "validation_issues", validate_project(self.project))
        )

    def _document_changed(self) -> None:
        self._sync_current_stage_metadata()
        self.dirty = True
        self.refresh_validation_and_preview()
        self._update_title()
        self._update_capture_buttons()

    def _sync_current_stage_metadata(self) -> None:
        section = self.project.document.section_by_id(self.current_section_id or "")
        if section is None or section.section_type is SectionType.EVENTINFO:
            return
        if self.stage_form.section is not section:
            return
        self.project.stage_metadata[section.node_id] = self.stage_form.metadata_snapshot()

    def _stage_metadata_changed(self) -> None:
        self._sync_current_stage_metadata()
        section = self.project.document.section_by_id(self.current_section_id or "")
        if section and section.section_type in {
            SectionType.START,
            SectionType.WAYPOINT,
            SectionType.END,
        }:
            item = next(
                (
                    self.navigation.item(row)
                    for row in range(self.navigation.count())
                    if self.navigation.item(row).data(Qt.ItemDataRole.UserRole)
                    == section.node_id
                ),
                None,
            )
            if item:
                name = self.project.stage_metadata[section.node_id].display_name.strip()
                if section.section_type is SectionType.WAYPOINT:
                    waypoint_number = next(
                        index
                        for index, waypoint in enumerate(
                            self.project.document.waypoints, start=1
                        )
                        if waypoint.section.node_id == section.node_id
                    )
                    base = f"Waypoint {waypoint_number}"
                elif section.section_type is SectionType.START:
                    base = "Start"
                else:
                    base = "End"
                label = base + (f" — {name}" if name else "")
                item.setText(label)
                self.stage_form.title.setText(label)
        self.dirty = True
        self.refresh_validation_and_preview()
        self._update_title()

    def refresh_validation_and_preview(self) -> None:
        issues = validate_project(self.project)
        self.validation_issues = issues
        self.validation_list.clear()
        errors = sum(issue.severity is Severity.ERROR for issue in issues)
        warnings = len(issues) - errors
        grouped: dict[tuple[Severity, str], list[ValidationIssue]] = {}
        for issue in issues:
            grouped.setdefault((issue.severity, issue.message), []).append(issue)
        collapsible_keys = {
            self._validation_group_key(group[0])
            for group in grouped.values()
            if len(group) > 1 and all(issue.section_id for issue in group)
        }
        self._expanded_validation_groups.intersection_update(collapsible_keys)

        for group in grouped.values():
            if len(group) > 1 and all(issue.section_id for issue in group):
                self._add_validation_group(group)
            else:
                for issue in group:
                    self._add_validation_issue_item(issue)
        self.preview.setPlainText(
            serialize_project_export(
                self.project,
                pending_save=(
                    self.dirty
                    or self.project_path is None
                    or self.project.time_trial_version <= 0
                ),
            )
        )
        if hasattr(self, "course_view"):
            self.course_view.refresh_project(
                self.project, selected_section_id=self.current_section_id
            )
        self.statusBar().showMessage(f"{errors} error(s), {warnings} warning(s)")
        self._update_collapsible_validation(issues)

    @staticmethod
    def _validation_group_key(issue: ValidationIssue) -> str:
        return f"{issue.severity.value}\0{issue.message}"

    def _set_validation_item_color(
        self,
        item: QListWidgetItem,
        severity: Severity,
    ) -> None:
        color_name = "error" if severity is Severity.ERROR else "warning"
        item.setForeground(semantic_color(color_name, self))

    def _add_validation_issue_item(
        self,
        issue: ValidationIssue,
        *,
        location_only: bool = False,
        hidden: bool = False,
    ) -> QListWidgetItem:
        prefix = "ERROR" if issue.severity is Severity.ERROR else "WARNING"
        text = (
            f"    ↳ {self._validation_location_label(issue)}"
            if location_only
            else f"{prefix}: {issue.message}"
        )
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, issue)
        self._set_validation_item_color(item, issue.severity)
        if location_only:
            item.setToolTip(
                f"{prefix}: {issue.message}\nDouble-click to open "
                f"{self._validation_location_label(issue)}."
            )
            item.setData(
                Qt.ItemDataRole.AccessibleTextRole,
                f"{self._validation_location_label(issue)}: {prefix}, "
                f"{issue.message}; double-click to open",
            )
        self.validation_list.addItem(item)
        item.setHidden(hidden)
        return item

    def _add_validation_group(self, issues: list[ValidationIssue]) -> None:
        first = issues[0]
        key = self._validation_group_key(first)
        expanded = key in self._expanded_validation_groups
        prefix = "ERROR" if first.severity is Severity.ERROR else "WARNING"
        sections = [
            self.project.document.section_by_id(issue.section_id or "")
            for issue in issues
        ]
        all_waypoints = all(
            section is not None and section.section_type is SectionType.WAYPOINT
            for section in sections
        )
        affected = f"{len(issues)} {'Waypoints' if all_waypoints else 'Sections'}"
        arrow = "▾" if expanded else "▸"
        item = QListWidgetItem(
            f"{arrow} {prefix}: {affected} — {first.message}"
        )
        item.setData(Qt.ItemDataRole.UserRole, first)
        item.setData(VALIDATION_GROUP_ROLE, True)
        item.setData(VALIDATION_GROUP_KEY_ROLE, key)
        item.setToolTip(
            "Double-click to show or hide the affected sections. "
            "Expand the group, then double-click a waypoint to open it."
        )
        item.setData(
            Qt.ItemDataRole.AccessibleTextRole,
            f"{prefix}: {affected}: {first.message}; "
            f"{'expanded' if expanded else 'collapsed'}",
        )
        self._set_validation_item_color(item, first.severity)
        self.validation_list.addItem(item)
        for issue in issues:
            self._add_validation_issue_item(
                issue,
                location_only=True,
                hidden=not expanded,
            )

    def _validation_location_label(self, issue: ValidationIssue) -> str:
        section = self.project.document.section_by_id(issue.section_id or "")
        if section is None:
            return "Document"
        if section.section_type is SectionType.WAYPOINT:
            return self._waypoint_route_label(section)
        if section.section_type is SectionType.EVENTINFO:
            return "Event Info"
        if section.section_type is SectionType.START:
            return "Start"
        if section.section_type is SectionType.END:
            return "End"
        return f"[{section.name}]"

    def _collapsible_for_issue(self, issue: ValidationIssue) -> CollapsibleSection | None:
        section = self.project.document.section_by_id(issue.section_id or "")
        if section is None:
            return None
        field = (issue.field or "").casefold()
        known = KNOWN_FIELDS.get(section.name.casefold(), set())
        if issue.field and field not in known and field != "maximumaltitude":
            return (
                self.event_form.advanced_section
                if section.section_type is SectionType.EVENTINFO
                else self.stage_form.advanced_section
            )
        if section.section_type is SectionType.EVENTINFO:
            return None
        if field in {
            "maxspeed",
            "maxspeedwarningdistance",
            "maxspeedwarningtrigger",
            "maxspeedwarninginstruction",
            "maxspeedexceededinstruction",
        }:
            return self.stage_form.speed_box
        if field == "condition":
            return self.stage_form.conditions_box
        if field in {
            "entersysteminstruction",
            "approachbodyinstruction",
            "lastlegmessage",
        }:
            return self.stage_form.travel_box
        message = issue.message.casefold()
        if not issue.field and ("unrecognized" in message or "unknown" in message):
            return (
                self.event_form.advanced_section
                if section.section_type is SectionType.EVENTINFO
                else self.stage_form.advanced_section
            )
        return None

    def _update_collapsible_validation(self, issues: list[ValidationIssue]) -> None:
        collapsible = (
            self.event_form.advanced_section,
            self.stage_form.travel_box,
            self.stage_form.speed_box,
            self.stage_form.conditions_box,
            self.stage_form.advanced_section,
        )
        counts = {section: 0 for section in collapsible}
        for issue in issues:
            if issue.severity is not Severity.ERROR or issue.section_id != self.current_section_id:
                continue
            target = self._collapsible_for_issue(issue)
            if target is not None:
                counts[target] += 1
        for section, count in counts.items():
            section.set_validation_error_count(count)

    def _jump_to_issue(self, item: QListWidgetItem) -> None:
        if item.data(VALIDATION_GROUP_ROLE):
            key = item.data(VALIDATION_GROUP_KEY_ROLE)
            if key in self._expanded_validation_groups:
                self._expanded_validation_groups.discard(key)
            else:
                self._expanded_validation_groups.add(key)
            self.refresh_validation_and_preview()
            for row in range(self.validation_list.count()):
                refreshed = self.validation_list.item(row)
                if refreshed.data(VALIDATION_GROUP_KEY_ROLE) == key:
                    self.validation_list.setCurrentItem(refreshed)
                    break
            return
        issue = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(issue, ValidationIssue):
            return
        if issue.section_id:
            self._select_navigation_section(issue.section_id)
        target = self._collapsible_for_issue(issue)
        if target is not None:
            target.set_expanded(True)
            if self.form_stack.currentIndex() == 1:
                self.stage_scroll.ensureWidgetVisible(target)

    def _update_title(self) -> None:
        name = self.project_path.name if self.project_path else "Untitled"
        marker = "*" if self.dirty else ""
        self.setWindowTitle(f"{marker}{name} — {APP_DISPLAY_NAME}")
        if hasattr(self, "project_version_label"):
            if self.project.time_trial_version <= 0 or not self.project.last_saved_at:
                version_text = "Time trial not saved yet"
            else:
                version_text = (
                    f"Time-trial version {self.project.time_trial_version} · Last saved "
                    f"{format_saved_at(self.project.last_saved_at)}"
                )
            if self.dirty:
                version_text += " · unsaved changes"
            self.project_version_label.setText(version_text)
        if hasattr(self, "course_window") and self.course_window is not None:
            self.course_window.setWindowTitle(
                f"{name} — EDTT Definer Course view"
            )

    def _select_section_from_course(self, section_id: str) -> None:
        self._select_navigation_section(section_id)

    def _select_navigation_section(self, section_id: str) -> None:
        owner = self._route_section_owner(section_id)
        if owner in self._collapsed_route_sections:
            self._collapsed_route_sections.discard(owner)
            self.refresh_navigation(section_id)
            return
        for row in range(self.navigation.count()):
            item = self.navigation.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == section_id:
                self.navigation.setCurrentRow(row)
                return

    def _toggle_course_view_window(self) -> None:
        if self._course_detached:
            self._dock_course_view()
        else:
            self._pop_out_course_view()

    def _pop_out_course_view(self) -> None:
        if self._course_detached:
            if self.course_window is not None:
                self.course_window.show()
                self.course_window.raise_()
                self.course_window.activateWindow()
            return
        if getattr(self, "course_window", None) is None:
            self.course_window = DetachedCourseWindow(self)
            self.course_window.dock_requested.connect(self._dock_course_view)
            self.course_window.fit_requested.connect(self.course_view.fit_button.click)
        self.course_page_layout.removeWidget(self.course_view)
        self.course_window.content_layout.addWidget(self.course_view)
        self.course_placeholder.setVisible(True)
        self.course_view.set_detached(True)
        self.course_view.canvas.set_follow_live(False)
        self.course_window.showMaximized()
        self.course_window.raise_()
        self.course_window.activateWindow()
        self._course_detached = True
        self.course_window.fit_after_resize()

    def _dock_course_view(self) -> None:
        window = getattr(self, "course_window", None)
        if window is None or not self._course_detached:
            return
        window.content_layout.removeWidget(self.course_view)
        self.course_page_layout.insertWidget(0, self.course_view, 1)
        self.course_placeholder.setVisible(False)
        self.course_view.set_detached(False)
        window.hide()
        self._course_detached = False

    def _choose_vehicle_conversion(self) -> VehicleConversionPlan | None:
        dialog = RaceConversionDialog(self.project.document, self)
        self.tooltip_filter.register_existing(dialog)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.conversion_plan()

    def convert_whole_race(self) -> None:
        plan = self._choose_vehicle_conversion()
        if plan is None or not plan.changes:
            return
        selected_id = self.current_section_id
        apply_vehicle_conversion(self.project.document, plan)
        self.dirty = True
        self.refresh_navigation(selected_id)
        self.refresh_validation_and_preview()
        self._update_title()
        self._update_capture_buttons()
        self.statusBar().showMessage(
            f"Converted {len(plan.changes)} field(s) for a {plan.target.label} race. "
            "Review conditions and Maximum ship size.",
            10000,
        )

    def _set_automatic_update_checks(self, enabled: bool) -> None:
        self.settings.setValue("updates/check_at_startup", bool(enabled))
        if enabled and hasattr(self, "update_timer"):
            self.update_timer.start(0)
        elif hasattr(self, "update_timer"):
            self.update_timer.stop()

    def _automatic_update_check(self) -> None:
        if self.automatic_update_action.isChecked():
            self.check_for_updates(manual=False)

    def check_for_updates(self, *, manual: bool) -> None:
        previous_mode = self._update_check_is_manual
        self._update_check_is_manual = manual
        if self.update_client.check():
            if manual:
                self.statusBar().showMessage("Checking GitHub for updates…")
            return
        self._update_check_is_manual = previous_mode
        if manual:
            QMessageBox.information(
                self,
                "Update check in progress",
                "EDTT Definer is already checking GitHub for updates.",
            )

    def _update_check_succeeded(self, release: ReleaseInfo) -> None:
        manual = self._update_check_is_manual
        self._update_check_is_manual = False
        if not is_newer_release(release):
            if manual:
                QMessageBox.information(
                    self,
                    "No update available",
                    f"{APP_DISPLAY_NAME} is the latest stable release.",
                )
            return
        skipped = self.settings.value("updates/skipped_version", "", str)
        if not manual and skipped == release.normalized_version:
            return
        choice = self._show_update_available(release)
        if choice == "open":
            QDesktopServices.openUrl(QUrl(release.html_url))
        elif choice == "skip":
            self.settings.setValue("updates/skipped_version", release.normalized_version)

    def _update_check_failed(self, message: str) -> None:
        manual = self._update_check_is_manual
        self._update_check_is_manual = False
        if manual:
            QMessageBox.warning(self, "Update check failed", message)

    def _show_update_available(self, release: ReleaseInfo) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("EDTT Definer update available")
        box.setText(f"{release.title} is available.")
        box.setInformativeText(
            f"You are using v{DISPLAY_VERSION}. EDTT Definer can open the GitHub release page, "
            "but it will never download or install an update automatically."
        )
        open_button = box.addButton("Open release page", QMessageBox.ButtonRole.AcceptRole)
        later_button = box.addButton("Remind later", QMessageBox.ButtonRole.RejectRole)
        skip_button = box.addButton("Skip this version", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(later_button)
        box.setEscapeButton(later_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is open_button:
            return "open"
        if clicked is skip_button:
            return "skip"
        return "later"

    def show_about(self) -> None:
        existing = getattr(self, "about_dialog", None)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        self.about_dialog = AboutDialog(self)
        self.about_dialog.show()

    def _refresh_trace_status(self) -> None:
        self.course_view.set_trace_status(
            self.trace_recorder.state,
            self.trace_recorder.status,
            self.trace_recorder.dirty,
        )

    def _confirm_trace_discard(self) -> bool:
        if not self.trace_recorder.dirty:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Unsaved race line")
        box.setText("The recorded race line has not been saved.")
        box.setInformativeText(
            "Save it as an EDTT trace or CSV before replacing or closing it?"
        )
        save_button = box.addButton("Save trace…", QMessageBox.ButtonRole.AcceptRole)
        discard_button = box.addButton(QMessageBox.StandardButton.Discard)
        cancel_button = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_button:
            return self.save_trace()
        if clicked is discard_button:
            return True
        return False

    def start_trace_recording(self) -> None:
        if not self._confirm_trace_discard():
            return
        group = self.course_view.current_body_group
        radius = self.course_view.current_radius_km
        if group is None or radius is None:
            QMessageBox.warning(
                self,
                "Cannot record race line",
                "Select a course body with a valid positive BodyRadius before recording.",
            )
            return
        try:
            self.trace_recorder.start(
                system=group.system_name,
                body=group.body_name,
                radius_km=radius,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Cannot record race line", str(exc))
            return
        self.course_view.set_trace(self.trace_recorder.trace)
        snapshot = (
            self.live_result.snapshot
            if self.live_result.state is LiveState.LIVE
            else None
        )
        if self.trace_recorder.consume(snapshot):
            self.course_view.set_trace(self.trace_recorder.trace)
        self._refresh_trace_status()
        self.statusBar().showMessage("Race-line recording started.", 5000)

    def toggle_trace_pause(self) -> None:
        if self.trace_recorder.state is TraceState.RECORDING:
            self.trace_recorder.pause()
        elif self.trace_recorder.state is TraceState.PAUSED:
            self.trace_recorder.resume()
        self._refresh_trace_status()

    def stop_trace_recording(self) -> None:
        self.trace_recorder.stop()
        self._refresh_trace_status()
        self.statusBar().showMessage("Race-line recording stopped.", 5000)

    def clear_trace(self) -> None:
        if not self._confirm_trace_discard():
            return
        self.trace_recorder.clear()
        self.course_view.set_trace(self.trace_recorder.trace)
        self._refresh_trace_status()

    def open_trace(self, path: str | None = None) -> None:
        if not self._confirm_trace_discard():
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self,
                "Open race line",
                "",
                "Race-line files (*.edtttrace.json *.csv);;EDTT trace (*.edtttrace.json);;"
                "EDCoPilot / RaceViz trace (*.csv);;All files (*)",
            )
        if not path:
            return
        source = Path(path)
        try:
            if source.name.casefold().endswith(".edtttrace.json"):
                trace = load_trace_json(source)
            else:
                trace = load_trace_csv(
                    source, fallback_radius_km=self.course_view.current_radius_km
                )
                group = self.course_view.current_body_group
                if group is not None:
                    # EDCoPilot CSV has no System/Body columns. Bind it to the
                    # body selected by the author so it can be projected safely.
                    trace.system = group.system_name
                    trace.body = group.body_name
            self.trace_recorder.replace(trace, dirty=False)
            self.course_view.set_trace(trace)
            self._refresh_trace_status()
            self.statusBar().showMessage(f"Opened race line {source}", 7000)
        except Exception as exc:
            QMessageBox.critical(
                self, "Open race line failed", f"Could not open the trace:\n{exc}"
            )

    def save_trace(self, path: str | None = None) -> bool:
        if self.trace_recorder.trace.point_count == 0:
            QMessageBox.information(self, "No race line", "There is no race line to save.")
            return False
        if path is None:
            path, selected_filter = QFileDialog.getSaveFileName(
                self,
                "Save race line",
                "",
                "EDTT trace (*.edtttrace.json);;RaceViz / EDCoPilot CSV (*.csv)",
            )
        else:
            selected_filter = ""
        if not path:
            return False
        try:
            if path.casefold().endswith(".csv") or "CSV" in selected_filter:
                if not path.casefold().endswith(".csv"):
                    path += ".csv"
                save_trace_csv(self.trace_recorder.trace, path)
            else:
                if not path.casefold().endswith(".edtttrace.json"):
                    path += ".edtttrace.json"
                save_trace_json(self.trace_recorder.trace, path)
            self.trace_recorder.mark_saved()
            self._refresh_trace_status()
            self.statusBar().showMessage(f"Saved race line {path}", 7000)
            return True
        except Exception as exc:
            QMessageBox.critical(
                self, "Save race line failed", f"Could not save the trace:\n{exc}"
            )
            return False

    def _confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        result = QMessageBox.question(
            self, "Unsaved changes", "Discard the unsaved project changes?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return result == QMessageBox.StandardButton.Discard

    def new_project(self) -> None:
        if self._confirm_discard() and self._confirm_trace_discard():
            self._set_project(ProjectData.new(), None, dirty=False)

    def open_file(self, path: str | None = None) -> None:
        if not self._confirm_discard():
            return
        if not self._confirm_trace_discard():
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, "Open time trial", "",
                "Time trials (*.edttc.json *.export.txt);;"
                "Time trial projects (*.edttc.json);;EDCoPilot exports (*.export.txt *.txt);;All files (*)",
            )
        if not path:
            return
        source = Path(path)
        try:
            if source.name.lower().endswith(".edttc.json"):
                project = load_project(source)
                project_path = source
            else:
                project = project_from_document(
                    load_document(source), last_export_path=str(source)
                )
                project_path = None
            self._set_project(project, project_path, dirty=False)
            self._add_recent(source)
        except Exception as exc:
            QMessageBox.critical(self, "Open failed", f"Could not open the file:\n{exc}")

    def save_project(self) -> bool:
        if self.project_path is None:
            return self.save_project_as()
        try:
            save_project(self.project, self.project_path)
            self.dirty = False
            self._update_title()
            self.refresh_validation_and_preview()
            self._add_recent(self.project_path)
            self.statusBar().showMessage(
                "Editable JSON project saved. Use 'Create EDCoPilot TXT' for the file imported by EDCoPilot.",
                10000,
            )
            return True
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", f"Could not save the project:\n{exc}")
            return False

    def save_project_as(self) -> bool:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save editable project — not an EDCoPilot import file",
            "",
            "Editor project (*.edttc.json)",
        )
        if not path:
            return False
        if not path.lower().endswith(".edttc.json"):
            path += ".edttc.json"
        previous_path = self.project_path
        self.project_path = Path(path)
        if self.save_project():
            return True
        self.project_path = previous_path
        self._update_title()
        return False

    def _save_before_export(self) -> bool:
        if (
            not self.dirty
            and self.project_path is not None
            and self.project.time_trial_version > 0
            and self.project.last_saved_at
        ):
            return True
        message = QMessageBox(self)
        message.setIcon(QMessageBox.Icon.Information)
        message.setWindowTitle("Save project before export")
        message.setText("Save the editable time-trial project before creating the EDCoPilot TXT.")
        message.setInformativeText(
            "This assigns the next time-trial version and timestamp so the TXT can be "
            "matched to the saved project."
        )
        save_button = message.addButton("Save and export", QMessageBox.ButtonRole.AcceptRole)
        cancel_button = message.addButton(QMessageBox.StandardButton.Cancel)
        message.setDefaultButton(cancel_button)
        message.setEscapeButton(cancel_button)
        message.exec()
        if message.clickedButton() is not save_button:
            return False
        return self.save_project()

    def export_file(self) -> None:
        issues = validate_project(self.project)
        if has_errors(issues):
            count = sum(issue.severity is Severity.ERROR for issue in issues)
            QMessageBox.warning(
                self, "Export blocked",
                f"Fix the {count} validation error(s) shown in the Validation tab before exporting.",
            )
            return
        mismatch = start_vehicle_mismatch(self.project.document)
        if mismatch is not None and not self._confirm_vehicle_mismatch_export(mismatch):
            return
        if not self._save_before_export():
            return
        initial = self.settings.value(
            "export/last_path", self.project.last_export_path or "", str
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Create EDCoPilot import TXT",
            initial,
            "EDCoPilot import file (*.export.txt)",
        )
        if not path:
            return
        if not path.lower().endswith(".export.txt"):
            path += ".export.txt"
        try:
            save_project_export(self.project, path)
            self.settings.setValue("export/last_path", path)
            self.statusBar().showMessage(f"Exported {path}", 8000)
            QMessageBox.information(
                self,
                "EDCoPilot TXT created",
                f"Import this file in EDCoPilot:\n{path}\n\n"
                "The editable *.edttc.json project file is not an EDCoPilot import file.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Export failed", f"Could not export the file:\n{exc}")

    def _confirm_vehicle_mismatch_export(self, mismatch: StartVehicleMismatch) -> bool:
        message = QMessageBox(self)
        message.setIcon(QMessageBox.Icon.Warning)
        message.setWindowTitle("Race vehicle mismatch")
        message.setText("Race Type and the Start Player State do not match.")
        message.setInformativeText(
            f"Event Info uses RaceType={mismatch.race_type}.\n"
            f"Start uses PlayerState={mismatch.player_state}, which belongs to "
            f"RaceType={mismatch.player_state_race_type}.\n\n"
            "Double-check the intended vehicle. Do you still want to create the EDCoPilot TXT?"
        )
        export_button = message.addButton(
            "Export anyway", QMessageBox.ButtonRole.AcceptRole
        )
        cancel_button = message.addButton(QMessageBox.StandardButton.Cancel)
        message.setDefaultButton(cancel_button)
        message.setEscapeButton(cancel_button)
        message.exec()
        return message.clickedButton() is export_button

    def _default_waypoint_state(self) -> str:
        event = self.project.document.event_info
        race_type = event.get("RaceType") if event else "SHIP"
        mapping = {"SHIP": "ShipPass", "FIGHTER": "Fighter", "SRV": "SRV", "ONFOOT": "OnFoot"}
        if not self.project.document.waypoints and self.project.document.start:
            start_state = self.project.document.start.get("PlayerState")
            if start_state in {"ShipFlyingStart", "FighterFlyingStart"}:
                return start_state
        return mapping.get(race_type, "ShipPass")

    def add_waypoint(self) -> SectionNode:
        active_waypoint = self._current_waypoint()
        previous = active_waypoint
        if previous is None and self.project.document.waypoints:
            previous = self.project.document.waypoints[-1].section
        section = self.project.document.add_waypoint(
            self._default_waypoint_state(),
            after_node_id=active_waypoint.node_id if active_waypoint else None,
        )
        metadata = StageMetadata(
            altitude_mode=AltitudeMode.MAXIMUM,
        )
        if previous is not None:
            previous_metadata = self.project.stage_metadata.get(previous.node_id, StageMetadata())
            if inferred_altitude_mode(previous, previous_metadata) is AltitudeMode.MAXIMUM:
                metadata.maximum_altitude = inferred_maximum_altitude(previous, previous_metadata)
                apply_maximum_altitude(section, metadata.maximum_altitude)
        self.project.stage_metadata[section.node_id] = metadata
        self.dirty = True
        self.refresh_navigation(section.node_id)
        self.refresh_validation_and_preview()
        self._update_title()
        return section

    def _current_waypoint(self) -> SectionNode | None:
        section = self.project.document.section_by_id(self.current_section_id or "")
        return section if section and section.section_type is SectionType.WAYPOINT else None

    def _selected_waypoints(self) -> list[SectionNode]:
        if self._is_navigation_divider(self.navigation.currentItem()):
            return []
        selected_ids = {
            item.data(Qt.ItemDataRole.UserRole)
            for item in self.navigation.selectedItems()
        }
        selected = [
            waypoint.section
            for waypoint in self.project.document.waypoints
            if waypoint.section.node_id in selected_ids
        ]
        if selected:
            return selected
        current = self._current_waypoint()
        return [current] if current is not None else []

    def _waypoint_route_label(self, section: SectionNode) -> str:
        waypoints = [waypoint.section for waypoint in self.project.document.waypoints]
        try:
            number = waypoints.index(section) + 1
        except ValueError:
            return "Unknown waypoint"
        name = self.project.metadata_for(section.node_id).display_name.strip()
        return f"Waypoint {number}" + (f" — {name}" if name else "")

    @staticmethod
    def _copied_separator_label(label: str, used_labels: set[str]) -> str:
        label = label.strip()
        if not label:
            return ""
        numbered = re.fullmatch(
            r"(.*?\b(?:lap|section)\s*)(\d+)(.*)", label, re.IGNORECASE,
        )
        if numbered:
            prefix, raw_number, suffix = numbered.groups()
            number = int(raw_number) + 1
            candidate = f"{prefix}{number}{suffix}"
            while candidate.casefold() in used_labels:
                number += 1
                candidate = f"{prefix}{number}{suffix}"
        else:
            candidate = f"{label} (copy)"
            copy_number = 2
            while candidate.casefold() in used_labels:
                candidate = f"{label} (copy {copy_number})"
                copy_number += 1
        used_labels.add(candidate.casefold())
        return candidate

    def edit_section_separator(self) -> None:
        section = self._current_waypoint()
        if section is None:
            return
        metadata = self.project.metadata_for(section.node_id)
        previous = metadata.separator_before.strip()
        label, accepted = QInputDialog.getText(
            self,
            "Lap / section divider",
            "Divider shown before this waypoint (leave blank to remove):",
            text=previous,
        )
        if not accepted:
            return
        label = label.strip()
        if label == previous:
            return
        selected_ids = [item.node_id for item in self._selected_waypoints()]
        metadata.separator_before = label
        if not previous or not label:
            self._collapsed_route_sections.discard(section.node_id)
        self.dirty = True
        self.refresh_navigation(
            section.node_id,
            selected_ids=selected_ids if not label else None,
            select_divider_for=section.node_id if label else None,
        )
        self.refresh_validation_and_preview()
        self._update_title()
        action = "Added" if label and not previous else "Updated" if label else "Removed"
        self.statusBar().showMessage(f"{action} lap/section divider.", 5000)

    def toggle_selected_section_collapsed(self) -> None:
        item = self.navigation.currentItem()
        if not self._is_navigation_divider(item):
            return
        divider_id = item.data(NAV_TARGET_ROLE)
        members = self._route_section_waypoints(divider_id)
        if not members:
            return
        label = self.project.metadata_for(divider_id).separator_before.strip()
        if divider_id in self._collapsed_route_sections:
            self._collapsed_route_sections.discard(divider_id)
            action = "Expanded"
        else:
            self._collapsed_route_sections.add(divider_id)
            action = "Collapsed"
        self.refresh_navigation(
            divider_id,
            select_divider_for=divider_id,
        )
        self.statusBar().showMessage(
            f"{action} {label} ({len(members)} waypoint(s)).",
            5000,
        )

    def _confirm_reverse_waypoints(self, sections: list[SectionNode]) -> bool:
        labels = [self._waypoint_route_label(section) for section in sections]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Reverse selected waypoints?")
        box.setText(f"Reverse {len(sections)} selected waypoints?")
        box.setInformativeText(
            "Before:\n"
            + " → ".join(labels)
            + "\n\nAfter:\n"
            + " → ".join(reversed(labels))
            + "\n\nOnly waypoint order changes. Gate endpoints, heading/direction "
            "conditions, and spoken instructions are not rewritten; review them "
            "for the reverse direction."
        )
        reverse_button = box.addButton("Reverse", QMessageBox.ButtonRole.AcceptRole)
        cancel_button = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel_button)
        box.setEscapeButton(cancel_button)
        box.exec()
        return box.clickedButton() is reverse_button

    def reverse_selected_waypoints(self) -> None:
        sections = self._selected_waypoints()
        if len(sections) < 2:
            QMessageBox.information(
                self,
                "Select a waypoint range",
                "Select at least two consecutive waypoints to reverse.",
            )
            return
        all_waypoints = [
            waypoint.section for waypoint in self.project.document.waypoints
        ]
        indexes = [all_waypoints.index(section) for section in sections]
        if indexes != list(range(indexes[0], indexes[-1] + 1)):
            QMessageBox.information(
                self,
                "Select one continuous range",
                "Reverse requires consecutive waypoints. Use Shift to select one continuous lap or section.",
            )
            return
        if not self._confirm_reverse_waypoints(sections):
            return

        self._sync_current_stage_metadata()
        separator_slots = [
            self.project.metadata_for(section.node_id).separator_before
            for section in sections
        ]
        selected_ids = [section.node_id for section in sections]
        active_id = (
            self.current_section_id
            if self.current_section_id in selected_ids
            else selected_ids[0]
        )
        if not self.project.document.reverse_waypoints(selected_ids):
            return
        for section, separator in zip(
            reversed(sections), separator_slots, strict=True,
        ):
            self.project.metadata_for(section.node_id).separator_before = separator

        self.dirty = True
        self.refresh_navigation(active_id, selected_ids=selected_ids)
        self.refresh_validation_and_preview()
        self._update_title()
        self.statusBar().showMessage(
            f"Reversed {len(sections)} waypoint(s). Review direction-specific content.",
            8000,
        )

    def duplicate_waypoint(self) -> None:
        duplicating_section = self._is_navigation_divider(
            self.navigation.currentItem()
        )
        section_label = ""
        if duplicating_section:
            divider = self._current_waypoint()
            if divider is None:
                return
            sources = self._route_section_waypoints(divider.node_id)
            section_label = self.project.metadata_for(
                divider.node_id
            ).separator_before.strip()
        else:
            sources = self._selected_waypoints()
        if not sources:
            return
        self._sync_current_stage_metadata()
        duplicates = self.project.document.duplicate_waypoints(
            source.node_id for source in sources
        )
        if not duplicates:
            return
        used_separator_labels = {
            metadata.separator_before.strip().casefold()
            for metadata in self.project.stage_metadata.values()
            if metadata.separator_before.strip()
        }
        for source, duplicate in zip(sources, duplicates, strict=True):
            source_metadata = deepcopy(self.project.metadata_for(source.node_id))
            if source_metadata.display_name.strip():
                source_metadata.display_name = f"{source_metadata.display_name.strip()} (copy)"
            source_metadata.separator_before = self._copied_separator_label(
                source_metadata.separator_before,
                used_separator_labels,
            )
            self.project.stage_metadata[duplicate.node_id] = source_metadata
            if source.node_id in self.project.capture_metadata:
                self.project.capture_metadata[duplicate.node_id] = deepcopy(
                    self.project.capture_metadata[source.node_id]
                )
        current_index = next(
            (
                index for index, source in enumerate(sources)
                if source.node_id == self.current_section_id
            ),
            0,
        )
        selected_ids = [duplicate.node_id for duplicate in duplicates]
        self.dirty = True
        self.refresh_navigation(
            duplicates[current_index].node_id,
            selected_ids=selected_ids,
        )
        self.refresh_validation_and_preview()
        self._update_title()
        if duplicating_section:
            message = (
                f"Duplicated section {section_label} "
                f"({len(duplicates)} waypoint(s))."
            )
        else:
            message = f"Duplicated {len(duplicates)} waypoint(s) as one group."
        self.statusBar().showMessage(message, 5000)

    def delete_waypoint(self) -> None:
        if self._is_navigation_divider(self.navigation.currentItem()):
            section = self._current_waypoint()
            if section is None:
                return
            metadata = self.project.metadata_for(section.node_id)
            if not metadata.separator_before:
                return
            metadata.separator_before = ""
            self._collapsed_route_sections.discard(section.node_id)
            self.dirty = True
            self.refresh_navigation(section.node_id)
            self.refresh_validation_and_preview()
            self._update_title()
            self.statusBar().showMessage("Deleted lap/section divider.", 5000)
            return

        sections = self._selected_waypoints()
        if not sections:
            return
        waypoints = [waypoint.section for waypoint in self.project.document.waypoints]
        if len(sections) > 1:
            answer = QMessageBox.question(
                self,
                "Delete selected waypoints?",
                f"Delete the {len(sections)} selected waypoints and their editor-only metadata?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        first_index = min(waypoints.index(section) for section in sections)
        removed = 0
        for section in sections:
            if self.project.document.remove_waypoint(section.node_id):
                self.project.stage_metadata.pop(section.node_id, None)
                self.project.capture_metadata.pop(section.node_id, None)
                self._collapsed_route_sections.discard(section.node_id)
                removed += 1
        if not removed:
            return
        remaining = [waypoint.section for waypoint in self.project.document.waypoints]
        if remaining:
            next_section = remaining[min(first_index, len(remaining) - 1)]
        else:
            end = self.project.document.end
            start = self.project.document.start
            event_info = self.project.document.event_info
            next_section = (
                end.section
                if end is not None
                else start.section
                if start is not None
                else event_info.section
                if event_info is not None
                else None
            )
        self.dirty = True
        self.current_section_id = next_section.node_id if next_section is not None else None
        self.refresh_navigation(self.current_section_id)
        self.refresh_validation_and_preview()
        self._update_title()
        self.statusBar().showMessage(f"Deleted {removed} waypoint(s).", 5000)

    def move_waypoint(self, direction: int) -> None:
        sections = self._selected_waypoints()
        if not sections:
            return
        selected_ids = [section.node_id for section in sections]
        active_id = (
            self.current_section_id
            if self.current_section_id in selected_ids
            else selected_ids[0]
        )
        if self.project.document.move_waypoints(selected_ids, direction):
            self.dirty = True
            self.refresh_navigation(active_id, selected_ids=selected_ids)
            self.refresh_validation_and_preview()
            self._update_title()
            direction_label = "up" if direction < 0 else "down"
            self.statusBar().showMessage(
                f"Moved {len(sections)} waypoint(s) {direction_label}.", 5000
            )

    def _scheduled_live_update(self) -> None:
        # Hidden MainWindow instances are used by interaction tests and by some
        # embedders while they configure the editor. Avoid live-data prompts or
        # mutations until the actual application window is visible.
        if self.isVisible():
            self._pull_live_update()

    def _pull_live_update(self) -> None:
        result = self.live_reader.poll()
        self.live_watcher.refresh_paths()
        self._display_live_result(result)
        if result.state is LiveState.LIVE:
            self.live_stale_timer.start(
                max(1000, round(self.live_reader.stale_after * 1000))
            )
        else:
            self.live_stale_timer.stop()

    def _mark_live_stale(self) -> None:
        if (
            self.live_result.state is not LiveState.LIVE
            or self._last_live_map_snapshot is None
        ):
            return
        self._display_live_result(
            LiveResult(
                LiveState.STALE,
                self._last_live_map_snapshot,
                "No Status.json change has been detected recently; retaining the last valid reading.",
            )
        )

    def _map_snapshot_for_result(self, result: LiveResult) -> LocationSnapshot | None:
        if result.state is LiveState.NO_COORDINATES:
            return None
        if result.state in {LiveState.LIVE, LiveState.STALE} and result.snapshot:
            if (
                result.snapshot.has_coordinates
                and result.snapshot.flag_has_lat_long is not False
            ):
                return result.snapshot
        return self._last_live_map_snapshot

    def _display_live_result(self, result: LiveResult) -> None:
        self.live_result = result
        if (
            result.state in {LiveState.LIVE, LiveState.STALE}
            and result.snapshot is not None
            and result.snapshot.has_coordinates
            and result.snapshot.flag_has_lat_long is not False
        ):
            self._last_live_map_snapshot = result.snapshot
        elif result.state is LiveState.NO_COORDINATES:
            self._last_live_map_snapshot = None
        self.live_status.setText(result.message)
        self._refresh_live_status_style()
        snapshot = result.snapshot
        for key, label in self.live_labels.items():
            value = getattr(snapshot, key, None) if snapshot else None
            if isinstance(value, Decimal):
                value = format(value, "f")
            if key == "body_radius_km" and value not in (None, "") and snapshot:
                value = f"{value} km ({snapshot.body_radius_source or 'local'})"
            label.setText(str(value) if value not in (None, "") else "—")
        self._persist_radius_cache()
        if snapshot is not None:
            self._consider_radius_for_selected(snapshot)
        trace_snapshot = snapshot if result.state is LiveState.LIVE else None
        trace_changed = self.trace_recorder.consume(trace_snapshot)
        self.course_view.set_live_snapshot(self._map_snapshot_for_result(result))
        if trace_changed:
            # The panel holds the same mutable RaceTrace, but explicitly setting
            # it keeps this contract clear for alternate panel implementations.
            self.course_view.set_trace(self.trace_recorder.trace)
        self._refresh_trace_status()
        self._update_capture_buttons()

    def _refresh_live_status_style(self) -> None:
        roles = {
            LiveState.LIVE: "success",
            LiveState.NO_COORDINATES: "warning",
            LiveState.STALE: "muted",
            LiveState.MISSING: "error",
            LiveState.INVALID: "warning",
        }
        color = semantic_color(roles[self.live_result.state], self).name()
        self.live_status.setStyleSheet(f"font-weight: 600; color: {color};")

    def _persist_radius_cache(self) -> None:
        cache = self.live_reader.radius_cache
        if cache.dirty:
            self.settings.setValue("body_radius_cache", cache.to_json())
            cache.mark_clean()

    def _selected_stage_section(self) -> SectionNode | None:
        section = self.project.document.section_by_id(self.current_section_id or "")
        if section is None or section.section_type is SectionType.EVENTINFO:
            return None
        return section

    def _body_radius_manually_edited(self) -> None:
        section = self._selected_stage_section()
        if section is None:
            return
        metadata = dict(self.project.capture_metadata.get(section.node_id, {}))
        value = self.stage_form.body_radius.text().strip()
        if value:
            metadata["body_radius_km"] = value
            metadata["body_radius_source"] = "Manual"
            self.stage_form.set_body_radius_source("Manual")
        else:
            metadata.pop("body_radius_km", None)
            metadata.pop("body_radius_source", None)
            self.stage_form.set_body_radius_source(None)
        if metadata:
            self.project.capture_metadata[section.node_id] = metadata
        else:
            self.project.capture_metadata.pop(section.node_id, None)

    def _radius_context(
        self,
        section: SectionNode,
        snapshot: LocationSnapshot | None,
    ) -> tuple[str, str] | None:
        stage_system = section.value("System").strip()
        stage_body = section.value("Body").strip()
        if stage_system and stage_body:
            return stage_system, stage_body
        if snapshot is None or not snapshot.system or not snapshot.body:
            return None
        if stage_system and normalize_name(stage_system) != normalize_name(snapshot.system):
            return None
        if stage_body and normalize_name(stage_body) != normalize_name(snapshot.body):
            return None
        return stage_system or snapshot.system, stage_body or snapshot.body

    def _consider_radius_for_selected(self, snapshot: LocationSnapshot) -> None:
        section = self._selected_stage_section()
        if (
            section is None
            or section.value("BodyRadius").strip()
            or not snapshot.capture_ready
        ):
            return
        context = self._radius_context(section, snapshot)
        if context is None:
            return
        if snapshot.body_radius_km is not None:
            self._apply_radius_to_section(
                section,
                format(snapshot.body_radius_km, "f"),
                snapshot.body_radius_source or "Journal",
            )
            return
        self._request_edsm_radius(section, *context, automatic=True)

    def find_radius_for_selected(self) -> None:
        section = self._selected_stage_section()
        if section is None:
            return
        if section.value("BodyRadius").strip():
            QMessageBox.information(
                self,
                "Body radius preserved",
                "This stage already has a Body radius. Clear it first if you want to replace it; "
                "EDTT Definer never overwrites an imported or manually entered value automatically.",
            )
            return
        snapshot = self.live_result.snapshot
        context = self._radius_context(section, snapshot)
        if context is None:
            QMessageBox.warning(
                self,
                "Cannot find body radius",
                "Enter both System and Body, or wait until the live game location provides them.",
            )
            return
        system, body = context
        snapshot_matches = (
            snapshot is not None
            and normalize_name(snapshot.system) == normalize_name(system)
            and normalize_name(snapshot.body) == normalize_name(body)
        )
        if snapshot_matches and snapshot and snapshot.body_radius_km is not None:
            self._apply_radius_to_section(
                section,
                format(snapshot.body_radius_km, "f"),
                snapshot.body_radius_source or "Journal",
            )
            return
        record = self.live_reader.radius_cache.get(
            system=system,
            body=body,
            system_address=snapshot.system_address if snapshot_matches and snapshot else None,
            body_id=snapshot.body_id if snapshot_matches and snapshot else None,
        )
        if record is not None:
            source = "EDSM cache" if record.origin == "edsm" else "Local cache"
            self._apply_radius_to_section(section, format(record.radius_km, "f"), source)
            return
        self._request_edsm_radius(section, system, body, automatic=False)

    def _apply_radius_to_section(
        self,
        section: SectionNode,
        radius_km: str,
        source: str,
    ) -> bool:
        if section.value("BodyRadius").strip():
            return False
        section.set_value("BodyRadius", radius_km)
        metadata = dict(self.project.capture_metadata.get(section.node_id, {}))
        metadata["body_radius_km"] = radius_km
        metadata["body_radius_source"] = source
        self.project.capture_metadata[section.node_id] = metadata
        if section.node_id == self.current_section_id and self.stage_form.section is section:
            self.stage_form.set_body_radius_value(radius_km, source)
        self.dirty = True
        self.refresh_validation_and_preview()
        self._update_title()
        self._update_capture_buttons()
        self.statusBar().showMessage(
            f"Body radius set to {radius_km} km from {source}.", 10000
        )
        return True

    def _request_edsm_radius(
        self,
        section: SectionNode,
        system: str,
        body: str,
        *,
        automatic: bool,
    ) -> None:
        key = (normalize_name(system), normalize_name(body))
        if not all(key):
            return
        if automatic and key in self._radius_lookup_attempted:
            return
        permission = self.settings.value("edsm_radius_permission", "ask", str)
        if permission != "always":
            if automatic and (
                key in self._radius_prompted
                or self._edsm_permission_prompt_active
            ):
                return
            if self._edsm_permission_prompt_active:
                return
            self._radius_prompted.add(key)
            self._edsm_permission_prompt_active = True
            try:
                decision = self._ask_edsm_permission(system, body)
            finally:
                self._edsm_permission_prompt_active = False
            if decision == "always":
                self.settings.setValue("edsm_radius_permission", "always")
            elif decision != "once":
                return
        self._radius_lookup_attempted.add(key)
        self._radius_lookup_targets.setdefault(key, set()).add(section.node_id)
        if not automatic:
            self._radius_explicit_requests.add(key)
        if self.edsm_client.lookup(system, body):
            self.statusBar().showMessage(
                f"Looking up {body} in {system} on EDSM…", 10000
            )

    def _ask_edsm_permission(self, system: str, body: str) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Allow EDSM radius lookup?")
        box.setText(
            f"No local radius was found for {body} in {system}.\n\n"
            "EDTT Definer can ask EDSM for the system's body list. This sends the "
            "system name to edsm.net; the body match is performed locally."
        )
        once = box.addButton("Allow once", QMessageBox.ButtonRole.AcceptRole)
        always = box.addButton("Always allow", QMessageBox.ButtonRole.YesRole)
        not_now = box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(once)
        box.exec()
        clicked = box.clickedButton()
        if clicked is always:
            return "always"
        if clicked is once:
            return "once"
        assert clicked is not_now or clicked is None
        return "not_now"

    def _edsm_radius_succeeded(self, system: str, body: str, radius_km: str) -> None:
        key = (normalize_name(system), normalize_name(body))
        snapshot = self.live_result.snapshot
        snapshot_matches = (
            snapshot is not None
            and normalize_name(snapshot.system) == key[0]
            and normalize_name(snapshot.body) == key[1]
        )
        self.live_reader.remember_radius(
            radius_km,
            origin="edsm",
            system=system,
            body=body,
            system_address=snapshot.system_address if snapshot_matches and snapshot else None,
            body_id=snapshot.body_id if snapshot_matches and snapshot else None,
        )
        self._persist_radius_cache()
        targets = self._radius_lookup_targets.pop(key, set())
        self._radius_explicit_requests.discard(key)
        applied = 0
        for node_id in targets:
            section = self.project.document.section_by_id(node_id)
            if section is None or section.section_type is SectionType.EVENTINFO:
                continue
            stage_system = section.value("System").strip()
            stage_body = section.value("Body").strip()
            if stage_system and normalize_name(stage_system) != key[0]:
                continue
            if stage_body and normalize_name(stage_body) != key[1]:
                continue
            applied += int(self._apply_radius_to_section(section, radius_km, "EDSM"))
        if not applied:
            self.statusBar().showMessage(
                f"EDSM returned {radius_km} km for {body}; no empty matching stage remained.",
                10000,
            )

    def _edsm_radius_failed(self, system: str, body: str, message: str) -> None:
        key = (normalize_name(system), normalize_name(body))
        self._radius_lookup_targets.pop(key, None)
        explicit = key in self._radius_explicit_requests
        self._radius_explicit_requests.discard(key)
        self.statusBar().showMessage(message, 12000)
        if explicit:
            QMessageBox.warning(self, "Body radius lookup failed", message)

    def reset_edsm_permission(self) -> None:
        self.settings.setValue("edsm_radius_permission", "ask")
        self._radius_prompted.clear()
        self._radius_lookup_attempted.clear()
        QMessageBox.information(
            self,
            "EDSM permission reset",
            "EDTT Definer will ask again before its next EDSM body-radius lookup.",
        )

    def _update_capture_buttons(self) -> None:
        ready = self.live_result.state is LiveState.LIVE and self.live_result.snapshot is not None
        selected = self.project.document.section_by_id(self.current_section_id or "")
        stage_selected = (
            selected is not None
            and selected.section_type is not SectionType.EVENTINFO
            and not self._is_navigation_divider(self.navigation.currentItem())
        )
        self.capture_button.setEnabled(ready and stage_selected)
        self.capture_add_button.setEnabled(ready)
        self.stage_form.capture_a_button.setEnabled(ready and stage_selected)
        self.stage_form.capture_b_button.setEnabled(ready and stage_selected)
        snapshot = self.live_result.snapshot
        gate_ready = (
            ready
            and stage_selected
            and snapshot is not None
            and snapshot.capture_ready
            and snapshot.heading is not None
            and bool(self.stage_form.body_radius.text().strip())
            and bool(self.stage_form.gate_width.text().strip())
        )
        self.stage_form.calculate_gate_button.setEnabled(gate_ready)
        self._update_waypoint_action_buttons()

    def _update_waypoint_action_buttons(self) -> None:
        if not hasattr(self, "waypoint_buttons"):
            return
        divider_selected = self._is_navigation_divider(
            self.navigation.currentItem()
        )
        selected = self._selected_waypoints()
        has_waypoints = bool(selected)
        for label in ("Move up", "Move down"):
            self.waypoint_buttons[label].setEnabled(has_waypoints)
        duplicate_button = self.waypoint_buttons["Duplicate"]
        duplicate_button.setEnabled(divider_selected or has_waypoints)
        duplicate_button.setText(
            "Duplicate section" if divider_selected else "Duplicate"
        )
        set_help_text(
            duplicate_button,
            HELP_TEXT[
                "duplicate_section" if divider_selected else "duplicate_waypoint"
            ],
        )
        delete_button = self.waypoint_buttons["Delete"]
        delete_button.setEnabled(divider_selected or has_waypoints)
        delete_button.setText("Delete section" if divider_selected else "Delete")
        set_help_text(
            delete_button,
            HELP_TEXT[
                "delete_section_separator" if divider_selected else "delete_waypoint"
            ],
        )
        self.waypoint_buttons["Section…"].setEnabled(
            self._current_waypoint() is not None
        )
        self.waypoint_buttons["Reverse"].setEnabled(len(selected) >= 2)

    def _previous_context(self, section: SectionNode) -> tuple[str, str, str]:
        stages = [stage.section for stage in ([self.project.document.start] if self.project.document.start else []) + self.project.document.waypoints + ([self.project.document.end] if self.project.document.end else [])]
        try:
            index = stages.index(section)
        except ValueError:
            return "", "", ""
        for previous in reversed(stages[:index]):
            system = previous.value("System")
            body = previous.value("Body")
            station = previous.value("Station")
            if system or body or station:
                return system, body, station
        return "", "", ""

    def capture_selected(self, endpoint: str | None) -> None:
        section = self.project.document.section_by_id(self.current_section_id or "")
        if section is None or section.section_type is SectionType.EVENTINFO:
            return
        self._capture_to(section, endpoint)

    def capture_and_add(self) -> None:
        if self.live_result.state is not LiveState.LIVE:
            return
        section = self.add_waypoint()
        self._capture_to(section, None)

    def calculate_gate_from_live(self) -> None:
        section = self.project.document.section_by_id(self.current_section_id or "")
        snapshot = self.live_result.snapshot
        if (
            section is None
            or section.section_type is SectionType.EVENTINFO
            or self.live_result.state is not LiveState.LIVE
            or snapshot is None
            or not snapshot.capture_ready
        ):
            QMessageBox.warning(self, "Cannot create gate", "Live planetary coordinates are required.")
            return
        if snapshot.heading is None:
            QMessageBox.warning(self, "Cannot create gate", "The live game data does not contain a heading.")
            return

        stage = Stage(section)
        try:
            gate = calculate_gate(
                snapshot.latitude,
                snapshot.longitude,
                snapshot.heading,
                self.stage_form.gate_width.text(),
                stage.get("BodyRadius"),
                self.stage_form.gate_forward_offset.text().strip() or "0",
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Cannot create gate", str(exc))
            return

        stage.position = Position(
            gate.latitude_a,
            gate.longitude_a,
            gate.latitude_b,
            gate.longitude_b,
            True,
        )
        inherited_system, inherited_body, inherited_station = self._previous_context(section)
        stage.set("System", snapshot.system or stage.get("System") or inherited_system)
        stage.set("Body", snapshot.body or stage.get("Body") or inherited_body)
        stage.set("Station", snapshot.station or stage.get("Station") or inherited_station)
        if snapshot.body_radius_km is not None:
            self._apply_radius_to_section(
                section,
                format(snapshot.body_radius_km, "f"),
                snapshot.body_radius_source or "Journal",
            )
        self._apply_live_altitude(section, snapshot)
        metadata = self._merged_snapshot_metadata(section, snapshot)
        metadata["calculated_gate"] = {
            "center_latitude": gate.center_latitude,
            "center_longitude": gate.center_longitude,
            "heading": gate.heading,
            "width_m": gate.width_m,
            "forward_offset_m": gate.forward_offset_m,
            "body_radius_km": gate.body_radius_km,
            "latitude_a": gate.latitude_a,
            "longitude_a": gate.longitude_a,
            "latitude_b": gate.latitude_b,
            "longitude_b": gate.longitude_b,
        }
        self.project.capture_metadata[section.node_id] = metadata
        self.dirty = True
        self.refresh_navigation(section.node_id)
        self.refresh_validation_and_preview()
        self._update_title()
        mode = "centered on the live position" if gate.forward_offset_m == "0" else f"{gate.forward_offset_m} m ahead"
        self.statusBar().showMessage(f"Created a {gate.width_m} m gate {mode}.", 10000)

    def convert_gate_to_point(self) -> None:
        section = self._selected_stage_section()
        if section is None:
            return
        position = Position.parse(section.value("Position"))
        if not position.is_gate:
            QMessageBox.warning(
                self, "Cannot convert gate", "The selected stage does not contain a gate."
            )
            return
        try:
            latitude, longitude = spherical_midpoint(
                position.latitude_a,
                position.longitude_a,
                position.latitude_b,
                position.longitude_b,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Cannot convert gate", str(exc))
            return

        answer = QMessageBox.question(
            self,
            "Convert gate to centered point",
            "Replace the selected gate with a point at its spherical midpoint?\n\n"
            f"Latitude: {latitude}\nLongitude: {longitude}\n\n"
            "The waypoint's proximity, altitude, instructions, conditions, name, and advanced entries "
            "will not be changed.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer is not QMessageBox.StandardButton.Yes:
            return

        original_position = position.format()
        section.set_value("Position", Position(latitude, longitude).format())
        metadata = dict(self.project.capture_metadata.get(section.node_id, {}))
        metadata["gate_midpoint_conversion"] = {
            "source_position": original_position,
            "latitude": latitude,
            "longitude": longitude,
        }
        self.project.capture_metadata[section.node_id] = metadata
        self.dirty = True
        self.refresh_navigation(section.node_id)
        self.refresh_validation_and_preview()
        self._update_title()
        self.statusBar().showMessage(
            f"Converted the gate to point {latitude}, {longitude}. Review Proximity before export.",
            10000,
        )

    def _capture_to(self, section: SectionNode, endpoint: str | None) -> None:
        snapshot = self.live_result.snapshot
        if (
            self.live_result.state is not LiveState.LIVE
            or snapshot is None
            or not snapshot.capture_ready
        ):
            return
        stage = Stage(section)
        latitude = format(snapshot.latitude, "f")
        longitude = format(snapshot.longitude, "f")
        position = stage.position
        if endpoint == "b":
            position.gate = True
            position.latitude_b = latitude
            position.longitude_b = longitude
        elif endpoint == "a":
            if self.stage_form.position_mode.currentText() == "Gate":
                position.gate = True
            position.latitude_a = latitude
            position.longitude_a = longitude
        elif position.is_gate:
            if position.latitude_a and not position.latitude_b:
                position.latitude_b = latitude
                position.longitude_b = longitude
            else:
                position.latitude_a = latitude
                position.longitude_a = longitude
        else:
            position = Position(latitude, longitude)
        stage.position = position
        inherited_system, inherited_body, inherited_station = self._previous_context(section)
        stage.set("System", snapshot.system or stage.get("System") or inherited_system)
        stage.set("Body", snapshot.body or stage.get("Body") or inherited_body)
        stage.set("Station", snapshot.station or stage.get("Station") or inherited_station)
        if snapshot.body_radius_km is not None:
            self._apply_radius_to_section(
                section,
                format(snapshot.body_radius_km, "f"),
                snapshot.body_radius_source or "Journal",
            )
        self._apply_live_altitude(section, snapshot)
        self.project.capture_metadata[section.node_id] = self._merged_snapshot_metadata(
            section, snapshot
        )
        self.dirty = True
        self.refresh_navigation(section.node_id)
        self.refresh_validation_and_preview()
        self._update_title()

    def _merged_snapshot_metadata(
        self,
        section: SectionNode,
        snapshot: LocationSnapshot,
    ) -> dict:
        existing = dict(self.project.capture_metadata.get(section.node_id, {}))
        radius_metadata = {
            key: existing[key]
            for key in ("body_radius_km", "body_radius_source")
            if key in existing
        }
        existing.update(snapshot.to_metadata())
        if snapshot.body_radius_km is None:
            for key in ("body_radius_km", "body_radius_source"):
                existing.pop(key, None)
            existing.update(radius_metadata)
        return existing

    def _apply_live_altitude(self, section: SectionNode, snapshot: LocationSnapshot) -> None:
        if snapshot.altitude is None:
            return
        metadata = self.project.metadata_for(section.node_id)
        mode = inferred_altitude_mode(section, metadata)
        if metadata.altitude_locked or mode is AltitudeMode.MAXIMUM:
            return
        if mode is AltitudeMode.NONE:
            metadata.altitude_mode = AltitudeMode.TARGET
            metadata.maximum_altitude = ""
            section.set_value("AltitudeProximity", "")
        section.set_value("Altitude", format(snapshot.altitude, "f"))

    def choose_journal_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose Elite Dangerous journal folder", str(self.live_reader.journal_directory))
        if path:
            self.live_reader.set_journal_directory(path)
            self.live_watcher.set_journal_directory(path)
            self._last_live_map_snapshot = None
            self.live_stale_timer.stop()
            self.course_view.set_live_snapshot(None)
            self.settings.setValue("journal_directory", path)
            self.live_change_timer.start()

    def _recent_paths(self) -> list[str]:
        value = self.settings.value("recent_files", [], list)
        return [str(path) for path in value]

    def _add_recent(self, path: Path) -> None:
        resolved = str(path.resolve())
        paths = [item for item in self._recent_paths() if item != resolved]
        paths.insert(0, resolved)
        self.settings.setValue("recent_files", paths[:10])
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        if self.recent_menu is None:
            return
        self.recent_menu.clear()
        paths = self._recent_paths()
        if not paths:
            empty = self.recent_menu.addAction("No recent files")
            empty.setEnabled(False)
            return
        for path in paths:
            action = self.recent_menu.addAction(path)
            action.triggered.connect(lambda _checked=False, selected=path: self.open_file(selected))

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._confirm_discard():
            event.ignore()
            return
        if not self._confirm_trace_discard():
            event.ignore()
            return
        self.trace_recorder.stop()
        self._dock_course_view()
        self.settings.setValue("window_geometry", self.saveGeometry())
        self.settings.setValue("window_state", self.saveState())
        self._persist_radius_cache()
        event.accept()
