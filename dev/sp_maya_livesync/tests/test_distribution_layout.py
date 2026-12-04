# -*- coding: utf-8 -*-
"""配布フォルダ(sp_maya_livesync/)の構成と install.py のコピー元の検査。

2026.12.04 のフォルダ整理で、Maya 側のファイルを sp_maya_livesync/maya/ へ、
Painter プラグインを sp_maya_livesync/substance_painter/ へ移した。
install.py は maya/ からコピーする(無ければ従来どおり自分と同じフォルダ)。

install.py は maya.cmds を import するため、ここではソースを ast で読み、
定数と _find_source_dir() だけを取り出して検査する。
"""
from __future__ import annotations

import ast
import os

import _paths

INSTALL_PY = os.path.join(_paths.TOOL_DIR, "install.py")
UNINSTALL_PY = os.path.join(_paths.TOOL_DIR, "uninstall.py")


def _install_tree():
    with open(INSTALL_PY, encoding="utf-8") as f:
        return ast.parse(f.read())


def _constant(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} が install.py にありません")


def _find_source_dir_func():
    tree = _install_tree()
    func = next(n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == "_find_source_dir")
    ns = {"os": os, "MAYA_SUBDIR": _constant(tree, "MAYA_SUBDIR")}
    exec(compile(ast.Module(body=[func], type_ignores=[]), INSTALL_PY, "exec"), ns)
    return ns["_find_source_dir"]


def test_user_facing_top_level_is_minimal():
    entries = sorted(e for e in os.listdir(_paths.TOOL_DIR)
                     if not e.startswith(".") and e != "__pycache__")
    assert entries == ["README.md", "docs", "install.py", "maya",
                       "substance_painter", "uninstall.py"]


def test_every_file_install_copies_exists_in_maya_folder():
    tree = _install_tree()
    subdir = _constant(tree, "MAYA_SUBDIR")
    src = os.path.join(_paths.TOOL_DIR, subdir)
    names = [e["name"] for e in _constant(tree, "TOOL_FILES") + _constant(tree, "ICON_FILES")]
    missing = [n for n in names if not os.path.isfile(os.path.join(src, n))]
    assert missing == []


def test_maya_folder_has_nothing_install_would_skip():
    tree = _install_tree()
    listed = {e["name"] for e in _constant(tree, "TOOL_FILES") + _constant(tree, "ICON_FILES")}
    present = {n for n in os.listdir(_paths.MAYA_DIR)
               if os.path.isfile(os.path.join(_paths.MAYA_DIR, n))}
    assert present - listed == set()


def test_painter_plugin_is_a_package_under_substance_painter():
    assert os.path.isfile(os.path.join(_paths.SP_DIR, "sp_live_sync_plugin", "__init__.py"))


def test_find_source_dir_prefers_maya_subfolder(tmp_path):
    find = _find_source_dir_func()
    (tmp_path / "maya").mkdir()
    (tmp_path / "maya" / "maya_live_sync.py").write_text("", encoding="utf-8")
    assert find(str(tmp_path)) == os.path.join(str(tmp_path), "maya")


def test_find_source_dir_falls_back_to_flat_layout(tmp_path):
    # 従来どおり全ファイルを install.py と同じフォルダに置いた場合
    find = _find_source_dir_func()
    (tmp_path / "maya_live_sync.py").write_text("", encoding="utf-8")
    assert find(str(tmp_path)) == str(tmp_path)


def test_find_source_dir_ignores_empty_maya_folder(tmp_path):
    find = _find_source_dir_func()
    (tmp_path / "maya").mkdir()
    (tmp_path / "maya_live_sync.py").write_text("", encoding="utf-8")
    assert find(str(tmp_path)) == str(tmp_path)
