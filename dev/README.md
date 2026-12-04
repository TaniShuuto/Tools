# dev（開発者向け）

一般の利用者は、このフォルダーを使う必要はありません。各ツールの導入方法はリポジトリ直下の `README.md` を参照してください。

| 場所 | 内容 |
| --- | --- |
| `sp_maya_livesync/tests/` | sp_maya_livesync の自動テスト（pytest） |
| `sp_maya_livesync/tools_uvremap/` | UV 再マップ機能を Maya 実機で確かめるための検証スクリプト |
| `docs/uvremap/` | UV 再マップ機能の仕様・設計資料（`CONTRACT*.md`、`uv_remap_design_v0.2.md` など） |
| `docs/uvremap/archive/` | 実装時の質疑・レビュー・作業ログ（記録として保存。最新の仕様ではありません） |
| `docs/AnyPath/` | AnyPath の再設計計画書と実装メモ |

## テストの実行

リポジトリ直下で実行します（必要なのは `pytest` と `numpy` です）。

```bash
python -m pytest -q dev/sp_maya_livesync/tests --ignore=dev/sp_maya_livesync/tests/test_maya_live_sync.py
```

`test_maya_live_sync.py` は Maya 本体（`mayapy`）が必要なため、通常の Python では除外します。

テストはソースを `sp_maya_livesync/maya/` と `sp_maya_livesync/substance_painter/` から読み込みます。
フォルダー構成を変えた場合は `dev/sp_maya_livesync/tests/_paths.py` を直してください。
