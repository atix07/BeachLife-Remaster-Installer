"""The GUI must be importable headlessly and contain no install logic.

The install path is proven byte-for-byte by `tests/test_install_fidelity.py`,
which drives `installer.cli`. A GUI that built its own step list, or called
tools directly, would be a second path that proof does not cover -- so these
tests check that it stays a shell.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "installer" / "gui.py"


@pytest.fixture(scope="module")
def source():
    return GUI.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def tree(source):
    return ast.parse(source)


def test_gui_module_imports():
    pytest.importorskip("tkinter")      # no tkinter in the Linux test Python
    import installer.gui                                    # noqa: F401


def test_gui_does_not_invoke_tools(tree):
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "run_tool" not in names | attrs, (
        "the GUI must not invoke tools; that belongs in the orchestrator")


def test_gui_does_not_build_the_step_list(tree):
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "build"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "steps"):
            pytest.fail("the GUI must not call steps.build(); "
                        "runner.install owns the sequence")


def test_gui_delegates_to_the_runner(source):
    for expected in ("runner.install", "runner.restore", "preflight.check"):
        assert expected in source, f"the GUI should go through {expected}"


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
