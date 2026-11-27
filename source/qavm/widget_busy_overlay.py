from PyQt6.QtCore import Qt, QEvent, QObject, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QKeyEvent, QFontMetrics
from PyQt6.QtWidgets import (
	QWidget, QFrame, QLabel, QProgressBar, QPushButton, QVBoxLayout, QHBoxLayout, QSizePolicy,
)

from qavm.qavmapi.gui import GetThemeData

class BusyOverlay(QWidget):
	"""
	Semi-transparent overlay that grays out its parent widget (covering it entirely) and shows a centered card with
	a title, a detail line, a progress bar and an optional Cancel button. While visible it swallows mouse/keyboard
	input meant for the parent's children. Keyboard shortcuts (QActions) must be disabled by the owner.
	"""
	cancelRequested = pyqtSignal()

	CARD_WIDTH: int = 460

	def __init__(self, parent: QWidget):
		super().__init__(parent)
		self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
		self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
		self.hide()

		themeData: dict = GetThemeData() or {}
		cardColor: str = themeData.get('secondaryColor') or '#31363b'
		borderColor: str = themeData.get('primaryColor') or '#677bec'
		textColor: str = themeData.get('secondaryTextColor') or '#e0e0e0'

		self._card = QFrame(self)
		self._card.setObjectName('BusyOverlayCard')
		self._card.setFixedWidth(self.CARD_WIDTH)
		self._card.setStyleSheet(
			f'#BusyOverlayCard {{ background-color: {cardColor}; border: 1px solid {borderColor}; border-radius: 6px; }}'
			f'#BusyOverlayCard QLabel {{ color: {textColor}; background: transparent; border: none; }}'
		)

		self._titleLabel = QLabel(self._card)
		titleFont = self._titleLabel.font()
		titleFont.setBold(True)
		self._titleLabel.setFont(titleFont)

		self._detailLabel = QLabel(self._card)
		self._detailLabel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
		self._detailText: str = ''

		self._progressBar = QProgressBar(self._card)
		self._progressBar.setTextVisible(False)
		self._progressBar.setRange(0, 0)

		self._cancelButton = QPushButton('Cancel', self._card)
		self._cancelButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
		self._cancelButton.clicked.connect(self._requestCancel)

		buttonRow = QHBoxLayout()
		buttonRow.addStretch()
		buttonRow.addWidget(self._cancelButton)

		cardLayout = QVBoxLayout(self._card)
		cardLayout.setContentsMargins(16, 14, 16, 14)
		cardLayout.setSpacing(8)
		cardLayout.addWidget(self._titleLabel)
		cardLayout.addWidget(self._detailLabel)
		cardLayout.addWidget(self._progressBar)
		cardLayout.addLayout(buttonRow)

		layout = QVBoxLayout(self)
		layout.addStretch()
		row = QHBoxLayout()
		row.addStretch()
		row.addWidget(self._card)
		row.addStretch()
		layout.addLayout(row)
		layout.addStretch()

		parent.installEventFilter(self)

	# ----------------------------- Public API -----------------------------
	def ShowBusy(self, title: str, cancelable: bool = True) -> None:
		self._titleLabel.setText(title)
		self.SetCancelable(cancelable)
		self.SetProgress('', 0, 0)
		self.setGeometry(self.parentWidget().rect())
		self.raise_()
		self.show()
		self.setFocus(Qt.FocusReason.OtherFocusReason)

	def HideBusy(self) -> None:
		self.hide()

	def SetTitle(self, title: str) -> None:
		self._titleLabel.setText(title)

	def SetCancelable(self, cancelable: bool) -> None:
		self._cancelButton.setVisible(cancelable)
		self._cancelButton.setEnabled(cancelable)

	def SetProgress(self, text: str, current: int, total: int) -> None:
		""" total <= 0 shows an indeterminate (busy) progress bar. """
		self._detailText = text
		self._updateDetailLabel()
		if total <= 0:
			self._progressBar.setRange(0, 0)
		else:
			self._progressBar.setRange(0, total)
			self._progressBar.setValue(max(0, min(current, total)))

	# ----------------------------- Internals -----------------------------
	def _requestCancel(self) -> None:
		if self._cancelButton.isEnabled():
			self._cancelButton.setEnabled(False)
			self._detailLabel.setText('Cancelling...')
			self.cancelRequested.emit()

	def _updateDetailLabel(self) -> None:
		width: int = max(self._detailLabel.width(), self.CARD_WIDTH - 32)
		elided: str = QFontMetrics(self._detailLabel.font()).elidedText(self._detailText, Qt.TextElideMode.ElideMiddle, width)
		self._detailLabel.setText(elided)
		self._detailLabel.setToolTip(self._detailText)

	def eventFilter(self, obj: QObject, event: QEvent) -> bool:
		if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
			self.setGeometry(self.parentWidget().rect())
		return super().eventFilter(obj, event)

	def paintEvent(self, event) -> None:
		painter = QPainter(self)
		painter.fillRect(self.rect(), QColor(0, 0, 0, 150))

	# Swallow input so it doesn't reach the (grayed out) widgets underneath.
	def mousePressEvent(self, event): event.accept()
	def mouseReleaseEvent(self, event): event.accept()
	def mouseDoubleClickEvent(self, event): event.accept()
	def wheelEvent(self, event): event.accept()
	def contextMenuEvent(self, event): event.accept()

	def keyPressEvent(self, event: QKeyEvent):
		if event.key() == Qt.Key.Key_Escape:
			self._requestCancel()
		event.accept()

	def keyReleaseEvent(self, event: QKeyEvent):
		event.accept()

	def focusNextPrevChild(self, next: bool) -> bool:
		return True  # keep the keyboard focus (Tab/Backtab) on the overlay
