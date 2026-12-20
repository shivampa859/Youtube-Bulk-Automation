
import io
import json
import os
import re
import unicodedata
import zipfile

from datetime import datetime, timedelta

from utils.video_utils import detect_aspect_ratio


SUPPORTED_VIDEO_EXTENSIONS = (
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
)


def create_safe_filename(filename, index, used_names):
    """
    Creates an ASCII-only filename for internal video processing.

    Original filenames are retained separately for display.
    """

    stem, extension = os.path.splitext(filename)

    # Convert Unicode characters into their closest ASCII equivalent.
    normalized_stem = unicodedata.normalize("NFKD", stem)

    ascii_stem = (
        normalized_stem
        .encode("ascii", "ignore")
        .decode("ascii")
    )

    # Keep only safe filename characters.
    safe_stem = re.sub(
        r"[^a-zA-Z0-9_-]+",
        "_",
        ascii_stem
    )

    safe_stem = safe_stem.strip("_-")

    if not safe_stem:
        safe_stem = f"video_{index + 1}"

    safe_name = f"{safe_stem}{extension.lower()}"

    # Prevent duplicate filenames.
    base_stem, ext = os.path.splitext(safe_name)

    counter = 1

    while safe_name.lower() in used_names:

        safe_name = (
            f"{base_stem}_{counter}{ext}"
        )

        counter += 1

    used_names.add(safe_name.lower())

    return safe_name


def extract_videos_from_zip(zip_bytes, extract_dir):
    """
    Extracts supported video files from a ZIP archive.

    Original filenames are retained for the UI.
    Internal filenames are converted to ASCII for
    compatibility with video-processing libraries.
    """

    os.makedirs(
        extract_dir,
        exist_ok=True
    )

    extracted_items = []
    used_names = set()

    with zipfile.ZipFile(
        io.BytesIO(zip_bytes),
        "r"
    ) as archive:

        members = sorted(
            archive.infolist(),
            key=lambda info: info.filename.lower()
        )

        for member in members:

            if member.is_dir():
                continue

            normalized_name = (
                member.filename.replace("\\", "/")
            )

            # Skip macOS metadata.
            if (
                normalized_name.startswith("__MACOSX/")
                or "/__MACOSX/" in normalized_name
            ):
                continue

            original_filename = os.path.basename(
                normalized_name
            )

            if not original_filename:
                continue

            if original_filename.startswith("."):
                continue

            extension = os.path.splitext(
                original_filename
            )[1].lower()

            if extension not in SUPPORTED_VIDEO_EXTENSIONS:
                continue

            # Generate a safe internal filename.
            safe_filename = create_safe_filename(
                original_filename,
                len(extracted_items),
                used_names
            )

            video_path = os.path.join(
                extract_dir,
                safe_filename
            )

            # Extract video.
            with archive.open(member) as src:

                with open(video_path, "wb") as dst:

                    while True:

                        chunk = src.read(1024 * 1024)

                        if not chunk:
                            break

                        dst.write(chunk)

            # Detect video dimensions.
            video_info = None
            detect_error = None

            try:

                video_info = detect_aspect_ratio(
                    video_path
                )

            except Exception as err:

                detect_error = str(err)

            # Store original filename for display.
            extracted_items.append({

                "index": len(extracted_items),

                "filename": original_filename,

                "stored_filename": safe_filename,

                "video_path": video_path,

                "video_info": video_info,

                "error": detect_error,

                "metadata": None,

                "ai_thumbnail_path": None,

                "thumbnail_choice": "Use AI Thumbnail",

                "status": (
                    "extracted"
                    if video_info
                    else "error"
                ),

                "video_id": None,

                "url": None,

            })

    return extracted_items


def compute_schedule_slots(
    start_date,
    start_time,
    count,
    timezone_offset="+05:30"
):
    """
    Generates sequential daily schedule slots.

    Video 0 -> start date.
    Video 1 -> start date + 1 day.
    """

    base_dt = datetime.combine(
        start_date,
        start_time
    )

    slots = []

    for day_offset in range(count):

        scheduled_dt = (
            base_dt + timedelta(days=day_offset)
        )

        slots.append({

            "day_offset": day_offset,

            "scheduled_dt": scheduled_dt,

            "publish_at": (
                scheduled_dt.isoformat()
                + timezone_offset
            ),

            "display": scheduled_dt.strftime(
                "%d %B %Y, %I:%M %p"
            ),

        })

    return slots


def parse_gemini_metadata(raw_text):
    """
    Parses JSON metadata returned by Gemini.

    Removes Markdown code fences when present.
    """

    cleaned = raw_text.strip()

    fence_match = re.match(
        r"^```(?:json)?\s*(.*?)\s*```$",
        cleaned,
        re.DOTALL | re.IGNORECASE
    )

    if fence_match:

        cleaned = fence_match.group(1).strip()

    data = json.loads(cleaned)

    return {

        "title": str(
            data.get("title", "")
        ).strip(),

        "description": str(
            data.get("description", "")
        ).strip(),

        "tags": [
            str(tag).strip()
            for tag in data.get("tags", [])
            if str(tag).strip()
        ],

    }


def build_upload_record(
    title,
    video_id,
    privacy_status,
    scheduled_display=None
):
    """
    Creates a standardized YouTube upload history record.
    """

    record = {

        "title": title,

        "date": datetime.now().strftime(
            "%d %B %Y, %I:%M %p"
        ),

        "status": (
            "Scheduled"
            if scheduled_display
            else "Uploaded"
        ),

        "visibility": privacy_status,

        "video_id": video_id,

        "url": (
            f"https://www.youtube.com/watch?v={video_id}"
        ),

    }

    if scheduled_display:

        record["scheduled_for"] = scheduled_display

    return record
