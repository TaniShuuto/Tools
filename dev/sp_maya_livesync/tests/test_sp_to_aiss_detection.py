# -*- coding: utf-8 -*-
"""sp_to_aiStandardSurface.py のチャンネル判定・プレフィックス抽出のテスト。

2026.12.04 の不具合修正(1.1.1)向け。マテリアル名に ao/nor/gloss/metal
などを含むと(例: M_kao_BaseColor)、BaseColor 等が別チャンネルと誤判定され
別マテリアルに分かれていた不具合の回帰テスト。

maya.cmds はモジュール先頭で import されるが、ここで検証する関数は
cmds を呼ばない。そのため一時的に空のスタブを sys.modules に差し込んで
読み込み、読み込み後は元に戻す(他のテストに影響させない)。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _paths  # noqa: E402
_PKG_DIR = _paths.MAYA_DIR
_SRC = os.path.join(_PKG_DIR, "sp_to_aiStandardSurface.py")


@pytest.fixture(scope="module")
def aiss():
    saved = {k: sys.modules.get(k) for k in ("maya", "maya.cmds")}
    maya = types.ModuleType("maya")
    cmds = types.ModuleType("maya.cmds")
    maya.cmds = cmds
    sys.modules["maya"] = maya
    sys.modules["maya.cmds"] = cmds
    try:
        spec = importlib.util.spec_from_file_location(
            "_aiss_under_test", _SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return mod


def _classify(aiss, filename):
    base = os.path.splitext(filename)[0]
    tex_type, _info, _pat = aiss._detect_texture_type(base)
    return tex_type, aiss._extract_prefix(filename)


# --- 報告された不具合そのもの ------------------------------------------

@pytest.mark.parametrize("filename, expected", [
    ("M_kao_BaseColor.png", ("baseColor", "M_kao")),
    ("M_kao_Emissive.png", ("emissive", "M_kao")),
    ("M_kao_Height.png", ("height", "M_kao")),
    ("M_kao_Metallic.png", ("metalness", "M_kao")),
    ("M_kao_Normal.png", ("normal", "M_kao")),
    ("M_kao_Roughness.png", ("roughness", "M_kao")),
    ("M_kami_BaseColor.png", ("baseColor", "M_kami")),
])
def test_reported_kao_basecolor(aiss, filename, expected):
    assert _classify(aiss, filename) == expected


def test_kao_textures_form_one_group(aiss, tmp_path):
    names = ["M_kao_BaseColor", "M_kao_Emissive", "M_kao_Height",
             "M_kao_Metallic", "M_kao_Normal", "M_kao_Roughness",
             "M_kami_BaseColor", "M_kami_Normal"]
    for n in names:
        (tmp_path / (n + ".png")).write_bytes(b"")
    groups = aiss.scan_prefixes(str(tmp_path))
    assert sorted(groups) == ["M_kami", "M_kao"]
    assert len(groups["M_kao"]) == 6


# --- マテリアル名に別チャンネルの識別子を含む(後方の識別子を優先) -------

@pytest.mark.parametrize("prefix", [
    "M_kao", "M_tao", "M_honor", "M_spear", "M_glossy_hair",
    "M_metal_ring", "M_display", "M_alphabet", "M_normalize",
])
@pytest.mark.parametrize("channel, tex_type", [
    ("BaseColor", "baseColor"), ("Specular", "specular"),
    ("Roughness", "roughness"), ("Normal", "normal"),
    ("Metallic", "metalness"), ("Height", "height"),
    ("AO", "ao"), ("Opacity", "opacity"), ("Emissive", "emissive"),
])
def test_suffix_identifier_wins_over_prefix_contents(aiss, prefix, channel,
                                                     tex_type):
    assert _classify(aiss, f"{prefix}_{channel}.png") == (tex_type, prefix)


# --- 前方に識別子がある命名 ---------------------------------------------

@pytest.mark.parametrize("filename, expected", [
    ("BaseColor_M_kao.png", ("baseColor", "M_kao")),
    ("Normal_M_kao.png", ("normal", "M_kao")),
    ("AO_M_kao.png", ("ao", "M_kao")),
    ("Roughness_M_metal_ring.png", ("roughness", "M_metal_ring")),
])
def test_leading_identifier(aiss, filename, expected):
    assert _classify(aiss, filename) == expected


# --- 区切り・具体性・その他 ---------------------------------------------

@pytest.mark.parametrize("filename, expected", [
    # 従来から正しく判定できていた標準的な命名
    ("M_Glass_BaseColor.png", ("baseColor", "M_Glass")),
    ("Wood_normal.png", ("normal", "Wood")),
    ("Body-Roughness.png", ("roughness", "Body")),
    ("Body.Metalness.png", ("metalness", "Body")),
    ("Body_AmbientOcclusion.png", ("ao", "Body")),
    ("Body_Glossiness.png", ("roughness", "Body")),
    # より長い(具体的な)識別子を優先する
    ("M_kao_EmissiveColor.png", ("emissive", "M_kao")),
    ("M_kao_SpecularColor.png", ("specular", "M_kao")),
    # camelCase 境界(区切り文字なし)
    ("M_kaoBaseColor.png", ("baseColor", "M_kao")),
    # 全大文字
    ("M_KAO_BASECOLOR.png", ("baseColor", "M_KAO")),
    # 末尾に別の語が付く場合は、単語として独立した最も後ろの識別子
    ("M_kao_BaseColor_v2.png", ("baseColor", "M_kao")),
    ("M_kao_Normal_OpenGL.png", ("normal", "M_kao")),
    # 区切りが一切無い全小文字(救済段): 最も後ろで終わる識別子
    ("mkaobasecolor.png", ("baseColor", "mkao")),
])
def test_naming_variants(aiss, filename, expected):
    assert _classify(aiss, filename) == expected


def test_unrecognized_name(aiss):
    assert aiss._detect_texture_type("M_cloth") == (None, None, None)
    assert aiss._extract_prefix("M_cloth.png") == "M_cloth"


def test_lowercase_input_still_supported(aiss):
    # 旧呼び出し方(小文字化済みの名前)でも同じ結果になること
    assert aiss._detect_texture_type("m_kao_basecolor")[0] == "baseColor"


@pytest.mark.parametrize("filename, is_gloss", [
    ("Body_Glossiness.png", True),
    ("Body_Gloss.png", True),
    ("M_glossy_hair_Roughness.png", False),   # 名前に gloss を含むだけ
    ("Body_Roughness.png", False),
])
def test_gloss_inversion_uses_matched_identifier(aiss, filename, is_gloss):
    base = os.path.splitext(filename)[0]
    _t, _i, pattern = aiss._detect_texture_type(base)
    assert aiss._is_gloss_pattern(pattern) is is_gloss
