#!/usr/bin/env python3
"""server.py の動作確認。実機は使わない。

    python3 tests/test_server.py          全部
    python3 tests/test_server.py clear    名前に clear を含むものだけ
"""
import http.client
import itertools
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)),
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")]
import server  # noqa: E402
from mocks import PASSWORD, MockLM, MockUnoQ, start_server  # noqa: E402

RANGES = server.FALLBACK_RANGES
_ports = itertools.count(21000 + os.getpid() % 500 * 20)
_port_lock = threading.Lock()


def free_port():
    with _port_lock:
        for p in _ports:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", p)):
                    return p


class Env:
    """模擬サーバーと server.py の1組。"""

    def __init__(self, lm=None, wait=True, **config):
        self.lm = lm or MockLM()
        self.unoq = MockUnoQ()
        self.sp, self.vp = free_port(), free_port()
        self.log = tempfile.TemporaryFile("w+", encoding="utf-8")
        config = {"lm_timeout_sec": 2, "unoq_timeout_sec": 1, **config}
        self.proc = start_server(self.lm.port, self.unoq.port, self.sp, self.vp,
                                 stdout=self.log, **config)
        self.seq = itertools.count(1)
        until(self.up, 10)
        if wait:
            until(lambda: self.state()["error"] == "", 10)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.proc.terminate()
        self.proc.wait(10)
        if exc[0]:
            self.log.seek(0)
            print(self.log.read())

    def up(self):
        try:
            return self.state()
        except OSError:
            return None

    def req(self, port, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            c.request(method, path, body, headers or {})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def state(self, port=None):
        return json.loads(self.req(port or self.sp, "GET", "/api/state")[1])

    def post(self, path, text, seq=None):
        body = json.dumps({"text": text, "seq": next(self.seq) if seq is None else seq})
        return json.loads(self.req(self.sp, "POST", path, body,
                                   {"Content-Type": "application/json"})[1])

    def say(self, text):
        return self.post("/api/send", text)

    def logs(self):
        self.log.flush()
        with open(self.log.fileno(), encoding="utf-8", closefd=False) as f:
            f.seek(0)
            return f.read()


def until(cond, sec=6):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.03)
    raise AssertionError("時間内に条件を満たしませんでした")


def in_ranges(cv):
    return len(cv) == 6 and all(lo <= v <= hi for v, (lo, hi) in zip(cv, RANGES))


# ---------------------------------------------------------------- テスト
def test_parse():
    p = server.parse_cv
    assert p('{"cv": [1,2,3,4,5,300]}') == [1, 2, 3, 4, 5, 255]
    assert p("Here are the 6 values: 128, 64, 32, 0, 200, 50") == [128, 64, 32, 0, 200, 50]
    assert p("PITCH: 160, FOLD: 40, MOD: 80, WOGGLE: 150, LPG: 220, SPACE_OUT: 180") == \
        [160, 40, 80, 150, 220, 180]
    assert p("<think>1,2,3,4,5,6</think>10,20,30,40,50,60") == [10, 20, 30, 40, 50, 60]
    assert p('{"cv": [1,2]}') is None and p("no numbers") is None and p(None) is None
    c = server.clean_reply
    assert c("<think>hm</think>\n Hi\n there ") == "Hi there"
    assert c("thinking...</think>Hi") == "Hi" and c("<think>never ends") == ""
    assert c('"Hello!"') == "Hello!"
    assert c('{"reply": "元気だよ！"}') == "元気だよ！"
    assert c("<|channel|>commentary to=developerもっと熱く行こう！") == "もっと熱く行こう！"
    assert c('<|channel|>commentary to=developer <|constrain|>json<|message|>{"a":1}') == '{"a":1}'
    assert c("<|channel|>final<|message|>Hey there!<|end|>") == "Hey there!"
    assert all(in_ranges(server.random_cv()) for _ in range(500))


def test_one_turn():
    with Env() as e:
        s = e.state()
        assert s["word"] is None and s["cv"] is None and s["messages"] == []
        assert e.say("Hi.")["ok"]
        s = until(lambda: (lambda s: s["cv"] and s)(e.state()))
        assert s["messages"] == [{"who": "Tusq", "text": "Hi."}, {"who": "AI", "text": "Hello!"}]
        assert s["word"] == "Hello!" and s["cv"] == [100] * 6
        assert not (s["ai_busy"] or s["offline"] or s["fallback"] or s["error"])
        until(lambda: e.unoq.received == [[100] * 6])
        cv_req = [r for r in e.lm.requests if "response_format" in r][0]
        assert cv_req["temperature"] == 0.7
        # 変換に渡すのはAIの返答だけ
        assert [m["content"] for m in cv_req["messages"][1:]] == ["Hello!"]


def test_history():
    with Env() as e:
        for i in range(8):
            assert e.say(f"m{i}")["ok"]
            until(lambda: len(e.state()["messages"]) == 2 * i + 2)
        last = [r for r in e.lm.requests if "Chat" in r["messages"][0]["content"]
                or "Reply" in r["messages"][0]["content"]][-1]["messages"][1:]
        assert last[0]["role"] == "user" and last[-1]["content"] == "m7"
        assert 10 <= len(last) <= 12, len(last)


def test_chat_failure():
    with Env() as e:
        e.lm.fail_chat = True
        e.say("keep me")
        s = until(lambda: (lambda s: s["restore"] and s)(e.state()))
        assert s["restore"]["text"] == "keep me" and s["error"]
        assert s["messages"] == [] and not s["ai_busy"] and s["cv"] is None
        assert "error" not in e.state(e.vp) and "restore" not in e.state(e.vp)
        e.lm.fail_chat = False
        assert e.say("again")["ok"]
        until(lambda: e.state()["cv"])


def test_chat_timeout():
    with Env() as e:
        e.lm.chat_delay = 4
        t = time.monotonic()
        e.say("slow")
        # 待っている間も画面は応答し、次の送信は断られる
        assert e.state()["ai_busy"] and e.say("second")["error"] == "busy"
        assert time.monotonic() - t < 0.5
        s = until(lambda: (lambda s: s["restore"] and s)(e.state()))
        assert 1.8 < time.monotonic() - t < 3 and "timeout" in s["error"], s


def test_default_timeouts():
    """config.json と同じ 20秒 / 3秒 の設定で、時間どおりに切り替わる。"""
    with Env(lm_timeout_sec=20, unoq_timeout_sec=3) as e:
        e.unoq.delay = 8
        t = time.monotonic()
        e.say("Hi.")
        until(lambda: e.state()["cv"])
        until(lambda: e.state()["offline"], 5)
        assert 2.8 < time.monotonic() - t < 4.5
        e.lm.chat_delay = 30
        t = time.monotonic()
        e.say("slow")
        until(lambda: e.state()["restore"], 24)
        assert 19 < time.monotonic() - t < 22


def test_lm_stopped():
    with Env() as e:
        e.lm.stop()
        t = time.monotonic()
        e.say("anyone?")
        s = until(lambda: (lambda s: s["restore"] and s)(e.state()))
        assert "not running" in s["error"] and time.monotonic() - t < 1.5
        e.lm = MockLM(e.lm.port)        # 立ち上げ直せば続けられる
        assert e.say("anyone?")["ok"]
        until(lambda: e.state()["cv"])


def test_lm_absent_at_start():
    lm = MockLM()
    lm.stop()
    with Env(lm=lm, wait=False) as e:
        until(lambda: "not running" in e.state()["error"])
        e.lm = MockLM(lm.port)
        until(lambda: e.state()["error"] == "", 10)


def test_cv_fallback():
    with Env() as e:
        e.lm.fail_cv = True
        e.say("Hi.")
        s = until(lambda: (lambda s: s["cv"] and s)(e.state()))
        assert s["fallback"] and in_ranges(s["cv"]) and s["word"] == "Hello!"
        until(lambda: e.unoq.received == [s["cv"]])
        e.lm.fail_cv, e.lm.cv_text = False, "I cannot do that"
        e.say("Hi again")
        until(lambda: len(e.state()["messages"]) == 4)
        s = until(lambda: (lambda s: s["word"] == "Vibing :)" and s)(e.state()))
        assert s["fallback"] and in_ranges(s["cv"])
        e.lm.cv_text = "0,0,0,0,0,0"        # 全部0は音が消えるので採用しない
        e.say("third")
        until(lambda: len(e.state()["messages"]) == 6)
        until(lambda: len(e.unoq.received) == 3)
        assert in_ranges(e.unoq.received[-1])


def test_schema_unsupported():
    with Env() as e:
        e.lm.reject = ("response_format",)
        e.lm.cv_text = "10, 20, 30, 40, 50, 60"
        e.say("Hi.")
        s = until(lambda: (lambda s: s["cv"] and s)(e.state()))
        assert s["cv"] == [10, 20, 30, 40, 50, 60] and not s["fallback"]


def test_reasoning_model():
    lm = MockLM()
    lm.thinks, lm.cv_text = True, "10, 20, 30, 40, 50, 60"
    with Env(lm=lm) as e:
        e.say("Hi.")
        s = until(lambda: (lambda s: s["cv"] and s)(e.state()))
        assert s["cv"] == [10, 20, 30, 40, 50, 60] and s["word"] == "Hello!"
        # 会話だけスキーマを使い、CV変換では使わない
        used = [r["response_format"]["json_schema"]["name"] for r in lm.requests
                if "response_format" in r]
        assert used == ["reply"], used


def test_reasoning_model_without_schema():
    lm = MockLM()
    lm.thinks, lm.reject = True, ("response_format",)
    with Env(lm=lm) as e:
        e.say("Hi.")
        s = until(lambda: (lambda s: s["cv"] and s)(e.state()))
        assert s["word"] == "Hello!" and s["cv"] == [100] * 6


def test_reasoning_effort_unsupported():
    lm = MockLM()
    lm.reject = ("reasoning_effort",)
    with Env(lm=lm) as e:
        e.say("Hi.")
        assert until(lambda: e.state()["cv"]) == [100] * 6


def test_unoq_offline_and_resend():
    with Env() as e:
        e.unoq.mcu_error = True
        e.say("Hi.")
        s = until(lambda: (lambda s: s["offline"] and s)(e.state()))
        assert s["word"] == "Hello!" and s["cv"] == [100] * 6
        assert "offline" not in e.state(e.vp)
        e.unoq.mcu_error = False
        e.say("next")
        until(lambda: e.unoq.received and not e.state()["offline"])


def test_unoq_stopped():
    with Env() as e:
        e.unoq.stop()
        t = time.monotonic()
        e.say("Hi.")
        until(lambda: e.state()["offline"])
        assert e.state()["cv"] and time.monotonic() - t < 2


def test_unoq_usb_and_network():
    """USBを優先し、抜けたらネットワーク、ネットワークが切れたらUSBに戻る。"""
    usb = MockUnoQ()
    with tempfile.TemporaryDirectory() as d:
        fake = os.path.join(d, "adb")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(fake, 0o755)
        env = {**os.environ, "PATH": d + ":" + os.environ["PATH"]}
        with Env(env=env, unoq_usb=True, unoq_usb_port=usb.port) as e:
            e.say("a")
            until(lambda: len(usb.received) == 1)
            usb.stop()
            e.say("b")
            until(lambda: len(e.unoq.received) == 1)
            assert not e.state()["offline"]
            usb = MockUnoQ(usb.port)
            e.unoq.stop()
            until(lambda: not e.state()["ai_busy"])
            e.say("c")
            until(lambda: len(usb.received) == 1)
            assert not e.state()["offline"]


def test_japanese_hint():
    with Env(chat_japanese_hint="日本語で") as e:
        for i, text in enumerate(("Hi.", "こんにちは", "ok")):
            e.say(text)
            until(lambda: len(e.state()["messages"]) == 2 * i + 2)
        system = [r["messages"][0]["content"] for r in e.lm.requests
                  if r["messages"][-1]["content"] in ("Hi.", "こんにちは", "ok")]
        assert ["日本語で" in s for s in system] == [False, True, False], system


def test_unoq_latest_wins():
    with Env(unoq_timeout_sec=3) as e:
        e.unoq.delay = 0.6
        for i, n in enumerate((11, 22, 33)):
            e.lm.cv_text = json.dumps({"cv": [n] * 6})
            e.say(f"m{i}")
            until(lambda: e.state()["cv"] == [n] * 6)
        until(lambda: e.unoq.received and e.unoq.received[-1] == [33] * 6)
        time.sleep(0.8)
        assert e.unoq.received[-1] == [33] * 6 and len(e.unoq.received) <= 3


def test_clear():
    with Env() as e:
        e.say("Hi.")
        until(lambda: e.state()["cv"])
        e.lm.chat_delay = 0.6
        e.say("in flight")
        assert e.say("/clear")["ok"]        # 返答待ちでも消せる
        s = e.state()
        assert s["messages"] == [] and s["cv"] is None and s["word"] is None and not s["ai_busy"]
        time.sleep(1)
        s = e.state()
        assert s["messages"] == [] and s["cv"] is None      # 遅れて届いた返答は捨てる


def test_draft_order():
    with Env() as e:
        e.post("/api/draft", "abc", 1000)
        e.post("/api/draft", "ab", 999)
        assert e.state(e.vp)["draft"] == "abc"
        e.post("/api/send", "abc", 1001)
        e.post("/api/draft", "abc", 1000)
        assert e.state(e.vp)["draft"] == ""


def test_security():
    J = {"Content-Type": "application/json"}
    body = json.dumps({"text": "x", "seq": 1})
    with Env() as e:
        for path in ("/api/send", "/api/draft", "/"):
            for method in ("POST", "PUT", "DELETE", "OPTIONS"):
                assert e.req(e.vp, method, path, body, J)[0] == 405, (method, path)
        assert e.req(e.sp, "POST", "/api/send", body, {"Content-Type": "text/plain"})[0] == 403
        assert e.req(e.sp, "POST", "/api/send", body, {**J, "Host": "evil.example"})[0] == 403
        assert e.req(e.sp, "GET", "/api/state", None, {"Host": "evil.example"})[0] == 403
        assert e.req(e.sp, "POST", "/api/send", "not json", J)[0] == 400
        for path in ("/../config.json", "/static/../config.json", "/config.json", "/server.py"):
            assert e.req(e.vp, "GET", path)[0] == 404, path
        e.unoq.mcu_error = True
        e.say("Hi.")
        until(lambda: e.state()["offline"])
        seen = b"".join(e.req(e.vp, "GET", p)[1] for p in ("/", "/api/state", "/api/ui"))
        assert PASSWORD.encode() not in seen and str(e.unoq.port).encode() not in seen
        # 本番画面のポートは、このMacの外からは開けない
        ip = server.lan_ip()
        if ip != "127.0.0.1":
            with socket.socket() as s:
                s.settimeout(1)
                assert s.connect_ex((ip, e.sp)) != 0
            with socket.socket() as s:
                s.settimeout(1)
                assert s.connect_ex((ip, e.vp)) == 0


def test_public_url():
    with Env(public_url="https://example.com/show") as e:
        until(lambda: e.state()["viewer_url"] == "https://example.com/show")
    with Env() as e:
        assert until(lambda: e.state()["viewer_url"]) == f"http://{server.lan_ip()}:{e.vp}/"


def test_tunnel():
    """偽の cloudflared で、接続 → 切断 → LAN内URLへの切り替えと、終了時の後始末を見る。"""
    with tempfile.TemporaryDirectory() as d:
        fake, flag = os.path.join(d, "cloudflared"), os.path.join(d, "die")
        with open(fake, "w") as f:
            f.write('#!/bin/sh\necho "ERR https://api.trycloudflare.com/tunnel"\n'
                    'echo "|  https://fake-name.trycloudflare.com  |"\nsleep 0.5\n'
                    'echo "INF Registered tunnel connection connIndex=0"\n'
                    f'while [ ! -e "{flag}" ]; do sleep 0.1; done\n')
        os.chmod(fake, 0o755)
        env = {**os.environ, "PATH": d + ":" + os.environ["PATH"]}
        with Env(tunnel=True, env=env) as e:
            lan = f"http://{server.lan_ip()}:{e.vp}/"
            assert until(lambda: e.state()["viewer_url"]) == lan    # つながるまではLAN内URL
            until(lambda: e.state()["viewer_url"] == "https://fake-name.trycloudflare.com/")
            open(flag, "w").close()
            until(lambda: e.state()["viewer_url"] == lan)
        assert e.proc.returncode == 0
        os.remove(flag)
        with Env(tunnel=True, env=env) as e:
            until(lambda: "fake-name" in e.state()["viewer_url"])
        assert e.proc.returncode == 0
        assert subprocess.run(["pgrep", "-f", fake], capture_output=True).stdout == b""


def test_many_viewers():
    """鑑賞者100人が0.4秒ごとに見に来ても、応答が遅れない。"""
    with Env() as e:
        for i in range(3):
            e.say(f"m{i}")
            until(lambda: len(e.state()["messages"]) == 2 * i + 2)
        times, end = [], time.monotonic() + 4

        def viewer():
            c = http.client.HTTPConnection("127.0.0.1", e.vp, timeout=5)
            v = 0
            while time.monotonic() < end:
                t = time.monotonic()
                c.request("GET", f"/api/state?v={v}")
                v = json.loads(c.getresponse().read())["v"]
                times.append(time.monotonic() - t)
                time.sleep(0.4)
            c.close()

        ts = [threading.Thread(target=viewer) for _ in range(100)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        times.sort()
        p95 = times[int(len(times) * 0.95)]
        assert len(times) > 700 and p95 < 0.4, (len(times), p95)


def main():
    word = sys.argv[1] if len(sys.argv) > 1 else ""
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and word in n]

    def run(item):
        t = time.monotonic()
        try:
            item[1]()
            err = ""
        except Exception:
            err = traceback.format_exc()
        print(f"{'NG' if err else 'OK'}  {item[0]} ({time.monotonic() - t:.1f}s)", flush=True)
        if err:
            print(err, flush=True)
        return not err

    # 負荷のテストだけは、ほかの影響を受けないように最後に単独で動かす
    alone = [t for t in tests if t[0] == "test_many_viewers"]
    with ThreadPoolExecutor(6) as ex:
        ok = list(ex.map(run, [t for t in tests if t not in alone]))
    ok += [run(t) for t in alone]
    print(f"{sum(ok)}/{len(ok)} 成功")
    sys.exit(not all(ok))


if __name__ == "__main__":
    main()
