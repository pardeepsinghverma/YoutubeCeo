"""
Autonomous Competitor Discovery & Ingestion Pipeline
Harvests YouTube channel metadata (videos, shorts) without downloading media streams
using yt-dlp flat-playlist extraction and computes view velocity per the autonomous blueprint.
"""

import sys
import os
import re
import json
import time
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Callable

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from yt_dlp import YoutubeDL
from config import BASE_DIR, FFMPEG_PATH
from db import (
    add_discovery_channel,
    save_discovery_videos,
    get_top_discovery_videos,
    add_video,
    update_video_metadata,
    get_connection,
    get_channel_by_id,
    get_active_channel
)
from media_inspector import inspect_video
from shorts_generator import sanitize_folder_name, create_shorts_from_video
from scheduler import assign_schedule_slots, upload_single_video
from log_manager import step_log

def calculate_view_velocity(view_count: int, upload_date_str: str) -> float:
    """
    Computes view velocity: views divided by days elapsed since upload.
    Identifies viral breakout videos vs older slow-accumulating videos.
    upload_date_str is in YYYYMMDD format (from yt-dlp).
    """
    if not view_count or view_count <= 0:
        return 0.0

    days_elapsed = 1.0
    if upload_date_str and len(upload_date_str) == 8:
        try:
            pub_date = datetime.strptime(upload_date_str, "%Y%m%d")
            delta = (datetime.now() - pub_date).total_seconds() / 86400.0
            days_elapsed = max(delta, 0.1)
        except Exception:
            days_elapsed = 1.0

    return round(float(view_count) / days_elapsed, 2)

def extract_channel_metadata(channel_url: str, max_items: int = 50, scan_shorts: bool = True, channel_id: int = None) -> Dict[str, Any]:
    """
    Scrapes channel video telemetry with flat playlist extraction (no media downloads).
    Traverses /videos and /shorts tabs with organic delays.
    """
    clean_url = channel_url.strip().rstrip("/")
    # Normalize base channel URL
    base_url = re.sub(r'/(videos|shorts|streams|featured|playlists)$', '', clean_url)

    targets = [f"{base_url}/videos"]
    if scan_shorts:
        targets.append(f"{base_url}/shorts")

    ydl_opts = {
        "extract_flat": True,           # Blueprint: --flat-playlist directive
        "dump_single_json": True,
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "socket_timeout": 15,
        "extractor_args": {"youtube": {"player_client": ["android", "ios", "web"]}},
    }

    all_scraped_items = []
    channel_title = ""
    channel_handle = ""
    subscriber_count = 0

    with YoutubeDL(ydl_opts) as ydl:
        for tab_url in targets:
            try:
                print(f"[*] DiscoveryEngine: Scanning {tab_url}...")
                info = ydl.extract_info(tab_url, download=False)
                if not info:
                    continue

                if not channel_title and info.get("channel"):
                    channel_title = info.get("channel")
                elif not channel_title and info.get("uploader"):
                    channel_title = info.get("uploader")
                if not channel_handle and info.get("channel_id"):
                    channel_handle = info.get("channel_id")
                if not subscriber_count and info.get("channel_follower_count"):
                    subscriber_count = int(info.get("channel_follower_count") or 0)

                entries = info.get("entries") or []
                is_shorts_tab = "/shorts" in tab_url

                for entry in entries[:max_items]:
                    if not entry:
                        continue
                    yt_id = entry.get("id")
                    if not yt_id:
                        continue

                    v_title = entry.get("title", "")
                    duration = float(entry.get("duration") or 0)
                    views = int(entry.get("view_count") or 0)
                    upload_date = entry.get("upload_date") or ""
                    v_url = entry.get("url") or f"https://www.youtube.com/watch?v={yt_id}"

                    # Best thumbnail
                    thumb_url = entry.get("thumbnail") or ""
                    if not thumb_url and entry.get("thumbnails"):
                        thumb_url = entry["thumbnails"][-1].get("url", "")

                    is_short = is_shorts_tab or (duration > 0 and duration <= 60)
                    velocity = calculate_view_velocity(views, upload_date)

                    all_scraped_items.append({
                        "youtube_id": yt_id,
                        "title": v_title,
                        "duration_seconds": duration,
                        "view_count": views,
                        "upload_date": upload_date,
                        "view_velocity": velocity,
                        "thumbnail_url": thumb_url,
                        "video_url": v_url,
                        "is_short": is_short,
                        "tags": entry.get("tags") or []
                    })

                # Organic sleep interval to respect rate-limiting
                time.sleep(1.0)
            except Exception as tab_err:
                print(f"[-] Tab scan note on {tab_url}: {tab_err}")

    # Remove duplicates preserving order
    seen_ids = set()
    unique_items = []
    for item in all_scraped_items:
        if item["youtube_id"] not in seen_ids:
            seen_ids.add(item["youtube_id"])
            unique_items.append(item)

    # Sort by velocity descending
    unique_items.sort(key=lambda x: (x["view_velocity"], x["view_count"]), reverse=True)

    # Persist in SQLite
    ch_id = add_discovery_channel(
        channel_url=base_url,
        channel_name=channel_title or base_url.split("/")[-1],
        handle=channel_handle,
        subscriber_count=subscriber_count,
        channel_id=channel_id
    )
    saved_count = save_discovery_videos(ch_id, unique_items)

    print(f"[OK] DiscoveryEngine: Extracted {len(unique_items)} items for '{channel_title or base_url}' (Saved: {saved_count}).")
    return {
        "channel_id": ch_id,
        "channel_name": channel_title or base_url.split("/")[-1],
        "channel_url": base_url,
        "scraped_count": len(unique_items),
        "top_items": unique_items[:15]
    }

def download_competitor_video(
    video_url_or_id: str,
    output_dir: Path,
    progress_callback: Optional[Callable[[str, int], None]] = None
) -> Path:
    """
    Downloads a YouTube competitor video locally into output_dir via yt-dlp.
    Returns the Path to the downloaded .mp4 file.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    clean_id = video_url_or_id.strip()
    if "watch?v=" in clean_id:
        video_url = clean_id
        yt_id = clean_id.split("watch?v=")[1].split("&")[0]
    elif "youtu.be/" in clean_id:
        video_url = clean_id
        yt_id = clean_id.split("youtu.be/")[1].split("?")[0]
    else:
        yt_id = clean_id
        video_url = f"https://www.youtube.com/watch?v={yt_id}"

    # Check if already downloaded locally
    existing_cands = [p for p in output_dir.glob(f"{yt_id}*.mp4") if p.is_file() and p.stat().st_size > 1024 * 1024]
    if existing_cands:
        if progress_callback:
            progress_callback("Video already downloaded locally, reusing media...", 100)
        return existing_cands[0]

    outtmpl = str(output_dir / f"{yt_id}_%(title).50s.%(ext)s")

    ydl_opts = {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "outtmpl": outtmpl,
        "merge_output_format": "mp4",
        "ffmpeg_location": FFMPEG_PATH,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": False,
        "socket_timeout": 30,
        "extractor_args": {"youtube": {"player_client": ["android", "ios", "web"]}},
    }

    if progress_callback:
        def ydl_hook(d):
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = int((downloaded / total) * 100) if total > 0 else 0
                progress_callback(f"Downloading from YouTube: {pct}%", pct)
            elif d.get("status") == "finished":
                progress_callback("Download complete. Finalizing media...", 99)
        ydl_opts["progress_hooks"] = [ydl_hook]

    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(video_url, download=True)
        if not info:
            raise Exception(f"Failed to download video: {video_url}")

        target_path = Path(ydl.prepare_filename(info))
        if not target_path.exists() or target_path.suffix.lower() != ".mp4":
            mp4_cand = target_path.with_suffix(".mp4")
            if mp4_cand.exists():
                target_path = mp4_cand
            else:
                cands = list(output_dir.glob(f"{yt_id}*.mp4"))
                if cands:
                    target_path = cands[0]

        if not target_path.exists():
            raise FileNotFoundError(f"Downloaded video not found at: {target_path}")

        return target_path

def reupload_competitor_as_shorts(
    discovery_video_id: int,
    channel_id: Optional[int] = None,
    num_parts: int = 3,
    add_parts_label: bool = True,
    start_date: Optional[str] = None,
    time_slots: Optional[List[str]] = None,
    auto_upload: bool = True,
    headless: bool = True,
    slice_mode: str = "smart_viral",
    progress_callback: Optional[Callable[[str, int], None]] = None,
    stop_check: Optional[Callable[[], bool]] = None
) -> Dict[str, Any]:
    """
    Autonomous Pipeline:
    1. Look up competitor video in discovery_videos.
    2. Download full YouTube video locally with yt-dlp.
    3. Ingest into database as parent video.
    4. Analyzes why video was viral via YouTube Heatmap (Most Replayed curve) & Gemini (if slice_mode="smart_viral").
    5. Slices video into peak-retention 35s vertical Shorts with Gemini AI Hinglish subtitles,
       neon ASS captions, watermark logo, anti-fingerprint evasion, and 3D Pixar AI thumbnails.
    6. Schedules the new parts starting from start_date (strictly Part 1 first).
    7. Sequentially uploads to YouTube Studio via Playwright stealth if auto_upload is True.
    """
    def log(msg: str, pct: int = 0, level: str = "INFO"):
        step_log(f"[CompetitorReupload] {msg}", level=level)
        if progress_callback:
            progress_callback(msg, pct)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT dv.*, dc.channel_name as competitor_name 
        FROM discovery_videos dv
        JOIN discovery_channels dc ON dv.discovery_channel_id = dc.id
        WHERE dv.id = ?
    """, (discovery_video_id,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        raise ValueError(f"Discovery video #{discovery_video_id} not found.")
    v = dict(row)

    # Resolve target channel dynamically
    target_ch = get_channel_by_id(channel_id) if channel_id else get_active_channel()
    if not target_ch:
        target_ch = get_active_channel()
    if not target_ch:
        raise ValueError("No active YouTube channel configured.")
    assigned_channel_id = target_ch["id"]
    channel_name = target_ch["channel_name"]

    video_url = v.get("video_url") or f"https://www.youtube.com/watch?v={v['youtube_id']}"
    raw_title = v.get("title") or "Competitor Video"

    log(f"Starting Reupload for '{raw_title}' -> Target Channel: '{channel_name}' (#{assigned_channel_id})...", 5)

    # 1. Download Video
    downloads_dir = BASE_DIR / "downloads" / f"channel_{assigned_channel_id}"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    log("Step 1/5: Downloading competitor video from YouTube...", 10)
    def dl_hook(msg, p):
        log(f"Step 1/5: {msg}", int(10 + p * 0.18))

    downloaded_file = download_competitor_video(video_url, downloads_dir, progress_callback=dl_hook)
    if stop_check and stop_check():
        log("Process stopped by user after download.", 100, "WARN")
        return {"status": "STOPPED", "step": "download"}

    # 2. Ingest Video
    log(f"Step 2/5: Ingesting video into database: {downloaded_file.name}...", 30)
    info = inspect_video(downloaded_file)
    parent_id = add_video(
        file_path=downloaded_file,
        file_name=downloaded_file.name,
        file_size_mb=info["file_size_mb"],
        duration_seconds=info["duration_seconds"],
        width=info["width"],
        height=info["height"],
        is_short=False,
        channel_id=assigned_channel_id
    )

    tags = []
    if v.get("tags_json"):
        try:
            tags = json.loads(v["tags_json"])
        except Exception:
            tags = []
    if not tags:
        tags = ["shorts", "trending", "moral stories", "viral"]

    update_video_metadata(
        video_id=parent_id,
        title=raw_title,
        title_alts=[raw_title],
        description=f"Original story adapted for {channel_name}\n\n#shorts #trending #viral",
        tags=tags,
        hashtags=["#shorts", "#trending", "#viral"]
    )

    if stop_check and stop_check():
        log("Process stopped by user after ingestion.", 100, "WARN")
        return {"status": "STOPPED", "step": "ingest", "parent_id": parent_id}

    # 3. Viral Intelligence Analysis & Smart Cut Points
    smart_segments = None
    if slice_mode == "smart_viral":
        log("Step 3/5: Running Viral Intelligence (YouTube Heatmap / Most Replayed Peaks & Engagement Analysis)...", 34)
        from viral_analyzer import run_viral_analysis, get_smart_cut_segments
        from db import get_discovery_viral_analysis, save_discovery_viral_analysis

        viral_rep = get_discovery_viral_analysis(discovery_video_id)
        if not viral_rep:
            try:
                viral_rep = run_viral_analysis(video_url)
                save_discovery_viral_analysis(discovery_video_id, viral_rep)
            except Exception as v_err:
                log(f"Viral heatmap analysis note: {v_err}. Slicing standard parts.", 36, "WARN")

        if viral_rep:
            v_score = viral_rep.get("viral_score", 50)
            why_viral = viral_rep.get("why_viral", "")
            peaks_count = len(viral_rep.get("heatmap_peaks", []))
            log(f"🧠 Viral Score: {v_score}/100 | {peaks_count} Most-Replayed Peaks detected! Slicing peak engagement moments...", 37)
            smart_segments = get_smart_cut_segments(viral_rep, num_segments=num_parts)

    # 3. Multi-Part Shorts Slicing
    slice_type_desc = "Smart Viral Heatmap Peaks" if smart_segments else "Sequential Cuts"
    log(f"Step 3/5: Slicing into {len(smart_segments) if smart_segments else (num_parts or 'auto')} vertical Shorts ({slice_type_desc})...", 38)

    def slice_hook(p_idx, total_p, msg):
        pct = int(38 + (p_idx / max(1, total_p)) * 30)
        log(f"Step 3/5: {msg}", pct)

    created_shorts = create_shorts_from_video(
        video_path=downloaded_file,
        num_parts=num_parts,
        add_parts_label=add_parts_label,
        parent_video_id=parent_id,
        progress_callback=slice_hook,
        channel_id=assigned_channel_id,
        smart_segments=smart_segments
    )

    if stop_check and stop_check():
        log("Process stopped by user after slicing.", 100, "WARN")
        return {"status": "STOPPED", "step": "slice", "parent_id": parent_id, "shorts_count": len(created_shorts)}

    # Fetch newly created part IDs for parent_id
    conn = get_connection()
    c = conn.cursor()
    c.execute("""
        SELECT id FROM videos 
        WHERE parent_video_id = ? AND is_short = 1 
        ORDER BY part_number ASC, id ASC
    """, (parent_id,))
    new_part_ids = [r["id"] for r in c.fetchall()]
    conn.close()

    log(f"Successfully created {len(new_part_ids)} vertical Shorts for '{raw_title}'.", 70, "SUCCESS")

    # 4. Scheduling
    log("Step 4/5: Assigning publishing schedule slots...", 72)
    if not time_slots:
        time_slots = ["11:00", "17:00"]
        if target_ch.get("shorts_schedule_times"):
            try:
                time_slots = json.loads(target_ch["shorts_schedule_times"])
            except Exception:
                pass

    assigned_slots = assign_schedule_slots(
        start_date=start_date,
        frequency="daily",
        interval_days=1,
        custom_times=time_slots,
        parent_video_id=parent_id,
        channel_id=assigned_channel_id,
        target_type="SHORTS",
        overwrite_existing=True,
        video_ids=new_part_ids
    )

    log(f"Scheduled {len(assigned_slots)} Short(s) starting from {start_date or 'tomorrow'}!", 80, "SUCCESS")

    if stop_check and stop_check():
        log("Process stopped by user after scheduling.", 100, "WARN")
        return {"status": "STOPPED", "step": "schedule", "parent_id": parent_id, "part_ids": new_part_ids}

    # 5. Studio Upload
    uploaded_count = 0
    if auto_upload:
        log("Step 5/5: Uploading scheduled Shorts to YouTube Studio via Playwright stealth...", 84)
        for idx, pid in enumerate(new_part_ids):
            if stop_check and stop_check():
                log(f"Auto-upload stopped by user. ({uploaded_count}/{len(new_part_ids)} uploaded)", 100, "WARN")
                break
            pct = int(84 + ((idx + 1) / len(new_part_ids)) * 14)
            log(f"Step 5/5: Uploading Part #{idx+1} (ID #{pid}) to YouTube Studio...", pct)
            try:
                res = upload_single_video(pid, headless=headless, channel_id=assigned_channel_id)
                uploaded_count += 1
                log(f"[+] Part #{idx+1} uploaded successfully! ({res.get('status')})", pct, "SUCCESS")
                time.sleep(3.0)
            except Exception as up_err:
                log(f"[!] Upload error on Part #{idx+1}: {up_err}", pct, "ERROR")

    final_msg = f"Reupload pipeline complete for '{raw_title}'! Created {len(new_part_ids)} Shorts, scheduled from {start_date or 'tomorrow'} (Uploaded: {uploaded_count})."
    log(final_msg, 100, "SUCCESS")

    return {
        "status": "SUCCESS",
        "parent_id": parent_id,
        "channel_id": assigned_channel_id,
        "shorts_created": len(new_part_ids),
        "scheduled_count": len(assigned_slots),
        "uploaded_count": uploaded_count,
        "part_ids": new_part_ids,
        "message": final_msg
    }

if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = sys.argv[1]
        print(f"Scanning target: {target}")
        res = extract_channel_metadata(target, max_items=20)
        print(f"Scraped {res['scraped_count']} videos. Top 3 by velocity:")
        for v in res["top_items"][:3]:
            print(f"- [{v['view_velocity']} views/day] {v['title']} ({v['view_count']} views)")
    else:
        top = get_top_discovery_videos(limit=5)
        print("Top discovery videos in DB:", len(top))
