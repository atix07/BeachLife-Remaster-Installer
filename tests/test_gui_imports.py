"""The GUI must be importable headlessly and contain no install logic.

The install path is proven byte-for-byte by `tests/test_install_fidelity.py`,
which drives `installer.cli`. A GUI that built its own step list, or called
tools directly, would be a second path that proof does not cover -- so these
tests check that every GUI module stays a shell.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "installer"
GUI = PACKAGE / "gui.py"
# Every window module, found rather than listed: a stage 4 gui_*.py is
# guarded from the moment it exists. gui.py first.
MODULES = tuple(sorted((p.name for p in PACKAGE.glob("gui*.py")),
                       key=lambda n: (n != "gui.py", n)))


def test_the_guard_finds_every_window_module():
    assert MODULES[0] == "gui.py"
    assert {"gui.py", "gui_widgets.py", "gui_art.py",
            "gui_fonts.py"} <= set(MODULES)


def _imports(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found |= {f"{node.module}.{a.name}" for a in node.names}
    return found


def test_the_window_reads_no_backup_and_imports_no_wine():
    """M6: what Uninstall may do comes from the View (launcher_state);
    PLAY's errors are launch's to catch. gui.py imports neither module."""
    found = _imports(_tree("gui.py"))
    for name in ("installer.backup", "installer.wine"):
        assert name not in found, name


def _tree(name):
    return ast.parse((PACKAGE / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def source():
    return GUI.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def tree(source):
    return ast.parse(source)


def test_gui_module_imports():
    pytest.importorskip("tkinter")      # no tkinter in the Linux test Python
    import installer.gui                                    # noqa: F401
    import installer.gui_widgets                            # noqa: F401


@pytest.mark.parametrize("name", MODULES)
def test_gui_does_not_invoke_tools(name):
    tree = _tree(name)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "run_tool" not in names | attrs, (
        f"{name} must not invoke tools; that belongs in the orchestrator")


@pytest.mark.parametrize("name", MODULES)
def test_gui_does_not_build_the_step_list(name):
    for node in ast.walk(_tree(name)):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "build"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "steps"):
            pytest.fail(f"{name} must not call steps.build(); "
                        "runner.install owns the sequence")


def test_gui_delegates_to_the_runner(source):
    for expected in ("runner.install", "runner.restore", "runner.reconfigure",
                     "runner.apply_kind"):
        assert expected in source, f"the GUI should go through {expected}"


def test_gui_reads_the_folder_through_launcher_state(source):
    """The folder's state comes from launcher_state.classify (preflight plus
    the manifest), never from the window's own reading of the folder."""
    for expected in ("launcher_state.classify", "launcher_state.check_disc"):
        assert expected in source, f"the GUI should go through {expected}"
    assert "preflight.check" not in source


def test_gui_plays_through_launch_and_has_no_subprocess(source, tree):
    """PLAY goes through launch.check / launch.start (the platform's
    start_game owns the hand-off to the player); the window starts no
    processes of its own."""
    assert "launch.check" in source and "launch.start" in source
    assert "launch_as_player" not in source
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "subprocess" not in imported
    assert "subprocess" not in {n.id for n in ast.walk(tree)
                                if isinstance(n, ast.Name)}


def test_gui_never_touches_widgets_from_the_worker_thread(source, tree):
    """tkinter is not thread-safe; the worker must post to the queue instead."""
    thread_targets = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "Thread"
    ]
    assert thread_targets, "the work should run off the main thread"
    assert "self.messages.put" in source
    assert "configure" in source


@pytest.mark.parametrize("name", MODULES[1:])
def test_only_the_window_starts_threads(name):
    """The worker thread is the window's; the widget, art and font modules
    run on the Tk thread only."""
    for node in ast.walk(_tree(name)):
        if isinstance(node, ast.Attribute) and node.attr == "Thread":
            pytest.fail(f"{name} must not start threads")


def test_every_option_is_exposed(source):
    """A checkbox missing here means an option nobody can reach."""
    from installer.steps import Options

    for field in Options.__dataclass_fields__:
        # `target` is a command-line choice (the Wine target); the window
        # always installs for the system it runs on.
        assert (f"{field}_var" in source
                or field in ("resolution", "target")), (
            f"steps.Options.{field} has no control in the GUI")
    assert "res_var" in source


def test_the_resolution_list_comes_from_steps(source):
    assert "steps.SLOTS" in source, (
        "hardcoding the list would let it drift from the binary slots")
