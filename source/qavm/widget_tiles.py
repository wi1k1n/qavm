from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtWidgets import (
	QMainWindow, QMenu, QWidget, QScrollArea, QVBoxLayout, 
)
from PyQt6.QtGui import (
	QAction,
	QCursor,
)
from PyQt6.QtCore import (
	Qt,
)

from qavm.qavmapi import (
	BaseDescriptor, BaseTileBuilder,
)
from qavm.qavmapi.gui import TagBubblesFlowWidget
from qavm.manager_plugin import SoftwareHandler
from qavm.utils_gui import FlowLayout
from qavm.utils_widgets import PopulateContextMenuTagsAndNotes, AssignTagUIDToDescriptorWithScopeCheck, TAG_MIME_TYPE, ShowDynamicContextMenu, CallBuilderGetContextMenu
from qavm.joint_views import JointTileBuilder

if TYPE_CHECKING:
	from qavm.window_main import MainWindow
	from qavm.manager_tags import BaseTagImpl
	
import qavm.logs as logs
logger = logs.logger

class TilesWidget(QWidget):
	def __init__(self, descs: list[BaseDescriptor], tileBuilder: BaseTileBuilder, swHandler: SoftwareHandler, viewUID: str, parent: QWidget,
			  deferPopulate: bool = False):
		""" With deferPopulate=True the tiles are not created in the constructor: the caller must exhaust
		IterPopulate() (e.g. in chunks from the event loop, to keep the GUI responsive). """
		super().__init__(parent)

		self.descs = descs
		self.tileBuilder = tileBuilder
		self.swHandler: SoftwareHandler = swHandler
		self.viewUID: str = viewUID
		self.mainWindow: 'MainWindow' = parent

		self.flowLayout: FlowLayout | None = None

		self.setAcceptDrops(True)  # accept tag bubbles dragged from the Tags palette

		flWidget = self._createFlowLayoutWithFromWidgets([])
		scrollWidget = self._wrapWidgetInScrollArea(flWidget)

		layout = QVBoxLayout(self)
		layout.setContentsMargins(0, 0, 0, 0)
		layout.addWidget(scrollWidget)

		if not deferPopulate:
			for _ in self.IterPopulate():
				pass

	def IterPopulate(self):
		""" Generator creating the tiles one by one; yields (tilesDone, tilesTotal) after each tile. """
		total: int = len(self.descs)
		for idx, desc in enumerate(self.descs):
			tileWidget: QWidget = self._createTile(desc)
			tileWidget.setFixedWidth(tileWidget.sizeHint().width())
			self.flowLayout.addWidget(tileWidget)
			yield idx + 1, total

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
		desc: BaseDescriptor | None = self._findDescriptorForChild(self.childAt(event.position().toPoint()))
		if desc is None:
			event.ignore()
			return
		AssignTagUIDToDescriptorWithScopeCheck(desc, tagUID, *self._tagsContext(desc), self)
		event.acceptProposedAction()

	def _tagsContext(self, desc: BaseDescriptor) -> tuple[str, str, str]:
		""" (pluginID, softwareID, viewUID) the tags of the descriptor are scoped to: its own software/view in a joint view. """
		if isinstance(self.tileBuilder, JointTileBuilder):
			return self.tileBuilder.GetTagsContext(desc)
		return self.swHandler.pluginID, self.swHandler.GetID(), self.viewUID

	def _findDescriptorForChild(self, widget: QWidget | None) -> BaseDescriptor | None:
		w = widget
		while w is not None and w is not self:
			descUID = w.property("descriptor_uid")
			if descUID:
				return next((d for d in self.descs if d.GetUID() == descUID), None)
			w = w.parentWidget()
		return None

	def _showContextMenu(self, desc: BaseDescriptor):
		tagUnderCursor: 'BaseTagImpl | None' = self._tagUnderCursor()
		globalPos = QCursor.pos()
		def populate(menu: QMenu) -> QMenu:
			PopulateContextMenuTagsAndNotes(menu, desc, self.mainWindow, self, *self._tagsContext(desc), tagUnderCursor)
			return menu
		def buildMenu(modifiers: Qt.KeyboardModifier) -> QMenu | None:
			menu = CallBuilderGetContextMenu(self.tileBuilder, desc, modifiers)
			return populate(menu) if menu is not None else None
		def updateMenu(menu: QMenu, modifiers: Qt.KeyboardModifier) -> QMenu | None:
			result, changed = self.tileBuilder.UpdateContextMenu(menu, desc, modifiers)
			if changed:
				menu = populate(result) if result is not None else None
			return menu
		ShowDynamicContextMenu(buildMenu, updateMenu, globalPos)

	def _tagUnderCursor(self) -> 'BaseTagImpl | None':
		""" Returns the tag whose bubble is under the cursor (where the context menu was invoked), or None. """
		globalPos = QCursor.pos()
		w: QWidget | None = self.childAt(self.mapFromGlobal(globalPos))
		while w is not None and w is not self:
			if isinstance(w, TagBubblesFlowWidget):
				return w.GetTagAt(w.mapFromGlobal(globalPos))
			w = w.parentWidget()
		return None

	def _setupTileWidget(self, desc: BaseDescriptor, tileWidget: QWidget) -> QWidget:
		tileWidget.setProperty("descriptor_uid", desc.GetUID())  # Store descriptor UID in widget property for later reference
		tileWidget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
		tileWidget.customContextMenuRequested.connect(lambda pos, d=desc: self._showContextMenu(d))
		return tileWidget

	def _createTile(self, desc: BaseDescriptor) -> QWidget:
		tileWidget = self.tileBuilder.CreateTileWidget(desc, self.mainWindow)
		self._setupTileWidget(desc, tileWidget)
		# Connect to the bound method (a QObject slot) rather than a partial so Qt auto-disconnects
		# this connection when the widget is destroyed (e.g. on workspace switch). Otherwise the
		# descriptor outlives the widget and keeps firing into a deleted widget/mainWindow.
		desc.descDataUpdated.connect(self._onDescDataUpdated)
		return tileWidget
	
	def _onDescDataUpdated(self):
		desc = self.sender()
		if not isinstance(desc, BaseDescriptor):
			return
		updatedWidget = self.tileBuilder.CreateTileWidget(desc, self.mainWindow)
		if updatedWidget:
			self._replaceTileWidget(desc, updatedWidget)
	
	def _replaceTileWidget(self, desc: BaseDescriptor, newWidget: QWidget):
		if self.flowLayout is None:
			return

		descUID = desc.GetUID()
		for index in range(self.flowLayout.count()):
			item = self.flowLayout.itemAt(index)
			if item is None:
				continue
			oldWidget = item.widget()
			if oldWidget is None or oldWidget.property("descriptor_uid") != descUID:
				continue

			# Found the matching tile: remove the old one and insert the new one at the same position
			self.flowLayout.takeAt(index)
			oldWidget.setParent(None)
			oldWidget.deleteLater()

			self._setupTileWidget(desc, newWidget)
			newWidget.setFixedWidth(newWidget.sizeHint().width())
			self.flowLayout.insertWidget(index, newWidget)
			return

		logger.warning(f"No tile widget found for descriptor {descUID} to replace")

	def _createFlowLayoutWithFromWidgets(self, widgets: list[QWidget]) -> QWidget:
		flWidget = QWidget(self)
		flowLayout = FlowLayout(flWidget, margin=5, hspacing=5, vspacing=5)
		flowLayout.setSpacing(0)

		for widget in widgets:
			widget.setFixedWidth(widget.sizeHint().width())
			flowLayout.addWidget(widget)

		self.flowLayout = flowLayout
		return flWidget

	def _wrapWidgetInScrollArea(self, widget: QWidget) -> QScrollArea:
		scrollWidget = QScrollArea(self)
		scrollWidget.setWidgetResizable(True)
		scrollWidget.setWidget(widget)
		return scrollWidget