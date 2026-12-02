import json
from pathlib import Path
from typing import Any
from functools import partial

from PyQt6.QtCore import Qt, pyqtSignal, QSize, QRect
from PyQt6.QtGui import QKeyEvent, QColor, QPainter, QBrush, QIcon
from PyQt6.QtWidgets import (
	QWidget, QFormLayout, QCheckBox, QLineEdit, QApplication, QListWidget, QListWidgetItem,
	QVBoxLayout, QPushButton, QLabel, QFileDialog, QHBoxLayout, QTabWidget, QSizePolicy, QSpinBox,
	QMessageBox, QComboBox, QStyle, QStyleOptionTab, QStylePainter, QTabBar,
)

import qavm.qavmapi.utils as qutils
import qavm.qavmapi.gui as gui_utils

from qavm.qavmapi import BaseSettings, BaseSettingsContainer, BaseSettingsEntry, SoftwareBaseSettings
from qavm.manager_plugin import PluginManager, SoftwareHandler, QAVMWorkspace

from qt_material import get_theme

import qavm.logs as logs
logger = logs.logger

# # TODO: move this to gui utils
# class CircleButton(QPushButton):
# 	def __init__(self, color: QColor, isBordered: bool = False, parent: QWidget | None = None):
# 		super().__init__(parent)
# 		self.setFixedSize(32, 32)
# 		self.color = color
# 		self.setCursor(Qt.CursorShape.PointingHandCursor)
# 		# self.setBordered(isBordered) # TODO: this doesn't work
		
# 	def paintEvent(self, event):
# 		painter = QPainter(self)
# 		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
# 		brush = QBrush(self.color)
# 		painter.setBrush(brush)
# 		painter.setPen(Qt.PenStyle.NoPen)
# 		diameter = min(self.width(), self.height())
# 		painter.drawEllipse(0, 0, diameter, diameter)

class ColorButton(QPushButton):
	def __init__(self, color: QColor, roundRadius: int, size: QSize = QSize(32, 32), parent=None):
		super().__init__(parent)

		self.color: QColor = color
		self.roundRadius: int = roundRadius

		self.isBordered: bool = False
		self.borderThickness: int = 2
		self.borderColor: str = 'black'
		
		self.setFixedSize(size)
		self.setStyleSheet(self._generateStyleSheet())
		self.setCursor(Qt.CursorShape.PointingHandCursor)

	def _generateStyleSheet(self) -> str:
		border = f"{self.borderThickness}px solid {self.borderColor}" if self.isBordered else "none"
		return f"""
			QPushButton {{
				background-color: {self.color.name()};
				border: {border};
				border-radius: {self.roundRadius}px;
			}}
		"""
	
	def SetBordered(self, bordered: bool):
		self.isBordered = bordered
		self.setStyleSheet(self._generateStyleSheet())

	def SetBorder(self, borderThickness: int = 2, borderColor: str = 'black'):
		self.borderThickness = borderThickness
		self.borderColor = borderColor
		self.setStyleSheet(self._generateStyleSheet())

	def SetColor(self, color: QColor):
		self.color = color
		self.setStyleSheet(self._generateStyleSheet())

	def SetRoundRadius(self, radius: int):
		self.roundRadius = radius
		self.setStyleSheet(self._generateStyleSheet())

class CenteredIconTabBar(QTabBar):
	"""
	Tab bar optimized for icon-only tabs (see experiments/tabwidget_hovericon.py).

	Custom-paints centered icons so qt_material stylesheets don't affect the icon layout.
	"""
	def __init__(self, parent=None):
		super().__init__(parent)
		self._tabIcons: dict[int, QIcon] = {}
		# Increase default icon dimensions to make theme icons more visible
		self.setIconSize(QSize(120, 80))

	def SetTabIcon(self, index: int, icon: QIcon, tooltip: str = ''):
		self._tabIcons[index] = icon
		# Keep the real tab text/icon empty because painting is custom.
		self.setTabText(index, '')
		self.setTabIcon(index, QIcon())
		if tooltip:
			self.setTabToolTip(index, tooltip)
		self.update()

	def paintEvent(self, event):
		painter = QStylePainter(self)
		for index in range(self.count()):
			option = QStyleOptionTab()
			self.initStyleOption(option, index)

			# Draw only the tab background/shape via the active style.
			shapeOption = QStyleOptionTab(option)
			shapeOption.text = ''
			shapeOption.icon = QIcon()
			painter.drawControl(QStyle.ControlElement.CE_TabBarTabShape, shapeOption)

			contentRect = self.style().subElementRect(QStyle.SubElement.SE_TabBarTabText, option, self)
			if not contentRect.isValid():
				contentRect = option.rect.adjusted(8, 4, -8, -4)

			self._drawCenteredIcon(painter, contentRect, self._tabIcons.get(index, QIcon()))

	def _drawCenteredIcon(self, painter: QPainter, rect: QRect, icon: QIcon):
		if icon.isNull():
			return
		iconSize = self.iconSize()
		maxWidth = min(iconSize.width(), rect.width())
		maxHeight = min(iconSize.height(), rect.height())
		pixmap = icon.pixmap(QSize(maxWidth, maxHeight))
		# On HiDPI/Retina displays the pixmap is rendered at the device pixel ratio, so pixmap.width()/
		# height() return physical pixels (e.g. 2x). Center using the logical (device-independent) size,
		# otherwise the icon is offset off-screen and appears clipped (only the lower-right part shows).
		logicalSize = pixmap.deviceIndependentSize()
		w = int(logicalSize.width())
		h = int(logicalSize.height())
		x = rect.x() + (rect.width() - w) // 2
		y = rect.y() + (rect.height() - h) // 2
		painter.drawPixmap(x, y, pixmap)

class QAVMGlobalSettings(BaseSettings):
	CONTAINER_DEFAULTS: dict[str, Any] = {
		# 'selected_software_uid': '',
		'app_theme': gui_utils.GetDefaultTheme(),
		'search_paths_global': [],
		# hideOnClose
		'workspace_last': {},  # legacy (snapshot of the last workspace), migrated to 'workspace_last_uid' by WorkspaceManager
		'workspace_last_uid': '',  # UID of the last opened workspace (see manager_workspaces)
		'search_paths_global_depth': 1, # How many levels of subfolders to include in global search paths
		'search_paths_global_dont_dive_after_match': True, # Whether to include subfolders of a matched search path in global search paths or not
		'workspaces_favorites': [], # List of favorite workspace IDs
		'allow_custom_plugins': '',  # Whether to allow custom (unsigned) plugins for this software
		'tooltip_links_clickable': 'tooltip_links_clickable',  # Whether to auto-detect and make links clickable in tooltips
		'workspace_states': {},  # Per-workspace UI state (last opened tab, table sorting/column widths), keyed by workspace ID
		'main_window_state': '',  # Base64-encoded QMainWindow state (tags palette dock visibility/floating/area)
		'main_window_geometry': '',  # Base64-encoded QMainWindow geometry (screen, position, size)
		'tags_palette_filter': {},  # Last tags palette filter (preset and custom filter values)
		'update_check_interval': 'startup',  # When to auto-check for updates: 'never' | 'weekly' | 'startup'
		'update_check_last_time': '',  # ISO-8601 UTC timestamp of the last successful update check
		'update_check_snooze_until': '',  # ISO-8601 UTC timestamp until which the update popup is suppressed, or 'startup' sentinel
		'update_check_skip_signature': '',  # Signature of the last skipped update set (core + plugin versions)
		'experimental_tableview_filtering': False,  # Off by default; enables experimental column filtering in table views
	}

	def __init__(self, prefName: str, defaultGlobalSearchPaths: list[str]):
		self.CONTAINER_DEFAULTS['search_paths_global'] = defaultGlobalSearchPaths
		super().__init__(prefName)

	def GetSettingsVersion(self) -> int:
		return 1
	
	def GetWorkspaceLastUID(self) -> str:
		uid = self.GetSetting('workspace_last_uid')
		return uid if isinstance(uid, str) else ''

	def SetWorkspaceLastUID(self, uid: str) -> None:
		self.SetSetting('workspace_last_uid', uid or '')

	def GetLegacyWorkspaceLast(self) -> dict[str, Any]:
		""" The snapshot of the last workspace as persisted before workspace UIDs existed (for migration only). """
		data = self.GetSetting('workspace_last')
		return data if isinstance(data, dict) else {}

	def ClearLegacyWorkspaceLast(self) -> None:
		self.SetSetting('workspace_last', {})

	def GetAppTheme(self) -> str:
		return self.GetSetting('app_theme')
	
	def SetAppTheme(self, theme: str) -> None:
		gui_utils.SetTheme(theme)
		self.SetSetting('app_theme', theme)

	def GetGlobalSearchPaths(self) -> list[str]:
		return self.GetSetting('search_paths_global')
	
	def SetGlobalSearchPaths(self, paths: list[str]) -> None:
		if not isinstance(paths, list):
			logger.error(f'Search paths must be a list, got {type(paths)}')
			return
		self.SetSetting('search_paths_global', paths)

	def GetGlobalSearchPathsDepth(self) -> int:
		return self.GetSetting('search_paths_global_depth')

	def SetGlobalSearchPathsDepth(self, depth: int) -> None:
		self.SetSetting('search_paths_global_depth', depth)

	def GetGlobalSearchPathsDontDiveAfterMatch(self) -> bool:
		return self.GetSetting('search_paths_global_dont_dive_after_match')

	def SetGlobalSearchPathsDontDiveAfterMatch(self, value: bool) -> None:
		self.SetSetting('search_paths_global_dont_dive_after_match', value)

	def GetFavoriteWorkspaceIDs(self) -> list[str]:
		return self.GetSetting('workspaces_favorites')

	def SetFavoriteWorkspaceIDs(self, ids: list[str]) -> None:
		self.SetSetting('workspaces_favorites', ids)

	def GetCustomPluginsAllowed(self) -> bool:
		return self.GetSetting('allow_custom_plugins') == 'custom_plugins_allowed'

	def GetTooltipLinksClickable(self) -> bool:
		return self.GetSetting('tooltip_links_clickable') == 'tooltip_links_clickable'

	def IsWorkspaceFavorite(self, wsID: str) -> bool:
		return wsID in self.GetFavoriteWorkspaceIDs()


	# ----------------------------- Per-workspace UI state -----------------------------
	# Keyed by workspace UID. A state holds 'last_opened_page' (page ID) and 'table_views' (panel ID -> table state).
	def GetAllWorkspaceStates(self) -> dict[str, Any]:
		states = self.GetSetting('workspace_states')
		return dict(states) if isinstance(states, dict) else {}

	def SetAllWorkspaceStates(self, states: dict[str, Any]) -> None:
		self.SetSetting('workspace_states', states)

	def RemoveWorkspaceState(self, wsUID: str) -> None:
		states = self.GetAllWorkspaceStates()
		if states.pop(wsUID, None) is not None:
			self.SetAllWorkspaceStates(states)

	def GetWorkspaceState(self, wsID: str) -> dict[str, Any]:
		""" Returns the persisted UI state for the given workspace (empty dict if none). """
		states = self.GetSetting('workspace_states')
		if not isinstance(states, dict):
			return {}
		state = states.get(wsID, {})
		return state if isinstance(state, dict) else {}

	def SetWorkspaceState(self, wsID: str, state: dict[str, Any]) -> None:
		if not wsID:
			return
		states = self.GetSetting('workspace_states')
		if not isinstance(states, dict):
			states = {}
		states[wsID] = state
		self.SetSetting('workspace_states', states)

	def GetWorkspaceLastOpenedPage(self, wsUID: str) -> str:
		pageID = self.GetWorkspaceState(wsUID).get('last_opened_page', '')
		return pageID if isinstance(pageID, str) else ''

	def SetWorkspaceLastOpenedPage(self, wsUID: str, pageID: str) -> None:
		state = self.GetWorkspaceState(wsUID)
		state['last_opened_page'] = pageID
		self.SetWorkspaceState(wsUID, state)

	def GetWorkspaceSplitterSizes(self, wsUID: str, splitID: str) -> list[int]:
		""" The sizes the user dragged a split of the workspace to ([] if none). """
		allSizes = self.GetWorkspaceState(wsUID).get('splitter_sizes', {})
		sizes = allSizes.get(splitID, []) if isinstance(allSizes, dict) else []
		return list(sizes) if isinstance(sizes, list) and all(isinstance(s, int) and s >= 0 for s in sizes) else []

	def SetWorkspaceSplitterSizes(self, wsUID: str, splitID: str, sizes: list[int]) -> None:
		if not wsUID or not splitID:
			return
		state = self.GetWorkspaceState(wsUID)
		allSizes = state.get('splitter_sizes', {})
		if not isinstance(allSizes, dict):
			allSizes = {}
		allSizes[splitID] = [int(s) for s in sizes]
		state['splitter_sizes'] = allSizes
		self.SetWorkspaceState(wsUID, state)

	def GetWorkspaceCurrentTab(self, wsUID: str, tabsID: str) -> str:
		""" The node ID of the tab the user last opened in a tab group of the workspace ('' if none). """
		currentTabs = self.GetWorkspaceState(wsUID).get('current_tabs', {})
		nodeID = currentTabs.get(tabsID, '') if isinstance(currentTabs, dict) else ''
		return nodeID if isinstance(nodeID, str) else ''

	def SetWorkspaceCurrentTab(self, wsUID: str, tabsID: str, nodeID: str) -> None:
		if not wsUID or not tabsID:
			return
		state = self.GetWorkspaceState(wsUID)
		currentTabs = state.get('current_tabs', {})
		if not isinstance(currentTabs, dict):
			currentTabs = {}
		currentTabs[tabsID] = nodeID
		state['current_tabs'] = currentTabs
		self.SetWorkspaceState(wsUID, state)

	def GetWorkspaceTableViewState(self, wsUID: str, panelID: str) -> dict[str, Any]:
		tableViews = self.GetWorkspaceState(wsUID).get('table_views', {})
		if not isinstance(tableViews, dict):
			return {}
		viewState = tableViews.get(panelID, {})
		return viewState if isinstance(viewState, dict) else {}

	def SetWorkspaceTableViewState(self, wsUID: str, panelID: str, viewState: dict[str, Any]) -> None:
		if not wsUID or not panelID:
			return
		state = self.GetWorkspaceState(wsUID)
		tableViews = state.get('table_views', {})
		if not isinstance(tableViews, dict):
			tableViews = {}
		tableViews[panelID] = viewState
		state['table_views'] = tableViews
		self.SetWorkspaceState(wsUID, state)

	# ----------------------------- Main window / docks state -----------------------------
	def GetMainWindowState(self) -> str:
		""" Returns the base64-encoded QMainWindow.saveState() blob (empty string if none). """
		state = self.GetSetting('main_window_state')
		return state if isinstance(state, str) else ''

	def SetMainWindowState(self, stateB64: str) -> None:
		self.SetSetting('main_window_state', stateB64)

	def GetMainWindowGeometry(self) -> str:
		""" Returns the base64-encoded QMainWindow.saveGeometry() blob (empty string if none). """
		geometry = self.GetSetting('main_window_geometry')
		return geometry if isinstance(geometry, str) else ''

	def SetMainWindowGeometry(self, geometryB64: str) -> None:
		self.SetSetting('main_window_geometry', geometryB64)

	def GetTagsPaletteFilter(self) -> dict[str, Any]:
		""" Returns the persisted tags palette filter (preset + custom filter values). """
		state = self.GetSetting('tags_palette_filter')
		return state if isinstance(state, dict) else {}

	def SetTagsPaletteFilter(self, state: dict[str, Any]) -> None:
		self.SetSetting('tags_palette_filter', state)

	# ----------------------------- Update check -----------------------------
	UPDATE_CHECK_INTERVALS: tuple[str, ...] = ('never', 'weekly', 'startup')

	def GetUpdateCheckInterval(self) -> str:
		""" Returns when to auto-check for updates: 'never' | 'weekly' | 'startup'. """
		interval = self.GetSetting('update_check_interval')
		return interval if interval in self.UPDATE_CHECK_INTERVALS else 'startup'

	def SetUpdateCheckInterval(self, interval: str) -> None:
		if interval not in self.UPDATE_CHECK_INTERVALS:
			logger.error(f'Invalid update check interval: {interval}')
			return
		self.SetSetting('update_check_interval', interval)

	def GetUpdateCheckLastTime(self) -> str:
		""" Returns the ISO-8601 UTC timestamp of the last successful update check (empty if never). """
		value = self.GetSetting('update_check_last_time')
		return value if isinstance(value, str) else ''

	def SetUpdateCheckLastTime(self, timestamp: str) -> None:
		self.SetSetting('update_check_last_time', timestamp)

	def GetUpdateCheckSnoozeUntil(self) -> str:
		""" Returns the ISO-8601 UTC timestamp until which the popup is suppressed, or 'startup' sentinel (empty if none). """
		value = self.GetSetting('update_check_snooze_until')
		return value if isinstance(value, str) else ''

	def SetUpdateCheckSnoozeUntil(self, timestamp: str) -> None:
		self.SetSetting('update_check_snooze_until', timestamp)

	def GetUpdateCheckSkipSignature(self) -> str:
		""" Returns the signature of the last skipped update set (empty if none). """
		value = self.GetSetting('update_check_skip_signature')
		return value if isinstance(value, str) else ''

	def SetUpdateCheckSkipSignature(self, signature: str) -> None:
		self.SetSetting('update_check_skip_signature', signature)

	# ----------------------------- Experimental features -----------------------------

	def GetExperimentalTableViewFiltering(self) -> bool:
		""" Returns whether experimental table view filtering is enabled. """
		value = self.GetSetting('experimental_tableview_filtering')
		return value if isinstance(value, bool) else False

	def SetExperimentalTableViewFiltering(self, enabled: bool) -> None:
		self.SetSetting('experimental_tableview_filtering', bool(enabled))


	def CreateWidgets(self, parent: QWidget) -> list[tuple[str, QWidget | None]]:
		settingsWidget: QWidget = QWidget(parent)
		layout: QFormLayout = QFormLayout(settingsWidget)
		# On macOS the QFormLayout default field growth policy is FieldsStayAtSizeHint, which leaves fields
		# at their size hint (appearing narrow/centered) instead of filling the available width like on
		# Windows/Linux. Force AllNonFixedFieldsGrow so fields expand consistently across platforms.
		layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

		selectThemeWidget = self._createThemeSelectorWidget(parent)
		layout.addRow('App Theme', selectThemeWidget)

		updateCheckWidget = self._createUpdateCheckWidget(parent)
		layout.addRow('Check for Updates', updateCheckWidget)

		searchPathsWidget = self._createSearchPathsWidget(parent)
		layout.addRow('Search Paths (Global)', searchPathsWidget)

		experimentalWidget = self._createExperimentalWidget(parent)
		return [('Application', settingsWidget), ('Experimental', experimentalWidget)]

	def _createUpdateCheckWidget(self, parent: QWidget | None = None) -> QWidget:
		widget = QWidget(parent)
		layout = QHBoxLayout(widget)
		layout.setContentsMargins(0, 0, 0, 0)

		combo = QComboBox(widget)
		# (label, value) pairs; order matches QAVMGlobalSettings.UPDATE_CHECK_INTERVALS semantics
		self._updateCheckIntervalOptions: list[tuple[str, str]] = [
			('Every startup', 'startup'),
			('Every week', 'weekly'),
			('Never', 'never'),
		]
		for label, value in self._updateCheckIntervalOptions:
			combo.addItem(label, value)
		combo.setToolTip('How often QAVM checks for application and plugin updates on startup.')

		currentInterval: str = self.GetUpdateCheckInterval()
		currentIdx: int = next((i for i, (_, v) in enumerate(self._updateCheckIntervalOptions) if v == currentInterval), 2)
		combo.setCurrentIndex(currentIdx)
		combo.currentIndexChanged.connect(lambda idx: self.SetUpdateCheckInterval(combo.itemData(idx)))

		layout.addWidget(combo)
		layout.addStretch()
		return widget

	def _createExperimentalWidget(self, parent: QWidget | None = None) -> QWidget:
		widget = QWidget(parent)
		layout = QVBoxLayout(widget)

		# Experimental: table view filtering
		self.experimentalTableViewFilteringCheckbox = QCheckBox('Enable table view filtering (Experimental)', widget)
		self.experimentalTableViewFilteringCheckbox.setToolTip(
			'Clicking Middle Mouse on a table column header will show a filter input for that column.'
			'\nThis is an experimental feature and may not work correctly in all cases.')
		self.experimentalTableViewFilteringCheckbox.setChecked(self.GetExperimentalTableViewFiltering())
		self.experimentalTableViewFilteringCheckbox.toggled.connect(self._onExperimentalTableViewFilteringToggled)
		layout.addWidget(self.experimentalTableViewFilteringCheckbox)

		layout.addStretch()
		return widget

	def _onExperimentalTableViewFilteringToggled(self, checked: bool):
		self.SetExperimentalTableViewFiltering(checked)

	# TODO: This is very similar to the one in SoftwareBaseSettings, consider refactoring
	def _createSearchPathsWidget(self, parent: QWidget | None = None) -> QWidget:
		widget = QWidget(parent)
		layout = QVBoxLayout(widget)

		self.searchPathsWidget = gui_utils.FolderPathsListWidget()
		self.searchPathsWidget.itemChanged.connect(lambda _: self._updateSearchPathsSetting())
		self.searchPathsWidget.itemDeleted.connect(lambda _: self._updateSearchPathsSetting())
		self.searchPathsWidget.urlDropped.connect(self._searchPathFolderDropped)

		for path in self.GetSetting('search_paths_global'):
			self._addSearchPathToList(path)

		layout.addWidget(self.searchPathsWidget)

		addButton = QPushButton('Browse', widget)
		addButton.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
		addButton.clicked.connect(self._selectAndAddSearchPath)

		depthSpinBox = QSpinBox(widget)
		depthSpinBox.setMinimum(1)
		depthSpinBox.setMinimumWidth(80)
		depthSpinBox.setValue(self.GetGlobalSearchPathsDepth())
		depthTooltipStr = 'How many levels of subfolders to include in global search paths.\n'
		depthSpinBox.setToolTip(depthTooltipStr)
		depthSpinBox.valueChanged.connect(self.SetGlobalSearchPathsDepth)

		depthSpinBoxLabel = QLabel('Search Depth:', widget)
		depthSpinBoxLabel.setToolTip(depthTooltipStr)

		dontDiveCheckBox = QCheckBox('Don\'t Dive After Match', widget)
		dontDiveCheckBox.setChecked(self.GetGlobalSearchPathsDontDiveAfterMatch())
		dontDiveCheckBox.setToolTip('Stop descending into subfolders once a match is found in a search path')
		dontDiveCheckBox.toggled.connect(self.SetGlobalSearchPathsDontDiveAfterMatch)

		buttonLayout = QHBoxLayout()
		buttonLayout.addWidget(depthSpinBoxLabel)
		buttonLayout.addSpacing(10)
		buttonLayout.addWidget(depthSpinBox)
		buttonLayout.addSpacing(32)
		buttonLayout.addWidget(dontDiveCheckBox)
		buttonLayout.addStretch()
		buttonLayout.addWidget(addButton)
		layout.addLayout(buttonLayout)

		self.allowCustomPluginsCheckbox = QCheckBox('Allow custom plugins', widget)
		self.allowCustomPluginsCheckbox.setToolTip('Allow loading of custom (unsigned) plugins for this software')
		self.allowCustomPluginsCheckbox.setChecked(self.GetCustomPluginsAllowed())
		self.allowCustomPluginsCheckbox.toggled.connect(self._onAllowCustomPluginsToggled)
		layout.addWidget(self.allowCustomPluginsCheckbox)

		self.tooltipLinksClickableCheckbox = QCheckBox('Clickable links in tooltips', widget)
		self.tooltipLinksClickableCheckbox.setToolTip('Automatically detect URLs in note/tag tooltips and make them clickable')
		self.tooltipLinksClickableCheckbox.setChecked(self.GetTooltipLinksClickable())
		self.tooltipLinksClickableCheckbox.toggled.connect(self._onTooltipLinksClickableToggled)
		layout.addWidget(self.tooltipLinksClickableCheckbox)

		return widget
	
	def _onAllowCustomPluginsToggled(self, checked: bool):
		if checked:
			reply = QMessageBox.warning(
				self.allowCustomPluginsCheckbox,
				'Security Warning',
				'Enabling custom plugins will allow loading and executing raw Python code '
				'that has not been verified by QAVM developers.\n\n'
				f'Custom plugins default location:\n{qutils.GetDefaultPluginsFolderPath()}\n\n'
				'This may pose a security risk. Are you sure you want to continue?',
				QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
				QMessageBox.StandardButton.No,
			)
			if reply != QMessageBox.StandardButton.Yes:
				self.allowCustomPluginsCheckbox.blockSignals(True)
				self.allowCustomPluginsCheckbox.setChecked(False)
				self.allowCustomPluginsCheckbox.blockSignals(False)
				return
		self.SetSetting('allow_custom_plugins', 'custom_plugins_allowed' if checked else '')

	def _onTooltipLinksClickableToggled(self, checked: bool):
		self.SetSetting('tooltip_links_clickable', 'tooltip_links_clickable' if checked else '')

	def _selectAndAddSearchPath(self):
		""" Opens a file dialog to select a directory and adds it to the search paths. """
		dirPath = QFileDialog.getExistingDirectory(self.searchPathsWidget, 'Select Search Path')
		if dirPath:
			self._addSearchPathToList(dirPath)
			self._updateSearchPathsSetting()

	def _searchPathFolderDropped(self, path: str):
		if not Path(path).is_dir():
			return
		self._addSearchPathToList(path)
		self._updateSearchPathsSetting()
		
	def _addSearchPathToList(self, path: str):
		""" Adds a new search path to the QListWidget if it doesn't already exist. """
		if not path:
			return
		path = str(Path(path).resolve())
		if not any(self.searchPathsWidget.item(i).text() == path for i in range(self.searchPathsWidget.count())):
			item = QListWidgetItem(path)
			item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
			self.searchPathsWidget.addItem(item)

	def _updateSearchPathsSetting(self):
		""" Updates the search paths setting based on the current items in the QListWidget. """
		self.SetSetting('search_paths_global', [self.searchPathsWidget.item(i).text() for i in range(self.searchPathsWidget.count())])

	def _createThemeSelectorWidget(self, parent: QWidget | None = None) -> QWidget:
		self.tabWidget = QTabWidget(parent)
		self.tabWidget.setTabPosition(QTabWidget.TabPosition.North)
		self.tabWidget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

		iconTabBar = CenteredIconTabBar()
		# Use a larger icon size and ensure tabs are big enough to display them
		iconTabBar.setIconSize(QSize(120, 80))
		self.tabWidget.setTabBar(iconTabBar)
		# Make tab minimums match the icon size so icons aren't clipped
		self.tabWidget.setStyleSheet("QTabBar::tab { min-width: 40px; min-height: 28px; padding: 2px 3px; }")

		lightTab = QWidget()
		self.lightSwatchesLayout = QHBoxLayout()
		self.lightSwatchesLayout.setAlignment(Qt.AlignmentFlag.AlignLeft)
		self.lightSwatchesLayout.setContentsMargins(0, 0, 0, 0)
		lightTab.setLayout(self.lightSwatchesLayout)

		darkTab = QWidget()
		self.darkSwatchesLayout = QHBoxLayout()
		self.darkSwatchesLayout.setAlignment(Qt.AlignmentFlag.AlignLeft)
		self.darkSwatchesLayout.setContentsMargins(0, 0, 0, 0)
		darkTab.setLayout(self.darkSwatchesLayout)

		self._initSwatches()  # Fill swatches once

		lightIndex = self.tabWidget.addTab(lightTab, '')
		darkIndex = self.tabWidget.addTab(darkTab, '')

		iconTabBar.SetTabIcon(lightIndex, QIcon(str(qutils.GetQAVMResPath()/'yoda-1.png')), 'Light')
		iconTabBar.SetTabIcon(darkIndex, QIcon(str(qutils.GetQAVMResPath()/'dv-1.png')), 'Dark')

		# Set active tab based on current theme
		darkMode, _ = self._parseThemeName(gui_utils.GetThemeName())
		self.tabWidget.setCurrentIndex(1 if darkMode == 'dark' else 0)

		themeSelectorWidget: QWidget = QWidget()
		layout = QVBoxLayout(themeSelectorWidget)
		layout.addWidget(self.tabWidget)
		return themeSelectorWidget

	def _initSwatches(self):
		# themeName: (darkMode, color)
		themesParsed: dict[str, tuple[str, QColor]] = {
			themeName: self._parseThemeName(themeName) for themeName in gui_utils.GetThemesList()
		}
		
		self._swatchButtons: dict[str, ColorButton] = {}
		curThemeName: str = gui_utils.GetThemeName()

		for themeName, (darkMode, color) in themesParsed.items():
			if not color.isValid():
				continue
			layout = self.darkSwatchesLayout if darkMode == 'dark' else self.lightSwatchesLayout
			# btn = CircleButton(color)
			btn = ColorButton(color, roundRadius=5, size=QSize(20, 20))
			self._setSwatchBorder(btn, themeName == curThemeName)
			btn.clicked.connect(partial(self._onSwatchClicked, themeName))
			btn.setToolTip(f'{themeName}')
			layout.addWidget(btn)
			self._swatchButtons[themeName] = btn

	def _onSwatchClicked(self, themeName: str):
		self.SetAppTheme(themeName)
		for theme, btn in self._swatchButtons.items():
			self._setSwatchBorder(btn, themeName == theme)
	
	def _setSwatchBorder(self, button: ColorButton, isBordered: bool = True):
		if not isBordered:
			button.SetBordered(False)
			return
		
		curThemeName: str = gui_utils.GetThemeName()
		darkMode, _ = self._parseThemeName(curThemeName)
		borderColor = 'white' if darkMode == 'dark' else 'black'
		button.SetBordered(True)
		button.SetBorder(borderColor=borderColor)

	def _parseThemeName(self, themeName: str) -> tuple[str, QColor]:
		tokens = themeName.split('_', 1)
		if len(tokens) < 2:
			return (gui_utils.DEFAULT_THEME_MODE, QColor(gui_utils.DEFAULT_THEME_COLOR))
		
		darkMode = 'dark' if tokens[0].lower() == 'dark' else 'light'

		qtTheme = get_theme(themeName)
		if not isinstance(qtTheme, dict) or 'primaryColor' not in qtTheme:
			return (darkMode, QColor(gui_utils.DEFAULT_THEME_COLOR))

		color = QColor(qtTheme['primaryColor'])
		if not color.isValid():
			return (darkMode, QColor(gui_utils.DEFAULT_THEME_COLOR))
		return (darkMode, color)


class SettingsManager:
	def __init__(self, prefsFolderPath: Path, defaultGlobalSearchPaths: list[str]):
		self.prefsFolderPath: Path = prefsFolderPath

		self.qavmGlobalSettings: QAVMGlobalSettings = QAVMGlobalSettings('qavm-global', defaultGlobalSearchPaths)
		self.softwareSettings: dict[SoftwareHandler, SoftwareBaseSettings] = dict()

	def GetQAVMSettings(self) -> QAVMGlobalSettings:
		""" Returns the global QAVM settings. """
		return self.qavmGlobalSettings
	
	def LoadQAVMSettings(self):
		""" Loads the global QAVM settings. """
		self.prefsFolderPath.mkdir(parents=True, exist_ok=True)
		self.qavmGlobalSettings.Load()

	def SaveQAVMSettings(self):
		""" Saves the global QAVM settings. """
		self.qavmGlobalSettings.Save()

	def GetSoftwareSettings(self, swHandler: SoftwareHandler) -> SoftwareBaseSettings | None:
		return self.softwareSettings.get(swHandler, None)
	
	def LoadSoftwareSettings(self, swHandler: SoftwareHandler) -> bool:
		""" Loads the software settings for the given software handler. """
		if settings := swHandler.GetSettings():
			self.softwareSettings[swHandler] = settings
			self.softwareSettings[swHandler].Load()
			return True
		return False

	def SaveSoftwareSettings(self, swHandler: SoftwareHandler):
		if swHandler in self.softwareSettings:
			self.softwareSettings[swHandler].Save()

	def LoadAllSoftwareSettings(self, pluginManager: PluginManager) -> None:
		""" Loads the settings of every software of every loaded plugin, regardless of the workspace. Loading settings
		is cheap, and they are needed beyond the current workspace: software interfaces used across softwares, and
		configuring a software (e.g. its search paths) before it is added to a workspace. """
		for pluginID, softwareID, swHandler in pluginManager.GetSoftwareHandlers():
			try:
				self.LoadSoftwareSettings(swHandler)
			except Exception:
				logger.exception(f'Failed to load settings for software {pluginID}#{softwareID}')

	def SaveAllSoftwareSettings(self) -> None:
		for swHandler in self.softwareSettings:
			self.SaveSoftwareSettings(swHandler)

	def LoadWorkspaceSoftwareSettings(self, workspace) -> None:
		""" Loads the settings of the softwares the workspace needs, unless they are already loaded (all software
		settings are loaded at startup, see LoadAllSoftwareSettings, so this is normally a no-op). """
		if not workspace or workspace.IsEmpty():
			return
		swHandlers, notFound = workspace.GetScanSoftwareHandlers()
		if notFound:
			logger.warning(f'Workspace items not found while loading workspace software settings: {notFound}')
		for swHandler in swHandlers:
			if swHandler not in self.softwareSettings:
				self.LoadSoftwareSettings(swHandler)