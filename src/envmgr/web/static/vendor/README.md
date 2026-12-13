# 同梱している外部のライブラリ

CDN を使わず、npm の配布物からそのまま置いている（中身は変えない）。版を上げるときは、npm の integrity（sha512）で
配布物を照合してからファイルを入れ替え、この表の版と SHA-256 を直す（`tests/unit/test_static.py` が表とファイルを照合する）。

| ファイル | ライブラリ | 版 | SHA-256 | ライセンス |
|---|---|---|---|---|
| `htmx.min.js` | [htmx](https://htmx.org)（npm `htmx.org` の `dist/htmx.min.js`） | 2.0.11 | `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717` | 0BSD（`htmx.LICENSE.txt`） |
| `plotly.min.js` | [plotly.js](https://plotly.com/javascript/)（npm `plotly.js-dist-min`） | 2.35.3 | `fc84e3cfa55d23d3654c562ea5deb3c274eb6972a6adf66941d1a821e34825e4` | MIT（`plotly.LICENSE.txt`） |
| `swagger-ui-bundle.js` | [Swagger UI](https://github.com/swagger-api/swagger-ui)（npm `swagger-ui-dist`） | 5.36.0 | `b164c5a22535e40dae08c00271674a67e437ec195098c55fcedf8ffac7ac3c88` | Apache-2.0（`swagger-ui.LICENSE.txt`、`swagger-ui.NOTICE.txt`）。含まれるものは `swagger-ui-bundle.js.LICENSE.txt` |
| `swagger-ui.css` | 同上 | 5.36.0 | `7eb9f5a125e4bc9b3f0b71869b66d1a3d7c501f972f53d44ef91c2ae6c5bda5e` | 同上（`swagger-ui.LICENSE.txt`） |
