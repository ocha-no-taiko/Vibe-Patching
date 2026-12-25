# †Vibe-Patching† ICSAF版 仕様書

対象: Claude Code
作成日: 2026-12-25
本番: ICSAF2026（2026-12-26・27、東京音楽大学 池袋キャンパス）

## 0. 進め方

- 本番直前なので、フェーズ順に実装し、フェーズごとに動作確認して止まれる状態にする。
- 新しいコードは `icsaf/` の中だけに置く。`python/` と `sketch/`（Uno Q側の v1.2.1）は変更しない。
- Mac側は Python 3 の標準ライブラリと素の HTML/CSS/JS で作る。pip と npm のビルドは使わない。
- 外部CDNに依存しない（会場がオフラインでも画面が出るようにする）。

## 1. 変更点

1. UIを `mockups/stage.png`（本番画面）と `mockups/viewer.png`（鑑賞者画面）に合わせる。
2. AIをMac内のLM Studioのモデルにする。
3. AIの返答だけをCV1〜CV6に変換する。Tusqの入力は変換しない。
4. 本番画面のQRを読み込むと、鑑賞者画面が開く。

## 2. 構成

```
本番画面(ブラウザ) ─→ Mac: icsaf/server.py ─→ LM Studio (localhost:1234)
                          │
                          ├─ HTTP ─→ Uno Q (既存アプリ :8080) ─→ volca modular
                          │
鑑賞者のスマホ ←── 閲覧専用ポート（LAN または Cloudflare Tunnel）
```

1ターンの流れ:

1. Tusqが本番画面で入力して Enter。
2. チャットに `Tusq:` の発言を追加する。
3. 会話用の呼び出しでAIの返答を作り、`AI:` として表示する。
4. 返答文だけを変換用の呼び出しに渡し、整数6個を得る。
5. `word:` と `CV:` を更新し、同じタイミングで Uno Q へ送る。

## 3. 既存のUno Qアプリ（`python/main.py`、変更しない）

CV送信には既存のAPIを使う。

```
POST http://<uno-q>:8080/api/admin/cv
Content-Type: application/json
{"values": [p, f, m, w, l, s], "password": "<管理者パスワード>"}
```

- 値は 0〜255 の整数を6個。順番は PITCH, FOLD, MOD, WOGGLE, LPG, SPACE OUT。
- 成功は `{"ok": true, "params": "..."}`。失敗は 400（値）、403（パスワード）、502（MCU）。
- 起動時の疎通確認は `POST /api/admin/login`（body は `{"password": ...}`）。
- パスワードのコード上の初期値は `ADMIN_PASSWORD`（main.py）。設定ファイルで変えられるようにする。
- 変化はMCU側のスルーレート制限で滑らかになる。
- 本番中は、Uno Q側の観客キューとMIDI Autoを使わない。使うとCVが上書きされる。
- Uno Q側の Cloudflare Tunnel が動いていると観客がキューに投稿できるので、止めておく。
- ボードに入っている版に `/api/admin/cv` があるかは未確認。最初に確認する。

## 4. LM Studio

- ベースURLは `http://localhost:1234/v1`。LM Studioの Developer タブでサーバーを起動しておく。
- モデル名は設定で指定できる。空なら `GET /v1/models` から埋め込み用以外を選び、選んだ名前を起動ログに出す。
- 起動時に短いリクエストを1回送り、モデルを読み込ませる。
- 思考過程を出すモデルは遅くなるので避ける。`<think>...</think>` が返った場合は取り除く。

### 4.1 会話用の呼び出し

- 直近12発言を履歴として渡す。
- システムプロンプトは設定ファイルに置く。初期値:

```
You are the AI inside a sound artwork called Vibe-Patching. Chat casually with Tusq.
Reply in one short sentence, under 60 characters, in the language Tusq used.
```

### 4.2 CV変換用の呼び出し

- 入力はAIの返答文のみ。履歴は渡さない。
- `response_format` の `json_schema` で `{"cv": [整数6個]}` を指定する。
- モデルがスキーマ指定に対応しない場合は指定なしで再試行し、`python/main.py` の `parse_llm_response` と同じ方法で数値を取り出す。
- temperature は 0.7。
- システムプロンプトの初期値:

```
You are a synthesizer patch generator for KORG volca modular.
Interpret the given words as a sound and answer with 6 integers (0-255):
PITCH, FOLD, MOD, WOGGLE, LPG, SPACE_OUT.
Examples: sharp kick: 128,30,0,10,230,20 / cosmic drone: 60,180,100,200,120,230 /
glitchy noise: 200,255,255,255,180,50 / sad ambient: 60,40,30,60,80,230.
```

## 5. サーバー（`icsaf/server.py`）

ポートを2つに分ける。Tunnel経由のアクセスは localhost から来るので、IPでは本番者と鑑賞者を区別できないため。

| ポート | 待受 | 内容 |
|---|---|---|
| 8000 | 127.0.0.1 | 本番画面、送信、入力中テキストの更新 |
| 8001 | 0.0.0.0 | 鑑賞者画面と状態取得。GETのみ |

- `ThreadingHTTPServer` を使う。LM呼び出しとUno Q送信は別スレッドで行い、画面の応答を止めない。
- 状態は0.4秒間隔のポーリングで配る。Quick Tunnel は Server-Sent Events に対応していないので、SSEは使わない。
- 返答の生成中は次の送信を受け付けず、入力欄の文字は残す。
- 8001で返す状態には、エラー内容、Uno Qのアドレス、パスワードを含めない。
- 8000は `Host` が localhost か 127.0.0.1 で、`Content-Type: application/json` の POST だけ受け付ける。

状態の形:

```json
{
  "messages": [{"who": "Tusq", "text": "Hi."}, {"who": "AI", "text": "Hello!"}],
  "draft": "That's good :)",
  "ai_busy": false,
  "word": "Vibing :)",
  "cv": [100, 100, 100, 100, 100, 100],
  "viewer_url": "http://192.168.1.10:8001/"
}
```

- 入力中テキストは本番画面から150ms間隔までで送る。古い通信が後から届いても上書きしないよう、連番を付ける。
- IME変換中の Enter（`isComposing`）では送信しない。
- 入力欄で `/clear` と送ると、会話履歴と画面を消す。

## 6. 画面

共通:

- 背景 `#131313`、文字と線は白、書体は `Futura, Jost, "Hiragino Sans", sans-serif`。
- Android用に Jost を使う場合は、woff2 を `static/` に同梱する。同梱できなければ端末の書体でよい。
- 画面の文字列は `textContent` で入れ、HTMLとして解釈させない。
- 画像を見て寸法を合わせる。以下は読み取った目安。

### 6.1 本番画面（`mockups/stage.png`、基準 1083×722）

- 画面全体を使う。文字と余白は `min(vw/1083, vh/722)` を単位にして拡大縮小し、左右の列は幅を半分ずつにする。
- ヘッダー高さ40。左に `†Vibe-Patching†`、右に時計 `HH:MM:SS`。下に1pxの線。
- 左列: `> chat`、発言（名前の行と本文の行、発言の間は1行空ける）。文字24、行送り43。
- 左列の右端に自作のスクロールバー（幅20、白いつまみと白枠のトラック）。新しい発言で最下部へ移動する。
- その下に `Tusq is typing...` または `AI is typing...`（どちらでもなければ空白）。
- 最下部に入力欄（高さ40）と `↩` ボタン。
- 中央に縦の破線。
- 右列: `> system`、`word:`、返答文（文字36、長い場合は折り返して最大3行）、`CV:`、CV1〜CV3とCV4〜CV6の2行3列、QR（約290角の黒地の中に約234角）。
- 値がまだない状態は `-` を表示する。
- Uno Qへの送信に失敗したときだけ `CV:` の横に `offline`、乱数で代替したときだけ `fallback` を小さく出す。

### 6.2 鑑賞者画面（`mockups/viewer.png`、縦長）

- 閲覧専用。送信ボタンはなく、入力欄は本番画面の入力中テキストを映すだけにする。
- 内容はヘッダー、チャット、スクロールバー、入力中表示、入力欄。system、CV、時計、QRは出さない。
- 画像の横幅1607をスマホの画面幅に対応させる（390px幅で本文は約18px）。高さは `100dvh` に合わせ、チャット欄を伸縮させる。
- 画像の外側の白い余白は、書き出し時の余白とみなして再現しない。

## 7. QRと公開URL

QRは本番画面内でローカル生成する（外部のQR APIは使わない。単一ファイルのJSライブラリを `static/` に同梱してよい）。URLは次の順で決める。

1. 設定の `public_url` が空でなければ、それを使う。
2. `tunnel` が true で `cloudflared` があれば、`cloudflared tunnel --url http://localhost:8001` を子プロセスで起動し、出力から `https://*.trycloudflare.com` を読み取る。終了時に子プロセスも止める。
3. どちらでもなければ `http://<MacのLAN内IP>:8001/`。

- LAN内IPを使う場合、鑑賞者のスマホはMacと同じネットワークに入る必要がある。
- `~/.cloudflared/config.yaml` があると Quick Tunnel は使えない。
- Quick Tunnel は同時処理中のリクエストが200件まで。

## 8. 失敗時の動作

本番中に画面と音を止めないことを優先する。

| 失敗 | 動作 |
|---|---|
| 会話の呼び出しが失敗・20秒超過 | 本番画面にだけエラーを出し、入力欄に文を戻す |
| CV変換が失敗 | 乱数で6値を作る（PITCH 40〜180、FOLD 20〜230、MOD 0〜255、WOGGLE 0〜255、LPG 80〜220、SPACE OUT 20〜240）。`fallback` を表示 |
| Uno Qへ送れない（3秒超過） | 画面は更新し、`offline` を表示。次のターンで再送する |
| cloudflared が失敗 | LAN内IPのQRに切り替える |

## 9. ファイル

```
icsaf/
  SPEC.md
  mockups/{stage.png, viewer.png}
  server.py
  config.json
  start.command      # 実行権限を付ける。caffeinate -i python3 server.py
  static/            # stage.html, viewer.html, style.css, app.js, QRライブラリ, 書体
  README.md          # 本番の起動手順
```

`config.json` の項目と初期値:

```json
{
  "performer_name": "Tusq",
  "lmstudio_url": "http://localhost:1234/v1",
  "model": "",
  "unoq_url": "http://arduino.local:8080",
  "unoq_password": "vibeadmin",
  "tunnel": true,
  "public_url": "",
  "stage_port": 8000,
  "viewer_port": 8001,
  "chat_system_prompt": "4.1の初期値",
  "cv_system_prompt": "4.2の初期値"
}
```

## 10. 実装順と完了条件

### フェーズ1（必須）

- LM Studio、サーバー、本番画面、Uno Qへの送信。
- 完了条件: 1ターンで返答が表示され、`word:` と CV が更新され、volcaの音が変わる。LM StudioかUno Qを止めても画面が固まらない。

### フェーズ2

- 鑑賞者画面と、LAN内IPのQR。
- 完了条件: スマホでQRを読み、発言と入力中テキストが1秒以内に映る。8001から送信できない。

### フェーズ3

- Cloudflare Quick Tunnel。
- 完了条件: Wi-Fiを切ったスマホ（モバイル回線）でQRから開ける。

### テスト

- 実機の前に、LM StudioとUno Qの代わりになる小さな模擬サーバーで1ターンと失敗時の動作を確認する。
- 本番画面を1083×722、鑑賞者画面を390×844で撮り、モックアップと見比べる。

## 11. 本番前の確認（人が行う）

- Uno QとMacを会場と同じ条件のネットワークにつなぐ。会場Wi-Fiは端末同士の通信を遮断する場合があるので、持ち込みルーターかスマホのテザリングを試す。
- LM Studioのサーバー起動とモデルの読み込み。
- `brew install cloudflared`（フェーズ3を使う場合）。
- 予備として、Uno Qの既存Web UI（Settings の Direct CV と Instant Deploy）を使える状態にしておく。
