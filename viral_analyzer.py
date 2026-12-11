"""
Viral Intelligence Engine — YoutubeCeo
Analyzes YouTube videos to understand WHY they went viral,
identifies most-rewatched segments (YouTube Heatmap / Most Replayed),
and generates AI-powered smart cut points for maximum-engagement Shorts.

Pipeline:
1. yt-dlp extracts heatmap (Most Replayed), auto-captions, chapters, engagement metrics
2. Heatmap peak detection identifies the most-rewatched segments  
3. Transcript is parsed at peak moments to understand WHAT viewers rewatched
4. Gemini analyzes everything to produce:
   - Viral Score (1-100)
   - Why it went viral (factors, emotional beats)
   - Best segments for Shorts (ranked by engagement potential)
   - SEO insights (winning keywords, title patterns)
   - Smart cut points (optimized start/end times for each Short)
"""

import sys
import os
import re
import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from yt_dlp import YoutubeDL
from config import BASE_DIR


# ============================================================================
# Step 1: Extract raw video intelligence from YouTube via yt-dlp
# ============================================================================

def fetch_video_intelligence(youtube_url: str) -> Dict[str, Any]:
    """
    Extracts comprehensive video intelligence without downloading media:
    - Heatmap (Most Replayed) data points
    - Auto-generated transcript/subtitles
    - Chapters (if available)
    - Engagement metrics (views, likes, comments)
    - Description, tags, categories
    """
    ydl_opts = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "socket_timeout": 20,
        "extractor_args": {"youtube": {"player_client": ["android", "ios", "web"]}},
    }

    print(f"[*] ViralAnalyzer: Fetching intelligence for {youtube_url}...")
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(youtube_url, download=False)

    if not info:
        raise ValueError(f"Could not extract info for: {youtube_url}")

    # Extract heatmap (Most Replayed) — list of {start_time, end_time, value}
    heatmap = info.get("heatmap") or []
    if heatmap:
        print(f"[+] Heatmap (Most Replayed): {len(heatmap)} data points extracted!")
    else:
        print("[-] No heatmap data available (video may need 10K+ views for YouTube to generate it)")

    # Extract chapters
    chapters = info.get("chapters") or []
    if chapters:
        print(f"[+] Chapters: {len(chapters)} found")

    # Extract transcript from auto-captions
    transcript_segments = _extract_transcript(info)
    if transcript_segments:
        print(f"[+] Transcript: {len(transcript_segments)} caption segments extracted")
    else:
        print("[-] No transcript/auto-captions available")

    duration = float(info.get("duration") or 0)
    view_count = int(info.get("view_count") or 0)
    like_count = int(info.get("like_count") or 0)
    comment_count = int(info.get("comment_count") or 0)

    # Calculate engagement rate
    engagement_rate = 0.0
    if view_count > 0:
        engagement_rate = round(((like_count + comment_count) / view_count) * 100, 2)

    # Calculate view velocity (views / days elapsed)
    upload_date = str(info.get("upload_date") or "")
    view_velocity = 0.0
    if view_count > 0:
        if upload_date and len(upload_date) == 8:
            try:
                pub_date = datetime.strptime(upload_date, "%Y%m%d")
                delta_days = (datetime.now() - pub_date).total_seconds() / 86400.0
                view_velocity = round(float(view_count) / max(delta_days, 0.1), 1)
            except Exception:
                view_velocity = float(view_count)
        else:
            view_velocity = float(view_count)

    intelligence = {
        "youtube_id": info.get("id"),
        "title": info.get("title") or "",
        "duration": duration,
        "view_count": view_count,
        "like_count": like_count,
        "comment_count": comment_count,
        "engagement_rate": engagement_rate,
        "view_velocity": view_velocity,
        "description": (info.get("description") or "")[:2000],
        "tags": info.get("tags") or [],
        "categories": info.get("categories") or [],
        "heatmap": heatmap,
        "chapters": chapters,
        "transcript_segments": transcript_segments,
        "upload_date": upload_date,
        "channel": info.get("channel") or info.get("uploader") or "",
        "channel_follower_count": int(info.get("channel_follower_count") or 0),
    }

    print(f"[+] Intelligence gathered: {view_count:,} views, {like_count:,} likes, "
          f"{comment_count:,} comments, {engagement_rate}% engagement, "
          f"{duration:.0f}s duration")

    return intelligence


def _extract_transcript(info: dict) -> List[Dict[str, Any]]:
    """
    Extracts timestamped transcript from auto-captions or manual subtitles.
    Tries json3 format first (richest), then vtt.
    Returns list of {start_sec, end_sec, text} dicts.
    """
    # Check subtitles (manual) and automatic_captions
    all_subs = {}
    for key in ("subtitles", "automatic_captions"):
        subs = info.get(key) or {}
        for lang, formats in subs.items():
            if lang not in all_subs:
                all_subs[lang] = formats

    # Priority: English manual > English auto > Hindi > any
    preferred_langs = ["en", "en-US", "en-GB", "hi", "en-orig"]
    selected_url = None
    selected_ext = None

    for lang in preferred_langs:
        if lang in all_subs:
            for fmt in all_subs[lang]:
                ext = fmt.get("ext", "")
                if ext == "json3":
                    selected_url = fmt.get("url")
                    selected_ext = "json3"
                    break
                elif ext in ("vtt", "srv1") and not selected_url:
                    selected_url = fmt.get("url")
                    selected_ext = ext
            if selected_url:
                break

    # Fallback: try any language
    if not selected_url:
        for lang, formats in all_subs.items():
            for fmt in formats:
                ext = fmt.get("ext", "")
                if ext == "json3":
                    selected_url = fmt.get("url")
                    selected_ext = "json3"
                    break
                elif ext in ("vtt", "srv1") and not selected_url:
                    selected_url = fmt.get("url")
                    selected_ext = ext
            if selected_url:
                break

    if not selected_url:
        return []

    try:
        req = urllib.request.Request(selected_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            content = resp.read().decode("utf-8", errors="replace")

        if selected_ext == "json3":
            return _parse_json3_captions(content)
        elif selected_ext == "vtt":
            return _parse_vtt_captions(content)
        else:
            return _parse_vtt_captions(content)
    except Exception as e:
        print(f"[-] Transcript download failed: {e}")
        return []


def _parse_json3_captions(json_str: str) -> List[Dict[str, Any]]:
    """Parse YouTube's json3 caption format into timestamped segments."""
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError:
        return []

    events = data.get("events", [])
    segments = []
    for event in events:
        if "segs" not in event:
            continue
        start_ms = event.get("tStartMs", 0)
        dur_ms = event.get("dDurationMs", 0)
        text = "".join(seg.get("utf8", "") for seg in event["segs"]).strip()
        text = text.replace("\n", " ").strip()
        if text:
            segments.append({
                "start_sec": round(start_ms / 1000.0, 2),
                "end_sec": round((start_ms + dur_ms) / 1000.0, 2),
                "text": text,
            })
    return segments


def _parse_vtt_captions(vtt_str: str) -> List[Dict[str, Any]]:
    """Parse WebVTT subtitles into timestamped segments."""
    segments = []
    pattern = re.compile(
        r"(\d{2}:\d{2}:\d{2}\.\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2}\.\d{3})"
    )
    lines = vtt_str.split("\n")
    i = 0
    while i < len(lines):
        m = pattern.search(lines[i])
        if m:
            start_str, end_str = m.group(1), m.group(2)
            start_sec = _vtt_ts_to_sec(start_str)
            end_sec = _vtt_ts_to_sec(end_str)
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip():
                line = re.sub(r"<[^>]+>", "", lines[i]).strip()
                if line:
                    text_lines.append(line)
                i += 1
            text = " ".join(text_lines)
            if text:
                segments.append({
                    "start_sec": round(start_sec, 2),
                    "end_sec": round(end_sec, 2),
                    "text": text,
                })
        else:
            i += 1
    return segments


def _vtt_ts_to_sec(ts: str) -> float:
    """Convert HH:MM:SS.mmm to seconds."""
    parts = ts.split(":")
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except (ValueError, IndexError):
        return 0.0


# ============================================================================
# Step 2: Heatmap Analysis — Find engagement peaks
# ============================================================================

def identify_heatmap_peaks(
    heatmap: List[Dict], 
    duration: float,
    min_peak_sec: float = 20.0,
    threshold_multiplier: float = 1.15
) -> List[Dict[str, Any]]:
    """
    Analyzes heatmap (Most Replayed) data to identify peak engagement segments.
    
    Heatmap format: [{start_time, end_time, value}, ...]
    value ranges from 0.0 to 1.0 (relative engagement intensity)
    
    Returns ranked list of peak segments with their average intensity.
    """
    if not heatmap or len(heatmap) < 5:
        return []

    values = [h.get("value", 0) for h in heatmap]
    avg_val = sum(values) / len(values)
    threshold = avg_val * threshold_multiplier

    # Find contiguous segments above threshold
    peaks = []
    current_peak = None

    for h in heatmap:
        val = h.get("value", 0)
        if val > threshold:
            if current_peak is None:
                current_peak = {
                    "start_sec": h["start_time"],
                    "end_sec": h["end_time"],
                    "max_value": val,
                    "sum_value": val,
                    "count": 1,
                }
            else:
                current_peak["end_sec"] = h["end_time"]
                current_peak["max_value"] = max(current_peak["max_value"], val)
                current_peak["sum_value"] += val
                current_peak["count"] += 1
        else:
            if current_peak:
                seg_dur = current_peak["end_sec"] - current_peak["start_sec"]
                if seg_dur >= min_peak_sec:
                    current_peak["duration_sec"] = round(seg_dur, 1)
                    current_peak["avg_value"] = round(
                        current_peak["sum_value"] / current_peak["count"], 4
                    )
                    current_peak["intensity_pct"] = round(
                        current_peak["max_value"] * 100, 1
                    )
                    del current_peak["sum_value"]
                    del current_peak["count"]
                    peaks.append(current_peak)
                current_peak = None

    # Handle last peak
    if current_peak:
        seg_dur = current_peak["end_sec"] - current_peak["start_sec"]
        if seg_dur >= min_peak_sec:
            current_peak["duration_sec"] = round(seg_dur, 1)
            current_peak["avg_value"] = round(
                current_peak["sum_value"] / current_peak["count"], 4
            )
            current_peak["intensity_pct"] = round(
                current_peak["max_value"] * 100, 1
            )
            del current_peak["sum_value"]
            del current_peak["count"]
            peaks.append(current_peak)

    # Rank by engagement intensity (max_value * avg_value)
    for p in peaks:
        p["virality_rank_score"] = round(p["max_value"] * p["avg_value"] * 100, 2)

    peaks.sort(key=lambda p: p["virality_rank_score"], reverse=True)

    # Assign rank
    for rank, p in enumerate(peaks, 1):
        p["rank"] = rank

    return peaks


def get_transcript_at_timerange(
    transcript: List[Dict], 
    start_sec: float, 
    end_sec: float
) -> str:
    """Extract transcript text that falls within a time range."""
    texts = []
    for seg in transcript:
        if seg["end_sec"] > start_sec and seg["start_sec"] < end_sec:
            texts.append(seg["text"])
    return " ".join(texts)[:500]


def build_heatmap_summary(heatmap: List[Dict], duration: float) -> Dict[str, Any]:
    """
    Builds a statistical summary of the heatmap for display in the UI.
    Returns normalized 50-bar histogram for visualization.
    """
    if not heatmap or duration <= 0:
        return {"bars": [], "stats": {}}

    # Build 50-bar histogram
    num_bars = 50
    bar_width = duration / num_bars
    bars = []

    for i in range(num_bars):
        bar_start = i * bar_width
        bar_end = bar_start + bar_width
        values_in_bar = [
            h["value"]
            for h in heatmap
            if h["start_time"] < bar_end and h.get("end_time", h["start_time"]) > bar_start
        ]
        avg = sum(values_in_bar) / len(values_in_bar) if values_in_bar else 0
        bars.append({
            "index": i,
            "start_sec": round(bar_start, 1),
            "end_sec": round(bar_end, 1),
            "value": round(avg, 4),
        })

    # Normalize bars to 0-100 scale
    max_bar = max((b["value"] for b in bars), default=1) or 1
    for b in bars:
        b["pct"] = round((b["value"] / max_bar) * 100, 1)

    all_vals = [h.get("value", 0) for h in heatmap]

    return {
        "bars": bars,
        "stats": {
            "min_engagement": round(min(all_vals) * 100, 1),
            "max_engagement": round(max(all_vals) * 100, 1),
            "avg_engagement": round((sum(all_vals) / len(all_vals)) * 100, 1),
            "total_data_points": len(heatmap),
        },
    }


# ============================================================================
# Step 3: Objective Viral Scoring & Gemini Analysis
# ============================================================================

def calculate_objective_viral_score(
    view_count: int,
    view_velocity: float = 0.0,
    engagement_rate: float = 0.0,
    has_heatmap: bool = False,
    peaks_count: int = 0
) -> int:
    """
    Computes a deterministic, mathematically grounded Virality Score (1-100)
    derived directly from hard telemetry signals (views, velocity, engagement rate,
    heatmap peaks). Guarantees stable scoring that never fluctuates randomly.
    """
    score = 0.0

    # 1. View Velocity component (Max 35 pts)
    vel = float(view_velocity or 0)
    if vel >= 100_000:
        score += 35
    elif vel >= 50_000:
        score += 30 + (vel - 50_000) / 50_000 * 5
    elif vel >= 10_000:
        score += 22 + (vel - 10_000) / 40_000 * 8
    elif vel >= 2_000:
        score += 15 + (vel - 2_000) / 8_000 * 7
    elif vel > 0:
        score += 10 + (vel / 2_000) * 5
    else:
        if view_count >= 100_000:
            score += 30
        elif view_count >= 20_000:
            score += 20
        else:
            score += 10

    # 2. Total Views component (Max 25 pts)
    vc = int(view_count or 0)
    if vc >= 1_000_000:
        score += 25
    elif vc >= 200_000:
        score += 20 + (vc - 200_000) / 800_000 * 5
    elif vc >= 50_000:
        score += 14 + (vc - 50_000) / 150_000 * 6
    elif vc >= 10_000:
        score += 8 + (vc - 10_000) / 40_000 * 6
    else:
        score += max(3, (vc / 10_000) * 8)

    # 3. Engagement Rate component (Max 25 pts)
    eng = float(engagement_rate or 0)
    if eng >= 5.0:
        score += 25
    elif eng >= 3.0:
        score += 20 + (eng - 3.0) / 2.0 * 5
    elif eng >= 1.0:
        score += 14 + (eng - 1.0) / 2.0 * 6
    elif eng >= 0.2:
        score += 8 + (eng - 0.2) / 0.8 * 6
    else:
        score += max(2, eng * 40)

    # 4. Audience Retention / Heatmap Replay component (Max 15 pts)
    if has_heatmap and peaks_count > 0:
        score += min(15, 8 + peaks_count * 2)
    elif peaks_count > 0:
        score += min(12, 6 + peaks_count * 1.5)
    else:
        score += 6

    final_score = int(round(min(99, max(15, score))))
    return final_score


def analyze_virality_with_gemini(intelligence: Dict) -> Dict[str, Any]:
    """
    Uses Gemini to analyze WHY a video went viral and identify the best
    segments for creating Shorts.
    
    Returns structured viral report with scores, factors, and smart cut points.
    """
    api_key = os.getenv("GEMINI_API_KEY", "")
    if not api_key:
        return _build_heuristic_report(intelligence)

    from google import genai
    client = genai.Client(api_key=api_key)

    # Build context about heatmap peaks
    peaks = identify_heatmap_peaks(intelligence.get("heatmap", []), intelligence.get("duration", 0))
    transcript = intelligence.get("transcript_segments", [])

    heatmap_context = ""
    if peaks:
        heatmap_context = "\n\nMOST REPLAYED PEAKS (viewers rewatched these segments the most):\n"
        for p in peaks[:10]:
            ts_at_peak = get_transcript_at_timerange(transcript, p["start_sec"], p["end_sec"])
            heatmap_context += (
                f"  Peak #{p['rank']}: {p['start_sec']:.0f}s - {p['end_sec']:.0f}s "
                f"(intensity: {p['intensity_pct']}%, duration: {p['duration_sec']:.0f}s)\n"
            )
            if ts_at_peak:
                heatmap_context += f"    Dialogue: \"{ts_at_peak[:200]}\"\n"
    else:
        heatmap_context = "\n\nNo heatmap data available. Analyze based on title, description, and tags.\n"

    chapters_context = ""
    if intelligence.get("chapters"):
        chapters_context = "\n\nCHAPTERS:\n"
        for ch in intelligence["chapters"]:
            chapters_context += f"  [{ch.get('start_time', 0):.0f}s] {ch.get('title', '')}\n"

    transcript_context = ""
    if transcript:
        full_text = " ".join([s["text"] for s in transcript[:100]])[:1500]
        transcript_context = f"\n\nTRANSCRIPT (first portion):\n{full_text}\n"

    duration = intelligence.get("duration", 0)
    max_smart_segments = min(15, max(3, int(duration / 30))) if duration > 0 else 5

    prompt = f"""You are a YouTube viral video strategist and analytics expert.
Analyze this competitor video and explain WHY it went viral and identify the BEST segments for creating Short-form clips.

=== VIDEO DATA ===
Title: {intelligence.get('title', 'Unknown')}
Duration: {duration:.0f} seconds ({duration/60:.1f} minutes)
Views: {intelligence.get('view_count', 0):,}
Likes: {intelligence.get('like_count', 0):,}
Comments: {intelligence.get('comment_count', 0):,}
Engagement Rate: {intelligence.get('engagement_rate', 0):.2f}%
Channel: {intelligence.get('channel', 'Unknown')} ({intelligence.get('channel_follower_count', 0):,} subscribers)
Upload Date: {intelligence.get('upload_date', 'Unknown')}
Tags: {', '.join((intelligence.get('tags') or [])[:20])}
Categories: {', '.join(intelligence.get('categories') or [])}
Description (first 800 chars): {intelligence.get('description', '')[:800]}
{heatmap_context}
{chapters_context}
{transcript_context}

=== INSTRUCTIONS ===
Return a JSON object with this EXACT structure:
{{
  "viral_score": <integer 1-100>,
  "why_viral": "<2-3 sentence explanation of the primary reasons this video went viral>",
  "viral_factors": [
    "<factor 1: e.g. 'Emotional storytelling that hooks viewers'>",
    "<factor 2>",
    "<factor 3>"
  ],
  "content_type": "<e.g. 'Animated Kids Story', 'Tutorial', 'Compilation', etc.>",
  "emotional_arc": "<1-2 sentence description of the emotional journey>",
  "peak_moments": [
    {{
      "start_sec": <int>,
      "end_sec": <int>,
      "timestamp_sec": <int>,
      "emotion": "<e.g. 'suspense', 'joy', 'shock', 'sadness', 'curiosity', 'awe'>",
      "description": "<what happens at this moment that drives rewatches>",
      "intensity": <int 1-10>
    }}
  ],
  "best_short_segments": [
    {{
      "start_sec": <int>,
      "end_sec": <int>,
      "reason": "<why this 30-35s segment would make a great standalone Short>",
      "suggested_hook": "<punchy viral hook text for this Short>",
      "engagement_score": <1-100>
    }}
  ],
  "seo_insights": {{
    "winning_keywords": ["keyword1", "keyword2"],
    "title_patterns": ["<pattern this title uses that drives clicks>"],
    "thumbnail_elements": ["<visual element that likely drives CTR>"]
  }},
  "replication_strategy": "<How to create similar content that captures the same viral energy>"
}}

RULES:
- best_short_segments: Each must be 30-35 seconds. Rank by engagement potential (most viral first).
  Return {max_smart_segments} segments. Use heatmap peaks data to pick the most rewatched segments.
  If no heatmap data, use your analysis of the content structure to identify the best moments.
- suggested_hook: Must be punchy, 6-12 words, designed for mobile Shorts viewers.
- peak_moments: Focus on emotional beats that drive rewatches (max 8).
- Be specific and actionable, not generic."""

    result = None
    for model_name in ["gemini-3.1-flash-lite", "gemini-flash-lite-latest", "gemini-3.5-flash", "gemini-3.8-flash"]:
        try:
            from google.genai import types
            config = types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.0,
                seed=42,
            )
            res = client.models.generate_content(
                model=model_name,
                contents=[prompt],
                config=config,
            )
            raw = res.text.strip()
            if "```json" in raw:
                raw = raw.split("```json")[1].split("```")[0].strip()
            elif "```" in raw:
                raw = raw.split("```")[1].split("```")[0].strip()
            result = json.loads(raw)
            print(f"[+] Gemini viral analysis complete (model: {model_name})")
            break
        except Exception as e:
            print(f"[!] Gemini model {model_name} error: {e}")

    if not result:
        print("[!] All Gemini models failed, using heuristic analysis")
        return _build_heuristic_report(intelligence)

    # Validate and clean segments
    duration = intelligence.get("duration", 0)
    clean_segments = []
    for seg in result.get("best_short_segments", []):
        start = int(seg.get("start_sec", 0))
        end = int(seg.get("end_sec", start + 35))
        if end > duration:
            end = int(duration)
        if start < 0:
            start = 0
        if end - start < 15:
            continue
        if end - start > 60:
            end = start + 35
        clean_segments.append({
            "start_sec": start,
            "end_sec": end,
            "duration_sec": end - start,
            "reason": seg.get("reason", ""),
            "suggested_hook": seg.get("suggested_hook", ""),
            "engagement_score": min(100, max(1, int(seg.get("engagement_score", 50)))),
        })
    result["best_short_segments"] = clean_segments

    return result


def _build_heuristic_report(intelligence: Dict) -> Dict[str, Any]:
    """
    Fallback heuristic analysis when Gemini is unavailable.
    Uses heatmap peaks and basic metrics to create a report.
    """
    peaks = identify_heatmap_peaks(
        intelligence.get("heatmap", []), intelligence.get("duration", 0)
    )
    view_count = intelligence.get("view_count", 0)
    like_count = intelligence.get("like_count", 0)
    duration = intelligence.get("duration", 0)

    # Calculate viral score heuristically
    score = 50
    if view_count > 1_000_000:
        score += 25
    elif view_count > 100_000:
        score += 15
    elif view_count > 10_000:
        score += 5
    engagement = intelligence.get("engagement_rate", 0)
    if engagement > 5:
        score += 15
    elif engagement > 2:
        score += 8
    if peaks:
        score += min(10, len(peaks) * 2)
    score = min(100, score)

    # Build smart segments from heatmap peaks
    segments = []
    for peak in peaks[:10]:
        mid = (peak["start_sec"] + peak["end_sec"]) / 2
        start = max(0, int(mid - 17))
        end = min(int(duration), start + 35)
        if end - start < 15:
            continue
        segments.append({
            "start_sec": start,
            "end_sec": end,
            "duration_sec": end - start,
            "reason": f"Peak engagement zone (intensity: {peak['intensity_pct']}%)",
            "suggested_hook": "Wait for the twist!",
            "engagement_score": int(peak["intensity_pct"]),
        })

    # If no peaks, fall back to sequential segments
    if not segments and duration > 30:
        step = max(30, int(duration / 10))
        for s in range(0, int(duration) - 15, step):
            segments.append({
                "start_sec": s,
                "end_sec": min(int(duration), s + 35),
                "duration_sec": min(35, int(duration) - s),
                "reason": "Sequential segment (no heatmap data)",
                "suggested_hook": "Watch till the end!",
                "engagement_score": 50,
            })
            if len(segments) >= 10:
                break

    return {
        "viral_score": score,
        "why_viral": f"Video accumulated {view_count:,} views with {engagement:.1f}% engagement rate. "
                     f"{'Strong rewatch patterns detected in heatmap.' if peaks else 'Content resonated with audience.'}",
        "viral_factors": [
            f"High view count ({view_count:,})",
            f"{'Strong Most Replayed peaks' if peaks else 'Broad audience appeal'}",
            f"Engagement rate: {engagement:.1f}%",
        ],
        "content_type": "Video",
        "emotional_arc": "Unable to determine without AI analysis",
        "peak_moments": [],
        "best_short_segments": segments,
        "seo_insights": {
            "winning_keywords": intelligence.get("tags", [])[:10],
            "title_patterns": [intelligence.get("title", "")],
            "thumbnail_elements": [],
        },
        "replication_strategy": "Analyze the content manually for best replication approach.",
    }


# ============================================================================
# Step 4: Full viral analysis pipeline
# ============================================================================

def run_viral_analysis(
    youtube_url: str,
    progress_callback: Optional[callable] = None
) -> Dict[str, Any]:
    """
    Full pipeline: Fetch intelligence → Analyze heatmap → Gemini analysis → Report.
    Returns the complete viral report with heatmap visualization data.
    """
    def log(msg, pct=0):
        print(f"[ViralAnalyzer] {msg}")
        if progress_callback:
            progress_callback(msg, pct)

    log("Fetching video intelligence from YouTube...", 10)
    intelligence = fetch_video_intelligence(youtube_url)

    log("Analyzing engagement heatmap peaks...", 40)
    peaks = identify_heatmap_peaks(
        intelligence.get("heatmap", []),
        intelligence.get("duration", 0),
    )

    log("Building heatmap visualization...", 50)
    heatmap_viz = build_heatmap_summary(
        intelligence.get("heatmap", []),
        intelligence.get("duration", 0),
    )

    log("Running Gemini viral intelligence analysis...", 60)
    gemini_report = analyze_virality_with_gemini(intelligence)

    log("Compiling final report...", 90)

    # Normalize best_short_segments
    raw_segments = gemini_report.get("best_short_segments", [])
    # Sort chronologically for natural video flow (Part 1, Part 2, ...)
    raw_segments.sort(key=lambda s: s.get("start_sec", 0))
    for idx, seg in enumerate(raw_segments, 1):
        seg["part_number"] = idx
        hook = seg.get("suggested_hook") or seg.get("mobile_hook") or "Watch what happens next!"
        seg["suggested_hook"] = hook
        seg["mobile_hook"] = hook

    # Normalize peak_moments and rewatch_peaks
    raw_peak_moments = gemini_report.get("peak_moments", [])
    normalized_peak_moments = []
    for p in raw_peak_moments:
        item = dict(p)
        ts = item.get("timestamp_sec", 0)
        if "start_sec" not in item:
            item["start_sec"] = max(0, int(ts - 15))
        if "end_sec" not in item:
            item["end_sec"] = int(ts + 20)
        if "intensity_score" not in item:
            item["intensity_score"] = int(item.get("intensity", 8) * 10)
        normalized_peak_moments.append(item)

    normalized_rewatch_peaks = []
    source_peaks = peaks if peaks else normalized_peak_moments
    for p in source_peaks:
        item = dict(p)
        if "start_sec" not in item:
            ts = item.get("timestamp_sec", 0)
            item["start_sec"] = max(0, int(ts - 15))
        if "end_sec" not in item:
            ts = item.get("timestamp_sec", item.get("start_sec", 0) + 15)
            item["end_sec"] = int(ts + 20)
        if "intensity_score" not in item:
            if "intensity" in item:
                item["intensity_score"] = int(item["intensity"] * 10)
            elif "peak_value" in item:
                item["intensity_score"] = int(item["peak_value"] * 100)
            elif "virality_rank_score" in item:
                item["intensity_score"] = int(item["virality_rank_score"])
            else:
                item["intensity_score"] = 80
        normalized_rewatch_peaks.append(item)

    report = {
        "youtube_id": intelligence.get("youtube_id"),
        "title": intelligence.get("title"),
        "duration": intelligence.get("duration"),
        "view_count": intelligence.get("view_count"),
        "like_count": intelligence.get("like_count"),
        "comment_count": intelligence.get("comment_count"),
        "engagement_rate": intelligence.get("engagement_rate"),
        "channel": intelligence.get("channel"),
        "upload_date": intelligence.get("upload_date"),
        # Viral analysis (Deterministic objective score grounded in hard telemetry)
        "viral_score": calculate_objective_viral_score(
            view_count=intelligence.get("view_count", 0),
            view_velocity=intelligence.get("view_velocity", 0),
            engagement_rate=intelligence.get("engagement_rate", 0),
            has_heatmap=len(intelligence.get("heatmap", [])) > 0,
            peaks_count=len(normalized_rewatch_peaks)
        ),
        "why_viral": gemini_report.get("why_viral", ""),
        "viral_factors": gemini_report.get("viral_factors", []),
        "content_type": gemini_report.get("content_type", ""),
        "emotional_arc": gemini_report.get("emotional_arc", ""),
        "peak_moments": normalized_peak_moments,
        "rewatch_peaks": normalized_rewatch_peaks,
        "best_short_segments": raw_segments,
        "seo_insights": gemini_report.get("seo_insights", {}),
        "replication_strategy": gemini_report.get("replication_strategy", ""),
        # Heatmap
        "heatmap_peaks": peaks,
        "heatmap_summary": heatmap_viz,
        "heatmap_viz": heatmap_viz,
        "has_heatmap": len(intelligence.get("heatmap", [])) > 0,
        "has_transcript": len(intelligence.get("transcript_segments", [])) > 0,
        # Metadata
        "analyzed_at": datetime.now().isoformat(),
    }

    log(f"Viral analysis complete! Score: {report['viral_score']}/100, "
        f"{len(report['best_short_segments'])} smart segments identified.", 100)

    return report


def refresh_viral_report_telemetry(cached_report: Dict, youtube_url: str) -> Dict:
    """
    Smart Telemetry Sync: Re-fetches current live YouTube telemetry (views, likes,
    comments, velocity, and heatmap curve) and updates the cached report without
    wiping out the established qualitative intelligence (reasons, emotional arc,
    and smart cut points).
    """
    new_intel = fetch_video_intelligence(youtube_url)

    cached_report["view_count"] = new_intel.get("view_count", cached_report.get("view_count", 0))
    cached_report["like_count"] = new_intel.get("like_count", cached_report.get("like_count", 0))
    cached_report["comment_count"] = new_intel.get("comment_count", cached_report.get("comment_count", 0))
    cached_report["engagement_rate"] = new_intel.get("engagement_rate", cached_report.get("engagement_rate", 0))
    if new_intel.get("channel"):
        cached_report["channel"] = new_intel["channel"]

    new_heatmap = new_intel.get("heatmap", [])
    if new_heatmap and not cached_report.get("has_heatmap"):
        cached_report["has_heatmap"] = True
        peaks = identify_heatmap_peaks(new_heatmap, cached_report.get("duration", 0))
        if peaks:
            cached_report["heatmap_peaks"] = peaks
            cached_report["rewatch_peaks"] = peaks
        viz = build_heatmap_summary(new_heatmap, cached_report.get("duration", 0))
        cached_report["heatmap_summary"] = viz
        cached_report["heatmap_viz"] = viz

    peaks_count = len(cached_report.get("rewatch_peaks", []))
    view_vel = new_intel.get("view_velocity", 0)
    cached_report["viral_score"] = calculate_objective_viral_score(
        view_count=cached_report.get("view_count", 0),
        view_velocity=view_vel,
        engagement_rate=cached_report.get("engagement_rate", 0),
        has_heatmap=cached_report.get("has_heatmap", False),
        peaks_count=peaks_count
    )

    cached_report["analyzed_at"] = datetime.now().isoformat()
    return cached_report


def get_smart_cut_segments(
    report: Dict,
    num_segments: int = 0,
    segment_duration: int = 35
) -> List[Dict]:
    """
    Extracts the best cut points from a viral report for smart slicing.
    Returns segments sorted by engagement score (most viral first).
    
    If num_segments is 0 or not specified, returns all available segments.
    """
    segments = report.get("best_short_segments", [])
    if not segments:
        return []

    # Sort by engagement score descending
    segments.sort(key=lambda s: s.get("engagement_score", 0), reverse=True)

    if num_segments > 0:
        segments = segments[:num_segments]

    # Re-sort chronologically for sequential viewing (Part 1, Part 2...)
    segments.sort(key=lambda s: s.get("start_sec", 0))

    # Assign part numbers and hooks
    for idx, seg in enumerate(segments, 1):
        seg["part_number"] = idx
        hook = seg.get("suggested_hook") or seg.get("mobile_hook") or "Watch what happens next!"
        seg["suggested_hook"] = hook
        seg["mobile_hook"] = hook

    return segments


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        url = sys.argv[1]
        report = run_viral_analysis(url)
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print("Usage: python viral_analyzer.py <youtube_url>")
