# -*- coding: utf-8 -*-
"""uvremap_runtime.py のテスト(Maya 無し・Pillow 無し)。

時刻は now_fn だけを見る。cmds / Popen / 配列収集は差し替える。
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

_TESTS = Path(__file__).resolve().parent
import _paths  # noqa: E402
_PKG = Path(_paths.MAYA_DIR)
for _p in (str(_PKG), str(_TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import uvremap_runtime as rt  # noqa: E402
from png_testkit import fast_encode_png  # noqa: E402
from test_uvremap_bridge import plane_arrays  # noqa: E402

TS = "Body"
FIXED_NOW = "2026-03-04T05:06:07"
WORKER_PY = _PKG / "uvremap_worker.py"
RES = 256


# ---------------------------------------------------------------------------
# 偽 cmds / 偽プロセス / ヘルパ
# ---------------------------------------------------------------------------
class FakeCmds:
    """ノード辞書で ls / getAttr / setAttr / addAttr / deleteAttr / attributeQuery を模す。"""

    def __init__(self, nodes=None):
        self.nodes = {}
        self.setattr_log = []
        self.undo_log = []
        self._undo_enabled = True
        self.fail_set_attr = False
        for name, data in (nodes or {}).items():
            self.add_node(name, **data)

    def undoInfo(self, query=False, stateWithoutFlush=None, **_kwargs):
        self.undo_log.append({"query": query, "stateWithoutFlush": stateWithoutFlush})
        if query:
            return self._undo_enabled
        if stateWithoutFlush is not None:
            self._undo_enabled = stateWithoutFlush
        return None

    def add_node(self, name, fileTextureName="", uvTilingMode=0, extra=None):
        self.nodes[name] = {
            "fileTextureName": fileTextureName,
            "uvTilingMode": int(uvTilingMode),
            "extra": dict(extra or {}),
        }

    def copy_state(self):
        out = {}
        for name, data in self.nodes.items():
            out[name] = {
                "fileTextureName": data["fileTextureName"],
                "uvTilingMode": data["uvTilingMode"],
                "extra": dict(data["extra"]),
            }
        return out

    def ls(self, type=None):
        if type not in (None, "file"):
            return []
        return list(self.nodes)

    def _split(self, plug):
        node, sep, attr = str(plug).rpartition(".")
        if not sep:
            raise RuntimeError("bad plug: {0}".format(plug))
        return node, attr

    def getAttr(self, plug):
        node, attr = self._split(plug)
        rec = self.nodes[node]
        if attr in ("fileTextureName", "uvTilingMode"):
            return rec[attr]
        if attr not in rec["extra"]:
            raise RuntimeError("{0} not found".format(plug))
        return rec["extra"][attr]

    def setAttr(self, plug, value, type=None):
        if self.fail_set_attr:
            raise RuntimeError("setAttr boom")
        self.setattr_log.append((str(plug), value))
        node, attr = self._split(plug)
        rec = self.nodes[node]
        if attr in ("fileTextureName", "uvTilingMode"):
            rec[attr] = value
            return
        if attr not in rec["extra"]:
            raise RuntimeError("{0} not found".format(plug))
        rec["extra"][attr] = value

    def addAttr(self, node, ln=None, dt=None, at=None, longName=None, dataType=None, attributeType=None):
        name = ln or longName
        kind = dt or dataType or at or attributeType
        if kind in ("string",):
            self.nodes[node]["extra"][name] = ""
        else:
            self.nodes[node]["extra"][name] = 0

    def deleteAttr(self, node_or_plug, at=None):
        if at is None:
            node, attr = self._split(node_or_plug)
        else:
            node, attr = node_or_plug, at
        self.nodes[node]["extra"].pop(attr, None)

    def attributeQuery(self, name, node=None, exists=False):
        rec = self.nodes[node]
        found = name in rec["extra"]
        return found if exists else found


class FakeProc:
    def __init__(self, code=None):
        self._code = code

    def poll(self):
        return self._code


class CapturedPopen:
    def __init__(self, code=None):
        self.calls = []
        self.code = code

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        return FakeProc(self.code)


def _smooth_png(path: Path, res: int = RES) -> None:
    yy, xx = np.meshgrid(
        np.linspace(0.0, 1.0, res, dtype=np.float32),
        np.linspace(0.0, 1.0, res, dtype=np.float32),
        indexing="ij",
    )
    img = np.stack([xx, yy, 0.5 * (xx + yy)], -1)
    u8 = np.clip(np.rint(img * 255.0), 0, 255).astype(np.uint8)
    path.write_bytes(fast_encode_png(u8, [0] * res))


def _collect_holder(arrays, info):
    state = {"arrays": arrays, "info": info}

    def collect(shape_paths, ts_names, uv_set=None):
        return state["arrays"], state["info"]

    collect.state = state
    return collect


def _yes_exists(_path):
    return True


def _make_runtime(
    tmp_path, *, enabled=True, cmds=None, popen=None, collect=None, mayapy=None,
    exists_fn=None, scene_id_fn=None, max_parallel_fn=None, time_fn=None, mtime_fn=None,
    uv_fingerprints_fn=None,
):
    root = tmp_path / "uvremap" / "proj"
    root.mkdir(parents=True, exist_ok=True)
    if cmds is None:
        cmds = FakeCmds()
    if popen is None:
        popen = CapturedPopen()
    if collect is None:
        arrays, info = plane_arrays(nx=4, ny=4)
        collect = _collect_holder(arrays, info)
    if mayapy is None:
        fake_bin = tmp_path / "mayapy_bin"
        fake_bin.write_text("", encoding="utf-8")
        mayapy = str(fake_bin)
    now_box = {"value": FIXED_NOW}

    def now_fn():
        return now_box["value"]

    runtime = rt.UVRemapRuntime(
        get_enabled=lambda: enabled if not callable(enabled) else enabled(),
        get_root=lambda _key: root,
        now_fn=now_fn,
        popen_fn=popen,
        cmds_fn=lambda: cmds,
        mayapy_path=mayapy,
        collect_arrays_fn=collect,
        exists_fn=exists_fn,
        scene_id_fn=scene_id_fn,
        max_parallel_fn=max_parallel_fn,
        time_fn=time_fn,
        mtime_fn=mtime_fn,
        uv_fingerprints_fn=uv_fingerprints_fn,
    )
    runtime._now_box = now_box
    runtime._root_path = root
    runtime._cmds_obj = cmds
    return runtime


# ---------------------------------------------------------------------------
# import / 時計
# ---------------------------------------------------------------------------
def test_import_does_not_load_maya_or_pillow():
    before = {
        n for n in sys.modules
        if n == "maya" or n.startswith("maya.") or n == "PIL" or n.startswith("PIL.")
    }
    import importlib
    importlib.reload(rt)
    after = {
        n for n in sys.modules
        if n == "maya" or n.startswith("maya.") or n == "PIL" or n.startswith("PIL.")
    }
    assert after == before


def test_source_imports_maya_only_inside_functions():
    source = Path(rt.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("maya")
                assert alias.name != "uvremap_maya"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("maya")
            assert mod != "uvremap_maya"


def test_datetime_now_only_in_default_clock():
    source = Path(rt.__file__).read_text(encoding="utf-8")
    assert source.count("datetime.now") == 1
    assert "def _naive_now_iso" in source


# ---------------------------------------------------------------------------
# 1. 基準が無いと BLOCKED。record_baseline は上書きしない
# ---------------------------------------------------------------------------
def test_convert_now_blocked_without_baseline(tmp_path):
    popen = CapturedPopen()
    runtime = _make_runtime(tmp_path, popen=popen)
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
    )
    assert job_id == ""
    assert runtime.running_job_ids() == []
    assert popen.calls == []
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_BLOCKED
    assert status["ts"][TS]["message"] == rt.MSG_NO_BASELINE
    assert status["ts"][TS]["updated"] == FIXED_NOW
    jobs = runtime._root_path / "jobs"
    assert not jobs.exists() or list(jobs.iterdir()) == []


def test_record_baseline_does_not_overwrite(tmp_path):
    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    runtime = _make_runtime(tmp_path, collect=collect)
    first = runtime.record_baseline("proj", [TS], ["mesh"])
    mesh = runtime._root_path / "baseline" / first / "mesh.npz"
    meta = runtime._root_path / "baseline" / first / "meta.json"
    assert mesh.is_file() and meta.is_file()
    stamp = mesh.stat().st_mtime_ns
    text = meta.read_text(encoding="utf-8")
    shifted, shifted_info = plane_arrays(nx=4, ny=4, uv_shift=(0.3, 0.1))
    collect.state["arrays"] = shifted
    collect.state["info"] = shifted_info
    second = runtime.record_baseline("proj", [TS], ["mesh"])
    assert second == first
    assert mesh.stat().st_mtime_ns == stamp
    assert meta.read_text(encoding="utf-8") == text
    assert len(rt._list_baseline_ids(runtime._root_path)) == 1

    third = runtime.record_baseline("proj", [TS], ["mesh"], force=True)
    assert third != first
    ids = rt._list_baseline_ids(runtime._root_path)
    assert first in ids and third in ids
    assert (runtime._root_path / "baseline" / first / "mesh.npz").is_file()
    assert (runtime._root_path / "baseline" / third / "mesh.npz").is_file()


# ---------------------------------------------------------------------------
# 2. ファイルノード切替の往復・他TS・属性なし・UDIM
# ---------------------------------------------------------------------------
def _body_nodes():
    return {
        "file_body": {
            "fileTextureName": "/src/Final/Body_BaseColor.<UDIM>.png",
            "uvTilingMode": rt.UV_TILING_UDIM,
        },
        "file_body_single": {
            "fileTextureName": "/src/Final/Body_Roughness.png",
            "uvTilingMode": rt.UV_TILING_OFF,
        },
        "file_trim": {
            "fileTextureName": "/src/Final/Trim_BaseColor.png",
            "uvTilingMode": rt.UV_TILING_OFF,
        },
        "file_plain": {
            "fileTextureName": "/other/unrelated.png",
            "uvTilingMode": rt.UV_TILING_OFF,
        },
    }


def test_switch_and_revert_roundtrip_leaves_other_nodes(tmp_path):
    cmds = FakeCmds(_body_nodes())
    before = cmds.copy_state()
    files = [
        {"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"},
        {"name": "Body_Roughness.1001.png", "tile": 1001, "sha1": "b"},
        {"name": "Body_Roughness.1002.png", "tile": 1002, "sha1": "c"},
    ]
    out = tmp_path / "output" / "final"
    switched = rt.switch_ts_file_nodes(cmds, TS, files, out, exists_fn=_yes_exists)
    assert set(switched) == {"file_body", "file_body_single"}

    body = cmds.nodes["file_body"]
    assert body["fileTextureName"] == str(out / "Body_BaseColor.png")
    assert body["uvTilingMode"] == rt.UV_TILING_OFF
    assert body["extra"][rt.ATTR_ORIGINAL_PATH] == before["file_body"]["fileTextureName"]
    assert body["extra"][rt.ATTR_ORIGINAL_TILING] == rt.UV_TILING_UDIM
    assert body["extra"][rt.ATTR_TS_NAME] == TS

    single = cmds.nodes["file_body_single"]
    assert single["fileTextureName"] == str(out / "Body_Roughness.<UDIM>.png")
    assert single["uvTilingMode"] == rt.UV_TILING_UDIM
    assert single["extra"][rt.ATTR_ORIGINAL_PATH] == before["file_body_single"]["fileTextureName"]
    assert single["extra"][rt.ATTR_ORIGINAL_TILING] == rt.UV_TILING_OFF

    assert cmds.nodes["file_trim"] == before["file_trim"]
    assert cmds.nodes["file_plain"] == before["file_plain"]
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_trim"]["extra"]
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_plain"]["extra"]

    reverted = rt.revert_ts_file_nodes(cmds, ts_name=TS)
    assert set(reverted) == {"file_body", "file_body_single"}
    assert cmds.copy_state() == before


def test_udim_multi_to_single_and_single_to_multi(tmp_path):
    out = tmp_path / "out"
    cmds = FakeCmds({
        "file_udim": {
            "fileTextureName": "/src/Body_BaseColor.<UDIM>.png",
            "uvTilingMode": rt.UV_TILING_UDIM,
        },
    })
    original = cmds.copy_state()
    rt.switch_ts_file_nodes(
        cmds, TS,
        [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "x"}],
        out, exists_fn=_yes_exists,
    )
    assert cmds.nodes["file_udim"]["fileTextureName"] == str(out / "Body_BaseColor.png")
    assert cmds.nodes["file_udim"]["uvTilingMode"] == rt.UV_TILING_OFF
    rt.revert_ts_file_nodes(cmds, ts_name=TS)
    assert cmds.copy_state() == original

    cmds = FakeCmds({
        "file_one": {
            "fileTextureName": "/src/Body_BaseColor.png",
            "uvTilingMode": rt.UV_TILING_OFF,
        },
    })
    original = cmds.copy_state()
    rt.switch_ts_file_nodes(
        cmds, TS,
        [
            {"name": "Body_BaseColor.1001.png", "tile": 1001, "sha1": "x"},
            {"name": "Body_BaseColor.1002.png", "tile": 1002, "sha1": "y"},
        ],
        out, exists_fn=_yes_exists,
    )
    assert cmds.nodes["file_one"]["fileTextureName"] == str(out / "Body_BaseColor.<UDIM>.png")
    assert cmds.nodes["file_one"]["uvTilingMode"] == rt.UV_TILING_UDIM
    rt.revert_ts_file_nodes(cmds, ts_name=TS)
    assert cmds.copy_state() == original


def test_revert_skips_nodes_without_attributes(tmp_path):
    cmds = FakeCmds({
        "file_body": {
            "fileTextureName": "/src/Body_BaseColor.png",
            "uvTilingMode": 0,
        },
    })
    before = cmds.copy_state()
    assert rt.revert_ts_file_nodes(cmds, ts_name=TS) == []
    assert cmds.copy_state() == before


# ---------------------------------------------------------------------------
# 3. 偽 Popen: 引数・環境変数・worker.log
# ---------------------------------------------------------------------------
def test_popen_args_env_and_worker_log(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONHOME", "/should/not/inherit/home")
    monkeypatch.setenv("PYTHONPATH", "/should/not/inherit/path")
    monkeypatch.setenv("PYTHONSTARTUP", "/should/not/inherit/startup")
    popen = CapturedPopen()
    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    mayapy = tmp_path / "mayapy_stub"
    mayapy.write_text("", encoding="utf-8")
    runtime = _make_runtime(tmp_path, popen=popen, collect=collect, mayapy=str(mayapy))
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, quality="final",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, out_res=RES, timeout_s=120, copy_retries=1,
    )
    assert job_id
    assert len(popen.calls) == 1
    args, kwargs = popen.calls[0]
    assert args[0] == str(mayapy)
    assert args[1] == str(WORKER_PY)
    assert args[2] == "run"
    assert args[3].endswith("job.json")
    job_path = Path(args[3])
    assert job_path.is_file()
    job = json.loads(job_path.read_text(encoding="utf-8"))
    assert job["job_id"] == job_id
    assert job["ts_name"] == TS
    assert job["lock_timeout_s"] == 120
    assert job["timeout_s"] == 120
    env = kwargs["env"]
    assert "PYTHONHOME" not in env
    assert "PYTHONPATH" not in env
    assert "PYTHONSTARTUP" not in env
    assert env.get("PYTHONNOUSERSITE") == "1"
    log_path = runtime._root_path / "jobs" / job_id / "worker.log"
    assert log_path.is_file()
    stdout = kwargs["stdout"]
    assert Path(stdout.name) == log_path
    assert kwargs["stderr"] == subprocess.STDOUT
    if os.name == "nt":
        assert kwargs.get("creationflags") == rt.CREATE_NO_WINDOW
    else:
        assert "creationflags" not in kwargs


# ---------------------------------------------------------------------------
# D-3(偽プロセス)とキルスイッチ
# ---------------------------------------------------------------------------
def test_d3_reverts_when_last_good_hash_differs(tmp_path):
    cmds = FakeCmds(_body_nodes())
    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    runtime = _make_runtime(tmp_path, cmds=cmds, collect=collect)
    runtime.record_baseline("proj", [TS], ["mesh"])
    out = tmp_path / "out"
    rt.switch_ts_file_nodes(
        cmds, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}], out,
        exists_fn=_yes_exists,
    )
    assert cmds.nodes["file_body"]["extra"][rt.ATTR_ORIGINAL_PATH]
    ledger = {
        "schema": 1,
        "ts": {TS: {"generation": 1, "last_good_generation": 1, "uv_hash": "not-the-current-hash"}},
    }
    (runtime._root_path / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")

    def popen_fail(args, **kwargs):
        job_path = Path(args[3])
        result = {
            "schema": 1, "job_id": job_path.parent.name, "generation": 2,
            "status": "blocked", "exit_code": 11, "ts_name": TS, "files": [],
            "messages": [{"level": "error", "text": "topology_changed"}],
        }
        (job_path.parent / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return FakeProc(11)

    runtime.popen_fn = popen_fail
    collect.state["arrays"], collect.state["info"] = plane_arrays(nx=4, ny=4, uv_shift=(0.2, 0.1))
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", out,
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, out_res=RES, timeout_s=30,
    )
    assert job_id
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["exit_code"] == 11
    assert events[0]["reverted"]
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_body"]["extra"]
    assert cmds.nodes["file_body"]["fileTextureName"] == "/src/Final/Body_BaseColor.<UDIM>.png"
    assert cmds.nodes["file_trim"]["fileTextureName"] == "/src/Final/Trim_BaseColor.png"


def test_d3_keeps_converted_when_hash_matches(tmp_path):
    cmds = FakeCmds(_body_nodes())
    arrays, info = plane_arrays(nx=4, ny=4, uv_shift=(0.12, -0.08))
    collect = _collect_holder(arrays, info)
    runtime = _make_runtime(tmp_path, cmds=cmds, collect=collect)
    bid = runtime.record_baseline("proj", [TS], ["mesh"])
    import uvremap_bridge as br
    snap = br.arrays_to_snapshot(arrays, info, baseline_id=bid, created=FIXED_NOW)
    uv_hash = br.current_uv_hash(snap, TS)
    out = tmp_path / "out"
    rt.switch_ts_file_nodes(
        cmds, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}], out,
        exists_fn=_yes_exists,
    )
    converted = cmds.nodes["file_body"]["fileTextureName"]
    ledger = {
        "schema": 1,
        "ts": {TS: {"generation": 1, "last_good_generation": 1, "uv_hash": uv_hash}},
    }
    (runtime._root_path / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")

    def popen_fail(args, **kwargs):
        job_path = Path(args[3])
        result = {
            "schema": 1, "job_id": job_path.parent.name, "generation": 2,
            "status": "blocked", "exit_code": 11, "ts_name": TS, "files": [],
            "messages": [{"level": "error", "text": "topology_changed"}],
        }
        (job_path.parent / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return FakeProc(11)

    runtime.popen_fn = popen_fail
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", out,
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, out_res=RES, timeout_s=30,
    )
    assert job_id
    events = runtime.poll()
    assert events[0]["exit_code"] == 11
    assert events[0]["reverted"] == []
    assert cmds.nodes["file_body"]["fileTextureName"] == converted
    assert rt.ATTR_ORIGINAL_PATH in cmds.nodes["file_body"]["extra"]


def test_kill_switch_reverts_and_does_not_create_job(tmp_path):
    cmds = FakeCmds(_body_nodes())
    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    flag = {"on": True}

    def get_enabled():
        return flag["on"]

    popen = CapturedPopen()
    runtime = _make_runtime(
        tmp_path, enabled=get_enabled, cmds=cmds, collect=collect, popen=popen,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    out = tmp_path / "out"
    rt.switch_ts_file_nodes(
        cmds, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}], out,
        exists_fn=_yes_exists,
    )
    assert rt.ATTR_ORIGINAL_PATH in cmds.nodes["file_body"]["extra"]
    flag["on"] = False
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", out,
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
    )
    assert job_id == ""
    assert popen.calls == []
    jobs = runtime._root_path / "jobs"
    assert not jobs.exists() or list(jobs.iterdir()) == []
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["updated"] == FIXED_NOW
    assert cmds.nodes["file_body"]["fileTextureName"] == "/src/Final/Body_BaseColor.<UDIM>.png"
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_body"]["extra"]
    assert cmds.nodes["file_trim"]["fileTextureName"] == "/src/Final/Trim_BaseColor.png"


def test_status_snapshot_path(tmp_path):
    runtime = _make_runtime(tmp_path)
    path = runtime.status_snapshot("proj")
    assert path == runtime._root_path / "status.json"


# ---------------------------------------------------------------------------
# 4. 実ワーカー一周
# ---------------------------------------------------------------------------
def _wait_events(runtime, timeout=45.0):
    deadline = time.monotonic() + timeout
    events = []
    while time.monotonic() < deadline:
        events.extend(runtime.poll())
        if not runtime.running_job_ids():
            return events
        time.sleep(0.05)
    raise AssertionError("worker did not finish in time")


def _real_popen(args, **kwargs):
    return subprocess.Popen(args, **kwargs)


def test_real_worker_switch_then_topology_fail_reverts(tmp_path):
    src = tmp_path / "painter" / "Final"
    src.mkdir(parents=True)
    _smooth_png(src / "{0}_BaseColor.png".format(TS), RES)
    (src / "_sync_complete.flag").write_text("{}", encoding="utf-8")
    out = tmp_path / "uvremap" / "proj" / "output" / "final"
    cmds = FakeCmds({
        "file_body": {
            "fileTextureName": str(src / "Body_BaseColor.png"),
            "uvTilingMode": rt.UV_TILING_OFF,
        },
        "file_trim": {
            "fileTextureName": str(src / "Trim_BaseColor.png"),
            "uvTilingMode": rt.UV_TILING_OFF,
        },
    })
    original_body = cmds.nodes["file_body"]["fileTextureName"]
    base_arr, base_info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(base_arr, base_info)
    runtime = _make_runtime(
        tmp_path, cmds=cmds, collect=collect,
        popen=_real_popen, mayapy=sys.executable,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])

    shifted, shifted_info = plane_arrays(nx=4, ny=4, uv_shift=(0.12, -0.08))
    collect.state["arrays"] = shifted
    collect.state["info"] = shifted_info
    job_ok = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, quality="final",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, out_res=RES, timeout_s=120, copy_retries=1, lock_timeout_s=15,
    )
    assert job_ok
    events = _wait_events(runtime)
    assert events and events[0]["exit_code"] == 0, events
    assert (out / "Body_BaseColor.png").is_file()
    assert cmds.nodes["file_body"]["fileTextureName"] == str(out / "Body_BaseColor.png")
    assert cmds.nodes["file_body"]["uvTilingMode"] == rt.UV_TILING_OFF
    assert cmds.nodes["file_body"]["extra"][rt.ATTR_ORIGINAL_PATH] == original_body
    assert cmds.nodes["file_trim"]["fileTextureName"].endswith("Trim_BaseColor.png")

    broken, broken_info = plane_arrays(nx=4, ny=4, uv_shift=(0.40, 0.10))
    broken["corner_vid"] = broken["corner_vid"].copy()
    broken["corner_vid"][0] = int(broken["corner_vid"].max()) + 9
    collect.state["arrays"] = broken
    collect.state["info"] = broken_info
    job_fail = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, quality="final",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, out_res=RES, timeout_s=120, copy_retries=1, lock_timeout_s=15,
    )
    assert job_fail
    events = _wait_events(runtime)
    assert events and events[0]["exit_code"] == 11, events
    assert events[0]["reverted"]
    assert cmds.nodes["file_body"]["fileTextureName"] == original_body
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_body"]["extra"]
    assert rt.ATTR_TS_NAME not in cmds.nodes["file_body"]["extra"]
    assert cmds.nodes["file_trim"]["fileTextureName"].endswith("Trim_BaseColor.png")


# ---------------------------------------------------------------------------
# D2c: 世代・空切替・欠損ファイル・TS名一致・CONVERTING の順序
# ---------------------------------------------------------------------------
def _popen_ok_with_files(files):
    def popen_ok(args, **kwargs):
        job_path = Path(args[3])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        result = {
            "schema": 1,
            "job_id": job_path.parent.name,
            "generation": job.get("generation", 1),
            "status": "ok",
            "exit_code": 0,
            "ts_name": job.get("ts_name", TS),
            "files": files,
            "messages": [],
        }
        (job_path.parent / "result.json").write_text(json.dumps(result), encoding="utf-8")
        root = Path(job["uvremap_root"]) if job.get("uvremap_root") else job_path.parents[1]
        status_path = root / "status.json"
        data = {"schema": 1, "ts": {}}
        if status_path.is_file():
            try:
                loaded = json.loads(status_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                pass
        data.setdefault("schema", 1)
        table = data.setdefault("ts", {})
        if not isinstance(table, dict):
            table = data["ts"] = {}
        ts_name = job.get("ts_name", TS)
        table[ts_name] = {
            "state": rt.STATE_CONVERTED_OK,
            "generation": job.get("generation", 1),
            "updated": FIXED_NOW,
            "message": "",
            "job_id": job_path.parent.name,
        }
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps(data), encoding="utf-8")
        return FakeProc(0)

    return popen_ok


def test_same_ts_running_job_is_not_restarted(tmp_path):
    popen = CapturedPopen(code=None)
    runtime = _make_runtime(tmp_path, popen=popen)
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    channels = [{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}]
    job1 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=channels, udim=False, timeout_s=30,
    )
    status_before = json.loads((runtime._root_path / "status.json").read_text(encoding="utf-8"))
    job2 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=channels, udim=False, timeout_s=30,
    )
    assert job1 and job2.startswith("queued:")
    assert list(runtime._jobs) == [job1]
    assert TS in runtime._pending
    status_after = json.loads((runtime._root_path / "status.json").read_text(encoding="utf-8"))
    assert status_after == status_before
    latest = rt.latest_generation_file(runtime._root_path, TS)
    assert latest.is_file()
    data = json.loads(latest.read_text(encoding="utf-8"))
    assert data["generation"] == runtime._jobs[job1]["generation"]
    j1 = json.loads((runtime._root_path / "jobs" / job1 / "job.json").read_text(encoding="utf-8"))
    assert j1["generation"] == 1
    assert j1["lock_timeout_s"] == 30


def test_second_job_after_finish_advances_generation(tmp_path):
    popen = CapturedPopen(code=None)
    runtime = _make_runtime(tmp_path, popen=popen)
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    channels = [{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}]
    job1 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=channels, udim=False, timeout_s=30,
    )
    runtime._jobs[job1]["proc"]._code = 10
    runtime.poll()
    assert job1 not in runtime._jobs
    (runtime._root_path / "ledger.json").write_text(json.dumps({
        "schema": 1,
        "ts": {TS: {"generation": 1, "last_good_generation": 1}},
    }), encoding="utf-8")
    job2 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=channels, udim=False, timeout_s=30,
    )
    assert job2 and job2 != job1
    rec2 = runtime._jobs[job2]
    assert rec2["generation"] == 2
    latest = rt.latest_generation_file(runtime._root_path, TS)
    data = json.loads(latest.read_text(encoding="utf-8"))
    assert data["generation"] == 2
    j2 = json.loads((runtime._root_path / "jobs" / job2 / "job.json").read_text(encoding="utf-8"))
    assert j2["latest_generation_path"] == str(latest)
    assert j2["generation"] == 2


def test_other_ts_can_start_while_one_is_running(tmp_path):
    popen = CapturedPopen(code=None)
    arrays, info = plane_arrays(nx=4, ny=4)
    arrays = dict(arrays)
    arrays["ts_faces__1"] = np.array(arrays["ts_faces__0"], dtype=np.int32)
    info = dict(info)
    info["ts_names"] = [TS, "Trim"]
    runtime = _make_runtime(tmp_path, popen=popen, collect=_collect_holder(arrays, info))
    runtime.record_baseline("proj", [TS, "Trim"], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    channels = [{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}]
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=channels, udim=False, timeout_s=30,
    )
    job_trim = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=channels, udim=False, timeout_s=30,
    )
    assert job_body and job_trim and job_body != job_trim
    assert set(runtime._jobs) == {job_body, job_trim}


def test_latest_generation_filename_sanitizes_without_collision():
    assert rt.latest_generation_filename("Body") == "Body.json"
    assert rt.latest_generation_filename("mat_2") == "mat_2.json"
    slash = rt.latest_generation_filename("mat/2")
    assert slash != "mat_2.json"
    assert slash.endswith(".json")
    assert "/" not in slash


def test_poll_original_when_no_file_nodes_switched(tmp_path):
    cmds = FakeCmds({
        "file_other": {"fileTextureName": "/src/Other_BaseColor.png", "uvTilingMode": 0},
    })
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    runtime = _make_runtime(
        tmp_path, cmds=cmds, popen=_popen_ok_with_files(files), exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["switched"] == []
    assert events[0]["warning"] == rt.WARN_NO_FILE_NODES
    assert events[0]["state"] == rt.STATE_ORIGINAL
    assert events[0]["message"] == rt.MSG_NO_FILE_NODES
    assert events[0]["updated"] == FIXED_NOW
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_NO_FILE_NODES
    assert status["ts"][TS]["updated"] == FIXED_NOW
    assert cmds.nodes["file_other"]["fileTextureName"] == "/src/Other_BaseColor.png"


def test_missing_converted_file_skips_that_channel_only(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "Body_BaseColor.png").write_bytes(b"x")
    files = [
        {"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"},
        {"name": "Body_Roughness.png", "tile": 1001, "sha1": "b"},
    ]
    cmds = FakeCmds({
        "file_bc": {"fileTextureName": "/src/Body_BaseColor.png", "uvTilingMode": 0},
        "file_rg": {"fileTextureName": "/src/Body_Roughness.png", "uvTilingMode": 0},
    })
    missing = []
    switched = rt.switch_ts_file_nodes(cmds, TS, files, out, missing_out=missing)
    assert switched == ["file_bc"]
    assert cmds.nodes["file_bc"]["fileTextureName"] == str(out / "Body_BaseColor.png")
    assert cmds.nodes["file_rg"]["fileTextureName"] == "/src/Body_Roughness.png"
    assert {"suffix": "Roughness", "name": "Body_Roughness.png"} in missing

    poll_cmds = FakeCmds({
        "file_bc": {"fileTextureName": "/src/Body_BaseColor.png", "uvTilingMode": 0},
        "file_rg": {"fileTextureName": "/src/Body_Roughness.png", "uvTilingMode": 0},
    })
    runtime = _make_runtime(
        tmp_path, cmds=poll_cmds, popen=_popen_ok_with_files(files),
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", out,
        channels=[
            {"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"},
            {"suffix": "Roughness", "colorspace": "raw", "kind": "scalar"},
        ],
        udim=False, timeout_s=30,
    )
    assert job_id
    events = runtime.poll()
    assert events[0]["warning"] == rt.WARN_FILE_MISSING
    assert events[0]["switched"] == ["file_bc"]
    assert {"suffix": "Roughness", "name": "Body_Roughness.png"} in events[0]["missing"]
    assert poll_cmds.nodes["file_bc"]["fileTextureName"] == str(out / "Body_BaseColor.png")
    assert poll_cmds.nodes["file_rg"]["fileTextureName"] == "/src/Body_Roughness.png"


def test_udim_missing_tile_skips_channel(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "Body_BaseColor.1001.png").write_bytes(b"x")
    cmds = FakeCmds({
        "file_udim": {
            "fileTextureName": "/src/Body_BaseColor.<UDIM>.png",
            "uvTilingMode": rt.UV_TILING_UDIM,
        },
    })
    files = [
        {"name": "Body_BaseColor.1001.png", "tile": 1001, "sha1": "a"},
        {"name": "Body_BaseColor.1002.png", "tile": 1002, "sha1": "b"},
    ]
    missing = []
    switched = rt.switch_ts_file_nodes(cmds, TS, files, out, missing_out=missing)
    assert switched == []
    assert cmds.nodes["file_udim"]["fileTextureName"] == "/src/Body_BaseColor.<UDIM>.png"
    assert any(item["name"] == "Body_BaseColor.1002.png" for item in missing)


def test_revert_mat_does_not_revert_mat_2(tmp_path):
    out = tmp_path / "out"
    cmds = FakeCmds({
        "file_mat": {"fileTextureName": "/src/mat_BaseColor.png", "uvTilingMode": 0},
        "file_mat2": {"fileTextureName": "/src/mat_2_BaseColor.png", "uvTilingMode": 0},
    })
    rt.switch_ts_file_nodes(
        cmds, "mat", [{"name": "mat_BaseColor.png", "tile": 1001, "sha1": "a"}],
        out, exists_fn=_yes_exists,
    )
    rt.switch_ts_file_nodes(
        cmds, "mat_2", [{"name": "mat_2_BaseColor.png", "tile": 1001, "sha1": "b"}],
        out, exists_fn=_yes_exists,
    )
    assert cmds.nodes["file_mat"]["extra"][rt.ATTR_TS_NAME] == "mat"
    assert cmds.nodes["file_mat2"]["extra"][rt.ATTR_TS_NAME] == "mat_2"
    mat2_path = cmds.nodes["file_mat2"]["fileTextureName"]
    reverted = rt.revert_ts_file_nodes(cmds, ts_name="mat")
    assert reverted == ["file_mat"]
    assert cmds.nodes["file_mat"]["fileTextureName"] == "/src/mat_BaseColor.png"
    assert rt.ATTR_TS_NAME not in cmds.nodes["file_mat"]["extra"]
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_mat"]["extra"]
    assert cmds.nodes["file_mat2"]["fileTextureName"] == mat2_path
    assert cmds.nodes["file_mat2"]["extra"][rt.ATTR_TS_NAME] == "mat_2"


def test_revert_legacy_prefix_without_ts_attr():
    cmds = FakeCmds({
        "file_old": {
            "fileTextureName": "/out/mat_BaseColor.png",
            "uvTilingMode": 0,
            "extra": {
                rt.ATTR_ORIGINAL_PATH: "/src/mat_BaseColor.png",
                rt.ATTR_ORIGINAL_TILING: 0,
            },
        },
        "file_old2": {
            "fileTextureName": "/out/mat_2_BaseColor.png",
            "uvTilingMode": 0,
            "extra": {
                rt.ATTR_ORIGINAL_PATH: "/src/mat_2_BaseColor.png",
                rt.ATTR_ORIGINAL_TILING: 0,
            },
        },
        "file_plain": {
            "fileTextureName": "/out/Trim_BaseColor.png",
            "uvTilingMode": 0,
            "extra": {
                rt.ATTR_ORIGINAL_PATH: "/src/Trim_BaseColor.png",
                rt.ATTR_ORIGINAL_TILING: 0,
            },
        },
    })
    reverted = rt.revert_ts_file_nodes(cmds, ts_name="mat")
    assert "file_old" in reverted
    assert "file_old2" in reverted
    assert "file_plain" not in reverted
    assert cmds.nodes["file_old"]["fileTextureName"] == "/src/mat_BaseColor.png"
    assert cmds.nodes["file_old2"]["fileTextureName"] == "/src/mat_2_BaseColor.png"
    assert cmds.nodes["file_plain"]["fileTextureName"] == "/out/Trim_BaseColor.png"


def test_converting_written_before_popen(tmp_path):
    seen = {}
    box = {}

    def popen_fn(args, **kwargs):
        path = box["rt"]._root_path / "status.json"
        seen["status"] = json.loads(path.read_text(encoding="utf-8"))
        return FakeProc(None)

    runtime = _make_runtime(tmp_path, popen=popen_fn)
    box["rt"] = runtime
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    assert seen["status"]["ts"][TS]["state"] == rt.STATE_CONVERTING
    assert seen["status"]["ts"][TS]["updated"] == FIXED_NOW
    assert seen["status"]["ts"][TS]["generation"] == 1


def test_poll_skips_switch_when_scene_id_changes(tmp_path):
    scene = {"id": "sceneA.ma"}
    original = "/src/Final/Body_BaseColor.png"
    cmds = FakeCmds({
        "file_body": {"fileTextureName": original, "uvTilingMode": 0},
    })
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    runtime = _make_runtime(
        tmp_path, cmds=cmds, popen=_popen_ok_with_files(files),
        exists_fn=_yes_exists, scene_id_fn=lambda: scene["id"],
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    scene["id"] = "sceneB.ma"
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["warning"] == rt.WARN_SCENE_CHANGED
    assert events[0]["state"] == rt.STATE_ORIGINAL
    assert events[0]["message"] == rt.MSG_SCENE_CHANGED
    assert events[0]["switched"] == []
    assert events[0]["reverted"] == []
    assert events[0]["updated"] == FIXED_NOW
    assert cmds.nodes["file_body"]["fileTextureName"] == original
    assert rt.ATTR_ORIGINAL_PATH not in cmds.nodes["file_body"]["extra"]
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_SCENE_CHANGED
    assert status["ts"][TS]["updated"] == FIXED_NOW


def _file_texture_writes(cmds):
    return [
        item for item in cmds.setattr_log
        if str(item[0]).endswith(".fileTextureName")
    ]


def _popen_deferred(files, proc):
    def popen(args, **kwargs):
        job_path = Path(args[3])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        result = {
            "schema": 1,
            "job_id": job_path.parent.name,
            "generation": job.get("generation", 1),
            "status": "ok",
            "exit_code": 0,
            "ts_name": job.get("ts_name", TS),
            "files": files,
            "messages": [],
        }
        (job_path.parent / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return proc
    return popen


def test_poll_skips_switch_when_killswitch_off_mid_job(tmp_path):
    flag = {"on": True}
    original = "/src/Final/Body_BaseColor.png"
    cmds = FakeCmds({
        "file_body": {"fileTextureName": original, "uvTilingMode": 0},
    })
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    proc = FakeProc(None)
    runtime = _make_runtime(
        tmp_path, enabled=lambda: flag["on"], cmds=cmds,
        popen=_popen_deferred(files, proc), exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    cmds.setattr_log.clear()
    flag["on"] = False
    proc._code = 0
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["state"] == rt.STATE_ORIGINAL
    assert events[0]["warning"] == rt.WARN_DISABLED
    assert events[0]["message"] == rt.MSG_KILLSWITCH
    assert events[0]["switched"] == []
    assert events[0]["reverted"] == []
    assert events[0]["updated"] == FIXED_NOW
    assert _file_texture_writes(cmds) == []
    assert cmds.nodes["file_body"]["fileTextureName"] == original
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_KILLSWITCH
    assert status["ts"][TS]["updated"] == FIXED_NOW


def test_poll_skips_d3_revert_when_killswitch_off_on_fail(tmp_path):
    flag = {"on": True}
    cmds = FakeCmds(_body_nodes())
    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    proc = FakeProc(None)

    def popen_fail(args, **kwargs):
        job_path = Path(args[3])
        result = {
            "schema": 1, "job_id": job_path.parent.name, "generation": 1,
            "status": "failed", "exit_code": 12, "ts_name": TS, "files": [],
            "messages": [{"level": "error", "text": "worker failed"}],
        }
        (job_path.parent / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return proc

    runtime = _make_runtime(
        tmp_path, enabled=lambda: flag["on"], cmds=cmds, collect=collect,
        popen=popen_fail, exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    out = tmp_path / "out"
    rt.switch_ts_file_nodes(
        cmds, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}], out,
        exists_fn=_yes_exists,
    )
    converted = cmds.nodes["file_body"]["fileTextureName"]
    assert rt.ATTR_ORIGINAL_PATH in cmds.nodes["file_body"]["extra"]
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", out,
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    cmds.setattr_log.clear()
    flag["on"] = False
    proc._code = 12
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["exit_code"] == 12
    assert events[0]["state"] == rt.STATE_ORIGINAL
    assert events[0]["warning"] == rt.WARN_DISABLED
    assert events[0]["reverted"] == []
    assert events[0]["switched"] == []
    assert _file_texture_writes(cmds) == []
    assert cmds.nodes["file_body"]["fileTextureName"] == converted
    assert rt.ATTR_ORIGINAL_PATH in cmds.nodes["file_body"]["extra"]
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_KILLSWITCH


def test_poll_treats_get_enabled_exception_as_off(tmp_path):
    flag = {"boom": False}
    original = "/src/Final/Body_BaseColor.png"
    cmds = FakeCmds({
        "file_body": {"fileTextureName": original, "uvTilingMode": 0},
    })
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    proc = FakeProc(None)

    def get_enabled():
        if flag["boom"]:
            raise RuntimeError("config boom")
        return True

    runtime = _make_runtime(
        tmp_path, enabled=get_enabled, cmds=cmds,
        popen=_popen_deferred(files, proc), exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    cmds.setattr_log.clear()
    flag["boom"] = True
    proc._code = 0
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["warning"] == rt.WARN_DISABLED
    assert events[0]["state"] == rt.STATE_ORIGINAL
    assert events[0]["switched"] == []
    assert _file_texture_writes(cmds) == []
    assert cmds.nodes["file_body"]["fileTextureName"] == original
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["message"] == rt.MSG_KILLSWITCH


def test_finish_job_killswitch_checked_before_scene_id(tmp_path):
    """キルスイッチ OFF はシーン確認より先。両方該当でも scene_changed にはしない。"""
    scene = {"id": "sceneA.ma"}
    flag = {"on": True}
    original = "/src/Final/Body_BaseColor.png"
    cmds = FakeCmds({
        "file_body": {"fileTextureName": original, "uvTilingMode": 0},
    })
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    proc = FakeProc(None)
    runtime = _make_runtime(
        tmp_path, enabled=lambda: flag["on"], cmds=cmds,
        popen=_popen_deferred(files, proc), exists_fn=_yes_exists,
        scene_id_fn=lambda: scene["id"],
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    cmds.setattr_log.clear()
    scene["id"] = "sceneB.ma"
    flag["on"] = False
    proc._code = 0
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["warning"] == rt.WARN_DISABLED
    assert events[0]["message"] == rt.MSG_KILLSWITCH
    assert events[0]["warning"] != rt.WARN_SCENE_CHANGED
    assert events[0]["switched"] == []
    assert events[0]["reverted"] == []
    assert _file_texture_writes(cmds) == []
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["message"] == rt.MSG_KILLSWITCH


def _write_status_ts(root, rows):
    payload = {"schema": 1, "ts": rows}
    (root / "status.json").write_text(json.dumps(payload), encoding="utf-8")


def test_recover_orphaned_updates_only_ts_not_in_jobs(tmp_path):
    runtime = _make_runtime(tmp_path)
    root = runtime._root_path
    _write_status_ts(root, {
        "Body": {
            "state": rt.STATE_CONVERTING, "generation": 1,
            "updated": FIXED_NOW, "message": "",
        },
        "Trim": {
            "state": rt.STATE_CONVERTING, "generation": 2,
            "updated": FIXED_NOW, "message": "",
        },
    })
    runtime._jobs["live"] = {"job_id": "live", "ts_name": "Body"}
    names = runtime.recover_orphaned("proj")
    assert names == ["Trim"]
    data = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert data["ts"]["Body"]["state"] == rt.STATE_CONVERTING
    assert data["ts"]["Body"]["generation"] == 1
    assert data["ts"]["Body"]["message"] == ""
    assert data["ts"]["Trim"]["state"] == rt.STATE_ORIGINAL
    assert data["ts"]["Trim"]["generation"] == 2
    assert data["ts"]["Trim"]["message"] == rt.MSG_INTERRUPTED
    assert data["ts"]["Trim"]["updated"] == FIXED_NOW
    assert "live" in runtime._jobs


def test_recover_orphaned_missing_corrupt_or_no_project_does_not_raise(tmp_path):
    runtime = _make_runtime(tmp_path)
    assert runtime.recover_orphaned(None) == []
    assert runtime.recover_orphaned("") == []
    assert runtime.recover_orphaned("proj") == []
    (runtime._root_path / "status.json").write_text("{not-json", encoding="utf-8")
    assert runtime.recover_orphaned("proj") == []
    (runtime._root_path / "status.json").write_text("[1, 2]", encoding="utf-8")
    assert runtime.recover_orphaned("proj") == []


def test_poll_switches_when_unsaved_scene_ids_are_both_empty(tmp_path):
    original = "/src/Final/Body_BaseColor.png"
    cmds = FakeCmds({
        "file_body": {"fileTextureName": original, "uvTilingMode": 0},
    })
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    runtime = _make_runtime(
        tmp_path, cmds=cmds, popen=_popen_ok_with_files(files),
        exists_fn=_yes_exists, scene_id_fn=lambda: "",
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    events = runtime.poll()
    assert len(events) == 1
    assert "warning" not in events[0]
    assert events[0]["switched"] == ["file_body"]
    assert cmds.nodes["file_body"]["fileTextureName"] != original
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_CONVERTED_OK


def test_poll_worker_crash_writes_failed_and_reverts(tmp_path):
    original = "/src/Final/Body_BaseColor.png"
    cmds = FakeCmds({
        "file_body": {
            "fileTextureName": "/out/Body_BaseColor.png",
            "uvTilingMode": 0,
            "extra": {
                rt.ATTR_ORIGINAL_PATH: original,
                rt.ATTR_ORIGINAL_TILING: 0,
                rt.ATTR_TS_NAME: TS,
            },
        },
    })
    proc = FakeProc(None)
    runtime = _make_runtime(
        tmp_path, cmds=cmds, popen=lambda *a, **k: proc, exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_CONVERTING
    proc._code = 1
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["exit_code"] == 1
    assert events[0]["state"] == rt.STATE_FAILED
    assert events[0]["reverted"] == ["file_body"]
    assert "異常終了" in events[0]["message"]
    assert "終了コード 1" in events[0]["message"]
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_FAILED
    assert "異常終了" in status["ts"][TS]["message"]
    assert cmds.nodes["file_body"]["fileTextureName"] == original
    assert runtime.running_job_ids() == []


def test_poll_worker_crash_does_not_overwrite_terminal_status(tmp_path):
    proc = FakeProc(None)

    def popen(args, **kwargs):
        job_path = Path(args[3])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        root = Path(job["uvremap_root"])
        payload = {
            "schema": 1,
            "ts": {
                job.get("ts_name", TS): {
                    "state": rt.STATE_CONVERTED_OK,
                    "generation": job.get("generation", 1),
                    "updated": FIXED_NOW,
                    "message": "already ok",
                },
            },
        }
        (root / "status.json").write_text(json.dumps(payload), encoding="utf-8")
        return proc

    runtime = _make_runtime(tmp_path, popen=popen, exists_fn=_yes_exists)
    runtime.record_baseline("proj", [TS], ["mesh"])
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    proc._code = 1
    events = runtime.poll()
    assert events[0]["exit_code"] == 1
    assert events[0]["state"] == rt.STATE_CONVERTED_OK
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_CONVERTED_OK
    assert status["ts"][TS]["message"] == "already ok"


def test_poll_recovers_converting_rows_not_in_jobs(tmp_path):
    files = [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}]
    cmds = FakeCmds({
        "file_body": {"fileTextureName": "/src/Body_BaseColor.png", "uvTilingMode": 0},
    })
    runtime = _make_runtime(
        tmp_path, cmds=cmds, popen=_popen_ok_with_files(files), exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    root = runtime._root_path
    _write_status_ts(root, {
        "Trim": {
            "state": rt.STATE_CONVERTING, "generation": 3,
            "updated": FIXED_NOW, "message": "",
        },
    })
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], tmp_path / "src", tmp_path / "out",
        channels=[{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}],
        udim=False, timeout_s=30,
    )
    assert job_id
    runtime.poll()
    data = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert data["ts"]["Trim"]["state"] == rt.STATE_ORIGINAL
    assert data["ts"]["Trim"]["message"] == rt.MSG_INTERRUPTED
    assert data["ts"][TS]["state"] == rt.STATE_CONVERTED_OK


def test_switch_and_revert_disable_undo_and_restore_on_exception(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "Body_BaseColor.png").write_bytes(b"x")
    cmds = FakeCmds({
        "file_body": {"fileTextureName": "/src/Body_BaseColor.png", "uvTilingMode": 0},
    })
    switched = rt.switch_ts_file_nodes(
        cmds, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}],
        out, exists_fn=_yes_exists,
    )
    assert switched == ["file_body"]
    assert cmds.undo_log[0]["query"] is True
    assert cmds.undo_log[1]["stateWithoutFlush"] is False
    assert cmds.undo_log[-1]["stateWithoutFlush"] is True
    assert cmds._undo_enabled is True

    cmds.undo_log.clear()
    reverted = rt.revert_ts_file_nodes(cmds, ts_name=TS)
    assert reverted == ["file_body"]
    assert cmds.undo_log[0]["query"] is True
    assert cmds.undo_log[1]["stateWithoutFlush"] is False
    assert cmds.undo_log[-1]["stateWithoutFlush"] is True
    assert cmds._undo_enabled is True

    cmds.fail_set_attr = True
    cmds.undo_log.clear()
    cmds2 = FakeCmds({
        "file_body": {"fileTextureName": "/src/Body_BaseColor.png", "uvTilingMode": 0},
    })
    cmds2.fail_set_attr = True
    with pytest.raises(RuntimeError, match="setAttr boom"):
        rt.switch_ts_file_nodes(
            cmds2, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}],
            out, exists_fn=_yes_exists,
        )
    assert cmds2._undo_enabled is True
    assert cmds2.undo_log[-1]["stateWithoutFlush"] is True

    cmds3 = FakeCmds({
        "file_body": {"fileTextureName": "/src/Body_BaseColor.png", "uvTilingMode": 0},
    })
    cmds3.undoInfo = None
    switched = rt.switch_ts_file_nodes(
        cmds3, TS, [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}],
        out, exists_fn=_yes_exists,
    )
    assert switched == ["file_body"]


def test_msg_no_mayapy_does_not_name_a_hidden_setting():
    assert rt.MSG_NO_MAYAPY == (
        "変換用の mayapy が見つかりません。Maya のインストール先の bin フォルダに mayapy.exe があるか確認してください"
    )
    assert "mayapy_path" not in rt.MSG_NO_MAYAPY


def test_msg_killswitch_uses_enable_switch_name():
    assert rt.MSG_KILLSWITCH == "UV変換が無効のため原本を表示します"
    assert "キルスイッチ" not in rt.MSG_KILLSWITCH


# ---------------------------------------------------------------------------
# P2-b: 待ち行列・同時実行上限・保留・引き継ぎ
# ---------------------------------------------------------------------------
_CH_BC = [{"suffix": "BaseColor", "colorspace": "srgb", "kind": "color"}]


def _collect_named(*names):
    arrays, info = plane_arrays(nx=4, ny=4)
    arrays = dict(arrays)
    info = dict(info)
    names = [str(n) for n in names]
    info["ts_names"] = names
    for i in range(1, len(names)):
        arrays["ts_faces__{0}".format(i)] = np.array(arrays["ts_faces__0"], dtype=np.int32)
    return _collect_holder(arrays, info)


def _counting_collect(inner):
    state = {"n": 0}

    def collect(shape_paths, ts_names, uv_set=None):
        state["n"] += 1
        return inner(shape_paths, ts_names, uv_set)

    collect.state = inner.state
    collect.calls = state
    return collect


def _write_orphan_job(
    root, job_id, ts_name, output_dir, *,
    result=None, corrupt_job=False, scene_id="sceneA.ma", timeout_s=300,
    missing_job=False, uv_hash="hash-1", generation=1,
):
    job_dir = root / "jobs" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    job = {
        "schema": 1,
        "job_id": job_id,
        "generation": generation,
        "ts_name": ts_name,
        "quality": "final",
        "baseline_dir": str(root / "baseline" / "dummy"),
        "current_snapshot_dir": str(job_dir / "current"),
        "source_dir": str(root / "src"),
        "output_dir": str(output_dir),
        "uvremap_root": str(root),
        "timeout_s": timeout_s,
        "scene_id": scene_id,
        "uv_hash": uv_hash,
        "channels": list(_CH_BC),
        "udim": False,
        "copy_retries": 1,
    }
    if missing_job:
        pass
    elif corrupt_job:
        (job_dir / "job.json").write_text("{not-json", encoding="utf-8")
    else:
        (job_dir / "job.json").write_text(json.dumps(job), encoding="utf-8")
    if result is not None:
        (job_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    _write_status_ts(root, {
        ts_name: {
            "state": rt.STATE_CONVERTING,
            "generation": generation,
            "updated": FIXED_NOW,
            "message": "",
            "job_id": job_id,
        },
    })
    return job


def test_max_parallel_clamp_queue_and_promote(tmp_path):
    box = {"n": 2}
    popen = CapturedPopen(code=None)
    inner = _collect_named(TS, "Trim", "Hat")
    collect = _counting_collect(inner)
    runtime = _make_runtime(
        tmp_path, popen=popen, collect=collect, max_parallel_fn=lambda: box["n"],
    )
    assert runtime._max_parallel() == 2
    box["n"] = 1
    assert runtime._max_parallel() == 1
    box["n"] = 5
    assert runtime._max_parallel() == 4
    box["n"] = "nope"
    assert runtime._max_parallel() == 2
    box["n"] = None
    assert runtime._max_parallel() == 2
    box["n"] = True
    assert runtime._max_parallel() == 2
    box["n"] = 2.5
    assert runtime._max_parallel() == 2
    box["n"] = 0
    assert runtime._max_parallel() == 1
    box["n"] = 2

    runtime.record_baseline("proj", [TS, "Trim", "Hat"], ["mesh"])
    after_baseline = collect.calls["n"]
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    job_trim = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    after_two = collect.calls["n"]
    job_hat = runtime.convert_now(
        "proj", "Hat", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    assert job_body and job_trim
    assert job_hat.startswith("queued:")
    assert len(popen.calls) == 2
    assert collect.calls["n"] == after_two
    assert after_two > after_baseline
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"]["Hat"]["state"] == rt.STATE_CONVERTING
    assert status["ts"]["Hat"]["message"] == rt.MSG_QUEUED
    assert status["ts"]["Hat"]["queued"] is True
    assert "generation" in status["ts"]["Hat"]
    assert "updated" in status["ts"]["Hat"]
    runtime._jobs[job_body]["proc"]._code = 10
    runtime.poll()
    assert len(popen.calls) == 3
    assert collect.calls["n"] == after_two + 1
    hat_status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert hat_status["ts"]["Hat"]["state"] == rt.STATE_CONVERTING
    assert hat_status["ts"]["Hat"].get("queued") is not True
    running_names = {rec["ts_name"] for rec in runtime._jobs.values()}
    assert "Hat" in running_names
    assert "Trim" in running_names


def test_manual_origin_starts_before_auto(tmp_path):
    popen = CapturedPopen(code=None)
    collect = _collect_named(TS, "Trim", "Hat")
    runtime = _make_runtime(
        tmp_path, popen=popen, collect=collect, max_parallel_fn=lambda: 1,
    )
    runtime.record_baseline("proj", [TS, "Trim", "Hat"], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    q_auto = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    q_man = runtime.convert_now(
        "proj", "Hat", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="manual",
    )
    assert job_body
    assert q_auto.startswith("queued:") and q_man.startswith("queued:")
    assert runtime._queue[0]["ts_name"] == "Hat"
    assert runtime._queue[0]["origin"] == rt.ORIGIN_MANUAL
    assert runtime._queue[1]["ts_name"] == "Trim"
    runtime._jobs[job_body]["proc"]._code = 10
    runtime.poll()
    running_names = {rec["ts_name"] for rec in runtime._jobs.values()}
    assert running_names == {"Hat"}
    assert runtime._queue[0]["ts_name"] == "Trim"


def test_auto_and_manual_pending_coalesce(tmp_path):
    popen = CapturedPopen(code=None)
    collect = _collect_named(TS)
    runtime = _make_runtime(
        tmp_path, popen=popen, collect=collect, max_parallel_fn=lambda: 2,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job1 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    r1 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    r2 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    r3 = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    reserved = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="manual",
    )
    assert job1
    assert r1.startswith("queued:")
    assert r1 == r2 == r3
    assert reserved.startswith("queued:")
    assert reserved == r1
    assert runtime.has_running_job_for_ts(TS) is True
    assert len(runtime._pending) == 1
    assert len(popen.calls) == 1
    runtime._jobs[job1]["proc"]._code = 10
    runtime.poll()
    assert len(popen.calls) == 2
    running_names = {rec["ts_name"] for rec in runtime._jobs.values()}
    assert running_names == {TS}
    assert runtime._pending == {}
    assert runtime._queue == []


def test_killswitch_discards_queue_and_pending(tmp_path):
    flag = {"on": True}
    popen = CapturedPopen(code=None)
    collect = _collect_named(TS, "Trim")
    runtime = _make_runtime(
        tmp_path, enabled=lambda: flag["on"], popen=popen, collect=collect,
        max_parallel_fn=lambda: 1,
    )
    runtime.record_baseline("proj", [TS, "Trim"], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    queued = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    pending = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    assert job_body and queued.startswith("queued:") and pending.startswith("queued:")
    assert runtime._queue and runtime._pending
    flag["on"] = False
    runtime.poll()
    assert runtime._queue == []
    assert runtime._pending == {}
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"]["Trim"]["state"] == rt.STATE_ORIGINAL
    assert status["ts"]["Trim"]["message"] == rt.MSG_KILLSWITCH
    assert job_body in runtime._jobs


def _patch_status_ts(root, ts_name, **fields):
    path = root / "status.json"
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"schema": 1, "ts": {}}
    else:
        data = {"schema": 1, "ts": {}}
    table = data.setdefault("ts", {})
    if not isinstance(table, dict):
        table = data["ts"] = {}
    row = dict(table.get(ts_name) or {})
    row.update(fields)
    table[ts_name] = row
    path.write_text(json.dumps(data), encoding="utf-8")


def test_queue_launch_skips_when_scene_changed(tmp_path):
    scene = {"id": "sceneA.ma"}
    popen = CapturedPopen(code=None)
    collect = _collect_named(TS, "Trim")
    runtime = _make_runtime(
        tmp_path, popen=popen, collect=collect, max_parallel_fn=lambda: 1,
        scene_id_fn=lambda: scene["id"],
    )
    runtime.record_baseline("proj", [TS, "Trim"], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    queued = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    assert job_body and queued.startswith("queued:")
    scene["id"] = "sceneB.ma"
    runtime._jobs[job_body]["proc"]._code = 10
    runtime.poll()
    assert len(popen.calls) == 1
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"]["Trim"]["state"] == rt.STATE_ORIGINAL
    assert status["ts"]["Trim"]["message"] == rt.MSG_SCENE_CHANGED
    assert runtime._queue == []
    assert not runtime.has_running_job_for_ts("Trim")


def _adopt_runtime(tmp_path, *, enabled=True, scene_id="sceneA.ma", time_now=1000.0, mtime=1000.0):
    cmds = FakeCmds({
        "file_body": {"fileTextureName": "/src/Final/Body_BaseColor.png", "uvTilingMode": 0},
    })
    clock = {"now": time_now, "mtime": mtime, "scene": scene_id}

    def scene_id_fn():
        return clock["scene"]

    runtime = _make_runtime(
        tmp_path, enabled=enabled, cmds=cmds,
        exists_fn=_yes_exists, scene_id_fn=scene_id_fn,
        time_fn=lambda: clock["now"],
        mtime_fn=lambda _p: clock["mtime"],
    )
    runtime._clock = clock
    runtime._cmds_obj = cmds
    runtime.record_baseline("proj", [TS], ["mesh"])
    return runtime


def _ok_result(job_id, output_dir):
    return {
        "schema": 1,
        "job_id": job_id,
        "generation": 1,
        "status": "ok",
        "exit_code": 0,
        "ts_name": TS,
        "files": [{"name": "Body_BaseColor.png", "tile": 1001, "sha1": "a"}],
        "messages": [],
    }


def test_recover_orphaned_result_ok_switches(tmp_path):
    runtime = _adopt_runtime(tmp_path, scene_id="sceneA.ma")
    out = tmp_path / "out"
    job_id = "adopt-ok"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out,
        result=_ok_result(job_id, out), scene_id="sceneA.ma",
    )
    names = runtime.recover_orphaned("proj")
    assert names == []
    assert runtime.adopted_ts() == []
    assert runtime._cmds_obj.nodes["file_body"]["fileTextureName"] == str(out / "Body_BaseColor.png")
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_CONVERTED_OK


def test_recover_orphaned_result_ok_skips_switch_on_other_scene(tmp_path):
    runtime = _adopt_runtime(tmp_path, scene_id="sceneB.ma")
    out = tmp_path / "out"
    original = runtime._cmds_obj.nodes["file_body"]["fileTextureName"]
    job_id = "adopt-scene"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out,
        result=_ok_result(job_id, out), scene_id="sceneA.ma",
    )
    names = runtime.recover_orphaned("proj")
    assert names == []
    assert runtime._cmds_obj.nodes["file_body"]["fileTextureName"] == original
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_SCENE_CHANGED


def test_recover_orphaned_waits_then_finishes_on_result(tmp_path):
    runtime = _adopt_runtime(tmp_path, time_now=1000.0, mtime=1000.0)
    out = tmp_path / "out"
    job_id = "adopt-wait"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out, result=None, scene_id="sceneA.ma",
        timeout_s=300,
    )
    names = runtime.recover_orphaned("proj")
    assert names == []
    assert runtime.adopted_ts() == [TS]
    assert job_id in runtime._jobs
    assert runtime._jobs[job_id].get("proc") is None
    runtime.poll()
    assert runtime.adopted_ts() == [TS]
    (runtime._root_path / "jobs" / job_id / "result.json").write_text(
        json.dumps(_ok_result(job_id, out)), encoding="utf-8",
    )
    events = runtime.poll()
    assert events
    assert runtime.adopted_ts() == []
    assert runtime._cmds_obj.nodes["file_body"]["fileTextureName"] == str(out / "Body_BaseColor.png")


def test_recover_orphaned_timeout_is_interrupted(tmp_path):
    runtime = _adopt_runtime(tmp_path, time_now=2000.0, mtime=1000.0)
    out = tmp_path / "out"
    job_id = "adopt-timeout"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out, result=None, timeout_s=300,
    )
    names = runtime.recover_orphaned("proj")
    assert names == [TS]
    assert runtime.adopted_ts() == []
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_INTERRUPTED


def test_recover_orphaned_corrupt_job_is_interrupted(tmp_path):
    runtime = _adopt_runtime(tmp_path)
    out = tmp_path / "out"
    job_id = "adopt-corrupt"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out, result=None, corrupt_job=True,
    )
    names = runtime.recover_orphaned("proj")
    assert names == [TS]
    assert runtime.adopted_ts() == []
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_INTERRUPTED


def test_recover_orphaned_killswitch_off_does_not_switch(tmp_path):
    runtime = _adopt_runtime(tmp_path, enabled=False, scene_id="sceneA.ma")
    out = tmp_path / "out"
    original = runtime._cmds_obj.nodes["file_body"]["fileTextureName"]
    job_id = "adopt-kill"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out,
        result=_ok_result(job_id, out), scene_id="sceneA.ma",
    )
    names = runtime.recover_orphaned("proj")
    assert names == []
    assert runtime._cmds_obj.nodes["file_body"]["fileTextureName"] == original
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_ORIGINAL
    assert status["ts"][TS]["message"] == rt.MSG_KILLSWITCH


def test_msg_queued_constant():
    assert rt.MSG_QUEUED == "順番待ち"


def test_queued_status_drops_previous_job_id(tmp_path):
    original = "/src/Final/Trim_BaseColor.png"
    cmds = FakeCmds({
        "file_trim": {"fileTextureName": original, "uvTilingMode": 0},
    })
    popen = CapturedPopen(code=None)
    collect = _collect_named(TS, "Trim")
    runtime = _make_runtime(
        tmp_path, cmds=cmds, popen=popen, collect=collect,
        max_parallel_fn=lambda: 1, exists_fn=_yes_exists,
    )
    runtime.record_baseline("proj", [TS, "Trim"], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    old_id = "prev-ok"
    result = {
        "schema": 1,
        "job_id": old_id,
        "generation": 3,
        "status": "ok",
        "exit_code": 0,
        "ts_name": "Trim",
        "files": [{"name": "Trim_BaseColor.png", "tile": 1001, "sha1": "a"}],
        "messages": [],
    }
    _write_orphan_job(
        runtime._root_path, old_id, "Trim", out,
        result=result, scene_id="sceneA.ma", generation=3,
    )
    _patch_status_ts(
        runtime._root_path, "Trim",
        state=rt.STATE_CONVERTED_OK, generation=3,
        updated=FIXED_NOW, message="", job_id=old_id, pid=4242,
    )
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    queued = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    assert job_body and queued.startswith("queued:")
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    row = status["ts"]["Trim"]
    assert row["state"] == rt.STATE_CONVERTING
    assert row["queued"] is True
    assert "job_id" not in row
    assert "pid" not in row

    other = _make_runtime(
        tmp_path, cmds=cmds, popen=CapturedPopen(code=None), collect=collect,
        max_parallel_fn=lambda: 1, exists_fn=_yes_exists,
    )
    names = other.recover_orphaned("proj")
    assert "Trim" in names
    assert cmds.nodes["file_trim"]["fileTextureName"] == original
    after = json.loads(other.status_snapshot("proj").read_text(encoding="utf-8"))
    assert after["ts"]["Trim"]["state"] == rt.STATE_ORIGINAL
    assert after["ts"]["Trim"]["message"] == rt.MSG_INTERRUPTED


def test_queue_scene_change_restores_converted_ok(tmp_path):
    scene = {"id": "sceneA.ma"}
    popen = CapturedPopen(code=None)
    collect = _collect_named(TS, "Trim")
    runtime = _make_runtime(
        tmp_path, popen=popen, collect=collect, max_parallel_fn=lambda: 1,
        scene_id_fn=lambda: scene["id"],
    )
    runtime.record_baseline("proj", [TS, "Trim"], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    job_body = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    _patch_status_ts(
        runtime._root_path, "Trim",
        state=rt.STATE_CONVERTED_OK, generation=4,
        updated=FIXED_NOW, message="",
    )
    queued = runtime.convert_now(
        "proj", "Trim", ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    assert job_body and queued.startswith("queued:")
    scene["id"] = "sceneB.ma"
    runtime._jobs[job_body]["proc"]._code = 10
    runtime.poll()
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    row = status["ts"]["Trim"]
    assert row["state"] == rt.STATE_CONVERTED_OK
    assert row["generation"] == 4
    assert row["message"] == rt.MSG_SCENE_CHANGED
    assert "queued" not in row


def test_recover_orphaned_finish_event_on_next_poll(tmp_path):
    runtime = _adopt_runtime(tmp_path, scene_id="sceneA.ma")
    out = tmp_path / "out"
    job_id = "adopt-event"
    _write_orphan_job(
        runtime._root_path, job_id, TS, out,
        result=_ok_result(job_id, out), scene_id="sceneA.ma",
    )
    names = runtime.recover_orphaned("proj")
    assert names == []
    events = runtime.poll()
    assert len(events) == 1
    assert events[0]["job_id"] == job_id
    assert events[0]["ts_name"] == TS
    assert events[0]["state"] == rt.STATE_CONVERTED_OK
    assert runtime.poll() == []


# ---------------------------------------------------------------------------
# P2-c1: follow.json・P2-5b・mark_stale・手動保留
# ---------------------------------------------------------------------------
def _touch_src(src: Path, name="Body_BaseColor.png", data=b"abc", mtime_ns=1000):
    path = src / name
    path.write_bytes(data)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def test_launch_writes_follow_json_fields(tmp_path):
    import uvremap_follow as follow

    popen = CapturedPopen(code=None)
    runtime = _make_runtime(
        tmp_path, popen=popen, scene_id_fn=lambda: "sceneA.ma",
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    _touch_src(src, mtime_ns=1234)
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    assert job_id
    data = follow.load_follow(runtime._root_path)
    row = data["ts"][TS]
    assert row["last_job_id"] == job_id
    assert row["scene_id"] == "sceneA.ma"
    assert row["source_sig"] == {"Body_BaseColor.png": [3, 1234]}


def test_skip_auto_when_hash_and_sig_match(tmp_path):
    import uvremap_bridge as br
    import uvremap_follow as follow

    popen = CapturedPopen(code=None)
    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    runtime = _make_runtime(tmp_path, popen=popen, collect=collect)
    runtime.record_baseline("proj", [TS], ["mesh"])
    snap = br.arrays_to_snapshot(arrays, info, baseline_id="bl", created=FIXED_NOW)
    uv_hash = br.current_uv_hash(snap, TS)
    (runtime._root_path / "ledger.json").write_text(json.dumps({
        "schema": 1,
        "ts": {TS: {"generation": 1, "last_good_generation": 1, "uv_hash": uv_hash}},
    }), encoding="utf-8")
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    _touch_src(src, mtime_ns=2000)
    sig = follow.source_signature(src, TS, _CH_BC)
    follow.save_follow(runtime._root_path, {
        "schema": 1,
        "flag_mtime_ns": 1,
        "ts": {TS: {"source_sig": sig, "last_job_id": "old", "scene_id": "s"}},
    })
    _patch_status_ts(
        runtime._root_path, TS,
        state=rt.STATE_CONVERTED_OK, generation=3, updated=FIXED_NOW, message="ok",
    )
    skipped = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    assert skipped == ""
    assert popen.calls == []
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_CONVERTED_OK
    assert status["ts"][TS]["generation"] == 3
    assert status["ts"][TS]["message"] == follow.MSG_NO_CHANGE.format(ts=TS)

    launched = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="manual",
    )
    assert launched
    assert len(popen.calls) == 1


def test_skip_auto_requires_both_hash_and_sig(tmp_path):
    import uvremap_bridge as br
    import uvremap_follow as follow

    arrays, info = plane_arrays(nx=4, ny=4)
    collect = _collect_holder(arrays, info)
    snap = br.arrays_to_snapshot(arrays, info, baseline_id="bl", created=FIXED_NOW)
    uv_hash = br.current_uv_hash(snap, TS)
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    _touch_src(src, mtime_ns=2000)
    sig = follow.source_signature(src, TS, _CH_BC)

    popen_hash = CapturedPopen(code=None)
    runtime_hash = _make_runtime(tmp_path, popen=popen_hash, collect=collect)
    runtime_hash.record_baseline("proj", [TS], ["mesh"])
    (runtime_hash._root_path / "ledger.json").write_text(json.dumps({
        "schema": 1,
        "ts": {TS: {"generation": 1, "uv_hash": uv_hash}},
    }), encoding="utf-8")
    follow.save_follow(runtime_hash._root_path, {
        "schema": 1, "flag_mtime_ns": 1,
        "ts": {TS: {"source_sig": {"Body_BaseColor.png": [9, 9]}}},
    })
    job_hash = runtime_hash.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    assert job_hash
    assert len(popen_hash.calls) == 1

    popen_sig = CapturedPopen(code=None)
    runtime_sig = _make_runtime(tmp_path, popen=popen_sig, collect=collect)
    runtime_sig.record_baseline("proj", [TS], ["mesh"])
    (runtime_sig._root_path / "ledger.json").write_text(json.dumps({
        "schema": 1,
        "ts": {TS: {"generation": 1, "uv_hash": "other-hash"}},
    }), encoding="utf-8")
    follow.save_follow(runtime_sig._root_path, {
        "schema": 1, "flag_mtime_ns": 1,
        "ts": {TS: {"source_sig": sig}},
    })
    job_sig = runtime_sig.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
        origin="auto",
    )
    assert job_sig
    assert len(popen_sig.calls) == 1


def test_mark_stale_only_from_converted_ok(tmp_path):
    runtime = _make_runtime(tmp_path)
    _patch_status_ts(
        runtime._root_path, TS,
        state=rt.STATE_CONVERTED_OK, generation=4, updated=FIXED_NOW, message="ok",
    )
    assert runtime.mark_stale("proj", TS, "stale-now") is True
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_STALE
    assert status["ts"][TS]["generation"] == 4
    assert status["ts"][TS]["message"] == "stale-now"

    _patch_status_ts(
        runtime._root_path, TS,
        state=rt.STATE_FAILED, generation=5, updated=FIXED_NOW, message="fail",
    )
    assert runtime.mark_stale("proj", TS, "nope") is False
    status = json.loads(runtime.status_snapshot("proj").read_text(encoding="utf-8"))
    assert status["ts"][TS]["state"] == rt.STATE_FAILED
    assert status["ts"][TS]["generation"] == 5
    assert status["ts"][TS]["message"] == "fail"

    assert runtime.mark_stale("proj", "Missing", "nope") is False


def test_launch_writes_uv_fp_per_ts(tmp_path):
    import uvremap_follow as follow

    seen = {}

    def fake(shape_paths, uv_set=None):
        seen["paths"] = list(shape_paths)
        seen["uv_set"] = uv_set
        return ({str(path): (7, 3) for path in shape_paths}, 0.002)

    popen = CapturedPopen(code=None)
    runtime = _make_runtime(
        tmp_path, popen=popen, scene_id_fn=lambda: "sceneA.ma",
        uv_fingerprints_fn=fake,
    )
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    _touch_src(src, mtime_ns=1234)
    job_id = runtime.convert_now(
        "proj", TS, ["mesh", "other"], src, out, channels=_CH_BC,
        udim=False, timeout_s=30, uv_fp_shapes=["meshShape"],
    )
    assert job_id
    row = follow.load_follow(runtime._root_path)["ts"][TS]
    assert row["uv_fp"] == {"meshShape": [7, 3]}
    assert row["last_job_id"] == job_id
    assert seen["paths"] == ["meshShape"]


def test_launch_continues_when_uv_fingerprint_fails(tmp_path):
    import uvremap_follow as follow

    def boom(shape_paths, uv_set=None):
        raise RuntimeError("fingerprint failed")

    popen = CapturedPopen(code=None)
    runtime = _make_runtime(tmp_path, popen=popen, uv_fingerprints_fn=boom)
    runtime.record_baseline("proj", [TS], ["mesh"])
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    _touch_src(src)
    job_id = runtime.convert_now(
        "proj", TS, ["mesh"], src, out, channels=_CH_BC, udim=False, timeout_s=30,
    )
    assert job_id
    assert len(popen.calls) == 1
    row = follow.load_follow(runtime._root_path)["ts"][TS]
    assert "uv_fp" not in row
    assert row["last_job_id"] == job_id
