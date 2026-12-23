import asyncio
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import yt_dlp

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Media Downloader")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory store for active download jobs
jobs: Dict[str, Dict[str, Any]] = {}

VIDEO_FORMATS = {"mp4", "webm"}
AUDIO_FORMATS = {"mp3", "m4a", "wav"}
ALLOWED_FORMATS = VIDEO_FORMATS | AUDIO_FORMATS


class InfoRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    format: str = "mp4"
    quality: str = "720"


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]+', "", name).strip()
    return cleaned[:120] or "media_download"


def format_bytes(num: Optional[float]) -> Optional[str]:
    if not num or num <= 0:
        return None
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024:
            return f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def detect_platform(url: str) -> str:
    lower = url.lower()
    if "instagram.com" in lower or "instagr.am" in lower:
        return "Instagram"
    if "youtube.com" in lower or "youtu.be" in lower:
        return "YouTube"
    return "Media"


def get_cookiefile_path() -> Optional[str]:
    cookies_env = os.environ.get("COOKIES_TXT") or os.environ.get("YOUTUBE_COOKIES")
    if cookies_env and cookies_env.strip():
        cookie_path = os.path.join(tempfile.gettempdir(), "mediaflow_cookies.txt")
        with open(cookie_path, "w", encoding="utf-8") as f:
            f.write(cookies_env.strip() + "\n")
        return cookie_path
    local_cookies = BASE_DIR / "cookies.txt"
    if local_cookies.exists():
        return str(local_cookies)
    return None


def build_ydl_opts(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        },
        "extractor_args": {
            "youtube": {
                "player_client": ["android_vr", "tv", "web"],
            }
        },
    }
    cookiefile = get_cookiefile_path()
    if cookiefile:
        opts["cookiefile"] = cookiefile
    proxy_url = os.environ.get("PROXY_URL")
    if proxy_url and proxy_url.strip():
        opts["proxy"] = proxy_url.strip()
    if extra:
        opts.update(extra)
    return opts


def extract_video_info(url: str) -> Dict[str, Any]:
    ydl_opts = build_ydl_opts({"skip_download": True})
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    # Handle carousel/multi-item posts (common on Instagram)
    if "entries" in info and info["entries"]:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise yt_dlp.utils.DownloadError("No downloadable media found in this link.")
        first = entries[0]
        # Preserve top-level title/uploader if missing on entry
        first.setdefault("title", info.get("title"))
        first.setdefault("uploader", info.get("uploader"))
        info = first

    formats = info.get("formats") or []
    duration = info.get("duration") or 0

    # Collect unique video heights and estimate sizes
    resolutions_map: Dict[int, Dict[str, Any]] = {}
    best_audio_size = 0
    for f in formats:
        acodec = f.get("acodec")
        vcodec = f.get("vcodec")
        filesize = f.get("filesize") or f.get("filesize_approx") or 0
        if not filesize and f.get("tbr") and duration:
            filesize = int((f["tbr"] * 1000 / 8) * duration)

        if vcodec == "none" and acodec != "none":
            if filesize > best_audio_size:
                best_audio_size = filesize

    for f in formats:
        height = f.get("height")
        vcodec = f.get("vcodec")
        if not height or vcodec == "none":
            continue
        if height < 144:
            continue

        filesize = f.get("filesize") or f.get("filesize_approx") or 0
        if not filesize and f.get("tbr") and duration:
            filesize = int((f["tbr"] * 1000 / 8) * duration)

        # If video-only stream, add best audio estimate
        if f.get("acodec") == "none" and filesize:
            filesize += best_audio_size

        existing = resolutions_map.get(height)
        if not existing or filesize > existing.get("raw_size", 0):
            label = f"{height}p"
            if height >= 2160:
                label = f"{height}p (4K)"
            elif height >= 1440:
                label = f"{height}p (2K)"
            elif height == 1080:
                label = "1080p (Full HD)"
            elif height == 720:
                label = "720p (HD)"

            resolutions_map[height] = {
                "value": str(height),
                "label": label,
                "height": height,
                "raw_size": filesize,
                "size": format_bytes(filesize),
            }

    video_qualities: List[Dict[str, Any]] = sorted(
        resolutions_map.values(), key=lambda x: x["height"], reverse=True
    )
    for item in video_qualities:
        item.pop("raw_size", None)

    if not video_qualities:
        video_qualities = [
            {"value": "best", "label": "Best Available", "height": 9999, "size": None}
        ]

    audio_qualities = [
        {"value": "320", "label": "320 kbps (High)"},
        {"value": "192", "label": "192 kbps (Standard)"},
        {"value": "128", "label": "128 kbps (Compact)"},
    ]

    return {
        "id": info.get("id"),
        "platform": detect_platform(url),
        "title": info.get("title") or "Untitled Video",
        "thumbnail": info.get("thumbnail"),
        "duration": duration,
        "duration_string": info.get("duration_string") or "",
        "uploader": info.get("uploader") or info.get("channel") or "Unknown",
        "view_count": info.get("view_count"),
        "video_qualities": video_qualities,
        "audio_qualities": audio_qualities,
    }


def run_download_job(job_id: str, url: str, fmt: str, quality: str) -> None:
    job = jobs[job_id]
    temp_dir = tempfile.mkdtemp(prefix="media_dl_")
    job["temp_dir"] = temp_dir

    def progress_hook(d: Dict[str, Any]) -> None:
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            pct = (downloaded / total * 100) if total > 0 else 0.0
            job["status"] = "downloading"
            job["progress"] = round(min(pct, 99.0), 1)
            job["speed"] = format_bytes(d.get("speed"))
            job["eta"] = d.get("eta")
        elif status == "finished":
            job["status"] = "processing"
            job["progress"] = 99.0
            job["speed"] = None
            job["eta"] = 0

    def postprocessor_hook(d: Dict[str, Any]) -> None:
        if d.get("status") == "started":
            job["status"] = "processing"
        elif d.get("status") == "finished":
            filepath = d.get("info_dict", {}).get("filepath")
            if filepath and os.path.exists(filepath):
                job["file_path"] = filepath

    outtmpl = os.path.join(temp_dir, "%(title).100s.%(ext)s")
    ydl_opts = build_ydl_opts(
        {
            "outtmpl": outtmpl,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }
    )

    if fmt in VIDEO_FORMATS:
        if quality == "best" or not quality.isdigit():
            format_spec = f"bestvideo[ext={fmt}]+bestaudio/bestvideo+bestaudio/best"
        else:
            h = int(quality)
            format_spec = (
                f"bestvideo[height<={h}][ext={fmt}]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={h}]+bestaudio/"
                f"best[height<={h}]/best"
            )
        ydl_opts["format"] = format_spec
        ydl_opts["merge_output_format"] = fmt
    else:
        ydl_opts["format"] = "bestaudio/best"
        bitrate = quality if quality in {"320", "192", "128"} else "192"
        postprocessor: Dict[str, Any] = {
            "key": "FFmpegExtractAudio",
            "preferredcodec": fmt,
        }
        if fmt != "wav":
            postprocessor["preferredquality"] = bitrate
        ydl_opts["postprocessors"] = [postprocessor]

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = sanitize_filename(info.get("title") or "media")

        # Locate the produced file in temp_dir
        file_path = job.get("file_path")
        if not file_path or not os.path.exists(file_path):
            files = [
                os.path.join(temp_dir, f)
                for f in os.listdir(temp_dir)
                if not f.endswith(".part")
            ]
            if not files:
                raise RuntimeError("Download finished but output file was not found.")
            file_path = max(files, key=os.path.getsize)

        ext = Path(file_path).suffix or f".{fmt}"
        job["file_path"] = file_path
        job["filename"] = f"{title}{ext}"
        job["status"] = "ready"
        job["progress"] = 100.0
    except Exception as exc:
        job["status"] = "error"
        job["error"] = str(exc)
        shutil.rmtree(temp_dir, ignore_errors=True)


def cleanup_job(job_id: str) -> None:
    job = jobs.pop(job_id, None)
    if job and job.get("temp_dir"):
        shutil.rmtree(job["temp_dir"], ignore_errors=True)


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


@app.post("/api/info")
async def get_info(payload: InfoRequest) -> Dict[str, Any]:
    url = payload.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="Please enter a valid video URL.")
    try:
        return await asyncio.to_thread(extract_video_info, url)
    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc)
        lower_msg = msg.lower()
        if "not a bot" in lower_msg or "sign in to confirm" in lower_msg:
            raise HTTPException(
                status_code=400,
                detail=(
                    "YouTube blocked this cloud server IP with a bot check. "
                    "To fix this for all users on Render, add a PROXY_URL (residential proxy) "
                    "or COOKIES_TXT environment variable in Render and redeploy."
                ),
            )
        if "instagram" in url.lower() and ("login" in lower_msg or "cookies" in lower_msg):
            raise HTTPException(
                status_code=400,
                detail="This Instagram post requires login or is private. Only public Reels/Posts can be downloaded without cookies.",
            )
        raise HTTPException(status_code=400, detail=f"Could not fetch video: {msg}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Unexpected error: {exc}")


@app.post("/api/download")
async def start_download(payload: DownloadRequest) -> Dict[str, str]:
    url = payload.url.strip()
    fmt = payload.format.lower().strip()
    quality = payload.quality.strip()

    if not url:
        raise HTTPException(status_code=400, detail="URL is required.")
    if fmt not in ALLOWED_FORMATS:
        raise HTTPException(status_code=400, detail=f"Unsupported format: {fmt}")

    job_id = uuid.uuid4().hex
    jobs[job_id] = {
        "status": "starting",
        "progress": 0.0,
        "speed": None,
        "eta": None,
        "error": None,
        "file_path": None,
        "filename": None,
        "temp_dir": None,
        "created_at": time.time(),
    }

    asyncio.get_running_loop().run_in_executor(
        None, run_download_job, job_id, url, fmt, quality
    )
    return {"job_id": job_id}


@app.get("/api/progress/{job_id}")
async def get_progress(job_id: str) -> Dict[str, Any]:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download job not found.")
    return {
        "status": job["status"],
        "progress": job["progress"],
        "speed": job["speed"],
        "eta": job["eta"],
        "error": job["error"],
        "filename": job["filename"],
    }


@app.get("/api/file/{job_id}")
async def download_file(job_id: str, background_tasks: BackgroundTasks) -> FileResponse:
    job = jobs.get(job_id)
    if not job or job["status"] != "ready" or not job.get("file_path"):
        raise HTTPException(status_code=404, detail="File not ready or not found.")

    file_path = job["file_path"]
    filename = job["filename"] or "download"
    background_tasks.add_task(cleanup_job, job_id)
    return FileResponse(
        path=file_path,
        filename=filename,
        media_type="application/octet-stream",
    )
