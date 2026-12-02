"""
Workspaces: what the main window shows.

A workspace is an ordered list of pages (the main window tabs). Each page holds a layout tree whose nodes are either
- a panel: one view (table / tiles / custom) showing the descriptors of one or more source views, or
- a split: several nodes side by side (horizontal) or stacked (vertical), or
- a tab group: several nodes shown as tabs, one at a time.

Workspaces have two origins:
- templates: generated on every start from the workspaces registered by plugins (RegisterPluginWorkspaces), so plugin
  updates are picked up. Read-only: editing one creates a user copy (see WorkspaceManager.EnsureEditable).
- user workspaces: owned by the user, stored in workspaces.json.

Workspaces are identified by namespaced UIDs: 'plugin:<pluginID>:<wsID>' for templates, 'user:<hex>' for user ones.
"""
from __future__ import annotations

import json, os, uuid, copy
from pathlib import Path
from typing import Any, Iterator, Optional, Union, TYPE_CHECKING

from qavm.manager_plugin import (
	UID, QAVMWorkspace, SoftwareHandler, PluginManager, QAVMPlugin,
	ResolveSoftwareHandlersOfUIDs, ExpandSoftwareInterfaceDependencies,
)

if TYPE_CHECKING:
	from qavm.manager_settings import QAVMGlobalSettings

import qavm.logs as logs
logger = logs.logger

WORKSPACES_SCHEMA_VERSION: int = 1

UID_PREFIX_PLUGIN: str = 'plugin:'
UID_PREFIX_USER: str = 'user:'

ORIGIN_TEMPLATE: str = 'template'
ORIGIN_USER: str = 'user'

PANEL_KINDS: tuple[str, ...] = ('table', 'tiles', 'custom')
SPLIT_ORIENTATIONS: tuple[str, ...] = ('h', 'v')

def MakeTemplateUID(pluginID: str, wsID: str) -> str:
	return f'{UID_PREFIX_PLUGIN}{pluginID}:{wsID}'

def MakeUserUID() -> str:
	return f'{UID_PREFIX_USER}{uuid.uuid4().hex}'

def IsNamespacedWorkspaceUID(uid: str) -> bool:
	return isinstance(uid, str) and (uid.startswith(UID_PREFIX_PLUGIN) or uid.startswith(UID_PREFIX_USER))

def PanelKindOfViewUID(viewUID: str) -> Optional[str]:
	""" 'plugin#software#views/table/x' -> 'table'; None if the UID is not a view UID. """
	parts: list[str] = UID.DataPathGetParts(viewUID) if UID.IsUIDValid(viewUID) else []
	if len(parts) >= 3 and parts[0] == 'views' and parts[1] in PANEL_KINDS:
		return parts[1]
	return None

def MakeNodeID() -> str:
	return uuid.uuid4().hex[:12]

def GetViewDisplayName(viewUID: str, pluginManager: PluginManager) -> str:
	""" A human readable name of a view, e.g. 'Software A Table' (+ the view ID if the software has several views of
	that kind). Doesn't instantiate the view builder. """
	kind: Optional[str] = PanelKindOfViewUID(viewUID)
	plugin: QAVMPlugin | None = pluginManager.GetPlugin(viewUID)
	swHandler: SoftwareHandler | None = plugin.GetSoftwareHandler(viewUID) if plugin else None
	if swHandler is None or kind is None:
		return viewUID
	name: str = f'{swHandler.GetName()} {kind.capitalize()}'
	viewsOfKind = {'table': swHandler.GetTableBuilderClasses, 'tiles': swHandler.GetTileBuilderClasses,
				'custom': swHandler.GetCustomViewClasses}[kind]()
	if len(viewsOfKind) > 1:
		name += f' ({UID.DataPathGetLastPart(viewUID)})'
	return name

def GetPanelDisplayName(panel: 'PanelNode', pluginManager: PluginManager) -> str:
	""" A human readable name of a panel's content: 'Software A Table', or 'Software A + Software B Table' for joint views. """
	if len(panel.sources) == 1:
		return GetViewDisplayName(panel.sources[0], pluginManager)
	names: list[str] = list()
	for source in panel.sources:
		plugin: QAVMPlugin | None = pluginManager.GetPlugin(source)
		swHandler: SoftwareHandler | None = plugin.GetSoftwareHandler(source) if plugin else None
		name: str = swHandler.GetName() if swHandler else source
		if name not in names:
			names.append(name)
	return f'{" + ".join(names)} {panel.kind.capitalize()}'

def GetAvailableViewUIDs(swHandler: SoftwareHandler) -> list[str]:
	""" All view UIDs a software provides (tables, tiles, custom views). """
	prefix: str = f'{swHandler.pluginID}#{swHandler.GetID()}#'
	dataPaths = list(swHandler.GetTableBuilderClasses()) + list(swHandler.GetTileBuilderClasses()) + list(swHandler.GetCustomViewClasses())
	return [prefix + dataPath for dataPath in dataPaths]

def GetAvailableMenuItemUIDs(swHandler: SoftwareHandler) -> list[str]:
	return [f'{swHandler.pluginID}#{swHandler.GetID()}#{key}' for key in swHandler.GetMenuItems()]

##############################################################################
################################ Layout nodes ################################
##############################################################################

class PanelNode:
	""" A view showing the descriptors of its source views (phase 1: exactly one source). """
	TYPE: str = 'panel'

	def __init__(self, nodeID: str, kind: str, sources: list[str], title: str = '') -> None:
		self.id: str = nodeID
		self.kind: str = kind  # 'table' | 'tiles' | 'custom'
		self.sources: list[str] = list(sources)  # full view UIDs: 'plugin#software#views/<kind>/<id>'
		self.title: str = title  # '' -> default title (from the view builder)

	def Serialize(self) -> dict[str, Any]:
		return {'type': self.TYPE, 'id': self.id, 'kind': self.kind, 'title': self.title, 'sources': list(self.sources)}

class SplitNode:
	""" Child nodes laid out side by side ('h') or stacked ('v'). """
	TYPE: str = 'split'

	def __init__(self, orientation: str = 'h', children: list[LayoutNode] | None = None, sizes: list[int] | None = None, nodeID: str = '') -> None:
		self.id: str = nodeID or MakeNodeID()  # keys the persisted (user-dragged) splitter sizes
		self.orientation: str = orientation
		self.children: list[LayoutNode] = list(children or [])
		self.sizes: list[int] = list(sizes or [])  # initial relative sizes of the children ([] -> equal)

	def Serialize(self) -> dict[str, Any]:
		return {'type': self.TYPE, 'id': self.id, 'orientation': self.orientation, 'sizes': list(self.sizes),
				'children': [child.Serialize() for child in self.children]}

class TabsNode:
	""" Child nodes shown as tabs, one at a time. """
	TYPE: str = 'tabs'

	def __init__(self, children: list[LayoutNode] | None = None, titles: list[str] | None = None, nodeID: str = '') -> None:
		self.id: str = nodeID or MakeNodeID()  # keys the persisted current tab
		self.children: list[LayoutNode] = list(children or [])
		self.titles: list[str] = list(titles or [])  # per child, '' -> default title (derived from the child)
		self.FitTitles()

	def FitTitles(self) -> None:
		""" Pads / cuts the titles to one per child. """
		self.titles = (self.titles + [''] * len(self.children))[:len(self.children)]

	def GetTitle(self, idx: int) -> str:
		return self.titles[idx] if 0 <= idx < len(self.titles) else ''

	def Serialize(self) -> dict[str, Any]:
		self.FitTitles()
		return {'type': self.TYPE, 'id': self.id, 'titles': list(self.titles),
				'children': [child.Serialize() for child in self.children]}

LayoutNode = Union[PanelNode, SplitNode, TabsNode]
GroupNode = Union[SplitNode, TabsNode]  # the nodes having children

def IsGroupNode(node: Any) -> bool:
	return isinstance(node, (SplitNode, TabsNode))

def DeserializeNode(data: Any) -> Optional[LayoutNode]:
	""" Builds a layout node from its serialized form. Invalid nodes are dropped (and logged). """
	if not isinstance(data, dict):
		logger.error(f'Invalid workspace layout node: {data!r}')
		return None
	nodeType = data.get('type')
	if nodeType == PanelNode.TYPE:
		nodeID, kind, title, sources = data.get('id'), data.get('kind'), data.get('title', ''), data.get('sources')
		if not isinstance(nodeID, str) or not nodeID or kind not in PANEL_KINDS or not isinstance(title, str) \
				or not isinstance(sources, list) or not sources or not all(isinstance(s, str) and PanelKindOfViewUID(s) == kind for s in sources):
			logger.error(f'Invalid workspace panel: {data!r}')
			return None
		return PanelNode(nodeID, kind, sources, title)
	if nodeType == SplitNode.TYPE:
		orientation, sizes, childrenData = data.get('orientation'), data.get('sizes', []), data.get('children')
		if orientation not in SPLIT_ORIENTATIONS or not isinstance(childrenData, list):
			logger.error(f'Invalid workspace split: {data!r}')
			return None
		children: list[LayoutNode] = [child for child in map(DeserializeNode, childrenData) if child is not None]
		if not children:
			return None
		if not isinstance(sizes, list) or len(sizes) != len(children) or not all(isinstance(s, int) and s >= 0 for s in sizes):
			sizes = []
		if len(children) == 1:
			return children[0]  # a split with a single child is just that child
		nodeID = data.get('id', '')
		return SplitNode(orientation, children, sizes, nodeID if isinstance(nodeID, str) else '')
	if nodeType == TabsNode.TYPE:
		titles, childrenData = data.get('titles', []), data.get('children')
		if not isinstance(childrenData, list):
			logger.error(f'Invalid workspace tabs: {data!r}')
			return None
		if not isinstance(titles, list):
			titles = []
		titles = [title if isinstance(title, str) else '' for title in titles]
		children, childTitles = list(), list()
		for idx, childData in enumerate(childrenData):
			if (child := DeserializeNode(childData)) is not None:  # keep the titles of the valid children
				children.append(child)
				childTitles.append(titles[idx] if idx < len(titles) else '')
		if not children:
			return None
		if len(children) == 1:
			return children[0]  # a tab group with a single child is just that child
		nodeID = data.get('id', '')
		return TabsNode(children, childTitles, nodeID if isinstance(nodeID, str) else '')
	logger.error(f'Unknown workspace layout node type: {data!r}')
	return None

def IterPanels(node: Optional[LayoutNode]) -> Iterator[PanelNode]:
	if isinstance(node, PanelNode):
		yield node
	elif IsGroupNode(node):
		for child in node.children:
			yield from IterPanels(child)

def IterNodes(node: Optional[LayoutNode]) -> Iterator[LayoutNode]:
	""" All nodes of a layout tree (depth first, parents before children). """
	if node is None:
		return
	yield node
	if IsGroupNode(node):
		for child in node.children:
			yield from IterNodes(child)

##############################################################################
############################ Layout tree editing #############################
##############################################################################
# Operations on the layout tree of a page. They keep the tree normalized: no group (split / tabs) with less than two
# children, no split directly inside a split of the same orientation and no tab group directly inside a tab group
# (their children are merged into the parent instead).

def FindParent(root: LayoutNode, node: LayoutNode) -> tuple[Optional[GroupNode], int]:
	""" Returns the group (split or tabs) containing `node` and its index there; (None, -1) for the root (or if not found). """
	for candidate in IterNodes(root):
		if IsGroupNode(candidate):
			for idx, child in enumerate(candidate.children):
				if child is node:
					return candidate, idx
	return None, -1

def IsInTabs(root: LayoutNode, node: LayoutNode) -> bool:
	""" Whether the node is a tab of a tab group. """
	return isinstance(FindParent(root, node)[0], TabsNode)

def _replaceNode(page: 'Page', old: LayoutNode, new: LayoutNode) -> None:
	if page.root is old:
		page.root = new
		return
	parent, idx = FindParent(page.root, old)
	if parent is not None:
		parent.children[idx] = new

def NormalizeLayout(node: LayoutNode) -> LayoutNode:
	""" Returns the normalized tree: single-child groups are replaced by their child, splits nested in a split of the
	same orientation are merged into it (their sizes are dropped, the space is shared equally), and tab groups nested
	in a tab group are merged into it (keeping their tab titles). """
	if isinstance(node, PanelNode):
		return node
	if isinstance(node, TabsNode):
		node.FitTitles()
		tabs: list[LayoutNode] = list()
		titles: list[str] = list()
		for child, title in zip(map(NormalizeLayout, node.children), node.titles):
			if isinstance(child, TabsNode):
				tabs.extend(child.children)
				titles.extend(child.titles)
			else:
				tabs.append(child)
				titles.append(title)
		if len(tabs) == 1:
			return tabs[0]
		node.children, node.titles = tabs, titles
		return node
	children: list[LayoutNode] = list()
	merged: bool = False
	for child in map(NormalizeLayout, node.children):
		if isinstance(child, SplitNode) and child.orientation == node.orientation:
			children.extend(child.children)
			merged = True
		else:
			children.append(child)
	if len(children) == 1:
		return children[0]
	node.children = children
	if merged or len(node.sizes) != len(children):
		node.sizes = []
	return node

def InsertNextTo(page: 'Page', target: LayoutNode, newNode: LayoutNode, orientation: str) -> None:
	""" Places `newNode` right of ('h') or below ('v') `target`, or as the tab after it ('tabs'): within target's
	group if it is of that kind, otherwise target and the new node get a new group of that kind. """
	parent, idx = FindParent(page.root, target)
	if orientation == TabsNode.TYPE:
		if isinstance(parent, TabsNode):
			parent.FitTitles()
			parent.children.insert(idx + 1, newNode)
			parent.titles.insert(idx + 1, '')
		else:
			_replaceNode(page, target, TabsNode([target, newNode]))
	elif isinstance(parent, SplitNode) and parent.orientation == orientation:
		parent.children.insert(idx + 1, newNode)
		parent.sizes = []
	else:
		_replaceNode(page, target, SplitNode(orientation, [target, newNode]))
	page.root = NormalizeLayout(page.root)

def RemoveNode(page: 'Page', target: LayoutNode) -> bool:
	""" Removes a node from the page layout. The root can't be removed (remove the page instead). """
	parent, idx = FindParent(page.root, target)
	if parent is None:
		return False
	parent.children.pop(idx)
	if isinstance(parent, TabsNode):
		if idx < len(parent.titles):
			parent.titles.pop(idx)
	else:
		parent.sizes = []
	page.root = NormalizeLayout(page.root)
	return True

def MoveNode(page: 'Page', target: LayoutNode, delta: int) -> bool:
	""" Moves a node within its group (towards the start for delta < 0). """
	parent, idx = FindParent(page.root, target)
	newIdx: int = idx + delta
	if parent is None or not (0 <= newIdx < len(parent.children)):
		return False
	parent.children.insert(newIdx, parent.children.pop(idx))
	if isinstance(parent, TabsNode):
		parent.FitTitles()
		parent.titles.insert(newIdx, parent.titles.pop(idx))
	elif len(parent.sizes) == len(parent.children):
		parent.sizes.insert(newIdx, parent.sizes.pop(idx))
	return True

def FlipSplit(page: 'Page', split: SplitNode) -> None:
	""" Switches a split between side by side and stacked. """
	split.orientation = 'v' if split.orientation == 'h' else 'h'
	page.root = NormalizeLayout(page.root)

def ConvertGroup(page: 'Page', group: GroupNode) -> LayoutNode:
	""" Turns a split into a tab group (same children) and a tab group into a side by side split. The tab titles are
	dropped when converting to a split. Returns the node that replaced the group (after normalization it may be a
	group the converted one was merged into). """
	newGroup: GroupNode
	if isinstance(group, SplitNode):
		newGroup = TabsNode(group.children)
	else:
		newGroup = SplitNode('h', group.children)
	_replaceNode(page, group, newGroup)
	page.root = NormalizeLayout(page.root)
	if any(node is newGroup for node in IterNodes(page.root)):
		return newGroup
	parent, _ = FindParent(page.root, newGroup.children[0]) if newGroup.children else (None, -1)
	return parent or page.root

def SetTabTitle(page: 'Page', target: LayoutNode, title: str) -> bool:
	""" Sets the tab title of a node in a tab group ('' -> the default title). """
	parent, idx = FindParent(page.root, target)
	if not isinstance(parent, TabsNode):
		return False
	parent.FitTitles()
	parent.titles[idx] = title
	return True

def GetTabTitle(page: 'Page', target: LayoutNode) -> str:
	parent, idx = FindParent(page.root, target)
	return parent.GetTitle(idx) if isinstance(parent, TabsNode) else ''

##############################################################################
################################# Workspace ##################################
##############################################################################

class Page:
	""" A main window tab. """
	def __init__(self, pageID: str, root: LayoutNode, title: str = '', color: str = '') -> None:
		self.id: str = pageID
		self.root: LayoutNode = root
		self.title: str = title  # '' -> default title (derived from the panels)
		self.color: str = color  # '' -> default; otherwise a color understood by QColor, e.g. '#e06c75'

	def Serialize(self) -> dict[str, Any]:
		return {'id': self.id, 'title': self.title, 'color': self.color, 'root': self.root.Serialize()}

	@staticmethod
	def Deserialize(data: Any) -> Optional[Page]:
		if not isinstance(data, dict):
			logger.error(f'Invalid workspace page: {data!r}')
			return None
		pageID, title, color = data.get('id'), data.get('title', ''), data.get('color', '')
		if not isinstance(pageID, str) or not pageID or not isinstance(title, str) or not isinstance(color, str):
			logger.error(f'Invalid workspace page: {data!r}')
			return None
		root: Optional[LayoutNode] = DeserializeNode(data.get('root'))
		if root is None:
			return None
		return Page(pageID, NormalizeLayout(root), title, color)

class Workspace:
	""" What the main window shows: an ordered list of pages, plus the menu items. """

	def __init__(self, uid: str = '', name: str = '', pages: list[Page] | None = None, menuItems: list[str] | None = None,
			  origin: str = ORIGIN_USER, templateUID: str = '', legacyID: str = '', pluginID: str = '') -> None:
		self.uid: str = uid
		self.name: str = name
		self.pages: list[Page] = list(pages or [])
		# None -> automatic: the menu items of all softwares shown by the panels; a list -> exactly these menu item UIDs
		self.menuItems: list[str] | None = None if menuItems is None else list(menuItems)
		self.origin: str = origin
		self.templateUID: str = templateUID  # for user copies of a template: the template they were created from
		self.legacyID: str = legacyID  # templates: the plugin-local workspace ID (what plugins know, see GetID)
		self.pluginID: str = pluginID  # templates: the plugin that registered the workspace

		# Templates only (not persisted): page IDs in the tab order of the pre-1 main window (used for migrating the
		# persisted index of the last opened tab), see FromLegacy.
		self.legacyTabOrder: list[str] = []

	# ----------------------------- Identity -----------------------------
	def GetUID(self) -> str:
		""" The namespaced unique workspace ID, e.g. 'plugin:<pluginID>:<wsID>' or 'user:<hex>'. """
		return self.uid

	def GetID(self) -> str:
		""" Kept for plugins (GetQAVMCurrentWorkspaceId): the plugin-local ID for templates, the UID otherwise. """
		return self.legacyID or self.uid

	def GetName(self) -> str:
		return self.name

	def GetOrigin(self) -> str:
		return self.origin

	def IsTemplate(self) -> bool:
		return self.origin == ORIGIN_TEMPLATE

	def GetPluginID(self) -> str:
		return self.pluginID

	def GetTemplateUID(self) -> str:
		return self.templateUID

	def IsEmpty(self) -> bool:
		return not self.pages and not self.menuItems

	# ----------------------------- Content -----------------------------
	def GetPages(self) -> list[Page]:
		return self.pages

	def GetPage(self, pageID: str) -> Optional[Page]:
		return next((page for page in self.pages if page.id == pageID), None)

	def IterPanels(self) -> Iterator[PanelNode]:
		for page in self.pages:
			yield from IterPanels(page.root)

	def GetPanel(self, panelID: str) -> Optional[PanelNode]:
		return next((panel for panel in self.IterPanels() if panel.id == panelID), None)

	def GetPanelSourceUIDs(self) -> list[str]:
		""" All source view UIDs of all panels, in order, without duplicates. """
		return list(dict.fromkeys(source for panel in self.IterPanels() for source in panel.sources))

	def GetMenuItemUIDs(self) -> list[str]:
		""" The menu item UIDs of the workspace: the explicit list, or (automatic) those of the softwares shown. """
		if self.menuItems is not None:
			return list(self.menuItems)
		swHandlers, _ = ResolveSoftwareHandlersOfUIDs(self.GetPanelSourceUIDs())
		return [f'{swHandler.pluginID}#{swHandler.GetID()}#{key}' for swHandler in swHandlers for key in swHandler.GetMenuItems()]

	def GetMenuItems(self) -> dict[SoftwareHandler, list[str]]:  # -> {SoftwareHandler: [menuItemUIDs]}
		""" Menu items grouped by software handler (in order). """
		items: dict[SoftwareHandler, list[str]] = dict()
		for menuItemUID in self.GetMenuItemUIDs():
			swHandlers, _ = ResolveSoftwareHandlersOfUIDs([menuItemUID])
			if swHandlers:
				items.setdefault(swHandlers[0], []).append(menuItemUID)
		return items

	def GetSourceSoftwareHandlers(self) -> tuple[list[SoftwareHandler], set[str]]:
		""" The softwares the workspace shows (panels and menu items), and the UIDs that could not be resolved. """
		return ResolveSoftwareHandlersOfUIDs(self.GetPanelSourceUIDs() + self.GetMenuItemUIDs())

	def GetScanSoftwareHandlers(self) -> tuple[list[SoftwareHandler], set[str]]:
		""" The softwares to scan: the shown ones plus the closure of their software interface dependencies. """
		handlers, notFound = self.GetSourceSoftwareHandlers()
		expanded, depsNotFound = ExpandSoftwareInterfaceDependencies(handlers)
		return expanded, notFound | depsNotFound

	# ----------------------------- (De)serialization -----------------------------
	def Serialize(self) -> dict[str, Any]:
		return {
			'uid': self.uid,
			'name': self.name,
			'origin': self.origin,
			'templateUID': self.templateUID,
			'menuItems': None if self.menuItems is None else list(self.menuItems),
			'pages': [page.Serialize() for page in self.pages],
		}

	@staticmethod
	def Deserialize(data: Any) -> Optional[Workspace]:
		""" Deserializes a user workspace. Returns None if the data is invalid. """
		if not isinstance(data, dict):
			logger.error(f'Invalid workspace data: {data!r}')
			return None
		uid, name, templateUID, menuItems = data.get('uid'), data.get('name'), data.get('templateUID', ''), data.get('menuItems')
		if not isinstance(uid, str) or not uid.startswith(UID_PREFIX_USER) or not isinstance(name, str) or not name \
				or not isinstance(templateUID, str):
			logger.error(f'Invalid workspace data: {data!r}')
			return None
		if menuItems is not None and (not isinstance(menuItems, list) or not all(isinstance(m, str) for m in menuItems)):
			logger.error(f'Invalid workspace menu items, using automatic ones: {menuItems!r}')
			menuItems = None
		pagesData = data.get('pages', [])
		pages: list[Page] = [page for page in map(Page.Deserialize, pagesData if isinstance(pagesData, list) else []) if page is not None]
		workspace = Workspace(uid, name, pages, menuItems, ORIGIN_USER, templateUID)
		workspace._ensureUniqueIDs()
		return workspace

	def Clone(self, uid: str, name: str) -> Workspace:
		""" Returns a user copy of this workspace with the given UID and name (same page/panel IDs). """
		clone: Workspace = Workspace(uid, name,
							   [Page.Deserialize(page.Serialize()) for page in self.pages],
							   self.menuItems, ORIGIN_USER,
							   templateUID=self.uid if self.IsTemplate() else self.templateUID)
		clone.pages = [page for page in clone.pages if page is not None]
		return clone

	def _ensureUniqueIDs(self) -> None:
		""" Page IDs and panel IDs must be unique within a workspace (they key the persisted UI state). """
		seenPages: set[str] = set()
		for page in self.pages:
			if page.id in seenPages:
				page.id = MakeNodeID()
			seenPages.add(page.id)
		seenNodes: set[str] = set()  # node IDs (they key the table states, the splitter sizes and the current tabs)
		for page in self.pages:
			for node in IterNodes(page.root):
				if node.id in seenNodes:
					node.id = MakeNodeID()
				seenNodes.add(node.id)

	@staticmethod
	def FromLegacy(pluginID: str, legacy: QAVMWorkspace) -> Workspace:
		""" Creates the template of a plugin-registered workspace: one page per view (in the registered order), each
		with a single-source panel. Page and panel IDs are the view UIDs, so the UI state persisted for the view
		(keyed by the view UID before workspaces had pages) still applies. The menu items are taken as registered. """
		pages: list[Page] = list()
		menuItems: list[str] = list()
		for itemUID in legacy.items:
			if kind := PanelKindOfViewUID(itemUID):
				if any(page.id == itemUID for page in pages):
					continue  # listed twice (e.g. by overlapping wildcards)
				pages.append(Page(itemUID, PanelNode(itemUID, kind, [itemUID])))
			elif itemUID not in menuItems:
				menuItems.append(itemUID)
		workspace = Workspace(MakeTemplateUID(pluginID, legacy.GetID()), legacy.GetName() or legacy.GetID(), pages, menuItems,
							  ORIGIN_TEMPLATE, legacyID=legacy.GetID(), pluginID=pluginID)

		# The pre-pages main window inserted every view at tab index 0, grouped by type (tiles, table, custom) and
		# software, which reversed the order. Remember that order to map the persisted tab index to a page.
		def grouped(uids: list[str]) -> list[str]:
			groups: dict[str, list[str]] = dict()
			for uid in uids:
				groups.setdefault(UID.FetchPluginSoftwareID(uid) or '', []).append(uid)
			return [uid for group in groups.values() for uid in group]
		workspace.legacyTabOrder = list(reversed(grouped(legacy.tiles) + grouped(legacy.table) + grouped(legacy.custom)))
		return workspace

##############################################################################
############################# Workspace manager ##############################
##############################################################################

class WorkspaceManager:
	""" Owns the workspace templates (from plugins) and the user workspaces (persisted in a JSON file). """

	def __init__(self, pluginManager: PluginManager, qavmSettings: 'QAVMGlobalSettings', dataFilePath: Path) -> None:
		self.pluginManager: PluginManager = pluginManager
		self.qavmSettings: 'QAVMGlobalSettings' = qavmSettings
		self.dataFilePath: Path = dataFilePath

		self.templates: dict[str, Workspace] = dict()  # uid -> template, in plugin and registration order
		self.userWorkspaces: dict[str, Workspace] = dict()  # uid -> user workspace, in creation order

		self._buildTemplates()
		self.Load()
		self.MigrateLegacySettings()

	# ----------------------------- Queries -----------------------------
	def GetTemplates(self, pluginID: str = '') -> list[Workspace]:
		""" Workspace templates (of the given plugin, or of all plugins). """
		return [ws for ws in self.templates.values() if not pluginID or ws.GetPluginID() == pluginID]

	def GetUserWorkspaces(self) -> list[Workspace]:
		return list(self.userWorkspaces.values())

	def GetAll(self) -> list[Workspace]:
		return self.GetTemplates() + self.GetUserWorkspaces()

	def Resolve(self, uid: str) -> Optional[Workspace]:
		""" Returns the workspace with the given namespaced UID, None if unknown. """
		return self.templates.get(uid) or self.userWorkspaces.get(uid)

	def GetOriginLabel(self, workspace: Workspace) -> str:
		""" A short label telling where the workspace comes from (plugin name, or 'User'). """
		if workspace.IsTemplate():
			plugin: QAVMPlugin | None = self.pluginManager.GetPlugin(workspace.GetPluginID())
			return plugin.GetName() if plugin else workspace.GetPluginID()
		return 'User'

	# ----------------------------- User workspaces -----------------------------
	def AddUserWorkspace(self, workspace: Workspace, save: bool = True) -> Workspace:
		if not workspace.GetUID().startswith(UID_PREFIX_USER):
			workspace.uid = MakeUserUID()
		workspace.origin = ORIGIN_USER
		workspace._ensureUniqueIDs()
		self.userWorkspaces[workspace.GetUID()] = workspace
		if save:
			self.Save()
		return workspace

	def Duplicate(self, workspace: Workspace, name: str = '') -> Workspace:
		""" Creates (and stores) a user copy of the given workspace. The copy keeps the page/panel IDs, and the
		persisted UI state (table sorting, column widths, last opened page) is copied along. """
		copyWorkspace: Workspace = workspace.Clone(MakeUserUID(), name or self._uniqueName(f'{workspace.GetName()} (copy)'))
		self.AddUserWorkspace(copyWorkspace)
		state: dict = self.qavmSettings.GetWorkspaceState(workspace.GetUID())
		if state:
			self.qavmSettings.SetWorkspaceState(copyWorkspace.GetUID(), copy.deepcopy(state))
			self.qavmSettings.Save()
		return copyWorkspace

	def EnsureEditable(self, workspace: Workspace) -> Workspace:
		""" Copy-on-write: returns the workspace itself if it is a user workspace, otherwise a new user copy of it. """
		if not workspace.IsTemplate():
			return workspace
		return self.Duplicate(workspace)

	def CreateEditableCopy(self, original: Optional[Workspace]) -> Workspace:
		""" Returns a (not yet stored) working copy for an editor: of a user workspace (same UID), of a template (new UID
		and name), or a new empty workspace (original None). Store it with CommitEdited(). """
		if original is None:
			return Workspace(MakeUserUID(), self._uniqueName('New workspace'), [], None, ORIGIN_USER)
		if original.IsTemplate():
			return original.Clone(MakeUserUID(), self._uniqueName(f'{original.GetName()} (copy)'))
		return original.Clone(original.GetUID(), original.GetName())

	def CommitEdited(self, original: Optional[Workspace], edited: Workspace) -> Workspace:
		""" Stores a workspace edited from CreateEditableCopy(original): replaces the user workspace it was made from,
		or adds it as a new user workspace (for a template, the template's UI state is copied along). """
		edited.origin = ORIGIN_USER
		edited._ensureUniqueIDs()
		if original is not None and not original.IsTemplate() and original.GetUID() in self.userWorkspaces:
			edited.uid = original.GetUID()
			self.userWorkspaces[edited.uid] = edited  # keeps its position
			self.Save()
			return edited
		if not edited.GetUID().startswith(UID_PREFIX_USER) or edited.GetUID() in self.userWorkspaces:
			edited.uid = MakeUserUID()
		self.AddUserWorkspace(edited)
		if original is not None and original.IsTemplate():
			edited.templateUID = original.GetUID()
			self.Save()
			if state := self.qavmSettings.GetWorkspaceState(original.GetUID()):
				self.qavmSettings.SetWorkspaceState(edited.GetUID(), copy.deepcopy(state))
				self.qavmSettings.Save()
		return edited

	def Rename(self, uid: str, name: str) -> bool:
		workspace: Workspace | None = self.userWorkspaces.get(uid)
		if workspace is None or not name:
			return False
		workspace.name = name
		self.Save()
		return True

	def Delete(self, uid: str) -> bool:
		""" Deletes a user workspace (templates can't be deleted), and its favorite entry and UI state. """
		if self.userWorkspaces.pop(uid, None) is None:
			return False
		self.Save()
		favorites: list[str] = self.qavmSettings.GetFavoriteWorkspaceIDs()
		if uid in favorites:
			self.qavmSettings.SetFavoriteWorkspaceIDs([f for f in favorites if f != uid])
		self.qavmSettings.RemoveWorkspaceState(uid)
		if self.qavmSettings.GetWorkspaceLastUID() == uid:
			self.qavmSettings.SetWorkspaceLastUID('')
		self.qavmSettings.Save()
		return True

	def _uniqueName(self, name: str) -> str:
		names: set[str] = {ws.GetName() for ws in self.GetAll()}
		if name not in names:
			return name
		i: int = 2
		while f'{name} {i}' in names:
			i += 1
		return f'{name} {i}'

	# ----------------------------- Persistence -----------------------------
	def Load(self) -> None:
		self.userWorkspaces = dict()
		if not self.dataFilePath.exists():
			return
		try:
			data = json.loads(self.dataFilePath.read_text(encoding='utf-8'))
		except (OSError, json.JSONDecodeError) as e:
			logger.error(f'Failed to read workspaces from {self.dataFilePath}: {e}')
			return
		if not isinstance(data, dict) or not isinstance(data.get('workspaces'), list):
			logger.error(f'Invalid workspaces file: {self.dataFilePath}')
			return
		schemaVersion = data.get('schemaVersion', 0)
		if isinstance(schemaVersion, int) and schemaVersion > WORKSPACES_SCHEMA_VERSION:
			logger.warning(f'Workspaces file {self.dataFilePath} has a newer schema ({schemaVersion}), loading what is understood')
		for wsData in data['workspaces']:
			if (workspace := Workspace.Deserialize(wsData)) is not None:
				self.userWorkspaces[workspace.GetUID()] = workspace

	def Save(self) -> None:
		data: dict[str, Any] = {
			'schemaVersion': WORKSPACES_SCHEMA_VERSION,
			'workspaces': [ws.Serialize() for ws in self.userWorkspaces.values()],
		}
		try:
			self.dataFilePath.parent.mkdir(parents=True, exist_ok=True)
			tmpPath: Path = self.dataFilePath.with_name(self.dataFilePath.name + '.tmp')
			tmpPath.write_text(json.dumps(data, indent=4), encoding='utf-8')
			os.replace(tmpPath, self.dataFilePath)  # atomic: never leaves a half-written file behind
		except OSError as e:
			logger.error(f'Failed to save workspaces to {self.dataFilePath}: {e}')

	# ----------------------------- Templates -----------------------------
	def _buildTemplates(self) -> None:
		self.templates = dict()
		for plugin in self.pluginManager.GetPlugins():
			for legacy in plugin.GetWorkspaces():
				try:
					template: Workspace = Workspace.FromLegacy(plugin.GetUID(), legacy)
				except Exception:
					logger.exception(f'Failed to create the template of workspace "{legacy.GetID()}" of plugin {plugin.GetUID()}')
					continue
				if template.GetUID() in self.templates:
					logger.error(f'Duplicate workspace "{legacy.GetID()}" in plugin {plugin.GetUID()}, skipping')
					continue
				self.templates[template.GetUID()] = template

	def _templateForLegacyID(self, legacyID: str, pluginHint: str = '') -> Optional[Workspace]:
		""" Finds the template of a plugin-local workspace ID (as persisted before workspace UIDs were namespaced). """
		candidates: list[Workspace] = [ws for ws in self.templates.values() if ws.legacyID == legacyID]
		if pluginHint:
			preferred: list[Workspace] = [ws for ws in candidates if ws.GetPluginID() == pluginHint]
			candidates = preferred or candidates
		return candidates[0] if candidates else None

	# ----------------------------- Migration -----------------------------
	def MigrateLegacySettings(self) -> None:
		""" Converts the workspace related settings persisted before workspaces had namespaced UIDs and pages:
		- 'workspace_last' (a snapshot of the workspace) -> 'workspace_last_uid' (a reference to it),
		- favorites: plugin-local workspace IDs -> UIDs,
		- per-workspace UI state: keyed by UID; the index of the last opened tab -> the ID of the last opened page
		  (table states are keyed by the view UID, which is also the panel ID of templates: no conversion needed).
		Idempotent: entries that can't be resolved (e.g. plugin not loaded) are kept as they are and retried later. """
		settings = self.qavmSettings
		changed: bool = False

		legacyLast: dict = settings.GetLegacyWorkspaceLast()
		if legacyLast:
			if not settings.GetWorkspaceLastUID():
				legacyID = legacyLast.get('id', '')
				ids = legacyLast.get('ids', [])
				pluginHint: str = (UID.FetchPluginID(ids[0]) or '') if isinstance(ids, list) and ids and isinstance(ids[0], str) else ''
				if isinstance(legacyID, str) and (template := self._templateForLegacyID(legacyID, pluginHint)):
					settings.SetWorkspaceLastUID(template.GetUID())
			settings.ClearLegacyWorkspaceLast()
			changed = True

		favorites: list[str] = settings.GetFavoriteWorkspaceIDs()
		migratedFavorites: list[str] = list()
		for favorite in favorites:
			if isinstance(favorite, str) and not IsNamespacedWorkspaceUID(favorite) and (template := self._templateForLegacyID(favorite)):
				favorite = template.GetUID()
			if favorite not in migratedFavorites:
				migratedFavorites.append(favorite)
		if migratedFavorites != favorites:
			settings.SetFavoriteWorkspaceIDs(migratedFavorites)
			changed = True

		states: dict = settings.GetAllWorkspaceStates()
		migratedStates: dict = dict()
		for key, state in states.items():
			if not IsNamespacedWorkspaceUID(key) and (template := self._templateForLegacyID(key)):
				key = template.GetUID()
				if isinstance(state, dict):
					state = dict(state)
					tabIndex = state.pop('last_opened_tab', None)
					if isinstance(tabIndex, int) and 0 <= tabIndex < len(template.legacyTabOrder) and 'last_opened_page' not in state:
						state['last_opened_page'] = template.legacyTabOrder[tabIndex]
				if key in migratedStates or key in states:
					continue  # already migrated earlier: don't overwrite newer state
			migratedStates[key] = state
		if migratedStates != states:
			settings.SetAllWorkspaceStates(migratedStates)
			changed = True

		if changed:
			settings.Save()
