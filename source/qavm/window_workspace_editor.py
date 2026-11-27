"""
Workspace editor: composes a workspace from the views all plugins provide.

Left: the available views (plugin > software > view). Right: the pages (main window tabs) of the workspace, in order,
and the properties of the selected page (title, color, content). The dialog edits a working copy, see
WorkspaceManager.CreateEditableCopy/CommitEdited: editing a template stores a new user workspace.
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QColor, QIcon, QPixmap, QPainter
from PyQt6.QtWidgets import (
	QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem,
	QListWidget, QListWidgetItem, QAbstractItemView, QDialogButtonBox, QCheckBox, QGroupBox, QFormLayout,
	QColorDialog, QMessageBox, QSplitter, QGridLayout,
)

from qavm.manager_plugin import PluginManager, SoftwareHandler
from qavm.manager_workspaces import (
	Workspace, Page, PanelNode, SplitNode, LayoutNode, IterPanels, IterNodes, MakeNodeID, PanelKindOfViewUID,
	GetViewDisplayName, GetAvailableViewUIDs, GetAvailableMenuItemUIDs, ResolveSoftwareHandlersOfUIDs,
	FindParent, InsertNextTo, RemoveNode, MoveNode, FlipSplit,
)

import qavm.logs as logs
logger = logs.logger

ROLE_UID = Qt.ItemDataRole.UserRole

def MakeColorIcon(color: str, size: int = 10) -> QIcon:
	qcolor = QColor(color) if color else QColor()
	if not qcolor.isValid():
		return QIcon()
	pixmap = QPixmap(size, size)
	pixmap.fill(Qt.GlobalColor.transparent)
	painter = QPainter(pixmap)
	painter.setRenderHint(QPainter.RenderHint.Antialiasing)
	painter.setPen(Qt.PenStyle.NoPen)
	painter.setBrush(qcolor)
	painter.drawEllipse(0, 0, size, size)
	painter.end()
	return QIcon(pixmap)


class WorkspaceEditorDialog(QDialog):
	MENU_ITEMS_COLUMNS: int = 4

	def __init__(self, workspace: Workspace, pluginManager: PluginManager, parent: QWidget | None = None, title: str = 'Edit Workspace'):
		""" Edits `workspace` in place (pass a working copy, see WorkspaceManager.CreateEditableCopy). """
		super().__init__(parent)
		self.setWindowTitle(title)
		self.resize(980, 780)

		self.workspace: Workspace = workspace
		self.pluginManager: PluginManager = pluginManager
		self._updatingPageForm: bool = False

		mainLayout = QVBoxLayout(self)

		# Name
		nameLayout = QHBoxLayout()
		nameLayout.addWidget(QLabel('Name:'))
		self.nameEdit = QLineEdit(workspace.GetName())
		nameLayout.addWidget(self.nameEdit, 1)
		mainLayout.addLayout(nameLayout)

		splitter = QSplitter(Qt.Orientation.Horizontal)
		splitter.addWidget(self._createAvailableViewsPanel())
		splitter.addWidget(self._createPagesPanel())
		splitter.setStretchFactor(0, 2)
		splitter.setStretchFactor(1, 3)
		mainLayout.addWidget(splitter, 1)

		mainLayout.addWidget(self._createMenusPanel(), 0)

		buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
		buttons.accepted.connect(self._onAccept)
		buttons.rejected.connect(self.reject)
		mainLayout.addWidget(buttons)

		self._populateAvailableViews()
		self._populatePages()
		self._populateMenuItems()

	# ######################################################################
	# ########################### Available views ##########################
	# ######################################################################
	def _createAvailableViewsPanel(self) -> QWidget:
		panel = QWidget()
		layout = QVBoxLayout(panel)
		layout.setContentsMargins(0, 0, 0, 0)
		layout.addWidget(QLabel('Available views:'))

		self.viewsTree = QTreeWidget()
		self.viewsTree.setHeaderHidden(True)
		self.viewsTree.itemDoubleClicked.connect(lambda item, _col: self._addPageFromView(item))
		self.viewsTree.currentItemChanged.connect(lambda *_: self._updateButtons())
		layout.addWidget(self.viewsTree, 1)

		buttonsLayout = QHBoxLayout()
		self.addPageButton = QPushButton('Add as new page')
		self.addPageButton.setToolTip('Adds the selected view as a new page (tab); double-click does the same')
		self.addPageButton.clicked.connect(lambda: self._addPageFromView(self.viewsTree.currentItem()))
		buttonsLayout.addWidget(self.addPageButton)
		buttonsLayout.addStretch()
		layout.addLayout(buttonsLayout)
		return panel

	def _populateAvailableViews(self) -> None:
		self.viewsTree.clear()
		for plugin in self.pluginManager.GetPlugins():
			pluginItem = QTreeWidgetItem([plugin.GetName()])
			pluginItem.setFlags(Qt.ItemFlag.ItemIsEnabled)
			for swHandler in plugin.GetSoftwareHandlers().values():
				viewUIDs: list[str] = GetAvailableViewUIDs(swHandler)
				if not viewUIDs:
					continue
				swItem = QTreeWidgetItem([swHandler.GetName()])
				swItem.setFlags(Qt.ItemFlag.ItemIsEnabled)
				for viewUID in viewUIDs:
					viewItem = QTreeWidgetItem([f'{PanelKindOfViewUID(viewUID).capitalize()}: {GetViewDisplayName(viewUID, self.pluginManager)}'])
					viewItem.setData(0, ROLE_UID, viewUID)
					viewItem.setToolTip(0, viewUID)
					swItem.addChild(viewItem)
				pluginItem.addChild(swItem)
			if pluginItem.childCount():
				self.viewsTree.addTopLevelItem(pluginItem)
		self.viewsTree.expandAll()

	def _selectedViewUID(self) -> str:
		item: QTreeWidgetItem | None = self.viewsTree.currentItem()
		return (item.data(0, ROLE_UID) or '') if item is not None else ''

	def _addPageFromView(self, item: QTreeWidgetItem | None) -> None:
		viewUID: str = (item.data(0, ROLE_UID) or '') if item is not None else ''
		kind: Optional[str] = PanelKindOfViewUID(viewUID)
		if not kind:
			return
		page = Page(MakeNodeID(), PanelNode(MakeNodeID(), kind, [viewUID]))
		self.workspace.pages.append(page)
		self._populatePages(selectPageID=page.id)
		self._refreshAutomaticMenuItems()


	# ######################################################################
	# ################################ Pages ###############################
	# ######################################################################
	def _createPagesPanel(self) -> QWidget:
		panel = QWidget()
		layout = QVBoxLayout(panel)
		layout.setContentsMargins(0, 0, 0, 0)
		layout.addWidget(QLabel('Pages (main window tabs, drag to reorder):'))

		self.pagesList = QListWidget()
		self.pagesList.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
		self.pagesList.setDefaultDropAction(Qt.DropAction.MoveAction)
		self.pagesList.currentRowChanged.connect(lambda _row: self._updatePageForm())
		self.pagesList.model().rowsMoved.connect(lambda *_: self._syncPagesOrderFromList())
		layout.addWidget(self.pagesList, 1)

		buttonsLayout = QHBoxLayout()
		self.upButton = QPushButton('Up')
		self.upButton.clicked.connect(lambda: self._moveSelectedPage(-1))
		self.downButton = QPushButton('Down')
		self.downButton.clicked.connect(lambda: self._moveSelectedPage(+1))
		self.removeButton = QPushButton('Remove')
		self.removeButton.clicked.connect(self._removeSelectedPage)
		for button in (self.upButton, self.downButton, self.removeButton):
			buttonsLayout.addWidget(button)
		buttonsLayout.addStretch()
		layout.addLayout(buttonsLayout)

		self.pageGroup = QGroupBox('Selected page')
		form = QFormLayout(self.pageGroup)
		self.titleEdit = QLineEdit()
		self.titleEdit.textEdited.connect(self._onTitleEdited)
		form.addRow('Title:', self.titleEdit)

		colorRow = QWidget()
		colorLayout = QHBoxLayout(colorRow)
		colorLayout.setContentsMargins(0, 0, 0, 0)
		self.colorButton = QPushButton('Choose...')
		self.colorButton.clicked.connect(self._chooseColor)
		self.clearColorButton = QPushButton('Default')
		self.clearColorButton.clicked.connect(lambda: self._setSelectedPageColor(''))
		colorLayout.addWidget(self.colorButton)
		colorLayout.addWidget(self.clearColorButton)
		colorLayout.addStretch()
		form.addRow('Color:', colorRow)

		self.layoutTree = QTreeWidget()
		self.layoutTree.setHeaderHidden(True)
		self.layoutTree.setMinimumHeight(110)
		self.layoutTree.setToolTip('The views of the page. Split a page by adding a view right of or below the selected one.')
		self.layoutTree.currentItemChanged.connect(lambda *_: self._onLayoutSelectionChanged())
		form.addRow('Layout:', self.layoutTree)

		def buttonsRow(*buttons: QPushButton) -> QWidget:
			row = QWidget()
			rowLayout = QHBoxLayout(row)
			rowLayout.setContentsMargins(0, 0, 0, 0)
			for button in buttons:
				rowLayout.addWidget(button)
			rowLayout.addStretch()
			return row

		self.addRightButton = QPushButton('Add right')
		self.addRightButton.setToolTip('Shows the view selected on the left next to (right of) the selected view')
		self.addRightButton.clicked.connect(lambda: self._addViewNextToSelected('h'))
		self.addBelowButton = QPushButton('Add below')
		self.addBelowButton.setToolTip('Shows the view selected on the left below the selected view')
		self.addBelowButton.clicked.connect(lambda: self._addViewNextToSelected('v'))
		self.replaceViewButton = QPushButton('Replace')
		self.replaceViewButton.setToolTip('Replaces the selected view with the view selected on the left')
		self.replaceViewButton.clicked.connect(self._replaceSelectedView)
		form.addRow('', buttonsRow(self.addRightButton, self.addBelowButton, self.replaceViewButton))

		self.earlierButton = QPushButton('Earlier')
		self.earlierButton.setToolTip('Moves the selected view left / up within its split')
		self.earlierButton.clicked.connect(lambda: self._moveSelectedNode(-1))
		self.laterButton = QPushButton('Later')
		self.laterButton.setToolTip('Moves the selected view right / down within its split')
		self.laterButton.clicked.connect(lambda: self._moveSelectedNode(+1))
		self.flipButton = QPushButton('Flip')
		self.flipButton.setToolTip('Switches the split between side by side and stacked')
		self.flipButton.clicked.connect(self._flipSelectedSplit)
		self.removeViewButton = QPushButton('Remove view')
		self.removeViewButton.clicked.connect(self._removeSelectedNode)
		form.addRow('', buttonsRow(self.earlierButton, self.laterButton, self.flipButton, self.removeViewButton))

		self.captionEdit = QLineEdit()
		self.captionEdit.setToolTip('Shown above the view when the page is split')
		self.captionEdit.textEdited.connect(self._onCaptionEdited)
		form.addRow('View caption:', self.captionEdit)
		layout.addWidget(self.pageGroup)
		return panel

	# ----------------------------- Page layout -----------------------------
	def _describeLayoutNode(self, node: LayoutNode) -> str:
		if isinstance(node, PanelNode):
			return self._describeNode(node)
		return 'Side by side' if node.orientation == 'h' else 'Stacked'

	def _populateLayoutTree(self, selectNodeID: str = '') -> None:
		page: Optional[Page] = self._selectedPage()
		self.layoutTree.blockSignals(True)
		self.layoutTree.clear()
		found: list[QTreeWidgetItem] = []
		if page is not None:
			def addNode(node: LayoutNode, parentItem: QTreeWidgetItem | None) -> QTreeWidgetItem:
				item = QTreeWidgetItem([self._describeLayoutNode(node)])
				item.setData(0, ROLE_UID, node.id)
				if parentItem is None:
					self.layoutTree.addTopLevelItem(item)
				else:
					parentItem.addChild(item)
				if node.id == selectNodeID:
					found.append(item)
				if isinstance(node, SplitNode):
					for child in node.children:
						addNode(child, item)
				return item
			rootItem: QTreeWidgetItem = addNode(page.root, None)
			self.layoutTree.expandAll()
			self.layoutTree.setCurrentItem(found[0] if found else rootItem)
		self.layoutTree.blockSignals(False)
		self._onLayoutSelectionChanged()

	def _selectedNode(self) -> Optional[LayoutNode]:
		page: Optional[Page] = self._selectedPage()
		if page is None:
			return None
		item: QTreeWidgetItem | None = self.layoutTree.currentItem()
		nodeID: str = (item.data(0, ROLE_UID) or '') if item is not None else ''
		return next((node for node in IterNodes(page.root) if node.id == nodeID), page.root)

	def _onLayoutSelectionChanged(self) -> None:
		node: Optional[LayoutNode] = self._selectedNode()
		isPanel: bool = isinstance(node, PanelNode)
		self._updatingPageForm = True
		self.captionEdit.setEnabled(isPanel)
		self.captionEdit.setText(node.title if isPanel else '')
		self.captionEdit.setPlaceholderText(GetViewDisplayName(node.sources[0], self.pluginManager) if isPanel and node.sources else '')
		self._updatingPageForm = False
		self._updateButtons()

	def _afterLayoutEdit(self, page: Page, selectNodeID: str) -> None:
		self._populatePages(selectPageID=page.id, selectNodeID=selectNodeID)
		self._refreshAutomaticMenuItems()

	def _addViewNextToSelected(self, orientation: str) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		viewUID: str = self._selectedViewUID()
		kind: Optional[str] = PanelKindOfViewUID(viewUID)
		if page is None or node is None or not kind:
			return
		newPanel = PanelNode(MakeNodeID(), kind, [viewUID])
		InsertNextTo(page, node, newPanel, orientation)
		self._afterLayoutEdit(page, newPanel.id)

	def _replaceSelectedView(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		viewUID: str = self._selectedViewUID()
		kind: Optional[str] = PanelKindOfViewUID(viewUID)
		if page is None or not isinstance(node, PanelNode) or not kind:
			return
		node.kind, node.sources = kind, [viewUID]
		self._afterLayoutEdit(page, node.id)

	def _moveSelectedNode(self, delta: int) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		if page is not None and node is not None and MoveNode(page, node, delta):
			self._afterLayoutEdit(page, node.id)

	def _flipSelectedSplit(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		if page is None or node is None:
			return
		split: Optional[SplitNode] = node if isinstance(node, SplitNode) else FindParent(page.root, node)[0]
		if split is not None:
			FlipSplit(page, split)
			self._afterLayoutEdit(page, node.id)

	def _removeSelectedNode(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		if page is None or node is None:
			return
		parent, _ = FindParent(page.root, node)
		if RemoveNode(page, node):
			self._afterLayoutEdit(page, parent.id if parent is not None else '')

	def _onCaptionEdited(self, text: str) -> None:
		node: Optional[LayoutNode] = self._selectedNode()
		page: Optional[Page] = self._selectedPage()
		if self._updatingPageForm or not isinstance(node, PanelNode) or page is None:
			return
		node.title = text.strip()
		if (item := self.layoutTree.currentItem()) is not None:
			item.setText(0, self._describeLayoutNode(node))
		pageItem: QListWidgetItem | None = self.pagesList.currentItem()
		if pageItem is not None and not page.title:
			pageItem.setText(self._defaultPageTitle(page))
		self.titleEdit.setPlaceholderText(self._defaultPageTitle(page))

	def _describeNode(self, node: LayoutNode) -> str:
		if isinstance(node, PanelNode):
			text: str = ' + '.join(GetViewDisplayName(source, self.pluginManager) for source in node.sources)
			return f'{node.title} [{text}]' if node.title else text
		orientation: str = 'side by side' if node.orientation == 'h' else 'stacked'
		return f'{len(node.children)} views {orientation}: ' + ' | '.join(self._describeNode(child) for child in node.children)

	def _defaultPageTitle(self, page: Page) -> str:
		titles: list[str] = [panel.title or (GetViewDisplayName(panel.sources[0], self.pluginManager) if panel.sources else '') for panel in IterPanels(page.root)]
		return ' | '.join(t for t in titles if t)

	def _populatePages(self, selectPageID: str = '', selectNodeID: str = '') -> None:
		currentID: str = selectPageID or (page.id if (page := self._selectedPage()) else '')
		self.pagesList.blockSignals(True)
		self.pagesList.clear()
		for page in self.workspace.pages:
			item = QListWidgetItem(page.title or self._defaultPageTitle(page))
			item.setData(ROLE_UID, page.id)
			item.setIcon(MakeColorIcon(page.color))
			item.setToolTip(self._describeNode(page.root))
			if not page.title:
				font = item.font()
				font.setItalic(True)  # default title
				item.setFont(font)
			self.pagesList.addItem(item)
		self.pagesList.blockSignals(False)
		rows: list[int] = [i for i, page in enumerate(self.workspace.pages) if page.id == currentID]
		self.pagesList.setCurrentRow(rows[0] if rows else (0 if self.workspace.pages else -1))
		self._updatePageForm(selectNodeID)

	def _selectedPage(self) -> Optional[Page]:
		item: QListWidgetItem | None = self.pagesList.currentItem() if hasattr(self, 'pagesList') else None
		return self.workspace.GetPage(item.data(ROLE_UID)) if item is not None else None

	def _syncPagesOrderFromList(self) -> None:
		order: list[str] = [self.pagesList.item(i).data(ROLE_UID) for i in range(self.pagesList.count())]
		self.workspace.pages.sort(key=lambda page: order.index(page.id) if page.id in order else len(order))

	def _moveSelectedPage(self, delta: int) -> None:
		self._syncPagesOrderFromList()
		page: Optional[Page] = self._selectedPage()
		if page is None:
			return
		idx: int = self.workspace.pages.index(page)
		newIdx: int = idx + delta
		if 0 <= newIdx < len(self.workspace.pages):
			self.workspace.pages.insert(newIdx, self.workspace.pages.pop(idx))
			self._populatePages(selectPageID=page.id)

	def _removeSelectedPage(self) -> None:
		self._syncPagesOrderFromList()
		page: Optional[Page] = self._selectedPage()
		if page is None:
			return
		row: int = self.workspace.pages.index(page)
		self.workspace.pages.remove(page)
		nextID: str = self.workspace.pages[min(row, len(self.workspace.pages) - 1)].id if self.workspace.pages else ''
		self._populatePages(selectPageID=nextID)
		self._refreshAutomaticMenuItems()

	def _updatePageForm(self, selectNodeID: str = '') -> None:
		page: Optional[Page] = self._selectedPage()
		self._updatingPageForm = True
		self.pageGroup.setEnabled(page is not None)
		self.titleEdit.setText(page.title if page else '')
		self.titleEdit.setPlaceholderText(self._defaultPageTitle(page) if page else '')
		self.colorButton.setIcon(MakeColorIcon(page.color, 12) if page else QIcon())
		self.clearColorButton.setEnabled(bool(page and page.color))
		self._updatingPageForm = False
		self._populateLayoutTree(selectNodeID)

	def _updateButtons(self) -> None:
		page: Optional[Page] = self._selectedPage()
		row: int = self.workspace.pages.index(page) if page else -1
		self.upButton.setEnabled(row > 0)
		self.downButton.setEnabled(0 <= row < len(self.workspace.pages) - 1)
		self.removeButton.setEnabled(page is not None)
		hasView: bool = bool(self._selectedViewUID())
		self.addPageButton.setEnabled(hasView)

		node: Optional[LayoutNode] = self._selectedNode() if page is not None else None
		parent, idx = FindParent(page.root, node) if page is not None and node is not None else (None, -1)
		self.addRightButton.setEnabled(hasView and node is not None)
		self.addBelowButton.setEnabled(hasView and node is not None)
		self.replaceViewButton.setEnabled(hasView and isinstance(node, PanelNode))
		self.earlierButton.setEnabled(parent is not None and idx > 0)
		self.laterButton.setEnabled(parent is not None and idx < len(parent.children) - 1)
		self.flipButton.setEnabled(isinstance(node, SplitNode) or parent is not None)
		self.removeViewButton.setEnabled(parent is not None)

	def _onTitleEdited(self, text: str) -> None:
		if self._updatingPageForm or (page := self._selectedPage()) is None:
			return
		page.title = text.strip()
		item: QListWidgetItem = self.pagesList.currentItem()
		item.setText(page.title or self._defaultPageTitle(page))
		font = item.font()
		font.setItalic(not page.title)
		item.setFont(font)

	def _chooseColor(self) -> None:
		page: Optional[Page] = self._selectedPage()
		if page is None:
			return
		color: QColor = QColorDialog.getColor(QColor(page.color) if page.color else QColor('#4fc3f7'), self, 'Tab color')
		if color.isValid():
			self._setSelectedPageColor(color.name())

	def _setSelectedPageColor(self, color: str) -> None:
		if (page := self._selectedPage()) is None:
			return
		page.color = color
		self.pagesList.currentItem().setIcon(MakeColorIcon(color))
		self._updatePageForm()

	# ######################################################################
	# ################################ Menus ###############################
	# ######################################################################
	def _createMenusPanel(self) -> QWidget:
		group = QGroupBox('Menus')
		layout = QVBoxLayout(group)
		self.autoMenusCheckBox = QCheckBox('Automatic: the menus of all software shown in the workspace')
		self.autoMenusCheckBox.toggled.connect(self._onAutoMenusToggled)
		layout.addWidget(self.autoMenusCheckBox)
		self.menuItemsWidget = QWidget()
		self.menuItemsLayout = QGridLayout(self.menuItemsWidget)
		self.menuItemsLayout.setContentsMargins(0, 0, 0, 0)
		self.menuItemsLayout.setHorizontalSpacing(16)
		self.menuItemCheckBoxes: dict[str, QCheckBox] = {}  # menu item UID -> check box
		layout.addWidget(self.menuItemsWidget)
		return group

	def _populateMenuItems(self) -> None:
		for _, _, swHandler in self.pluginManager.GetSoftwareHandlers():
			for menuItemUID in GetAvailableMenuItemUIDs(swHandler):
				checkBox = QCheckBox(f'{swHandler.GetName()} ({menuItemUID.rsplit("/", 1)[-1]})')
				checkBox.setToolTip(menuItemUID)
				count: int = len(self.menuItemCheckBoxes)
				self.menuItemsLayout.addWidget(checkBox, count // self.MENU_ITEMS_COLUMNS, count % self.MENU_ITEMS_COLUMNS)
				self.menuItemCheckBoxes[menuItemUID] = checkBox
		self.autoMenusCheckBox.setChecked(self.workspace.menuItems is None)
		self._onAutoMenusToggled(self.workspace.menuItems is None)

	def _onAutoMenusToggled(self, automatic: bool) -> None:
		self.menuItemsWidget.setEnabled(not automatic)
		if not automatic and self.workspace.menuItems is None:
			self.workspace.menuItems = self.workspace.GetMenuItemUIDs()  # start from what automatic would give
		checked: set[str] = set(self.workspace.GetMenuItemUIDs())
		if automatic:
			self.workspace.menuItems = None
			checked = set(self.workspace.GetMenuItemUIDs())
		for menuItemUID, checkBox in self.menuItemCheckBoxes.items():
			checkBox.setChecked(menuItemUID in checked)

	def _refreshAutomaticMenuItems(self) -> None:
		if self.autoMenusCheckBox.isChecked():
			self._onAutoMenusToggled(True)

	def _collectMenuItems(self) -> None:
		if self.autoMenusCheckBox.isChecked():
			self.workspace.menuItems = None
			return
		self.workspace.menuItems = [menuItemUID for menuItemUID, checkBox in self.menuItemCheckBoxes.items() if checkBox.isChecked()]

	# ######################################################################
	def _onAccept(self) -> None:
		name: str = self.nameEdit.text().strip()
		if not name:
			QMessageBox.warning(self, self.windowTitle(), 'Please enter a name for the workspace.')
			return
		if not self.workspace.pages:
			QMessageBox.warning(self, self.windowTitle(), 'Please add at least one page (double-click a view on the left).')
			return
		self.workspace.name = name
		self._syncPagesOrderFromList()
		self._collectMenuItems()
		self.accept()
