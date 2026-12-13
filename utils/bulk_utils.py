import io
import json
import os
import re
import zipfile
from datetime import datetime, timedelta

from utils.video_utils import detect_aspect_ratio

SUPPORTED_VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".mkv")


def extract_videos_from_zip(zip_bytes, extract_dir):
    """
    Extracts supported video files from a ZIP archive into extract_dir.

    Skips directories, hidden files, and macOS __MACOSX metadata entries,
    and sanitizes filenames to prevent path traversal.
    """
    os.makedirs(extract_dir, exist_ok=True)
    extracted_items = []
    used_names = set()

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as archive:
        members = sorted(archive.infolist(), key=lambda info: info.filename.lower())

        for member in members:
            if member.is_dir():
                continue

            normalized_name = member.filename.replace("\\", "/")
            if normalized_name.startswith("__MACOSX/") or "/__MACOSX/" in normalized_name:
                continue

            base_name = os.path.basename(normalized_name)
            if not base_name or base_name.startswith("."):
                continue

            ext = os.path.splitext(base_name)[1].lower()
            if ext not in SUPPORTED_VIDEO_EXTENSIONS:
                continue

            # Deduplicate filenames if nested folders in the ZIP share a basename
            target_name = base_name
            stem, suffix = os.path.splitext(base_name)
            counter = 1
            while target_name.lower() in used_names:
                target_name = f"{stem}_{counter}{suffix}"
                counter += 1
            used_names.add(target_name.lower())

            target_path = os.path.join(extract_dir, target_name)
            with archive.open(member) as src, open(target_path, "wb") as dst:
                dst.write(src.read())

            video_info = None
            detect_error = None
            try:
                video_info = detect_aspect_ratio(target_path)
            except Exception as err:
                detect_error = str(err)

            extracted_items.append({
                "index": len(extracted_items),
                "filename": target_name,
                "video_path": target_path,
                "video_info": video_info,
                "error": detect_error,
                "metadata": None,
                "ai_thumbnail_path": None,
                "thumbnail_choice": "Use AI Thumbnail",
                "status": "extracted" if video_info else "error",
                "video_id": None,
                "url": None,
            })

    return extracted_items


def compute_schedule_slots(start_date, start_time, count, timezone_offset="+05:30"):
    """
    Generates sequential daily schedule slots starting at start_date/start_time.
    Video 0 -> start_date, Video 1 -> start_date + 1 day, etc.
    """
    base_dt = datetime.combine(start_date, start_time)
    slots = []
    for day_offset in range(count):
        scheduled_dt = base_dt + timedelta(days=day_offset)
        slots.append({
            "day_offset": day_offset,
            "scheduled_dt": scheduled_dt,
            "publish_at": scheduled_dt.isoformat() + timezone_offset,
            "display": scheduled_dt.strftime("%d %B %Y, %I:%M %p"),
        })
    return slots


def parse_gemini_metadata(raw_text):
    """
    Parses JSON metadata returned by Gemini, stripping markdown code fences if present.
    """
    cleaned = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    data = json.loads(cleaned)
    return {
        "title": str(data.get("title", "")).strip(),
        "description": str(data.get("description", "")).strip(),
        "tags": [str(tag).strip() for tag in data.get("tags", []) if str(tag).strip()],
    }


def build_upload_record(title, video_id, privacy_status, scheduled_display=None):
    """
    Creates a standardized upload history record for upload_history.json.
    """
    record = {
        "title": title,
        "date": datetime.now().strftime("%d %B %Y, %I:%M %p"),
        "status": "Scheduled" if scheduled_display else "Uploaded",
        "visibility": privacy_status,
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
    }
    if scheduled_display:
        record["scheduled_for"] = scheduled_display
    return record
