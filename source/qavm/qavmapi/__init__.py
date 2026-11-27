from __future__ import annotations
from pathlib import Path
from typing import Any, Callable, Optional
from functools import partial
import json, enum

from PyQt6.QtCore import (
	pyqtSignal, QObject, Qt, QCoreApplication
)
from PyQt6.QtWidgets import (
	QWidget, QLabel, QTableWidgetItem, QMenu, QStyledItemDelegate, QVBoxLayout, QListWidget, QSizePolicy,
	QListWidgetItem, QPushButton, QFileDialog, QTextEdit, QHBoxLayout, QStackedWidget, QTableWidgetItem, 
	QLineEdit, QComboBox, QApplication, QCheckBox, QSpinBox, QStackedLayout,
)
from PyQt6.QtGui import (
	QKeyEvent, QAction, QColor,
)

from qavm.qavmapi import utils
from qavm.qavmapi.gui import DescNotesWidget, GetThemeData, FolderPathsListWidget, TagBubblesFlowWidget, TagFilterBubble, PathTooltipWidget

# import qavm.logs as logs
# logger = logs.logger

##############################################################################
#############################  ##############################
##############################################################################

class BaseSettingsContainer(object):
	def __init__(self, settingsEntries: dict[str, Any] = dict()):
		self.settingsEntries: dict[str, Any] = settingsEntries

	def DumpToString(self) -> str:
		return json.dumps(self.settingsEntries)

	def InitializeFromString(self, dataStr: str) -> bool:
		try:
			data: dict = json.loads(dataStr)
			# Best-effort merge: keep default values for any keys missing from the stored data (forward
			# compatibility when new settings are added), and ignore stored keys that are no longer known.
			# This makes loading resilient to additive schema changes without requiring an explicit migration.
			for key in self.settingsEntries.keys():
				if key in data:
					self.settingsEntries[key] = data[key]
			return True
		except Exception as e:
			print(f'ERROR: Failed to parse settings data: {e}')  # TODO: use logger instead
			return False
		
	def Contains(self, key: str) -> bool:
		return key in self.settingsEntries
		
	def Get(self, key: str) -> Any:
		if key in self.settingsEntries:
			return self.settingsEntries[key]
		
		print(f'ERROR: Settings entry "{key}" not found in settingsEntries.')

	def Set(self, key: str, value: Any):
		if key in self.settingsEntries:
			self.settingsEntries[key] = value
			return
		
		print(f'ERROR: Settings entry "{key}" not found in settingsEntries. Adding it.')
		self.settingsEntries[key] = value
		
class BaseSettingsEntry(object):
	def __init__(self, defaultValue: Any, title: str, toolTip: str = '', isTileUpdateRequired: bool = False, isTableUpdateRequired: bool = False):
		self.defaultValue: Any = defaultValue
		self.title: str = title
		self.toolTip: str = toolTip
		self.isTileUpdateRequired: bool = isTileUpdateRequired
		self.isTableUpdateRequired: bool = isTableUpdateRequired

		self.value: Any = None
		self.isDirty: bool = False  # is set to True when the value is changed, but not saved yet

class BaseSettings(QObject):
	CONTAINER_QAVM_DEFAULTS: dict[str, Any] = dict()  # contains common per-software settings (e.g. search paths, etc.)
	CONTAINER_DEFAULTS: dict[str, Any] = dict()  # should be overridden by subclasses

	# SETTINGS_ENTRIES: dict[str, BaseSettingsEntry] = dict()
	
	settingChanged = pyqtSignal(str, object)  # (settingName, newValue)

	# TODO: these need to be refactored
	# tilesUpdateRequired = pyqtSignal()  # is emitted when settings are changing something that requires tiles to be updated
	# tablesUpdateRequired = pyqtSignal()  # same as tilesUpdateRequired, but for tables

	def __init__(self, prefFilename: str, subfolder: str = ''):
		super().__init__()

		self.container = self.InitializeContainer()

		# Scope info: when both _pluginID and _pluginVersion are set (via SetPluginScope), the settings
		# file is resolved into the per-plugin, plugin-versioned data subtree instead of the app prefs folder.
		self._prefFilename: str = prefFilename
		self._subfolder: str = subfolder
		self._pluginID: str = ''
		self._pluginVersion: str = ''
		self.prefFilePath: Path = self._ComputePrefFilePath()

	def _ComputePrefFilePath(self) -> Path:
		""" Resolves the on-disk preferences file path based on the current scope (app vs plugin). """
		prefFilenamePath: Path = Path(self._prefFilename)
		if not prefFilenamePath.suffix or prefFilenamePath.suffix != '.json':
			prefFilenamePath = prefFilenamePath.parent / (prefFilenamePath.name + '.json')

		# Plugin-scoped settings live under <appdata>/qavm/plugins/<pluginID>/<pluginVersion>/preferences/<file>.json
		if self._pluginID and self._pluginVersion:
			return utils.GetPluginPrefsFolderPath(self._pluginID, self._pluginVersion, create=False) / prefFilenamePath.name

		# App-scoped settings live under <appdata>/qavm/<qavmVersion>/preferences/[<subfolder>/]<file>.json
		if self._subfolder:
			prefFilenamePath = Path(self._subfolder) / prefFilenamePath
		return utils.GetPrefsFolderPath(create=False) / f'{str(prefFilenamePath)}'

	def SetPluginScope(self, pluginID: str, pluginVersion: str) -> None:
		""" Binds these settings to a specific plugin version so they are stored in the plugin's data subtree.
		Must be called before Load()/Save(). """
		self._pluginID = pluginID
		self._pluginVersion = pluginVersion
		self.prefFilePath = self._ComputePrefFilePath()

	def GetSettingsVersion(self) -> int:
		if self.__class__.__name__ == 'SoftwareBaseSettings':
			return 1
		raise NotImplementedError('GetSettingsVersion must be implemented by subclasses to provide settings version for migration purposes. [{}]'.format(self.__class__.__name__))

	def MigrateSettings(self, oldData: dict, oldSchemaVersion: int, oldAppVersion: str) -> dict:
		""" Migration hook invoked when settings from a previous QAVM/plugin version are carried over.

		Subclasses with non-trivial data structures should override this to transform `oldData` (the raw
		dict loaded from the previous version's settings file) into a dict compatible with the current
		schema. The returned dict is then merged into the freshly-initialized container, so it is safe to
		return only the keys that need explicit handling.

		The default implementation returns `oldData` unchanged: the container's best-effort merge already
		preserves recognized keys and fills in defaults for the rest, which is sufficient for simple plugins
		that only ever add/remove flat settings entries.
		"""
		return oldData

	def InitializeContainer(self) -> BaseSettingsContainer:
		""" Initializes the settings container with default values. """
		return BaseSettingsContainer({
			'__version__': self.GetSettingsVersion(),
			**self.CONTAINER_QAVM_DEFAULTS,
			**self.CONTAINER_DEFAULTS
		})

	def Load(self):
		if not self.prefFilePath.exists():
			print(f"Preferences file doesn't exist. Creating: {self.prefFilePath}")  # TODO: use logger instead
			self.Save()
		
		with open(self.prefFilePath, 'r') as f:
			if self.container is None:
				self.container = self.InitializeContainer()
			self.container.InitializeFromString(f.read())

	def Save(self):
		# self._syncContainerFromSettingsEntries(onlyDirty=False)
		if not self.prefFilePath.parent.exists():
			print(f"Preferences folder doesn't exist. Creating: {self.prefFilePath.parent}")  # TODO: use logger instead
			self.prefFilePath.parent.mkdir(parents=True, exist_ok=True)
		with open(self.prefFilePath, 'w') as f:
			f.write(self.container.DumpToString())

	def CreateWidgets(self, parent: QWidget) -> list[tuple[str, QWidget | None]]:
		"""
		Creates settings widgets (one per settings category).
		Returns a list of tuples, where each tuple contains the category name and the widget.
		The very first entry will be the main settings entry (i.e. accessible by clicking on the software name in the settings menu).
		If main settings entry is not required, pass None as first entry
		"""
		return [('BaseSettings', None)]  # BaseSettings does not provide a widget by default, subclasses should override this method
	
	def GetSetting(self, key: str) -> Any:
		if self.container.Contains(key):
			return self.container.Get(key)
		print(f'ERROR: Settings entry "{key}" not found in settingsEntries.')  # TODO: use logger instead

	def SetSetting(self, key: str, value: Any):
		if self.container.Contains(key):
			self.container.Set(key, value)
			self.settingChanged.emit(key, value)
			return
		print(f'ERROR: Unknown settings entry "{key}". Cannot set value.')  # TODO: use logger instead

def _DisconnectSafely(signal, slot) -> None:
	""" Disconnects `slot` from `signal`, ignoring a connection (or object) that is already gone, e.g. during
	application teardown: an exception escaping a Qt slot (here: a `destroyed` handler) aborts the process. """
	try:
		signal.disconnect(slot)
	except (TypeError, RuntimeError):
		pass

class SoftwareBaseSettings(BaseSettings):
	""" Base class for software settings. Contains basic implementation for settings that are common for all software. """
	CONTAINER_QAVM_DEFAULTS: dict[str, Any] = {
		'search_paths': [],  # list of paths to search for software
		'include_global_search_paths': True,  # whether to include global search paths from QAVM settings
		'search_paths_depth': 2,  # How many levels of subfolders to include in search paths
		'search_paths_dont_dive_after_match': True,  # Whether to stop descending into subfolders once a match is found
		'search_paths_options_override': False,  # Whether to override global search options or inherit from QAVM settings
		**BaseSettings.CONTAINER_QAVM_DEFAULTS,
	}
	
	def CreateWidgets(self, parent: QWidget) -> list[tuple[str, QWidget | None]]:
		# Create a widget with QVBoxLayout and a QListWidget for search paths
		widget = QWidget(parent)
		layout = QVBoxLayout(widget)
		layout.addWidget(QLabel('Search paths:', widget))

		self.searchPathsWidget = FolderPathsListWidget()
		self.searchPathsWidget.itemChanged.connect(lambda _: self._updateSearchPathsSetting())
		self.searchPathsWidget.itemDeleted.connect(lambda _: self._updateSearchPathsSetting())
		self.searchPathsWidget.urlDropped.connect(self._searchPathFolderDropped)

		for path in self.GetSetting('search_paths'):
			self._addSearchPathToList(path)
		
		# This is a little dangerous, because the change may come from outside (even when the window is closed),
		qavmSettings: QAVMSettings = QApplication.instance().GetSettingsManager().GetQAVMSettings()
		qavmSettings.settingChanged.connect(self._updateSearchPathsEvaluatedWidget)
		
		# Hence, need to ensure it's disconnected when the widget is destroyed
		self.searchPathsWidget.destroyed.connect(partial(_DisconnectSafely, qavmSettings.settingChanged, self._updateSearchPathsEvaluatedWidget))

		layout.addWidget(self.searchPathsWidget, 1)

		addButton = QPushButton('Browse', widget)
		addButton.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
		addButton.clicked.connect(self._selectAndAddSearchPath)
		
		includeGlobalCheckbox = QCheckBox('Include global search paths', widget)
		includeGlobalCheckbox.setToolTip('Include global search paths from QAVM settings')
		includeGlobalCheckbox.setChecked(self.GetSetting('include_global_search_paths'))
		includeGlobalCheckbox.stateChanged.connect(self._includeGlobalSearchPathsChanged)
		
		buttonLayout = QHBoxLayout()
		buttonLayout.addWidget(includeGlobalCheckbox)
		buttonLayout.addStretch()  # Pushes the button to the right
		buttonLayout.addWidget(addButton)
		layout.addLayout(buttonLayout)
		
		layout.addWidget(QLabel('Search paths evaluated:', widget))
		self.searchPathsEvaluated = QTextEdit(widget)
		self.searchPathsEvaluated.setReadOnly(True)
		self.searchPathsEvaluated.setMinimumHeight(64)
		self.searchPathsEvaluated.setFixedHeight(64)
		self.searchPathsEvaluated.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
		self.searchPathsEvaluated.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
		layout.addWidget(self.searchPathsEvaluated)
		
		self._updateSearchPathsEvaluatedWidget()

		# Search options: inherit from global or override
		searchOptionsRow = QWidget(widget)
		searchOptionsRowLayout = QHBoxLayout(searchOptionsRow)
		searchOptionsRowLayout.setContentsMargins(0, 0, 0, 0)

		self._overrideCheckBox = QCheckBox('Override:', searchOptionsRow)
		self._overrideCheckBox.setToolTip('Override global search path options for this software')
		self._overrideCheckBox.setChecked(self.GetSetting('search_paths_options_override'))
		self._overrideCheckBox.toggled.connect(self._searchOptionsOverrideChanged)
		searchOptionsRowLayout.addWidget(self._overrideCheckBox)
		searchOptionsRowLayout.addSpacing(10)

		# Stacked widget: index 0 = inherit label, index 1 = override controls
		self._searchOptionsStack = QStackedWidget(searchOptionsRow)

		# Inherit label
		self._inheritLabel = QLabel(searchOptionsRow)
		self._searchOptionsStack.addWidget(self._inheritLabel)

		# Override controls
		overrideWidget = QWidget(searchOptionsRow)
		overrideLayout = QHBoxLayout(overrideWidget)
		overrideLayout.setContentsMargins(0, 0, 0, 0)

		depthSpinBoxLabel = QLabel('Search Depth:', overrideWidget)
		depthTooltipStr = 'How many levels of subfolders to include in search paths.'
		depthSpinBoxLabel.setToolTip(depthTooltipStr)
		overrideLayout.addWidget(depthSpinBoxLabel)
		overrideLayout.addSpacing(10)

		self._depthSpinBox = QSpinBox(overrideWidget)
		self._depthSpinBox.setMinimum(1)
		self._depthSpinBox.setMinimumWidth(80)
		self._depthSpinBox.setValue(self.GetSetting('search_paths_depth'))
		self._depthSpinBox.setToolTip(depthTooltipStr)
		self._depthSpinBox.valueChanged.connect(lambda v: self.SetSetting('search_paths_depth', v))
		overrideLayout.addWidget(self._depthSpinBox)

		overrideLayout.addSpacing(32)

		self._dontDiveCheckBox = QCheckBox("Don't Dive After Match", overrideWidget)
		self._dontDiveCheckBox.setChecked(self.GetSetting('search_paths_dont_dive_after_match'))
		self._dontDiveCheckBox.setToolTip('Stop descending into subfolders once a match is found in a search path')
		self._dontDiveCheckBox.toggled.connect(lambda v: self.SetSetting('search_paths_dont_dive_after_match', v))
		overrideLayout.addWidget(self._dontDiveCheckBox)
		overrideLayout.addStretch()

		self._searchOptionsStack.addWidget(overrideWidget)

		searchOptionsRowLayout.addWidget(self._searchOptionsStack)
		searchOptionsRowLayout.addStretch()

		layout.addWidget(searchOptionsRow)

		self._updateSearchOptionsDisplay()
		qavmSettings.settingChanged.connect(self._onGlobalSettingChangedForOptions)
		self.searchPathsWidget.destroyed.connect(partial(_DisconnectSafely, qavmSettings.settingChanged, self._onGlobalSettingChangedForOptions))

		return [('Common', widget)]
	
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
		self.SetSetting('search_paths', [self.searchPathsWidget.item(i).text() for i in range(self.searchPathsWidget.count())])
		self._updateSearchPathsEvaluatedWidget()

	def _updateSearchPathsEvaluatedWidget(self):
		evaluatedPaths: list[str] = [str(p) for p in self.GetEvaluatedSearchPaths()]
		self.searchPathsEvaluated.setPlainText('\n'.join(evaluatedPaths))

	def _includeGlobalSearchPathsChanged(self, state: Qt.CheckState):
		""" Updates the search paths setting when the include global checkbox is changed. """
		self.SetSetting('include_global_search_paths', state == Qt.CheckState.Checked.value)
		self._updateSearchPathsEvaluatedWidget()

	def _searchOptionsOverrideChanged(self, checked: bool):
		self.SetSetting('search_paths_options_override', checked)
		self._updateSearchOptionsDisplay()

	def _updateSearchOptionsDisplay(self):
		""" Updates the search options block based on the override checkbox. """
		if self.GetSetting('search_paths_options_override'):
			self._searchOptionsStack.setCurrentIndex(1)
		else:
			qavmSettings = QApplication.instance().GetSettingsManager().GetQAVMSettings()
			depth = qavmSettings.GetGlobalSearchPathsDepth()
			dontDive = qavmSettings.GetGlobalSearchPathsDontDiveAfterMatch()
			self._inheritLabel.setText(
				f"<i>[Using QAVM settings]</i> Search depth = {depth} | "
				f"Don't dive after match = {dontDive}"
			)
			self._searchOptionsStack.setCurrentIndex(0)

	def _onGlobalSettingChangedForOptions(self, settingName: str, newValue: object):
		""" Updates the inherit label when global search options change. """
		if settingName in ('search_paths_global_depth', 'search_paths_global_dont_dive_after_match'):
			self._updateSearchOptionsDisplay()

	def GetEvaluatedSearchPaths(self) -> list[Path]:
		""" Returns the evaluated search paths, which are a combination of global and software-specific search paths. """
		searchPathsGlobal = []
		if self.GetSetting('include_global_search_paths'):
			searchPathsGlobal = QApplication.instance().GetSettingsManager().GetQAVMSettings().GetGlobalSearchPaths()
		return [Path(p).resolve().absolute() for p in set(searchPathsGlobal + self.GetSetting('search_paths'))]
	
	def GetEvaluatedSearchDepth(self) -> int:
		if self.GetSetting('search_paths_options_override'):
			return self.GetSetting('search_paths_depth')
		else:
			return QApplication.instance().GetSettingsManager().GetQAVMSettings().GetGlobalSearchPathsDepth()
		
	def GetEvaluatedDontDiveAfterMatch(self) -> bool:
		if self.GetSetting('search_paths_options_override'):
			return self.GetSetting('search_paths_dont_dive_after_match')
		else:
			return QApplication.instance().GetSettingsManager().GetQAVMSettings().GetGlobalSearchPathsDontDiveAfterMatch()


##############################################################################
########################### QAVM Plugin: Software ############################
##############################################################################

class QIConfigTargetType(enum.Enum):
	""" Enum for the target type of the qualifier identification config. """
	FILE = 1
	DIR = 2
	ALL = FILE | DIR

# TODO: add regex-like behavior
class QualifierIdentificationConfig(object):
	def __init__(self,
			  targetType: QIConfigTargetType = QIConfigTargetType.DIR,
			  requiredFileList: list[str | list[str]] = [],
			  requiredDirList: list[str | list[str]] = [],
			  negativeFileList: list[str] = [],
			  negativeDirList: list[str] = [],
			  fileContentsList: list[tuple[str, bool, int]] = []):
		"""
		QualifierIdentificationConfig is used to define the identification mask for the qualifier.
		- targetType: QIConfigTargetType, defines the type of the target (file, dir or both)
		# arguments below are only if targetType is QIConfigTargetType.DIR is included
		- requiredFileList: list of files that MUST be present in the directory
		- requiredDirList: list of directories that MUST be present in the directory
		- negativeFileList: list of files that MUST NOT be present in the directory
		- negativeDirList: list of directories that MUST NOT be present in the directory
		- fileContentsList: list of files to be read from the disk, each item is a tuple: (filename, isBinary, lengthLimit)

		The required can contain list entries, which will be treated as OR condition.
		For example, the following requiredFileList: ['file1.txt', ['file2.txt', 'file3.txt']]
		will match both ['file1.txt', 'file2.txt'] and ['file1.txt', 'file3.txt']
		"""
		self.targetType: QIConfigTargetType = targetType  # type of the target (file, dir or both)
		self.requiredFileList = requiredFileList or []  # list of files that MUST be present
		self.requiredDirList = requiredDirList or []  # list of directories that MUST be present
		self.negativeFileList = negativeFileList or []  # list of files that MUST NOT be present
		self.negativeDirList = negativeDirList or []  # list of directories that MUST NOT be present

		self.fileContentsList = fileContentsList or []  # list of files to be read from the disk: tuples: (filename, isBinary, lengthLimit)

	def SetTargetType(self, targetType: QIConfigTargetType):
		self.targetType = targetType
	def SetRequiredFileList(self, fileList: list[str | list[str]]):
		self.requiredFileList = fileList
	def SetRequiredDirList(self, dirList: list[str | list[str]]):
		self.requiredDirList = dirList
	def SetNegativeFileList(self, fileList: list[str]):
		self.negativeFileList = fileList
	def SetNegativeDirList(self, dirList: list[str]):
		self.negativeDirList = dirList
	def SetFileContentsList(self, fileContentsList: list[tuple[str, bool, int]]):
		self.fileContentsList = fileContentsList
	
	def GetTargetType(self) -> QIConfigTargetType:
		return self.targetType
	def GetRequiredFileList(self) -> list[str | list[str]]:
		return self.requiredFileList
	def GetRequiredDirList(self) -> list[str | list[str]]:
		return self.requiredDirList
	def GetNegativeFileList(self) -> list[str]:
		return self.negativeFileList
	def GetNegativeDirList(self) -> list[str]:
		return self.negativeDirList
	def GetFileContentsList(self) -> list[tuple[str, bool, int]]:
		return self.fileContentsList
	
	def IdentificationMaskPasses(self, path: Path) -> bool:
		""" Checks if the path matches the identification mask. """
		if (self.targetType.value & QIConfigTargetType.FILE.value) == QIConfigTargetType.FILE.value:
			if path.is_file():
				return True
		
		if (self.targetType.value & QIConfigTargetType.DIR.value) == QIConfigTargetType.DIR.value:
			for file in self.requiredFileList:
				if isinstance(file, list):
					if not any((path / f).is_file() for f in file):
						return False
				elif not (path / file).is_file():
					return False
			
			for folder in self.requiredDirList:
				if isinstance(folder, list):
					if not any((path / f).is_dir() for f in folder):
						return False
				elif not (path / folder).is_dir():
					return False
			
			for file in self.negativeFileList:
				if (path / file).is_file():
					return False
			
			for folder in self.negativeDirList:
				if (path / folder).is_dir():
					return False
				
			return True
		
		return False
	
	def GetFileContents(self, dirPath: Path) -> dict[str, str | bytes]:
		""" Reads the files from the disk and returns their contents as a dictionary. """
		fileContents = dict()
		for file, isBinary, lengthLimit in self.fileContentsList:
			try:
				with open(dirPath / file, 'rb' if isBinary else 'r') as f:
					fileContents[file] = f.read(lengthLimit if lengthLimit else -1)
			except Exception as e:
				# logger.warning(f'Failed to read file "{dirPath/file}": {e}')
				pass
		return fileContents

class BaseQualifier(object):
	""" Base class for software qualifiers. Qualifier is used to identify the software (e.g. based on the directory contents)

	Threading: QAVM scans the software on a background (non-GUI) thread. `ProcessSearchPaths`, `GetIdentificationConfig`
	and `Identify` are called from that thread, so they must not create or touch any GUI objects (QWidget, QPixmap,
	QIcon, message boxes, ...) and should only read settings. Shared caches must be guarded by locks. """
	def __init__(self):
		pass

	def ProcessSearchPaths(self, searchPaths: list[str]) -> list[str]:
		""" Search paths list can be modified here (e.g. if some regex adjustments are needed based on searchPaths themselves or some default source paths are to be added). """
		return searchPaths
	
	# TODO: Add support for subfolder file list
	def GetIdentificationConfig(self) -> QualifierIdentificationConfig:
		""" Sets the identification mask for the qualifier."""
		return QualifierIdentificationConfig()

	def Identify(self, currentPath: Path, fileContents: dict[str, str | bytes]) -> bool:
		return True

class BaseDescriptor(QObject):
	""" Base class for software descriptors. Descriptor is used to represent the software among other plugin parts, such as TileBuilder, TableBuilder, ContextMenu, etc.

	Threading: descriptors are constructed on a background (non-GUI) thread while QAVM scans the software, and are
	moved to the GUI thread afterwards. Hence `__init__` must not create or touch any GUI objects (QWidget, QPixmap,
	QIcon, message boxes, ...; QImage is fine) and should only read settings. Shared caches must be guarded by locks.
	On the other hand, `__init__` is the right place for expensive non-GUI work (parsing files, running tools,
	extracting icons to files, ...): table/tile builders run on the GUI thread and should stay cheap. """
	updated_old = pyqtSignal()  # this is deprecated, DONT REMOVE: keep until overhaul is done
	descDataUpdated = pyqtSignal()  # data in the corresponding BaseDescriptorData has changed

	# TODO: rename dirPath to path, as now it also can be a file
	def __init__(self, dirPath: Path, settings: SoftwareBaseSettings, fileContents: dict[str, str | bytes]):
		super().__init__()
		self.UID: str = utils.GetHashString(str(dirPath))  # TODO: add here link to plugin and software ID (as the same descriptor can be used in different plugins)
		self.dirPath: Path = dirPath
		self.dirType: str = self._retrieveDirType()  # '' - normal dir, 's' - symlink, 'j' - junction
		self.settings: SoftwareBaseSettings = settings
		
		# # Descriptor data is loaded from the disk and can be used as a persistent storage for the descriptor.
		# # The data is expected to be organized as a dictionary of the following structure:
		# # {
		# #   '__qavm__': {
		# # 		'qavm_key_1': 'qavm_data_1',
		# # 		...
		# # 	},
		# #   'software_handler_1': {
		# # 		'swh1_key_1': 'swh1_data_1',
		# # 		...
		# # 	},
		# #   'software_handler_2': {
		# # 		'swh2_key_1': 'swh2_data_1',
		# # 		...
		# #   ...
		# # }
		# self.descData: dict[str, Any] = {'qavm': {}}  # TODO: should this be a BaseDescriptorData class instead?

	def GetUID(self) -> str:
		""" Returns a unique identifier for the descriptor. """
		return self.UID
	
	# def AttachDescriptorData(self, data: dict[str, Any]) -> None:
	# 	""" Attaches desc data. More info about desc data is in the class docstring. """
	# 	if not isinstance(data, dict):
	# 		return
	# 	self.descData = data

	def __hash__(self) -> int:
		return hash(self.GetUID())

	def __str__(self):
		return 'BaseDescriptor'
	
	def __repr__(self):
		return self.__str__()
	
	def _retrieveDirType(self) -> str:  # TODO: make it enum (or is it even needed?)
		dirType = ''
		if utils.IsPathSymlinkD(self.dirPath):
			dirType = 'S'
		elif utils.PlatformWindows() and utils.IsPathJunction(self.dirPath):
			dirType = 'J'
		return dirType
	
class BaseTag(object):
	def GetUID(self) -> str:
		return ''

	def GetName(self) -> str:
		return ''
	
	def GetColor(self) -> str:
		return ''

	def IsApplicableInContext(self, pluginID: str, softwareID: str, viewUID: str) -> bool:
		""" Returns True if the tag is applicable in the given plugin/software/view context. An empty scope list means global (always applicable). """
		return True
	
class BaseDescriptorData(object):
	def GetTags(self) -> list[BaseTag]:
		""" Returns all tags associated with the descriptor. """
		return []
	def GetTagsScoped(self, pluginID: str, softwareID: str, viewUID: str) -> list[BaseTag]:
		""" Returns tags applicable for the given plugin/software/view context. """
		return []
	def GetNoteSmall(self) -> str:
		return ''
	def GetNoteDetail(self) -> str:
		return ''

class DescriptonrDataAccessor(object):
	def GetDescriptorData(self, desc: BaseDescriptor) -> BaseDescriptorData:
		""" Returns the descriptor data for the given descriptor. """
		return BaseDescriptorData()
	
class BaseBuilder(QWidget):
	def __init__(self, settings: SoftwareBaseSettings, descDataAccessor: DescriptonrDataAccessor):
		super().__init__()
		self.settings: SoftwareBaseSettings = settings
		self.descDataAccessor: DescriptonrDataAccessor = descDataAccessor
		self.themeData: dict[str, str | None] | None = GetThemeData()

	def GetName(self) -> str:
		return self.__class__.__name__
	
	def GetSupportedDescriptorTypes(self, descriptorTypes: list[str]) -> list[str]:
		""" Returns a list of descriptor types supported by this builder. """
		return descriptorTypes
	
	def ProcessDescriptors(self, descriptorType: str, descriptors: list[BaseDescriptor]) -> list[BaseDescriptor]:
		""" Prepares a list of descriptors for further elements creation. """
		return descriptors
	
	def GetContextMenu(self, desc: BaseDescriptor, modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> Optional[QMenu]:
		""" Is called when the context menu is requested for a certain descriptor.

		`modifiers` carries the keyboard modifiers (Shift/Ctrl/Alt/Meta) held at the moment the menu is
		built. When the user changes modifiers while the menu is open, QAVM prefers to refresh it in place
		via `UpdateContextMenu` (to avoid the menu flashing); it only falls back to calling this method again
		when in-place updating is not available. """
		return None

	def UpdateContextMenu(self, menu: QMenu, desc: BaseDescriptor, modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> tuple[Optional[QMenu], bool]:
		""" Is called instead of `GetContextMenu` when the user changes the keyboard modifiers while the
		context menu is already shown.

		Implementations should rebuild the *existing* `menu` in place (e.g. `menu.clear()` followed by
		re-adding the appropriate actions for `modifiers`) and return it. Reusing the same menu object lets
		QAVM refresh the entries without closing and reopening the menu, which would otherwise make it flash
		and drop the currently highlighted entry.

		Return None (the default) if in-place updating is not supported: QAVM then falls back to closing the
		menu and rebuilding it from scratch via `GetContextMenu`.
		
		The second return value indicates whether the menu was updated in place (True) or not (False). """
		return None, False

class BaseTileBuilder(BaseBuilder):
	def CreateTileWidget(self, descriptor: BaseDescriptor, parent) -> QWidget:
		""" Creates a tile widget for the descriptor. """
		return QLabel(str(descriptor.dirPath), parent)

class TableColumnKey:
	""" Standard semantic column keys (see TableColumnInfo.key). Columns with the same key are merged into one column
	when tables of several softwares are shown as one joint table, so use these for the common columns. """
	ICON = 'icon'
	NAME = 'name'  # e.g. the folder name
	VERSION = 'version'
	DATE_INSTALLED = 'date_installed'
	DATE_CREATED = 'date_created'
	TAGS = 'tags'
	NOTES = 'notes'
	PATH = 'path'

	# The title of a merged column whose tables title it differently (e.g. 'Note' / 'Notes')
	TITLES: dict[str, str] = {
		ICON: '', NAME: 'Folder name', VERSION: 'Version', DATE_INSTALLED: 'Installed date',
		DATE_CREATED: 'Created date', TAGS: 'Tags', NOTES: 'Notes', PATH: 'Path',
	}

def GetTableColumnKey(info: 'TableColumnInfo') -> str:
	""" The column's semantic key: its explicit key, or its normalized title ('Installed date' -> 'installed_date'). """
	key: str = getattr(info, 'key', '') or ''
	return key or '_'.join(str(info.title).strip().lower().split())

class TableColumnInfo(object):
	def __init__(self,
			  title: str,
			  cellDataGetter = lambda desc: str(desc.dirPath),
			  tooltip: str = '',
			  minWidth: int = 0,
			  defaultWidth: int = 0,
			  isResizable: bool = True,
			  getFilterTargets: Optional[Callable[[BaseDescriptor], list]] = None,
			  key: str = '',
			  ):
		"""
		- getFilterTargets: optional callback `getFilterTargets(desc) -> list` returning the filter targets
		  this descriptor contributes for this column. Each target is either a plain string or a QWidget
		  (e.g. a colorful tag bubble) exposing a `GetFilterKey() -> str` method that provides a stable
		  identity used for de-duplication and compliance checks (for string targets the string itself is
		  the key). A descriptor stays visible under an active filter when any of its target keys is
		  selected. When the callback is None the column is not filterable (the default).
		- key: the semantic identity of the column (see TableColumnKey). When tables of several softwares are shown
		  as one joint table, columns with the same key become one column. Defaults to the normalized title.
		  (Plugins supporting older QAVM versions can set the `key` attribute after construction instead.)
		"""
		self.title = title
		self.cellDataGetter = cellDataGetter
		self.tooltip = tooltip
		self.minWidth = minWidth
		self.defaultWidth = defaultWidth
		self.isResizable = isResizable
		self.getFilterTargets = getFilterTargets  # None -> column not filterable
		self.key: str = key

class BaseTableBuilder(BaseBuilder):
	def GetItemDelegateClass(self) -> QStyledItemDelegate.__class__:
		return QStyledItemDelegate
	
	def GetTableColumnInfo(self) -> list[TableColumnInfo]:
		return []
	
	def CellDataGetterDefault_Tags(self, desc: BaseDescriptor, pluginID: str, softwareID: str, viewUID: str) -> TagBubblesFlowWidget:
		tags = self.descDataAccessor.GetDescriptorData(desc).GetTags()  # show all assigned tags regardless of scope
		return TagBubblesFlowWidget(tags, self.GetRowMaximumHeight(), descriptor=desc,
									pluginID=pluginID, softwareID=softwareID, viewUID=viewUID)
	
	def CellDataGetterDefault_Notes(self, desc: BaseDescriptor) -> DescNotesWidget:
		descData = self.descDataAccessor.GetDescriptorData(desc)
		return DescNotesWidget(descData.GetNoteSmall(), descData.GetNoteDetail(), persistentTooltip=True)

	def CellDataGetterDefault_Path(self, desc: BaseDescriptor) -> PathTooltipWidget:
		""" Default `cellDataGetter` for a path column: shows the descriptor's path and, on hover, a
		tooltip with the full path (see PathTooltipWidget). """
		return PathTooltipWidget(desc.dirPath)

	def GetRowMaximumHeight(self) -> int:
		""" Returns the maximum height (in pixels) a table row may grow to when a cell hosts a
		variable-height widget (e.g. wrapping tag bubbles). Content exceeding this is collapsed/clipped. """
		return 96

	def FilterTargetsGetterDefault_Tags(self, desc: BaseDescriptor, pluginID: str, softwareID: str, viewUID: str) -> list:
		""" Default `getFilterTargets` implementation for a tags column: returns a colored bubble per
		scoped tag (keyed by tag UID), or a single 'No tags' string target when the descriptor has none. """
		tags = self.descDataAccessor.GetDescriptorData(desc).GetTagsScoped(pluginID, softwareID, viewUID)
		if not tags:
			return ['No tags']
		return [TagFilterBubble(t.GetUID(), t.GetName(), QColor(t.GetColor()) if t.GetColor() else None) for t in tags]

	# TODO: change key from int to enum. Currently 0 - LMB, 1 - RMB, 2 - MMB
	def HandleClick(self, desc: BaseDescriptor, row: int, col: int, isDouble: bool, key: int, modifiers: Qt.KeyboardModifier):
		pass

class BaseCustomView(QWidget):
	# TODO: add function GetIcon() to return an icon for the view and sygnal changeIcon to request icon change
	def __init__(self, settings: SoftwareBaseSettings, parent=None):
		super().__init__(parent)
		self.settings: SoftwareBaseSettings = settings
		
	def GetName(self) -> str:
		return self.__class__.__name__

class BaseMenuItem(QObject):
	def __init__(self, settings: SoftwareBaseSettings):
		super().__init__()
		self.settings: SoftwareBaseSettings = settings

	def GetMenu(self, parent) -> Optional[QMenu | QAction]:
		""" Returns a QMenu or QAction object to be added to the main menu. QActions are not supported on MacOS. """
		return None
	
class BaseSoftwareInterface(object):
	def __init__(self, pluginID: str, softwareID: str, settings: SoftwareBaseSettings):
		self.pluginID = pluginID
		self.softwareID = softwareID
		self.settings: SoftwareBaseSettings = settings

	def GetPluginID(self) -> str:
		return self.pluginID
	
	def GetSoftwareID(self) -> str:
		return self.softwareID
	
##############################################################################
##############################################################################
##############################################################################

def GetQAVMSoftwareInterfaces() -> list[BaseSoftwareInterface]:
	qtApp: QCoreApplication | None = QApplication.instance()
	if qtApp is None or type(qtApp).__name__ != 'QAVMApp' or not hasattr(qtApp, 'GetSoftwareInterfaces'):
		# logger.error("Couldn't get QAVM plugins software interfaces")
		return []
	return qtApp.GetSoftwareInterfaces()

def GetQAVMSoftwareInterface(pluginID: str, softwareID: str) -> Optional[BaseSoftwareInterface]:
	interfaces = GetQAVMSoftwareInterfaces()
	for interface in interfaces:
		if interface.GetPluginID() == pluginID and interface.GetSoftwareID() == softwareID:
			return interface
	return None

def CheckQAVMSoftwareInterface(interface: BaseSoftwareInterface, attrName: str, attrType: type | None = None) -> bool:
	if not isinstance(interface, BaseSoftwareInterface):
		return False
	if not hasattr(interface, attrName):
		return False
	if attrType is not None and not isinstance(getattr(interface, attrName), attrType):
		return False
	return True

def GetQAVMCurrentWorkspaceId() -> Optional[str]:
	""" Prefer GetQAVMCurrentWorkspaceSoftwareUIDs()/IsQAVMSoftwareInCurrentWorkspace(): checking for specific
	workspace IDs doesn't work for workspaces composed by the user. """
	qtApp: QCoreApplication | None = QApplication.instance()
	if qtApp is None or type(qtApp).__name__ != 'QAVMApp' or not hasattr(qtApp, 'GetWorkspace'):
		# logger.error("Couldn't get QAVM current workspace ID")
		return None
	return qtApp.GetWorkspace().GetID()

def GetQAVMCurrentWorkspaceSoftwareUIDs() -> set[str]:
	""" Returns the softwares shown in the current workspace (i.e. having views or menu items in it), as a set of
	'<pluginID>#<softwareID>' strings. Empty set outside of QAVM. """
	qtApp: QCoreApplication | None = QApplication.instance()
	if qtApp is None or type(qtApp).__name__ != 'QAVMApp' or not hasattr(qtApp, 'GetWorkspace'):
		return set()
	workspace = qtApp.GetWorkspace()
	if workspace is None or not hasattr(workspace, 'GetSourceSoftwareHandlers'):
		return set()
	swHandlers, _ = workspace.GetSourceSoftwareHandlers()
	return {f'{swHandler.pluginID}#{swHandler.GetID()}' for swHandler in swHandlers}

def IsQAVMSoftwareInCurrentWorkspace(pluginID: str, softwareID: str) -> bool:
	""" Whether the given software is shown in the current workspace (see GetQAVMCurrentWorkspaceSoftwareUIDs). """
	return f'{pluginID}#{softwareID}' in GetQAVMCurrentWorkspaceSoftwareUIDs()
def _GetQAVMApp():
	qtApp: QCoreApplication | None = QApplication.instance()
	if qtApp is None or type(qtApp).__name__ != 'QAVMApp':
		return None
	return qtApp

def GetQAVMLoadedDescriptors(softwareUID: str | None = None) -> list[BaseDescriptor]:
	""" The descriptors QAVM has currently loaded (never triggers a scan): of all softwares, or of the given one
	('<pluginID>#<softwareID>'). Only the softwares of the current workspace and their 'software_interface_dependencies'
	are scanned. The descriptor objects are replaced by new ones on every rescan, so don't keep them. GUI thread only. """
	qtApp = _GetQAVMApp()
	if qtApp is None:
		return []
	if softwareUID is None:
		return qtApp.GetAllSoftwareDescriptors()
	swHandler = qtApp.GetPluginManager().GetSoftwareHandler(softwareUID)
	if swHandler is None:
		return []
	return [desc for descs in qtApp.GetLoadedSoftwareDescriptors(swHandler).values() for desc in descs]

def GetQAVMDescriptorSoftwareUID(desc: BaseDescriptor) -> str:
	""" '<pluginID>#<softwareID>' of the software a loaded descriptor belongs to ('' if it isn't loaded). """
	qtApp = _GetQAVMApp()
	swHandler = qtApp.GetSoftwareHandlerOfDescriptor(desc) if qtApp is not None else None
	return f'{swHandler.pluginID}#{swHandler.GetID()}' if swHandler is not None else ''

class PickSource(object):
	""" A tab of the descriptor picker: a table view of a software.
	- softwareUID: '<pluginID>#<softwareID>'
	- viewUID: the table view to show ('<pluginID>#<softwareID>#views/table/<id>'); '' = the software's first table view
	- accept(desc) -> None if the descriptor can be picked, otherwise the reason why not (such rows are hidden unless
	  the user chooses to show them, and can't be picked)
	- title: the tab title ('' = the software's name) """
	def __init__(self, softwareUID: str, viewUID: str = '', accept: Optional[Callable[[BaseDescriptor], Optional[str]]] = None, title: str = ''):
		self.softwareUID: str = softwareUID
		self.viewUID: str = viewUID
		self.accept: Optional[Callable[[BaseDescriptor], Optional[str]]] = accept
		self.title: str = title

class PickExtraTab(object):
	""" A plugin provided tab of the descriptor picker. createWidget(parent) returns a QWidget with a signal
	`picked(object)`; whatever it emits is returned as PickResult.value. """
	def __init__(self, title: str, createWidget: Callable[[QWidget], QWidget]):
		self.title: str = title
		self.createWidget: Callable[[QWidget], QWidget] = createWidget

class PickResult(object):
	""" What the user picked: a descriptor (desc, softwareUID, viewUID) or the value of an extra tab (value, tabTitle). """
	def __init__(self, desc: Optional[BaseDescriptor] = None, softwareUID: str = '', viewUID: str = '', value: Any = None, tabTitle: str = ''):
		self.desc: Optional[BaseDescriptor] = desc
		self.softwareUID: str = softwareUID
		self.viewUID: str = viewUID
		self.value: Any = value
		self.tabTitle: str = tabTitle

def PickQAVMDescriptor(title: str, sources: list[PickSource], parent: QWidget | None = None, extraTabs: list[PickExtraTab] | None = None,
					   message: str = '') -> Optional[PickResult]:
	""" Lets the user pick a descriptor in the real QAVM tables of the given softwares (same columns, sorting, tags as
	in the workspace), or something from the extra tabs. Returns None if cancelled. Modal, GUI thread only. """
	if _GetQAVMApp() is None:
		return None
	from qavm.window_descriptor_picker import DescriptorPickerDialog  # core module (imported lazily: no import cycle)
	dialog = DescriptorPickerDialog(title, sources, extraTabs or [], message, parent)
	return dialog.Pick()
