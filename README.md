# 見開きPDF分割

横長の見開きページを、左右の単ページの PDF に分割する Mac アプリです。

初期設定では、`資料.pdf` を分割すると同じフォルダに `資料_単頁.pdf` ができます。元の PDF はそのまま残ります。専用フォルダや指定したフォルダへの保存も選べます。

v1.3 では「文字・注釈を編集可能なまま保存」で、コメントへの返信やその続きも親コメントと一緒に残します。以前の出力で返信が抜けている場合は、返信が残っている元の見開き PDF から分割し直してください。画像として保存すると返信の履歴は残りません。

通常の保存時は、画像や埋め込みフォントをページ間で共有し、解像度を下げずに容量の増加を抑えます。

Apple Silicon（M1以降）、macOS 13 以降で動きます。処理は Mac の中だけで行い、PDF を外部へ送りません。

## アプリを入手する

[Releases](https://github.com/moriyakeiichi/divide-pdf/releases/latest) の `divide-pdf-mac.zip` をダウンロードし、展開して `見開きPDF分割.app` を開きます。

初回に「開発元を確認できない」と出たときは、アプリを右クリックして「開く」を選んでください。Apple の公証は行っていません。

操作、保存先、分割位置、注釈の扱い、コマンド版の使い方は [使い方.md](使い方.md) にまとめています。

## ソースからビルドする

Apple Silicon の Mac、Xcode Command Line Tools、Python 3.12 を使います。配布時は同梱する Python とライブラリの対応 OS も確認してください。v1.3 の配布版では、最初のコマンドの代わりに `uv venv --managed-python --python 3.12.16 --seed .build-env` で環境を作成しました。

```sh
python3.12 -m venv .build-env
.build-env/bin/python -m pip install -r requirements-build.txt
.build-env/bin/python -m unittest discover -s tests -v
.build-env/bin/python build_apps.py
```

`divide_pdf.py` は従来のコマンド版です。コメントの返信を残す場合は Mac アプリを使ってください。

## ライセンス

このアプリは GNU Affero General Public License v3.0（AGPL-3.0）です。全文は [LICENSE](LICENSE) にあります。

Copyright (C) 2026 moriyakeiichi

PyMuPDF（AGPL-3.0）と Python（PSF License）を同梱しています。各ライブラリの表記はアプリ内の `Contents/Resources/Licenses` にあります。このリポジトリが、配布するアプリに対応するソースです。
