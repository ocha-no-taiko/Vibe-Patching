#!/usr/bin/env python3
"""†Vibe-Patching† ICSAF版: 本番画面・鑑賞者画面・LM Studio・Uno Q をつなぐサーバー。

Python 3 の標準ライブラリだけで動く。仕様は SPEC.md、起動手順は README.md。
"""
import argparse
import glob
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")

DEFAULTS = {
    "performer_name": "Tusq",
    "lmstudio_url": "http://localhost:1234/v1",
    "model": "",
    "unoq_usb": True,            # USBでつながっていれば、そちらを優先する
    "unoq_usb_port": 18080,      # USB転送に使うMac側のポート
    "unoq_url": "http://arduino.local:8080",
    "unoq_password": "vibeadmin",
    "tunnel": True,
    "public_url": "",
    "stage_port": 8000,
    "viewer_port": 8001,
    "chat_system_prompt": "Reply in one short sentence, under 60 characters.",
    "chat_japanese_hint": "",    # 日本語で話しかけられたときだけ、プロンプトの末尾に足す
    "cv_system_prompt": "Answer with 6 integers (0-255): PITCH, FOLD, MOD, WOGGLE, LPG, SPACE_OUT.",
    "cv_input_template": "{reply}",
    "chat_json_schema": "auto",  # "auto" / true / false
    "cv_json_schema": "auto",    # "auto" / true / false
    "reasoning_effort": "low",   # 空文字なら送らない
    "cv_temperature": 0.7,
    "history_messages": 12,
    "lm_timeout_sec": 20,
    "unoq_timeout_sec": 3,
    "qr_inverted": True,
    "ui_text": {
        "title": "†Vibe-Patching†", "chat": "> chat", "system": "> system",
        "word": "word:", "cv": "CV:", "ai_name": "AI",
        "typing": "{name} is typing...", "offline": "offline", "fallback": "fallback",
    },
}


def json_schema(key, value):
    return {"type": "json_schema", "json_schema": {
        "name": key, "strict": True,
        "schema": {"type": "object", "properties": {key: value},
                   "required": [key], "additionalProperties": False},
    }}


REPLY_SCHEMA = json_schema("reply", {"type": "string"})
CV_SCHEMA = json_schema("cv", {
    "type": "array", "minItems": 6, "maxItems": 6,
    "items": {"type": "integer", "minimum": 0, "maximum": 255},
})
# CV変換に失敗したときの乱数の範囲（PITCH, FOLD, MOD, WOGGLE, LPG, SPACE OUT）
FALLBACK_RANGES = [(40, 180), (20, 230), (0, 255), (0, 255), (80, 220), (20, 240)]

MAX_TEXT = 500           # 1発言の最大文字数
MAX_MESSAGES = 200       # 画面に残す発言数
KEEPALIVE_SEC = 600      # LM Studio は60分使わないとモデルを降ろすので、その前に触る
WARMUP_TIMEOUT = 180

# macOSのプロキシ設定に影響されないようにする
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(tag, msg):
    print(f"{time.strftime('%H:%M:%S')} [{tag}] {msg}", flush=True)


def load_config(path):
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    except FileNotFoundError:
        log("config", f"{path} がないので初期値で動かします")
        return cfg
    except ValueError as e:
        sys.exit(f"config.json の書き方に誤りがあります: {e}")
    text = {**cfg["ui_text"], **user.get("ui_text", {})}
    cfg.update(user)
    cfg["ui_text"] = text
    return cfg


def post_json(url, body, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode("utf-8"),
                                 {"Content-Type": "application/json"})
    with OPENER.open(req, timeout=max(0.1, timeout)) as r:
        return json.loads(r.read())


def describe(e):
    """本番画面に出す短い説明。"""
    reason = getattr(e, "reason", e)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(reason, ConnectionRefusedError):
        return "not running"
    return str(reason)[:80] or type(e).__name__


# ------------------------------------------------------------
# 返答の後処理
# ------------------------------------------------------------
def strip_think(text):
    """<think>...</think> を取り除く。閉じていない・開始だけ欠けている場合も扱う。"""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = text.split("</think>")[-1]
    return text.split("<think>")[0].strip()


def clean_reply(text):
    text = strip_think(text)
    try:
        text = str(json.loads(text)["reply"])
    except (ValueError, KeyError, TypeError):
        pass
    # gpt-oss が本文に混ぜることのある内部記号（<|channel|>commentary to=... など）
    text = text.split("<|message|>")[-1]
    text = re.sub(r"<\|channel\|>\s*[a-z]*(\s+to=[a-z_.]+)?", "", text)
    text = " ".join(re.sub(r"<\|[^|]*\|>", "", text).split())
    for a, b in (('"', '"'), ("“", "”"), ("「", "」")):
        if len(text) > 2 and text[0] == a and text[-1] == b:
            text = text[1:-1].strip()
    return text[:MAX_TEXT]


def parse_llm_response(text):
    """python/main.py の parse_llm_response と同じ方法で6つの整数を取り出す。"""
    m = re.search(r"\d{1,3}(?:\s*,\s*\d{1,3}){5}", text)
    if m:
        return [min(255, int(n)) for n in re.findall(r"\d+", m.group(0))[:6]]
    nums = [int(n) for n in re.findall(r"\b\d{1,3}\b", text) if int(n) <= 255]
    return nums[:6] if len(nums) >= 6 else None


def parse_cv(text):
    text = strip_think(text)
    try:
        cv = json.loads(text)["cv"]
        if len(cv) == 6:
            return [max(0, min(255, int(v))) for v in cv]
    except (ValueError, KeyError, TypeError):
        pass
    return parse_llm_response(text)


def random_cv():
    return [random.randint(lo, hi) for lo, hi in FALLBACK_RANGES]


# ------------------------------------------------------------
# LM Studio
# ------------------------------------------------------------
class LMStudio:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg["lmstudio_url"].rstrip("/")
        self.model = cfg["model"]
        self.effort = cfg["reasoning_effort"]
        self.cv_schema = cfg["cv_json_schema"] is not False
        self.chat_schema = cfg["chat_json_schema"] is True
        self.last_used = 0.0

    def _pick_model(self, timeout):
        if self.model:
            return
        with OPENER.open(self.base + "/models", timeout=timeout) as r:
            ids = [m["id"] for m in json.loads(r.read()).get("data", [])]
        ids = [i for i in ids if "embed" not in i.lower()]
        if not ids:
            raise RuntimeError("LM Studio に会話用のモデルがありません")
        self.model = ids[0]
        log("LM", f"使うモデル: {self.model}")

    def _call(self, messages, timeout, **extra):
        deadline = time.monotonic() + timeout
        self._pick_model(timeout)
        body = {"model": self.model, "messages": messages, "stream": False, **extra}
        if self.effort:
            body["reasoning_effort"] = self.effort
        url = self.base + "/chat/completions"
        try:
            data = post_json(url, body, deadline - time.monotonic())
        except urllib.error.HTTPError as e:
            # reasoning_effort を知らないモデルなら、外して一度だけやり直す
            if e.code != 400 or not self.effort or b"reasoning" not in e.read().lower():
                raise
            self.effort = ""
            body.pop("reasoning_effort")
            data = post_json(url, body, deadline - time.monotonic())
        self.last_used = time.monotonic()
        return data["choices"][0]["message"]

    def warm_up(self):
        msg = self._call([{"role": "user", "content": "hi"}], WARMUP_TIMEOUT, max_tokens=16)
        thinks = bool(msg.get("reasoning") or msg.get("reasoning_content")
                      or "<think>" in (msg.get("content") or ""))
        # 思考過程を出すモデル（gpt-oss など）は、スキーマを指定すると思考を飛ばす。
        # 会話では内部の独り言が混ざらなくなるので使い、CV変換では値がほぼ0になるので使わない。
        if thinks and self.cfg["cv_json_schema"] == "auto":
            self.cv_schema = False
        if thinks and self.cfg["chat_json_schema"] == "auto":
            self.chat_schema = True
        log("LM", f"準備完了（思考過程: {'あり' if thinks else 'なし'} / json_schema: "
                  f"会話 {'○' if self.chat_schema else '×'}, CV {'○' if self.cv_schema else '×'}）")

    def ping(self):
        self._call([{"role": "user", "content": "hi"}], WARMUP_TIMEOUT, max_tokens=1)

    def chat(self, history):
        system = self.cfg["chat_system_prompt"]
        # 短い日本語には英語で返しがちなので、こちらで判定して念を押す
        if self.cfg["chat_japanese_hint"] and re.search("[ぁ-んァ-ヶ一-龥]", history[-1]["content"]):
            system += "\n" + self.cfg["chat_japanese_hint"]
        msgs = [{"role": "system", "content": system}] + history
        deadline = time.monotonic() + self.cfg["lm_timeout_sec"]
        reply = ""
        if self.chat_schema:
            try:
                reply = clean_reply(self._call(msgs, deadline - time.monotonic(),
                                               response_format=REPLY_SCHEMA).get("content"))
            except urllib.error.HTTPError as e:
                if e.code != 400:
                    raise
                self.chat_schema = False
                log("LM", "会話の json_schema 指定が使えないので、指定なしで再試行します")
        if not reply:
            reply = clean_reply(self._call(msgs, deadline - time.monotonic()).get("content"))
        if not reply:
            raise RuntimeError("empty reply")
        return reply

    def to_cv(self, reply):
        """返答文を整数6個にする。失敗したら例外。"""
        deadline = time.monotonic() + self.cfg["lm_timeout_sec"]
        msgs = [{"role": "system", "content": self.cfg["cv_system_prompt"]},
                {"role": "user",
                 "content": self.cfg["cv_input_template"].replace("{reply}", reply)}]
        temp = self.cfg["cv_temperature"]
        if self.cv_schema:
            try:
                cv = parse_cv(self._call(msgs, deadline - time.monotonic(), temperature=temp,
                                         response_format=CV_SCHEMA).get("content"))
                if cv and any(cv):
                    return cv
            except urllib.error.HTTPError as e:
                if e.code == 400:
                    self.cv_schema = False
                log("LM", f"json_schema 指定が失敗（HTTP {e.code}）。指定なしで再試行します")
        # 数値以外や、音が消える「全部0」が返ったら、時間内で一度だけやり直す
        for _ in range(2):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("CV変換が時間切れです")
            text = self._call(msgs, left, temperature=temp).get("content")
            cv = parse_cv(text)
            if cv and any(cv):
                return cv
        raise ValueError(f"6つの整数を取り出せませんでした: {text!r:.80}")


# ------------------------------------------------------------
# Uno Q
# ------------------------------------------------------------
def find_adb():
    """Arduino App Lab（または Arduino IDE）が入れた adb を探す。"""
    found = glob.glob(os.path.expanduser("~/Library/Arduino15/packages/arduino/tools/adb/*/adb"))
    return shutil.which("adb") or (sorted(found)[-1] if found else None)


class UnoQ:
    """CVを順番に1つずつ送る。送信待ちの間に新しい値が来たら、最新だけを送る。

    USB（adb の転送）とネットワークの2経路を持ち、片方が失敗したらもう片方で送る。
    """

    def __init__(self, cfg, on_change):
        self.base = cfg["unoq_url"].rstrip("/")
        self.password = cfg["unoq_password"]
        self.timeout = cfg["unoq_timeout_sec"]
        self.on_change = on_change
        self.cond = threading.Condition()
        self.pending = None
        self.started = None     # 送信を始めた時刻
        self.failed = False
        self.ip = None
        self.usb_port = cfg["unoq_usb_port"]
        self.adb = find_adb() if cfg["unoq_usb"] else None
        self.routes = [("USB", self._post_usb)] if self.adb else []
        self.routes.append(("ネットワーク", self._post_net))
        self.route = None       # 最後に成功した経路

    def offline(self):
        with self.cond:
            slow = self.started and time.monotonic() - self.started > self.timeout
            return bool(self.failed or slow)

    def send(self, cv):
        with self.cond:
            self.pending = cv
            if self.started is None:
                self.started = time.monotonic()
            self.cond.notify()

    def _post(self, path, body):
        error = None
        # 前回成功した経路から試す
        for name, post in sorted(self.routes, key=lambda r: r[0] != self.route):
            try:
                res = post(path, body)
            except urllib.error.HTTPError:
                raise       # Uno Q には届いているので、経路を変えても同じ
            except Exception as e:
                error = e
                continue
            if name != self.route:
                self.route = name
                log("Uno Q", f"{name}経由でつながりました")
            return res
        raise error

    def _post_usb(self, path, body):
        # 挿し直すと転送の設定が消えるので、毎回かけ直す（設定済みなら一瞬で終わる）
        subprocess.run([self.adb, "forward", f"tcp:{self.usb_port}", "tcp:8080"], check=True,
                       timeout=2, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        return post_json(f"http://127.0.0.1:{self.usb_port}{path}", body, self.timeout)

    def _post_net(self, path, body):
        """arduino.local の名前解決は遅いことがあるので、成功したIPを覚えて使う。"""
        u = urllib.parse.urlsplit(self.base)
        if u.scheme != "http":
            return post_json(self.base + path, body, self.timeout)
        if self.ip is None:
            self.ip = socket.getaddrinfo(u.hostname, u.port or 80, socket.AF_INET,
                                         socket.SOCK_STREAM)[0][4][0]
        try:
            return post_json(f"http://{self.ip}:{u.port or 80}{path}", body, self.timeout)
        except urllib.error.HTTPError:
            raise
        except Exception:
            self.ip = None      # 次は名前解決からやり直す
            raise

    def check(self):
        try:
            self._post("/api/admin/login", {"password": self.password})
            log("Uno Q", "接続できました")
        except urllib.error.HTTPError as e:
            log("Uno Q", "パスワードが違います（config.json の unoq_password）" if e.code == 403
                else f"HTTP {e.code}（ボード側のアプリの版を確認してください）")
        except Exception as e:
            log("Uno Q", f"接続できません: USB / {self.base} ({describe(e)})。次のターンでまた送ります")

    def loop(self):
        self.check()
        while True:
            with self.cond:
                while self.pending is None:
                    self.cond.wait()
                cv, self.pending = self.pending, None
                self.started = time.monotonic()
            try:
                res = self._post("/api/admin/cv", {"values": cv, "password": self.password})
                failed = not res.get("ok")
                log("Uno Q", f"拒否されました: {res}" if failed else f"送信 {cv}（{self.route}）")
            except Exception as e:
                failed = True
                log("Uno Q", f"送信に失敗: {e!r}")
            with self.cond:
                self.failed = failed
                self.started = time.monotonic() if self.pending else None
            self.on_change()


# ------------------------------------------------------------
# 状態と1ターンの流れ
# ------------------------------------------------------------
class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.lm = LMStudio(cfg)
        self.unoq = UnoQ(cfg, self.touch)
        self.name = cfg["performer_name"]
        self.ai_name = cfg["ui_text"]["ai_name"]
        self.version = int(time.time() * 1000)  # 再起動しても前回と重ならない値から始める
        self.messages = []
        self.draft = ""
        self.draft_seq = 0
        self.ai_busy = False
        self.word = None
        self.cv = None
        self.fallback = False
        self.error = "loading model..."
        self.lm_ready = False
        self.restore = None      # 失敗した文 {"id", "text"}。本番画面が入力欄に戻す
        self.turn = 0
        self.cleared_turn = 0    # /clear より前のターンの結果は捨てる
        self.cv_turn = 0
        self.viewer_url = ""

    def touch(self):
        with self.lock:
            self.version += 1

    def set_viewer_url(self, url):
        with self.lock:
            if url != self.viewer_url:
                self.viewer_url = url
                self.version += 1
                log("QR", url)

    def snapshot(self, stage):
        offline = self.unoq.offline() if stage else False
        with self.lock:
            s = {
                "v": self.version, "messages": self.messages[-MAX_MESSAGES:],
                "draft": self.draft, "ai_busy": self.ai_busy,
                "word": self.word, "cv": self.cv, "viewer_url": self.viewer_url,
            }
            if stage:   # ここから下は鑑賞者へ渡さない
                s.update(offline=offline, fallback=self.fallback,
                         error=self.error, restore=self.restore)
            return s

    def set_draft(self, text, seq):
        with self.lock:
            if seq <= self.draft_seq:   # 遅れて届いた古い通信
                return
            self.draft_seq = seq
            if text != self.draft:
                self.draft = text
                self.version += 1

    def send(self, text, seq):
        """本番者の発言を受け付ける。戻り値は (受け付けたか, 理由)。"""
        text = text.strip()[:MAX_TEXT]
        with self.lock:
            if text == "/clear":
                self.turn += 1
                self.cleared_turn = self.turn
                self.messages, self.word, self.cv = [], None, None
                self.ai_busy = self.fallback = False
                if self.lm_ready:
                    self.error = ""
            elif not text:
                return False, "empty"
            elif self.ai_busy:
                return False, "busy"
            else:
                self.turn += 1
                self.messages.append({"who": self.name, "text": text})
                self.ai_busy = True
                self.error = ""
                threading.Thread(target=self._run_turn, args=(self.turn, text),
                                 daemon=True).start()
            self.draft = ""
            self.draft_seq = max(self.draft_seq, seq)
            self.version += 1
            return True, ""

    def _history(self):
        msgs = self.messages[-self.cfg["history_messages"]:]
        out = [{"role": "user" if m["who"] == self.name else "assistant",
                "content": m["text"]} for m in msgs]
        # assistant から始まる履歴を拒むモデルがあるので、先頭は必ず user にする
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def _run_turn(self, turn, text):
        t0 = time.monotonic()
        try:
            with self.lock:
                history = self._history()
            reply = self.lm.chat(history)
        except Exception as e:
            log("chat", f"失敗: {e!r}")
            with self.lock:
                if turn <= self.cleared_turn:
                    return
                self.messages.pop()     # 文は入力欄に戻すので、二重に残さない
                self.ai_busy = False
                self.lm_ready = False   # lm_loop にモデルの状態を確かめさせる
                self.error = "AI: " + describe(e)
                self.restore = {"id": turn, "text": text}
                self.version += 1
            return
        with self.lock:
            if turn <= self.cleared_turn:
                return
            self.messages.append({"who": self.ai_name, "text": reply})
            self.ai_busy = False
            self.version += 1
        t1 = time.monotonic()
        fallback = False
        try:
            cv = self.lm.to_cv(reply)
        except Exception as e:
            log("CV", f"変換に失敗したので乱数で代替: {e!r}")
            cv, fallback = random_cv(), True
        with self.lock:
            # /clear 済み、または次のターンのCVが先に出ていれば捨てる
            if turn <= self.cleared_turn or turn < self.cv_turn:
                return
            self.cv_turn = turn
            self.word, self.cv, self.fallback = reply, cv, fallback
            self.version += 1
            self.unoq.send(cv)
        log("turn", f"返答 {t1 - t0:.1f}秒 + CV {time.monotonic() - t1:.1f}秒: {reply} → {cv}")

    def lm_loop(self):
        """モデルを読み込ませ、その後は降ろされないように保つ。"""
        while True:
            try:
                if not self.lm_ready:
                    log("LM", "モデルを確認しています…")
                    self.lm.warm_up()
                    with self.lock:
                        self.lm_ready = True
                        self.error = ""
                        self.version += 1
                elif time.monotonic() - self.lm.last_used > KEEPALIVE_SEC:
                    self.lm.ping()
            except Exception as e:
                log("LM", f"応答なし: {e!r}")
                with self.lock:
                    self.lm_ready = False
                    if not self.ai_busy:
                        self.error = "LM Studio: " + describe(e)
                        self.version += 1
            time.sleep(5)


# ------------------------------------------------------------
# 公開URL（QR）
# ------------------------------------------------------------
def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))     # 実際には何も送らず、使われる経路のIPだけ調べる
        ip = s.getsockname()[0]
        if not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    for i in range(10):     # インターネットに出られないLANの場合
        try:
            ip = subprocess.run(["ipconfig", "getifaddr", f"en{i}"], capture_output=True,
                                text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            break
        if ip:
            return ip
    return "127.0.0.1"


class Publisher:
    def __init__(self, app):
        self.app = app
        self.port = app.cfg["viewer_port"]
        self.tunnel_url = ""
        self.proc = None
        self.stopping = False

    def url_loop(self):
        fixed = self.app.cfg["public_url"]
        while True:
            self.app.set_viewer_url(fixed or self.tunnel_url
                                    or f"http://{lan_ip()}:{self.port}/")
            if fixed:
                return
            time.sleep(2)

    def tunnel_loop(self):
        cfg = self.app.cfg
        if cfg["public_url"] or not cfg["tunnel"]:
            return
        exe = shutil.which("cloudflared") or next(
            (p for p in ("/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared")
             if os.path.exists(p)), None)
        if not exe:
            log("tunnel", "cloudflared がないので、LAN内のURLを使います")
            return
        if glob.glob(os.path.expanduser("~/.cloudflared/config.y*ml")):
            log("tunnel", "~/.cloudflared に設定ファイルがあり、Quick Tunnel が失敗する可能性があります")
        while True:
            try:
                self._run_tunnel(exe)
            except OSError as e:
                log("tunnel", f"起動できません: {e}")
            if self.stopping:
                return
            self.tunnel_url = ""
            log("tunnel", "切れました。LAN内のURLに切り替え、15秒後に再接続します")
            time.sleep(15)

    def _run_tunnel(self, exe):
        log("tunnel", "Cloudflare Quick Tunnel を起動しています…")
        self.proc = subprocess.Popen(
            [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        url = ""
        for line in self.proc.stdout:
            # エラー文に出る api.trycloudflare.com は公開URLではない
            m = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", line)
            if m:
                url = m.group(0) + "/"
            if url and "Registered tunnel connection" in line:
                self.tunnel_url = url
            if " ERR " in line and not self.stopping:
                log("tunnel", line.strip()[:200])
        self.proc.wait()

    def stop(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ------------------------------------------------------------
# HTTP
# ------------------------------------------------------------
FILES = {
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/qrcode.js": ("qrcode.js", "text/javascript; charset=utf-8"),
    "/static/jost-latin.woff2": ("jost-latin.woff2", "font/woff2"),
    "/static/jost-latin-ext.woff2": ("jost-latin-ext.woff2", "font/woff2"),
}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def server_bind(self):
        # 標準の実装はホスト名の逆引きをするため、オフラインの会場で数秒止まることがある
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, socket.timeout)):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    """鑑賞者用（GETのみ）。本番者用は StageHandler。"""
    protocol_version = "HTTP/1.1"
    server_version = "VibePatching"
    sys_version = ""
    timeout = 30
    wbufsize = -1
    stage = False
    index = "viewer.html"
    app = None

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        if code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def reply_file(self, name, ctype):
        try:
            with open(os.path.join(STATIC, name), "rb") as f:
                body = f.read()
        except OSError:
            return self.reply(404, {"ok": False})
        self.reply(200, body, ctype, "no-cache")

    def allowed(self):
        return True

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {"ok": False})
        path, _, query = self.path.partition("?")
        if path == "/":
            self.reply_file(self.index, "text/html; charset=utf-8")
        elif path in FILES:
            self.reply_file(*FILES[path])
        elif path == "/api/state":
            s = self.app.snapshot(self.stage)
            # 変化がなければ番号だけ返して、鑑賞者が多いときの通信量を減らす
            if query == f"v={s['v']}":
                s = {k: s[k] for k in ("v", "offline") if k in s}
            self.reply(200, s)
        elif path == "/api/ui":
            cfg = self.app.cfg
            self.reply(200, {"name": self.app.name, "text": cfg["ui_text"],
                             "qr_inverted": cfg["qr_inverted"]})
        else:
            self.reply(404, {"ok": False})

    def do_POST(self):
        self.reply(405, {"ok": False})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_POST


class StageHandler(Handler):
    stage = True
    index = "stage.html"

    def allowed(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        return host in ("localhost", "127.0.0.1")

    def do_POST(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not self.allowed() or ctype != "application/json":
            return self.reply(403, {"ok": False})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 65536:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            text, seq = str(body["text"]), int(body["seq"])
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"ok": False})
        if self.path == "/api/draft":
            self.app.set_draft(text[:MAX_TEXT], seq)
            self.reply(200, {"ok": True})
        elif self.path == "/api/send":
            ok, why = self.app.send(text, seq)
            self.reply(200, {"ok": ok, "error": why})
        else:
            self.reply(404, {"ok": False})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    cfg = load_config(ap.parse_args().config)

    app = Handler.app = App(cfg)
    try:
        stage = Server(("127.0.0.1", cfg["stage_port"]), StageHandler)
        viewer = Server(("0.0.0.0", cfg["viewer_port"]), Handler)
    except OSError as e:
        sys.exit(f"ポート {cfg['stage_port']} / {cfg['viewer_port']} を開けません（{e}）。"
                 "別のアプリが使っていないか確認してください")

    pub = Publisher(app)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(0))
    try:
        for target in (viewer.serve_forever, app.lm_loop, app.unoq.loop,
                       pub.url_loop, pub.tunnel_loop):
            threading.Thread(target=target, daemon=True).start()
        log("起動", f"本番画面: http://127.0.0.1:{cfg['stage_port']}/")
        stage.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    log("終了", "停止します")
    pub.stop()
    os._exit(0)     # 通信中のスレッドを待たずに終わる


if __name__ == "__main__":
    main()
