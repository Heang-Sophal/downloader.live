import json
import re
import asyncio
import mimetypes
import os
import shutil
import tempfile
from typing import Literal
from urllib.parse import quote, urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from httpx import AsyncClient
from pydantic import BaseModel, Field, HttpUrl
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

try:
    from yt_dlp import YoutubeDL
except ImportError as exc:
    raise ImportError(
        "yt-dlp is required by this backend. Install it with `pip install -r requirements.txt`."
    ) from exc

ansi_escape = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")

TIKTOK_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.tiktok.com/",
}

SUPPORTED_PLATFORM_HOSTS = {
    "TikTok": {
        "tiktok.com",
        "www.tiktok.com",
        "m.tiktok.com",
        "vm.tiktok.com",
        "vt.tiktok.com",
    },
    "YouTube": {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "music.youtube.com",
    },
    "Douyin": {
        "douyin.com",
        "www.douyin.com",
        "m.douyin.com",
        "v.douyin.com",
        "iesdouyin.com",
        "www.iesdouyin.com",
    },
    "Kuaishou": {
        "kuaishou.com",
        "www.kuaishou.com",
        "v.kuaishou.com",
        "kwai.com",
        "www.kwai.com",
        "m.kwai.com",
    },
    "DramaBox": {
        "dramabox.com",
        "www.dramabox.com",
        "dramaboxdb.com",
        "www.dramaboxdb.com",
    },
}
SUPPORTED_TIKTOK_HOSTS = SUPPORTED_PLATFORM_HOSTS["TikTok"]

JSON_SCRIPT_PATTERNS = [
    (
        r'<script id="SIGI_STATE" type="application/json">(.*?)</script>',
        "_extract_sigi_state_data",
    ),
    (
        r'window\["SIGI_STATE"\]\s*=\s*({.*?});',
        "_extract_sigi_state_data",
    ),
    (
        r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">(.*?)</script>',
        "_extract_universal_data",
    ),
    (
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        "_extract_next_data",
    ),
]

DEFAULT_PROFILE_RESULT_LIMIT = 50
PROFILE_RESULT_LIMIT_MAX = 100
PROFILE_RESOLVE_CONCURRENCY = 4
DOWNLOAD_HOST_MARKERS = (
    "tiktok.com",
    "tiktokcdn",
    "tiktokv.com",
    "byteoversea",
    "ibytedtos",
    "muscdn",
)
TIKTOK_API_HOSTNAME_FALLBACKS = [
    "api16-normal-c-useast1a.tiktokv.com",
    "api16-normal-c-alisg.tiktokv.com",
]
QUALITY_HEIGHT_LIMITS = {
    "best": None,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}

def _clean_error_message(error: Exception) -> str:
    text = str(error)
    return ansi_escape.sub("", text)


def _detect_platform(url: str) -> str | None:
    hostname = (urlparse(url).hostname or "").lower()
    for platform, hosts in SUPPORTED_PLATFORM_HOSTS.items():
        if hostname in hosts:
            return platform
    return None


def _is_supported_tiktok_url(url: str) -> bool:
    return _detect_platform(url) == "TikTok"


def _is_supported_media_url(url: str) -> bool:
    return _detect_platform(url) is not None


def _is_supported_download_url(url: str) -> bool:
    hostname = (urlparse(url).hostname or "").lower()
    if hostname in SUPPORTED_TIKTOK_HOSTS:
        return False
    return any(marker in hostname for marker in DOWNLOAD_HOST_MARKERS)


def _build_download_format_selector(quality: str) -> str:
    height_limit = QUALITY_HEIGHT_LIMITS.get(quality)
    if height_limit is None:
        return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"

    return (
        f"bestvideo[height<={height_limit}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height_limit}]+bestaudio/"
        f"best[height<={height_limit}][ext=mp4]/best[height<={height_limit}]/best"
    )


def _sanitize_filename(filename: str | None) -> str:
    fallback = "tiktok-video.mp4"
    if not filename:
        return fallback

    cleaned = re.sub(r'[\\/:*?"<>|]+', "", filename).strip()
    if not cleaned:
        return fallback

    if "." not in cleaned:
        cleaned = f"{cleaned}.mp4"

    return cleaned


def _match_filename_extension(filename: str, file_path: str) -> str:
    actual_ext = os.path.splitext(file_path)[1]
    if not actual_ext:
        return filename

    stem, current_ext = os.path.splitext(filename)
    if current_ext.lower() == actual_ext.lower():
        return filename

    return f"{stem or 'video'}{actual_ext}"


def _normalize_result_limit(value: int | None) -> int:
    if value is None:
        return DEFAULT_PROFILE_RESULT_LIMIT
    return max(1, min(value, PROFILE_RESULT_LIMIT_MAX))


def _pick_download_url(video_info: dict) -> str | None:
    if not isinstance(video_info, dict):
        return None

    formats = video_info.get("formats")
    if isinstance(formats, list):
        best = next(
            (
                fmt for fmt in reversed(formats)
                if isinstance(fmt, dict) and fmt.get("ext") == "mp4" and fmt.get("url")
            ),
            None,
        )
        if best:
            return best["url"]

    return video_info.get("url")


def _pick_thumbnail_url(video_info: dict) -> str | None:
    if not isinstance(video_info, dict):
        return None

    thumbnail = video_info.get("thumbnail")
    if thumbnail:
        return thumbnail

    thumbnails = video_info.get("thumbnails")
    if isinstance(thumbnails, list):
        for item in reversed(thumbnails):
            if isinstance(item, dict) and item.get("url"):
                return item["url"]

    video = video_info.get("video")
    if isinstance(video, dict):
        return (
            video.get("cover")
            or video.get("originCover")
            or video.get("dynamicCover")
        )

    return None


def _build_video_item(video_info: dict, platform: str | None = None) -> dict | None:
    download_url = _pick_download_url(video_info)
    if not download_url:
        return None

    video_id = video_info.get("id") or video_info.get("videoID")
    title = video_info.get("title") or video_info.get("track")
    caption = (
        video_info.get("description")
        or video_info.get("desc")
        or video_info.get("caption")
    )
    if not title and video_id and platform:
        title = f"{platform} video #{video_id}"

    return {
        "platform": platform,
        "video_id": video_id,
        "title": title or caption,
        "caption": caption,
        "download_url": download_url,
        "thumbnail_url": _pick_thumbnail_url(video_info),
        "webpage_url": video_info.get("webpage_url") or video_info.get("original_url"),
    }


def _extract_from_item_struct(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None

    author = item.get("author")
    if isinstance(author, dict):
        uploader = author.get("uniqueId") or author.get("nickname") or author.get("id")
    else:
        uploader = item.get("author") or item.get("authorName")
    normalized_item = {
        "id": item.get("id"),
        "title": item.get("title") or item.get("track"),
        "description": item.get("desc") or item.get("description") or item.get("title"),
        "uploader": uploader,
        "thumbnail": item.get("thumbnail"),
    }
    normalized_item.update(item)

    video = item.get("video") or {}
    if isinstance(video, dict):
        normalized_item["formats"] = video.get("formats")
        normalized_item["url"] = (
            video.get("downloadAddr")
            or video.get("playAddr")
            or video.get("playAddrH264")
            or ((video.get("urls") or [None])[0] if isinstance(video.get("urls"), list) else None)
        )
        play_addr_struct = video.get("PlayAddrStruct") or {}
        if not normalized_item["url"] and isinstance(play_addr_struct, dict):
            url_list = play_addr_struct.get("UrlList") or []
            if isinstance(url_list, list) and url_list:
                normalized_item["url"] = url_list[0]

    video_item = _build_video_item(normalized_item, platform="TikTok")
    if not video_item:
        return None

    return {
        "video_count": 1,
        "platform": "TikTok",
        "uploader": uploader,
        **video_item,
    }


def _extract_sigi_state_data(data: dict) -> dict | None:
    item_module = data.get("ItemModule") or data.get("itemModule")
    if not item_module or not isinstance(item_module, dict):
        return None

    for item in item_module.values():
        result = _extract_from_item_struct(item)
        if result:
            return result

    return None


def _extract_universal_data(data: dict) -> dict | None:
    default_scope = data.get("__DEFAULT_SCOPE__")
    if not isinstance(default_scope, dict):
        return None

    video_detail = default_scope.get("webapp.video-detail")
    if not isinstance(video_detail, dict):
        return None

    item_info = video_detail.get("itemInfo") or {}
    if isinstance(item_info, dict):
        item_struct = item_info.get("itemStruct")
        result = _extract_from_item_struct(item_struct)
        if result:
            return result

    item_struct = video_detail.get("itemStruct")
    return _extract_from_item_struct(item_struct)


def _extract_next_data(data: dict) -> dict | None:
    props = data.get("props") or {}
    if not isinstance(props, dict):
        return None

    page_props = props.get("pageProps") or {}
    if not isinstance(page_props, dict):
        return None

    item_info = page_props.get("itemInfo") or {}
    if not isinstance(item_info, dict):
        return None

    item_struct = item_info.get("itemStruct")
    return _extract_from_item_struct(item_struct)


def _parse_tiktok_page(html: str) -> dict | None:
    parser_map = {
        "_extract_sigi_state_data": _extract_sigi_state_data,
        "_extract_universal_data": _extract_universal_data,
        "_extract_next_data": _extract_next_data,
    }

    for pattern, parser_name in JSON_SCRIPT_PATTERNS:
        match = re.search(pattern, html, re.S)
        if not match:
            continue

        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue

        parser = parser_map[parser_name]
        result = parser(data)
        if result:
            return result

    return None


async def _fetch_tiktok_fallback(url: str) -> dict | None:
    async with AsyncClient(follow_redirects=True, timeout=30.0) as client:
        response = await client.get(url, headers=TIKTOK_HEADERS)
        response.raise_for_status()
        return _parse_tiktok_page(response.text)


def _extract_video_info(url: str, ydl_opts: dict) -> dict | None:
    with YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


def _extract_profile_entries(url: str, ydl_opts: dict, start_index: int = 0, result_limit: int | None = None) -> dict | None:
    profile_opts = ydl_opts.copy()
    profile_opts["extract_flat"] = True
    profile_opts.pop("format", None)
    if result_limit is not None:
        profile_opts["playliststart"] = start_index + 1
        profile_opts["playlistend"] = start_index + result_limit
    with YoutubeDL(profile_opts) as ydl:
        return ydl.extract_info(url, download=False)


def _run_yt_dlp_download(url: str, ydl_opts: dict) -> None:
    with YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])


def _download_video_to_temp_file(url: str, ydl_opts: dict) -> tuple[str, str]:
    temp_dir = tempfile.mkdtemp(prefix="webdownload-")
    output_template = os.path.join(temp_dir, "%(id)s.%(ext)s")
    download_opts = ydl_opts.copy()
    download_opts.update(
        {
            "outtmpl": output_template,
            "quiet": True,
            "noplaylist": True,
        }
    )

    try:
        try:
            _run_yt_dlp_download(url, download_opts)
        except Exception as exc:
            clean_error = _clean_error_message(exc)
            if "Unexpected response from webpage request" not in clean_error:
                raise

            retry_opts = download_opts.copy()
            retry_opts["extractor_args"] = {
                "TikTok": {"api_hostname": TIKTOK_API_HOSTNAME_FALLBACKS}
            }
            _run_yt_dlp_download(url, retry_opts)

        files = [
            os.path.join(temp_dir, name)
            for name in os.listdir(temp_dir)
            if os.path.isfile(os.path.join(temp_dir, name))
        ]
        if not files:
            raise RuntimeError("yt-dlp did not produce a downloadable file.")

        file_path = max(files, key=os.path.getsize)
        return temp_dir, file_path
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def _is_tiktok_user_profile(url: str) -> bool:
    normalized = url.strip().lower()
    if "tiktok.com/@" not in normalized:
        return False
    return "/video/" not in normalized


def _build_profile_entry_page_url(entry: dict) -> str | None:
    if not isinstance(entry, dict):
        return None

    webpage_url = entry.get("webpage_url") or entry.get("original_url")
    if webpage_url:
        return webpage_url

    video_id = entry.get("id")
    uploader_id = entry.get("uploader_id") or entry.get("channel_id")
    if video_id and uploader_id:
        return f"https://www.tiktok.com/@{uploader_id}/video/{video_id}"

    return None


async def _resolve_video_payload(url: str, ydl_opts: dict) -> dict:
    try:
        info = await run_in_threadpool(_extract_video_info, url, ydl_opts)
    except Exception as exc:
        clean_error = _clean_error_message(exc)
        if "Unexpected response from webpage request" in clean_error:
            try:
                fallback = await _fetch_tiktok_fallback(url)
            except Exception as fallback_exc:
                fallback_error = _clean_error_message(fallback_exc)
                raise HTTPException(
                    status_code=502,
                    detail=f"HTML fallback extraction failed: {fallback_error}",
                ) from fallback_exc

            if fallback:
                return fallback

            raise HTTPException(
                status_code=502,
                detail=(
                    "TikTok page extraction failed because both yt-dlp and the HTML "
                    "fallback could not parse the page. The video may be private, "
                    "region-restricted, or TikTok may be serving a newer page format."
                ),
            ) from exc

        raise HTTPException(
            status_code=502,
            detail=f"Failed to extract video info: {clean_error}",
        ) from exc

    if not info:
        raise HTTPException(
            status_code=404,
            detail="Unable to retrieve TikTok metadata.",
        )

    video_item = _build_video_item(info)
    if not video_item:
        raise HTTPException(
            status_code=404,
            detail="No downloadable video URL was found.",
        )

    return {
        "video_id": video_item["video_id"],
        "title": info.get("title") or video_item.get("title"),
        "caption": video_item.get("caption"),
        "uploader": info.get("uploader") or info.get("uploader_id"),
        "download_url": video_item["download_url"],
        "thumbnail_url": video_item.get("thumbnail_url"),
        "webpage_url": video_item.get("webpage_url"),
    }


class DownloadRequest(BaseModel):
    url: HttpUrl
    max_results: int | None = Field(default=None, ge=1, le=PROFILE_RESULT_LIMIT_MAX)
    start_index: int = Field(default=0, ge=0)
    quality: str = Field(default="best")

class VideoItem(BaseModel):
    video_id: str | None = None
    title: str | None = None
    caption: str | None = None
    download_url: str
    thumbnail_url: str | None = None
    webpage_url: str | None = None

class DownloadResponse(BaseModel):
    mode: Literal["video", "profile"] = "video"
    video_count: int = 0
    scanned_count: int = 0
    has_more: bool = False
    next_start_index: int | None = None
    total_entries: int | None = None
    download_url: str | None = None
    thumbnail_url: str | None = None
    title: str | None = None
    uploader: str | None = None
    videos: list[VideoItem] = Field(default_factory=list)
    message: str

app = FastAPI(title="TikTok Downloader API")

async def _handle_download(request: DownloadRequest) -> DownloadResponse:
    """Accepts a TikTok video or profile URL and returns download metadata."""
    result_limit = _normalize_result_limit(request.max_results)
    start_index = request.start_index
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "skip_download": True,
        "nocheckcertificate": True,
        "format": _build_download_format_selector(request.quality),
        "http_headers": TIKTOK_HEADERS.copy(),
    }

    url_text = str(request.url)
    if not _is_supported_tiktok_url(url_text):
        raise HTTPException(
            status_code=400,
            detail="Only TikTok video or profile URLs are supported by this endpoint.",
        )

    is_profile = _is_tiktok_user_profile(url_text)

    if is_profile:
        try:
            profile_info = await run_in_threadpool(
                _extract_profile_entries,
                url_text,
                ydl_opts,
                start_index,
                result_limit,
            )
        except Exception as exc:
            clean_error = _clean_error_message(exc)
            raise HTTPException(
                status_code=502,
                detail=f"Failed to list profile videos: {clean_error}",
            ) from exc

        if not profile_info:
            raise HTTPException(
                status_code=404,
                detail="Unable to retrieve TikTok metadata.",
            )

        returned_entries = list(profile_info.get("entries") or [])
        total_entries = profile_info.get("playlist_count") or profile_info.get("n_entries")
        if len(returned_entries) > result_limit:
            total_entries = total_entries or len(returned_entries)
            raw_entries = returned_entries[start_index : start_index + result_limit]
        else:
            raw_entries = returned_entries

        if not raw_entries:
            return DownloadResponse(
                mode="profile",
                video_count=0,
                scanned_count=0,
                has_more=False,
                next_start_index=None,
                total_entries=total_entries,
                title=profile_info.get("title") or profile_info.get("uploader_id") or profile_info.get("channel_id"),
                uploader=profile_info.get("uploader") or profile_info.get("uploader_id") or profile_info.get("channel_id"),
                videos=[],
                message="No more profile videos are available to load.",
            )

        skipped_count = 0
        semaphore = asyncio.Semaphore(PROFILE_RESOLVE_CONCURRENCY)

        async def resolve_entry(entry: dict) -> VideoItem | None:
            if not isinstance(entry, dict):
                return None

            entry_page_url = _build_profile_entry_page_url(entry)
            direct_video_item = _build_video_item(entry)
            if direct_video_item and _is_supported_download_url(direct_video_item["download_url"]):
                direct_video_item["video_id"] = direct_video_item.get("video_id") or entry.get("id")
                direct_video_item["title"] = direct_video_item.get("title") or entry.get("title") or entry.get("description")
                direct_video_item["caption"] = direct_video_item.get("caption") or entry.get("description")
                direct_video_item["webpage_url"] = entry_page_url
                direct_video_item["thumbnail_url"] = direct_video_item.get("thumbnail_url") or _pick_thumbnail_url(entry)
                return VideoItem(**direct_video_item)

            entry_url = entry_page_url or entry.get("url") or entry.get("original_url")
            if not entry_url:
                return None

            async with semaphore:
                try:
                    resolved = await _resolve_video_payload(entry_url, ydl_opts)
                except HTTPException:
                    return None

            resolved["video_id"] = resolved.get("video_id") or entry.get("id")
            resolved["title"] = resolved.get("title") or entry.get("title") or entry.get("description")
            resolved["caption"] = resolved.get("caption") or entry.get("description")
            resolved["webpage_url"] = resolved.get("webpage_url") or entry_url
            resolved["thumbnail_url"] = resolved.get("thumbnail_url") or _pick_thumbnail_url(entry)
            return VideoItem(**resolved)

        resolved_entries = await asyncio.gather(
            *(resolve_entry(entry) for entry in raw_entries),
            return_exceptions=False,
        )

        videos = []
        for resolved in resolved_entries:
            if resolved is None:
                skipped_count += 1
                continue
            videos.append(resolved)
            if len(videos) >= result_limit:
                break

        next_start_index = start_index + len(raw_entries)
        has_more = bool(total_entries is None and len(raw_entries) == result_limit) or (
            total_entries is not None and next_start_index < total_entries
        )

        if not videos:
            message = (
                f"No downloadable videos were found in posts {start_index + 1}-{next_start_index}."
            )
            if has_more:
                message += " Use Load more to keep scanning the profile."
            else:
                message += " No more profile videos remain."

            return DownloadResponse(
                mode="profile",
                video_count=0,
                scanned_count=len(raw_entries),
                has_more=has_more,
                next_start_index=next_start_index if has_more else None,
                total_entries=total_entries,
                title=profile_info.get("title") or profile_info.get("uploader_id") or profile_info.get("channel_id"),
                uploader=profile_info.get("uploader") or profile_info.get("uploader_id") or profile_info.get("channel_id"),
                videos=[],
                message=message,
            )

        message = f"Loaded {len(videos)} downloadable videos from posts {start_index + 1}-{next_start_index}."
        if has_more:
            message += " Use Load more to fetch the next batch."
        else:
            message += " You have reached the end of the current profile list."
        if skipped_count:
            message += f" Skipped {skipped_count} entries that could not be resolved."

        return DownloadResponse(
            mode="profile",
            video_count=len(videos),
            scanned_count=len(raw_entries),
            has_more=has_more,
            next_start_index=next_start_index if has_more else None,
            total_entries=total_entries,
            thumbnail_url=videos[0].thumbnail_url,
            title=profile_info.get("title") or profile_info.get("uploader_id") or profile_info.get("channel_id"),
            uploader=profile_info.get("uploader") or profile_info.get("uploader_id") or profile_info.get("channel_id"),
            videos=videos,
            message=message,
        )

    resolved = await _resolve_video_payload(url_text, ydl_opts)
    video = VideoItem(
        video_id=resolved.get("video_id"),
        title=resolved.get("title"),
        caption=resolved.get("caption"),
        download_url=resolved["download_url"],
        thumbnail_url=resolved.get("thumbnail_url"),
        webpage_url=resolved.get("webpage_url"),
    )

    return DownloadResponse(
        mode="video",
        video_count=1,
        scanned_count=1,
        has_more=False,
        next_start_index=None,
        total_entries=1,
        download_url=video.download_url,
        thumbnail_url=video.thumbnail_url,
        title=resolved.get("title"),
        uploader=resolved.get("uploader"),
        videos=[video],
        message="Video info extracted successfully.",
    )


@app.post("/api/download", response_model=DownloadResponse)
async def download_video(request: DownloadRequest):
    return await _handle_download(request)


@app.get("/api/download", response_model=DownloadResponse)
async def download_video_get(
    url: HttpUrl | None = Query(default=None),
    max_results: int | None = Query(default=None, ge=1, le=PROFILE_RESULT_LIMIT_MAX),
    start_index: int = Query(default=0, ge=0),
    quality: str = Query(default="best"),
):
    if url is None:
        return DownloadResponse(
            scanned_count=0,
            message=(
                "Use POST /api/download with JSON body {\"url\": \"https://www.tiktok.com/@...\"} "
                "or open /api/download?url=https://www.tiktok.com/@... in your browser."
            ),
        )

    return await _handle_download(
        DownloadRequest(url=url, max_results=max_results, start_index=start_index, quality=quality)
    )


@app.get("/api/download-file")
async def download_file(
    url: HttpUrl | None = Query(default=None),
    source: HttpUrl | None = Query(default=None),
    filename: str | None = Query(default=None),
    quality: str = Query(default="best"),
):
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "nocheckcertificate": True,
        "format": _build_download_format_selector(quality),
        "http_headers": TIKTOK_HEADERS.copy(),
    }
    safe_filename = _sanitize_filename(filename)

    if url is not None:
        url_text = str(url)
        if not _is_supported_tiktok_url(url_text):
            raise HTTPException(
                status_code=400,
                detail="Only TikTok video URLs are supported for file downloads.",
            )

        try:
            temp_dir, file_path = await run_in_threadpool(_download_video_to_temp_file, url_text, ydl_opts)
            safe_filename = _match_filename_extension(safe_filename, file_path)
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to download video file: {_clean_error_message(exc)}",
            ) from exc

        return FileResponse(
            file_path,
            media_type="video/mp4",
            filename=safe_filename,
            background=BackgroundTask(shutil.rmtree, temp_dir, True),
        )

    if source is None:
        raise HTTPException(
            status_code=400,
            detail="Provide either a TikTok page URL or a direct download source.",
        )

    source_text = str(source)
    if not _is_supported_download_url(source_text):
        raise HTTPException(
            status_code=400,
            detail="Only TikTok download hosts are supported by this endpoint.",
        )

    client = AsyncClient(follow_redirects=True, timeout=120.0)
    request = client.build_request(
        "GET",
        source_text,
        headers={
            "User-Agent": TIKTOK_HEADERS["User-Agent"],
            "Referer": TIKTOK_HEADERS["Referer"],
        },
    )
    response = await client.send(request, stream=True)

    try:
        response.raise_for_status()
    except Exception as exc:
        await response.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=502,
            detail=f"Failed to stream download file: {_clean_error_message(exc)}",
        ) from exc

    async def stream_bytes():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    media_type = response.headers.get("content-type", "application/octet-stream")
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(safe_filename)}",
    }
    
    content_length = response.headers.get("content-length")
    if content_length:
        headers["Content-Length"] = content_length
        
    return StreamingResponse(stream_bytes(), media_type=media_type, headers=headers)
