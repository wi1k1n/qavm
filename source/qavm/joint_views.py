"""
Joint views: one table (or tiles view) showing the descriptors of several source views, possibly of different
softwares (e.g. Software A + Software B in one table).

JointTableBuilder / JointTileBuilder present the sources as a single builder to MyTableWidget / TilesWidget:
- columns are merged by their semantic key (TableColumnInfo.key, see qavmapi.TableColumnKey); a column only some
  sources have stays empty for the rows of the other sources; a 'Software' column is added in front;
- everything row specific (cell data, filter targets, context menu, clicks, item delegate, tags context) is
  dispatched to the builder of the source the row's descriptor comes from.
"""
from __future__ import annotations

from functools import partial
from typing import Any, Optional, Type

from PyQt6.QtCore import Qt, QModelIndex, QSize
from PyQt6.QtWidgets import QStyledItemDelegate, QStyleOptionViewItem, QMenu, QWidget, QTableWidgetItem
from PyQt6.QtGui import QPainter

from qavm.qavmapi import BaseDescriptor, BaseTableBuilder, BaseTileBuilder, TableColumnInfo, TableColumnKey, GetTableColumnKey
from qavm.utils_widgets import CallBuilderGetContextMenu

import qavm.logs as logs
logger = logs.logger

SOFTWARE_COLUMN_KEY: str = '__software__'

def CollectViewDescriptors(swHandler, builder) -> list[BaseDescriptor]:
	""" The loaded descriptors of the software that the view (builder) supports, processed by the builder. """
	from PyQt6.QtWidgets import QApplication
	from qavm.manager_plugin import UID
	descTypes: list[str] = [t for t in map(UID.DataPathGetLastPart, swHandler.GetDescriptorClasses().keys()) if t]
	descTypes = builder.GetSupportedDescriptorTypes(descTypes)
	if not descTypes:
		return []
	descsMap: dict[str, list[BaseDescriptor]] = QApplication.instance().GetLoadedSoftwareDescriptors(swHandler)
	descs: list[BaseDescriptor] = []
	for descUID, descsCur in descsMap.items():
		if UID.DataPathGetLastPart(descUID) in descTypes:
			descs.extend(builder.ProcessDescriptors(UID.DataPathGetLastPart(descUID), descsCur))
	return descs

class ViewSource:
	""" One source of a joint view: a view (builder) of a software and the descriptors it shows. """
	def __init__(self, swHandler, viewUID: str, builder, descs: list[BaseDescriptor]) -> None:
		self.swHandler = swHandler
		self.viewUID: str = viewUID
		self.builder = builder
		self.descs: list[BaseDescriptor] = list(descs)

	def GetTagsContext(self) -> tuple[str, str, str]:
		return self.swHandler.pluginID, self.swHandler.GetID(), self.viewUID

class _JointSourcesMixin:
	""" Maps descriptors to their source. The first source wins for descriptors shown by several sources. """
	def _initSources(self, sources: list[ViewSource]) -> None:
		self.sources: list[ViewSource] = list(sources)
		self._sourceIdxOfDesc: dict[int, int] = dict()
		self._descs: list[BaseDescriptor] = list()
		for sourceIdx, source in enumerate(self.sources):
			for desc in source.descs:
				if id(desc) not in self._sourceIdxOfDesc:
					self._sourceIdxOfDesc[id(desc)] = sourceIdx
					self._descs.append(desc)

	def GetDescriptors(self) -> list[BaseDescriptor]:
		return self._descs

	def GetSourceOf(self, desc: BaseDescriptor) -> ViewSource:
		return self.sources[self._sourceIdxOfDesc.get(id(desc), 0)]

	def GetTagsContext(self, desc: BaseDescriptor) -> tuple[str, str, str]:
		""" (pluginID, softwareID, viewUID) the tags of the descriptor are scoped to. """
		return self.GetSourceOf(desc).GetTagsContext()

	def GetName(self) -> str:
		return ' + '.join(source.swHandler.GetName() for source in self.sources)

	def GetContextMenu(self, desc: BaseDescriptor, modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> Optional[QMenu]:
		return CallBuilderGetContextMenu(self.GetSourceOf(desc).builder, desc, modifiers)

	def UpdateContextMenu(self, menu: QMenu, desc: BaseDescriptor, modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> tuple[Optional[QMenu], bool]:
		return self.GetSourceOf(desc).builder.UpdateContextMenu(menu, desc, modifiers)


class JointTableBuilder(_JointSourcesMixin, BaseTableBuilder):
	def __init__(self, sources: list[ViewSource]) -> None:
		first = sources[0].builder
		BaseTableBuilder.__init__(self, first.settings, first.descDataAccessor)
		self._initSources(sources)

		# Per source: column key -> (column index in the source table, column info)
		self._sourceColumns: list[dict[str, tuple[int, TableColumnInfo]]] = list()
		merged: dict[str, TableColumnInfo] = dict()  # key -> the first source's column info (title, widths, ...)
		order: list[str] = list()  # merged column order: a new column goes right after its predecessor in its own table
		for source in self.sources:
			columns: dict[str, tuple[int, TableColumnInfo]] = dict()
			prevKey: Optional[str] = None
			for colIdx, info in enumerate(source.builder.GetTableColumnInfo()):
				key: str = GetTableColumnKey(info)
				if key in columns:
					key = f'{key}#{colIdx}'  # two columns of one table with the same key: keep both
				columns[key] = (colIdx, info)
				if key not in merged:
					merged[key] = info
					order.insert(order.index(prevKey) + 1 if prevKey in order else 0, key)
				prevKey = key
			self._sourceColumns.append(columns)
		merged = {key: merged[key] for key in order}

		self._columns: list[tuple[str, TableColumnInfo]] = list()  # (key, merged column info)
		self._columns.append((SOFTWARE_COLUMN_KEY, TableColumnInfo('Software', self._softwareCellData, tooltip='The software of the row',
														  minWidth=60, getFilterTargets=lambda desc: [self.GetSourceOf(desc).swHandler.GetName()],
														  key=SOFTWARE_COLUMN_KEY)))
		for key, first in merged.items():
			infos: list[TableColumnInfo] = [columns[key][1] for columns in self._sourceColumns if key in columns]
			filterable: bool = any(info.getFilterTargets is not None for info in infos)
			title: str = first.title
			if len({info.title for info in infos}) > 1:  # titled differently by the tables: a neutral title
				title = TableColumnKey.TITLES.get(key, title)
			self._columns.append((key, TableColumnInfo(
				title,
				partial(self._cellData, key),
				tooltip=first.tooltip,
				minWidth=max(info.minWidth for info in infos),
				defaultWidth=max(info.defaultWidth for info in infos),
				isResizable=all(info.isResizable for info in infos),
				getFilterTargets=partial(self._filterTargets, key) if filterable else None,
				key=key,
			)))

	# ----------------------------- Columns -----------------------------
	def GetTableColumnInfo(self) -> list[TableColumnInfo]:
		return [info for _, info in self._columns]

	def _sourceColumn(self, key: str, desc: BaseDescriptor) -> Optional[tuple[int, TableColumnInfo]]:
		return self._sourceColumns[self._sourceIdxOfDesc.get(id(desc), 0)].get(key)

	def _softwareCellData(self, desc: BaseDescriptor) -> QTableWidgetItem:
		return QTableWidgetItem(self.GetSourceOf(desc).swHandler.GetName())

	def _cellData(self, key: str, desc: BaseDescriptor) -> Any:
		column = self._sourceColumn(key, desc)
		if column is None or not callable(column[1].cellDataGetter):
			return ''  # the row's software has no such column
		return column[1].cellDataGetter(desc)

	def _filterTargets(self, key: str, desc: BaseDescriptor) -> list:
		column = self._sourceColumn(key, desc)
		if column is None or column[1].getFilterTargets is None:
			return ['-']  # lets rows of softwares without this column be filtered too
		return column[1].getFilterTargets(desc) or []

	# ----------------------------- Row behavior -----------------------------
	def HandleClick(self, desc: BaseDescriptor, row: int, col: int, isDouble: bool, key: int, modifiers: Qt.KeyboardModifier):
		sourceCol: int = -1  # the column index within the row's own table, -1 if it has no such column
		if 0 <= col < len(self._columns):
			column = self._sourceColumn(self._columns[col][0], desc)
			sourceCol = column[0] if column is not None else -1
		self.GetSourceOf(desc).builder.HandleClick(desc, row, sourceCol, isDouble, key, modifiers)

	def GetRowMaximumHeight(self) -> int:
		return max(source.builder.GetRowMaximumHeight() for source in self.sources)

	def GetItemDelegateClass(self) -> Type[QStyledItemDelegate]:
		delegateClasses = {source.builder.GetItemDelegateClass() for source in self.sources}
		if len(delegateClasses) == 1:
			return delegateClasses.pop()
		builder = self
		class _BoundJointItemDelegate(_JointItemDelegate):
			def __init__(self, parent):
				super().__init__(parent, builder)
		return _BoundJointItemDelegate


class _JointItemDelegate(QStyledItemDelegate):
	""" Paints each row with the item delegate of the row's source (when the sources use different delegates). """
	def __init__(self, parent, builder: JointTableBuilder):
		super().__init__(parent)
		self._builder: JointTableBuilder = builder
		self._delegates: dict[type, QStyledItemDelegate] = dict()
		for source in builder.sources:
			delegateClass = source.builder.GetItemDelegateClass()
			if delegateClass not in self._delegates:
				self._delegates[delegateClass] = delegateClass(parent)

	def _delegateFor(self, index: QModelIndex) -> QStyledItemDelegate | None:
		table = self.parent()
		desc: BaseDescriptor | None = table._descriptorForRow(index.row()) if hasattr(table, '_descriptorForRow') else None
		if desc is None:
			return None
		return self._delegates.get(self._builder.GetSourceOf(desc).builder.GetItemDelegateClass())

	def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
		delegate = self._delegateFor(index)
		if delegate is not None:
			delegate.paint(painter, option, index)
		else:
			super().paint(painter, option, index)

	def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
		delegate = self._delegateFor(index)
		return delegate.sizeHint(option, index) if delegate is not None else super().sizeHint(option, index)


class JointTileBuilder(_JointSourcesMixin, BaseTileBuilder):
	def __init__(self, sources: list[ViewSource]) -> None:
		first = sources[0].builder
		BaseTileBuilder.__init__(self, first.settings, first.descDataAccessor)
		self._initSources(sources)

	def CreateTileWidget(self, descriptor: BaseDescriptor, parent) -> QWidget:
		return self.GetSourceOf(descriptor).builder.CreateTileWidget(descriptor, parent)
