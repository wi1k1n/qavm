from PyQt6.QtWidgets import (
	QMainWindow, QWidget, QVBoxLayout, QPushButton, QSizePolicy, QMessageBox, QApplication,
	QTabWidget, QListWidget, QTreeWidget, QTreeWidgetItem, QHBoxLayout, QLabel, QListWidgetItem,
	QMenuBar, QMenu, QDialog, QAbstractItemView, QInputDialog,
)
from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtGui import QAction
from functools import partial
from typing import Optional
import sys

from qavm.manager_plugin import PluginManager, QAVMPlugin, SoftwareHandler, UID
from qavm.manager_workspaces import WorkspaceManager, Workspace
from qavm.window_workspace_editor import WorkspaceEditorDialog
from qavm.manager_settings import SettingsManager, QAVMGlobalSettings
from qavm.window_about import AboutDialog

import qavm.logs as logs
logger = logs.logger


class ReorderableListWidget(QListWidget):
	itemsReordered = pyqtSignal()

	def __init__(self, parent: QWidget | None = None):
		super().__init__(parent)
		self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
		self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
		self.setDragEnabled(True)
		self.setAcceptDrops(True)
		self.setDefaultDropAction(Qt.DropAction.MoveAction)

	def dropEvent(self, event):
		super().dropEvent(event)
		self.itemsReordered.emit()


class EditFavoritesDialog(QDialog):
	def __init__(self, workspaceManager: WorkspaceManager, qavmSettings: QAVMGlobalSettings, parent: QWidget | None = None):
		super().__init__(parent)
		self.workspaceManager = workspaceManager
		self.qavmSettings = qavmSettings
		self.setWindowTitle("Edit Favorites")
		self.setMinimumSize(650, 400)
		self.setModal(True)

		# Build workspace lookup: workspace UID -> (Workspace, origin label)
		self._wsLookup: dict[str, tuple[Workspace, str]] = {}
		for ws in self.workspaceManager.GetAll():
			self._wsLookup[ws.GetUID()] = (ws, self.workspaceManager.GetOriginLabel(ws))

		mainLayout = QVBoxLayout(self)

		panelsLayout = QHBoxLayout()

		# Left panel: available workspaces
		leftLayout = QVBoxLayout()
		leftLayout.addWidget(QLabel("Available:"))
		self.availableList = ReorderableListWidget()
		self.availableList.itemsReordered.connect(self._sortAndRebuildAvailable)
		leftLayout.addWidget(self.availableList)
		panelsLayout.addLayout(leftLayout)

		# Center buttons: add/remove
		centerLayout = QVBoxLayout()
		centerLayout.addStretch()
		self.addButton = QPushButton(">>")
		self.addButton.setFixedWidth(40)
		self.addButton.clicked.connect(self._addToFavorites)
		centerLayout.addWidget(self.addButton)
		self.removeButton = QPushButton("<<")
		self.removeButton.setFixedWidth(40)
		self.removeButton.clicked.connect(self._removeFromFavorites)
		centerLayout.addWidget(self.removeButton)
		centerLayout.addStretch()
		panelsLayout.addLayout(centerLayout)

		# Right panel: favorites (ordered)
		rightLayout = QVBoxLayout()
		rightLayout.addWidget(QLabel("Favorites:"))
		self.favoritesList = ReorderableListWidget()
		self.favoritesList.itemsReordered.connect(self._reapplyFavoriteWidgets)
		rightLayout.addWidget(self.favoritesList)

		panelsLayout.addLayout(rightLayout)
		mainLayout.addLayout(panelsLayout)

		# Save button
		buttonLayout = QHBoxLayout()
		buttonLayout.addStretch()
		saveButton = QPushButton("Save")
		saveButton.clicked.connect(self._save)
		buttonLayout.addWidget(saveButton)
		mainLayout.addLayout(buttonLayout)

		self._populateLists()

	def _makeItemWidget(self, ws: Workspace, originLabel: str) -> QWidget:
		widget = QWidget()
		layout = QHBoxLayout(widget)
		layout.setContentsMargins(4, 2, 4, 2)
		nameLabel = QLabel(ws.GetName())
		layout.addWidget(nameLabel)
		layout.addStretch()
		pluginLabel = QLabel(originLabel)
		pluginLabel.setStyleSheet("font-style: italic; color: gray;")
		layout.addWidget(pluginLabel)
		return widget

	def _addListItem(self, listWidget: QListWidget, ws: Workspace, originLabel: str):
		item = QListWidgetItem(listWidget)
		item.setData(Qt.ItemDataRole.UserRole, ws.GetUID())
		item.setToolTip(f'{originLabel}\nID: {ws.GetUID()}')
		widget = self._makeItemWidget(ws, originLabel)
		item.setSizeHint(QSize(widget.sizeHint().width(), 28))
		listWidget.setItemWidget(item, widget)

	def _populateLists(self):
		favoriteIDs: list[str] = self.qavmSettings.GetFavoriteWorkspaceIDs()

		# Populate favorites in saved order
		for wsID in favoriteIDs:
			if wsID in self._wsLookup:
				ws, originLabel = self._wsLookup[wsID]
				self._addListItem(self.favoritesList, ws, originLabel)

		# Populate available (non-favorites), sorted alphabetically
		availableIDs = [wsID for wsID in self._wsLookup if wsID not in favoriteIDs]
		for wsID in self._sortIDsByName(availableIDs):
			ws, originLabel = self._wsLookup[wsID]
			self._addListItem(self.availableList, ws, originLabel)

	def _sortIDsByName(self, wsIDs: list[str]) -> list[str]:
		return sorted(wsIDs, key=lambda wsID: self._wsLookup[wsID][0].GetName().lower())

	def _addToFavorites(self):
		for item in self.availableList.selectedItems():
			wsID = item.data(Qt.ItemDataRole.UserRole)
			row = self.availableList.row(item)
			self.availableList.takeItem(row)
			ws, originLabel = self._wsLookup[wsID]
			self._addListItem(self.favoritesList, ws, originLabel)

	def _removeFromFavorites(self):
		for item in self.favoritesList.selectedItems():
			wsID = item.data(Qt.ItemDataRole.UserRole)
			row = self.favoritesList.row(item)
			self.favoritesList.takeItem(row)
			ws, originLabel = self._wsLookup[wsID]
			self._addListItem(self.availableList, ws, originLabel)
		self._sortAndRebuildAvailable()

	def _reapplyFavoriteWidgets(self):
		# Drag-and-drop recreates items and drops their item widgets,
		# so rebuild the widgets from the preserved item data after a reorder.
		for i in range(self.favoritesList.count()):
			item = self.favoritesList.item(i)
			wsID = item.data(Qt.ItemDataRole.UserRole)
			ws, originLabel = self._wsLookup[wsID]
			widget = self._makeItemWidget(ws, originLabel)
			item.setSizeHint(QSize(widget.sizeHint().width(), 28))
			self.favoritesList.setItemWidget(item, widget)

	def _sortAndRebuildAvailable(self):
		# Collect current IDs, then rebuild the list alphabetically. This also
		# restores item widgets dropped during a cross-list drag-and-drop.
		wsIDs: list[str] = []
		for i in range(self.availableList.count()):
			item = self.availableList.item(i)
			wsIDs.append(item.data(Qt.ItemDataRole.UserRole))
		self.availableList.clear()
		for wsID in self._sortIDsByName(wsIDs):
			ws, originLabel = self._wsLookup[wsID]
			self._addListItem(self.availableList, ws, originLabel)

	def _save(self):
		favoriteIDs: list[str] = []
		for i in range(self.favoritesList.count()):
			item = self.favoritesList.item(i)
			favoriteIDs.append(item.data(Qt.ItemDataRole.UserRole))
		self.qavmSettings.SetFavoriteWorkspaceIDs(favoriteIDs)
		self.qavmSettings.Save()
		self.accept()


class WorkspaceManagerWindow(QMainWindow):
	def __init__(self, parent: QWidget | None = None) -> None:
		super().__init__(parent)

		self.setWindowTitle("Workspace Manager")
		self.resize(640, 400)

		app = QApplication.instance()
		self.dialogsManager = app.GetDialogsManager()
		self.pluginManager: PluginManager = app.GetPluginManager()
		self.workspaceManager: WorkspaceManager = app.GetWorkspaceManager()
		self.settingsManager: SettingsManager = app.GetSettingsManager()
		self.qavmSettings: QAVMGlobalSettings = self.settingsManager.GetQAVMSettings()

		self._setupMenuBar()

		self.tabWidget = QTabWidget(self)
		self.setCentralWidget(self.tabWidget)

		self.tabWidget.addTab(self._createFavoritesTab(), "Favorites")
		self.userWorkspacesTabIndex: int = self.tabWidget.addTab(self._createUserWorkspacesTab(), "My Workspaces")
		self.systemWorkspacesTabIndex: int = self.tabWidget.addTab(self._createPluginsTab(), "System Workspaces")

		if not self.qavmSettings.GetFavoriteWorkspaceIDs():
			self.tabWidget.setCurrentIndex(self.userWorkspacesTabIndex if self.workspaceManager.GetUserWorkspaces() else self.systemWorkspacesTabIndex)

	def _setupMenuBar(self):
		menuBar: QMenuBar = self.menuBar()
		menuBar.setNativeMenuBar(True)

		fileMenu = QMenu("&File", self)
		newWorkspaceAction = QAction("&New Workspace...", self)
		newWorkspaceAction.triggered.connect(self._newUserWorkspace)
		fileMenu.addAction(newWorkspaceAction)
		editFavoritesAction = QAction("Edit &Favorites", self)
		editFavoritesAction.triggered.connect(self._showEditFavoritesDialog)
		fileMenu.addAction(editFavoritesAction)
		fileMenu.addSeparator()
		exitAction = QAction("E&xit", self)
		exitAction.triggered.connect(self.close)
		fileMenu.addAction(exitAction)
		menuBar.addMenu(fileMenu)

		helpMenu = QMenu("&Help", self)
		aboutAction = QAction("&About", self)
		aboutAction.triggered.connect(self._showAboutDialog)
		helpMenu.addAction(aboutAction)
		menuBar.addMenu(helpMenu)

	def _showEditFavoritesDialog(self):
		dialog = EditFavoritesDialog(self.workspaceManager, self.qavmSettings, self)
		if dialog.exec() == QDialog.DialogCode.Accepted:
			self._refreshFavoritesTab()

	def _showAboutDialog(self):
		aboutDialog = AboutDialog(self, self.pluginManager)
		aboutDialog.exec()

	def _createFavoritesTab(self) -> QWidget:
		self.favoritesTab = QWidget()
		self.favoritesLayout = QVBoxLayout(self.favoritesTab)
		self._populateFavorites()
		return self.favoritesTab

	def _populateFavorites(self):
		favoriteIDs: list[str] = self.qavmSettings.GetFavoriteWorkspaceIDs()

		for wsUID in favoriteIDs:
			if ws := self.workspaceManager.Resolve(wsUID):
				self.favoritesLayout.addWidget(self._makeWorkspaceButton(ws))

		if not favoriteIDs:
			emptyWidget = QWidget()
			emptyLayout = QVBoxLayout(emptyWidget)
			emptyLayout.setContentsMargins(0, 0, 0, 0)
			emptyLayout.addStretch()

			emptyLabel = QLabel("No favorites yet")
			emptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
			emptyLayout.addWidget(emptyLabel, 0, Qt.AlignmentFlag.AlignCenter)

			emptyLayout.addSpacing(12)

			editButton = QPushButton("Edit Favorites")
			editButton.clicked.connect(self._showEditFavoritesDialog)
			emptyLayout.addWidget(editButton, 0, Qt.AlignmentFlag.AlignCenter)

			emptyLayout.addStretch()
			self.favoritesLayout.addWidget(emptyWidget)

	def _refreshFavoritesTab(self):
		while self.favoritesLayout.count():
			item = self.favoritesLayout.takeAt(0)
			if widget := item.widget():
				widget.deleteLater()
		self._populateFavorites()

	def _createPluginsTab(self) -> QWidget:
		tab = QWidget()
		layout = QVBoxLayout(tab)

		for plugin in self.pluginManager.GetPlugins():
			for ws in self.workspaceManager.GetTemplates(plugin.GetUID()):
				button: QPushButton = self._makeWorkspaceButton(ws)
				button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
				button.customContextMenuRequested.connect(partial(self._showTemplateContextMenu, ws, button))
				layout.addWidget(button)

		return tab

	def _showTemplateContextMenu(self, ws: Workspace, button: QPushButton, pos):
		menu = QMenu(self)
		menu.addAction('Customize (create my own copy)...', partial(self._editWorkspace, ws))
		menu.exec(button.mapToGlobal(pos))

	# ----------------------------- My Workspaces -----------------------------
	def _createUserWorkspacesTab(self) -> QWidget:
		tab = QWidget()
		layout = QHBoxLayout(tab)

		self.userWorkspacesList = QListWidget()
		self.userWorkspacesList.itemDoubleClicked.connect(lambda item: self._openUserWorkspace(item.data(Qt.ItemDataRole.UserRole)))
		self.userWorkspacesList.currentItemChanged.connect(lambda *_: self._updateUserWorkspaceButtons())
		layout.addWidget(self.userWorkspacesList, 1)

		buttonsLayout = QVBoxLayout()
		self.userWsButtons: dict[str, QPushButton] = {}
		for key, title, handler in (
				('open', 'Open', lambda: self._openUserWorkspace(self._selectedUserWorkspaceUID())),
				('new', 'New...', self._newUserWorkspace),
				('edit', 'Edit...', lambda: self._editWorkspace(self.workspaceManager.Resolve(self._selectedUserWorkspaceUID()))),
				('duplicate', 'Duplicate', self._duplicateUserWorkspace),
				('rename', 'Rename...', self._renameUserWorkspace),
				('delete', 'Delete', self._deleteUserWorkspace)):
			button = QPushButton(title)
			button.clicked.connect(handler)
			buttonsLayout.addWidget(button)
			self.userWsButtons[key] = button
		buttonsLayout.addStretch()
		layout.addLayout(buttonsLayout)

		self._populateUserWorkspaces()
		return tab

	def _populateUserWorkspaces(self, selectUID: str = '') -> None:
		currentUID: str = selectUID or self._selectedUserWorkspaceUID()
		self.userWorkspacesList.clear()
		for ws in self.workspaceManager.GetUserWorkspaces():
			item = QListWidgetItem(ws.GetName())
			item.setData(Qt.ItemDataRole.UserRole, ws.GetUID())
			template: Workspace | None = self.workspaceManager.Resolve(ws.GetTemplateUID()) if ws.GetTemplateUID() else None
			item.setToolTip(f'{len(ws.GetPages())} page(s)' + (f'\nBased on: {template.GetName()}' if template else ''))
			self.userWorkspacesList.addItem(item)
			if ws.GetUID() == currentUID:
				self.userWorkspacesList.setCurrentItem(item)
		if self.userWorkspacesList.currentItem() is None and self.userWorkspacesList.count():
			self.userWorkspacesList.setCurrentRow(0)
		if not self.userWorkspacesList.count():
			placeholder = QListWidgetItem('No workspaces yet: create one with "New...", or customize a system workspace (right-click it)')
			placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
			self.userWorkspacesList.addItem(placeholder)
		self._updateUserWorkspaceButtons()

	def _selectedUserWorkspaceUID(self) -> str:
		item: QListWidgetItem | None = self.userWorkspacesList.currentItem()
		return (item.data(Qt.ItemDataRole.UserRole) or '') if item is not None else ''

	def _updateUserWorkspaceButtons(self) -> None:
		hasSelection: bool = bool(self._selectedUserWorkspaceUID())
		for key, button in self.userWsButtons.items():
			button.setEnabled(key == 'new' or hasSelection)

	def _openUserWorkspace(self, uid: str) -> None:
		if ws := self.workspaceManager.Resolve(uid or ''):
			self.selectWorkspaceButtonClicked(ws)

	def _newUserWorkspace(self) -> None:
		self._editWorkspace(None)

	def _editWorkspace(self, original: Workspace | None) -> None:
		""" Edits a user workspace, or creates a new one (original None) or a customized copy of a template. """
		working: Workspace = self.workspaceManager.CreateEditableCopy(original)
		if original is None:
			title = 'New Workspace'
		elif original.IsTemplate():
			title = f'Customize "{original.GetName()}" (saved as your own workspace)'
		else:
			title = 'Edit Workspace'
		editor = WorkspaceEditorDialog(working, self.pluginManager, self, title)
		if editor.exec() != QDialog.DialogCode.Accepted:
			return
		stored: Workspace = self.workspaceManager.CommitEdited(original, working)
		self._populateUserWorkspaces(selectUID=stored.GetUID())
		self._refreshFavoritesTab()  # a favorite may have been renamed
		self.tabWidget.setCurrentIndex(self.userWorkspacesTabIndex)

	def _duplicateUserWorkspace(self) -> None:
		if ws := self.workspaceManager.Resolve(self._selectedUserWorkspaceUID()):
			self._populateUserWorkspaces(selectUID=self.workspaceManager.Duplicate(ws).GetUID())

	def _renameUserWorkspace(self) -> None:
		ws: Workspace | None = self.workspaceManager.Resolve(self._selectedUserWorkspaceUID())
		if ws is None:
			return
		name, ok = QInputDialog.getText(self, 'Rename Workspace', 'Name:', text=ws.GetName())
		if ok and name.strip():
			self.workspaceManager.Rename(ws.GetUID(), name.strip())
			self._populateUserWorkspaces(selectUID=ws.GetUID())
			self._refreshFavoritesTab()

	def _deleteUserWorkspace(self) -> None:
		ws: Workspace | None = self.workspaceManager.Resolve(self._selectedUserWorkspaceUID())
		if ws is None:
			return
		answer = QMessageBox.question(self, 'Delete Workspace', f'Delete the workspace "{ws.GetName()}"?\nThis can not be undone.')
		if answer != QMessageBox.StandardButton.Yes:
			return
		self.workspaceManager.Delete(ws.GetUID())
		self._populateUserWorkspaces()
		self._refreshFavoritesTab()

	def _makeWorkspaceButton(self, ws: Workspace) -> QPushButton:
		originLabel: str = self.workspaceManager.GetOriginLabel(ws)
		button = QPushButton(ws.GetName())
		tooltip: str = originLabel
		if ws.IsTemplate() and (plugin := self.pluginManager.GetPlugin(ws.GetPluginID())):
			tooltip += f'\nVersion: {plugin.GetVersionStr()}\nPlugin: {plugin.GetExecutablePath()}'
		button.setToolTip(f'{tooltip}\nID: {ws.GetUID()}')
		button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		button.clicked.connect(partial(self.selectWorkspaceButtonClicked, ws))

		btnLayout = QHBoxLayout(button)
		btnLayout.setContentsMargins(8, 0, 8, 0)
		pluginLabel = QLabel(originLabel)
		pluginLabel.setStyleSheet("font-style: italic; background: transparent;")
		pluginLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
		btnLayout.addWidget(pluginLabel, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
		btnLayout.addStretch()
		return button

	# def createPresetsTab(self) -> QWidget:
	# 	swHandlers: list[tuple[str, str, SoftwareHandler]] = self.pluginManager.GetSoftwareHandlers()
		
	# 	items: list[QListWidgetItem] = []
	# 	for pluginID, softwareID, swHandler in swHandlers:
	# 		item: QListWidgetItem = QListWidgetItem(swHandler.GetName())
	# 		item.setToolTip(f'{pluginID}#{softwareID}')
	# 		item.setData(Qt.ItemDataRole.UserRole, swHandler)
	# 		items.append(item)

	# 	tab = QWidget()
	# 	layout = QHBoxLayout(tab)

	# 	# Left: Software Handlers list
	# 	self.swHandlersList = QListWidget()
	# 	for item in items:
	# 		self.swHandlersList.addItem(item)
	# 	self.swHandlersList.currentItemChanged.connect(lambda item: self.updatePresetTree(item.text(), item.data(Qt.ItemDataRole.UserRole)))
	# 	layout.addWidget(self.swHandlersList, 1)

	# 	# Right: Tree view
	# 	self.presetsTree = QTreeWidget()
	# 	self.presetsTree.setHeaderLabels(["Type", "Items"])
	# 	self.presetsTree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
	# 	layout.addWidget(self.presetsTree, 2)

	# 	return tab

	# def createCustomTab(self) -> QWidget:
	# 	tab = QWidget()
	# 	layout = QVBoxLayout(tab)

	# 	# Tree view for custom workspaces (you can populate this dynamically)
	# 	self.customTree = QTreeWidget()
	# 	self.customTree.setHeaderLabels(["ViewType", "View"])
	# 	self.customTree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
	# 	layout.addWidget(self.customTree)

	# 	swHandlers: list[tuple[str, str, SoftwareHandler]] = self.pluginManager.GetSoftwareHandlers()
	# 	treeData: dict = dict()  # 
	# 	for pluginID, softwareID, swHandler in swHandlers:
	# 		pluginSoftwareID: str = f'{pluginID}#{softwareID}'  # TODO: make it a function of UID class

	# 		swViewsData: dict = dict()
	# 		swViewsData['tiles'] = [UID.DataPathGetLastPart(viewID) for viewID in swHandler.GetTileBuilderClasses().keys() if viewID]
	# 		swViewsData['table'] = [UID.DataPathGetLastPart(viewID) for viewID in swHandler.GetTableBuilderClasses().keys() if viewID]
	# 		swViewsData['custom'] = [UID.DataPathGetLastPart(viewID) for viewID in swHandler.GetCustomViewClasses().keys() if viewID]
	# 		swViewsData['menuitems'] = [UID.DataPathGetLastPart(viewID) for viewID in swHandler.GetMenuItems().keys() if viewID]

	# 		treeData[swHandler.GetName()] = swViewsData
		
	# 	for swHandlerName, viewsData in treeData.items():
	# 		swHandlerItem = QTreeWidgetItem([swHandlerName, ''])
	# 		self.customTree.addTopLevelItem(swHandlerItem)
	# 		for viewType, views in viewsData.items():
	# 			viewTypeItem = QTreeWidgetItem([viewType, ''])
	# 			for view in views:
	# 				child = QTreeWidgetItem(['', view])
	# 				child.setCheckState(0, Qt.CheckState.Unchecked)
	# 				viewTypeItem.addChild(child)
	# 			swHandlerItem.addChild(viewTypeItem)
	# 			viewTypeItem.setExpanded(True)
	# 		swHandlerItem.setExpanded(True)


	# 	return tab

	# def updatePresetTree(self, presetName: str, swHandler: SoftwareHandler):
	# 	self.presetsTree.clear()
		
	# 	viewsData: dict = {
	# 		'tiles': list(swHandler.GetTileBuilderClasses().keys()),
	# 		'table': list(swHandler.GetTableBuilderClasses().keys()),
	# 		'custom': list(swHandler.GetCustomViewClasses().keys()),
	# 		'menuitems': list(swHandler.GetMenuItems().keys())
	# 	}
	# 	for key, items in viewsData.items():
	# 		parent = QTreeWidgetItem([key, ''])
	# 		for item in items:
	# 			child = QTreeWidgetItem(['', item])
	# 			child.setCheckState(0, Qt.CheckState.Unchecked)
	# 			parent.addChild(child)
	# 		self.presetsTree.addTopLevelItem(parent)
	# 		parent.setExpanded(True)

	def selectWorkspaceButtonClicked(self, workspace: Workspace):
		self.qavmSettings.SetWorkspaceLastUID(workspace.GetUID())
		self.qavmSettings.Save()  # TODO: should we save it here?

		self.dialogsManager.ShowWorkspace(workspace)
		self.close()