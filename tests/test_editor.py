"""Checks of the editor's items, scene and commands, without a display.

Run with: .venv\\Scripts\\python.exe tests\\test_editor.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from PySide6.QtCore import QEvent, QMimeData, QPointF, QSettings, QSizeF, Qt
from PySide6.QtGui import QKeyEvent, QTextCursor, QTextFormat, QUndoStack
from PySide6.QtWidgets import QApplication

from editor.claude_runner import access_args
from editor.code_view import CodeView
from editor.commands import AddItemCommand, DeleteItemsCommand, MoveItemsCommand
from editor.export import issues_section, project_description
from editor.importer import graph_from_outline
from editor.items import (
    DEFAULT_KIND,
    CaseItem,
    EdgeItem,
    FileAccessItem,
    NodeItem,
    RegionItem,
    connection_error,
    make_node,
)
from editor.main_window import MainWindow
from editor.scene import EditorScene
from editor.source_map import tag_sections


def new_scene() -> tuple[EditorScene, QUndoStack]:
    stack = QUndoStack()
    return EditorScene(stack), stack


def assert_round_trip(scene: EditorScene) -> dict:
    """The file form of a scene, checked to load back the same."""
    data = scene.to_dict()
    other, _ = new_scene()
    other.load_dict(data)
    assert other.to_dict() == data
    return data


def test_connections() -> None:
    kinds = ("project_note", "data_input", "data_output", "algorithm", "tooling_note", "implementation_note")
    node = {kind: NodeItem(kind=kind) for kind in kinds}
    assert connection_error(node["data_output"], node["data_input"]) is None
    assert connection_error(node["data_output"], node["algorithm"]) is not None
    assert connection_error(node["algorithm"], node["data_input"]) is not None
    assert node["data_output"].kind.starts_edges
    for kind in kinds:
        if kind != "tooling_note":
            assert connection_error(node["tooling_note"], node[kind]) is None, kind
            assert connection_error(node[kind], node["tooling_note"]) is None, kind
    assert connection_error(node["implementation_note"], node["project_note"]) is not None


def test_decision() -> None:
    scene, stack = new_scene()
    decision, target = make_node("decision"), NodeItem("Target")
    target.setPos(0, 300)
    scene.add_item(decision)
    scene.add_item(target)
    yes, no = decision.cases
    assert yes.x() < no.x()
    assert connection_error(yes, target) is None and connection_error(decision, target) is not None
    assert connection_error(yes, decision) is not None  # also what a drop on a sibling case resolves to
    edge = EdgeItem(yes, target)
    scene.add_item(edge)

    # The file names the case as the edge's source and loads back the same.
    data = assert_round_trip(scene)
    assert [case["id"] for case in data["nodes"][0]["cases"]] == [yes.id, no.id]
    assert data["edges"][0]["source"] == yes.id

    # Reordering moves the case and its edge's start with it.
    start = edge.path().elementAt(0).x
    scene.set_cases(decision, [yes, no], [no, yes], "Reorder Cases")
    assert no.x() < yes.x() and edge.path().elementAt(0).x > start
    stack.undo()
    assert decision.cases == [yes, no] and edge.path().elementAt(0).x == start

    # Removing a case takes its edges along, in one undo step.
    extra = CaseItem("Maybe")
    scene.set_cases(decision, [yes, no], [yes, no, extra], "Add Case")
    assert extra.scene() is scene
    scene.set_cases(decision, [yes, no, extra], [no, extra], "Remove Case")
    assert yes.scene() is None and edge.scene() is None and target.edges == []
    stack.undo()
    assert decision.cases == [yes, no, extra] and edge.scene() is scene and target.edges == [edge]

    # Deleting the decision removes the edges of its cases.
    stack.push(DeleteItemsCommand(scene, [decision]))
    assert edge.scene() is None and yes.scene() is None
    stack.undo()
    assert edge.scene() is scene and yes.scene() is scene


def test_groups() -> None:
    scene, stack = new_scene()
    group, outside = make_node("group"), NodeItem("Outside")
    for item in (group, outside):
        stack.push(AddItemCommand(scene, item, "Add"))
    scene.enter_group(group)
    assert not outside.isVisible() and not group.isVisible()
    inner, inner2 = NodeItem("Inner"), NodeItem("Inner 2")
    for item in (inner, inner2):
        item.group = scene.current_group
        stack.push(AddItemCommand(scene, item, "Add"))
    edge = EdgeItem(inner, inner2)
    stack.push(AddItemCommand(scene, edge, "Add Connection"))
    assert inner.isVisible() and edge.isVisible() and edge.handles[0].isVisible()
    assert scene.visible_rect().contains(inner.sceneBoundingRect())
    scene.enter_group(None)
    assert outside.isVisible() and not inner.isVisible() and not edge.handles[0].isVisible()

    data = assert_round_trip(scene)
    assert {node["title"]: node.get("group") for node in data["nodes"]}["Inner"] == group.id

    # Deleting a group deletes what is inside, and leaves its canvas if that is the one shown.
    scene.enter_group(group)
    stack.push(DeleteItemsCommand(scene, [group]))
    assert scene.current_group is None and inner.scene() is None and edge.scene() is None
    stack.undo()
    assert inner.scene() is scene and edge.scene() is scene and not inner.isVisible()


def test_region() -> None:
    scene, stack = new_scene()
    region, on_it, beside = RegionItem(size=QSizeF(300, 200)), NodeItem("On it"), NodeItem("Beside")
    on_it.setPos(100, 100)
    beside.setPos(500, 100)
    for item in (region, on_it, beside):
        scene.add_item(item)
    assert region.members() == [on_it]

    # What the scene does for a drag of the selected region: the node on it follows, one command undoes both.
    region.carry(True)
    region.setPos(40, 0)
    region.carry(False)
    assert on_it.pos() == QPointF(140, 100) and beside.pos() == QPointF(500, 100)
    stack.push(MoveItemsCommand([(region, QPointF(0, 0), region.pos()), (on_it, QPointF(100, 100), on_it.pos())]))
    stack.undo()
    assert region.pos() == QPointF(0, 0) and on_it.pos() == QPointF(100, 100)

    scene.resize_region(region, region.geometry(), (QPointF(-20, 0), QSizeF(320, 200)))
    assert region.size == QSizeF(320, 200)
    stack.undo()
    assert region.geometry() == (QPointF(0, 0), QSizeF(300, 200))

    assert_round_trip(scene)


def test_issues() -> None:
    with tempfile.TemporaryDirectory() as folder:
        window = MainWindow(QSettings(str(Path(folder, "settings.ini")), QSettings.Format.IniFormat))
        scene = window._scene
        first, second = NodeItem("First"), NodeItem("Second")
        second.setPos(0, 300)
        scene.add_item(first)
        scene.add_item(second)
        path = Path(folder, "graph.pfg")
        assert window.save_file(path)

        # What _run_claude records and a parity check answers.
        window._run_path, window._run_text = path, project_description(scene.to_dict())
        window._show_result({
            "steps": [
                {"tag": first.id[:8], "status": "mismatch", "reason": "Differs."},
                {"tag": second.id[:8], "status": "unimplemented", "reason": ""},
            ],
            "other": ["stray code"],
        })
        report = json.loads(path.with_suffix(".issues").read_text(encoding="utf-8"))
        assert report["other"] == ["stray code"] and report["steps"][first.id[:8]]["reason"] == "Differs."
        assert (first.parity, second.parity) == ("mismatch", "unimplemented")

        # Changing a step hides its issue only; undoing the change shows it again.
        window._undo_stack.push(AddItemCommand(scene, EdgeItem(first, second), "Connect"))
        assert (first.parity, second.parity) == (None, "unimplemented")
        window._undo_stack.undo()
        assert first.parity == "mismatch"
        second._title.setPlainText("Second, renamed")
        scene.text_edited.emit()
        assert (first.parity, second.parity) == ("mismatch", None)
        # A generation is told the issues that still hold.
        assert issues_section(*window._issues()) == f"\nParity Issues:\n- [{first.id[:8]}] mismatch: Differs.\n- stray code\n"

        # A file edited by hand into nonsense shows nothing and breaks nothing.
        issues = path.with_suffix(".issues")
        good = issues.read_text(encoding="utf-8")
        for broken in ("[]", '{"steps": 1, "other": 2}', json.dumps({"steps": {first.id[:8]: {"status": ["x"]}, "zz": 3}})):
            issues.write_text(broken, encoding="utf-8")
            window._show_issues()
            assert first.parity is None and window._issues() == ({}, [])
        issues.write_text(good, encoding="utf-8")

        # The issues come back with the file, and a generation ends them.
        assert window.save_file(path) and window.open_file(path)
        reopened = {node.id: node.parity for node in window._nodes()}
        assert reopened == {first.id: "mismatch", second.id: None}
        window._show_result({"notes": []})
        assert not path.with_suffix(".issues").exists()
        window._update_code_view()  # what the end of the run does
        assert not any(node.parity for node in window._nodes())


def test_import() -> None:
    outline = {
        "nodes": [
            {"id": "pn", "type": "project_note", "title": "Counts words"},
            {"id": "in", "type": "data_input", "title": "Read file"},
            {"id": "d", "type": "decision", "title": "Empty?", "cases": [{"id": "y", "title": "yes"}, {"id": "n", "title": "no"}]},
            {"id": "g", "type": "group", "title": "Count"},
            {"id": "a", "type": "algorithm", "title": "Split", "group": "g"},
            {"id": "b", "type": "algorithm", "title": "Tally", "group": "g"},
            {"id": "out", "type": "data_output", "title": "Print"},
            {"id": "x", "type": "nonsense", "title": "Dropped"},
            {"id": "i", "type": "implementation_note", "title": "UTF-8 only"},
        ],
        "edges": [
            {"source": "in", "target": "d"},
            {"source": "y", "target": "out"},
            {"source": "n", "target": "g"},
            {"source": "g", "target": "out"},
            {"source": "a", "target": "b"},
            {"source": "b", "target": "a"},  # a loop
            {"source": "out", "target": "in"},  # allowed: an output read back
            {"source": "out", "target": "g"},  # not allowed
            {"source": "in", "target": "a"},  # leaves its canvas
            {"source": "d", "target": "out"},  # a decision's edges start at its cases
            {"source": "i", "target": "in"},  # turned around: a data input takes no incoming edges
        ],
        "regions": [{"id": "r", "title": "Counting", "members": ["a", "b"]}, {"id": "r2", "title": "Empty", "members": []}],
    }
    graph, dropped = graph_from_outline(outline)
    assert dropped == 5, dropped  # the unknown type, three edges, the empty logical group
    scene, _ = new_scene()
    scene.load_dict(graph)
    assert_round_trip(scene)
    titles = {node.title: node for node in scene.items() if isinstance(node, NodeItem)}
    assert all(len(node.id) == 32 for node in titles.values()) and len(titles) == 10  # with the two cases
    assert [edge.target for edge in titles["UTF-8 only"].edges] == [titles["UTF-8 only"]]
    assert titles["Split"].group is titles["Count"] and titles["Split"].pos() != titles["Tally"].pos()
    assert titles["Read file"].y() < titles["Empty?"].y() < titles["Print"].y()
    assert titles["Counts words"].x() < min(node.x() for node in titles.values() if "note" not in node.kind_key)
    region = next(item for item in scene.items() if isinstance(item, RegionItem))
    assert region.group is titles["Count"] and set(region.members()) == {titles["Split"], titles["Tally"]}
    assert "Program Flow:" in project_description(graph)

    with tempfile.TemporaryDirectory() as folder:
        window = MainWindow(QSettings(str(Path(folder, "settings.ini")), QSettings.Format.IniFormat))
        path = Path(folder, "repo.pfg")
        path.with_suffix(".issues").write_text('{"other": ["about an older graph"]}', encoding="utf-8")
        window._run_path = path  # what _import_project records
        window._show_result(outline)
        assert window._path == path and path.with_suffix(".pd").is_file()
        assert not path.with_suffix(".issues").exists()
        assert len(window._nodes()) == 8


def test_paste_plain() -> None:
    """Pasting formatted text into a title inserts only its plain text."""
    scene, _ = new_scene()
    node = make_node(DEFAULT_KIND, "A")
    scene.add_item(node)
    mime = QMimeData()
    mime.setHtml('<b style="color:red; font-size:30pt">bold</b>')
    mime.setText("bold")
    QApplication.clipboard().setMimeData(mime)
    text = node._title
    text.start_editing()
    cursor = text.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    text.setTextCursor(cursor)
    scene.sendEvent(text, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier))
    assert text.toPlainText() == "Abold", text.toPlainText()
    cursor = QTextCursor(text.document())
    cursor.movePosition(QTextCursor.MoveOperation.End)
    font = cursor.charFormat().font()
    assert not font.bold() and font.pointSizeF() != 30
    assert not cursor.charFormat().hasProperty(QTextFormat.Property.ForegroundBrush)
    QApplication.clipboard().clear()  # a QMimeData still on the clipboard crashes the exit


def test_code_view() -> None:
    """Tag comment lines are hidden, and Prev/Next centre each section of the selected node."""
    filler = [f"x = {n}" for n in range(60)]
    lines = ["# [abcdef12]", "a = 1", "# [abcdef12] end", *filler, "# [abcdef12]", "b = 2", "c = 3", "# [abcdef12] end", *filler]
    view = CodeView()
    view.resize(400, 300)
    view.show()
    path = Path("demo.py")
    view.set_files(Path("."), [(path, lines, sorted(tag_sections(lines), key=lambda s: s[1]))])
    document = view.document()
    base = 1  # block 0 is the path line
    assert not document.findBlockByNumber(base).isVisible()
    assert document.findBlockByNumber(base + 1).isVisible()
    view.highlight("abcdef12ffff")
    assert view._next.isEnabled()
    view._next.click()
    assert view._current == 1
    bar = view.verticalScrollBar()
    top = document.findBlockByNumber(base + 64).firstLineNumber()  # "b = 2"
    assert bar.value() < top and top + 2 <= bar.value() + bar.pageStep(), (bar.value(), top, bar.pageStep())
    assert abs((top - bar.value()) - (bar.pageStep() - 2) // 2) <= 1  # centred
    scroll = bar.value()
    view.highlight("abcdef12ffff")  # selecting again keeps the section in view instead of jumping to the first
    assert view._current == 1 and bar.value() == scroll
    view._hide.click()
    assert document.findBlockByNumber(base).isVisible()
    view._prev.click()
    assert view._current == 0
    view.highlight(None)
    assert not view._next.isEnabled()


def test_settings_nodes() -> None:
    """A project folder sets the root of the runs; a file access node blocks what its tree says."""
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder).resolve()
        project, other = base / "project", base / "other"
        for path in (project / "a.py", project / "secret" / "x.py", project / ".env", project / "node_modules" / "m.js", other / "o.py"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        scene, stack = new_scene()
        scene.base_dir = base
        assert scene.project_root() == base  # no project folder node: the graph's folder
        root = make_node("project_folder", "project")
        algorithm = make_node("algorithm")
        scene.add_item(root)
        scene.add_item(algorithm)
        assert connection_error(root, algorithm) is not None and connection_error(algorithm, root) is not None
        assert scene.project_root() == project

        access = make_node("file_access")
        assert isinstance(access, FileAccessItem)
        scene.add_item(access)
        assert connection_error(access, algorithm) is not None
        # Whitelisting a.py blocks the rest of the project folder, an unopened folder as a whole; the extra
        # folder, without marks, is given.
        access.set_access({"marks": {"a.py": "allow"}, "folders": [other.as_posix()]})
        blocked, extra = access.blocked()
        assert set(blocked) == {(project / "secret", True), (project / "node_modules", True), (project / ".env", False)}
        assert extra == [other]
        # A blacklisted folder with a whitelisted file in it: the file stays usable, the rest is blocked.
        access.set_access({"marks": {"": "deny", "secret/x.py": "allow"}, "folders": [other.as_posix()]})
        blocked, _ = access.blocked()
        assert (project / "secret", True) not in blocked and (project / "a.py", False) in blocked
        # A blacklisted extra folder is not given.
        access.set_access({"marks": {other.as_posix(): "deny"}, "folders": [other.as_posix()]})
        blocked, extra = access.blocked()
        assert blocked == [(other, True)] and extra == []

        # Clicks on an entry's mark go unmarked, whitelisted, blacklisted, unmarked.
        access.set_access({"marks": {}, "folders": [other.as_posix()]})
        env = next(item for item in access._items() if item.text(1) == ".env")
        assert access.blocked()[0] == []
        for mark in ("allow", "deny", None):
            access._clicked(env, 0)
            assert access.marks.get(".env") == mark
            assert env.text(0) == {"allow": "✓", "deny": "✗", None: ""}[mark]
        access._clicked(env, 0)
        access._clicked(env, 0)
        access._clicked(next(item for item in access._items() if item.text(1) == "secret"), 0)
        access._clicked(next(item for item in access._items() if item.text(1) == "secret"), 0)
        assert access.marks == {".env": "deny", "secret": "deny"}

        # The border resizes it, as one undo step.
        old = access.geometry()
        scene.resize_region(access, old, (old[0], QSizeF(500, 400)), "Resize File Access")
        assert access.tree_size == QSizeF(500, 400) and access.boundingRect().width() > 500
        stack.undo()
        assert access.geometry() == old
        stack.redo()

        args = access_args(*access.blocked())
        assert args[:2] == ["--add-dir", str(other)] and args[2] == "--settings"
        rules = json.loads(args[3])["permissions"]["deny"]
        drive = f"/{project.drive[0].lower()}" if project.drive else ""
        assert f"Read(/{drive}{project.as_posix()[len(project.drive):]}/secret/**)" in rules, rules
        assert any(rule.startswith("Edit(//") and rule.endswith("/.env)") for rule in rules)

        # Saved and loaded back alike; neither node is part of the project description.
        data = assert_round_trip(scene)
        assert "File Access" not in project_description(data) and "Project Folder" not in project_description(data)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    test_settings_nodes()
    test_issues()
    test_connections()
    test_decision()
    test_groups()
    test_region()
    test_import()
    test_paste_plain()
    test_code_view()
    print("ok")
