# -*- coding: utf-8 -*-
"""
游泳实时监测系统 —— HTTP 服务端
================================
零第三方依赖，仅用 Python 标准库实现。

启动：
    python server.py                # 默认 http://127.0.0.1:8080
    python server.py --port 9000 --open

接口一览：
    GET  /                       监测大屏（静态页面）
    GET  /api/meta               场馆、运动员、阈值等静态配置
    GET  /api/stream             SSE 实时数据流（1 帧/秒）
    GET  /api/snapshot           当前完整快照（一次性，便于调试）
    GET  /api/history            历史心率/配速序列
    GET  /api/laps               某运动员分段成绩
    GET  /api/export             导出本场快照 CSV
    POST /api/event              注入演示事件 {athlete_id, kind}
    POST /api/reset              重置本场训练
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import mimetypes
import os
import queue
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
sys.path.insert(0, BASE_DIR)

# 本地姿态模型运行时需要的 MIME（Windows 注册表里常缺 .mjs / .wasm 的映射）
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/octet-stream", ".task")

import config as C                     # noqa: E402
from simulator import Engine           # noqa: E402
from storage import Storage            # noqa: E402
from technique import TechniqueHub     # noqa: E402
from live import LIVE                  # noqa: E402

ENGINE = Engine()
TECH = TechniqueHub()
STORAGE: Storage = None                 # 延迟到 main 里初始化


# --------------------------------------------------------------------------
class Server(ThreadingHTTPServer):
    """SSE 是长连接，页面跳转/关闭时客户端会直接断开，
    这类连接级异常属于正常现象，不打堆栈以免刷屏。"""
    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError,
                            BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "SwimMonitor/1.0"
    protocol_version = "HTTP/1.1"

    # ---------------- 日志：只保留错误 ----------------
    def log_message(self, fmt, *args):
        if str(args[0]).startswith(("4", "5")) if args else False:
            sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------------- 工具方法 ----------------
    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    # ---------------- GET ----------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/meta":
            return self._send_json(C.public_config())
        if path == "/api/stream":
            return self._handle_stream()
        if path == "/api/snapshot":
            return self._send_json(ENGINE.snapshot())
        if path == "/api/history":
            aid = (query.get("athlete_id") or [""])[0]
            limit = int((query.get("limit") or ["300"])[0])
            if not aid:
                return self._send_json({"error": "athlete_id required"}, 400)
            return self._send_json({"athlete_id": aid, "points": STORAGE.history(aid, limit)})
        if path == "/api/laps":
            aid = (query.get("athlete_id") or [""])[0]
            if not aid:
                return self._send_json({"error": "athlete_id required"}, 400)
            return self._send_json({"athlete_id": aid, "laps": ENGINE.athlete_laps(aid)})
        if path == "/api/export":
            return self._handle_export()
        if path == "/api/technique":
            aid = (query.get("athlete_id") or ["A01"])[0]
            model = TECH.get(aid)
            if not model:
                return self._send_json({"error": "unknown athlete"}, 404)
            return self._send_json(model.frame())
        if path == "/api/technique/stream":
            return self._handle_technique_stream(query)

        if path == "/api/live":
            return self._send_json(LIVE.frame(self._live_mode(query)))
        if path == "/api/live/stream":
            return self._handle_live_stream(query)

        return self._serve_static(path)

    # ---------------- POST ----------------
    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/event":
            data = self._read_json()
            aid = data.get("athlete_id")
            kind = data.get("kind", "hr_spike")
            ok = ENGINE.inject(aid, kind)
            return self._send_json({"ok": ok, "athlete_id": aid, "kind": kind},
                                   200 if ok else 404)
        if parsed.path == "/api/reset":
            ENGINE.reset()
            return self._send_json({"ok": True})
        return self._send_json({"error": "not found"}, 404)

    # ---------------- SSE ----------------
    def _handle_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        q = ENGINE.register_subscriber()
        try:
            # 握手包：先推一份当前快照，页面立刻有内容
            hi = json.dumps({"type": "hello", "frame": ENGINE.snapshot()}, ensure_ascii=False)
            self.wfile.write(("event: hello\ndata: " + hi + "\n\n").encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    frame = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                payload = "data: " + json.dumps(frame, ensure_ascii=False) + "\n\n"
                self.wfile.write(payload.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            ENGINE.unregister_subscriber(q)

    # ---------------- 技术分析 SSE（4 Hz） ----------------
    def _handle_technique_stream(self, query):
        aid = (query.get("athlete_id") or ["A01"])[0]
        model = TECH.get(aid)
        if not model:
            return self._send_json({"error": "unknown athlete"}, 404)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:
                payload = "data: " + json.dumps(model.frame(), ensure_ascii=False) + "\n\n"
                self.wfile.write(payload.encode("utf-8"))
                self.wfile.flush()
                time.sleep(0.25)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    # ---------------- 陆上实时分析 SSE（8 Hz） ----------------
    @staticmethod
    def _live_mode(query) -> str:
        """?m=retest 取复测模型，其余一律初测基线。"""
        try:
            return "retest" if (query.get("m") or ["base"])[0] == "retest" else "base"
        except Exception:
            return "base"

    def _handle_live_stream(self, query=None):
        """单人（蓝天）陆上模拟练习实时流，8 帧/秒，含 3D 可视化数据。"""
        mode = self._live_mode(query or {})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:
                payload = "data: " + json.dumps(LIVE.frame(mode), ensure_ascii=False) + "\n\n"
                self.wfile.write(payload.encode("utf-8"))
                self.wfile.flush()
                time.sleep(0.125)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    # ---------------- CSV 导出 ----------------
    def _handle_export(self):
        rows = STORAGE.all_snapshots(20000)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["时间", "运动员ID", "心率bpm", "配速s/100m", "泳姿", "速度m/s", "累计距离m", "状态"])
        for r in rows:
            w.writerow(list(r))
        body = ("\ufeff" + buf.getvalue()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition",
                         'attachment; filename="swim_session_%s.csv"' % time.strftime("%Y%m%d_%H%M"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------------- 静态文件 ----------------
    def _serve_static(self, path: str):
        if path in ("", "/", "/index.html"):
            path = "/index.html"
        rel = path.lstrip("/").replace("\\", "/")
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not full.startswith(os.path.normpath(WEB_DIR)):
            return self._send_json({"error": "forbidden"}, 403)
        if not os.path.isfile(full):
            return self._send_json({"error": "not found", "path": rel}, 404)

        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


# --------------------------------------------------------------------------
def _storage_writer():
    """独立的落库线程：每 SNAPSHOT_INTERVAL_S 秒写一次，避免阻塞实时循环。"""
    last_prune = time.time()
    while True:
        time.sleep(C.SNAPSHOT_INTERVAL_S)
        try:
            frame = ENGINE.snapshot()
            STORAGE.save_frame(frame)
            for a in frame["athletes"]:
                laps = [l for l in ENGINE.athlete_laps(a["id"])][:1]
                # 仅保存最新一条，靠 lap_index 递增避免重复
                if laps and STORAGE_LAST_LAP.get(a["id"]) != laps[0]["index"]:
                    STORAGE.save_laps(a["id"], laps)
                    STORAGE_LAST_LAP[a["id"]] = laps[0]["index"]
            if time.time() - last_prune > 120:
                STORAGE.prune()
                last_prune = time.time()
        except Exception as e:      # 落库失败不影响实时链路
            sys.stderr.write("storage writer error: %r\n" % (e,))


STORAGE_LAST_LAP = {}


# --------------------------------------------------------------------------
def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main():
    global STORAGE
    ap = argparse.ArgumentParser(description="游泳实时监测系统")
    ap.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0，便于局域网观看）")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")),
                    help="端口（默认取 PORT 环境变量，否则 8080）")
    ap.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    ap.add_argument("--no-db", action="store_true", help="不落库（纯内存模式）")
    args = ap.parse_args()

    STORAGE = Storage(os.path.join(BASE_DIR, C.DB_PATH)) if not args.no_db else Storage(":memory:")

    ENGINE.start()
    TECH.attach_engine(ENGINE)
    TECH.start()
    LIVE.start()
    if not args.no_db:
        threading.Thread(target=_storage_writer, daemon=True).start()

    httpd = Server((args.host, args.port), Handler)
    httpd.daemon_threads = True

    local = "http://127.0.0.1:%d" % args.port
    print("=" * 62)
    print("  游泳实时监测系统  Swim Real-time Monitoring System")
    print("=" * 62)
    print("  场馆      : %s" % C.POOL_NAME)
    print("  训练课    : %s" % C.SESSION_NAME)
    print("  运动员    : %d 人 / %d 条泳道" % (len(C.ATHLETES), C.LANE_COUNT))
    print("  本地访问  : %s" % local)
    print("  局域网    : http://%s:%d" % (lan_ip(), args.port))
    print("  停止服务  : Ctrl + C")
    print("=" * 62)

    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(local)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭服务 ...")
    finally:
        ENGINE.stop()
        TECH.stop()
        LIVE.stop()
        httpd.shutdown()
        STORAGE.close()
        print("已停止。")


if __name__ == "__main__":
    main()
