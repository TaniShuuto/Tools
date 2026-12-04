# -*- coding: utf-8 -*-
"""テストから見たソースの置き場所(フォルダ構成を変えたらここだけ直す)。

    <repo>/sp_maya_livesync/maya/                       Maya 側のツール一式
    <repo>/sp_maya_livesync/substance_painter/          Painter プラグイン
    <repo>/dev/sp_maya_livesync/tests/                  このフォルダ
"""
import os
import sys

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))
TOOL_DIR = os.path.join(REPO_ROOT, "sp_maya_livesync")
MAYA_DIR = os.path.join(TOOL_DIR, "maya")
SP_DIR = os.path.join(TOOL_DIR, "substance_painter")


def add_source_dirs_to_path():
    """Maya 側・Painter 側・テスト補助の各フォルダを import できるようにする。"""
    for p in (TESTS_DIR, SP_DIR, MAYA_DIR):
        if p not in sys.path:
            sys.path.insert(0, p)


add_source_dirs_to_path()
