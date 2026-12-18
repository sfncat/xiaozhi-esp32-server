"""pi-camera-service: 小蚁运动相机独立能力服务 (拍照/录像/直播)

统一对接接口: REST API + MCP (streamable HTTP, 挂载于 /mcp)
数据源: MediaMTX 转发的相机 RTSP 流 (rtsp://127.0.0.1:8554/cam)
消费方: HB / HIS / 任何局域网设备 / AI agent

端点总览 (REST, :8100):
  GET  /health                  相机与服务健康状态
  POST /snapshot                拍照 (JPEG), 返回元数据 + URL
  POST /record/start?duration=  开始录像 (MP4, H264 直通; duration 秒数, 缺省=手动停止)
  POST /record/stop             停止录像
  GET  /record/status           当前录像任务状态
  GET  /media                   列出全部产物
  GET  /media/{name}            下载产物文件
  GET  /live/urls               直播地址 (RTSP/HLS/WebRTC, 面向局域网)
MCP: http://<pi>:8100/mcp  tools: camera_snapshot / camera_record_start /
     camera_record_stop / camera_list_media / camera_live_urls / camera_health
"""

from __future__ import annotations

import datetime as dt
import shutil
import socket
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastmcp import FastMCP

BASE = Path("/home/kali/camera-service")
MEDIA_DIR = BASE / "media"
FFMPEG = "/usr/bin/ffmpeg"
CAMERA_HOST = "192.168.42.1"
CAMERA_RTSP = f"rtsp://{CAMERA_HOST}:554/live"
LOCAL_STREAM = "rtsp://127.0.0.1:8554/cam"  # MediaMTX 转发流
LAN_IP_HINT = "192.168.5.30"  # 拼直播地址用 (wlan0)

MEDIA_DIR.mkdir(parents=True, exist_ok=True)

mcp = FastMCP("pi-camera")
mcp_app = mcp.http_app()  # MCP streamable endpoint: /mcp


@asynccontextmanager
async def lifespan(app: FastAPI):
    """父应用必须接管 MCP app 的 lifespan (会话管理器初始化)"""
    async with mcp_app.lifespan(app):
        yield


app = FastAPI(title="pi-camera-service", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)


def _now_tag() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _day_dir() -> Path:
    d = MEDIA_DIR / dt.datetime.now().strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _tcp_up(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _safe_name(name: str) -> Path:
    p = (MEDIA_DIR / name).resolve()
    if not p.is_relative_to(MEDIA_DIR.resolve()):
        raise HTTPException(400, "bad name")
    return p


# ---------------------------------------------------------------- record job
class RecordJob:
    def __init__(self, proc: subprocess.Popen, file: Path, duration: float | None):
        self.proc = proc
        self.file = file
        self.duration = duration
        self.started = time.time()

    def info(self) -> dict:
        return {
            "active": self.proc.poll() is None,
            "file": self.file.name,
            "duration_limit": self.duration,
            "elapsed": round(time.time() - self.started, 1),
            "bytes": self.file.stat().st_size if self.file.exists() else 0,
        }


_job: RecordJob | None = None
_job_lock = threading.Lock()


def _record(file: Path, duration: float | None) -> subprocess.Popen:
    cmd = [FFMPEG, "-y", "-rtsp_transport", "tcp", "-i", LOCAL_STREAM, "-c", "copy"]
    if duration:
        cmd += ["-t", str(duration)]
    cmd += [str(file)]
    return subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
    )


# ---------------------------------------------------------------- core logic
def do_snapshot() -> dict:
    if not _tcp_up("127.0.0.1", 8554):
        raise HTTPException(503, "MediaMTX stream not up (camera unreachable?)")
    day = _day_dir()
    name = f"snap-{_now_tag()}-{uuid.uuid4().hex[:6]}.jpg"
    out = day / name
    r = subprocess.run(
        [FFMPEG, "-y", "-rtsp_transport", "tcp", "-i", LOCAL_STREAM,
         "-frames:v", "1", "-q:v", "2", str(out)],
        capture_output=True, timeout=30,
    )
    if r.returncode != 0 or not out.exists():
        raise HTTPException(502, "ffmpeg snapshot failed")
    st = out.stat()
    return {
        "name": name, "bytes": st.st_size, "created": _now_tag(),
        "url": f"/media/{day.name}/{name}", "abs_path": str(out),
    }


def do_record_start(duration: float | None) -> dict:
    global _job
    with _job_lock:
        if _job and _job.proc.poll() is None:
            raise HTTPException(409, f"recording already active: {_job.file.name}")
        day = _day_dir()
        name = f"rec-{_now_tag()}.mp4"
        out = day / name
        proc = _record(out, duration)
        time.sleep(1.5)  # give ffmpeg a moment to fail fast on dead stream
        if proc.poll() not in (None, 0):
            raise HTTPException(502, "ffmpeg exited immediately (stream down?)")
        _job = RecordJob(proc, out, duration)
        return {"started": name, "duration_limit": duration}


def do_record_stop() -> dict:
    global _job
    with _job_lock:
        if not _job:
            raise HTTPException(404, "no active recording")
        if _job.proc.poll() is None:
            _job.proc.terminate()
            try:
                _job.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _job.proc.kill()
        info = _job.info()
        info["active"] = False
        _job = None
        return info


def do_health() -> dict:
    disk = shutil.disk_usage(MEDIA_DIR)
    return {
        "camera_rtsp": _tcp_up(CAMERA_HOST, 554),
        "mediamtx": _tcp_up("127.0.0.1", 8554),
        "recording_active": bool(_job and _job.proc.poll() is None),
        "media_count": sum(1 for _ in MEDIA_DIR.rglob("*") if _.is_file()),
        "disk_free_gb": round(disk.free / 1e9, 1),
        "ts": _now_tag(),
    }


def list_media() -> list[dict]:
    out = []
    for p in sorted(MEDIA_DIR.rglob("*")):
        if p.is_file():
            st = p.stat()
            out.append({
                "name": f"{p.parent.name}/{p.name}",
                "type": "photo" if p.suffix == ".jpg" else "video",
                "bytes": st.st_size,
                "mtime": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "url": f"/media/{p.parent.name}/{p.name}",
            })
    return out[::-1]  # 新的在前


# ---------------------------------------------------------------- REST
@app.get("/health")
def health() -> dict:
    return do_health()


@app.post("/snapshot")
def snapshot() -> dict:
    return do_snapshot()


@app.post("/record/start")
def record_start(duration: float | None = Query(default=None, gt=0, le=86400)) -> dict:
    return do_record_start(duration)


@app.post("/record/stop")
def record_stop() -> dict:
    return do_record_stop()


@app.get("/record/status")
def record_status() -> dict:
    with _job_lock:
        return _job.info() if _job else {"active": False}


@app.get("/media")
def media() -> list[dict]:
    return list_media()


@app.get("/media/{day}/{name}")
def media_file(day: str, name: str) -> FileResponse:
    p = _safe_name(f"{day}/{name}")
    if not p.is_file():
        raise HTTPException(404, "not found")
    media_type = "image/jpeg" if p.suffix == ".jpg" else "video/mp4"
    return FileResponse(p, media_type=media_type)


@app.get("/live/urls")
def live_urls() -> dict:
    return {
        "camera_native": CAMERA_RTSP,
        "rtsp": f"rtsp://{LAN_IP_HINT}:8554/cam",
        "hls": f"http://{LAN_IP_HINT}:8888/cam/index.m3u8",
        "webrtc": f"http://{LAN_IP_HINT}:8889/cam",
        "player_page": f"http://{LAN_IP_HINT}:8100/live/view",
        "note": "rtsp/hls/webrtc 由 MediaMTX 转发, 相机断流会自动重连",
    }


LIVE_VIEW_HTML = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><title>小蚁相机 · 直播</title>
<style>body{margin:0;background:#111;color:#eee;display:flex;flex-direction:column;
align-items:center;justify-content:center;min-height:100vh;font-family:sans-serif}
video{max-width:96vw;max-height:86vh}p{color:#888}</style></head>
<body><video id="v" autoplay muted controls playsinline></video>
<p>pi-camera-service · 延迟约 2~6 秒 (HLS) · 刷新重连</p>
<script src="/live/hls.js"></script>
<script>
const v = document.getElementById('v');
const src = 'http://' + location.hostname + ':8888/cam/index.m3u8';
if (v.canPlayType('application/vnd.apple.mpegurl')) {
  v.src = src; v.play();
} else if (window.Hls && Hls.isSupported()) {
  const h = new Hls({liveSyncDurationCount: 3});
  h.loadSource(src); h.attachMedia(v); h.on(Hls.Events.MANIFEST_PARSED, () => v.play());
  h.on(Hls.Events.ERROR, (_, d) => { if (d.fatal) setTimeout(() => h.startLoad(), 3000); });
} else {
  document.body.innerHTML = '<p>浏览器不支持 HLS, 请用 Chrome/Edge/Safari</p>';
}
</script></body></html>"""


@app.get("/live/view", response_class=HTMLResponse)
def live_view() -> str:
    return LIVE_VIEW_HTML


@app.get("/live/hls.js")
def hls_js() -> Response:
    p = BASE / "hls.min.js"
    if not p.is_file():
        raise HTTPException(404, "hls.js missing")
    return Response(p.read_text(), media_type="application/javascript")


# ---------------------------------------------------------------- MCP
@mcp.tool
def camera_health() -> dict:
    """相机与服务健康状态 (相机RTSP可达性/转流状态/录像中/磁盘余量)"""
    return do_health()


@mcp.tool
def camera_snapshot() -> dict:
    """立即拍照, 返回 JPEG 文件名、大小和下载 URL"""
    return do_snapshot()


@mcp.tool
def camera_record_start(duration_s: float | None = None) -> dict:
    """开始录像 (MP4, H264 直通)。duration_s=时长秒数, 缺省则录到手动停止"""
    return do_record_start(duration_s)


@mcp.tool
def camera_record_stop() -> dict:
    """停止当前录像, 返回产物信息"""
    return do_record_stop()


@mcp.tool
def camera_list_media() -> list[dict]:
    """列出全部照片与录像产物 (新的在前)"""
    return list_media()


@mcp.tool
def camera_live_urls() -> dict:
    """获取直播流地址 (RTSP/HLS/WebRTC)"""
    return live_urls()


# MCP 挂载必须在所有 REST 路由之后 (Starlette 按注册顺序匹配, mount "/" 置底才不劫持 API 路由)
app.mount("/", mcp_app)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8100)
