"""
Invertible operations on the file system and the environment: the well-defined domain of actions QAVM (and its
plugins) use to change a setup (copy plugin files, create junctions, write config files, set env vars, ...).

Rules of the domain:
- Every primitive's Apply() performs one change and returns the exact inverse operation, built from the state
  captured right before the change (e.g. the previous file content, the previous link target, the previous value).
  The inverse is again an operation of this domain, so it has an inverse as well (undo of an undo = redo).
- A Sequence applies its operations in order. If one fails, the already applied ones are rolled back (their inverses
  are applied in reverse order). The inverse of a Sequence is the reversed sequence of the inverses, so any chain of
  changes can be undone generically.
- Nothing is ever deleted: removed files/folders are moved into a BackupStore and can be restored. Links are not
  moved, their target is recorded instead (and the link is recreated on restore).
- Operations are plain data (ToDict/OpFromDict), so they can be previewed, checked (dry run, see Check), stored in a
  Journal and, in the future, executed by an elevated helper process.
- Links (symlinks, junctions) are never followed when removing/moving/copying: a link is handled as the link itself.

This module doesn't depend on Qt.
"""
from __future__ import annotations

import dataclasses, hashlib, json, os, shutil, stat, subprocess, sys, time, uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Iterator, Optional

# ====================================================================================================================
# Path helpers (links are never followed)
# ====================================================================================================================
_IS_WINDOWS: bool = sys.platform == 'win32'

def IsJunction(path: Path | str) -> bool:
	isjunction = getattr(os.path, 'isjunction', None)  # Python 3.12+
	if isjunction is not None:
		return isjunction(str(path))
	if not _IS_WINDOWS:
		return False
	try:
		st = os.lstat(str(path))
	except OSError:
		return False
	return bool(getattr(st, 'st_reparse_tag', 0) == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003))

def IsLink(path: Path | str) -> bool:
	""" A symlink (file or folder) or a junction. """
	return os.path.islink(str(path)) or IsJunction(path)

def LinkTarget(path: Path | str) -> str:
	""" The (absolute, normalized) target of a symlink or junction. """
	target: str = os.readlink(str(path))
	for prefix in ('\\\\?\\UNC\\', '\\??\\UNC\\'):
		if target.startswith(prefix):
			target = '\\\\' + target[len(prefix):]
	for prefix in ('\\\\?\\', '\\??\\'):
		if target.startswith(prefix):
			target = target[len(prefix):]
	if not os.path.isabs(target):
		target = os.path.join(os.path.dirname(str(path)), target)
	return os.path.normpath(target)

def LinkKind(path: Path | str) -> str:
	""" 'junction', 'symlink_dir' or 'symlink_file' (the path must be a link). """
	if IsJunction(path):
		return 'junction'
	if _IS_WINDOWS:
		attrs: int = getattr(os.lstat(str(path)), 'st_file_attributes', 0)
		return 'symlink_dir' if attrs & stat.FILE_ATTRIBUTE_DIRECTORY else 'symlink_file'
	return 'symlink_dir' if os.path.isdir(str(path)) else 'symlink_file'

def PathState(path: Path | str) -> str:
	""" 'absent', 'link' (symlink or junction, possibly broken), 'dir' or 'file'. """
	path = str(path)
	if not os.path.lexists(path):
		return 'absent'
	if IsLink(path):
		return 'link'
	return 'dir' if os.path.isdir(path) else 'file'

def SamePath(a: Path | str, b: Path | str) -> bool:
	""" Whether two paths name the same location (also across 8.3 short names / links on the way). """
	normA, normB = os.path.normcase(os.path.normpath(os.path.abspath(str(a)))), os.path.normcase(os.path.normpath(os.path.abspath(str(b))))
	if normA == normB:
		return True
	try:
		return os.path.normcase(os.path.realpath(normA)) == os.path.normcase(os.path.realpath(normB))
	except (OSError, ValueError):
		return False

def _removeLink(path: str) -> None:
	if LinkKind(path) in ('junction', 'symlink_dir') and _IS_WINDOWS:
		os.rmdir(path)  # removes the link only, never the target's content
	else:
		os.unlink(path)

def _onRemoveError(func, path, excInfo):
	os.chmod(path, stat.S_IWRITE)  # read-only files can't be deleted on Windows
	func(path)

def DeleteTree(path: Path | str) -> None:
	""" Deletes a file, a link (only the link) or a folder tree without following links inside it. """
	path = str(path)
	if IsLink(path):
		_removeLink(path)
		return
	if not os.path.isdir(path):
		try:
			os.unlink(path)
		except PermissionError:
			os.chmod(path, stat.S_IWRITE)
			os.unlink(path)
		return
	with os.scandir(path) as entries:
		children: list[str] = [entry.path for entry in entries]
	for child in children:
		DeleteTree(child)
	os.rmdir(path)

def CreateLink(path: Path | str, target: Path | str, kind: str) -> None:
	""" Creates a link at `path` pointing to `target`. kind: 'junction' (folders, Windows; a folder symlink elsewhere),
	'symlink_dir' or 'symlink_file' (symlinks need the privilege / Developer Mode on Windows). """
	path, target = str(path), os.path.abspath(str(target))
	if kind == 'junction' and _IS_WINDOWS:
		try:
			import _winapi
			_winapi.CreateJunction(target, path)
		except (ImportError, AttributeError):
			result = subprocess.run(['cmd', '/c', 'mklink', '/J', path, target], capture_output=True, text=True)
			if result.returncode != 0:
				raise OSError(f'mklink /J failed: {result.stderr.strip() or result.stdout.strip()}')
		return
	os.symlink(target, path, target_is_directory=(kind != 'symlink_file'))

def CopyTree(src: Path | str, dst: Path | str) -> None:
	""" Copies a file, link or folder tree; links (also inside the tree) are recreated as links, not followed. """
	src, dst = str(src), str(dst)
	if IsLink(src):
		CreateLink(dst, LinkTarget(src), LinkKind(src))
	elif os.path.isdir(src):
		os.mkdir(dst)
		shutil.copystat(src, dst)
		with os.scandir(src) as entries:
			names: list[str] = [entry.name for entry in entries]
		for name in names:
			CopyTree(os.path.join(src, name), os.path.join(dst, name))
	else:
		shutil.copy2(src, dst)

def MoveTree(src: Path | str, dst: Path | str) -> None:
	""" Moves a file, link or folder tree (a rename if possible, otherwise copy + delete; links are not followed). """
	try:
		os.rename(str(src), str(dst))
	except OSError:
		if not os.path.lexists(str(src)) or os.path.lexists(str(dst)):
			raise
		CopyTree(src, dst)
		DeleteTree(src)

def TreeSize(path: Path | str) -> int:
	""" Size in bytes of a file or folder tree (links count as 0). """
	path = str(path)
	if IsLink(path) or not os.path.lexists(path):
		return 0
	if not os.path.isdir(path):
		return os.path.getsize(path)
	total: int = 0
	with os.scandir(path) as entries:
		for entry in entries:
			total += TreeSize(entry.path)
	return total

_HASH_LIMIT: int = 64 * 1024 * 1024

def Fingerprint(path: Path | str) -> str:
	""" A short description of the current state of a path, used to detect changes made since an operation was
	applied (or planned): 'absent', 'link:<target>', 'file:<sha256>' (size+mtime for big files), 'dir:<names hash>'. """
	path = str(path)
	state: str = PathState(path)
	if state == 'absent':
		return 'absent'
	if state == 'link':
		return f'link:{os.path.normcase(LinkTarget(path))}'
	if state == 'dir':
		with os.scandir(path) as entries:
			names: list[str] = sorted(entry.name for entry in entries)
		return 'dir:' + hashlib.sha256('\n'.join(names).encode('utf-8')).hexdigest()[:16]
	st = os.stat(path)
	if st.st_size > _HASH_LIMIT:
		return f'file:{st.st_size}:{st.st_mtime_ns}'
	with open(path, 'rb') as f:
		return 'file:' + hashlib.sha256(f.read()).hexdigest()[:32]

# ====================================================================================================================
# Context: where backups go and how env vars are accessed
# ====================================================================================================================
class BackupStore:
	""" Keeps what operations remove (moved files/folders) and the previous contents of overwritten files (blobs). """
	def __init__(self, root: Path | str):
		self.root: Path = Path(root)

	def _itemDir(self, backupID: str) -> Path:
		return self.root / 'items' / backupID

	def StorePath(self, path: Path | str) -> str:
		""" Moves the file/folder at `path` into the store and returns its backup id. """
		backupID: str = uuid.uuid4().hex
		itemDir: Path = self._itemDir(backupID)
		itemDir.mkdir(parents=True)
		MoveTree(path, itemDir / Path(path).name)
		return backupID

	def GetStoredPath(self, backupID: str) -> Optional[Path]:
		itemDir: Path = self._itemDir(backupID)
		if not itemDir.is_dir():
			return None
		children: list[Path] = list(itemDir.iterdir())
		return children[0] if len(children) == 1 else None

	def RestorePath(self, backupID: str, path: Path | str) -> None:
		""" Moves a stored file/folder back to `path` (the backup is consumed). """
		stored: Optional[Path] = self.GetStoredPath(backupID)
		if stored is None:
			raise FileNotFoundError(f'Backup {backupID} not found in {self.root}')
		MoveTree(stored, path)
		os.rmdir(self._itemDir(backupID))

	def PutBlob(self, data: bytes) -> str:
		""" Stores bytes (content addressed) and returns the blob id. """
		blobID: str = hashlib.sha256(data).hexdigest()
		blobPath: Path = self.root / 'blobs' / blobID
		if not blobPath.exists():
			blobPath.parent.mkdir(parents=True, exist_ok=True)
			tmp: Path = blobPath.with_name(blobID + '.tmp')
			tmp.write_bytes(data)
			os.replace(tmp, blobPath)
		return blobID

	def GetBlob(self, blobID: str) -> bytes:
		return (self.root / 'blobs' / blobID).read_bytes()

	def HasBlob(self, blobID: str) -> bool:
		return (self.root / 'blobs' / blobID).is_file()


class EnvBackend:
	""" Persistent environment variables ('user' or 'system' scope). """
	def Get(self, name: str, scope: str) -> Optional[str]:
		raise NotImplementedError

	def Set(self, name: str, value: Optional[str], scope: str) -> None:
		""" value None removes the variable. """
		raise NotImplementedError


class MemoryEnvBackend(EnvBackend):
	""" In-memory environment (tests, previews). """
	def __init__(self, values: Optional[dict[tuple[str, str], str]] = None):
		self.values: dict[tuple[str, str], str] = dict(values or {})

	def Get(self, name: str, scope: str) -> Optional[str]:
		return self.values.get((scope, name.upper()))

	def Set(self, name: str, value: Optional[str], scope: str) -> None:
		if value is None:
			self.values.pop((scope, name.upper()), None)
		else:
			self.values[(scope, name.upper())] = value


class WindowsEnvBackend(EnvBackend):
	""" The registry backed persistent environment of Windows. Processes started afterwards see the change. """
	_KEYS: dict[str, tuple[str, str]] = {
		'user': ('HKEY_CURRENT_USER', 'Environment'),
		'system': ('HKEY_LOCAL_MACHINE', r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
	}

	def _key(self, scope: str, access: int):
		import winreg
		rootName, subKey = self._KEYS[scope]
		return winreg.OpenKey(getattr(winreg, rootName), subKey, 0, access)

	def Get(self, name: str, scope: str) -> Optional[str]:
		import winreg
		try:
			with self._key(scope, winreg.KEY_READ) as key:
				value, _ = winreg.QueryValueEx(key, name)
				return str(value)
		except FileNotFoundError:
			return None

	def Set(self, name: str, value: Optional[str], scope: str) -> None:
		import winreg
		with self._key(scope, winreg.KEY_SET_VALUE) as key:
			if value is None:
				try:
					winreg.DeleteValue(key, name)
				except FileNotFoundError:
					pass
			else:
				winreg.SetValueEx(key, name, 0, winreg.REG_EXPAND_SZ if '%' in value else winreg.REG_SZ, value)
		self._broadcast()

	@staticmethod
	def _broadcast() -> None:
		""" Tells running applications (e.g. Explorer) that the environment changed. """
		try:
			import ctypes
			from ctypes import wintypes
			result = wintypes.DWORD()
			ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, 'Environment', 0x0002, 1000, ctypes.byref(result))
		except Exception:
			pass


def DefaultEnvBackend() -> Optional[EnvBackend]:
	return WindowsEnvBackend() if _IS_WINDOWS else None


class OpContext:
	def __init__(self, backups: BackupStore, env: Optional[EnvBackend] = None):
		self.backups: BackupStore = backups
		self.env: Optional[EnvBackend] = env


class OpError(Exception):
	""" An operation failed. Raised by Sequence after the already applied operations were rolled back. """
	def __init__(self, message: str, op: Optional['Op'] = None, cause: Optional[BaseException] = None,
			  rollbackErrors: Optional[list[str]] = None, needsAdmin: bool = False):
		super().__init__(message)
		self.op: Optional[Op] = op
		self.cause: Optional[BaseException] = cause
		self.rollbackErrors: list[str] = list(rollbackErrors or [])
		self.needsAdmin: bool = needsAdmin

	@property
	def rolledBack(self) -> bool:
		return not self.rollbackErrors

# ====================================================================================================================
# Dry run
# ====================================================================================================================
class _Sim:
	""" A virtual view of the file system used by Check(): the real state overridden by what earlier operations of
	the checked sequence would have changed. """
	def __init__(self, ctx: Optional[OpContext]):
		self.ctx: Optional[OpContext] = ctx
		self._overrides: dict[str, tuple[str, str]] = dict()  # normalized path -> (state, link target)

	@staticmethod
	def _norm(path: str) -> str:
		return os.path.normcase(os.path.normpath(os.path.abspath(path)))

	def Set(self, path: str, state: str, target: str = '') -> None:
		self._overrides[self._norm(path)] = (state, target)

	def State(self, path: str) -> str:
		key: str = self._norm(path)
		if key in self._overrides:
			return self._overrides[key][0]
		parent, child = os.path.split(key)
		rel: list[str] = [child]
		while parent and parent != key:
			if parent in self._overrides:
				state, target = self._overrides[parent]
				if state == 'link':
					return self.State(os.path.join(target, *reversed(rel)))
				return 'absent'  # inside something that is now absent, a file or a new (empty) folder
			key = parent
			parent, child = os.path.split(parent)
			rel.append(child)
		return PathState(path)

	def Exists(self, path: str) -> bool:
		return self.State(path) != 'absent'

	def IsDirLike(self, path: str) -> bool:
		return self.State(path) in ('dir', 'link')


def Check(op: 'Op', ctx: Optional[OpContext] = None) -> list[str]:
	""" Dry run: the problems applying the operation would run into, given the current state (empty: looks fine).
	Permissions are not checked (an operation failing with PermissionError reports that it needs admin rights). """
	return op.Simulate(_Sim(ctx))

# ====================================================================================================================
# Operations
# ====================================================================================================================
_OP_TYPES: dict[str, type['Op']] = dict()

def RegisterOp(cls: type['Op']) -> type['Op']:
	_OP_TYPES[cls.TYPE] = cls
	return cls

def OpFromDict(data: dict) -> 'Op':
	cls: Optional[type[Op]] = _OP_TYPES.get(data.get('type', ''))
	if cls is None:
		raise ValueError(f'Unknown operation type: {data.get("type")}')
	kwargs: dict[str, Any] = {}
	for f in dataclasses.fields(cls):
		if f.name not in data:
			continue
		value = data[f.name]
		if f.name == 'ops':
			value = [OpFromDict(child) for child in value]
		kwargs[f.name] = value
	return cls(**kwargs)


@dataclass
class Op:
	TYPE: ClassVar[str] = ''

	def Describe(self) -> str:
		return self.TYPE

	def Paths(self) -> list[str]:
		""" The paths this operation changes. """
		return []

	def Children(self) -> list['Op']:
		return []

	def Simulate(self, sim: _Sim) -> list[str]:
		return []

	def Apply(self, ctx: OpContext) -> 'Op':
		""" Performs the change and returns the inverse operation. """
		raise NotImplementedError

	def ToDict(self) -> dict:
		data: dict[str, Any] = {'type': self.TYPE}
		for f in dataclasses.fields(self):
			value = getattr(self, f.name)
			if f.name == 'ops':
				value = [op.ToDict() for op in value]
			data[f.name] = value
		return data

	def IterTree(self, depth: int = 0) -> Iterator[tuple[int, 'Op']]:
		""" (depth, op) pairs of this operation and its children, depth first (for previews). """
		yield depth, self
		for child in self.Children():
			yield from child.IterTree(depth + 1)

	def IsEmpty(self) -> bool:
		return False


def _parentProblem(sim: _Sim, path: str) -> list[str]:
	parent: str = os.path.dirname(os.path.abspath(path))
	return [] if sim.IsDirLike(parent) else [f'The parent folder of {path} does not exist']


@RegisterOp
@dataclass
class MakeDir(Op):
	""" Creates a folder (and its missing parents). """
	TYPE: ClassVar[str] = 'make_dir'
	path: str = ''

	def Describe(self) -> str:
		return f'Create folder {self.path}'

	def Paths(self) -> list[str]:
		return [self.path]

	def Simulate(self, sim: _Sim) -> list[str]:
		state: str = sim.State(self.path)
		if state == 'file':
			return [f'Can\'t create folder {self.path}: a file exists there']
		if state == 'absent':
			missing: list[str] = [self.path]
			parent: str = os.path.dirname(os.path.abspath(self.path))
			while parent and not sim.Exists(parent) and parent != os.path.dirname(parent):
				missing.append(parent)
				parent = os.path.dirname(parent)
			for p in reversed(missing):
				sim.Set(p, 'dir')
		return []

	def Apply(self, ctx: OpContext) -> Op:
		state: str = PathState(self.path)
		if state in ('dir', 'link') and os.path.isdir(self.path):
			return Sequence([])
		if state != 'absent':
			raise OSError(f'Can\'t create folder {self.path}: something else exists there')
		created: list[str] = [os.path.abspath(self.path)]
		parent: str = os.path.dirname(created[0])
		while parent and not os.path.lexists(parent) and parent != os.path.dirname(parent):
			created.append(parent)
			parent = os.path.dirname(parent)
		os.makedirs(self.path)
		return RemoveEmptyDirs(created)  # deepest first


@RegisterOp
@dataclass
class RemoveEmptyDirs(Op):
	""" Removes empty folders, in the given order (deepest first). Fails if one of them is not empty. """
	TYPE: ClassVar[str] = 'remove_empty_dirs'
	paths: list[str] = field(default_factory=list)

	def Describe(self) -> str:
		return f'Remove empty folder{"s" if len(self.paths) > 1 else ""} {", ".join(self.paths)}'

	def Paths(self) -> list[str]:
		return list(self.paths)

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = []
		for p in self.paths:
			if sim.State(p) != 'dir':
				problems.append(f'{p} is not a folder')
			sim.Set(p, 'absent')
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		removed: set[str] = {os.path.normcase(os.path.abspath(p)) for p in self.paths}
		for p in self.paths:
			if IsLink(p) or not os.path.isdir(p):
				raise OSError(f'{p} is not a folder')
			with os.scandir(p) as entries:  # empty, except for the (deeper) folders removed as well
				if any(os.path.normcase(os.path.abspath(entry.path)) not in removed for entry in entries):
					raise OSError(f'Folder {p} is not empty (changed since it was created)')
		for p in self.paths:
			os.rmdir(p)
		return MakeDir(self.paths[0]) if self.paths else Sequence([])


@RegisterOp
@dataclass
class PutFile(Op):
	""" Writes a file (text as UTF-8, or a blob of the backup store). The previous content is kept as a blob. """
	TYPE: ClassVar[str] = 'put_file'
	path: str = ''
	text: Optional[str] = None
	blob: Optional[str] = None
	expect: Optional[str] = None  # Fingerprint of the file at planning time (detects changes made since)

	def _data(self, ctx: OpContext) -> bytes:
		if self.blob is not None:
			return ctx.backups.GetBlob(self.blob)
		return (self.text or '').encode('utf-8')

	def Describe(self) -> str:
		return f'Write file {self.path}'

	def Paths(self) -> list[str]:
		return [self.path]

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = _parentProblem(sim, self.path)
		state: str = sim.State(self.path)
		if state in ('dir', 'link'):
			problems.append(f'Can\'t write {self.path}: a {"folder" if state == "dir" else "link"} exists there')
		if self.expect is not None and sim.State(self.path) == PathState(self.path) and Fingerprint(self.path) != self.expect:
			problems.append(f'{self.path} changed since the change was planned')
		if self.blob is not None and sim.ctx is not None and not sim.ctx.backups.HasBlob(self.blob):
			problems.append(f'The content to restore {self.path} from is missing (blob {self.blob[:12]})')
		sim.Set(self.path, 'file')
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		state: str = PathState(self.path)
		if state in ('dir', 'link'):
			raise OSError(f'Can\'t write {self.path}: a {"folder" if state == "dir" else "link"} exists there')
		inverse: Op
		if state == 'file':
			inverse = PutFile(self.path, blob=ctx.backups.PutBlob(Path(self.path).read_bytes()))
		else:
			inverse = RemovePath(self.path)
		data: bytes = self._data(ctx)
		tmp: str = self.path + '.qavm-tmp'
		with open(tmp, 'wb') as f:
			f.write(data)
		os.replace(tmp, self.path)
		return inverse


@RegisterOp
@dataclass
class RemovePath(Op):
	""" Removes a file, folder or link. Files and folders are moved into the backup store, links are just removed
	(their target is recorded), so the inverse restores exactly what was there. """
	TYPE: ClassVar[str] = 'remove_path'
	path: str = ''
	expect: Optional[str] = None

	def Describe(self) -> str:
		return f'Remove {self.path} (backed up)'

	def Paths(self) -> list[str]:
		return [self.path]

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = []
		if not sim.Exists(self.path):
			problems.append(f'Can\'t remove {self.path}: it does not exist')
		elif self.expect is not None and sim.State(self.path) == PathState(self.path) and Fingerprint(self.path) != self.expect:
			problems.append(f'{self.path} changed since the change was planned')
		sim.Set(self.path, 'absent')
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		if not os.path.lexists(self.path):
			raise FileNotFoundError(f'Can\'t remove {self.path}: it does not exist')
		if IsLink(self.path):
			target, kind = LinkTarget(self.path), LinkKind(self.path)
			_removeLink(self.path)
			return MakeLink(self.path, target, kind)
		return RestorePath(self.path, ctx.backups.StorePath(self.path))


@RegisterOp
@dataclass
class RestorePath(Op):
	""" Moves a file/folder from the backup store back to its place. """
	TYPE: ClassVar[str] = 'restore_path'
	path: str = ''
	backup: str = ''

	def Describe(self) -> str:
		return f'Restore {self.path} from the backup'

	def Paths(self) -> list[str]:
		return [self.path]

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = _parentProblem(sim, self.path)
		if sim.Exists(self.path):
			problems.append(f'Can\'t restore {self.path}: something exists there')
		stored: Optional[Path] = sim.ctx.backups.GetStoredPath(self.backup) if sim.ctx is not None else None
		if sim.ctx is not None and stored is None:
			problems.append(f'The backup of {self.path} is missing')
		sim.Set(self.path, PathState(stored) if stored is not None else 'file')
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		if os.path.lexists(self.path):
			raise FileExistsError(f'Can\'t restore {self.path}: something exists there')
		ctx.backups.RestorePath(self.backup, self.path)
		return RemovePath(self.path)


@RegisterOp
@dataclass
class MakeLink(Op):
	""" Creates a link (kind: 'junction', 'symlink_dir', 'symlink_file') at `path` pointing to `target`. """
	TYPE: ClassVar[str] = 'make_link'
	path: str = ''
	target: str = ''
	kind: str = 'junction'

	def Describe(self) -> str:
		return f'Create {self.kind.replace("_", " ")} {self.path} -> {self.target}'

	def Paths(self) -> list[str]:
		return [self.path]

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = _parentProblem(sim, self.path)
		if sim.Exists(self.path):
			problems.append(f'Can\'t create the link {self.path}: something exists there')
		if not sim.Exists(self.target):
			problems.append(f'The link target {self.target} does not exist')
		sim.Set(self.path, 'link', os.path.abspath(self.target))
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		if os.path.lexists(self.path):
			raise FileExistsError(f'Can\'t create the link {self.path}: something exists there')
		CreateLink(self.path, self.target, self.kind)
		return RemovePath(self.path)


@RegisterOp
@dataclass
class CopyPath(Op):
	""" Copies a file or folder tree (links inside are copied as links). The destination must not exist. """
	TYPE: ClassVar[str] = 'copy_path'
	src: str = ''
	dst: str = ''

	def Describe(self) -> str:
		return f'Copy {self.src} -> {self.dst}'

	def Paths(self) -> list[str]:
		return [self.dst]

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = _parentProblem(sim, self.dst)
		srcState: str = sim.State(self.src)
		if srcState == 'absent':
			problems.append(f'Can\'t copy {self.src}: it does not exist')
		if sim.Exists(self.dst):
			problems.append(f'Can\'t copy to {self.dst}: something exists there')
		sim.Set(self.dst, srcState if srcState != 'absent' else 'file', LinkTarget(self.src) if srcState == 'link' and IsLink(self.src) else '')
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		if os.path.lexists(self.dst):
			raise FileExistsError(f'Can\'t copy to {self.dst}: something exists there')
		try:
			CopyTree(self.src, self.dst)
		except BaseException:
			if os.path.lexists(self.dst):
				DeleteTree(self.dst)  # don't leave a partial copy behind (it is not part of the inverse)
			raise
		return RemovePath(self.dst)


@RegisterOp
@dataclass
class MovePath(Op):
	""" Moves / renames a file, folder or link (links are moved as links). The destination must not exist. Typical use:
	disabling a file by renaming it (e.g. x.json -> x.json.disabled). """
	TYPE: ClassVar[str] = 'move_path'
	src: str = ''
	dst: str = ''

	def Describe(self) -> str:
		if os.path.dirname(os.path.abspath(self.src)) == os.path.dirname(os.path.abspath(self.dst)):
			return f'Rename {self.src} -> {os.path.basename(self.dst)}'
		return f'Move {self.src} -> {self.dst}'

	def Paths(self) -> list[str]:
		return [self.src, self.dst]

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = _parentProblem(sim, self.dst)
		srcState: str = sim.State(self.src)
		if srcState == 'absent':
			problems.append(f'Can\'t move {self.src}: it does not exist')
		if sim.Exists(self.dst):
			problems.append(f'Can\'t move to {self.dst}: something exists there')
		sim.Set(self.dst, srcState if srcState != 'absent' else 'file', LinkTarget(self.src) if srcState == 'link' and IsLink(self.src) else '')
		sim.Set(self.src, 'absent')
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		if not os.path.lexists(self.src):
			raise FileNotFoundError(f'Can\'t move {self.src}: it does not exist')
		if os.path.lexists(self.dst):
			raise FileExistsError(f'Can\'t move to {self.dst}: something exists there')
		MoveTree(self.src, self.dst)
		return MovePath(self.dst, self.src)


@RegisterOp
@dataclass
class SetEnvVar(Op):
	""" Sets (value) or removes (value None) a persistent environment variable of the 'user' or 'system' scope. """
	TYPE: ClassVar[str] = 'set_env_var'
	name: str = ''
	value: Optional[str] = None
	scope: str = 'user'

	def Describe(self) -> str:
		if self.value is None:
			return f'Remove the {self.scope} environment variable {self.name}'
		return f'Set the {self.scope} environment variable {self.name} = {self.value}'

	def Paths(self) -> list[str]:
		return []

	def Simulate(self, sim: _Sim) -> list[str]:
		if sim.ctx is not None and sim.ctx.env is None:
			return ['Environment variables can\'t be changed on this platform']
		return []

	def Apply(self, ctx: OpContext) -> Op:
		if ctx.env is None:
			raise OSError('Environment variables can\'t be changed on this platform')
		previous: Optional[str] = ctx.env.Get(self.name, self.scope)
		ctx.env.Set(self.name, self.value, self.scope)
		return SetEnvVar(self.name, previous, self.scope)


@RegisterOp
@dataclass
class Sequence(Op):
	""" Operations applied in order, as one unit: if one fails, the applied ones are rolled back. """
	TYPE: ClassVar[str] = 'sequence'
	ops: list[Op] = field(default_factory=list)
	title: str = ''

	def Describe(self) -> str:
		return self.title or f'{len(self.ops)} operation{"" if len(self.ops) == 1 else "s"}'

	def Paths(self) -> list[str]:
		paths: dict[str, None] = dict()
		for op in self.ops:
			paths.update(dict.fromkeys(op.Paths()))
		return list(paths)

	def Children(self) -> list[Op]:
		return list(self.ops)

	def IsEmpty(self) -> bool:
		return all(op.IsEmpty() for op in self.ops)

	def Simulate(self, sim: _Sim) -> list[str]:
		problems: list[str] = []
		for op in self.ops:
			problems.extend(op.Simulate(sim))
		return problems

	def Apply(self, ctx: OpContext) -> Op:
		inverses: list[Op] = []
		for op in self.ops:
			try:
				inverse: Op = op.Apply(ctx)
			except Exception as e:
				rollbackErrors: list[str] = []
				if isinstance(e, OpError):
					rollbackErrors.extend(e.rollbackErrors)
				for applied in reversed(inverses):
					try:
						applied.Apply(ctx)
					except Exception as rollbackError:
						rollbackErrors.append(f'{applied.Describe()}: {rollbackError}')
				needsAdmin: bool = isinstance(e, PermissionError) or (isinstance(e, OpError) and e.needsAdmin)
				message: str = str(e) if isinstance(e, OpError) else f'{op.Describe()}: {e}'
				raise OpError(message, e.op if isinstance(e, OpError) else op, e, rollbackErrors, needsAdmin) from e
			inverses.append(inverse)
		return Sequence(list(reversed(inverses)), title=UndoTitle(self.title) if self.title else '')


def UndoTitle(title: str) -> str:
	if title.startswith('Undo: '):
		return 'Redo: ' + title[len('Undo: '):]
	if title.startswith('Redo: '):
		return 'Undo: ' + title[len('Redo: '):]
	return 'Undo: ' + title

# ====================================================================================================================
# Planning helpers: common changes expressed with the primitives
# ====================================================================================================================
def PlanEnsureFolder(path: Path | str) -> list[Op]:
	return [] if PathState(path) in ('dir', 'link') and os.path.isdir(str(path)) else [MakeDir(str(path))]

def PlanClear(path: Path | str) -> list[Op]:
	""" Removes whatever is at `path` (backed up), nothing if there is nothing. """
	return [RemovePath(str(path), expect=Fingerprint(path))] if os.path.lexists(str(path)) else []

def PlanWriteText(path: Path | str, text: str, title: str = '') -> Sequence:
	""" Writes a text file (creating its folder), replacing a link that might be there. """
	ops: list[Op] = PlanEnsureFolder(Path(path).parent)
	if IsLink(path):
		ops += PlanClear(path)
	ops.append(PutFile(str(path), text=text, expect=Fingerprint(path)))
	return Sequence(ops, title=title or f'Write {path}')

def PlanReplaceWithLink(path: Path | str, target: Path | str, kind: str = 'junction', title: str = '') -> Sequence:
	""" Makes `path` a link to `target` (whatever was there is backed up). Nothing to do if it already is. """
	if IsLink(path) and SamePath(LinkTarget(path), target):
		return Sequence([], title=title)
	ops: list[Op] = PlanEnsureFolder(Path(path).parent) + PlanClear(path) + [MakeLink(str(path), str(target), kind)]
	return Sequence(ops, title=title or f'Link {path} -> {target}')

def PlanReplaceWithCopy(src: Path | str, dst: Path | str, title: str = '') -> Sequence:
	""" Makes `dst` a copy of `src` (whatever was there is backed up). """
	ops: list[Op] = PlanEnsureFolder(Path(dst).parent) + PlanClear(dst) + [CopyPath(str(src), str(dst))]
	return Sequence(ops, title=title or f'Copy {src} -> {dst}')

# ====================================================================================================================
# Journal: applied changes and their inverses (undo)
# ====================================================================================================================
@dataclass
class JournalEntry:
	id: str
	time: float
	title: str
	forward: dict
	inverse: dict
	fingerprints: dict[str, str] = field(default_factory=dict)  # path -> Fingerprint right after applying
	meta: dict = field(default_factory=dict)
	undoneBy: str = ''
	undoOf: str = ''

	def ForwardOp(self) -> Op:
		return OpFromDict(self.forward)

	def InverseOp(self) -> Op:
		return OpFromDict(self.inverse)


class Journal:
	""" Applies changes as transactions and records them with their inverses, so they can be undone later (also after
	a restart). Undoing is itself a journaled transaction (and can be undone = redone). """
	SCHEMA_VERSION: int = 1

	def __init__(self, path: Path | str, ctx: OpContext):
		self.path: Path = Path(path)
		self.ctx: OpContext = ctx
		self.entries: list[JournalEntry] = []
		self.Load()

	def Load(self) -> None:
		self.entries = []
		if not self.path.is_file():
			return
		try:
			data: dict = json.loads(self.path.read_text(encoding='utf-8'))
		except (OSError, ValueError):
			return
		for raw in data.get('entries', []):
			try:
				self.entries.append(JournalEntry(**raw))
			except TypeError:
				continue

	def Save(self) -> None:
		self.path.parent.mkdir(parents=True, exist_ok=True)
		data: dict = {'schemaVersion': self.SCHEMA_VERSION, 'entries': [dataclasses.asdict(entry) for entry in self.entries]}
		tmp: Path = self.path.with_name(self.path.name + '.tmp')
		tmp.write_text(json.dumps(data, indent='\t'), encoding='utf-8')
		os.replace(tmp, self.path)

	def GetEntry(self, entryID: str) -> Optional[JournalEntry]:
		return next((entry for entry in self.entries if entry.id == entryID), None)

	def Run(self, op: Op, title: str = '', meta: Optional[dict] = None) -> JournalEntry:
		""" Applies the operation as a transaction (rolled back on failure, raising OpError) and records it. """
		sequence: Sequence = op if isinstance(op, Sequence) else Sequence([op], title=title or op.Describe())
		title = title or sequence.title or sequence.Describe()
		inverse: Op = sequence.Apply(self.ctx)
		entry = JournalEntry(
			id=uuid.uuid4().hex, time=time.time(), title=title,
			forward=sequence.ToDict(), inverse=inverse.ToDict(),
			fingerprints={p: Fingerprint(p) for p in sequence.Paths()},
			meta=dict(meta or {}),
		)
		self.entries.append(entry)
		self.Save()
		return entry

	def UndoProblems(self, entry: JournalEntry) -> list[str]:
		""" Why undoing the entry is not safe: it was already undone, or what it changed was changed since. """
		problems: list[str] = []
		if entry.undoneBy:
			problems.append('This change was already undone')
		for path, fingerprint in entry.fingerprints.items():
			if Fingerprint(path) != fingerprint:
				problems.append(f'{path} was changed since')
		problems.extend(Check(entry.InverseOp(), self.ctx))
		return list(dict.fromkeys(problems))

	def Undo(self, entry: JournalEntry, force: bool = False) -> JournalEntry:
		""" Applies the inverse of the entry as a new journaled transaction. Refuses if UndoProblems() reports
		something, unless forced. """
		if not force:
			problems: list[str] = self.UndoProblems(entry)
			if problems:
				raise OpError('Can\'t undo: ' + '; '.join(problems))
		undoEntry: JournalEntry = self.Run(entry.InverseOp(), title=UndoTitle(entry.title), meta=dict(entry.meta))
		undoEntry.undoOf = entry.id
		entry.undoneBy = undoEntry.id
		self.Save()
		return undoEntry

	def LastUndoable(self, predicate=None) -> Optional[JournalEntry]:
		""" The latest entry that wasn't undone and isn't an undo itself (optionally matching predicate(entry)). """
		for entry in reversed(self.entries):
			if entry.undoneBy or entry.undoOf:
				continue
			if predicate is None or predicate(entry):
				return entry
		return None
