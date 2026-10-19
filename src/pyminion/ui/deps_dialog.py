"""Dependency tree: what each add-on needs and where it comes from, and what uses each library."""

from collections.abc import Iterable, Mapping

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pyminion.core.deps import (
    DepGraph,
    DepNode,
    DepState,
    LibraryUsage,
    ProviderInfo,
    Requirement,
    Shadowed,
    dependency_tree,
    library_usage,
    shadowed_libraries,
)

PROBLEM_COLOR = "#d9534f"
WARNING_COLOR = "#e69500"
NOTE_COLOR = "#5b7db1"
PROBLEM_ROLE = Qt.ItemDataRole.UserRole + 1  # True on items (or descendants) with a problem
TOP_DIR_ROLE = Qt.ItemDataRole.UserRole + 2  # top-level folder of an add-on item


def _version(provider: ProviderInfo | None) -> str:
    return "" if provider is None or provider.addon_version is None else str(provider.addon_version)


class DependencyDialog(QDialog):
    def __init__(
        self,
        graph: DepGraph,
        display_names: Mapping[str, str],
        parent: QWidget | None = None,
        focus_dirs: Iterable[str] = (),
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Dependencies")
        self.resize(900, 650)
        self._graph = graph
        self._names = display_names
        self._shadowed = {s.standalone: s for s in shadowed_libraries(graph)}

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by add-on or library name")
        self.filter.setClearButtonEnabled(True)
        self.problems_only = QCheckBox("Problems only")
        top = QHBoxLayout()
        top.addWidget(self.filter, 1)
        top.addWidget(self.problems_only)

        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)

        self.addons_tree = self._make_tree(["Add-on / needs", "AddOnVersion", "Comes from"])
        self.libraries_tree = self._make_tree(["Library / used by", "AddOnVersion", "Details"])
        self.tabs = QTabWidget()
        self.tabs.addTab(self.addons_tree, "Add-ons")
        self.tabs.addTab(self.libraries_tree, "Libraries")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.summary)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(buttons)

        self._fill_addons()
        self._fill_libraries()
        self._fill_summary()
        self.filter.textChanged.connect(self._apply_filter)
        self.problems_only.toggled.connect(self._apply_filter)
        self._focus(set(focus_dirs))

    # --- building -------------------------------------------------------------------------------

    @staticmethod
    def _make_tree(headers: list[str]) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setHeaderLabels(headers)
        tree.setColumnWidth(0, 360)
        tree.setColumnWidth(1, 110)
        tree.setUniformRowHeights(True)
        return tree

    def _name(self, top_dir: str) -> str:
        return self._names.get(top_dir, top_dir)

    def _where(self, provider: ProviderInfo) -> str:
        if provider.embedded:
            return f"bundled in {self._name(provider.top_dir)}"
        return "installed" if provider.name == provider.top_dir else f"in {provider.top_dir}"

    def _dependent(self, req: Requirement) -> str:
        if req.dependent.casefold() == req.top_dir.casefold():
            return self._name(req.top_dir)
        return f"{req.dependent} (in {self._name(req.top_dir)})"

    @staticmethod
    def _item(texts: list[str], color: str | None = None, tip: str = "") -> QTreeWidgetItem:
        item = QTreeWidgetItem(texts)
        if color:
            item.setForeground(2, QBrush(QColor(color)))
        if tip:
            for column in range(len(texts)):
                item.setToolTip(column, tip)
        return item

    def _dep_item(self, node: DepNode) -> QTreeWidgetItem:
        req = node.requirement
        label = req.name + ("  (optional)" if req.optional else "")
        needs = f"needs AddOnVersion ≥ {req.min_version}" if req.min_version else ""
        color, text = None, ""
        if node.state is DepState.MISSING:
            text = "not installed (optional)" if req.optional else "✗ missing"
            color = None if req.optional else PROBLEM_COLOR
        elif node.state is DepState.TOO_OLD:
            text = f"⚠ too old: {needs}"
            color = None if req.optional else WARNING_COLOR
        elif node.provider is not None:
            text = "✓ " + self._where(node.provider)
            if node.circular:
                text += " (circular, see above)"
        item = self._item([label, _version(node.provider), text], color, needs)
        item.setData(0, PROBLEM_ROLE, node.has_problem())
        for child in node.children:
            item.addChild(self._dep_item(child))
        return item

    def _fill_addons(self) -> None:
        tops = sorted(
            (p for p in self._graph.providers if not p.embedded),
            key=lambda p: self._name(p.top_dir).casefold(),
        )
        for provider in tops:
            nodes = dependency_tree(self._graph, provider)
            bundled = sorted(
                (p for p in self._graph.providers if p.embedded and p.top_dir == provider.top_dir),
                key=lambda p: p.name.casefold(),
            )
            problems = sum(n.has_problem() for n in nodes)
            if problems:
                status, color = f"{problems} problem{'s' if problems > 1 else ''}", PROBLEM_COLOR
            elif nodes:
                status, color = f"needs {len(nodes)}", None
            else:
                status, color = "no dependencies", None
            item = self._item(
                [self._name(provider.top_dir), _version(provider), status],
                color,
                f"Folder: {provider.top_dir}",
            )
            item.setData(0, TOP_DIR_ROLE, provider.top_dir)
            for node in nodes:
                item.addChild(self._dep_item(node))
            bundled_problem = False
            if bundled:
                group = self._item([f"Bundled ({len(bundled)})", "", "copies inside this folder"])
                for inner in bundled:
                    inner_nodes = dependency_tree(self._graph, inner)
                    inner_problem = any(n.has_problem() for n in inner_nodes)
                    bundled_problem = bundled_problem or inner_problem
                    child = self._item(
                        [inner.name, _version(inner), self._loaded_note(inner)],
                        NOTE_COLOR if self._graph.loaded(inner.name) is not inner else None,
                    )
                    child.setData(0, PROBLEM_ROLE, inner_problem)
                    for node in inner_nodes:
                        child.addChild(self._dep_item(node))
                    group.addChild(child)
                group.setData(0, PROBLEM_ROLE, bundled_problem)
                item.addChild(group)
            item.setData(0, PROBLEM_ROLE, bool(problems) or bundled_problem)
            self.addons_tree.addTopLevelItem(item)

    def _loaded_note(self, provider: ProviderInfo) -> str:
        loaded = self._graph.loaded(provider.name)
        if loaded is provider or loaded is None:
            return "the copy ESO loads"
        return f"not loaded: {self._where(loaded)} has {_version(loaded) or 'a newer version'}"

    def _fill_libraries(self) -> None:
        for usage in library_usage(self._graph):
            text, color, tip = self._usage_status(usage)
            item = self._item([usage.name, _version(usage.loaded), text], color, tip)
            item.setData(0, PROBLEM_ROLE, _usage_problem(usage))
            for provider in usage.providers:
                note = "the copy ESO loads" if provider is usage.loaded else "not loaded"
                if len(usage.providers) > 1:
                    item.addChild(
                        self._item(
                            [f"copy: {self._where(provider)}", _version(provider), note],
                            None if provider is usage.loaded else NOTE_COLOR,
                        )
                    )
            for req in usage.required_by:
                needs = f"requires ≥ {req.min_version}" if req.min_version else "requires it"
                ok = usage.loaded is not None and usage.loaded.satisfies(req.name, req.min_version)
                item.addChild(
                    self._item(
                        [self._dependent(req), "", needs if ok else f"⚠ {needs}"],
                        None if ok else (PROBLEM_COLOR if usage.missing else WARNING_COLOR),
                    )
                )
            for req in usage.optional_for:
                item.addChild(self._item([self._dependent(req), "", "optional"]))
            self.libraries_tree.addTopLevelItem(item)

    def _usage_status(self, usage: LibraryUsage) -> tuple[str, str | None, str]:
        if usage.missing:
            return "✗ missing", PROBLEM_COLOR, "Required, but no copy is installed"
        shadow = next((self._shadowed[p] for p in usage.providers if p in self._shadowed), None)
        if shadow is not None:
            return (
                self._shadow_text(shadow),
                NOTE_COLOR,
                (
                    "Informational. Keep the standalone copy if you might remove "
                    f"{self._name(shadow.bundled.top_dir)}."
                ),
            )
        parts = []
        if any(not p.embedded for p in usage.providers):
            parts.append("standalone")
        bundled = sorted({self._name(p.top_dir) for p in usage.providers if p.embedded})
        if bundled:
            parts.append("bundled in " + ", ".join(bundled))
        text = " + ".join(parts)
        if not usage.required_by:
            text += " · not required by any installed add-on" if usage.providers else ""
        return text, None, ""

    def _shadow_text(self, shadow: Shadowed) -> str:
        where = self._name(shadow.bundled.top_dir)
        if shadow.same_version:
            return f"ℹ same version also bundled in {where}"
        return (
            f"ℹ shadowed: the copy bundled in {where} is newer "
            f"({shadow.bundled.addon_version} > {shadow.standalone.addon_version}), so ESO loads it"
        )

    def _fill_summary(self) -> None:
        usages = library_usage(self._graph)
        missing = [u.name for u in usages if u.missing]
        too_old = [u.name for u in usages if _usage_problem(u) and not u.missing]
        parts = []
        if missing:
            parts.append("Missing: " + ", ".join(missing))
        if too_old:
            parts.append("Too old: " + ", ".join(too_old))
        shadowed = [s.standalone.name for s in self._shadowed.values() if not s.same_version]
        duplicates = [s.standalone.name for s in self._shadowed.values() if s.same_version]
        if shadowed:
            parts.append("Newer copy bundled in another add-on: " + ", ".join(shadowed))
        if duplicates:
            parts.append("Same version also bundled in another add-on: " + ", ".join(duplicates))
        self.summary.setText(
            "  ·  ".join(parts) if parts else "Every required dependency is installed."
        )

    # --- filtering / focus ----------------------------------------------------------------------

    def _apply_filter(self) -> None:
        text = self.filter.text().strip().casefold()
        problems = self.problems_only.isChecked()
        for tree in (self.addons_tree, self.libraries_tree):
            for i in range(tree.topLevelItemCount()):
                item = tree.topLevelItem(i)
                hidden = (problems and not item.data(0, PROBLEM_ROLE)) or (
                    bool(text) and not _matches(item, text)
                )
                item.setHidden(hidden)

    def _focus(self, dirs: set[str]) -> None:
        if not dirs:
            return
        first = None
        for i in range(self.addons_tree.topLevelItemCount()):
            item = self.addons_tree.topLevelItem(i)
            if item.data(0, TOP_DIR_ROLE) in dirs:
                item.setExpanded(True)
                item.setSelected(True)
                first = first or item
        if first is not None:
            self.addons_tree.scrollToItem(first)


def _usage_problem(usage: LibraryUsage) -> bool:
    """Required but missing, or the loaded copy is older than something requires."""
    loaded = usage.loaded
    if loaded is None:
        return usage.missing
    return any(not loaded.satisfies(r.name, r.min_version) for r in usage.required_by)


def _matches(item: QTreeWidgetItem, text: str) -> bool:
    if text in item.text(0).casefold():
        return True
    return any(_matches(item.child(i), text) for i in range(item.childCount()))
