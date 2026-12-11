"""CampusEye AI 2.0：本機匿名人流分析＋AI 擁擠預測＋生成式 AI 助理＋資安防護

桌面版：python desktop.py（建議）
開發用：python app.py（會用瀏覽器開啟，網址包含一次性存取權杖）

不做人臉辨識、不辨識身分、不錄影。所有分析都是匿名統計數字。
"""
from __future__ import annotations

import atexit
from collections import deque
from datetime import datetime, timedelta
import math
import os
import sys
from pathlib import Path
import sqlite3
import threading
import time
import uuid
from typing import Any

import json
import random
import re

from flask import Flask, Response, abort, jsonify, render_template, request

import assistant
import forecast as fc
import security

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None

# Packaged resources are extracted by PyInstaller; writable data stays outside the EXE.
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
DATA_DIR = (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "CampusEye-AI") if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB = DATA_DIR / "campuseye.sqlite3"
app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
app.json.ensure_ascii = False
# Limit browser uploads to 150 MiB (actual videos must be smaller).
MAX_VIDEO_MB = 150
app.config["MAX_CONTENT_LENGTH"] = MAX_VIDEO_MB * 1024 * 1024
ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv"}
# ONNX model is optional until it is downloaded. When present, it is bundled
# inside the PyInstaller distribution and can run offline via OpenCV DNN.
MODELS_DIR = ROOT / "models"
YOLO_MODEL = MODELS_DIR / "yolov8n.onnx"
# 可選擇的偵測模型：(檔名, 類型, 顯示名稱)
MODEL_CHOICES = {
    "fast":      ("yolov8n.onnx",      "detect", "快速：YOLOv8n"),
    "balanced":  ("yolo11s.onnx",      "detect", "精準：YOLO11s"),
    "pose":      ("yolo11n-pose.onnx", "pose",   "骨架：YOLO11n-Pose"),
    "pose_plus": ("yolo11s-pose.onnx", "pose",   "骨架精準：YOLO11s-Pose"),
}
# COCO 17 個關節點的骨架連線（鼻、眼、耳、肩、肘、腕、髖、膝、踝）
SKELETON = [(5, 7), (7, 9), (6, 8), (8, 10), (5, 6), (5, 11), (6, 12), (11, 12),
            (11, 13), (13, 15), (12, 14), (14, 16), (0, 5), (0, 6)]


def model_available(choice: str) -> bool:
    return choice in MODEL_CHOICES and (MODELS_DIR / MODEL_CHOICES[choice][0]).is_file()


class AnonymousPersonDetector:
    """只偵測 COCO 類別 0（人）；骨架模型另外輸出 17 個關節點，不做任何身分辨識。"""
    def __init__(self, choice: str = "fast"):
        if cv2 is None:
            raise RuntimeError("OpenCV 尚未安裝")
        self.net = None
        self.hog = None
        self.kind = "detect"
        self.name = "HOG 基礎人體偵測"
        # 依序嘗試：使用者選的模型 → YOLOv8n → HOG
        for key in (choice, "fast"):
            if model_available(key):
                file, kind, label = MODEL_CHOICES[key]
                try:
                    self.net = cv2.dnn.readNetFromONNX(str(MODELS_DIR / file))
                except Exception as exc:
                    raise RuntimeError(f"AI 模型載入失敗：{exc}") from exc
                self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
                self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
                self.kind = kind
                self.name = label + "（CPU）" + ("" if key == choice else "（選擇的模型尚未下載，改用快速模式）")
                break
        if self.net is None:
            self.hog = cv2.HOGDescriptor()
            self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())

    def detect(self, frame):
        """回傳 [(left, top, width, height, score, keypoints 或 None)]"""
        if self.net is None:
            rects, weights = self.hog.detectMultiScale(frame, winStride=(8, 8), padding=(8, 8), scale=1.05)
            return [(int(x), int(y), int(w), int(h), float(s), None)
                    for (x, y, w, h), s in zip(rects, weights) if float(s) >= 0.25]
        h, w = frame.shape[:2]
        side = max(h, w)
        square = np.zeros((side, side, 3), dtype=np.uint8)
        square[:h, :w] = frame
        blob = cv2.dnn.blobFromImage(square, 1 / 255.0, (640, 640), swapRB=True, crop=False)
        self.net.setInput(blob)
        data = np.asarray(self.net.forward())
        if data.ndim != 3 or data.shape[0] != 1:
            raise RuntimeError(f"不支援的模型輸出形狀：{data.shape}")
        rows = data[0]
        expected = 56 if self.kind == "pose" else 84      # 骨架：4框+1信心+17×3關節；偵測：4框+80類別
        if rows.shape[0] == expected:
            rows = rows.T
        if rows.shape[1] != expected:
            raise RuntimeError(f"模型輸出不符合預期：{data.shape}")
        ratio = side / 640.0
        rows = rows[rows[:, 4] >= 0.30]                     # 第 5 欄＝「人」的信心分數
        boxes, scores, kpts = [], [], []
        for row in rows:
            cx, cy, bw, bh = map(float, row[:4])
            x = max(0, int((cx - bw / 2) * ratio))
            y = max(0, int((cy - bh / 2) * ratio))
            right = min(w, int((cx + bw / 2) * ratio))
            bottom = min(h, int((cy + bh / 2) * ratio))
            if right <= x or bottom <= y:
                continue
            boxes.append([x, y, right - x, bottom - y])
            scores.append(float(row[4]))
            if self.kind == "pose":
                k = row[5:].reshape(17, 3).copy()
                k[:, :2] *= ratio
                kpts.append(k)
            else:
                kpts.append(None)
        if not boxes:
            return []
        kept = cv2.dnn.NMSBoxes(boxes, scores, score_threshold=0.30, nms_threshold=0.45)
        return [(*boxes[int(i)], scores[int(i)], kpts[int(i)]) for i in np.asarray(kept).reshape(-1)]


def draw_people(frame, people, count: int, view: str):
    """依顯示模式畫出結果。privacy＝只畫在深色背景上，看不到真實影像"""
    if view == "privacy":
        canvas = np.full_like(frame, (30, 15, 10))         # 深藍黑背景（BGR）
    elif view == "blur":
        canvas = cv2.GaussianBlur(frame, (0, 0), 18)
    else:
        canvas = frame
    for x, y, ww, hh, score, kp in people:
        if kp is None:
            cv2.rectangle(canvas, (x, y), (x + ww, y + hh), (240, 201, 76), 2)
            continue
        if view != "camera":
            cv2.rectangle(canvas, (x, y), (x + ww, y + hh), (90, 70, 50), 1)
        pts = [(int(px), int(py)) if pv >= 0.4 else None for px, py, pv in kp]
        for a, b in SKELETON:
            if pts[a] and pts[b]:
                cv2.line(canvas, pts[a], pts[b], (240, 201, 76), 3, cv2.LINE_AA)
        for p in pts[5:]:
            if p:
                cv2.circle(canvas, p, 4, (250, 139, 167), -1, cv2.LINE_AA)
        if pts[0]:                                          # 頭部只畫一個圓點，不畫臉
            cv2.circle(canvas, pts[0], 9, (250, 139, 167), 2, cv2.LINE_AA)
    cv2.rectangle(canvas, (0, 0), (canvas.shape[1], 40), (40, 24, 16), -1)
    cv2.putText(canvas, f"Anonymous count: {count}", (14, 27),
                cv2.FONT_HERSHEY_SIMPLEX, .65, (240, 201, 76), 2, cv2.LINE_AA)
    return canvas

# Videos are discarded after normal analysis; clean remnants from interrupted runs.
_TEMP_VIDEO_DIR = DATA_DIR / "temporary_videos"
if _TEMP_VIDEO_DIR.exists():
    for _old_upload in _TEMP_VIDEO_DIR.iterdir():
        if _old_upload.is_file() and _old_upload.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS:
            try:
                _old_upload.unlink()
            except OSError:
                pass


def connect():
    conn = sqlite3.connect(DB, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            count INTEGER NOT NULL,
            mode TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            count INTEGER NOT NULL,
            message TEXT NOT NULL,
            mode TEXT NOT NULL
        )""")
        # Keep daily peak independent of the 10-second historical sampling interval.
        # Only anonymous numbers are stored; no frames or identifying information.
        conn.execute("""CREATE TABLE IF NOT EXISTS daily_peaks (
            day TEXT PRIMARY KEY,
            count INTEGER NOT NULL
        )""")
        # 防竄改稽核紀錄：每筆都包含上一筆的 SHA-256 雜湊（雜湊鏈）
        conn.execute("""CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            event TEXT NOT NULL,
            detail TEXT NOT NULL,
            prev_hash TEXT NOT NULL,
            hash TEXT NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts)")


init_db()

_audit_lock = threading.Lock()


def audit(event: str, detail: str = "") -> None:
    """寫入一筆防竄改稽核紀錄（不記錄影像、檔名或個人資料）"""
    with _audit_lock, connect() as conn:
        security.append_audit(conn, datetime.now().isoformat(timespec="seconds"), event, detail)


audit("系統啟動", "CampusEye AI 2.0 啟動，已產生本次的本機存取權杖")


class Monitor:
    def __init__(self):
        self.lock = threading.RLock()
        self.running = False
        self.mode = "demo"  # camera | demo | stopped
        self.count = 0
        self.threshold = 4
        self.camera_index = 0
        self.camera = None
        self.thread = None
        self.frame_jpg = None
        self.last_tick = 0.0
        self.last_sample = 0.0
        self.last_alert = 0.0
        self.error = ""
        self.started_at = datetime.now()
        self.detector = None
        self.detector_choice = "fast"
        self.view_mode = "camera"     # camera＝原始影像、blur＝模糊、privacy＝只顯示骨架或框
        self.camera_url = ""          # ESP32-CAM 等網路攝影機的串流網址
        self.detector_name = "YOLOv8n 已就緒" if YOLO_MODEL.is_file() else "HOG 基礎人體偵測（尚未下載 YOLO 模型）"
        self.session = 0
        self.message = ""

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "mode": self.mode,
                "running": self.running,
                "count": self.count,
                "threshold": self.threshold,
                "camera_index": self.camera_index,
                "camera_url": self.camera_url,
                "detector_choice": self.detector_choice,
                "view_mode": self.view_mode,
                "camera_available": cv2 is not None,
                "detector": self.detector_name,
                "message": self.message,
                "error": self.error,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }

    def record(self, number: int):
        number = max(0, int(number))
        now = time.time()
        timestamp = datetime.now().isoformat(timespec="seconds")
        day = timestamp[:10]
        with self.lock:
            self.count = number
            current_mode = self.mode
            threshold = self.threshold
            do_sample = now - self.last_sample >= 10
            do_alert = number >= threshold and now - self.last_alert >= 60
            if do_sample:
                self.last_sample = now
            if do_alert:
                self.last_alert = now
            # Every detection can establish a new high, even between 10-second samples.
            # The UPSERT preserves the previous maximum and survives app restarts.
            with connect() as conn:
                conn.execute("""INSERT INTO daily_peaks(day, count) VALUES (?, ?)
                    ON CONFLICT(day) DO UPDATE SET count = MAX(daily_peaks.count, excluded.count)""",
                             (day, number))
                if do_sample:
                    conn.execute("INSERT INTO samples(ts, count, mode) VALUES (?, ?, ?)",
                                 (timestamp, number, current_mode))
                if do_alert:
                    conn.execute("INSERT INTO alerts(ts, count, message, mode) VALUES (?, ?, ?, ?)",
                                 (timestamp, number,
                                  "偵測人數達到設定門檻，請留意現場動線。", current_mode))
            if do_alert:
                audit("人數提醒", f"偵測 {number} 人，達到門檻 {threshold} 人（{current_mode}）")

    def stop(self):
        with self.lock:
            self.running = False
            self.mode = "stopped"
            self.count = 0
            self.frame_jpg = None
            camera = self.camera
            self.camera = None
            self.session += 1
            self.message = ""
        # The capture worker owns its handle and releases it upon exit.
        # Releasing from another thread while read() runs can crash OpenCV.

    def start(self, mode: str, camera_index: int = 0) -> tuple[bool, str]:
        self.stop()
        with self.lock:
            self.error = ""
            self.message = ""
            self.mode = mode
            self.camera_index = camera_index
            self.started_at = datetime.now()
            self.last_sample = 0
            self.last_alert = 0
            session = self.session
        if mode == "demo":
            with self.lock:
                self.running = True
            self.thread = threading.Thread(target=self.demo_loop, args=(session,), daemon=True)
            self.thread.start()
            return True, "已啟動示範模式（模擬數據）"
        if cv2 is None:
            with self.lock:
                self.mode = "stopped"
                self.error = "尚未安裝 opencv-python，請先安裝 requirements.txt"
            return False, self.error
        with self.lock:
            url = self.camera_url
        if url:
            cam = cv2.VideoCapture(url)                        # ESP32-CAM：http://IP:81/stream
            fail_msg = "無法連到網路攝影機，請確認串流網址、ESP32 有開機，而且電腦和 ESP32 連同一個 WiFi。"
        else:
            cam = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
            fail_msg = "無法開啟攝影機，請確認鏡頭權限與攝影機編號。"
        if not cam.isOpened():
            cam.release()
            with self.lock:
                self.mode = "stopped"
                self.error = fail_msg
            return False, self.error
        cam.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cam.set(cv2.CAP_PROP_FRAME_HEIGHT, 360)
        with self.lock:
            self.camera = cam
            self.running = True
        self.thread = threading.Thread(target=self.capture_loop, args=(cam, "camera", session), daemon=True)
        self.thread.start()
        return True, "已連上網路攝影機（ESP32-CAM），開始匿名人數分析" if url else "已啟動本機攝影機匿名人數分析"

    def start_video(self, path: Path) -> tuple[bool, str]:
        self.stop()
        if cv2 is None:
            path.unlink(missing_ok=True)
            return False, "尚未安裝 opencv-python，無法分析影片。"
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            cap.release()
            path.unlink(missing_ok=True)
            return False, "無法讀取影片；請嘗試 MP4（H.264 編碼）檔案。"
        with self.lock:
            self.mode = "video"
            self.running = True
            self.count = 0
            self.error = ""
            self.message = "正在分析上傳影片（不會永久儲存原始影片）"
            self.camera = cap
            self.started_at = datetime.now()
            self.last_sample = 0
            self.last_alert = 0
            session = self.session
        self.thread = threading.Thread(target=self.capture_loop,
                                       args=(cap, "video", session, path), daemon=True)
        self.thread.start()
        return True, "影片已載入，開始進行匿名人數分析"

    def demo_loop(self, session):
        while True:
            with self.lock:
                if not self.running or self.mode != "demo" or session != self.session:
                    break
                elapsed = (datetime.now() - self.started_at).total_seconds()
            synthetic = max(0, round(2.4 + 2.0 * math.sin(elapsed / 11) + 0.7 * math.sin(elapsed / 3)))
            self.record(synthetic)
            time.sleep(1)

    def capture_loop(self, cap, source: str, session: int, path: Path | None = None):
        try:
            with self.lock:
                choice = self.detector_choice
            detector = AnonymousPersonDetector(choice)
            with self.lock:
                if session == self.session:
                    self.detector_name = detector.name
        except Exception as exc:
            cap.release()
            if path is not None:
                path.unlink(missing_ok=True)
            with self.lock:
                if session == self.session:
                    self.error = str(exc)
                    self.running = False
                    self.mode = "stopped"
                    self.camera = None
            return
        last_detect = 0.0
        recent_counts = deque(maxlen=3)
        last_boxes = []
        fps = cap.get(cv2.CAP_PROP_FPS) if source == "video" else 0
        playback_delay = min(.1, max(.03, 1.0 / fps)) if fps and math.isfinite(fps) else .05
        finished = False
        try:
            while True:
                with self.lock:
                    if not self.running or self.mode != source or self.camera is not cap or session != self.session:
                        break
                try:
                    ok, frame = cap.read()
                    if not ok:
                        if source == "video":
                            finished = True
                            break
                        with self.lock:
                            self.error = "鏡頭讀取失敗，請檢查攝影機連線。"
                        time.sleep(.4)
                        continue
                    h, w = frame.shape[:2]
                    if w > 640:
                        frame = cv2.resize(frame, (640, max(1, round(h * 640 / w))))
                    now = time.monotonic()
                    if now - last_detect >= 1.2:
                        # Person-only detections; no identity, face, or tracking data.
                        last_boxes = detector.detect(frame)
                        recent_counts.append(len(last_boxes))
                        with self.lock:
                            still_current = self.running and self.mode == source and session == self.session
                        if still_current:
                            self.record(round(sum(recent_counts) / len(recent_counts)))
                        last_detect = now
                    with self.lock:
                        count = self.count
                        view = self.view_mode
                    frame = draw_people(frame, last_boxes, count, view)
                    ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
                    if ok:
                        with self.lock:
                            if self.running and session == self.session:
                                self.frame_jpg = buffer.tobytes()
                    time.sleep(playback_delay if source == "video" else .08)
                except Exception as exc:
                    with self.lock:
                        if session == self.session:
                            self.error = f"影像處理錯誤：{exc}"
                    break
        finally:
            cap.release()
            if path is not None:
                path.unlink(missing_ok=True)
            with self.lock:
                if session == self.session and self.camera is cap:
                    self.camera = None
                    if source == "video":
                        self.running = False
                        self.mode = "stopped"
                        self.frame_jpg = None
                        self.message = "影片分析完成，結果已更新至今日統計。" if finished else "影片分析已結束。"
                    elif source == "camera":
                        self.running = False
                        self.mode = "stopped"


monitor = Monitor()
atexit.register(monitor.stop)

app.config["CE_PORT"] = None   # 由 desktop.py 或 __main__ 設定實際埠號


@app.before_request
def protect_local_api():
    """資安：只接受本機、而且帶有本次權杖的請求"""
    host = (request.host or "").lower()
    hostname, _, port = host.partition(":")
    if hostname not in ("127.0.0.1", "localhost"):
        abort(403)                          # 防止 DNS rebinding：網址不是本機就拒絕
    if app.config["CE_PORT"] and port and port != str(app.config["CE_PORT"]):
        abort(403)
    if request.path.startswith("/static/"):
        return None
    supplied = request.headers.get("X-CE-Token") or request.args.get("t")
    if not security.token_ok(supplied):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "message": "缺少或錯誤的存取權杖"}), 401
        return ("<h3 style='font-family:sans-serif'>CampusEye AI：請從桌面程式開啟。</h3>"
                "<p style='font-family:sans-serif'>為了保護攝影機畫面，直接輸入網址無法使用。</p>"), 401
    return None


@app.after_request
def security_headers(resp):
    resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data: blob:; "
                                               "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = resp.headers.get("Cache-Control", "no-store")
    return resp


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def status():
    return jsonify(monitor.snapshot())


@app.post("/api/start")
def start():
    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "demo")
    if mode not in ("demo", "camera"):
        return jsonify({"ok": False, "message": "不支援的模式"}), 400
    try:
        index = int(data.get("camera_index", 0))
        if not 0 <= index <= 5:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "攝影機編號須介於 0～5"}), 400
    ok, message = monitor.start(mode, index)
    audit("開始監測" if ok else "開始監測失敗", f"模式：{'示範' if mode == 'demo' else '攝影機 ' + str(index)}")
    return jsonify({"ok": ok, "message": message}), (200 if ok else 400)


@app.post("/api/upload-video")
def upload_video():
    if "file" not in request.files:
        return jsonify({"ok": False, "message": "請先選擇影片檔案。"}), 400
    uploaded = request.files["file"]
    extension = Path(uploaded.filename or "").suffix.lower()
    if extension not in ALLOWED_VIDEO_EXTENSIONS:
        return jsonify({"ok": False, "message": "支援 MP4、AVI、MOV 或 MKV；建議 MP4（H.264）。"}), 400
    # Keep temporary videos in the user's writable per-user directory.
    temp_dir = DATA_DIR / "temporary_videos"
    temp_dir.mkdir(parents=True, exist_ok=True)
    dest = temp_dir / f"{uuid.uuid4().hex}{extension}"
    try:
        uploaded.save(dest)
        if dest.stat().st_size == 0:
            dest.unlink(missing_ok=True)
            return jsonify({"ok": False, "message": "影片是空的，請選擇其他檔案。"}), 400
        size_mb = dest.stat().st_size / 1024 / 1024
        ok, message = monitor.start_video(dest)
        audit("影片分析" if ok else "影片分析失敗", f"格式 {extension}，大小 {size_mb:.1f} MB（分析後自動刪除）")
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)
    except OSError:
        dest.unlink(missing_ok=True)
        return jsonify({"ok": False, "message": "無法暫存影片，請確認磁碟剩餘空間。"}), 500


@app.errorhandler(413)
def too_large(_error):
    return jsonify({"ok": False, "message": f"影片檔案太大，請使用小於 {MAX_VIDEO_MB} MB 的測試影片。"}), 413


@app.post("/api/stop")
def stop():
    monitor.stop()
    audit("停止監測", "")
    return jsonify({"ok": True, "message": "監測已停止"})


@app.post("/api/settings")
def settings():
    data = request.get_json(silent=True) or {}
    changes = []
    try:
        threshold = int(data.get("threshold", monitor.threshold))
        if not 1 <= threshold <= 100:
            raise ValueError
    except (ValueError, TypeError):
        return jsonify({"ok": False, "message": "門檻請輸入 1～100 的整數"}), 400
    choice = data.get("detector_choice", monitor.detector_choice)
    if choice not in MODEL_CHOICES:
        return jsonify({"ok": False, "message": "不支援的偵測模型"}), 400
    view = data.get("view_mode", monitor.view_mode)
    if view not in ("camera", "blur", "privacy"):
        return jsonify({"ok": False, "message": "不支援的顯示模式"}), 400
    url = str(data.get("camera_url", monitor.camera_url)).strip()
    if url and not re.fullmatch(r"https?://[\w.\-]+(:\d{1,5})?(/[\w.\-/]*)?", url):
        return jsonify({"ok": False, "message": "串流網址格式不正確，例如 http://192.168.1.50:81/stream"}), 400
    with monitor.lock:
        if monitor.threshold != threshold:
            changes.append(f"提醒門檻 {monitor.threshold} → {threshold} 人")
        if monitor.detector_choice != choice:
            changes.append(f"偵測模型 → {MODEL_CHOICES[choice][2]}")
        if monitor.view_mode != view:
            changes.append(f"顯示模式 → {view}")
        if monitor.camera_url != url:
            changes.append("網路攝影機網址已" + ("設定" if url else "清除"))
        monitor.threshold, monitor.detector_choice, monitor.view_mode, monitor.camera_url = threshold, choice, view, url
    save_monitor_settings()
    if changes:
        audit("修改設定", "；".join(changes))
    msg = "設定已儲存"
    if not model_available(choice):
        msg += f"。注意：{MODEL_CHOICES[choice][0]} 尚未下載，會先使用快速模式（請執行 Download_AI_Model.bat）"
    elif choice != "fast" and monitor.running and monitor.mode in ("camera", "video"):
        msg += "。新的偵測模型會在重新啟動攝影機後生效"
    return jsonify({"ok": True, "threshold": threshold, "message": msg})


@app.get("/api/models")
def models():
    return jsonify({"current": monitor.detector_choice, "choices": [
        {"key": k, "label": v[2], "file": v[0], "kind": v[1], "available": model_available(k)}
        for k, v in MODEL_CHOICES.items()]})


MONITOR_SETTINGS_FILE = DATA_DIR / "monitor_settings.json"


def save_monitor_settings():
    with monitor.lock:
        data = {"threshold": monitor.threshold, "detector_choice": monitor.detector_choice,
                "view_mode": monitor.view_mode, "camera_url": monitor.camera_url}
    MONITOR_SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_monitor_settings():
    try:
        data = json.loads(MONITOR_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    with monitor.lock:
        monitor.threshold = int(data.get("threshold", 4))
        monitor.detector_choice = data.get("detector_choice", "fast") if data.get("detector_choice") in MODEL_CHOICES else "fast"
        monitor.view_mode = data.get("view_mode", "camera") if data.get("view_mode") in ("camera", "blur", "privacy") else "camera"
        monitor.camera_url = str(data.get("camera_url", ""))


load_monitor_settings()


@app.get("/api/history")
def history():
    today = datetime.now().date().isoformat()
    with connect() as conn:
        rows = conn.execute("SELECT ts,count,mode FROM samples WHERE ts >= ? ORDER BY ts DESC LIMIT 1000",
                            (today,)).fetchall()
        latest = conn.execute("SELECT ts,count,mode FROM samples ORDER BY ts DESC LIMIT 100").fetchall()
        alerts = conn.execute("SELECT ts,count,message,mode FROM alerts ORDER BY ts DESC LIMIT 8").fetchall()
        peak_row = conn.execute("SELECT count FROM daily_peaks WHERE day = ?", (today,)).fetchone()
    # Six time buckets across the day, or hourly for a full 24-hour chart.
    chart = [{"hour": f"{hour:02d}:00", "people": 0, "samples": 0} for hour in range(24)]
    for r in rows:
        hour = int(r["ts"][11:13])
        chart[hour]["people"] += r["count"]
        chart[hour]["samples"] += 1
    chart = [{"hour": c["hour"], "people": round(c["people"] / c["samples"], 1) if c["samples"] else None}
             for c in chart]
    # These are snapshots, not total passages or unique persons.
    return jsonify({
        "chart": chart,
        "samples_today": len(rows),
        "avg_count_today": round(sum(r["count"] for r in rows) / len(rows), 1) if rows else 0,
        "peak_count_today": max(peak_row["count"] if peak_row else 0,
                                max((r["count"] for r in rows), default=0)),
        "recent": [dict(r) for r in latest[:12]],
        "alerts": [dict(r) for r in alerts],
    })


# =====================================================================
# AI 擁擠預測
# =====================================================================
@app.get("/api/forecast")
def api_forecast():
    with monitor.lock:
        threshold = monitor.threshold
    with connect() as conn:
        return jsonify(fc.forecast(conn, threshold))


@app.post("/api/demo-history")
def demo_history():
    """產生過去 7 天的模擬資料（標示為 sim），讓預測功能可以展示"""
    rng = random.Random()
    rows = []
    today = datetime.now().date()
    for back in range(7, 0, -1):
        day = today - timedelta(days=back)
        weekend = day.weekday() >= 5
        for hour in range(24):
            for minute in range(0, 60, 10):
                if hour < 7 or hour >= 21:          # 夜間幾乎沒人
                    base, noise = 0.1, 0.3
                elif weekend:
                    base, noise = 0.6 + 0.8 * (11 <= hour <= 15), 0.6
                else:                                # 上課日：下課、午餐、放學三個尖峰
                    base = (0.8 + 1.2 * (8 <= hour <= 17) + 2.5 * (hour == 10)
                            + 4.0 * (hour in (12, 13)) + 3.0 * (hour == 16) + 0.8 * (hour in (18, 19)))
                    noise = 0.8
                count = max(0, round(base + rng.gauss(0, noise)))
                ts = datetime(day.year, day.month, day.day, hour, minute).isoformat(timespec="seconds")
                rows.append((ts, count, "sim"))
    with connect() as conn:
        conn.execute("DELETE FROM samples WHERE mode = 'sim'")
        conn.executemany("INSERT INTO samples(ts, count, mode) VALUES (?, ?, ?)", rows)
    audit("產生模擬資料", f"過去 7 天，共 {len(rows)} 筆（標示為模擬資料）")
    return jsonify({"ok": True, "message": f"已產生 7 天模擬資料（{len(rows)} 筆），可以查看 AI 預測"})


@app.delete("/api/demo-history")
def clear_demo_history():
    with connect() as conn:
        n = conn.execute("DELETE FROM samples WHERE mode = 'sim'").rowcount
    audit("清除模擬資料", f"刪除 {n} 筆")
    return jsonify({"ok": True, "message": f"已清除 {n} 筆模擬資料"})


# =====================================================================
# 資安防護中心
# =====================================================================
@app.get("/api/security/status")
def security_status():
    with connect() as conn:
        result = security.verify_chain(conn)
    cfg = load_ai_settings()
    return jsonify({
        "chain": result,
        "token": "已啟用（每次開啟軟體自動更換）",
        "host_lock": "只接受 127.0.0.1 / localhost",
        "csp": "已啟用內容安全政策（CSP）",
        "key_protection": security.KEY_PROTECTION,
        "has_key": bool(cfg.get("api_key_enc")),
        "video_policy": "影像只在記憶體處理，不錄影、不存檔",
    })


@app.post("/api/security/verify")
def security_verify():
    with connect() as conn:
        result = security.verify_chain(conn)
    if result["ok"]:
        audit("完整性驗證", f"通過，共 {result['total']} 筆")
    return jsonify(result)


@app.get("/api/security/audit")
def security_audit():
    with connect() as conn:
        rows = conn.execute("SELECT id, ts, event, detail, hash FROM audit_log ORDER BY id DESC LIMIT 30").fetchall()
    return jsonify({"rows": [{**dict(r), "hash": r["hash"][:16]} for r in rows]})


@app.post("/api/security/tamper-demo")
def tamper_demo():
    """展示用：直接修改資料庫中的一筆舊紀錄（模擬駭客竄改），再讓使用者驗證"""
    with connect() as conn:
        row = conn.execute("SELECT id, detail FROM audit_log WHERE event != '竄改展示' "
                           "ORDER BY id DESC LIMIT 1 OFFSET 2").fetchone()
        if not row:
            return jsonify({"ok": False, "message": "紀錄太少，請先操作幾次再試"}), 400
        conn.execute("UPDATE audit_log SET detail = ? WHERE id = ?", (row["detail"] + "（已被竄改）", row["id"]))
    return jsonify({"ok": True, "message": f"已模擬竄改第 {row['id']} 筆紀錄，請按「驗證完整性」"})


@app.post("/api/security/repair-demo")
def repair_demo():
    """展示結束後還原：移除竄改字樣並重建雜湊鏈"""
    with _audit_lock, connect() as conn:
        rows = conn.execute("SELECT id, ts, event, detail FROM audit_log ORDER BY id").fetchall()
        prev = security.GENESIS
        for r in rows:
            detail = r["detail"].replace("（已被竄改）", "")
            digest = security.chain_hash(prev, r["ts"], r["event"], detail)
            conn.execute("UPDATE audit_log SET detail=?, prev_hash=?, hash=? WHERE id=?", (detail, prev, digest, r["id"]))
            prev = digest
    audit("竄改展示", "展示結束，已還原紀錄並重建雜湊鏈")
    return jsonify({"ok": True, "message": "已還原展示用的竄改並重建雜湊鏈"})


# =====================================================================
# 生成式 AI 空間助理（只傳匿名數字）
# =====================================================================
AI_SETTINGS_FILE = DATA_DIR / "ai_settings.json"


def load_ai_settings() -> dict:
    try:
        return json.loads(AI_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"provider": "none"}


def ai_config() -> dict:
    s = load_ai_settings()
    preset = assistant.PROVIDERS.get(s.get("provider", "none"), assistant.PROVIDERS["none"])
    return {"provider": s.get("provider", "none") if s.get("provider") in assistant.PROVIDERS else "none",
            "model": s.get("model") or preset["model"],
            "backup": s.get("backup", preset["backup"]),
            "base_url": s.get("base_url", preset["base_url"]),
            "api_key": security.decrypt_secret(s.get("api_key_enc", ""))}


@app.get("/api/ai/settings")
def ai_settings_get():
    cfg = ai_config()
    return jsonify({"provider": cfg["provider"], "model": cfg["model"], "backup": cfg["backup"],
                    "base_url": cfg["base_url"], "has_key": bool(cfg["api_key"]),
                    "key_protection": security.KEY_PROTECTION,
                    "providers": {k: {kk: v[kk] for kk in ("name", "model", "backup", "base_url", "need_key", "help")}
                                  for k, v in assistant.PROVIDERS.items()}})


@app.post("/api/ai/settings")
def ai_settings_post():
    data = request.get_json(silent=True) or {}
    provider = data.get("provider", "none")
    if provider not in assistant.PROVIDERS:
        return jsonify({"ok": False, "message": "不支援的 AI 服務"}), 400
    s = load_ai_settings()
    s.update({"provider": provider, "model": str(data.get("model", "")).strip()[:100],
              "backup": str(data.get("backup", "")).strip()[:100],
              "base_url": str(data.get("base_url", "")).strip()[:200]})
    if data.get("clear_key"):
        s["api_key_enc"] = ""
    elif str(data.get("api_key", "")).strip():
        s["api_key_enc"] = security.encrypt_secret(str(data["api_key"]).strip())
    AI_SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    audit("修改 AI 設定", f"服務：{assistant.PROVIDERS[provider]['name']}（金鑰不會寫入紀錄）")
    return jsonify({"ok": True, "message": "AI 設定已儲存，金鑰已加密保存"})


def build_ai_context() -> dict:
    """整理要給 AI 的匿名統計資料（資料最小化）"""
    hist = history().get_json()
    snap = monitor.snapshot()
    with connect() as conn:
        week = conn.execute("""SELECT substr(ts,1,10) AS day, ROUND(AVG(count),1) AS avg, MAX(count) AS peak
                               FROM samples WHERE ts >= ? GROUP BY day ORDER BY day""",
                            ((datetime.now() - timedelta(days=7)).date().isoformat(),)).fetchall()
        alerts_today = conn.execute("SELECT ts, count FROM alerts WHERE ts >= ? ORDER BY ts DESC LIMIT 5",
                                    (datetime.now().date().isoformat(),)).fetchall()
        forecast_data = fc.forecast(conn, snap["threshold"])
    return {
        "now": datetime.now().strftime("%Y-%m-%d %H:%M（%A）"),
        "monitoring": {"mode": snap["mode"], "running": snap["running"],
                       "current_people": snap["count"] if snap["running"] else None},
        "threshold": snap["threshold"],
        "today": {"samples": hist["samples_today"], "average": hist["avg_count_today"],
                  "peak": hist["peak_count_today"], "alerts": len(alerts_today),
                  "recent_alert_times": [a["ts"][11:16] for a in alerts_today],
                  "hourly_average": [h for h in hist["chart"] if h["people"] is not None]},
        "last_7_days": [dict(r) for r in week],
        "forecast": {k: forecast_data.get(k) for k in ("ready", "message", "points", "best", "busiest", "mae", "trend")},
        "note": "人數為畫面估計快照；資料可能包含標示為 sim 的模擬資料",
    }


@app.get("/api/ai/preview")
def ai_preview():
    return jsonify({"context": build_ai_context(), "ready": assistant.ready(ai_config())})


@app.post("/api/ai/chat")
def ai_chat():
    data = request.get_json(silent=True) or {}
    question = str(data.get("question", "")).strip()
    if not question:
        return jsonify({"ok": False, "message": "請輸入問題"}), 400
    cfg = ai_config()
    if not assistant.ready(cfg):
        return jsonify({"ok": False, "message": "尚未設定生成式 AI，請到「系統設定 → 生成式 AI」選擇服務並輸入金鑰"}), 400
    try:
        answer = assistant.ask(cfg, assistant.chat_prompt(build_ai_context(), question, data.get("history") or []))
    except RuntimeError as e:
        return jsonify({"ok": False, "message": str(e)}), 502
    audit("AI 問答", f"問題長度 {len(question)} 字（內容不寫入紀錄）")
    return jsonify({"ok": True, "answer": answer})


@app.post("/api/ai/report")
def ai_report():
    context = build_ai_context()
    cfg = ai_config()
    if not assistant.ready(cfg):
        return jsonify({"ok": True, "report": assistant.offline_report(context), "offline": True})
    try:
        report = assistant.ask(cfg, assistant.report_prompt(context))
    except RuntimeError as e:
        return jsonify({"ok": True, "report": assistant.offline_report(context) +
                        f"\n\n> 生成式 AI 無法使用：{e}", "offline": True})
    audit("AI 報告", "產生今日空間使用報告")
    return jsonify({"ok": True, "report": report, "offline": False})


@app.post("/api/ai/test")
def ai_test():
    cfg = ai_config()
    if not assistant.ready(cfg):
        return jsonify({"ok": False, "message": "設定不完整：請選擇服務、填寫模型名稱與金鑰"}), 400
    try:
        reply = assistant.ask(cfg, "請只回覆「連線成功」四個字。")
    except RuntimeError as e:
        return jsonify({"ok": False, "message": str(e)}), 502
    return jsonify({"ok": True, "message": f"連線成功：{reply.strip()[:30]}"})


@app.get("/api/video")
def video():
    def stream():
        while True:
            with monitor.lock:
                if monitor.mode not in ("camera", "video") or not monitor.running:
                    return
                jpg = monitor.frame_jpg
            if jpg:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
            time.sleep(.15)
    return Response(stream(), mimetype="multipart/x-mixed-replace; boundary=frame",
                    headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    import webbrowser
    app.config["CE_PORT"] = 5000
    url = f"http://127.0.0.1:5000/?t={security.SESSION_TOKEN}"
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print("CampusEye AI（開發模式）：", url)
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True, use_reloader=False)
