# Tools

Autodesk Maya と Adobe Substance 3D Painter 向けの制作効率化ツール集です。

使いたいツールのフォルダーを開き、その中の `README.md` の手順に従ってインストールしてください。
どのツールも、Maya へインストーラーを**ドラッグ&ドロップ**するだけで導入できます。

| フォルダー | ツール | 概要 |
| --- | --- | --- |
| [`sp_maya_livesync/`](sp_maya_livesync/) | SP → Maya Live Sync | Substance 3D Painter で塗った内容を Maya にリアルタイムで反映します。aiStandardSurface の自動作成（aiSS）、UDIM 自動セットアップも含みます。 |
| [`AnyPath/`](AnyPath/) | AnyPath | シーンを開いたときに、切れたテクスチャ・リファレンスのパスを自動で探して直す Maya プラグインです（開発中）。 |
| [`maya_file_browser/`](maya_file_browser/) | Maya File Browser | Maya にドッキングできる FBX / MA / MB / 画像用のアセットブラウザです。 |

## ダウンロード方法

GitHub の画面右上の **Code > Download ZIP** でリポジトリ全体をダウンロードし、
使いたいツールのフォルダーを取り出してください。**フォルダーの中の構成は変えずに**使ってください。

## 開発者向け

テスト・設計資料・作業ログは [`dev/`](dev/) にあります。変更履歴は [`CHANGELOG.md`](CHANGELOG.md) を参照してください。
一般の利用者は `dev/` を使う必要はありません。
