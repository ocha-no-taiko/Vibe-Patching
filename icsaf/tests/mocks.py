#!/usr/bin/env python3
"""LM Studio と Uno Q の代わりになる模擬サーバー。

直接実行すると、模擬サーバーにつないだ本番画面と鑑賞者画面を立ち上げる（実機なしの練習用）:
    python3 tests/mocks.py        → http://127.0.0.1:8100/ と http://127.0.0.1:8101/
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server.py")
PASSWORD = "test-password"


class _Mock:
    def __init__(self, port=0):
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _run(self, body):
                try:
                    code, data = mock.handle(self.path, body)
                    raw = json.dumps(data).encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except ConnectionError:
                    pass    # 相手が時間切れで切った

            def do_GET(self):
                self._run(None)

            def do_POST(self):
                self._run(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class MockLM(_Mock):
    """動作は属性で切り替える。"""

    def __init__(self, port=0):
        self.replies = ["Hello!", "Vibing :)"]
        self.cv_text = '{"cv": [100, 100, 100, 100, 100, 100]}'
        self.thinks = False         # 思考過程を出すモデルのふりをする
        self.reject = ()            # この名前の引数が来たら400を返す
        self.fail_chat = self.fail_cv = False
        self.chat_delay = self.cv_delay = 0.0
        self.requests = []
        super().__init__(port)

    def handle(self, path, body):
        if path == "/v1/models":
            return 200, {"data": [{"id": "text-embedding-mock"}, {"id": "mock-chat"}]}
        self.requests.append(body)
        for key in self.reject:
            if key in body:
                return 400, {"error": f"unsupported: {key}"}
        system = body["messages"][0]["content"] if body["messages"][0]["role"] == "system" else ""
        if not system:      # 起動時の読み込み
            return self._ok("")
        if "synthesizer" in system:
            time.sleep(self.cv_delay)
            return (500, {"error": "mock"}) if self.fail_cv else self._ok(self.cv_text)
        time.sleep(self.chat_delay)
        if self.fail_chat:
            return 500, {"error": "mock"}
        n = sum(m["role"] == "user" for m in body["messages"]) - 1
        reply = self.replies[n % len(self.replies)]
        return self._ok(json.dumps({"reply": reply}) if "response_format" in body else reply)

    def _ok(self, text):
        msg = {"role": "assistant", "content": text}
        if self.thinks:
            msg["reasoning"] = "Let me think."
        return 200, {"choices": [{"message": msg, "finish_reason": "stop"}]}


class MockUnoQ(_Mock):
    """python/main.py の /api/admin/login と /api/admin/cv と同じ応答をする。"""

    def __init__(self, port=0):
        self.received = []
        self.delay = 0.0
        self.mcu_error = False
        super().__init__(port)

    def handle(self, path, body):
        if body.get("password") != PASSWORD:
            return 403, {"ok": False, "error": "Wrong password"}
        if path == "/api/admin/login":
            return 200, {"ok": True}
        if path != "/api/admin/cv":
            return 404, {}
        v = body.get("values")
        if not (isinstance(v, list) and len(v) == 6
                and all(type(x) is int and 0 <= x <= 255 for x in v)):
            return 400, {"ok": False, "error": "CV values must be 6 integers 0-255"}
        time.sleep(self.delay)
        if self.mcu_error:
            return 502, {"ok": False, "error": "MCU error"}
        self.received.append(v)
        return 200, {"ok": True, "params": ",".join(map(str, v))}


def start_server(lm_port, unoq_port, stage_port, viewer_port, stdout=None, env=None, **config):
    """模擬サーバーにつないだ server.py を起動する。config.json の本物は使わない。"""
    cfg = {
        "lmstudio_url": f"http://127.0.0.1:{lm_port}/v1",
        "unoq_url": f"http://127.0.0.1:{unoq_port}", "unoq_password": PASSWORD,
        "unoq_usb": False,
        "stage_port": stage_port, "viewer_port": viewer_port, "tunnel": False,
        "cv_system_prompt": "You are a synthesizer patch generator.", **config,
    }
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    with f:
        json.dump(cfg, f)
    return subprocess.Popen([sys.executable, "-B", SERVER, "--config", f.name],
                            stdout=stdout, stderr=subprocess.STDOUT, env=env)


if __name__ == "__main__":
    lm, unoq = MockLM(), MockUnoQ()
    lm.chat_delay, lm.cv_delay = 1.5, 0.5
    proc = start_server(lm.port, unoq.port, 8100, 8101)
    try:
        proc.wait()
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
