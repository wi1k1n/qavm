"""
The descriptor picker (qavmapi.PickQAVMDescriptor): lets the user choose a descriptor in the real QAVM table views of
one or more softwares (same builders, columns, tags and saved sorting/widths as in the workspace), plus optional
plugin provided tabs (e.g. "Dev locations", "Browse...").
"""
from __future__ import annotations

from typing import Any, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
	QApplication, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget,
	QVBoxLayout, QWidget,
)

from qavm.qavmapi import BaseDescriptor, BaseTableBuilder, PickExtraTab, PickResult, PickSource
from qavm.joint_views import CollectViewDescriptors
from qavm.manager_scan import BuildScanJobs, ScanController
from qavm.widget_busy_overlay import BusyOverlay
from qavm.widget_table import MyTableWidget

import qavm.logs as logs
logger = logs.logger


class _SourceTab(QWidget):
	""" One software table of the picker. Shows a "Scan" placeholder if the software isn't loaded yet. """
	def __init__(self, dialog: 'DescriptorPickerDialog', source: PickSource):
		super().__init__(dialog.tabs)
		self.dialog: DescriptorPickerDialog = dialog
		self.source: PickSource = source
		self.app = QApplication.instance()
		self.swHandler = self.app.GetPluginManager().GetSoftwareHandler(source.softwareUID)
		self.viewUID: str = source.viewUID
		self.table: Optional[MyTableWidget] = None
		self._reasons: dict[int, Optional[str]] = {}
		self._scanController: Optional[ScanController] = None
		self._overlay: Optional[BusyOverlay] = None

		self._layout = QVBoxLayout(self)
		self._layout.setContentsMargins(0, 0, 0, 0)
		if self.swHandler is None:
			self._layout.addWidget(QLabel(f'The software {source.softwareUID} is not available (plugin not loaded?)'))
			return
		if not self.viewUID:
			tableViews: list[str] = list(self.swHandler.GetTableBuilderClasses().keys())
			self.viewUID = f'{source.softwareUID}#{tableViews[0]}' if tableViews else ''
		if self.app.IsSoftwareDescriptorsLoaded(self.swHandler):
			self._buildTable()
		else:
			self._buildScanPlaceholder()

	def GetTitle(self) -> str:
		return self.source.title or (self.swHandler.GetName() if self.swHandler else self.source.softwareUID)

	# ----------------------------- Scan -----------------------------
	def _buildScanPlaceholder(self):
		self._placeholder = QWidget(self)
		layout = QVBoxLayout(self._placeholder)
		layout.addStretch()
		label = QLabel(f'{self.swHandler.GetName()} is not scanned in the current workspace.', self._placeholder)
		label.setAlignment(Qt.AlignmentFlag.AlignCenter)
		layout.addWidget(label)
		scanButton = QPushButton('Scan now', self._placeholder)
		scanButton.clicked.connect(self._startScan)
		row = QHBoxLayout()
		row.addStretch()
		row.addWidget(scanButton)
		row.addStretch()
		layout.addLayout(row)
		layout.addStretch()
		self._layout.addWidget(self._placeholder)

	def _startScan(self):
		self._scanController = ScanController(self)
		self._overlay = BusyOverlay(self)
		self._overlay.ShowBusy(f'Scanning {self.swHandler.GetName()}...', cancelable=True)
		self._overlay.cancelRequested.connect(self._scanController.Cancel)
		self._scanController.progress.connect(lambda stage, text, current, total: self._overlay.SetProgress(text, current, total))
		self._scanController.finished.connect(self._onScanFinished)
		self._scanController.cancelled.connect(self._onScanEnded)
		self._scanController.failed.connect(lambda error: (logger.error(f'Picker scan failed: {error}'), self._onScanEnded()))
		jobs = BuildScanJobs([self.swHandler], self.app.GetSettingsManager())
		self._scanController.Start([self.swHandler], jobs)

	def _onScanEnded(self):
		if self._overlay is not None:
			self._overlay.HideBusy()

	def _onScanFinished(self, results: dict):
		self._onScanEnded()
		self.app.CommitSoftwareDescriptors(results)
		self._placeholder.hide()
		self._placeholder.deleteLater()
		self._buildTable()
		self.dialog._onTabContentChanged()

	def StopScan(self):
		if self._scanController is not None:
			self._scanController.CancelAndWait()

	# ----------------------------- Table -----------------------------
	def _buildTable(self):
		builderClass = self.swHandler.GetTableBuilderClass(self.viewUID) if self.viewUID else None
		if builderClass is None or not issubclass(builderClass, BaseTableBuilder):
			self._layout.addWidget(QLabel(f'{self.swHandler.GetName()} has no table view'))
			return
		builder = builderClass(self.swHandler.GetSettings(), self.app.GetDescriptorDataManager().GetDescriptorDataAccessor())
		descs: list[BaseDescriptor] = CollectViewDescriptors(self.swHandler, builder)
		self.table = MyTableWidget(descs, builder, self.swHandler, self.viewUID, parent=self, pickMode=True)
		self._applySavedViewState()
		self.table.descriptorActivated.connect(self.dialog._onDescriptorActivated)
		self.table.itemSelectionChanged.connect(self.dialog._updateStatus)
		self._layout.addWidget(self.table)
		self.ApplyFilters()

	def _applySavedViewState(self):
		""" The sorting / column widths the user has for this view in the current workspace (a single source panel). """
		workspace = self.app.GetWorkspace()
		if workspace is None or not hasattr(workspace, 'IterPanels'):
			return
		qavmSettings = self.app.GetSettingsManager().GetQAVMSettings()
		for panel in workspace.IterPanels():
			if panel.kind == 'table' and list(panel.sources) == [self.viewUID]:
				state: dict = qavmSettings.GetWorkspaceTableViewState(workspace.GetUID() if hasattr(workspace, 'GetUID') else workspace.uid, panel.id)
				if state:
					self.table.ApplyViewState(state)
				return

	def Reason(self, desc: BaseDescriptor) -> Optional[str]:
		""" Why the descriptor can't be picked (None: it can). """
		if self.source.accept is None:
			return None
		if id(desc) not in self._reasons:
			try:
				self._reasons[id(desc)] = self.source.accept(desc)
			except Exception as e:
				logger.exception('Picker accept() failed')
				self._reasons[id(desc)] = f'Error: {e}'
		return self._reasons[id(desc)]

	def ApplyFilters(self):
		if self.table is None:
			return
		showIncompatible: bool = self.dialog.showIncompatibleCheck.isChecked()
		self.table.SetRowPredicate(None if showIncompatible or self.source.accept is None else (lambda desc: self.Reason(desc) is None))
		self.table.SetTextFilter(self.dialog.searchEdit.text())

	def CountCompatible(self) -> tuple[int, int]:
		if self.table is None:
			return 0, 0
		descs: list[BaseDescriptor] = self.table.GetDescriptors()
		return sum(1 for desc in descs if self.Reason(desc) is None), len(descs)


class DescriptorPickerDialog(QDialog):
	def __init__(self, title: str, sources: list[PickSource], extraTabs: list[PickExtraTab], message: str = '', parent: QWidget | None = None):
		super().__init__(parent)
		self.setWindowTitle(title)
		self._result: Optional[PickResult] = None

		layout = QVBoxLayout(self)
		if message:
			messageLabel = QLabel(message, self)
			messageLabel.setWordWrap(True)
			messageLabel.setTextFormat(Qt.TextFormat.RichText)
			layout.addWidget(messageLabel)

		filterRow = QHBoxLayout()
		self.searchEdit = QLineEdit(self)
		self.searchEdit.setPlaceholderText('Search (all words, in any column or the path)')
		self.searchEdit.setClearButtonEnabled(True)
		self.searchEdit.textChanged.connect(self._applyFilters)
		filterRow.addWidget(self.searchEdit, 1)
		self.showIncompatibleCheck = QCheckBox('Show incompatible', self)
		self.showIncompatibleCheck.setToolTip('Also show the rows that can\'t be used here (with the reason why)')
		self.showIncompatibleCheck.toggled.connect(self._applyFilters)
		filterRow.addWidget(self.showIncompatibleCheck)
		layout.addLayout(filterRow)

		self.tabs = QTabWidget(self)
		self.sourceTabs: list[_SourceTab] = []
		for source in sources:
			tab = _SourceTab(self, source)
			self.sourceTabs.append(tab)
			self.tabs.addTab(tab, tab.GetTitle())
		self.extraTabs: list[tuple[PickExtraTab, QWidget]] = []
		for extra in extraTabs:
			try:
				widget: QWidget = extra.createWidget(self.tabs)
			except Exception:
				logger.exception(f'Failed to create the picker tab {extra.title}')
				continue
			picked = getattr(widget, 'picked', None)
			if picked is not None:
				picked.connect(lambda value, e=extra: self._onExtraPicked(e, value))
			self.extraTabs.append((extra, widget))
			self.tabs.addTab(widget, extra.title)
		self.tabs.currentChanged.connect(lambda _idx: self._updateStatus())
		layout.addWidget(self.tabs, 1)

		self.statusLabel = QLabel(self)
		self.statusLabel.setWordWrap(True)
		self.statusLabel.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
		layout.addWidget(self.statusLabel)

		self.buttons = QDialogButtonBox(self)
		self.useButton: QPushButton = self.buttons.addButton('Use selected', QDialogButtonBox.ButtonRole.AcceptRole)
		self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
		self.useButton.clicked.connect(self._onUseClicked)
		self.buttons.rejected.connect(self.reject)
		layout.addWidget(self.buttons)

		self.resize(1100, 640)
		if parent is not None and parent.window() is not None:
			parentSize = parent.window().size()
			self.resize(max(700, min(1400, int(parentSize.width() * 0.85))), max(450, min(900, int(parentSize.height() * 0.8))))
		self._updateStatus()

	def Pick(self) -> Optional[PickResult]:
		self.exec()
		for tab in self.sourceTabs:
			tab.StopScan()
		return self._result

	def _currentSourceTab(self) -> Optional[_SourceTab]:
		widget = self.tabs.currentWidget()
		return widget if isinstance(widget, _SourceTab) else None

	def _applyFilters(self):
		for tab in self.sourceTabs:
			tab.ApplyFilters()
		self._updateStatus()

	def _onTabContentChanged(self):
		self._updateStatus()

	def _updateStatus(self):
		tab: Optional[_SourceTab] = self._currentSourceTab()
		if tab is None:
			self.useButton.setVisible(False)
			self.statusLabel.setText('')
			return
		self.useButton.setVisible(True)
		desc: Optional[BaseDescriptor] = tab.table.GetSelectedDescriptor() if tab.table is not None else None
		compatible, total = tab.CountCompatible()
		counts: str = f'{compatible} of {total} can be used here' if tab.source.accept is not None else f'{total} rows'
		if desc is None:
			self.statusLabel.setText(counts)
			self.useButton.setEnabled(False)
			return
		reason: Optional[str] = tab.Reason(desc)
		if reason:
			self.statusLabel.setText(f'<b>Can\'t be used:</b> {reason}')
			self.useButton.setEnabled(False)
		else:
			self.statusLabel.setText(f'{counts}. Selected: {getattr(desc, "dirPath", "")}')
			self.useButton.setEnabled(True)

	def _onUseClicked(self):
		tab: Optional[_SourceTab] = self._currentSourceTab()
		if tab is not None and tab.table is not None and (desc := tab.table.GetSelectedDescriptor()) is not None:
			self._onDescriptorActivated(desc)

	def _onDescriptorActivated(self, desc: BaseDescriptor):
		tab: Optional[_SourceTab] = self._currentSourceTab()
		if tab is None or tab.Reason(desc):
			self._updateStatus()
			return
		self._result = PickResult(desc=desc, softwareUID=tab.source.softwareUID, viewUID=tab.viewUID)
		self.accept()

	def _onExtraPicked(self, extra: PickExtraTab, value: Any):
		if value is None:
			return
		self._result = PickResult(value=value, tabTitle=extra.title)
		self.accept()
