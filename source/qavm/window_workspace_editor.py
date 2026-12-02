"""
Workspace editor: composes a workspace from the views all plugins provide.

Three columns: the available views (plugin > software > view) | the tabs of the workspace, in order | the selected
tab: its title, color and layout (a tree of views, split side by side or stacked, or grouped as tabs; a view may join several sources,
e.g. one table of Software A + Software B). The dialog edits a working copy, see WorkspaceManager.CreateEditableCopy /
CommitEdited: editing a template stores a new user workspace.
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QPixmap, QPainter, QAction
from PyQt6.QtWidgets import (
	QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTreeWidget,
	QTreeWidgetItem, QListWidget, QListWidgetItem, QAbstractItemView, QDialogButtonBox, QCheckBox,
	QGridLayout, QColorDialog, QMessageBox, QSplitter, QMenu, QSizePolicy,
)

from qavm.manager_plugin import PluginManager
from qavm.manager_workspaces import (
	Workspace, Page, PanelNode, SplitNode, TabsNode, GroupNode, LayoutNode, IterNodes, MakeNodeID, PanelKindOfViewUID,
	GetViewDisplayName, GetPanelDisplayName, GetAvailableViewUIDs, GetAvailableMenuItemUIDs,
	FindParent, InsertNextTo, RemoveNode, MoveNode, FlipSplit, ConvertGroup, SetTabTitle, GetTabTitle,
)

import qavm.logs as logs
logger = logs.logger

ROLE_UID = Qt.ItemDataRole.UserRole
SOURCE_SEP: str = '|source|'  # layout tree items of the sources of a joint view: '<panelID>|source|<index>'
JOINABLE_KINDS: tuple[str, ...] = ('table', 'tiles')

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

def MakeToolButton(text: str, toolTip: str, handler) -> QPushButton:
	# QPushButton rather than QToolButton: the theme (qt_material) renders disabled tool buttons like enabled buttons
	button = QPushButton(text)
	button.setToolTip(toolTip)
	button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
	button.clicked.connect(handler)
	return button

def MakeColumnHeader(text: str) -> QLabel:
	label = QLabel(text)
	font = label.font()
	font.setBold(True)
	label.setFont(font)
	return label


class WorkspaceEditorDialog(QDialog):
	def __init__(self, workspace: Workspace, pluginManager: PluginManager, parent: QWidget | None = None, title: str = 'Edit Workspace'):
		""" Edits `workspace` in place (pass a working copy, see WorkspaceManager.CreateEditableCopy). """
		super().__init__(parent)
		self.setWindowTitle(title)
		self.resize(1240, 680)

		self.workspace: Workspace = workspace
		self.pluginManager: PluginManager = pluginManager
		self._updatingForm: bool = False

		mainLayout = QVBoxLayout(self)
		mainLayout.addLayout(self._createTopRow())

		splitter = QSplitter(Qt.Orientation.Horizontal)
		splitter.setChildrenCollapsible(False)
		splitter.addWidget(self._createAvailableViewsColumn())
		splitter.addWidget(self._createPagesColumn())
		splitter.addWidget(self._createPageColumn())
		splitter.setSizes([330, 300, 560])
		mainLayout.addWidget(splitter, 1)

		buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
		buttons.accepted.connect(self._onAccept)
		buttons.rejected.connect(self.reject)
		mainLayout.addWidget(buttons)

		self._populateAvailableViews()
		self._populateMenuItems()
		self._populatePages()

	# ######################################################################
	# ############################## Top row ###############################
	# ######################################################################
	def _createTopRow(self) -> QHBoxLayout:
		row = QHBoxLayout()
		row.addWidget(QLabel('Name:'))
		self.nameEdit = QLineEdit(self.workspace.GetName())
		row.addWidget(self.nameEdit, 1)
		row.addSpacing(24)

		self.autoMenusCheckBox = QCheckBox('Automatic menus')
		self.autoMenusCheckBox.setToolTip('Show the menus of all software shown in the workspace')
		self.autoMenusCheckBox.toggled.connect(self._onAutoMenusToggled)
		row.addWidget(self.autoMenusCheckBox)
		self.menusButton = QPushButton()
		self.menusMenu = QMenu(self.menusButton)
		self.menusButton.setMenu(self.menusMenu)
		row.addWidget(self.menusButton)
		return row

	# ######################################################################
	# ########################### Available views ##########################
	# ######################################################################
	def _createAvailableViewsColumn(self) -> QWidget:
		column = QWidget()
		layout = QVBoxLayout(column)
		layout.setContentsMargins(0, 0, 4, 0)
		layout.addWidget(MakeColumnHeader('Available views'))

		self.viewsTree = QTreeWidget()
		self.viewsTree.setHeaderHidden(True)
		self.viewsTree.itemDoubleClicked.connect(lambda item, _col: self._addPageFromView(item))
		self.viewsTree.currentItemChanged.connect(lambda *_: self._updateButtons())
		layout.addWidget(self.viewsTree, 1)

		hint = QLabel('Double-click a view to add it as a new tab, or place it into the selected tab with the buttons on the right.')
		hint.setWordWrap(True)
		hint.setStyleSheet('color: gray;')
		layout.addWidget(hint)
		self.addPageButton = MakeToolButton('Add as new tab', 'Adds the selected view as a new tab', lambda: self._addPageFromView(self.viewsTree.currentItem()))
		layout.addWidget(self.addPageButton, 0, Qt.AlignmentFlag.AlignLeft)
		return column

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
	# ################################ Tabs ################################
	# ######################################################################
	def _createPagesColumn(self) -> QWidget:
		column = QWidget()
		layout = QVBoxLayout(column)
		layout.setContentsMargins(4, 0, 4, 0)
		layout.addWidget(MakeColumnHeader('Tabs'))

		self.pagesList = QListWidget()
		self.pagesList.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
		self.pagesList.setDefaultDropAction(Qt.DropAction.MoveAction)
		self.pagesList.setToolTip('The tabs of the main window, in order (drag to reorder)')
		self.pagesList.currentRowChanged.connect(lambda _row: self._updatePageForm())
		self.pagesList.model().rowsMoved.connect(lambda *_: self._syncPagesOrderFromList())
		layout.addWidget(self.pagesList, 1)

		buttons = QHBoxLayout()
		self.upButton = MakeToolButton('Move up', 'Moves the selected tab to the left', lambda: self._moveSelectedPage(-1))
		self.downButton = MakeToolButton('Move down', 'Moves the selected tab to the right', lambda: self._moveSelectedPage(+1))
		self.removeButton = MakeToolButton('Remove tab', 'Removes the selected tab', self._removeSelectedPage)
		for button in (self.upButton, self.downButton, self.removeButton):
			buttons.addWidget(button)
		buttons.addStretch()
		layout.addLayout(buttons)
		return column

	def _describeNode(self, node: LayoutNode) -> str:
		if isinstance(node, PanelNode):
			text: str = GetPanelDisplayName(node, self.pluginManager)
			return f'{node.title} [{text}]' if node.title else text
		if isinstance(node, TabsNode):
			return f'{len(node.children)} tabs: ' + ' | '.join(
				f'{node.GetTitle(idx)} [{self._describeNode(child)}]' if node.GetTitle(idx) else self._describeNode(child)
				for idx, child in enumerate(node.children))
		orientation: str = 'side by side' if node.orientation == 'h' else 'stacked'
		return f'{len(node.children)} views {orientation}: ' + ' | '.join(self._describeNode(child) for child in node.children)

	def _defaultNodeTitle(self, node: LayoutNode) -> str:
		""" The title derived from the views of a node (as the main window titles a tab without an own title). """
		if isinstance(node, PanelNode):
			return (node.title or GetPanelDisplayName(node, self.pluginManager)) if node.sources else ''
		titles: list[str] = [(node.GetTitle(idx) if isinstance(node, TabsNode) else '') or self._defaultNodeTitle(child)
							 for idx, child in enumerate(node.children)]
		return ' | '.join(t for t in titles if t)

	def _defaultPageTitle(self, page: Page) -> str:
		return self._defaultNodeTitle(page.root)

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

	# ######################################################################
	# ############################ Selected tab ############################
	# ######################################################################
	def _createPageColumn(self) -> QWidget:
		self.pageGroup = QWidget()
		layout = QVBoxLayout(self.pageGroup)
		layout.setContentsMargins(4, 0, 0, 0)
		self.pageHeader = MakeColumnHeader('Selected tab')
		layout.addWidget(self.pageHeader)

		titleRow = QHBoxLayout()
		titleRow.addWidget(QLabel('Title:'))
		self.titleEdit = QLineEdit()
		self.titleEdit.textEdited.connect(self._onTitleEdited)
		titleRow.addWidget(self.titleEdit, 1)
		titleRow.addSpacing(12)
		titleRow.addWidget(QLabel('Color:'))
		self.colorButton = MakeToolButton('Choose...', 'The color of the tab', self._chooseColor)
		self.clearColorButton = MakeToolButton('Default', 'Default tab color', lambda: self._setSelectedPageColor(''))
		titleRow.addWidget(self.colorButton)
		titleRow.addWidget(self.clearColorButton)
		layout.addLayout(titleRow)

		layout.addWidget(QLabel('Layout:'))
		self.layoutTree = QTreeWidget()
		self.layoutTree.setHeaderHidden(True)
		self.layoutTree.setToolTip('The views of the tab: split side by side / stacked, grouped as tabs, and joint views (one table of several softwares)')
		self.layoutTree.currentItemChanged.connect(lambda *_: self._onLayoutSelectionChanged())
		layout.addWidget(self.layoutTree, 1)

		captionRow = QHBoxLayout()
		self.captionLabel = QLabel('View caption:')
		captionRow.addWidget(self.captionLabel)
		self.captionEdit = QLineEdit()
		self.captionEdit.textEdited.connect(self._onCaptionEdited)
		captionRow.addWidget(self.captionEdit, 1)
		layout.addLayout(captionRow)

		actions = QGridLayout()
		actions.setHorizontalSpacing(6)
		actions.setVerticalSpacing(4)
		self.addRightButton = MakeToolButton('Add right', 'Shows the view chosen on the left right of the selected view', lambda: self._addViewNextToSelected('h'))
		self.addBelowButton = MakeToolButton('Add below', 'Shows the view chosen on the left below the selected view', lambda: self._addViewNextToSelected('v'))
		self.addTabButton = MakeToolButton('Add as tab', 'Shows the view chosen on the left as a tab next to the selected view (in its place, the views are switched by tabs)', lambda: self._addViewNextToSelected(TabsNode.TYPE))
		self.joinButton = MakeToolButton('Join', 'Adds the view chosen on the left to the selected table / tiles view: one view showing several softwares', self._joinIntoSelected)
		self.replaceViewButton = MakeToolButton('Replace', 'Replaces the selected view with the view chosen on the left', self._replaceSelectedView)
		self.earlierButton = MakeToolButton('Earlier', 'Moves the selected view left / up, or the selected tab earlier', lambda: self._moveSelectedNode(-1))
		self.laterButton = MakeToolButton('Later', 'Moves the selected view right / down, or the selected tab later', lambda: self._moveSelectedNode(+1))
		self.flipButton = MakeToolButton('Flip', 'Switches the split between side by side and stacked', self._flipSelectedSplit)
		self.convertButton = MakeToolButton('As tabs', 'Shows the views of the split as tabs', self._convertSelectedGroup)
		self.removeViewButton = MakeToolButton('Remove', 'Removes the selected view from the tab', self._removeSelectedNode)
		hintStyle: str = 'color: gray;'
		withChosen = QLabel('With the view chosen on the left:')
		withChosen.setStyleSheet(hintStyle)
		withSelected = QLabel('The selected view:')
		withSelected.setStyleSheet(hintStyle)
		actions.addWidget(withChosen, 0, 0, 1, 5)
		for col, button in enumerate((self.addRightButton, self.addBelowButton, self.addTabButton, self.joinButton, self.replaceViewButton)):
			actions.addWidget(button, 1, col)
		actions.addWidget(withSelected, 2, 0, 1, 5)
		for col, button in enumerate((self.earlierButton, self.laterButton, self.flipButton, self.convertButton, self.removeViewButton)):
			actions.addWidget(button, 3, col)
		actions.setColumnStretch(5, 1)
		layout.addLayout(actions)
		return self.pageGroup

	def _updatePageForm(self, selectNodeID: str = '') -> None:
		page: Optional[Page] = self._selectedPage()
		self._updatingForm = True
		self.pageGroup.setEnabled(page is not None)
		self.pageHeader.setText(f'Tab: {page.title or self._defaultPageTitle(page)}' if page else 'Selected tab')
		self.titleEdit.setText(page.title if page else '')
		self.titleEdit.setPlaceholderText(self._defaultPageTitle(page) if page else '')
		self.colorButton.setIcon(MakeColorIcon(page.color, 12) if page else QIcon())
		self.clearColorButton.setEnabled(bool(page and page.color))
		self._updatingForm = False
		self._populateLayoutTree(selectNodeID)

	def _onTitleEdited(self, text: str) -> None:
		if self._updatingForm or (page := self._selectedPage()) is None:
			return
		page.title = text.strip()
		self._refreshSelectedPageItem()

	def _refreshSelectedPageItem(self) -> None:
		page: Optional[Page] = self._selectedPage()
		item: QListWidgetItem | None = self.pagesList.currentItem()
		if page is None or item is None:
			return
		item.setText(page.title or self._defaultPageTitle(page))
		item.setToolTip(self._describeNode(page.root))
		font = item.font()
		font.setItalic(not page.title)
		item.setFont(font)
		self.pageHeader.setText(f'Tab: {page.title or self._defaultPageTitle(page)}')
		self.titleEdit.setPlaceholderText(self._defaultPageTitle(page))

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
		self.colorButton.setIcon(MakeColorIcon(color, 12))
		self.clearColorButton.setEnabled(bool(color))

	# ----------------------------- Layout tree -----------------------------
	def _describeLayoutNode(self, node: LayoutNode) -> str:
		if isinstance(node, PanelNode):
			name: str = GetPanelDisplayName(node, self.pluginManager)
			if len(node.sources) > 1:
				name = f'Joint: {name}'
			return f'"{node.title}"  {name}' if node.title else name
		if isinstance(node, TabsNode):
			return 'Tabs'
		return 'Side by side' if node.orientation == 'h' else 'Stacked'

	def _layoutItemText(self, page: Page, node: LayoutNode) -> str:
		""" The text of a layout tree item: the node, prefixed by its tab title if it is a tab with an own title. """
		text: str = self._describeLayoutNode(node)
		tabTitle: str = GetTabTitle(page, node)
		return f'[tab "{tabTitle}"]  {text}' if tabTitle else text

	def _populateLayoutTree(self, selectNodeID: str = '') -> None:
		page: Optional[Page] = self._selectedPage()
		self.layoutTree.blockSignals(True)
		self.layoutTree.clear()
		found: list[QTreeWidgetItem] = []
		if page is not None:
			def addItem(text: str, itemID: str, parentItem: QTreeWidgetItem | None) -> QTreeWidgetItem:
				item = QTreeWidgetItem([text])
				item.setData(0, ROLE_UID, itemID)
				if parentItem is None:
					self.layoutTree.addTopLevelItem(item)
				else:
					parentItem.addChild(item)
				if itemID == selectNodeID:
					found.append(item)
				return item
			def addNode(node: LayoutNode, parentItem: QTreeWidgetItem | None) -> QTreeWidgetItem:
				item = addItem(self._layoutItemText(page, node), node.id, parentItem)
				if isinstance(node, (SplitNode, TabsNode)):
					for child in node.children:
						addNode(child, item)
				elif len(node.sources) > 1:  # joint view: its sources
					for idx, source in enumerate(node.sources):
						addItem(GetViewDisplayName(source, self.pluginManager), f'{node.id}{SOURCE_SEP}{idx}', item)
				return item
			rootItem: QTreeWidgetItem = addNode(page.root, None)
			self.layoutTree.expandAll()
			self.layoutTree.setCurrentItem(found[0] if found else rootItem)
		self.layoutTree.blockSignals(False)
		self._onLayoutSelectionChanged()

	def _selectedLayoutItem(self) -> tuple[Optional[LayoutNode], int]:
		""" The selected layout node (the page root if nothing is selected), and the selected source index (-1 if the
		node itself is selected, not one of the sources of a joint view). """
		page: Optional[Page] = self._selectedPage()
		if page is None:
			return None, -1
		item: QTreeWidgetItem | None = self.layoutTree.currentItem()
		itemID: str = (item.data(0, ROLE_UID) or '') if item is not None else ''
		nodeID, _, sourceIdx = itemID.partition(SOURCE_SEP)
		node: LayoutNode = next((n for n in IterNodes(page.root) if n.id == nodeID), page.root)
		return node, int(sourceIdx) if sourceIdx else -1

	def _selectedNode(self) -> Optional[LayoutNode]:
		return self._selectedLayoutItem()[0]

	def _selectedTabOf(self) -> tuple[Optional[Page], Optional[LayoutNode], Optional[TabsNode]]:
		""" The selected page and node, and the tab group the node is a tab of (None if it isn't one, or if a source of
		a joint view is selected). """
		page: Optional[Page] = self._selectedPage()
		node, sourceIdx = self._selectedLayoutItem()
		if page is None or node is None or sourceIdx >= 0:
			return page, node, None
		parent, _ = FindParent(page.root, node)
		return page, node, parent if isinstance(parent, TabsNode) else None

	def _onLayoutSelectionChanged(self) -> None:
		page, node, tabs = self._selectedTabOf()
		self._updatingForm = True
		if tabs is not None and page is not None and node is not None:
			# A tab: its tab title (wins over the view caption, which stays the fallback)
			self.captionLabel.setText('Tab title:')
			self.captionEdit.setToolTip('The title of the selected tab ("" -> the caption / name of its views)')
			self.captionEdit.setEnabled(True)
			self.captionEdit.setText(GetTabTitle(page, node))
			self.captionEdit.setPlaceholderText(self._defaultNodeTitle(node))
		else:
			isPanel: bool = isinstance(node, PanelNode)
			self.captionLabel.setText('View caption:')
			self.captionEdit.setToolTip('The title of the selected view (shown above it when the tab is split)')
			self.captionEdit.setEnabled(isPanel)
			self.captionEdit.setText(node.title if isPanel else '')
			self.captionEdit.setPlaceholderText(GetPanelDisplayName(node, self.pluginManager) if isPanel and node.sources else '')
		self._updatingForm = False
		self._updateButtons()

	def _afterLayoutEdit(self, page: Page, selectID: str) -> None:
		self._populatePages(selectPageID=page.id, selectNodeID=selectID)
		self._refreshAutomaticMenuItems()

	def _chosenView(self) -> tuple[str, Optional[str]]:
		viewUID: str = self._selectedViewUID()
		return viewUID, PanelKindOfViewUID(viewUID)

	def _addViewNextToSelected(self, orientation: str) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		viewUID, kind = self._chosenView()
		if page is None or node is None or not kind:
			return
		newPanel = PanelNode(MakeNodeID(), kind, [viewUID])
		InsertNextTo(page, node, newPanel, orientation)
		self._afterLayoutEdit(page, newPanel.id)

	def _canJoin(self, node: Optional[LayoutNode], viewUID: str, kind: Optional[str]) -> bool:
		return isinstance(node, PanelNode) and kind == node.kind and kind in JOINABLE_KINDS and viewUID not in node.sources

	def _joinIntoSelected(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		viewUID, kind = self._chosenView()
		if page is None or not self._canJoin(node, viewUID, kind):
			return
		node.sources.append(viewUID)
		self._afterLayoutEdit(page, node.id)

	def _replaceSelectedView(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node, sourceIdx = self._selectedLayoutItem()
		viewUID, kind = self._chosenView()
		if page is None or not isinstance(node, PanelNode) or not kind:
			return
		if sourceIdx >= 0 and len(node.sources) > 1:
			if kind != node.kind or viewUID in node.sources:
				return
			node.sources[sourceIdx] = viewUID  # replace one source of a joint view
			self._afterLayoutEdit(page, f'{node.id}{SOURCE_SEP}{sourceIdx}')
			return
		node.kind, node.sources = kind, [viewUID]
		self._afterLayoutEdit(page, node.id)

	def _moveSelectedNode(self, delta: int) -> None:
		page: Optional[Page] = self._selectedPage()
		node, sourceIdx = self._selectedLayoutItem()
		if page is None or node is None:
			return
		if sourceIdx >= 0 and isinstance(node, PanelNode):
			newIdx: int = sourceIdx + delta
			if 0 <= newIdx < len(node.sources):
				node.sources.insert(newIdx, node.sources.pop(sourceIdx))
				self._afterLayoutEdit(page, f'{node.id}{SOURCE_SEP}{newIdx}')
			return
		if MoveNode(page, node, delta):
			self._afterLayoutEdit(page, node.id)

	def _flipSelectedSplit(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node: Optional[LayoutNode] = self._selectedNode()
		if page is None or node is None:
			return
		split = node if isinstance(node, SplitNode) else FindParent(page.root, node)[0]
		if isinstance(split, SplitNode):
			FlipSplit(page, split)
			self._afterLayoutEdit(page, node.id)

	def _targetGroup(self, page: Optional[Page], node: Optional[LayoutNode]) -> Optional[GroupNode]:
		""" The group (split / tab group) the group actions apply to: the selected one, else the one containing the
		selected view. """
		if page is None or node is None:
			return None
		if isinstance(node, (SplitNode, TabsNode)):
			return node
		return FindParent(page.root, node)[0]

	def _convertSelectedGroup(self) -> None:
		""" Shows the views of the split as tabs, or the tabs side by side. """
		page: Optional[Page] = self._selectedPage()
		node, sourceIdx = self._selectedLayoutItem()
		group: Optional[GroupNode] = self._targetGroup(page, node) if sourceIdx < 0 else None
		if page is None or node is None or group is None:
			return
		result: LayoutNode = ConvertGroup(page, group)
		self._afterLayoutEdit(page, result.id if node is group else node.id)

	def _removeSelectedNode(self) -> None:
		page: Optional[Page] = self._selectedPage()
		node, sourceIdx = self._selectedLayoutItem()
		if page is None or node is None:
			return
		if sourceIdx >= 0 and isinstance(node, PanelNode) and len(node.sources) > 1:
			node.sources.pop(sourceIdx)  # remove one source of a joint view
			self._afterLayoutEdit(page, node.id)
			return
		parent, _ = FindParent(page.root, node)
		if RemoveNode(page, node):
			self._afterLayoutEdit(page, parent.id if parent is not None else '')

	def _onCaptionEdited(self, text: str) -> None:
		if self._updatingForm:
			return
		page, node, tabs = self._selectedTabOf()
		if page is None or node is None:
			return
		if tabs is not None:
			SetTabTitle(page, node, text.strip())
		elif isinstance(node, PanelNode):
			node.title = text.strip()
		else:
			return
		for item in self.layoutTree.findItems('', Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive):
			if item.data(0, ROLE_UID) == node.id:
				item.setText(0, self._layoutItemText(page, node))
		self._refreshSelectedPageItem()

	def _updateButtons(self) -> None:
		page: Optional[Page] = self._selectedPage()
		row: int = self.workspace.pages.index(page) if page else -1
		self.upButton.setEnabled(row > 0)
		self.downButton.setEnabled(0 <= row < len(self.workspace.pages) - 1)
		self.removeButton.setEnabled(page is not None)
		viewUID, kind = self._chosenView()
		hasView: bool = bool(kind)
		self.addPageButton.setEnabled(hasView)

		node, sourceIdx = self._selectedLayoutItem() if page is not None else (None, -1)
		isSource: bool = sourceIdx >= 0 and isinstance(node, PanelNode)
		parent, idx = FindParent(page.root, node) if page is not None and node is not None else (None, -1)
		self.addRightButton.setEnabled(hasView and node is not None)
		self.addBelowButton.setEnabled(hasView and node is not None)
		self.addTabButton.setEnabled(hasView and node is not None)
		self.joinButton.setEnabled(self._canJoin(node, viewUID, kind))
		self.replaceViewButton.setEnabled(hasView and isinstance(node, PanelNode) and (not isSource or (kind == node.kind and viewUID not in node.sources)))
		if isSource:
			self.earlierButton.setEnabled(sourceIdx > 0)
			self.laterButton.setEnabled(sourceIdx < len(node.sources) - 1)
			self.removeViewButton.setEnabled(len(node.sources) > 1)
		else:
			self.earlierButton.setEnabled(parent is not None and idx > 0)
			self.laterButton.setEnabled(parent is not None and idx < len(parent.children) - 1)
			self.removeViewButton.setEnabled(parent is not None)
		self.flipButton.setEnabled(not isSource and (isinstance(node, SplitNode) or isinstance(parent, SplitNode)))
		group: Optional[GroupNode] = None if isSource else self._targetGroup(page, node)
		self.convertButton.setEnabled(group is not None)
		if isinstance(group, TabsNode):
			self.convertButton.setText('As split')
			self.convertButton.setToolTip('Shows the tabs side by side')
		else:
			self.convertButton.setText('As tabs')
			self.convertButton.setToolTip('Shows the views of the split as tabs')

	# ######################################################################
	# ################################ Menus ###############################
	# ######################################################################
	def _populateMenuItems(self) -> None:
		self.menuItemActions: dict[str, QAction] = {}  # menu item UID -> checkable action
		self.menusMenu.clear()
		for _, _, swHandler in self.pluginManager.GetSoftwareHandlers():
			for menuItemUID in GetAvailableMenuItemUIDs(swHandler):
				action = QAction(f'{swHandler.GetName()} ({menuItemUID.rsplit("/", 1)[-1]})', self.menusMenu)
				action.setCheckable(True)
				action.setToolTip(menuItemUID)
				action.toggled.connect(lambda _checked: self._updateMenusButtonText())
				self.menusMenu.addAction(action)
				self.menuItemActions[menuItemUID] = action
		self.autoMenusCheckBox.setChecked(self.workspace.menuItems is None)
		self._onAutoMenusToggled(self.workspace.menuItems is None)

	def _onAutoMenusToggled(self, automatic: bool) -> None:
		if not automatic and self.workspace.menuItems is None:
			self.workspace.menuItems = self.workspace.GetMenuItemUIDs()  # start from what automatic would give
		if automatic:
			self.workspace.menuItems = None
		checked: set[str] = set(self.workspace.GetMenuItemUIDs())
		for menuItemUID, action in self.menuItemActions.items():
			action.blockSignals(True)
			action.setChecked(menuItemUID in checked)
			action.setEnabled(not automatic)
			action.blockSignals(False)
		self._updateMenusButtonText()

	def _updateMenusButtonText(self) -> None:
		names: list[str] = [action.text() for action in self.menuItemActions.values() if action.isChecked()]
		self.menusButton.setText(f'Menus: {len(names)}' if names else 'Menus: none')
		self.menusButton.setToolTip('The plugin menus shown in the menu bar:\n' + ('\n'.join(names) or 'none'))

	def _refreshAutomaticMenuItems(self) -> None:
		if self.autoMenusCheckBox.isChecked():
			self._onAutoMenusToggled(True)

	def _collectMenuItems(self) -> None:
		if self.autoMenusCheckBox.isChecked():
			self.workspace.menuItems = None
			return
		self.workspace.menuItems = [menuItemUID for menuItemUID, action in self.menuItemActions.items() if action.isChecked()]

	# ######################################################################
	def _onAccept(self) -> None:
		name: str = self.nameEdit.text().strip()
		if not name:
			QMessageBox.warning(self, self.windowTitle(), 'Please enter a name for the workspace.')
			return
		if not self.workspace.pages:
			QMessageBox.warning(self, self.windowTitle(), 'Please add at least one tab (double-click a view on the left).')
			return
		self.workspace.name = name
		self._syncPagesOrderFromList()
		self._collectMenuItems()
		self.accept()
