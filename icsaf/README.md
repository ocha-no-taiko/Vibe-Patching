# †Vibe-Patching† ICSAF版

Tusq と、Mac内のLM Studioで動くAIが会話し、AIの返答だけを CV1〜CV6 に変換して volca modular へ送る。
鑑賞者は、本番画面のQRから会話を閲覧できる。仕様は [SPEC.md](SPEC.md)。

## 本番の起動手順

1. **Uno Q**: Arduino App Lab で「†Vibe-Patching† v1.2.1 (PW update)」を Run する。
   - 同じ名前が2つある。使うのは2026-12-02に追加した版（フォルダ名の末尾が `20261202-185214`）。
     v1.4 は、CVを受け取ったときにボード内の通信が固まる不具合が直っていないので使わない。
   - Uno Q側の Cloudflare Tunnel は、Uno Qのターミナルで `sudo systemctl stop cloudflared` を実行して止める
     （再起動すると復活する）。観客キューと MIDI Auto は使わない。どちらもCVが上書きされる。
2. **接続**: Mac と Uno Q を USB でつなぐ。できれば同じWi-Fiにも入れておく。
   USBを優先し、使えなければ自動でWi-Fi（`unoq_url`）に切り替わる。挿し直しても設定は要らない。
3. **LM Studio**: Developer タブでサーバーを起動する。モデルの読み込みは次の手順で自動的に行う。
4. **`start.command` をダブルクリック**する。本番画面がブラウザで開くので、全画面にする。
5. ターミナルで次の3つを確かめる。
   - `[LM] 準備完了`（本番画面の `loading model...` も消える。初回は30秒ほどかかる）
   - `[Uno Q] USB経由でつながりました`（Wi-Fiなら「ネットワーク経由」）
   - `[QR] https://….trycloudflare.com/`
6. 1回送信して音が変わること、モバイル回線のスマホでQRから開けることを確かめる。

止めるときは、ターミナルで `Ctrl+C` を押すかウインドウを閉じる。トンネルも一緒に止まる。
**トンネルのURLは起動するたびに変わる**ので、QRを印刷・配布する場合は起動し直さない。

## 操作

| 操作 | 動作 |
|---|---|
| Enter / `↩` | 送信。返答の生成中は送信されず、文字は残る |
| `/clear` を送信 | 会話と画面を消す。返答を待っている間も使える（音は変わらない） |

## 表示が出たとき

| 表示 | 意味と対処 |
|---|---|
| `offline`（CV: の横） | Uno Qに送れていない。会話は続けられ、次のターンでまた送る |
| `fallback`（CV: の横） | AIがCVを作れず、乱数で代替した。対処は不要 |
| `AI: timeout` | 20秒以内に返答がなかった。文は入力欄に戻るので、もう一度送る |
| `AI: not running` | LM Studio のサーバーが止まっている。起動すれば自動でつながる |
| `server disconnected` | `server.py` が止まっている。`start.command` を起動し直す |
| QRが `http://192.168…` になった | トンネルが切れた。15秒ごとに自動で再接続する。その間は同じWi-Fiのスマホだけが開ける |
| `ポート 8000 / 8001 を開けません` | ほかのアプリが使っている。止めるか、`config.json` でポートを変える |

予備の操作手段として、Uno Qの既存Web UI（Settings の Direct CV と Instant Deploy）も開いておく。

## 設定（`config.json`）

変更したら起動し直す。

| 項目 | 内容 |
|---|---|
| `performer_name` | 本番者の表示名 |
| `model` | LM Studio のモデル名。空なら自動で選ぶ |
| `unoq_usb` / `unoq_usb_port` | USB接続を使うか / 転送に使うMac側のポート。App Lab が入れる `adb` を使う |
| `unoq_url` / `unoq_password` | Wi-Fiで使う Uno Q のURLと管理者パスワード。名前で見つからなければ `http://<IP>:8080` |
| `tunnel` | `false` にすると、LAN内のURLだけを使う |
| `public_url` | 決まったURLで公開する場合に書く。トンネルは起動しない |
| `chat_system_prompt` / `cv_system_prompt` | 会話用・CV変換用のプロンプト |
| `chat_japanese_hint` | 日本語で話しかけられたときだけ、会話用プロンプトに足す文 |
| `cv_input_template` | CV変換に渡す文の枠。`{reply}` にAIの返答が入る |
| `chat_json_schema` / `cv_json_schema` | `"auto"` / `true` / `false`。下の「モデルについて」を参照 |
| `reasoning_effort` | 思考の長さ。空文字にすると送らない |
| `cv_temperature` / `history_messages` | CV変換の temperature / 会話に渡す発言数 |
| `lm_timeout_sec` / `unoq_timeout_sec` | 待ち時間の上限（秒） |
| `qr_inverted` | `true` は黒地に白（モックアップどおり）。読めない端末があれば `false` で白地に黒にする |
| `ui_text` | 画面の文字列 |

`unoq_password` を変えた場合、このリポジトリは公開なので、`config.json` をプッシュしない。

### モデルについて

`openai/gpt-oss-20b` のように思考過程を出すモデルは、`json_schema` を指定すると思考を飛ばす。
実測では次の違いがあったため、`"auto"` は起動時にモデルの種類を調べて使い分ける。

- 会話: 指定しないと、内部の独り言や記号が返答に約3割混ざった。指定すると40回中0回 → **指定する**
- CV変換: 指定すると、6値がほぼ0になった。指定しないと妥当な値になった → **指定しない**

思考過程を出さないモデルでは、会話は指定なし、CV変換は指定ありになる。

## 実機なしの練習とテスト

```bash
python3 tests/mocks.py
```

LM Studio と Uno Q の模擬サーバーにつないだ画面が、`http://127.0.0.1:8100/`（本番）と `http://127.0.0.1:8101/`（鑑賞者）で開く。

```bash
python3 tests/test_server.py
```

1ターンの流れ、失敗時の動作、鑑賞者側から操作できないことなどを確かめる（約30秒）。

## 同梱物のライセンス

- `static/qrcode.js`: [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator) 2.0.4（MIT）
- `static/jost-*.woff2`: [Jost*](https://github.com/indestructible-type/Jost)（SIL OFL 1.1、`static/jost-OFL.txt`）
