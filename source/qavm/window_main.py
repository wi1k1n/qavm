import os  # TODO: Get rid of os.path in favor of pathlib
import time
from pathlib import Path
from functools import partial
from contextlib import contextmanager
from typing import Type, Optional, Iterator

from PyQt6.QtCore import Qt, QMargins, QPoint, QByteArray, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QIcon, QKeySequence, QCursor, QColor, QBrush, QPainter, QMouseEvent, QPixmap
from PyQt6.QtWidgets import (
	QMainWindow, QWidget, QLabel, QTabWidget, QScrollArea, QStatusBar, QTableWidgetItem, QTableWidget,
	QHeaderView, QMenu, QMenuBar, QStyledItemDelegate, QApplication, QAbstractItemView, QMessageBox,
	QDialog, QVBoxLayout, QTextBrowser, QDialogButtonBox, QLineEdit, QHBoxLayout,
	QSizePolicy, QTableView, QTableWidgetSelectionRange, QDockWidget, QSplitter, QInputDialog, QColorDialog,
)

from qavm.manager_plugin import PluginManager, SoftwareHandler, UID, QAVMPlugin
from qavm.manager_workspaces import Workspace, Page, PanelNode, SplitNode, TabsNode, LayoutNode
from qavm.manager_settings import SettingsManager, QAVMGlobalSettings
from qavm.widget_tiles import TilesWidget
from qavm.manager_descriptor_data import DescriptorDataManager, DescriptorDataImpl
from qavm.manager_tags import TagsManager, BaseTagImpl

from qavm.window_note_editor import NoteEditorDialog
from qavm.window_about import AboutDialog
from qavm.widget_table import MyTableWidget
from qavm.window_tag_palette import TagsPaletteWidget
from qavm.widget_busy_overlay import BusyOverlay
from qavm.manager_scan import ScanController
from qavm.window_workspace_editor import WorkspaceEditorDialog
from qavm.joint_views import ViewSource, JointTableBuilder, JointTileBuilder, CollectViewDescriptors

from qavm.qavmapi import (
	BaseDescriptor, BaseSettings, BaseTileBuilder, BaseTableBuilder,
	BaseCustomView, SoftwareBaseSettings, BaseMenuItem, BaseBuilder, 
)
from qavm.qavmapi.utils import PlatformMacOS, PlatformWindows, PlatformLinux
from qavm.utils_gui import FlowLayout
from qavm.qavm_version import GetBuildVersion, GetPackageVersion, GetQAVMVersion, GetQAVMVersionVariant

import qavm.logs as logs
logger = logs.logger

# TODO: wtf, rename it please!
class MyTabWidget(QTabWidget):
	def __init__(self, parent=None):
		super().__init__(parent)
		self._uidToWidget = {}  # uid → QWidget

	def addTabWithUid(self, widget: QWidget, title: str, uid: str):
		if uid in self._uidToWidget:
			raise ValueError(f"UID '{uid}' already exists")
		self._uidToWidget[uid] = widget
		self.addTab(widget, title)

	def removeTabByUid(self, uid: str):
		widget = self._uidToWidget.pop(uid, None)
		if widget is not None:
			index = self.indexOf(widget)
			if index != -1:
				self.removeTab(index)

	def setTabVisibleByUid(self, uid: str, visible: bool):
		widget = self._uidToWidget.get(uid)
		if widget:
			index = self.indexOf(widget)
			self.tabBar().setTabVisible(index, visible)

	def getTabByUid(self, uid: str) -> QWidget | None:
		return self._uidToWidget.get(uid)

	def setCurrentTabByUid(self, uid: str):
		widget = self._uidToWidget.get(uid)
		if widget:
			self.setCurrentWidget(widget)

	def uidAt(self, index: int) -> str:
		""" Returns the UID of the tab at the given index ('' if none). """
		widget = self.widget(index)
		return next((uid for uid, w in self._uidToWidget.items() if w is widget), '') if widget is not None else ''

	def setTabColorByUid(self, uid: str, color: str):
		""" Marks the tab with the given color (a colored dot + colored title); '' restores the default look. """
		widget = self._uidToWidget.get(uid)
		index: int = self.indexOf(widget) if widget is not None else -1
		if index == -1:
			return
		qcolor = QColor(color) if color else QColor()
		if not qcolor.isValid():
			self.setTabIcon(index, QIcon())
			self.tabBar().setTabTextColor(index, QColor())
			return
		size: int = 10
		pixmap = QPixmap(size, size)
		pixmap.fill(Qt.GlobalColor.transparent)
		painter = QPainter(pixmap)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		painter.setPen(Qt.PenStyle.NoPen)
		painter.setBrush(qcolor)
		painter.drawEllipse(0, 0, size, size)
		painter.end()
		self.setTabIcon(index, QIcon(pixmap))
		self.tabBar().setTabTextColor(index, qcolor)

class _ViewsBuildState:
	""" Views being built in chunks: the new (not yet installed) tabs widget and the pending populate generators. """
	TIME_SLICE_S: float = 0.03  # how long a single chunk may block the event loop

	def __init__(self, tabsWidget: MyTabWidget):
		self.tabsWidget: MyTabWidget = tabsWidget
		self.tableWidgets: list[MyTableWidget] = []
		self.tasks: list[tuple[str, Iterator[tuple[int, int]]]] = []  # (view title, populate generator)
		self.current: Iterator[tuple[int, int]] | None = None
		self.currentTitle: str = ''
		self.defaultTitles: dict[str, str] = {}  # page ID -> title derived from its views (used when it has no own title)

class MainWindow(QMainWindow):
	def __init__(self, parent: QWidget | None = None) -> None:
		super(MainWindow, self).__init__(parent)

		app = QApplication.instance()
		self.dialogsManager = app.GetDialogsManager()
		self.pluginManager: PluginManager = app.GetPluginManager()
		self.settingsManager: SettingsManager = app.GetSettingsManager()
		self.qavmSettings: QAVMGlobalSettings = self.settingsManager.GetQAVMSettings()
		self.descDataManager: DescriptorDataManager = app.GetDescriptorDataManager()
		self.tagsManager: TagsManager = app.GetTagsManager()

		workspace: Workspace = app.GetWorkspace()
		self.workspaceUID: str = workspace.GetUID()
		self._pageDefaultTitles: dict[str, str] = {}
		self._updateWindowTitle()
		self.resize(1420, 840)
		self.setMinimumSize(350, 250)

		self.pluginMenuItems: list[QMenu | QAction] = list()  # for some reason QMenu and QAction need to live in the MainWindow, otherwise Qt gets rid of them

		# Background work state (software scan on a worker thread, then chunked views building on the GUI thread)
		self._busy: bool = False
		self._scanInProgress: bool = False
		self._buildState: _ViewsBuildState | None = None
		self._actionsDisabledWhileBusy: list[QAction] = list()

		self._setupActions()
		self._setupMenuBar()
		self._setupStatusBar()

		# The views are built asynchronously (see _loadViews), start with an empty tabs widget
		self.tabsWidget: MyTabWidget = MyTabWidget(self)
		self.tableWidgets: list[MyTableWidget] = []
		self.setCentralWidget(self.tabsWidget)
		self._setupTagsDock()

		self._restoreWindowGeometry()
		self._restoreTagsDockState()

		self.busyOverlay: BusyOverlay = BusyOverlay(self)
		self.busyOverlay.cancelRequested.connect(self._onCancelRequested)

		scanController: ScanController = app.GetScanController()
		scanController.progress.connect(self._onScanProgress)
		scanController.finished.connect(self._onScanFinished)
		scanController.cancelled.connect(self._onScanCancelled)
		scanController.failed.connect(self._onScanFailed)

		# Let the window show up first, then scan (if needed) and build the views
		QTimer.singleShot(0, self._loadViews)

	def _setupActions(self):
		self.actionPrefs = QAction("&Preferences", self)
		self.actionPrefs.setShortcut("Ctrl+E")
		self.actionPrefs.triggered.connect(self.dialogsManager.ShowPreferences)

		self.actionExit = QAction("&Exit", self, shortcut=QKeySequence.StandardKey.Quit)
		self.actionExit.triggered.connect(self.close)

		self.actionPluginSelection = QAction("Switch Workspace", self)
		self.actionPluginSelection.setShortcut("Ctrl+`")
		# self.actionPluginSelection.setEnabled(len(self.pluginManager.GetSoftwareHandlers()) > 1)
		self.actionPluginSelection.triggered.connect(self._switchToPluginSelection)

		self.actionRescan = QAction("&Rescan", self)
		self.actionRescan.setShortcut("Ctrl+F5")
		self.actionRescan.triggered.connect(self._rescanSoftware)

		self.actionEditWorkspace = QAction("&Edit Workspace...", self)
		self.actionEditWorkspace.setToolTip('Compose the pages (tabs) of this workspace. Presets are copied into your own workspace.')
		self.actionEditWorkspace.triggered.connect(self._editWorkspace)

		self.actionSaveWorkspaceAs = QAction("Save Workspace &As...", self)
		self.actionSaveWorkspaceAs.triggered.connect(self._saveWorkspaceAs)

		self.actionAbout = QAction("&About", self)
		self.actionAbout.triggered.connect(self._showAboutDialog)

		self.actionCheckUpdates = QAction("Check Updates Now", self)
		self.actionCheckUpdates.triggered.connect(self._checkForUpdates)

	def _setupMenuBar(self):
		menuBar: QMenuBar = self.menuBar()
		menuBar.setNativeMenuBar(True)  # Use native menu bar on macOS
		
		fileMenu: QMenu = QMenu("&File", self)
		fileMenu.addAction(self.actionPluginSelection)
		fileMenu.addAction(self.actionEditWorkspace)
		fileMenu.addAction(self.actionSaveWorkspaceAs)
		fileMenu.addAction(self.actionRescan)
		fileMenu.addSeparator()
		fileMenu.addAction(self.actionPrefs)
		fileMenu.addSeparator()
		fileMenu.addAction(self.actionExit)
		menuBar.addMenu(fileMenu)

		# Application View menu — place before plugin-provided menus
		self.viewMenu: QMenu = QMenu("&View", self)
		menuBar.addMenu(self.viewMenu)

		# switchMenu: QMenu = QMenu("&Switch Workspace", self)
		# switchMenu.addAction(QAction("osx sucks", self))
		# menuBar.addMenu(switchMenu)
		# def populate_switch_menu():
		# 	switchMenu.clear()
		# 	swHandlers: list[tuple[str, str, SoftwareHandler]] = self.pluginManager.GetSoftwareHandlers()  # [pluginID, softwareID, SoftwareHandler]
		# 	for pluginID, softwareID, softwareHandler in swHandlers:
		# 		plugin: QAVMPlugin = self.pluginManager.GetPlugin(pluginID)
		# 		swUID: str = f'{pluginID}#{softwareID}'
		# 		title: str = f'{softwareHandler.GetName()} [{plugin.GetName()} @ {plugin.GetVersionStr()}] ({swUID})'
		# 		action = QAction(title, self)
		# 		action.triggered.connect(partial(self._switchToPluginSelection, swUID))
		# 		switchMenu.addAction(action)
		# switchMenu.aboutToShow.connect(populate_switch_menu)  # TODO: does this need dynamic update?

		app = QApplication.instance()
		workspace: Workspace = app.GetWorkspace()

		for swHandler, menuItemsUIDs in workspace.GetMenuItems().items():
			for menuItemUID in menuItemsUIDs:
				if menuItem := swHandler.GetMenuItem(menuItemUID):
					if menu := menuItem.GetMenu(self):
						if isinstance(menu, QMenu):
							menuBar.addMenu(menu)
							self.pluginMenuItems.append(menu)  # for some reason QMenu and QAction need to live in the MainWindow, otherwise Qt gets rid of them
						elif isinstance(menu, QAction):
							menuBar.addAction(menu)
							self.pluginMenuItems.append(menu)  # for some reason QMenu and QAction need to live in the MainWindow, otherwise Qt gets rid of them
						else:
							logger.warning(f"Menu item {menu} is not a valid QMenu or QAction. Skipping.")

		helpMenu: QMenu = QMenu("&Help", self)
		helpMenu.addAction(self.actionCheckUpdates)
		helpMenu.addAction(self.actionAbout)
		menuBar.addMenu(helpMenu)

		# ##################################################################
		# ########################## Right Corner ##########################
		# ##################################################################
		# if not PlatformMacOS():  # macOS isn't capable of complex things
		# 	rightCornerMenu = QMenuBar(menuBar)
		# 	for pluginID, softwareID, softwareHandler in self.pluginManager.GetSoftwareHandlers():
		# 		swUID: str = f'{pluginID}#{softwareID}'
		# 		title: str = softwareHandler.GetName()
		# 		action = QAction(title, self, triggered=partial(self._switchToPluginSelection, swUID))
		# 		rightCornerMenu.addAction(action)
		# 	menuBar.setCornerWidget(rightCornerMenu)
	
	def _setupStatusBar(self):
		self.statusBar = QStatusBar()
		self.setStatusBar(self.statusBar)

	# ##################################################################
	# ######################### Views building #########################
	# ##################################################################
	def _createViews(self) -> '_ViewsBuildState':
		""" Creates the (still empty) pages of the current workspace from the already loaded descriptors.
		Never triggers a scan. The rows/tiles are populated later in chunks (see _buildViewsStep). """
		app = QApplication.instance()
		workspace: Workspace = app.GetWorkspace()
		state = _ViewsBuildState(MyTabWidget(self))

		for page in workspace.GetPages():
			try:
				widget, defaultTitle = self._createNodeWidget(state, page.root)
			except Exception:
				logger.exception(f'Failed to create page "{page.title or page.id}" of workspace {workspace.GetUID()}')
				continue
			if widget is None:
				logger.warning(f'Page "{page.title or page.id}" of workspace {workspace.GetUID()} has no available views, skipping it')
				continue
			state.defaultTitles[page.id] = defaultTitle or page.id
			state.tabsWidget.addTabWithUid(widget, page.title or defaultTitle or page.id, page.id)
			if page.color:
				state.tabsWidget.setTabColorByUid(page.id, page.color)

		# TODO: FreeMove view is currently not implemented
		return state

	def _createNodeWidget(self, state: '_ViewsBuildState', node: LayoutNode) -> tuple[QWidget | None, str]:
		""" Creates the widget of a layout node; returns it (None if nothing is available) and its default title. """
		if isinstance(node, PanelNode):
			return self._createPanelWidget(state, node)
		if isinstance(node, TabsNode):
			return self._createTabsWidget(state, node)

		splitter = QSplitter(Qt.Orientation.Horizontal if node.orientation == 'h' else Qt.Orientation.Vertical)
		splitter.setChildrenCollapsible(False)
		splitter.setObjectName(f'split:{node.id}')
		titles: list[str] = []
		sizes: list[int] = []
		for childIdx, child in enumerate(node.children):
			childWidget, childTitle = self._createNodeWidget(state, child)
			if childWidget is None:
				continue
			if isinstance(child, PanelNode):
				childWidget = self._wrapWithCaption(childWidget, childTitle)  # tells the views of a split apart
			splitter.addWidget(childWidget)
			titles.append(childTitle)
			if childIdx < len(node.sizes):
				sizes.append(node.sizes[childIdx])
		if splitter.count() == 0:
			splitter.deleteLater()
			return None, ''
		if splitter.count() == 1:
			# The other views are unavailable (e.g. plugin not loaded): show the remaining one as is
			only: QWidget = splitter.widget(0)
			only.setParent(None)
			splitter.deleteLater()
			return only, titles[0]

		# Sizes: the ones the user dragged to (UI state), else the initial ones of the layout, else equal
		draggedSizes: list[int] = self.qavmSettings.GetWorkspaceSplitterSizes(self.workspaceUID, node.id)
		if len(draggedSizes) == splitter.count() and any(draggedSizes):
			splitter.setSizes(draggedSizes)
		elif len(sizes) == splitter.count() and any(sizes):
			splitter.setSizes(sizes)
		else:
			splitter.setSizes([1000] * splitter.count())  # equal shares (scaled to the actual size by Qt)
		splitter.splitterMoved.connect(partial(self._onSplitterMoved, node.id, splitter))
		return splitter, ' | '.join(t for t in titles if t)

	def _createTabsWidget(self, state: '_ViewsBuildState', node: TabsNode) -> tuple[QWidget | None, str]:
		""" A tab group: one tab per available child, labeled with its tab title or its default title. The tab bar names
		the views, so (unlike in a split) they get no caption. """
		tabs = QTabWidget()
		tabs.setDocumentMode(True)
		tabs.setObjectName(f'tabs:{node.id}')
		titles: list[str] = []
		childIDs: list[str] = []
		for childIdx, child in enumerate(node.children):
			childWidget, childTitle = self._createNodeWidget(state, child)
			if childWidget is None:
				continue
			title: str = node.GetTitle(childIdx) or childTitle or child.id
			tabs.addTab(childWidget, title)
			titles.append(title)
			childIDs.append(child.id)
		if tabs.count() == 0:
			tabs.deleteLater()
			return None, ''
		if tabs.count() == 1:
			# The other views are unavailable (e.g. plugin not loaded): show the remaining one as is
			only: QWidget = tabs.widget(0)
			tabs.removeTab(0)
			only.setParent(None)
			tabs.deleteLater()
			return only, titles[0]

		currentID: str = self.qavmSettings.GetWorkspaceCurrentTab(self.workspaceUID, node.id)
		if currentID in childIDs:
			tabs.setCurrentIndex(childIDs.index(currentID))
		tabs.currentChanged.connect(partial(self._onInnerTabChanged, node.id, childIDs))
		return tabs, ' | '.join(titles)

	def _onInnerTabChanged(self, tabsID: str, childIDs: list[str], index: int):
		""" Remembers the current tab of a tab group (UI state) and follows it with the tags palette. """
		if 0 <= index < len(childIDs):
			self.qavmSettings.SetWorkspaceCurrentTab(self.workspaceUID, tabsID, childIDs[index])
			self._scheduleSettingsSave()
		if (palette := getattr(self, 'tagsPalette', None)) is not None:
			palette.OnActiveContextChanged()

	def _wrapWithCaption(self, widget: QWidget, caption: str) -> QWidget:
		container = QWidget()
		layout = QVBoxLayout(container)
		layout.setContentsMargins(0, 0, 0, 0)
		layout.setSpacing(2)
		label = QLabel(caption)
		label.setObjectName('PanelCaption')
		label.setStyleSheet('QLabel#PanelCaption { font-weight: bold; padding: 2px 4px; }')
		layout.addWidget(label)
		layout.addWidget(widget, 1)
		# Keep the tags palette working: it looks for the software of the current view on the page widget
		if (swHandler := getattr(widget, 'swHandler', None)) is not None:
			container.swHandler = swHandler
		container.qavmContent = widget
		return container

	def _onSplitterMoved(self, splitID: str, splitter: QSplitter, *_):
		""" Remembers the sizes the user dragged a split to (UI state, so presets stay untouched). """
		self.qavmSettings.SetWorkspaceSplitterSizes(self.workspaceUID, splitID, splitter.sizes())
		self._scheduleSettingsSave()

	def _scheduleSettingsSave(self):
		if not hasattr(self, '_saveSettingsTimer'):
			self._saveSettingsTimer = QTimer(self)
			self._saveSettingsTimer.setSingleShot(True)
			self._saveSettingsTimer.setInterval(1000)
			self._saveSettingsTimer.timeout.connect(self.qavmSettings.Save)
		self._saveSettingsTimer.start()  # debounced: dragging a splitter emits many moves

	def _createPanelWidget(self, state: '_ViewsBuildState', panel: PanelNode) -> tuple[QWidget | None, str]:
		sources: list[ViewSource] = [source for source in (self._makeViewSource(panel.kind, viewUID) for viewUID in panel.sources) if source]
		if not sources:
			logger.warning(f'Panel {panel.id}: none of its views is available (plugin not loaded?): {panel.sources}')
			return None, ''

		widget, defaultTitle = None, ''
		if panel.kind == 'table':
			widget, defaultTitle = self._createTableView(state, sources, panel.id)
		elif panel.kind == 'tiles':
			widget, defaultTitle = self._createTilesView(state, sources)
		elif panel.kind == 'custom':
			if len(sources) > 1:
				logger.warning(f'Panel {panel.id}: custom views can not be joined, showing only {sources[0].viewUID}')
			widget, defaultTitle = self._createCustomView(state, sources[0].swHandler, sources[0].viewUID)
		return widget, panel.title or defaultTitle

	def _makeViewSource(self, kind: str, viewUID: str) -> ViewSource | None:
		""" Resolves a source view of a panel: its software, its builder (tables/tiles) and the descriptors it shows. """
		plugin: QAVMPlugin | None = self.pluginManager.GetPlugin(viewUID)
		swHandler: SoftwareHandler | None = plugin.GetSoftwareHandler(viewUID) if plugin else None
		if swHandler is None:
			logger.warning(f'Software of view {viewUID} not found (plugin not loaded?)')
			return None
		if kind == 'custom':
			return ViewSource(swHandler, viewUID, None, [])
		builderClass, baseClass = (swHandler.GetTableBuilderClass(viewUID), BaseTableBuilder) if kind == 'table' else (swHandler.GetTileBuilderClass(viewUID), BaseTileBuilder)
		if builderClass is None or not issubclass(builderClass, baseClass):
			logger.warning(f'View {viewUID} not found')
			return None
		builder = builderClass(swHandler.GetSettings(), self.descDataManager.GetDescriptorDataAccessor())
		return ViewSource(swHandler, viewUID, builder, self._prepareDescriptors(swHandler, viewUID, builder))

	def _installViews(self, state: '_ViewsBuildState'):
		""" Replaces the current views with the freshly built ones. """
		with self._frozenTagsDockWidth():
			oldWidget = self.takeCentralWidget()
			if oldWidget:
				oldWidget.blockSignals(True)  # don't report the tab removal as a user tab change
				oldWidget.deleteLater()

			self.tabsWidget = state.tabsWidget
			self.tableWidgets = state.tableWidgets
			self._pageDefaultTitles = state.defaultTitles
			self._setupTabContextMenu(self.tabsWidget)
			if self.tableWidgets:
				self.tableWidget = self.tableWidgets[-1]
			self.setCentralWidget(self.tabsWidget)

			self.tabsWidget.currentChanged.connect(self._onTabChanged)
			self.tabsWidget.currentChanged.connect(lambda _idx: self.tagsPalette.OnActiveContextChanged())
			lastOpenedPage: str = self.qavmSettings.GetWorkspaceLastOpenedPage(self.workspaceUID)
			if lastOpenedPage:
				self.tabsWidget.setCurrentTabByUid(lastOpenedPage)
		self.tagsPalette.OnActiveContextChanged()

	def _persistTableViewStates(self):
		""" Stores the table states (sorting, column widths, ...) of the current views, so the rebuilt views get them. """
		for tableWidget in getattr(self, 'tableWidgets', []):
			try:
				self.qavmSettings.SetWorkspaceTableViewState(self.workspaceUID, tableWidget.panelID, tableWidget.GetViewState())
			except RuntimeError:
				pass  # underlying C++ object already deleted

	def _prepareDescriptors(self, swHandler: SoftwareHandler, viewUID: str, builder: BaseBuilder):
		return CollectViewDescriptors(swHandler, builder)

	def _createTilesView(self, state: '_ViewsBuildState', sources: list[ViewSource]) -> tuple[QWidget | None, str]:
		""" A tiles view of one source, or of several sources (joint tiles view). """
		if len(sources) == 1:
			tileBuilder, descs, title = sources[0].builder, sources[0].descs, sources[0].builder.GetName()
		else:
			tileBuilder = JointTileBuilder(sources)
			descs, title = tileBuilder.GetDescriptors(), f'{tileBuilder.GetName()} Tiles'

		tilesView: TilesWidget = TilesWidget(descs, tileBuilder, sources[0].swHandler, sources[0].viewUID, parent=self, deferPopulate=True)
		state.tasks.append((title, tilesView.IterPopulate()))
		return tilesView, title

	def _createTableView(self, state: '_ViewsBuildState', sources: list[ViewSource], panelID: str) -> tuple[QWidget | None, str]:
		""" A table of one source, or of several sources (joint table, columns merged by their key). """
		if len(sources) == 1:
			tableBuilder, descs, title = sources[0].builder, sources[0].descs, sources[0].builder.GetName()
		else:
			tableBuilder = JointTableBuilder(sources)
			descs, title = tableBuilder.GetDescriptors(), f'{tableBuilder.GetName()} Table'
		swHandler, viewUID = sources[0].swHandler, sources[0].viewUID

		tableWidget: MyTableWidget = MyTableWidget(descs, tableBuilder, swHandler, viewUID, parent=self, deferPopulate=True)
		tableWidget.panelID = panelID  # the persisted table state (sorting, widths, ...) is keyed by the panel
		state.tableWidgets.append(tableWidget)

		def populate():
			yield from tableWidget.IterPopulate()
			# The saved state (sorting, column widths, ...) can only be applied once all rows are there
			savedState: dict = self.qavmSettings.GetWorkspaceTableViewState(self.workspaceUID, panelID)
			if savedState:
				tableWidget.ApplyViewState(savedState)
		state.tasks.append((title, populate()))
		return tableWidget, title

	def _createCustomView(self, state: '_ViewsBuildState', swHandler: SoftwareHandler, viewUID: str) -> tuple[QWidget | None, str]:
		customViewClass: Type[BaseCustomView] | None = swHandler.GetCustomViewClass(viewUID)
		if customViewClass is None or not issubclass(customViewClass, BaseCustomView):
			return None, ''

		softwareSettings: SoftwareBaseSettings = swHandler.GetSettings()
		customViewWidget: BaseCustomView = customViewClass(softwareSettings, self)
		return customViewWidget, customViewWidget.GetName()

	def _startBuildingViews(self):
		""" Creates the views and populates them in time-sliced chunks from the event loop (widgets can only be
		created on the GUI thread, so this keeps the window responsive instead of blocking until all rows exist). """
		self._setBusy(True, 'Building views...', cancelable=False)
		self._persistTableViewStates()  # the new tables restore the current tables' state (sorting, widths, ...)
		try:
			self._buildState = self._createViews()
		except Exception:
			logger.exception('Failed to create views')
			self._buildState = None
			self._setBusy(False)
			return
		QTimer.singleShot(0, self._buildViewsStep)

	def _buildViewsStep(self):
		state: _ViewsBuildState | None = self._buildState
		if state is None:
			return  # building was aborted (e.g. window closed)

		deadline: float = time.monotonic() + _ViewsBuildState.TIME_SLICE_S
		try:
			while time.monotonic() < deadline:
				if state.current is None:
					if not state.tasks:
						self._finishBuildingViews()
						return
					state.currentTitle, state.current = state.tasks.pop(0)
				try:
					done, total = next(state.current)
					self.busyOverlay.SetProgress(f'Building {state.currentTitle}: {done}/{total}', done, total)
				except StopIteration:
					state.current = None
		except Exception:
			logger.exception(f'Failed to build view "{state.currentTitle}"')
			state.current = None  # skip the broken view, continue with the others

		QTimer.singleShot(0, self._buildViewsStep)

	def _finishBuildingViews(self):
		state: _ViewsBuildState | None = self._buildState
		self._buildState = None
		if state is not None:
			self._installViews(state)
		self._setBusy(False)

	def _abortBuildingViews(self):
		state: _ViewsBuildState | None = self._buildState
		self._buildState = None
		if state is not None:
			state.tabsWidget.deleteLater()

	# ##################################################################
	# ######################## Scan / busy state #######################
	# ##################################################################
	def _loadViews(self):
		""" Initial load: scans the softwares that weren't scanned yet (in the background), then builds the views. """
		app = QApplication.instance()
		swHandlers, _ = app.GetWorkspace().GetScanSoftwareHandlers()
		missing: list[SoftwareHandler] = [h for h in swHandlers if not app.IsSoftwareDescriptorsLoaded(h)]
		if missing:
			self._startScan(missing)
		else:
			self._startBuildingViews()

	def _rescanSoftware(self):
		if self._busy:
			return
		app = QApplication.instance()
		swHandlers, _ = app.GetWorkspace().GetScanSoftwareHandlers()
		self._startScan(swHandlers)

	def _startScan(self, swHandlers: list[SoftwareHandler]):
		app = QApplication.instance()
		self._setBusy(True, 'Scanning software...', cancelable=True)
		self._scanInProgress = True
		if not app.StartSoftwareScan(swHandlers):
			logger.warning('Could not start software scan: another scan is already running')
			self._scanInProgress = False
			self._setBusy(False)

	def _onScanProgress(self, stage: str, text: str, current: int, total: int):
		if not self._scanInProgress:
			return
		self.busyOverlay.SetProgress(text, current, total)

	def _onScanFinished(self, results: dict):
		if not self._scanInProgress:
			return
		self._scanInProgress = False
		QApplication.instance().CommitSoftwareDescriptors(results)
		count: int = sum(len(descs) for descsMap in results.values() for descs in descsMap.values())
		self.statusBar.showMessage(f'Scan finished: {count} item(s) found', 5000)
		self._startBuildingViews()

	def _onScanCancelled(self):
		if not self._scanInProgress:
			return
		self._scanInProgress = False
		self.statusBar.showMessage('Scan cancelled', 5000)
		self._setBusy(False)

	def _onScanFailed(self, error: str):
		if not self._scanInProgress:
			return
		self._scanInProgress = False
		self.statusBar.showMessage(f'Scan failed: {error}', 10000)
		self._setBusy(False)

	def _onCancelRequested(self):
		if self._scanInProgress:
			QApplication.instance().GetScanController().Cancel()

	def _setBusy(self, busy: bool, title: str = '', cancelable: bool = False):
		""" Grays out the window (overlay with progress) and disables all actions/shortcuts while busy. """
		if busy:
			if self._busy:
				self.busyOverlay.SetTitle(title)
				self.busyOverlay.SetCancelable(cancelable)
				self.busyOverlay.SetProgress('', 0, 0)
				return
			self._busy = True
			self._actionsDisabledWhileBusy = [a for a in self.findChildren(QAction) if a.isEnabled()]
			for action in self._actionsDisabledWhileBusy:
				action.setEnabled(False)
			self.tagsDock.setEnabled(False)
			self.busyOverlay.ShowBusy(title, cancelable)
			return

		if not self._busy:
			return
		self._busy = False
		for action in self._actionsDisabledWhileBusy:
			try:
				action.setEnabled(True)
			except RuntimeError:
				pass  # action was deleted in the meantime
		self._actionsDisabledWhileBusy = list()
		self.tagsDock.setEnabled(True)
		self.busyOverlay.HideBusy()

	def StopBackgroundWork(self):
		""" Stops the running scan (blocking until its thread stops) and the views building. """
		if self._scanInProgress:
			self._scanInProgress = False
			QApplication.instance().GetScanController().CancelAndWait()
		self._abortBuildingViews()
		self._setBusy(False)

	def _setupTagsDock(self):
		self.tagsPalette: TagsPaletteWidget = TagsPaletteWidget(self)

		self.tagsDock: QDockWidget = QDockWidget("Tags Palette", self)
		self.tagsDock.setObjectName("TagsPaletteDock")
		self.tagsDock.setWidget(self.tagsPalette)
		# self.tagsDock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
		self.tagsDock.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
		self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.tagsDock)
		self.tagsDock.hide()  # hidden by default; toggled via the View menu

		toggleAction: QAction = self.tagsDock.toggleViewAction()
		toggleAction.setText("Tags &Palette")
		toggleAction.setShortcut("Ctrl+T")
		self.viewMenu.addAction(toggleAction)

		# Follow the view clicked into within a split (see _findActiveSoftwareHandler)
		QApplication.instance().focusChanged.connect(self._onFocusChanged)

		# Keep the palette's active-context filter in sync with the current tab
		self.tabsWidget.currentChanged.connect(lambda _idx: self.tagsPalette.OnActiveContextChanged())

	def _getActiveContext(self) -> tuple[str, str]:
		""" Returns (pluginID, softwareID) of the currently active view tab, or ('', '') if unavailable. """
		try:
			tabsWidget = getattr(self, 'tabsWidget', None)
			if tabsWidget is None:
				return '', ''
			swHandler = self._findActiveSoftwareHandler(tabsWidget.currentWidget())
			if swHandler is None:
				return '', ''
			return swHandler.pluginID, swHandler.GetID()
		except Exception as e:
			logger.warning(f"Failed to resolve active tag context: {e}")
			return '', ''

	def _findActiveSoftwareHandler(self, widget: QWidget | None) -> SoftwareHandler | None:
		""" The software of the view the user is looking at within a page widget: descends into the current tab of tab
		groups, and into the views of a split (the one last focused, else the software all its views share). """
		if widget is None:
			return None
		if (swHandler := getattr(widget, 'swHandler', None)) is not None:
			return swHandler
		if (content := getattr(widget, 'qavmContent', None)) is not None:  # a caption wrapper
			return self._findActiveSoftwareHandler(content)
		if isinstance(widget, QTabWidget):
			return self._findActiveSoftwareHandler(widget.currentWidget())
		if isinstance(widget, QSplitter):
			children: list[QWidget] = [w for w in (widget.widget(i) for i in range(widget.count())) if w is not None]
			focused: QWidget | None = self._lastFocusedViewWidget()
			for child in children:
				if focused is not None and (child is focused or child.isAncestorOf(focused)):
					return self._findActiveSoftwareHandler(child)
			handlers = [self._findActiveSoftwareHandler(child) for child in children]
			if handlers and all(h is handlers[0] for h in handlers):
				return handlers[0]
		return None

	def _lastFocusedViewWidget(self) -> QWidget | None:
		widget: QWidget | None = getattr(self, '_lastFocusedView', None)
		try:
			widget.objectName() if widget is not None else None
			return widget
		except RuntimeError:
			return None  # underlying C++ object already deleted

	def _onFocusChanged(self, _old: QWidget | None, new: QWidget | None):
		""" Remembers the last focused widget within the views (not e.g. the tags palette), so clicking into a view of
		a split makes the tags palette follow its software. """
		tabsWidget = getattr(self, 'tabsWidget', None)
		if new is None or tabsWidget is None:
			return
		try:
			if not tabsWidget.isAncestorOf(new):
				return
		except RuntimeError:
			return
		before = self._getActiveContext()
		self._lastFocusedView = new
		if self._getActiveContext() != before and (palette := getattr(self, 'tagsPalette', None)) is not None:
			palette.OnActiveContextChanged()

	def _restoreTagsDockState(self):
		""" Restores the tags palette dock layout (visibility / floating / docked side) and
		its filter state from the last session. """
		# Restore the tags palette dock layout (visibility / floating / docked side) from the last session.
		savedWindowState: str = self.qavmSettings.GetMainWindowState()
		if savedWindowState:
			self.restoreState(QByteArray.fromBase64(savedWindowState.encode('ascii')))

		# When there's no restored dock layout, the first manual activation should dock the
		# palette to the right at its minimum width (instead of some arbitrary default width).
		self._tagsDockSizeApplied: bool = bool(savedWindowState)
		self.tagsDock.visibilityChanged.connect(self._onTagsDockVisibilityChanged)

		# Restore the tags palette filter (preset + custom filter values) from the last session.
		savedFilter: dict = self.qavmSettings.GetTagsPaletteFilter()
		if savedFilter:
			self.tagsPalette.ApplyFilterState(savedFilter)

	def _onTagsDockVisibilityChanged(self, visible: bool):
		""" On the first activation without a restored layout, dock the palette to the right
		at its minimum width. """
		if not visible or self._tagsDockSizeApplied:
			return
		self._tagsDockSizeApplied = True
		if self.tagsDock.isFloating():
			return
		self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.tagsDock)
		minWidth: int = max(self.tagsDock.minimumSizeHint().width(), self.tagsPalette.minimumSizeHint().width())
		# Defer so the resize is applied after the dock has been laid out for the first time.
		QTimer.singleShot(0, lambda: self.resizeDocks([self.tagsDock], [minWidth], Qt.Orientation.Horizontal))

	@contextmanager
	def _frozenTagsDockWidth(self):
		""" Temporarily pins the tags dock width so it doesn't grab the space momentarily
		vacated by the central widget while it is rebuilt. """
		dock: QDockWidget | None = getattr(self, 'tagsDock', None)
		if dock is None or not dock.isVisible() or dock.isFloating():
			yield
			return
		width: int = dock.width()
		oldMin: int = dock.minimumWidth()
		oldMax: int = dock.maximumWidth()
		dock.setFixedWidth(width)
		try:
			yield
		finally:
			# Keep the width pinned through the deferred relayout, then restore resizability.
			def _restore():
				dock.setMinimumWidth(oldMin)
				dock.setMaximumWidth(oldMax)
			QTimer.singleShot(0, _restore)

	def _onTabChanged(self, index: int):
		if pageID := self.tabsWidget.uidAt(index):
			self.qavmSettings.SetWorkspaceLastOpenedPage(self.workspaceUID, pageID)
			self.qavmSettings.Save()  # TODO: should save now or later once per all changes?

		if getattr(self, 'tableWidget', None) is not None:
			self.tableWidget.clearFocus()

	def closeEvent(self, event):
		self.StopBackgroundWork()
		self._saveUIState()
		super().closeEvent(event)

	def _saveUIState(self):
		""" Persists per-workspace table state (sorting + column widths) and the global window/tags palette state. """
		self._persistTableViewStates()

		windowStateB64: str = bytes(self.saveState().toBase64().data()).decode('ascii')
		self.qavmSettings.SetMainWindowState(windowStateB64)

		windowGeometryB64: str = bytes(self.saveGeometry().toBase64().data()).decode('ascii')
		self.qavmSettings.SetMainWindowGeometry(windowGeometryB64)

		if getattr(self, 'tagsPalette', None) is not None:
			self.qavmSettings.SetTagsPaletteFilter(self.tagsPalette.GetFilterState())

		self.qavmSettings.Save()

	def _restoreWindowGeometry(self):
		""" Restores the window position/size onto the same screen; falls back to centering on the primary screen. """
		geometryB64: str = self.qavmSettings.GetMainWindowGeometry()
		if geometryB64:
			restored: bool = self.restoreGeometry(QByteArray.fromBase64(geometryB64.encode('ascii')))
			if restored and self._isOnAvailableScreen():
				return
		self._centerOnPrimaryScreen()

	def _isOnAvailableScreen(self) -> bool:
		""" Returns True if the window's frame is visible on at least one currently available screen. """
		frame = self.frameGeometry()
		for screen in QApplication.screens():
			if screen.availableGeometry().intersects(frame):
				return True
		return False

	def _centerOnPrimaryScreen(self):
		screen = QApplication.primaryScreen()
		if screen is None:
			return
		frame = self.frameGeometry()
		frame.moveCenter(screen.availableGeometry().center())
		self.move(frame.topLeft())
		
	def _showNoteEditorDialog(self, desc: BaseDescriptor):
		"""
		Open a Note Editor dialog for the given descriptor.
		This is a placeholder for the actual implementation.
		"""
		noteEditor = NoteEditorDialog(desc, self)
		if noteEditor.exec() == QDialog.DialogCode.Accepted:
			desc.descDataUpdated.emit()
	
	
	def _wrapWidgetWithTags(self, widget: QWidget, parent: QWidget, desc: BaseDescriptor) -> QWidget:
		wrapper = QWidget(parent)
		layout = QVBoxLayout(wrapper)
		layout.setContentsMargins(0, 0, 0, 0)
		layout.setSpacing(5)

		layout.addWidget(widget)

		# Create a label for tags
		tagsLabel = QLabel(wrapper)
		tagsLabel.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
		tagsLabel.setWordWrap(True)
		tagsLabel.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
		tagsLabel.setStyleSheet("QLabel { color: gray; font-size: 10px; }")  # Style the tags label
		
		descData: DescriptorDataImpl = self.descDataManager.GetDescriptorData(desc)
		for tagUID in descData.tags:
			if tag := self.tagsManager.GetTag(tagUID):
				tagsLabel.setText(f"{tagsLabel.text()} <span style='color: {tag.GetColor()};'>#{tag.GetName()}</span> ")

		tagsLabel.setWordWrap(True)  # Allow word wrapping for the tags label
		layout.addWidget(tagsLabel)
		wrapper.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

		return wrapper

	def _createFlowLayoutWithFromWidgets(self, parent, widgets: list[QWidget]):
		flWidget = QWidget(parent)
		flWidget.setMinimumWidth(50)

		flowLayout = FlowLayout(flWidget, margin=5, hspacing=5, vspacing=5)
		flowLayout.setSpacing(0)

		for widget in widgets:
			widget.setFixedWidth(widget.sizeHint().width())
			flowLayout.addWidget(widget)

		return flWidget
	
	def _wrapWidgetInScrollArea(self, widget, parent):
		scrollWidget = QScrollArea(parent)
		scrollWidget.setWidgetResizable(True)
		scrollWidget.setWidget(widget)
		return scrollWidget
	
	def _updateWindowTitle(self):
		workspace: Workspace = QApplication.instance().GetWorkspace()
		swHandlers, _ = workspace.GetSourceSoftwareHandlers()
		swTitle: str = ', '.join([f'{sw.GetName()}' for sw in swHandlers])[:50]
		name: str = workspace.GetName()
		title: str = f'{name} [{swTitle}]' if name and name != swTitle else f'[{swTitle}]'
		self.setWindowTitle(f'QAVM {GetQAVMVersionVariant()} - {title}')

	# ##################################################################
	# ####################### Workspace editing ########################
	# ##################################################################
	def _setupTabContextMenu(self, tabsWidget: MyTabWidget):
		tabBar = tabsWidget.tabBar()
		tabBar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
		tabBar.customContextMenuRequested.connect(self._showTabContextMenu)

	def _showTabContextMenu(self, pos: QPoint):
		if self._busy:
			return
		index: int = self.tabsWidget.tabBar().tabAt(pos)
		pageID: str = self.tabsWidget.uidAt(index) if index >= 0 else ''
		workspace: Workspace = QApplication.instance().GetWorkspace()
		page: Page | None = workspace.GetPage(pageID) if pageID else None

		menu = QMenu(self)
		if page is not None:
			menu.addAction('Rename Tab...', partial(self._renamePage, pageID))
			menu.addAction('Tab Color...', partial(self._choosePageColor, pageID))
			resetColorAction = menu.addAction('Default Tab Color', partial(self._setPageColor, pageID, ''))
			resetColorAction.setEnabled(bool(page.color))
			removeAction = menu.addAction('Remove Tab', partial(self._removePage, pageID))
			removeAction.setEnabled(len(workspace.GetPages()) > 1)
			menu.addSeparator()
		menu.addAction(self.actionEditWorkspace)
		menu.addAction(self.actionSaveWorkspaceAs)
		if workspace.IsTemplate():
			menu.addSeparator()
			note = menu.addAction(f'"{workspace.GetName()}" is a preset: changes create your own copy')
			note.setEnabled(False)
		menu.exec(self.tabsWidget.tabBar().mapToGlobal(pos))

	def _editableWorkspace(self) -> Workspace:
		""" Copy-on-write: returns the current workspace if it is a user workspace, otherwise switches to a new user
		copy of it (same pages, UI state copied) and returns that. """
		app = QApplication.instance()
		workspace: Workspace = app.GetWorkspace()
		editable: Workspace = app.GetWorkspaceManager().EnsureEditable(workspace)
		if editable is not workspace:
			app.SetWorkspace(editable)
			self.workspaceUID = editable.GetUID()
			self.qavmSettings.SetWorkspaceLastUID(editable.GetUID())
			self.qavmSettings.Save()
			self._updateWindowTitle()
			self.statusBar.showMessage(f'"{workspace.GetName()}" is a preset, your changes are saved in your own workspace "{editable.GetName()}"', 10000)
		return editable

	def _renamePage(self, pageID: str):
		widget: QWidget | None = self.tabsWidget.getTabByUid(pageID)
		page: Page | None = QApplication.instance().GetWorkspace().GetPage(pageID)
		if widget is None or page is None:
			return
		defaultTitle: str = self._pageDefaultTitles.get(pageID, '')
		text, ok = QInputDialog.getText(self, 'Rename Tab', f'Tab title (empty: "{defaultTitle}"):', text=page.title or defaultTitle)
		if not ok:
			return
		title: str = text.strip()
		if title == defaultTitle:
			title = ''
		page = self._editableWorkspace().GetPage(pageID)
		page.title = title
		QApplication.instance().GetWorkspaceManager().Save()
		self.tabsWidget.setTabText(self.tabsWidget.indexOf(widget), title or defaultTitle)

	def _choosePageColor(self, pageID: str):
		page: Page | None = QApplication.instance().GetWorkspace().GetPage(pageID)
		if page is None:
			return
		color: QColor = QColorDialog.getColor(QColor(page.color) if page.color else QColor('#4fc3f7'), self, 'Tab Color')
		if color.isValid():
			self._setPageColor(pageID, color.name())

	def _setPageColor(self, pageID: str, color: str):
		if (page := self._editableWorkspace().GetPage(pageID)) is None:
			return
		page.color = color
		QApplication.instance().GetWorkspaceManager().Save()
		self.tabsWidget.setTabColorByUid(pageID, color)

	def _removePage(self, pageID: str):
		widget: QWidget | None = self.tabsWidget.getTabByUid(pageID)
		workspace: Workspace = self._editableWorkspace()
		page: Page | None = workspace.GetPage(pageID)
		if page is None or widget is None or len(workspace.GetPages()) <= 1:
			return
		workspace.pages.remove(page)
		QApplication.instance().GetWorkspaceManager().Save()
		self.tableWidgets = [t for t in self.tableWidgets if t is not widget and not widget.isAncestorOf(t)]
		if getattr(self, 'tableWidget', None) is not None and self.tableWidget not in self.tableWidgets:
			self.tableWidget = self.tableWidgets[-1] if self.tableWidgets else None
		self.tabsWidget.removeTabByUid(pageID)
		widget.deleteLater()

	def _editWorkspace(self):
		if self._busy:
			return
		app = QApplication.instance()
		workspaceManager = app.GetWorkspaceManager()
		original: Workspace = app.GetWorkspace()
		working: Workspace = workspaceManager.CreateEditableCopy(original)
		title: str = f'Customize "{original.GetName()}" (saved as your own workspace)' if original.IsTemplate() else 'Edit Workspace'
		editor = WorkspaceEditorDialog(working, self.pluginManager, self, title)
		if editor.exec() != QDialog.DialogCode.Accepted:
			return
		self._persistTableViewStates()  # the edited workspace keeps the table states of its panels
		self.qavmSettings.Save()
		stored: Workspace = workspaceManager.CommitEdited(original, working)
		QTimer.singleShot(0, partial(self.dialogsManager.ReloadWorkspace, stored))  # rebuilds this window

	def _saveWorkspaceAs(self):
		if self._busy:
			return
		app = QApplication.instance()
		workspaceManager = app.GetWorkspaceManager()
		original: Workspace = app.GetWorkspace()
		suggested: str = workspaceManager.CreateEditableCopy(original).GetName() if original.IsTemplate() else f'{original.GetName()} (copy)'
		name, ok = QInputDialog.getText(self, 'Save Workspace As', 'Name of the new workspace:', text=suggested)
		if not ok or not name.strip():
			return
		self._persistTableViewStates()
		copyWorkspace: Workspace = workspaceManager.Duplicate(original, name.strip())
		app.SetWorkspace(copyWorkspace)
		self.workspaceUID = copyWorkspace.GetUID()
		self.qavmSettings.SetWorkspaceLastUID(copyWorkspace.GetUID())
		self.qavmSettings.Save()
		self._updateWindowTitle()
		self.statusBar.showMessage(f'Saved as "{copyWorkspace.GetName()}"', 5000)

	def _switchToPluginSelection(self, swUID: str = ''):
		app = QApplication.instance()
		app.SetWorkspace(Workspace())  # reset the workspace to force workspace manager dialog

		self.qavmSettings.SetWorkspaceLastUID('')
		self.qavmSettings.Save()  # TODO: storing the setting without being sure that the plugin runs leads to a deadlock (start and crash)
		
		self.dialogsManager.ShowWorkspaceManager()
	
	def _showAboutDialog(self):
		aboutDialog: AboutDialog = AboutDialog(self, self.pluginManager)
		aboutDialog.exec()

	def _checkForUpdates(self):
		app = QApplication.instance()
		app.GetUpdateManager().CheckNow(force=True, manual=True)