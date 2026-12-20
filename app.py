import os
import sys
import shutil
import tempfile
import json
import hashlib
from datetime import datetime, time, timedelta

from dotenv import load_dotenv

load_dotenv()

import streamlit as st

# Streamlit Cloud logs may use a restricted locale. Keep Python output UTF-8 safe.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, OSError, ValueError):
        pass

from services.gemini_service import analyze_video
from services.thumbnail_service import generate_thumbnail
from services.youtube_service import (
    upload_video,
    set_thumbnail,
)
from utils.video_utils import (
    detect_aspect_ratio,
    convert_video_format,
)
from utils.bulk_utils import (
    extract_videos_from_zip,
    compute_schedule_slots,
    parse_gemini_metadata,
    build_upload_record,
)


# Page configuration

st.set_page_config(
    page_title="YouTube Bulk Automation",
    page_icon="🎬",
    layout="centered",
)


# History functions

HISTORY_FILE = "upload_history.json"


def load_upload_history():
    if not os.path.exists(HISTORY_FILE):
        return []

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as file:
            history = json.load(file)

        if isinstance(history, list):
            return history

        return []
    except Exception:
        return []


def save_upload_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as file:
        json.dump(history, file, indent=4, ensure_ascii=False)


# Session state (Single Video)

if "video_hash" not in st.session_state:
    st.session_state.video_hash = None

if "ai_thumbnail_path" not in st.session_state:
    st.session_state.ai_thumbnail_path = None

if "ai_thumbnail_generated" not in st.session_state:
    st.session_state.ai_thumbnail_generated = False

if "thumbnail_choice" not in st.session_state:
    st.session_state.thumbnail_choice = None

if "custom_thumbnail_uploaded" not in st.session_state:
    st.session_state.custom_thumbnail_uploaded = False

if "metadata_generated" not in st.session_state:
    st.session_state.metadata_generated = False

if "metadata" not in st.session_state:
    st.session_state.metadata = None

# Session state (Bulk ZIP)

if "bulk_zip_hash" not in st.session_state:
    st.session_state.bulk_zip_hash = None

if "bulk_temp_dir" not in st.session_state:
    st.session_state.bulk_temp_dir = None

if "bulk_items" not in st.session_state:
    st.session_state.bulk_items = []


# Title

st.title("YouTube Bulk Automation")

st.write(
    "Automatically analyze videos, generate YouTube metadata, "
    "create AI or custom thumbnails, convert video formats, "
    "and upload or sequentially schedule videos in bulk."
)


# Workflow Tabs

bulk_tab, single_tab = st.tabs(["Bulk ZIP Automation", "Single Video"])


# ==============================================================================
# TAB 1: BULK ZIP AUTOMATION
# ==============================================================================

with bulk_tab:
    st.subheader("1. Upload Video Archive (ZIP)")
    st.write(
        "Upload a ZIP file containing your videos (`.mp4`, `.mov`, `.avi`, `.mkv`). "
        "Each video will be extracted, analyzed, given an AI thumbnail (with per-video "
        "custom thumbnail override), and scheduled sequentially one day apart."
    )

    uploaded_zip = st.file_uploader(
        "Choose a ZIP file",
        type=["zip"],
        key="bulk_zip_uploader",
    )

    if uploaded_zip is None:
        st.info("Upload a ZIP file containing videos to start bulk automation.")
    else:
        zip_bytes = uploaded_zip.getvalue()
        current_zip_hash = hashlib.md5(zip_bytes).hexdigest()

        if st.session_state.bulk_zip_hash != current_zip_hash:
            if st.session_state.bulk_temp_dir and os.path.exists(st.session_state.bulk_temp_dir):
                shutil.rmtree(st.session_state.bulk_temp_dir, ignore_errors=True)

            extract_dir = tempfile.mkdtemp(prefix="yt_bulk_")
            with st.spinner("Extracting videos from ZIP and detecting formats..."):
                extracted_items = extract_videos_from_zip(zip_bytes, extract_dir)

            for key in list(st.session_state.keys()):
                if key.startswith("bulk_thumb_choice_"):
                    del st.session_state[key]

            st.session_state.bulk_zip_hash = current_zip_hash
            st.session_state.bulk_temp_dir = extract_dir
            st.session_state.bulk_items = extracted_items

        bulk_items = st.session_state.bulk_items

        if not bulk_items:
            st.warning(
                "No supported video files (`.mp4`, `.mov`, `.avi`, `.mkv`) "
                "were found in this ZIP archive."
            )
        else:
            st.success(f"Extracted **{len(bulk_items)}** video(s) from `{uploaded_zip.name}`.")

            # Compact overview table
            summary_rows = []
            for item in bulk_items:
                info = item.get("video_info")
                summary_rows.append({
                    "#": item["index"] + 1,
                    "Filename": item["filename"],
                    "Resolution": f"{info['width']}x{info['height']}" if info else "Error",
                    "Format": info["format"] if info else item.get("error", "Invalid"),
                    "Status": item["status"].capitalize(),
                })
            st.dataframe(summary_rows, use_container_width=True, hide_index=True)

            # Batch configuration
            st.markdown("---")
            st.subheader("2. Batch Configuration & Sequential Schedule")

            col1, col2 = st.columns(2)
            with col1:
                bulk_format_choice = st.selectbox(
                    "Target Video Format",
                    ["Auto Detect (Keep Original)", "16:9 Landscape", "9:16 Vertical"],
                    key="bulk_format_choice",
                )
            with col2:
                bulk_privacy = st.selectbox(
                    "Visibility (applied when published)",
                    ["private", "unlisted", "public"],
                    index=2,
                    key="bulk_privacy",
                )

            col_date, col_time = st.columns(2)
            with col_date:
                bulk_start_date = st.date_input(
                    "First Video Schedule Date",
                    value=datetime.now().date() + timedelta(days=1),
                    key="bulk_start_date",
                )
            with col_time:
                bulk_start_time = st.time_input(
                    "Daily Schedule Time",
                    value=time(20, 0),
                    key="bulk_start_time",
                )

            schedule_slots = compute_schedule_slots(
                bulk_start_date,
                bulk_start_time,
                len(bulk_items),
            )

            st.info(
                f"Video 1 will be scheduled for **{schedule_slots[0]['display']}**. "
                + (
                    f"Each following video will be scheduled **1 day later at the same time**, "
                    f"ending with Video {len(bulk_items)} on **{schedule_slots[-1]['display']}**."
                    if len(bulk_items) > 1
                    else ""
                )
            )
            st.warning(
                "YouTube API uploads scheduled videos as `private` and automatically publishes "
                "them at their scheduled `publishAt` time."
            )

            # Step 3: Analyze & Generate Thumbnails
            st.markdown("---")
            st.subheader("3. AI Metadata & Thumbnail Generation")

            if st.button(
                "Analyze All Videos & Generate AI Thumbnails",
                use_container_width=True,
                key="bulk_generate_all_btn",
            ):
                total = len(bulk_items)
                batch_progress = st.progress(0)
                batch_status = st.empty()

                for idx, item in enumerate(bulk_items):
                    if item.get("error") and not item.get("video_info"):
                        continue

                    batch_status.info(
                        f"Processing {idx + 1}/{total}: `{item['filename']}` — "
                        "Generating metadata with Gemini & thumbnail with Cloudflare..."
                    )

                    try:
                        raw_metadata = analyze_video(item["video_path"])
                        item["metadata"] = parse_gemini_metadata(raw_metadata)

                        ai_thumb_path = os.path.join(
                            st.session_state.bulk_temp_dir,
                            f"ai_thumb_{idx}.png",
                        )
                        thumb_result = generate_thumbnail(
                            item["video_path"],
                            output_path=ai_thumb_path,
                        )
                        item["ai_thumbnail_path"] = thumb_result["thumbnail_path"]
                        item["thumbnail_choice"] = "Use AI Thumbnail"
                        st.session_state[f"bulk_thumb_choice_{idx}"] = "Use AI Thumbnail"
                        item["status"] = "ready"
                        item["error"] = None
                    except Exception as err:
                        item["status"] = "error"
                        item["error"] = str(err)

                    batch_progress.progress(int(((idx + 1) / total) * 100))

                batch_status.success("Batch analysis and AI thumbnail generation finished!")

            # Step 4: Per-video review, metadata editing & custom thumbnail override
            st.markdown("---")
            st.subheader("4. Review & Customize Per Video")

            custom_thumb_files = {}
            for idx, item in enumerate(bulk_items):
                slot = schedule_slots[idx]
                status_badge = item["status"].upper()
                expander_label = (
                    f"Video {idx + 1}: {item['filename']} | "
                    f"Scheduled: {slot['display']} | [{status_badge}]"
                )

                with st.expander(expander_label, expanded=False):
                    info = item.get("video_info")
                    if info:
                        st.caption(
                            f"Detected: **{info['format']}** "
                            f"({info['width']} × {info['height']}) — "
                            f"Scheduled for **{slot['display']}**"
                        )

                    if item.get("error"):
                        st.error(f"Error: {item['error']}")

                    if item.get("metadata"):
                        meta = item["metadata"]
                        edited_title = st.text_input(
                            "Title",
                            value=meta.get("title", ""),
                            key=f"bulk_title_{idx}",
                        )
                        edited_desc = st.text_area(
                            "Description",
                            value=meta.get("description", ""),
                            height=140,
                            key=f"bulk_desc_{idx}",
                        )
                        edited_tags = st.text_input(
                            "Tags (comma-separated)",
                            value=", ".join(meta.get("tags", [])),
                            key=f"bulk_tags_{idx}",
                        )
                        meta["title"] = edited_title
                        meta["description"] = edited_desc
                        meta["tags"] = [
                            t.strip() for t in edited_tags.split(",") if t.strip()
                        ]

                    # Per-video thumbnail choice (AI vs Custom)
                    ai_thumb = item.get("ai_thumbnail_path")
                    has_ai_thumb = bool(ai_thumb and os.path.exists(ai_thumb))

                    if has_ai_thumb:
                        st.image(
                            ai_thumb,
                            caption="AI-Generated Thumbnail",
                            use_container_width=True,
                        )

                    thumb_choice = st.radio(
                        "Thumbnail for this video",
                        ["Use AI Thumbnail", "Upload Custom Thumbnail"],
                        index=1 if item.get("thumbnail_choice") == "Upload Custom Thumbnail" else 0,
                        horizontal=True,
                        key=f"bulk_thumb_choice_{idx}",
                    )
                    item["thumbnail_choice"] = thumb_choice

                    if thumb_choice == "Upload Custom Thumbnail":
                        custom_file = st.file_uploader(
                            f"Upload custom thumbnail for {item['filename']}",
                            type=["jpg", "jpeg", "png"],
                            key=f"bulk_custom_thumb_{idx}",
                        )
                        custom_thumb_files[idx] = custom_file
                        if custom_file is not None:
                            st.image(
                                custom_file,
                                caption="Custom Thumbnail Preview",
                                use_container_width=True,
                            )

                    if item.get("url"):
                        st.success(f"Uploaded! [Open on YouTube]({item['url']})")

            # Step 5: Bulk Upload & Schedule
            st.markdown("---")
            st.subheader("5. Upload & Schedule All Videos")

            ready_items = [
                item for item in bulk_items
                if item.get("metadata") and item.get("status") != "uploaded"
            ]

            if st.button(
                f"Upload & Schedule {len(ready_items)} Ready Video(s) to YouTube",
                use_container_width=True,
                disabled=len(ready_items) == 0,
                key="bulk_upload_all_btn",
            ):
                # Validate thumbnails before starting
                validation_errors = []
                for item in ready_items:
                    idx = item["index"]
                    if item["thumbnail_choice"] == "Use AI Thumbnail":
                        if not item.get("ai_thumbnail_path") or not os.path.exists(item["ai_thumbnail_path"]):
                            validation_errors.append(
                                f"Video {idx + 1} (`{item['filename']}`): AI thumbnail missing."
                            )
                    else:
                        if custom_thumb_files.get(idx) is None:
                            validation_errors.append(
                                f"Video {idx + 1} (`{item['filename']}`): Custom thumbnail selected but not uploaded."
                            )

                if validation_errors:
                    for err_msg in validation_errors:
                        st.error(err_msg)
                    st.stop()

                overall_progress = st.progress(0)
                overall_status = st.empty()
                total_ready = len(ready_items)

                for pos, item in enumerate(ready_items):
                    idx = item["index"]
                    slot = schedule_slots[idx]
                    overall_status.info(
                        f"Uploading {pos + 1}/{total_ready}: `{item['filename']}` "
                        f"(Scheduled for {slot['display']})..."
                    )

                    video_path_to_upload = item["video_path"]
                    converted_path = None
                    temp_custom_thumb_path = None

                    try:
                        info = item["video_info"]
                        if (
                            bulk_format_choice != "Auto Detect (Keep Original)"
                            and info
                            and bulk_format_choice != info["format"]
                        ):
                            converted_temp = tempfile.NamedTemporaryFile(
                                delete=False,
                                suffix=".mp4",
                            )
                            converted_temp.close()
                            converted_path = converted_temp.name
                            convert_video_format(
                                item["video_path"],
                                converted_path,
                                bulk_format_choice,
                            )
                            video_path_to_upload = converted_path

                        if item["thumbnail_choice"] == "Use AI Thumbnail":
                            thumb_path = item["ai_thumbnail_path"]
                        else:
                            c_file = custom_thumb_files[idx]
                            c_ext = os.path.splitext(c_file.name)[1]
                            c_temp = tempfile.NamedTemporaryFile(
                                delete=False,
                                suffix=c_ext,
                            )
                            c_temp.write(c_file.getbuffer())
                            c_temp.close()
                            temp_custom_thumb_path = c_temp.name
                            thumb_path = temp_custom_thumb_path

                        video_id = upload_video(
                            video_path_to_upload,
                            item["metadata"],
                            privacy_status=bulk_privacy,
                            publish_at=slot["publish_at"],
                        )

                        set_thumbnail(video_id, thumb_path)

                        record = build_upload_record(
                            title=item["metadata"]["title"],
                            video_id=video_id,
                            privacy_status=bulk_privacy,
                            scheduled_display=slot["display"],
                        )
                        history = load_upload_history()
                        history.append(record)
                        save_upload_history(history)

                        item["status"] = "uploaded"
                        item["video_id"] = video_id
                        item["url"] = record["url"]
                        item["error"] = None

                    except Exception as err:
                        item["status"] = "error"
                        item["error"] = str(err)
                        st.error(f"Failed on `{item['filename']}`: {err}")

                    finally:
                        if converted_path and os.path.exists(converted_path):
                            os.remove(converted_path)
                        if temp_custom_thumb_path and os.path.exists(temp_custom_thumb_path):
                            os.remove(temp_custom_thumb_path)

                    overall_progress.progress(int(((pos + 1) / total_ready) * 100))

                overall_status.success("Bulk upload and scheduling completed!")


# ==============================================================================
# TAB 2: SINGLE VIDEO (ORIGINAL WORKFLOW)
# ==============================================================================

with single_tab:
    st.subheader("Video")

    uploaded_file = st.file_uploader(
        "Choose your video",
        type=["mp4", "mov", "avi", "mkv"],
        key="single_video_uploader",
    )

    if uploaded_file is None:
        st.info("Upload a video to continue.")
    else:
        current_video_hash = hashlib.md5(uploaded_file.getvalue()).hexdigest()

        if st.session_state.video_hash != current_video_hash:
            st.session_state.video_hash = current_video_hash
            st.session_state.ai_thumbnail_path = None
            st.session_state.ai_thumbnail_generated = False
            st.session_state.thumbnail_choice = None
            st.session_state.custom_thumbnail_uploaded = False
            st.session_state.metadata_generated = False
            st.session_state.metadata = None

            old_thumbnail = "generated_thumbnail.png"
            if os.path.exists(old_thumbnail):
                try:
                    os.remove(old_thumbnail)
                except PermissionError:
                    pass

        # Video format
        st.subheader("Video Format")
        video_extension = os.path.splitext(uploaded_file.name)[1]

        preview_temp = tempfile.NamedTemporaryFile(delete=False, suffix=video_extension)
        preview_temp.write(uploaded_file.getbuffer())
        preview_temp.close()
        preview_video_path = preview_temp.name

        try:
            video_info = detect_aspect_ratio(preview_video_path)
        finally:
            if os.path.exists(preview_video_path):
                os.remove(preview_video_path)

        st.info(f"Detected format: **{video_info['format']}**")
        st.write(f"Resolution: {video_info['width']} × {video_info['height']}")
        st.write(f"Aspect ratio: {video_info['ratio']:.3f}")

        format_choice = st.selectbox(
            "Choose video format",
            ["Auto Detect", "16:9 Landscape", "9:16 Vertical"],
            key="single_format_choice",
        )

        if format_choice == "Auto Detect":
            st.success("Original video format will be used.")
        elif format_choice == video_info["format"]:
            st.success(f"Video already matches {format_choice}.")
        else:
            st.info(f"Video will be converted to {format_choice}.")

        # AI thumbnail
        st.subheader("AI Thumbnail")
        st.write(
            "Generate an AI thumbnail and review it before "
            "choosing your final thumbnail."
        )

        if not st.session_state.ai_thumbnail_generated:
            if st.button("Generate AI Thumbnail", width="stretch"):
                thumbnail_video_temp = tempfile.NamedTemporaryFile(
                    delete=False, suffix=video_extension
                )
                thumbnail_video_temp.write(uploaded_file.getbuffer())
                thumbnail_video_temp.close()
                thumbnail_video_path = thumbnail_video_temp.name

                try:
                    with st.spinner(
                        "Gemini is analyzing the video and "
                        "Cloudflare is generating the thumbnail..."
                    ):
                        thumbnail_result = generate_thumbnail(thumbnail_video_path)

                    st.session_state.ai_thumbnail_path = thumbnail_result["thumbnail_path"]
                    st.session_state.ai_thumbnail_generated = True
                    st.session_state.thumbnail_choice = "Use AI Thumbnail"
                    st.success("AI thumbnail generated successfully!")
                    st.rerun()
                except Exception as error:
                    st.error("AI thumbnail generation failed.")
                    st.exception(error)
                    st.info("You can upload your own thumbnail instead.")
                    st.session_state.thumbnail_choice = "Upload Custom Thumbnail"
                finally:
                    if os.path.exists(thumbnail_video_path):
                        os.remove(thumbnail_video_path)

        if (
            st.session_state.ai_thumbnail_generated
            and st.session_state.ai_thumbnail_path
            and os.path.exists(st.session_state.ai_thumbnail_path)
        ):
            st.markdown("---")
            st.subheader("AI Thumbnail Preview")
            st.image(
                st.session_state.ai_thumbnail_path,
                caption="Generated AI Thumbnail",
                width="stretch",
            )
            st.success("Review the AI thumbnail above.")

            st.subheader("Choose Thumbnail")
            thumbnail_choice = st.radio(
                "Do you want to use the AI thumbnail or upload your own?",
                ["Use AI Thumbnail", "Upload Custom Thumbnail"],
                index=(
                    0
                    if st.session_state.thumbnail_choice != "Upload Custom Thumbnail"
                    else 1
                ),
                key="thumbnail_selection",
            )
            st.session_state.thumbnail_choice = thumbnail_choice

            thumbnail_file = None
            if thumbnail_choice == "Upload Custom Thumbnail":
                st.write("Upload your own thumbnail.")
                thumbnail_file = st.file_uploader(
                    "Choose your custom thumbnail",
                    type=["jpg", "jpeg", "png"],
                    key="custom_thumbnail",
                )
                if thumbnail_file:
                    st.session_state.custom_thumbnail_uploaded = True
                    st.image(
                        thumbnail_file,
                        caption="Custom Thumbnail Preview",
                        width="stretch",
                    )
        else:
            thumbnail_file = None

        if (
            not st.session_state.ai_thumbnail_generated
            and st.session_state.thumbnail_choice == "Upload Custom Thumbnail"
        ):
            st.markdown("---")
            st.subheader("Custom Thumbnail")
            thumbnail_file = st.file_uploader(
                "Choose your custom thumbnail",
                type=["jpg", "jpeg", "png"],
                key="custom_thumbnail_fallback",
            )
            if thumbnail_file:
                st.session_state.custom_thumbnail_uploaded = True
                st.image(
                    thumbnail_file,
                    caption="Custom Thumbnail Preview",
                    width="stretch",
                )

        st.markdown("---")
        st.subheader("YouTube Visibility")
        privacy_status = st.selectbox(
            "Choose visibility",
            ["private", "unlisted", "public"],
            key="single_privacy",
        )

        st.subheader("Upload Timing")
        upload_mode = st.radio(
            "When should the video be published?",
            ["Upload Now", "Schedule"],
            horizontal=True,
            key="single_upload_mode",
        )

        schedule_date = None
        schedule_time = None

        if upload_mode == "Schedule":
            schedule_date = st.date_input("Schedule Date", key="single_schedule_date")
            schedule_time = st.time_input(
                "Schedule Time",
                value=time(20, 0),
                key="single_schedule_time",
            )
            st.info(
                f"Video will be scheduled for "
                f"{schedule_date} at "
                f"{schedule_time.strftime('%I:%M %p')}"
            )
            st.warning(
                "Scheduled videos are uploaded as private "
                "and published at the scheduled time."
            )

        st.subheader("YouTube Metadata")
        if st.button("Generate Metadata", width="stretch"):
            metadata_video_temp = tempfile.NamedTemporaryFile(
                delete=False, suffix=video_extension
            )
            metadata_video_temp.write(uploaded_file.getbuffer())
            metadata_video_temp.close()
            metadata_video_path = metadata_video_temp.name

            try:
                st.info("Generating YouTube metadata...")
                metadata_text = analyze_video(metadata_video_path)

                try:
                    metadata = parse_gemini_metadata(metadata_text)
                except json.JSONDecodeError:
                    st.error("Gemini returned invalid JSON.")
                    st.code(metadata_text)
                    st.stop()

                st.session_state.metadata = metadata
                st.session_state.metadata_generated = True
                st.success("Metadata generated!")
            except Exception as error:
                st.error("Metadata generation failed.")
                st.exception(error)
            finally:
                if os.path.exists(metadata_video_path):
                    os.remove(metadata_video_path)

        if st.session_state.metadata_generated:
            metadata = st.session_state.metadata
            st.markdown("---")
            st.write("Edit the metadata before uploading.")

            edited_title = st.text_input("Title", value=metadata["title"])
            edited_description = st.text_area(
                "Description",
                value=metadata["description"],
                height=200,
            )
            edited_tags = st.text_input(
                "Tags",
                value=", ".join(metadata["tags"]),
            )

            st.subheader("Upload")
            if st.button("Process & Upload to YouTube", width="stretch"):
                if st.session_state.thumbnail_choice is None:
                    st.error("Please choose a thumbnail.")
                    st.stop()

                if (
                    st.session_state.thumbnail_choice == "Upload Custom Thumbnail"
                    and thumbnail_file is None
                ):
                    st.error("Please upload your custom thumbnail.")
                    st.stop()

                metadata["title"] = edited_title
                metadata["description"] = edited_description
                metadata["tags"] = [
                    tag.strip() for tag in edited_tags.split(",") if tag.strip()
                ]

                video_temp = tempfile.NamedTemporaryFile(
                    delete=False, suffix=video_extension
                )
                video_temp.write(uploaded_file.getbuffer())
                video_temp.close()
                video_path = video_temp.name

                converted_video_path = None
                thumbnail_path = None

                try:
                    if (
                        format_choice != "Auto Detect"
                        and format_choice != video_info["format"]
                    ):
                        st.info(f"Converting video to {format_choice}...")
                        converted_temp = tempfile.NamedTemporaryFile(
                            delete=False, suffix=".mp4"
                        )
                        converted_temp.close()
                        converted_video_path = converted_temp.name

                        convert_video_format(
                            video_path,
                            converted_video_path,
                            format_choice,
                        )
                        if os.path.exists(video_path):
                            os.remove(video_path)

                        video_path = converted_video_path
                        converted_video_path = None
                        st.success("Video conversion completed!")

                    if st.session_state.thumbnail_choice == "Use AI Thumbnail":
                        thumbnail_path = st.session_state.ai_thumbnail_path
                    else:
                        thumbnail_extension = os.path.splitext(thumbnail_file.name)[1]
                        thumbnail_temp = tempfile.NamedTemporaryFile(
                            delete=False, suffix=thumbnail_extension
                        )
                        thumbnail_temp.write(thumbnail_file.getbuffer())
                        thumbnail_temp.close()
                        thumbnail_path = thumbnail_temp.name

                    publish_at = None
                    scheduled_display = None
                    if upload_mode == "Schedule":
                        selected_datetime = datetime.combine(
                            schedule_date, schedule_time
                        )
                        publish_at = selected_datetime.isoformat() + "+05:30"
                        scheduled_display = selected_datetime.strftime(
                            "%d %B %Y, %I:%M %p"
                        )

                    st.info("Uploading video to YouTube...")
                    upload_progress_bar = st.progress(0)
                    upload_progress_text = st.empty()

                    def update_upload_progress(progress):
                        percentage = int(progress * 100)
                        upload_progress_bar.progress(percentage)
                        upload_progress_text.write(f"Upload progress: {percentage}%")

                    video_id = upload_video(
                        video_path,
                        metadata,
                        privacy_status=privacy_status,
                        publish_at=publish_at,
                        progress_callback=update_upload_progress,
                    )

                    upload_progress_bar.progress(100)
                    upload_progress_text.success("Video upload completed!")

                    st.info("Setting selected thumbnail...")
                    thumbnail_uploaded = set_thumbnail(video_id, thumbnail_path)

                    if thumbnail_uploaded:
                        st.success("Thumbnail uploaded and verified by YouTube!")
                    else:
                        st.warning(
                            "YouTube accepted the thumbnail, "
                            "but it may still be processing. "
                            "Check YouTube Studio after a few moments."
                        )

                    upload_record = build_upload_record(
                        title=metadata["title"],
                        video_id=video_id,
                        privacy_status=privacy_status,
                        scheduled_display=scheduled_display,
                    )
                    upload_history = load_upload_history()
                    upload_history.append(upload_record)
                    save_upload_history(upload_history)

                    st.success("Process completed successfully!")
                    st.markdown(f"[Open video on YouTube]({upload_record['url']})")
                    st.write("YouTube Video ID:", video_id)
                    st.info(f"Visibility: **{privacy_status}**")

                    if upload_mode == "Schedule":
                        st.info(
                            f"Scheduled for {schedule_date} at "
                            f"{schedule_time.strftime('%I:%M %p')}"
                        )

                except Exception as error:
                    st.error("Something went wrong.")
                    st.exception(error)

                finally:
                    if os.path.exists(video_path):
                        os.remove(video_path)
                    if converted_video_path and os.path.exists(converted_video_path):
                        os.remove(converted_video_path)
                    if (
                        thumbnail_path
                        and st.session_state.thumbnail_choice == "Upload Custom Thumbnail"
                        and os.path.exists(thumbnail_path)
                    ):
                        os.remove(thumbnail_path)


# Upload history

st.markdown("---")
st.subheader("Upload History")

upload_history = load_upload_history()

if not upload_history:
    st.info("No videos uploaded yet.")
else:
    for item in reversed(upload_history):
        with st.container(border=True):
            st.write(f"### {item.get('title', 'Untitled')}")
            st.write(f"Uploaded: {item.get('date', 'Unknown date')}")
            st.write(f"Status: **{item.get('status', 'Unknown')}**")
            st.write(f"Visibility: **{item.get('visibility', 'Unknown')}**")

            if item.get("scheduled_for"):
                st.write(f"Scheduled for: **{item.get('scheduled_for')}**")

            st.write(f"Video ID: `{item.get('video_id', 'Unknown')}`")

            if item.get("url"):
                st.markdown(f"[Open video on YouTube]({item['url']})")
