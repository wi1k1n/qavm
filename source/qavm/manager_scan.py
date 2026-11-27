"""
Background software scanning.

The scan is split into three steps so that the (potentially very slow) plugin code never runs on the GUI thread:

1. Snapshot (GUI thread): `BuildScanJobs()` evaluates the per-software search options (paths, depth, ...) into
   plain `ScanJob` objects, so the worker never has to consult the (mutable) settings to know where to look.
2. Scan (worker thread): `RunScanJobs()` walks the search paths, lets the qualifiers identify the candidates and
   constructs the descriptors. Progress is reported through a callback and the scan can be cancelled.
3. Commit (GUI thread): the caller swaps the results in atomically, only once the scan succeeded.

`ScanController` drives step 2 on a QThread (same pattern as the plugin update check in manager_update.py).
"""
from __future__ import annotations

import threading, time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Type, TYPE_CHECKING

from PyQt6.QtCore import QObject, QThread, QCoreApplication, pyqtSignal

from qavm.qavmapi import BaseDescriptor, BaseQualifier, SoftwareBaseSettings, QualifierIdentificationConfig

if TYPE_CHECKING:
	from qavm.manager_plugin import SoftwareHandler

import qavm.logs as logs
logger = logs.logger

STAGE_DISCOVER = 'discover'
STAGE_CONSTRUCT = 'construct'

ProgressCallback = Callable[[str, str, int, int], None]  # (stage, text, current, total); total == 0 -> indeterminate
ScanResults = dict  # {SoftwareHandler: {descDataPath: list[BaseDescriptor]}}

class ScanCancelled(Exception):
	pass

@dataclass
class ScanJob:
	""" Everything needed to scan for one descriptor type of one software, evaluated on the GUI thread. """
	swHandler: 'SoftwareHandler'
	descDataPath: str
	qualifier: BaseQualifier
	descriptorClass: Type[BaseDescriptor]
	softwareSettings: SoftwareBaseSettings
	searchPaths: list[Path] = field(default_factory=list)
	scanDepth: int = 1
	dontDiveAfterMatch: bool = True
	title: str = ''

def BuildScanJobs(swHandlers: list['SoftwareHandler'], settingsManager) -> list[ScanJob]:
	""" Must be called on the GUI thread: reads the (evaluated) search options of each software. """
	jobs: list[ScanJob] = list()
	for swHandler in swHandlers:
		softwareSettings: SoftwareBaseSettings | None = settingsManager.GetSoftwareSettings(swHandler)
		if softwareSettings is None:
			logger.error(f'Settings of software {swHandler.pluginID}#{swHandler.GetID()} are not loaded, skipping its scan')
			continue
		searchPaths: list[Path] = softwareSettings.GetEvaluatedSearchPaths()
		scanDepth: int = softwareSettings.GetEvaluatedSearchDepth()
		dontDiveAfterMatch: bool = softwareSettings.GetEvaluatedDontDiveAfterMatch()
		descClasses: dict = swHandler.GetDescriptorClasses()
		for descDataPath, (qualifier, descClass) in descClasses.items():
			title: str = swHandler.GetName()
			if len(descClasses) > 1:
				title += f' ({descDataPath.rsplit("/", 1)[-1]})'
			jobs.append(ScanJob(swHandler, descDataPath, qualifier, descClass, softwareSettings,
								list(searchPaths), scanDepth, dontDiveAfterMatch, title))
	return jobs

def RunScanJobs(swHandlers: list['SoftwareHandler'], jobs: list[ScanJob],
				cancelEvent: Optional[threading.Event] = None,
				progressCallback: Optional[ProgressCallback] = None) -> ScanResults:
	""" Runs the scan jobs sequentially on the calling thread and returns the results.
	Raises ScanCancelled if `cancelEvent` gets set. Descriptors are moved to the GUI thread. """
	results: ScanResults = {swHandler: dict() for swHandler in swHandlers}
	for jobIdx, job in enumerate(jobs):
		prefix: str = f'[{jobIdx + 1}/{len(jobs)}] {job.title}' if len(jobs) > 1 else job.title
		descs: list[BaseDescriptor] = _runScanJob(job, prefix, cancelEvent, progressCallback)
		results.setdefault(job.swHandler, dict())[job.descDataPath] = descs
	return results

def _checkCancelled(cancelEvent: Optional[threading.Event]) -> None:
	if cancelEvent is not None and cancelEvent.is_set():
		raise ScanCancelled()

def _getDirListIgnoreError(pathDir: Path) -> list[Path]:
	try:
		return [d for d in pathDir.iterdir() if d.is_dir()]
	except Exception:
		pass
	return list()

def _getDirItemsListIgnoreError(pathDir: Path) -> list[Path]:
	try:
		return [d for d in pathDir.iterdir()]
	except Exception:
		pass
	return list()

def _runScanJob(job: ScanJob, prefix: str, cancelEvent: Optional[threading.Event], progressCallback: Optional[ProgressCallback]) -> list[BaseDescriptor]:
	def report(stage: str, text: str, current: int, total: int):
		if progressCallback is not None:
			progressCallback(stage, text, current, total)

	qualifier: BaseQualifier = job.qualifier
	scanDepth: int = job.scanDepth

	# ---------------- Phase 1: discover candidates (total unknown -> indeterminate progress) ----------------
	report(STAGE_DISCOVER, f'{prefix}: searching...', 0, 0)
	searchPaths = qualifier.ProcessSearchPaths(job.searchPaths)
	config: QualifierIdentificationConfig = qualifier.GetIdentificationConfig()

	candidates: list[tuple[Path, dict]] = list()
	for searchPath in set(searchPaths):
		_checkCancelled(cancelEvent)
		items: set[Path] = set(_getDirItemsListIgnoreError(searchPath))
		for currentDepthLevel in range(scanDepth):
			subdirs: set[Path] = set()
			for item in sorted(items):
				_checkCancelled(cancelEvent)
				report(STAGE_DISCOVER, f'{prefix}: {item} ({len(candidates)} found)', 0, 0)
				try:
					passed = config.IdentificationMaskPasses(item)
					if not passed:
						if currentDepthLevel < scanDepth - 1 and item.is_dir():  # skip unnecessary iteration due to depth limit
							subdirs.update(set(_getDirListIgnoreError(item)))
						continue

					fileContents: dict[str, str | bytes] = config.GetFileContents(item)
					if not qualifier.Identify(item, fileContents):
						if currentDepthLevel < scanDepth - 1 and item.is_dir():  # skip unnecessary iteration due to depth limit
							subdirs.update(set(_getDirListIgnoreError(item)))
						continue
					candidates.append((item, fileContents))

					if not job.dontDiveAfterMatch and currentDepthLevel < scanDepth - 1 and item.is_dir():
						subdirs.update(set(_getDirListIgnoreError(item)))
				except Exception as e:
					logger.error(f'Error processing item {item} for qualifier {type(qualifier).__name__}: {e}')
					continue
			items = subdirs

	# ---------------- Phase 2: construct descriptors (total known -> determinate progress) ----------------
	guiThread: QThread | None = None
	if app := QCoreApplication.instance():
		guiThread = app.thread()

	descs: list[BaseDescriptor] = list()
	total: int = len(candidates)
	for idx, (item, fileContents) in enumerate(candidates):
		_checkCancelled(cancelEvent)
		report(STAGE_CONSTRUCT, f'{prefix}: reading {item.name} ({idx + 1}/{total})', idx, total)
		try:
			descriptor: BaseDescriptor = job.descriptorClass(item, job.softwareSettings, fileContents)
		except Exception as e:
			logger.exception(f'Error creating descriptor {job.descriptorClass.__name__} for {item}: {e}')
			continue
		# A descriptor is a QObject: hand it over to the GUI thread, which is where it will be used (signals,
		# deleteLater, ...). This is a no-op when the scan already runs on the GUI thread.
		if guiThread is not None:
			descriptor.moveToThread(guiThread)
		descs.append(descriptor)
	report(STAGE_CONSTRUCT, f'{prefix}: done ({total} found)', total, total)

	return descs


class _ScanWorker(QObject):
	progress = pyqtSignal(str, str, int, int)  # stage, text, current, total
	done = pyqtSignal(int, str, object, str)   # generation, status ('finished' | 'cancelled' | 'failed'), results, error

	PROGRESS_MIN_INTERVAL_S: float = 0.05

	def __init__(self, generation: int, swHandlers: list['SoftwareHandler'], jobs: list[ScanJob], cancelEvent: threading.Event):
		super().__init__()
		self._generation: int = generation
		self._swHandlers = swHandlers
		self._jobs = jobs
		self._cancelEvent = cancelEvent
		self._lastProgressTime: float = 0.0
		self._lastStage: str = ''

	def _onProgress(self, stage: str, text: str, current: int, total: int):
		# Throttle: the GUI doesn't need more than ~20 updates per second. Stage changes are always reported.
		now: float = time.monotonic()
		if stage == self._lastStage and now - self._lastProgressTime < self.PROGRESS_MIN_INTERVAL_S:
			return
		self._lastStage = stage
		self._lastProgressTime = now
		self.progress.emit(stage, text, current, total)

	def Run(self):
		status, results, error = 'finished', None, ''
		try:
			results = RunScanJobs(self._swHandlers, self._jobs, self._cancelEvent, self._onProgress)
		except ScanCancelled:
			status = 'cancelled'
		except Exception as e:
			logger.exception('Software scan failed')
			status, error = 'failed', str(e)

		# Stop this thread's event loop from within the thread: a queued quit() would never be processed if the
		# GUI thread is blocked in CancelAndWait() -> QThread.wait() (deadlock).
		QThread.currentThread().quit()
		# Hand the worker itself back to the GUI thread so it can be safely garbage-collected there.
		if app := QCoreApplication.instance():
			self.moveToThread(app.thread())
		self.done.emit(self._generation, status, results, error)


class ScanController(QObject):
	"""
	Runs software scans on a background thread. Only one scan can run at a time.

	Signals are delivered on the GUI thread:
	- progress(stage, text, current, total): total == 0 means indeterminate
	- finished(results): {SoftwareHandler: {descDataPath: list[BaseDescriptor]}}
	- cancelled()
	- failed(errorMessage)
	"""
	started = pyqtSignal()
	progress = pyqtSignal(str, str, int, int)
	finished = pyqtSignal(object)
	cancelled = pyqtSignal()
	failed = pyqtSignal(str)

	def __init__(self, parent: QObject | None = None):
		super().__init__(parent)
		self._generation: int = 0
		self._running: bool = False
		self._thread: QThread | None = None
		self._worker: _ScanWorker | None = None
		self._cancelEvent: threading.Event = threading.Event()

	def IsRunning(self) -> bool:
		return self._running

	def Start(self, swHandlers: list['SoftwareHandler'], jobs: list[ScanJob]) -> bool:
		""" Starts a background scan. Returns False if a scan is already running. """
		if self._running:
			logger.debug('Software scan already running; ignoring new request')
			return False

		self._generation += 1
		self._running = True
		self._cancelEvent = threading.Event()

		self._thread = QThread()
		self._thread.setObjectName(f'QAVMSoftwareScan#{self._generation}')
		self._worker = _ScanWorker(self._generation, list(swHandlers), list(jobs), self._cancelEvent)
		self._worker.moveToThread(self._thread)

		self._thread.started.connect(self._worker.Run)
		self._worker.progress.connect(self._onWorkerProgress)
		self._worker.done.connect(self._onWorkerDone)

		self.started.emit()
		self._thread.start()
		return True

	def Cancel(self) -> None:
		""" Requests the running scan to stop. The scan stops at the next checkpoint (between items/descriptors). """
		if self._running:
			self._cancelEvent.set()

	def CancelAndWait(self, timeoutMs: int = -1) -> bool:
		""" Cancels the running scan and blocks until its thread has stopped (no signals are emitted for it).
		Returns False if the thread is still running after the timeout. """
		if not self._running:
			return True
		self._cancelEvent.set()
		if self._thread is not None:
			stopped: bool = self._thread.wait() if timeoutMs < 0 else self._thread.wait(timeoutMs)
			if not stopped:
				logger.warning('Software scan thread did not stop in time')
				return False
		self._cleanup()
		return True

	def _onWorkerProgress(self, stage: str, text: str, current: int, total: int):
		if self._running:
			self.progress.emit(stage, text, current, total)

	def _onWorkerDone(self, generation: int, status: str, results: object, error: str):
		if generation != self._generation or not self._running:
			return  # stale (e.g. the scan was already finalized by CancelAndWait)
		self._cleanup()
		if status == 'finished':
			self.finished.emit(results)
		elif status == 'cancelled':
			self.cancelled.emit()
		else:
			self.failed.emit(error)

	def _cleanup(self):
		self._running = False
		if self._thread is not None:
			self._thread.quit()
			self._thread.wait()  # the worker has already returned from Run(), so this is quick
		self._thread = None
		self._worker = None
