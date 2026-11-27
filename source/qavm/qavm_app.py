import argparse, gc
from typing import List, Type, Any, Callable, cast
from pathlib import Path

from qavm.manager_plugin import PluginManager, SoftwareHandler, QAVMWorkspace, QAVMPlugin
from qavm.manager_workspaces import WorkspaceManager, Workspace
from qavm.manager_settings import SettingsManager, QAVMGlobalSettings
from qavm.manager_dialogs import DialogsManager
from qavm.manager_descriptor_data import DescriptorDataManager
from qavm.manager_tags import TagsManager
from qavm.manager_migration import MigrationManager
from qavm.manager_update import UpdateManager, UpdateReport
from qavm.manager_scan import ScanController, ScanJob, BuildScanJobs, RunScanJobs
from qavm.window_update import UpdateAvailableDialog

import qavm.qavmapi.utils as utils  # TODO: rename to qutils
import qavm.qavmapi.gui as gui_utils
from qavm.qavmapi import (
	BaseDescriptor, QualifierIdentificationConfig, BaseQualifier, SoftwareBaseSettings,
	BaseSoftwareInterface,
)
from qavm.utils_plugin_package import VerifyPlugin

from PyQt6.QtCore import (
	Qt, QEvent, QCoreApplication,
)
from PyQt6.QtGui import (
    QIcon, 
)
from PyQt6.QtWidgets import (
	QApplication, QWidget, QMessageBox, QProxyStyle, QStyle
)

import qavm.logs as logs
logger = logs.logger

# TODO: is this the correct way of handling it?
# Workaround: On Python interpreter shutdown some threading module globals
# may become `None`, causing `_DeleteDummyThreadOnDel.__del__` to raise
# "TypeError: 'NoneType' object does not support the context manager protocol".
# Patch the destructor at import time to silently ignore that TypeError.
try:
	import threading

	_cls = getattr(threading, '_DeleteDummyThreadOnDel', None)
	if _cls is not None:
		_orig_del = getattr(_cls, '__del__', None)
		if _orig_del is not None:
			_callable_orig = cast(Callable[[Any], Any], _orig_del)

			def _safe__del(self):
				try:
					_callable_orig(self)
				except TypeError:
					# Happens during interpreter shutdown when module globals
					# are set to None; safe to ignore.
					pass

			_cls.__del__ = _safe__del
except Exception:
	# If anything goes wrong, don't prevent the application from starting.
	pass

class FastSubmenuStyle(QProxyStyle):
	def __init__(self, base_style, delay_ms: int = 20):
		super().__init__(base_style)
		self.delay_ms = delay_ms

	def styleHint(self, hint, option=None, widget=None, returnData=None):
		if hint == QStyle.StyleHint.SH_Menu_SubMenuPopupDelay:
			return self.delay_ms

		return super().styleHint(hint, option, widget, returnData)

# Extensive PyQt tutorial: https://realpython.com/python-menus-toolbars/#building-context-or-pop-up-menus-in-pyqt
class QAVMApp(QApplication):
	def __init__(self, argv: List[str], args: argparse.Namespace) -> None:
		super().__init__(argv)
		
		self.setApplicationName('QAVM')
		self.setOrganizationName('wi1k.in.prod')
		self.setOrganizationDomain('wi1k.in')
		
		self.iconApp: QIcon = QIcon(str(Path('res/qavm_icon.png').resolve()))
		self.setWindowIcon(self.iconApp)

		# Apply FastSubmenuStyle to reduce submenu popup delay (make submenus show faster)
		try:
			self.setStyle(FastSubmenuStyle(self.style(), delay_ms=0))
		except Exception as e:
			logger.warning(f'Failed to apply FastSubmenuStyle: {e}')

		self.installEventFilter(self)

		self.pluginsFolderPaths: set[Path] = {utils.GetDefaultPluginsFolderPath()}
		self.pluginPaths: set[Path] = set()  # Paths to individual plugins
		self.builtinPluginPaths: set[Path] = set()  # Paths to built-in plugins (i.e. unpacked plugins)
		self.softwareDescriptors: dict[SoftwareHandler, dict[str, list[BaseDescriptor]]] = dict()
		self.defaultGlobalSearchPaths: list[str] = list()

		self.processArgs(args)

		logger.info(f'Plugins folder paths: {[str(p) for p in self.pluginsFolderPaths]}')
		logger.info(f'Extra individial plugin paths: {[str(p) for p in self.pluginPaths]}')
		logger.info(f'Default global search paths: {self.defaultGlobalSearchPaths}')
		
		self.dialogsManager: DialogsManager = DialogsManager()

		# Detect/handle data migration BEFORE any versioned data folder is written to.
		self.migrationManager: MigrationManager = MigrationManager()
		self.migrationManager.CheckAndPrompt()

		self.settingsManager: SettingsManager = SettingsManager(utils.GetPrefsFolderPath(), self.defaultGlobalSearchPaths)
		self.settingsManager.LoadQAVMSettings()
		self.qavmSettings: QAVMGlobalSettings = self.settingsManager.GetQAVMSettings()

		if not args.ignoreBuiltinPlugins:
			self._verifyBuiltinPlugins(args)

		self.pluginManager: PluginManager = PluginManager(self.builtinPluginPaths, self.pluginPaths, self.GetPluginsFolderPaths())
		# TODO: try/except here?
		self.pluginManager.LoadPlugins(args.ignoreCustomPluginsSetting or self.qavmSettings.GetCustomPluginsAllowed())

		# Ensure each loaded plugin's versioned data folder exists (with silent patch-copy carry-over).
		for plugin in self.pluginManager.GetPlugins():
			self.migrationManager.EnsurePluginData(plugin.GetUID(), plugin.GetVersionStr())

		# Settings of all softwares are loaded up front (cheap); only the scan is scoped to the workspace.
		self.settingsManager.LoadAllSoftwareSettings(self.pluginManager)

		self.descDataManager: DescriptorDataManager = DescriptorDataManager(utils.GetQAVMDescriptorDataFilepath())
		self.descDataManager.LoadData()

		self.tagsManager: TagsManager = TagsManager(utils.GetQAVMTagsDataFilepath(), self.descDataManager)
		self.tagsManager.LoadTags()

		gui_utils.SetTheme(self.settingsManager.GetQAVMSettings().GetAppTheme())  # TODO: move this to the QAVMGlobalSettings class?

		self.updateManager: UpdateManager = UpdateManager(self.pluginManager, self.qavmSettings, self)
		self.updateManager.showUpdatePopup.connect(self._onShowUpdatePopup)
		self.updateManager.noUpdatesFound.connect(self._onUpdateCheckNoUpdates)
		self.updateManager.checkFailed.connect(self._onUpdateCheckFailed)

		self.scanController: ScanController = ScanController(self)
		self.aboutToQuit.connect(self._onAboutToQuit)

		# Templates (from plugins) + user workspaces; also migrates the workspace settings of older versions
		self.workspaceManager: WorkspaceManager = WorkspaceManager(self.pluginManager, self.qavmSettings, utils.GetQAVMWorkspacesDataFilepath())
		self.workspace: Workspace = self.workspaceManager.Resolve(self.qavmSettings.GetWorkspaceLastUID()) or Workspace()

		if self.workspace.IsEmpty():
			self.dialogsManager.GetPluginSelectionWindow().show()
		else:
			self.dialogsManager.ShowWorkspace(self.workspace)

		self.updateManager.CheckNow()  # background auto-check, gated by the configured interval

	def GetPluginManager(self) -> PluginManager:
		return self.pluginManager
	
	def GetSettingsManager(self) -> SettingsManager:
		return self.settingsManager
	
	def GetDialogsManager(self) -> DialogsManager:
		return self.dialogsManager

	def GetUpdateManager(self) -> UpdateManager:
		return self.updateManager

	def _onShowUpdatePopup(self, report: UpdateReport) -> None:
		parent: QWidget | None = self.activeWindow()
		dialog = UpdateAvailableDialog(report, self.qavmSettings, parent)
		dialog.exec()

	def _onUpdateCheckNoUpdates(self) -> None:
		QMessageBox.information(self.activeWindow(), 'QAVM - Updates', 'QAVM and all plugins are up to date.')

	def _onUpdateCheckFailed(self, error: str) -> None:
		QMessageBox.warning(self.activeWindow(), 'QAVM - Update check failed', error)
	
	def GetDescriptorDataManager(self) -> DescriptorDataManager:
		return self.descDataManager
	
	def GetTagsManager(self) -> TagsManager:
		return self.tagsManager
	
	def GetWorkspaceManager(self) -> WorkspaceManager:
		return self.workspaceManager

	def GetWorkspace(self) -> Workspace:
		return self.workspace
	
	def SetWorkspace(self, workspace: Workspace) -> None:
		self.workspace = workspace
	
	def GetPluginsFolderPaths(self) -> list[Path]:
		""" Returns a list of paths to the plugins folders (i.e. folder, containing plugin folders). """
		return list(self.pluginsFolderPaths)
	
	def GetPluginPaths(self) -> list[Path]:
		""" Returns a set of paths to individual plugins (i.e. a folder, containing the plugin). """
		return list(self.pluginPaths)
	
	def GetSoftwareInterfaces(self) -> list[BaseSoftwareInterface]:
		interfaces: list[BaseSoftwareInterface] = list()
		for (pluginID, softwareID, softwareHandler) in self.GetPluginManager().GetSoftwareHandlers():
			if interface := softwareHandler.GetInterface():
				interfaces.append(interface)
		return interfaces
	
	def GetSoftwareDescriptors(self, swHandler: SoftwareHandler) -> dict[str, list[BaseDescriptor]]:
		if swDescriptors := self.softwareDescriptors.get(swHandler, dict()):
			return swDescriptors
		self.LoadSoftwareDescriptors(swHandler)
		return self.softwareDescriptors[swHandler]
	
	def GetAllSoftwareDescriptors(self) -> list[BaseDescriptor]:
		""" Returns a flat list of all currently loaded descriptors across all software handlers. """
		allDescriptors: list[BaseDescriptor] = list()
		for descsMap in self.softwareDescriptors.values():
			for descs in descsMap.values():
				allDescriptors.extend(descs)
		return allDescriptors
	
	def GetSoftwareHandlerOfDescriptor(self, desc: BaseDescriptor) -> SoftwareHandler | None:
		""" The software a loaded descriptor belongs to (None if it isn't loaded). """
		for swHandler, descsMap in self.softwareDescriptors.items():
			for descs in descsMap.values():
				if any(d is desc for d in descs):
					return swHandler
		return None

	def ResetSoftwareDescriptors(self) -> None:
		self.softwareDescriptors = dict()

	def IsSoftwareDescriptorsLoaded(self, swHandler: SoftwareHandler) -> bool:
		return swHandler in self.softwareDescriptors

	def GetLoadedSoftwareDescriptors(self, swHandler: SoftwareHandler) -> dict[str, list[BaseDescriptor]]:
		""" Returns the already loaded descriptors of the software (never triggers a scan). """
		return self.softwareDescriptors.get(swHandler, dict())

	def CommitSoftwareDescriptors(self, results: dict[SoftwareHandler, dict[str, list[BaseDescriptor]]]) -> None:
		""" Replaces the descriptors of the scanned softwares with the scan results (GUI thread only). """
		for swHandler, descsMap in results.items():
			self.softwareDescriptors[swHandler] = descsMap

	def GetScanController(self) -> ScanController:
		return self.scanController

	def StartSoftwareScan(self, swHandlers: list[SoftwareHandler]) -> bool:
		""" Starts scanning the given softwares in the background. Results are delivered via the scan controller's
		`finished` signal and must be committed with CommitSoftwareDescriptors(). Returns False if a scan is running. """
		if self.scanController.IsRunning():
			return False
		jobs: list[ScanJob] = BuildScanJobs(swHandlers, self.settingsManager)
		return self.scanController.Start(swHandlers, jobs)

	def LoadSoftwareDescriptors(self, swHandler: SoftwareHandler) -> None:
		""" Synchronous (blocking) scan + commit. Prefer StartSoftwareScan() from the GUI. """
		self.softwareDescriptors[swHandler] = self.ScanSoftware(swHandler)

	def ScanSoftware(self, swHandler: SoftwareHandler) -> dict[str, list[BaseDescriptor]]:
		""" Synchronous (blocking) scan of a single software on the calling thread. """
		jobs: list[ScanJob] = BuildScanJobs([swHandler], self.settingsManager)
		return RunScanJobs([swHandler], jobs).get(swHandler, dict())

	def _onAboutToQuit(self) -> None:
		# A running QThread must not be destroyed: stop the scan (finishes after the current descriptor).
		self.scanController.CancelAndWait()

		# Destroy the windows (and the widgets they keep alive, e.g. the view builders) while the QApplication still
		# exists. Left to the interpreter teardown, they may be destroyed after it, which crashes on exit.
		self.dialogsManager.DestroyAll()
		QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
		gc.collect()  # widgets only referenced from reference cycles
	
	def processArgs(self, args: argparse.Namespace) -> None:
		# TODO: make these args globally accessible from everywhere
		logger.info(f'QAVMApp arguments: {vars(args)}')
		
		if args.pluginsFolder:
			self.pluginsFolderPaths = {Path(args.pluginsFolder)}
		if args.extraPluginsFolder:
			self.pluginsFolderPaths.update({Path(p) for p in args.extraPluginsFolder})
		
		if args.extraPluginPath:
			self.pluginPaths.update({Path(p) for p in args.extraPluginPath})

		# self.selectedSoftwareUID = args.selectedSoftwareUID
		
		if args.defaultGlobalSearchPath:
			self.defaultGlobalSearchPaths = [p for p in args.defaultGlobalSearchPath]

	def _loadVerificationKey(self) -> bytes:
		try:
			from qavm.generated.verification_key import VERIFICATION_KEY
			return VERIFICATION_KEY.encode('utf-8')
		except Exception as e:
			logger.error(f'Failed to load verification key: {e}')
			return b''

	# TODO: refactor this giant function
	def _verifyBuiltinPlugins(self, args: argparse.Namespace) -> None:
		if utils.PlatformWindows():
			builtinPluginsPath: Path = utils.GetQAVMRootPath() / 'builtin_plugins'
		elif utils.PlatformMacOS():
			builtinPluginsPath: Path = utils.GetQAVMRootPath() / '../Resources/builtin_plugins'
		if not builtinPluginsPath.is_dir():
			logger.error(f'Builtin plugins directory does not exist: {builtinPluginsPath}')
			return
		
		# Verify the plugin signature
		publicKey: bytes = self._loadVerificationKey()
		if not publicKey:
			logger.error('Public key for plugin verification is not available')
			return

		for pluginPath in builtinPluginsPath.iterdir():
			if not pluginPath.is_dir():
				continue

			logger.info(f'Verifying plugin signature: {pluginPath}')
			pluginSignaturePath: Path = pluginPath.parent / f'{pluginPath.name}.sig'
			if not pluginSignaturePath.exists():
				logger.error(f'Plugin signature not found: {pluginSignaturePath}')
				continue

			if not VerifyPlugin(pluginPath, pluginSignaturePath, publicKey):
				logger.error(f'Plugin verification failed: {pluginPath}')
				continue

			self.builtinPluginPaths.add(pluginPath.resolve().absolute())


	def eventFilter(self, obj, event):
		if utils.IsDebug():
			from qavm.debug_qtwidget_dump import QtHTMLDump
			if event.type() == QEvent.Type.KeyPress:
				if (event.key() == Qt.Key.Key_Q and event.modifiers() == (Qt.KeyboardModifier.ControlModifier)):
					activeWindow = QApplication.activeWindow()
					if not isinstance(activeWindow, QWidget):
						print("[QtHTMLDump] No active window to dump layout from.")
						return False
					print("[QtHTMLDump] Dumping layout of the active window (", activeWindow.objectName(), ") to HTML.")
					dumper = QtHTMLDump(activeWindow)
					dumper.save_to_file("layout_snapshot.html")
					return True
		return super().eventFilter(obj, event)