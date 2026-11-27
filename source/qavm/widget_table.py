from functools import partial
from typing import Optional

from PyQt6.QtCore import Qt, QMargins, QPoint, QRect, pyqtSignal, QTimer
from PyQt6.QtGui import QAction, QIcon, QKeySequence, QCursor, QColor, QBrush, QPainter, QPen, QPolygon, QMouseEvent, QPaintEvent
from PyQt6.QtWidgets import (
	QMainWindow, QWidget, QLabel, QTabWidget, QScrollArea, QStatusBar, QTableWidgetItem, QTableWidget,
	QHeaderView, QMenu, QMenuBar, QStyledItemDelegate, QApplication, QAbstractItemView, QMessageBox,
	QDialog, QVBoxLayout, QTextBrowser, QDialogButtonBox, QLineEdit, QHBoxLayout,
	QSizePolicy, QTableView, QTableWidgetSelectionRange, QStyle, QStyleOptionViewItem,
	QCheckBox, QPushButton, QFrame,
)

from qavm.manager_plugin import PluginManager, SoftwareHandler, UID, QAVMWorkspace
from qavm.manager_settings import SettingsManager, QAVMGlobalSettings
from qavm.manager_descriptor_data import DescriptorDataManager, DescriptorDataImpl
from qavm.manager_tags import TagsManager, BaseTagImpl

from qavm.window_note_editor import NoteEditorDialog
from qavm.window_about import AboutDialog

from qavm.qavmapi import (
	BaseDescriptor, BaseSettings, BaseTileBuilder, BaseTableBuilder,
	BaseCustomView, SoftwareBaseSettings, BaseMenuItem, BaseBuilder, TableColumnInfo, GetTableColumnKey
)
from qavm.qavmapi.utils import PlatformMacOS, PlatformWindows, PlatformLinux
from qavm.qavmapi.gui import TagBubblesFlowWidget, GetThemeData, IsThemeDark
from qavm.utils_gui import FlowLayout
from qavm.utils_widgets import PopulateContextMenuTagsAndNotes, AssignTagUIDToDescriptorWithScopeCheck, TAG_MIME_TYPE, ShowDynamicContextMenu, CallBuilderGetContextMenu
from qavm.joint_views import JointTableBuilder
from qavm.qavm_version import GetBuildVersion, GetPackageVersion, GetQAVMVersion, GetQAVMVersionVariant

import qavm.logs as logs
logger = logs.logger

# TODO: wtf, rename it please!
class MyTableViewHeader(QHeaderView):
	def __init__(self, orientation, parent=None):
		super().__init__(orientation, parent)
		self.setSortIndicatorShown(False)  # We paint the indicator manually
		self.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
		self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
		self.customContextMenuRequested.connect(self._showContextMenu)
		self.setSectionsMovable(True)

		self._mousePressedPos = None
		self._mousePressedSection = -1
		self._sectionMinimumWidths: list[int] = []

		self.sectionResized.connect(self._enforceMinWidth)

	def SetSectionMinimumWidths(self, minWidths: list[int]):
		self._sectionMinimumWidths = minWidths
		
	def _enforceMinWidth(self, logicalIndex, oldSize, newSize):
		min_width = self._sectionMinimumWidths[logicalIndex] if logicalIndex < len(self._sectionMinimumWidths) else None
		if min_width is not None and newSize < min_width:
			self.resizeSection(logicalIndex, min_width)

	def paintSection(self, painter: QPainter, rect: QRect, logicalIndex: int):
		super().paintSection(painter, rect, logicalIndex)

	def paintEvent(self, event: QPaintEvent):
		super().paintEvent(event)

		# Draw overlays using the theme's primary color
		from qavm.qavmapi.gui import GetThemeData
		themeData = GetThemeData()
		color = QColor(themeData.get('primaryColor', '#ffffff')) if themeData else QColor('#ffffff')
		headerHeight = self.height()
		centerY = headerHeight // 2

		# Funnel indicator on the LEFT of every filtered column (mirrors the sort arrow on the right).
		tableWidget = self.parent()
		if hasattr(tableWidget, 'IsColumnFiltered'):
			fPainter = QPainter(self.viewport())
			fPainter.setRenderHint(QPainter.RenderHint.Antialiasing)
			fPainter.setPen(Qt.PenStyle.NoPen)
			fPainter.setBrush(QBrush(color))
			fMargin, fw, fh, stemHalf, bowlH = 4, 9, 9, 1, 4
			for col in range(self.count()):
				if self.isSectionHidden(col) or not tableWidget.IsColumnFiltered(col):
					continue
				xL = self.sectionViewportPosition(col) + fMargin
				yTop = centerY - fh // 2
				cx = xL + fw // 2
				funnelPoints = [
					QPoint(xL, yTop),
					QPoint(xL + fw, yTop),
					QPoint(cx + stemHalf, yTop + bowlH),
					QPoint(cx + stemHalf, yTop + fh),
					QPoint(cx - stemHalf, yTop + fh),
					QPoint(cx - stemHalf, yTop + bowlH),
				]
				fPainter.drawPolygon(QPolygon(funnelPoints))
			fPainter.end()

		section = self.sortIndicatorSection()
		if section < 0 or self.isSectionHidden(section):
			return

		sectionPos = self.sectionViewportPosition(section)
		sectionSize = self.sectionSize(section)
		headerHeight = self.height()

		arrowSize = 8
		margin = 6
		centerY = headerHeight // 2
		xPos = sectionPos + sectionSize - arrowSize - margin

		painter = QPainter(self.viewport())
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		painter.setPen(Qt.PenStyle.NoPen)
		painter.setBrush(QBrush(color))

		if self.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder:
			points = [
				QPoint(xPos + arrowSize // 2, centerY - arrowSize // 2),
				QPoint(xPos, centerY + arrowSize // 2),
				QPoint(xPos + arrowSize, centerY + arrowSize // 2),
			]
		else:
			points = [
				QPoint(xPos, centerY - arrowSize // 2),
				QPoint(xPos + arrowSize, centerY - arrowSize // 2),
				QPoint(xPos + arrowSize // 2, centerY + arrowSize // 2),
			]

		painter.drawPolygon(QPolygon(points))
		painter.end()

	def _showContextMenu(self, pos: QPoint):
		menu = QMenu(self)

		tableWidget = self.parent()
		if not isinstance(tableWidget, QTableWidget):
			return

		columnCount = tableWidget.columnCount() - 1  # Exclude the last column (descIdx)
		for col in range(columnCount):
			header_label = tableWidget.horizontalHeaderItem(col).text()
			action = QAction(header_label, menu)
			action.setCheckable(True)
			action.setChecked(not tableWidget.isColumnHidden(col))
			action.toggled.connect(lambda checked, col=col: tableWidget.SetColumnHidden(col, not checked))
			menu.addAction(action)
   
		menu.exec(self.mapToGlobal(pos))
  
	def mousePressEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton:
			self._mousePressedPos = event.pos()
			self._mousePressedSection = self.logicalIndexAt(self._mousePressedPos)
		# Middle-click on a header opens the column filter popup when the experimental
		# tableview filtering feature is enabled in QAVM settings.
		elif event.button() == Qt.MouseButton.MiddleButton:
			app = QApplication.instance()
			if app is not None and hasattr(app, 'GetSettingsManager'):
				try:
					qavmSettings = app.GetSettingsManager().GetQAVMSettings()
					if qavmSettings.GetExperimentalTableViewFiltering():
						section = self.logicalIndexAt(event.pos())
						tableWidget = self.parent()
						if section >= 0 and hasattr(tableWidget, '_openFilterMenu'):
							tableWidget._openFilterMenu(section)
							event.accept()
							return
				except Exception:
					# Any error reading settings should silently fall back to disabled
					pass
		super().mousePressEvent(event)
		
	def mouseReleaseEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton:
			releasedSection = self.logicalIndexAt(event.pos())
			if (
				releasedSection == self._mousePressedSection
				and (event.pos() - self._mousePressedPos).manhattanLength() < 4
			):
				currentOrder = self.sortIndicatorOrder()
				ctrlHeld = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
				if releasedSection != self.sortIndicatorSection():
					if ctrlHeld:
						self.setSortIndicator(releasedSection, Qt.SortOrder.AscendingOrder)
					else:
						self.setSortIndicator(releasedSection, Qt.SortOrder.DescendingOrder)
				else:
					if currentOrder == Qt.SortOrder.AscendingOrder:
						self.setSortIndicator(releasedSection, Qt.SortOrder.DescendingOrder)
					else:
						self.setSortIndicator(releasedSection, Qt.SortOrder.AscendingOrder)
				# self.sectionClicked.emit(releasedSection)  # Emit the signal for the section clicked
		super().mouseReleaseEvent(event)
			
class _CellWidgetSortItem(QTableWidgetItem):
	""" Invisible placeholder item placed under a cell widget. Provides a stable sort key for the
	column while displaying no text, so nothing renders behind a transparent cell widget. """
	def __init__(self, sortKey: str | int | float):
		super().__init__('')
		self._sortKey: str | int | float = sortKey

	def __lt__(self, other):
		if isinstance(other, _CellWidgetSortItem):
			if isinstance(other._sortKey, (int, float)) and isinstance(self._sortKey, (int, float)):
				return self._sortKey < other._sortKey
			return str(self._sortKey) < str(other._sortKey)
		elif isinstance(other, QTableWidgetItem):
			return not other.text() or str(self._sortKey) < other.text()
		return super().__lt__(other)

def _filterKeyOf(target) -> str:
	""" Stable identity for a filter target. Plain strings are their own key; QWidget targets expose
	`GetFilterKey() -> str` (falling back to their object id if absent). """
	if isinstance(target, QWidget):
		getKey = getattr(target, 'GetFilterKey', None)
		if callable(getKey):
			return str(getKey())
		return str(id(target))
	return str(target)

class TableColumnFilterPopup(QWidget):
	""" Frameless popup listing the filter targets for a single table column. Uses the Qt.Popup window
	flag so it auto-closes when the user clicks outside / it loses focus. Selection changes are applied
	live via the `selectionChanged` signal. """
	selectionChanged = pyqtSignal(set)  # set[str] of currently selected target keys

	def __init__(self, targets: list[tuple[str, object]], selectedKeys: set, parent=None):
		super().__init__(parent, Qt.WindowType.Popup)
		self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
		# self.setFrameShape(QFrame.Shape.StyledPanel)

		self._checkboxes: dict[str, QCheckBox] = {}

		outerLayout = QVBoxLayout(self)
		outerLayout.setContentsMargins(4, 4, 4, 4)
		outerLayout.setSpacing(4)

		# Top row: Clear / All buttons
		buttonsLayout = QHBoxLayout()
		buttonsLayout.setSpacing(4)
		clearButton = QPushButton('Clear', self)
		allButton = QPushButton('All', self)
		clearButton.clicked.connect(self._onClear)
		allButton.clicked.connect(self._onAll)
		buttonsLayout.addWidget(clearButton)
		buttonsLayout.addWidget(allButton)
		outerLayout.addLayout(buttonsLayout)

		separator = QFrame(self)
		separator.setFrameShape(QFrame.Shape.HLine)
		separator.setFrameShadow(QFrame.Shadow.Sunken)
		outerLayout.addWidget(separator)

		# Scrollable list of checkable targets
		scrollArea = QScrollArea(self)
		scrollArea.setWidgetResizable(True)
		scrollArea.setFrameShape(QFrame.Shape.NoFrame)
		scrollArea.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
		listContainer = QWidget()
		listLayout = QVBoxLayout(listContainer)
		listLayout.setContentsMargins(0, 0, 0, 0)
		listLayout.setSpacing(2)

		for key, target in targets:
			rowWidget = QWidget(listContainer)
			rowLayout = QHBoxLayout(rowWidget)
			rowLayout.setContentsMargins(0, 0, 0, 0)
			rowLayout.setSpacing(4)
			checkbox = QCheckBox(rowWidget)
			checkbox.setChecked(key in selectedKeys)
			checkbox.toggled.connect(self._onToggled)
			rowLayout.addWidget(checkbox)
			if isinstance(target, QWidget):
				target.setParent(rowWidget)
				rowLayout.addWidget(target)
				rowLayout.addStretch(1)
			else:
				checkbox.setText(str(target))
				rowLayout.addStretch(1)
			self._checkboxes[key] = checkbox
			listLayout.addWidget(rowWidget)
		listLayout.addStretch(1)

		scrollArea.setWidget(listContainer)
		outerLayout.addWidget(scrollArea)

		self.setMinimumWidth(180)
		self.setMaximumHeight(400)

	def _selectedKeys(self) -> set:
		return {key for key, cb in self._checkboxes.items() if cb.isChecked()}

	def _onToggled(self, checked: bool):
		self.selectionChanged.emit(self._selectedKeys())

	def _onClear(self):
		self._setAllChecked(False)

	def _onAll(self):
		self._setAllChecked(True)

	def _setAllChecked(self, checked: bool):
		changed: bool = False
		for cb in self._checkboxes.values():
			if cb.isChecked() != checked:
				cb.blockSignals(True)
				cb.setChecked(checked)
				cb.blockSignals(False)
				changed = True
		if changed:
			self.selectionChanged.emit(self._selectedKeys())

# TODO: wtf, rename it please!
class MyTableWidget(QTableWidget):
	clickedLeft = pyqtSignal(int, int, Qt.KeyboardModifier)  # row, col, modifiers
	clickedRight = pyqtSignal(int, int, Qt.KeyboardModifier)  # row, col, modifiers
	clickedMiddle = pyqtSignal(int, int, Qt.KeyboardModifier)  # row, col, modifiers
	doubleClickedLeft = pyqtSignal(int, int, Qt.KeyboardModifier)  # row, col, modifiers
	doubleClickedRight = pyqtSignal(int, int, Qt.KeyboardModifier)  # row, col, modifiers
	doubleClickedMiddle = pyqtSignal(int, int, Qt.KeyboardModifier)  # row, col, modifiers
	descriptorActivated = pyqtSignal(object)  # pick mode: a row was double clicked / Enter was pressed (the descriptor)

	def __init__(self, descs: list[BaseDescriptor], tableBuilder: BaseTableBuilder, swHandler: SoftwareHandler, viewUID: str, parent: QMainWindow,
			  deferPopulate: bool = False, pickMode: bool = False):
		""" With deferPopulate=True the rows are not filled in the constructor: the caller must exhaust
		IterPopulate() (e.g. in chunks from the event loop, to keep the GUI responsive).
		With pickMode=True the table is used to choose a descriptor (e.g. in a dialog): activating a row emits
		descriptorActivated instead of the builder's click handling, and there is no context menu / tag dropping
		(so the parent doesn't need to be the main window). """
		super().__init__(parent)

		self.mainWindow: QMainWindow = parent
		self.swHandler: SoftwareHandler = swHandler
		self.viewUID: str = viewUID  # the (source) view UID; also the tags context
		self.panelID: str = viewUID  # the workspace panel showing this table (keys the persisted table state)
		self.pickMode: bool = pickMode
		self._rowPredicate = None  # (desc) -> bool: False hides the row
		self._textFilter: str = ''
		self._searchTextCache: dict[int, str] = {}  # descIdx -> lowercase searchable text of the row

		self.setAcceptDrops(not pickMode)  # accept tag bubbles dragged from the Tags palette

		self._setupTable(descs, tableBuilder, parent)
		if not deferPopulate:
			for _ in self.IterPopulate():
				pass

	def dragEnterEvent(self, event):
		if event.mimeData().hasFormat(TAG_MIME_TYPE):
			event.acceptProposedAction()
		else:
			event.ignore()

	def dragMoveEvent(self, event):
		if event.mimeData().hasFormat(TAG_MIME_TYPE):
			event.acceptProposedAction()
		else:
			event.ignore()

	def dropEvent(self, event):
		if not event.mimeData().hasFormat(TAG_MIME_TYPE):
			event.ignore()
			return
		tagUID: str = bytes(event.mimeData().data(TAG_MIME_TYPE).data()).decode('utf-8')
		row: int = self.indexAt(event.position().toPoint()).row()
		if row < 0:
			event.ignore()
			return
		descIdxItem = self.item(row, len(self._tableInfos))
		if descIdxItem is None:
			event.ignore()
			return
		descIdx: int = int(descIdxItem.text())
		if descIdx < 0 or descIdx >= len(self._descs):
			event.ignore()
			return
		desc: BaseDescriptor = self._descs[descIdx]
		AssignTagUIDToDescriptorWithScopeCheck(desc, tagUID, *self._tagsContext(desc), self)
		event.acceptProposedAction()

	def _tagsContext(self, desc: BaseDescriptor) -> tuple[str, str, str]:
		""" (pluginID, softwareID, viewUID) the tags of the descriptor are scoped to: its own software/view in a joint table. """
		if isinstance(self._tableBuilder, JointTableBuilder):
			return self._tableBuilder.GetTagsContext(desc)
		return self.swHandler.pluginID, self.swHandler.GetID(), self.viewUID

	def _tagUnderCursor(self, viewportPos: QPoint) -> BaseTagImpl | None:
		""" Returns the tag whose bubble is under `viewportPos` (the context-menu position), or None. """
		index = self.indexAt(viewportPos)
		if not index.isValid():
			return None
		cellWidget = self.cellWidget(index.row(), index.column())
		if isinstance(cellWidget, TagBubblesFlowWidget):
			return cellWidget.GetTagAt(cellWidget.mapFromGlobal(QCursor.pos()))
		return None

	def mousePressEvent(self, event: QMouseEvent):
		# print('mousePressEvent')
		if event.button() == Qt.MouseButton.LeftButton:
			self.clickedLeft.emit(self.currentRow(), self.currentColumn(), QApplication.keyboardModifiers())
		elif event.button() == Qt.MouseButton.RightButton:
			self.clickedRight.emit(self.currentRow(), self.currentColumn(), QApplication.keyboardModifiers())
		elif event.button() == Qt.MouseButton.MiddleButton:
			self.clickedMiddle.emit(self.currentRow(), self.currentColumn(), QApplication.keyboardModifiers())

		# TODO: should probably have better system here
		# this is to avoid the default behavior of toggling row selection
		if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
			index = self.indexAt(event.pos())
			if index.isValid():
				rowClick = index.row()
				rowCurrent = self.currentRow()
				# print('rowClick', rowClick, 'currentRow', rowCurrent)
				if rowClick == rowCurrent:
					return # if the user clicked on the current row, we don't want to unselect it
		
		super().mousePressEvent(event)

	def mouseDoubleClickEvent(self, event: QMouseEvent):
		# print('mouseDoubleClickEvent')
		index = self.indexAt(event.pos())
		if not index.isValid():
			return

		row = index.row()
		col = index.column()

		if event.button() == Qt.MouseButton.LeftButton:
			self.doubleClickedLeft.emit(row, col, QApplication.keyboardModifiers())
		elif event.button() == Qt.MouseButton.RightButton:
			self.doubleClickedRight.emit(row, col, QApplication.keyboardModifiers())
		elif event.button() == Qt.MouseButton.MiddleButton:
			self.doubleClickedMiddle.emit(row, col, QApplication.keyboardModifiers())
		
		super().mouseDoubleClickEvent(event)

	def wheelEvent(self, event):
		"""Enable Shift+wheel to scroll horizontally (common convention)."""
		# Determine delta in pixels or angle units
		pdelta = event.pixelDelta()
		adelta = event.angleDelta()
		dx = pdelta.x() if not pdelta.isNull() else adelta.x()
		dy = pdelta.y() if not pdelta.isNull() else adelta.y()

		# If Shift is held, treat vertical wheel as horizontal scroll
		if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
			hbar = self.horizontalScrollBar()
			# Prefer vertical delta for Shift+wheel behavior (common UX)
			if dy:
				hbar.setValue(hbar.value() - dy)
				event.accept()
				return
			elif dx:
				hbar.setValue(hbar.value() - dx)
				event.accept()
				return

		super().wheelEvent(event)

	def keyPressEvent(self, event):
		if self.pickMode and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
			desc: BaseDescriptor | None = self._selectedRowDescriptor()
			if desc is not None:
				self.descriptorActivated.emit(desc)
				event.accept()
				return
		if not self.pickMode and event.key() == Qt.Key.Key_N and event.modifiers() == Qt.KeyboardModifier.ControlModifier:
			desc: BaseDescriptor | None = self._selectedRowDescriptor()
			if desc is not None and hasattr(self.mainWindow, '_showNoteEditorDialog'):
				self.mainWindow._showNoteEditorDialog(desc)
				event.accept()
				return
		super().keyPressEvent(event)

	def GetSelectedDescriptor(self) -> BaseDescriptor | None:
		""" The descriptor of the selected row (None if no row is selected). """
		return self._selectedRowDescriptor()

	def GetDescriptors(self) -> list[BaseDescriptor]:
		return list(self._descs)

	def SetRowPredicate(self, predicate) -> None:
		""" predicate(desc) -> bool: rows it returns False for are hidden (None shows all rows). """
		self._rowPredicate = predicate
		self._applyFilters()

	def SetTextFilter(self, text: str) -> None:
		""" Hides the rows whose texts (cells, filter targets, path) don't contain every word of `text`. """
		self._textFilter = (text or '').strip().lower()
		self._applyFilters()

	def _searchTextOf(self, row: int, descIdx: int, desc: BaseDescriptor) -> str:
		if descIdx not in self._searchTextCache:
			parts: list[str] = [str(getattr(desc, 'dirPath', ''))]
			for c, info in enumerate(self._tableInfos):
				item = self.item(row, c)
				if item is not None and item.text():
					parts.append(item.text())
				widget = self.cellWidget(row, c)
				if widget is not None and callable(getattr(widget, 'text', None)):
					parts.append(str(widget.text()))
				if info.getFilterTargets is not None:
					try:
						parts.extend(_filterKeyOf(t) for t in (info.getFilterTargets(desc) or []))
					except Exception:
						pass
			self._searchTextCache[descIdx] = '\n'.join(parts).lower()
		return self._searchTextCache[descIdx]

	def _selectedRowDescriptor(self) -> BaseDescriptor | None:
		""" Returns the descriptor for the currently selected row, or None if there is no valid selection. """
		selectedRows: set = {idx.row() for idx in self.selectedIndexes()}
		if not selectedRows:
			return None
		row: int = selectedRows.pop()
		descIdxItem = self.item(row, len(self._tableInfos))
		if descIdxItem is None:
			return None
		descIdx: int = int(descIdxItem.text())
		if descIdx < 0 or descIdx >= len(self._descs):
			return None
		return self._descs[descIdx]

	def _setupTable(self, descs: list[BaseDescriptor], tableBuilder: BaseTableBuilder, parent: QMainWindow):
		self._descs = descs
		self._tableBuilder = tableBuilder
		self._tableInfos: list[TableColumnInfo] = tableBuilder.GetTableColumnInfo()
		# Active filters per column (logical index -> set of selected target keys). Not persisted to disk.
		self._activeFilters: dict[int, set[str]] = {}
		self._filterPopup: TableColumnFilterPopup | None = None

		headers: list[str] = list(map(lambda info: info.title, self._tableInfos))

		header = MyTableViewHeader(Qt.Orientation.Horizontal, self)
		# TODO: move this to MyTableViewHeader
		header.setStretchLastSection(True)
		header.setMinimumSectionSize(0)
		header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)

		self.setHorizontalHeader(header)
		self.setRowCount(len(descs))
		self.setColumnCount(len(headers) + 1)
		self.setHorizontalHeaderLabels(headers + ['descIdx'])
		self.hideColumn(len(headers))  # hide descIdx column
		self.setItemDelegate(tableBuilder.GetItemDelegateClass()(self))

		self.setSortingEnabled(True)
		self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
		self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

		self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
		self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
		self.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
		self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
		self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

		self._applyRowSelectionStyle()

		if self.pickMode:
			self.doubleClickedLeft.connect(self._onPickDoubleClicked)
			self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
			return

		# TODO: do these need to be signals if they are only used internally? Could just call the methods directly.
		self.doubleClickedLeft.connect(partial(self._onTableItemDoubleClickedLeft, self, tableBuilder))
		self.clickedMiddle.connect(partial(self._onTableItemClickedMiddle, self, tableBuilder))

		def showContextMenu(pos):
			selectedRowsUnique: set = {idx.row() for idx in self.selectedIndexes()}
			if not selectedRowsUnique:
				return
			currentRow = selectedRowsUnique.pop()
			item = self.item(currentRow, len(headers))
			if item:
				descIdx: int = int(item.text())
				desc: BaseDescriptor = descs[descIdx]
				tagUnderCursor: BaseTagImpl | None = self._tagUnderCursor(pos)
				def populate(menu: QMenu) -> QMenu:
					PopulateContextMenuTagsAndNotes(menu, desc, self.mainWindow, self, *self._tagsContext(desc), tagUnderCursor)
					return menu
				def buildMenu(modifiers: Qt.KeyboardModifier) -> QMenu | None:
					menu = CallBuilderGetContextMenu(tableBuilder, desc, modifiers)
					return populate(menu) if menu is not None else None
				def updateMenu(menu: QMenu, modifiers: Qt.KeyboardModifier) -> QMenu | None:
					result, changed = tableBuilder.UpdateContextMenu(menu, desc, modifiers)
					if changed:
						menu = populate(result) if result is not None else None
					return menu
				ShowDynamicContextMenu(buildMenu, updateMenu, QCursor.pos())

		self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
		self.customContextMenuRequested.connect(showContextMenu)

	def _onPickDoubleClicked(self, row: int, col: int, modifiers: Qt.KeyboardModifier):
		desc: BaseDescriptor | None = self._descriptorForRow(row) if row >= 0 else None
		if desc is not None:
			self.descriptorActivated.emit(desc)

	def IterPopulate(self):
		""" Generator filling the table row by row; yields (rowsDone, rowsTotal) after each row and finalizes the
		table setup (column widths, row heights) once all rows are populated. """
		descs: list[BaseDescriptor] = self._descs
		total: int = len(descs)
		for r, desc in enumerate(descs):
			self._populateRow(r, desc, r)
			# Connect to the bound method (a QObject slot) rather than a partial so Qt auto-disconnects
			# this connection when the widget is destroyed (e.g. on workspace switch). Otherwise the
			# descriptor outlives the widget and keeps firing into a deleted widget/mainWindow.
			desc.descDataUpdated.connect(self._onUpdateTableRowRequired)
			yield r + 1, total
		self._finalizeSetup()

	def _finalizeSetup(self):
		header: MyTableViewHeader = self.horizontalHeader()
		headersCount: int = len(self._tableInfos)

		# Apply per-column widths info after items are populated
		header.SetSectionMinimumWidths(list(map(lambda info: info.minWidth, self._tableInfos)))
		colDefaultWidths: list[int] = list(map(lambda info: info.defaultWidth, self._tableInfos))
		if len(colDefaultWidths) == headersCount:
			for col, defW in enumerate(colDefaultWidths):
				if defW > 0:
					header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
					header.resizeSection(col, defW)
					
		header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)

		# Cell widgets (e.g. tag bubbles) wrap based on column width and need realignment on sort.
		header.sectionResized.connect(self._onSectionResized)
		header.sortIndicatorChanged.connect(self._onSortIndicatorChanged)
		self._recomputeAllRowHeights()
		if self._hasRowFilters():
			self._applyFilters()

	def _hasRowFilters(self) -> bool:
		return bool(self._activeFilters) or self._rowPredicate is not None or bool(self._textFilter)

	def _applyRowSelectionStyle(self):
		""" Forces a single, uniform selection color for the whole row.

		qt_material styles `QTableView::item:selected:focus` (the current cell) brighter than the rest of
		the `:selected` row, so with ClickFocus the clicked cell stands out. Overriding both states with the
		same color makes selection appear per-row instead of per-cell. """
		themeData = GetThemeData() or {}
		primaryLightColor: QColor = QColor(themeData.get('primaryLightColor') or "#677bec")
		S_MLT = 0.8
		L_MLT = 0.5 if IsThemeDark() else 1.0
		primaryLightColor.setHsl(primaryLightColor.hue(), int(primaryLightColor.saturation() * S_MLT), int(primaryLightColor.lightness() * L_MLT))

		primaryTextColor: str = themeData.get('primaryTextColor') or '#ffffff'

		# qt_material's `QHeaderView::section` uses a large `padding: 0 24px`, which clips the (centered)
		# header title on both sides even when the column is wide enough. Reduce the horizontal padding
		# while re-specifying the section's background/borders so qt_material's styling isn't dropped.
		secondaryColor: str = themeData.get('secondaryColor') or '#31363b'
		secondaryDarkColor: str = themeData.get('secondaryDarkColor') or '#232629'
		secondaryTextColor: str = themeData.get('secondaryTextColor') or '#e0e0e0'

		self.setStyleSheet(
			f'QTableView::item:selected, QTableView::item:selected:focus {{'
			f' background-color: {primaryLightColor.name()};'
			f' selection-background-color: {primaryLightColor.name()};'
			f' color: {primaryTextColor};'
			f' selection-color: {primaryTextColor};'
			f' }}'
			f'QHeaderView::section {{'
			f' padding: 0 4px;'
			f' background-color: {secondaryColor};'
			f' color: {secondaryTextColor};'
			f' text-transform: uppercase;'
			f' border-right: 1px solid {secondaryDarkColor};'
			f' border-bottom: 1px solid {secondaryDarkColor};'
			f' }}'
		)

	def _populateRow(self, row: int, desc: BaseDescriptor, descIdx: int):
		for c, tableInfo in enumerate(self._tableInfos):
			cellValue = tableInfo.cellDataGetter(desc) if callable(tableInfo.cellDataGetter) else ''
			if isinstance(cellValue, QWidget):
				getSortKey = getattr(cellValue, 'GetSortKey', None)
				sortKey: str | int | float = ''
				if callable(getSortKey):
					sortKey = getSortKey()
					if not isinstance(sortKey, (str, int, float)):
						sortKey = str(sortKey)
				
				self.setItem(row, c, _CellWidgetSortItem(sortKey))
				self.setCellWidget(row, c, cellValue)
				self._connectCellWidgetAutoHeight(cellValue)
			else:
				if self.cellWidget(row, c) is not None:
					self.removeCellWidget(row, c)
				if not isinstance(cellValue, QTableWidgetItem):
					cellValue = QTableWidgetItem(cellValue)
				self.setItem(row, c, cellValue)
		self.setItem(row, len(self._tableInfos), QTableWidgetItem(str(descIdx)))
		self._adjustRowHeight(row)

	def _adjustRowHeight(self, row: int):
		""" Sizes the row to fit any variable-height cell widgets, capped by the builder's max row height. """
		maxHeight: int = self._tableBuilder.GetRowMaximumHeight()
		desiredHeight: int = 0
		hasWidget: bool = False
		for c in range(len(self._tableInfos)):
			widget: QWidget | None = self.cellWidget(row, c)
			if widget is not None and widget.hasHeightForWidth():
				hasWidget = True
				# Measure at the widget's actual width once it has been laid out: the cell content width
				# is slightly narrower than the column width (grid line + cell padding), so using the
				# column width here can under-estimate wrapping and leave the row too short.
				width: int = widget.width() if widget.width() > 1 else self.columnWidth(c)
				desiredHeight = max(desiredHeight, widget.heightForWidth(width))
		if hasWidget:
			self.setRowHeight(row, max(min(desiredHeight, maxHeight), 1))
		else:
			self.resizeRowToContents(row)

	def _recomputeAllRowHeights(self):
		for row in range(self.rowCount()):
			self._adjustRowHeight(row)

	def _connectCellWidgetAutoHeight(self, widget: QWidget):
		""" Re-adjusts the row height when a variable-height cell widget reports that its content
		re-wrapped after being laid out at its actual (cell) width, which is narrower than the column
		width used for the initial estimate. Without this, a tag that wraps to a new line would be
		clipped because the row was sized as if it still fit on the previous line. """
		signal = getattr(widget, 'contentHeightChanged', None)
		if signal is not None:
			signal.connect(self._onCellWidgetHeightChanged)

	def _onCellWidgetHeightChanged(self):
		widget = self.sender()
		if not isinstance(widget, QWidget):
			return
		for row in range(self.rowCount()):
			for c in range(len(self._tableInfos)):
				if self.cellWidget(row, c) is widget:
					self._adjustRowHeight(row)
					return

	def _onSectionResized(self, logicalIndex: int, oldSize: int, newSize: int):
		# Column width affects how the flow-laid-out cell widgets wrap, so row heights must be recomputed.
		self._recomputeAllRowHeights()

	def _rebuildCellWidgets(self):
		""" Re-creates cell widgets for every row from the (possibly reordered) hidden descIdx column.

		QTableWidget does not move cell widgets when sorting, so after a sort the widgets must be rebuilt
		to stay aligned with their rows. """
		descIdxColumn: int = len(self._tableInfos)
		for row in range(self.rowCount()):
			item = self.item(row, descIdxColumn)
			if item is None:
				continue
			try:
				descIdx: int = int(item.text())
			except ValueError:
				continue
			desc: BaseDescriptor = self._descs[descIdx]
			for c, tableInfo in enumerate(self._tableInfos):
				cellValue = tableInfo.cellDataGetter(desc) if callable(tableInfo.cellDataGetter) else ''
				if isinstance(cellValue, QWidget):
					self.setCellWidget(row, c, cellValue)
					self._connectCellWidgetAutoHeight(cellValue)
				elif self.cellWidget(row, c) is not None:
					self.removeCellWidget(row, c)
			self._adjustRowHeight(row)

	def _onSortIndicatorChanged(self, logicalIndex: int, order: Qt.SortOrder):
		# Defer until after QTableWidget finishes reordering items, then realign cell widgets and
		# re-apply the active filters (row-hidden flags are tied to row index, not to the moved items).
		def _afterSort():
			self._rebuildCellWidgets()
			self._applyFilters()
		QTimer.singleShot(0, _afterSort)

	def _collectColumnFilterTargets(self, logicalIndex: int) -> list[tuple[str, object]]:
		""" Returns the de-duplicated (key, target) pairs contributed by all descriptors for a column,
		ordered by key for a stable menu layout. """
		getFilterTargets = self._tableInfos[logicalIndex].getFilterTargets
		if getFilterTargets is None:
			return []
		uniqueTargets: dict[str, object] = {}
		for desc in self._descs:
			targets = getFilterTargets(desc)
			if not targets:
				continue
			for target in targets:
				key: str = _filterKeyOf(target)
				if key not in uniqueTargets:
					uniqueTargets[key] = target
		return sorted(uniqueTargets.items(), key=lambda kv: kv[0].lower())

	def _openFilterMenu(self, logicalIndex: int):
		""" Opens the filter popup for the given (filterable) column, preselecting its active targets. """
		if not (0 <= logicalIndex < len(self._tableInfos)):
			return
		if self._tableInfos[logicalIndex].getFilterTargets is None:
			return

		targets: list[tuple[str, object]] = self._collectColumnFilterTargets(logicalIndex)
		if not targets:
			return

		selectedKeys: set = set(self._activeFilters.get(logicalIndex, set()))
		popup = TableColumnFilterPopup(targets, selectedKeys, parent=self)
		popup.selectionChanged.connect(partial(self._onColumnFilterChanged, logicalIndex))
		self._filterPopup = popup

		header = self.horizontalHeader()
		x: int = header.sectionViewportPosition(logicalIndex)
		globalPos: QPoint = header.mapToGlobal(QPoint(x, header.height()))
		popup.adjustSize()
		popup.move(globalPos)
		popup.show()

	def _onColumnFilterChanged(self, logicalIndex: int, selectedKeys: set):
		if selectedKeys:
			self._activeFilters[logicalIndex] = set(selectedKeys)
		else:
			self._activeFilters.pop(logicalIndex, None)
		self._applyFilters()
		self.horizontalHeader().viewport().update()  # refresh funnel indicator

	def _applyFilters(self):
		""" Hides rows whose descriptor does not satisfy every active column filter. Within a column the
		selected targets are OR'd; across columns they are AND'd. """
		descIdxColumn: int = len(self._tableInfos)
		for row in range(self.rowCount()):
			item = self.item(row, descIdxColumn)
			if item is None:
				continue
			try:
				descIdx: int = int(item.text())
			except ValueError:
				continue
			desc: BaseDescriptor = self._descs[descIdx]
			visible: bool = True
			if self._rowPredicate is not None and not self._rowPredicate(desc):
				visible = False
			if visible and self._textFilter:
				searchText: str = self._searchTextOf(row, descIdx, desc)
				visible = all(word in searchText for word in self._textFilter.split())
			for col, keys in (self._activeFilters.items() if visible else ()):
				if not keys:
					continue
				getFilterTargets = self._tableInfos[col].getFilterTargets
				if getFilterTargets is None:
					continue
				descKeys: set = {_filterKeyOf(t) for t in (getFilterTargets(desc) or [])}
				if descKeys.isdisjoint(keys):
					visible = False
					break
			self.setRowHidden(row, not visible)

	def IsColumnFiltered(self, col: int) -> bool:
		""" Whether the given column currently has an active filter (used to draw the funnel indicator). """
		return bool(self._activeFilters.get(col))

	def SetColumnHidden(self, col: int, hidden: bool):
		""" Hides/shows a column, clearing its filter when it is hidden. """
		self.setColumnHidden(col, hidden)
		if hidden and col in self._activeFilters:
			self._activeFilters.pop(col, None)
			self._applyFilters()
			self.horizontalHeader().viewport().update()

	VIEW_STATE_VERSION: int = 2  # 2: columns are identified by their key (1: by their index)

	def _columnKeys(self) -> list[str]:
		""" The (unique) key of each data column, see qavmapi.GetTableColumnKey. The persisted view state refers to
		columns by key rather than by index, so it survives columns being added / removed / reordered (e.g. a
		software joining a joint table, or a plugin update adding a column). """
		keys: list[str] = []
		for col, info in enumerate(self._tableInfos):
			key: str = GetTableColumnKey(info)
			keys.append(f'{key}#{col}' if key in keys else key)
		return keys

	def GetViewState(self) -> dict:
		""" Returns the persistable UI state of the table (sorting, column order/visibility/widths). """
		header = self.horizontalHeader()
		keys: list[str] = self._columnKeys()  # data columns only (excludes the hidden descIdx column)
		sortSection: int = header.sortIndicatorSection()
		return {
			'version': self.VIEW_STATE_VERSION,
			'sort_key': keys[sortSection] if 0 <= sortSection < len(keys) else '',
			'sort_order': header.sortIndicatorOrder().value,
			'columns': {key: {'width': self.columnWidth(col), 'hidden': self.isColumnHidden(col)} for col, key in enumerate(keys)},
			'column_order': [keys[col] for col in sorted(range(len(keys)), key=header.visualIndex)],  # in visual order
		}

	def _viewStateFromLegacy(self, state: dict) -> dict:
		""" Converts a view state persisted by index (before column keys) to the key based one, assuming the columns
		are still the ones it was saved for. """
		keys: list[str] = self._columnKeys()
		def keyOf(col) -> Optional[str]:
			try:
				col = int(col)
			except (ValueError, TypeError):
				return None
			return keys[col] if 0 <= col < len(keys) else None
		columns: dict[str, dict] = {}
		for prop, legacyKey in (('width', 'column_widths'), ('hidden', 'column_hidden')):
			values = state.get(legacyKey, {})
			for col, value in (values.items() if isinstance(values, dict) else []):
				if (key := keyOf(col)) is not None:
					columns.setdefault(key, {})[prop] = value
		order = state.get('column_order', None)
		return {
			'version': self.VIEW_STATE_VERSION,
			'sort_key': keyOf(state.get('sort_column', -1)) or '',
			'sort_order': state.get('sort_order', None),
			'columns': columns,
			'column_order': [key for key in map(keyOf, order) if key] if isinstance(order, list) else None,
		}

	def ApplyViewState(self, state: dict):
		""" Restores a previously persisted UI state (sorting, column order/visibility/widths). Columns the state
		doesn't know (e.g. new ones) keep their default width and are placed next to their predecessor. """
		if not isinstance(state, dict):
			return
		if state.get('version') != self.VIEW_STATE_VERSION:
			state = self._viewStateFromLegacy(state)
		header = self.horizontalHeader()
		keys: list[str] = self._columnKeys()
		colOfKey: dict[str, int] = {key: col for col, key in enumerate(keys)}

		# Column order: the saved order of the known columns, unknown ones right after their logical predecessor
		columnOrder = state.get('column_order', None)
		if isinstance(columnOrder, list):
			order: list[int] = []
			for key in columnOrder:
				if isinstance(key, str) and key in colOfKey and colOfKey[key] not in order:
					order.append(colOfKey[key])
			for col in range(len(keys)):
				if col not in order:
					order.insert(order.index(col - 1) + 1 if col > 0 else 0, col)
			for visualPos, col in enumerate(order):
				currentVisual: int = header.visualIndex(col)
				if currentVisual != -1 and currentVisual != visualPos:
					header.moveSection(currentVisual, visualPos)

		columns = state.get('columns', {})
		for key, props in (columns.items() if isinstance(columns, dict) else []):
			col: int | None = colOfKey.get(key)
			if col is None or not isinstance(props, dict):
				continue
			width = props.get('width')
			if isinstance(width, int) and width > 0:
				header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
				self.setColumnWidth(col, width)
			hidden = props.get('hidden')
			if isinstance(hidden, bool):
				self.setColumnHidden(col, hidden)

		sortCol: int | None = colOfKey.get(state.get('sort_key') or '')
		sortOrder = state.get('sort_order', None)
		if sortCol is not None and sortOrder is not None:
			qtSortOrder = Qt.SortOrder.AscendingOrder if sortOrder == Qt.SortOrder.AscendingOrder.value else Qt.SortOrder.DescendingOrder
			self.sortByColumn(sortCol, qtSortOrder)


	def _onUpdateTableRowRequired(self):
		desc = self.sender()
		if not isinstance(desc, BaseDescriptor):
			return
		try:
			descIdx: int = self._descs.index(desc)
		except ValueError:
			return
		descIdxColumn: int = len(self._tableInfos)
		targetRow: int = -1
		for row in range(self.rowCount()):
			item = self.item(row, descIdxColumn)
			if item and item.text() == str(descIdx):
				targetRow = row
				break
		if targetRow < 0:
			return
		sortingEnabled: bool = self.isSortingEnabled()
		self.setSortingEnabled(False)
		self._populateRow(targetRow, desc, descIdx)
		self.setSortingEnabled(sortingEnabled)
		self._searchTextCache.pop(descIdx, None)
		# A data change (e.g. tags) can alter filter compliance for this row.
		if self._hasRowFilters():
			self._applyFilters()

	def _onTableItemDoubleClickedLeft(self, tableWidget: QTableWidget, tableBuilder: BaseTableBuilder, row: int, col: int, modifiers: Qt.KeyboardModifier):
		if row < 0 or col < 0:
			return
		desc: BaseDescriptor | None = self._descriptorForRow(row)
		if desc is None:
			return
		tableBuilder.HandleClick(desc, row, col, True, 0, modifiers)

	def _onTableItemClickedMiddle(self, tableWidget: QTableWidget, tableBuilder: BaseTableBuilder, row: int, col: int, modifiers: Qt.KeyboardModifier):
		if row < 0 or col < 0:
			return
		desc: BaseDescriptor | None = self._descriptorForRow(row)
		if desc is None:
			return
		tableBuilder.HandleClick(desc, row, col, False, 2, modifiers)

	def _descriptorForRow(self, row: int) -> BaseDescriptor | None:
		""" Returns the descriptor backing the given visual row, or None if the row has no valid descriptor. """
		descIdxItem = self.item(row, len(self._tableInfos))
		if descIdxItem is None:
			return None
		descIdx: int = int(descIdxItem.text())
		if descIdx < 0 or descIdx >= len(self._descs):
			return None
		return self._descs[descIdx]

	def showEvent(self, event):
		# When the table becomes visible/activated (for example when switching tabs),
		# the layout may change — recompute row heights after the show event so
		# variable-height cell widgets wrap correctly.
		super().showEvent(event)
		QTimer.singleShot(0, self._recomputeAllRowHeights)

	def focusInEvent(self, event):
		# Also recompute when the widget receives focus, which can happen when
		# the user activates the table inside a container.
		super().focusInEvent(event)
		QTimer.singleShot(0, self._recomputeAllRowHeights)
	


