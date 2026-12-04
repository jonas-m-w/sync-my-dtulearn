import json
import os
import re
import threading
import time

from .brightspace import API_VERSIONS, BASE_URL, create_authenticated_session, get_enrolled_courses
from .storage import format_size, safe_join, sanitize, write_json_atomic

class SyncWorker(threading.Thread):
    def __init__(self, msg_queue, target_dir, excluded_ids, cancel_event, platform):
        super().__init__(daemon=True)
        self.q = msg_queue
        self.target_dir = os.path.abspath(target_dir)
        self.excluded_ids = set(excluded_ids)
        self.cancel_event = cancel_event
        self.platform = platform

    def run(self):
        failed_items = []
        scan_failures = []
        try:
            self.q.put(("status", "Step 1/4: Loading saved session..."))
            self.q.put(("log", ("[STEP 1] Preparing the saved DTU Learn session...", "normal")))
            session, err = create_authenticated_session(self.platform.load_session_cookies)
            if not session:
                self.q.put(("auth_status", False))
                self.q.put(("error", err))
                return

            if self.cancel_event.is_set():
                self.q.put(("log", ("[CANCELED] Sync stopped by user.", "orange")))
                self.q.put(("status", "Sync canceled."))
                return

            self.q.put(("status", "Step 2/4: Fetching course list..."))
            self.q.put(("log", ("[STEP 2] Querying enrolled courses...", "normal")))

            items, err = get_enrolled_courses(session, timeout=15)
            if err:
                self.q.put(("auth_status", False))
                self.q.put(("error", f"Failed to retrieve enrolled courses:\n{err}"))
                return

            self.q.put(("auth_status", True))
            self.q.put(("log", ("[INFO] Session active and validated.", "green")))

            all_courses = [
                {
                    "id": str(it.get("OrgUnit", {}).get("Id")),
                    "name": it.get("OrgUnit", {}).get("Name", "Unnamed"),
                    "code": it.get("OrgUnit", {}).get("Code", ""),
                }
                for it in items
            ]

            self.q.put(("course_list", all_courses))
            courses_to_sync = [c for c in all_courses if c["id"] not in self.excluded_ids]
            self.q.put(("log", (f"[INFO] Found {len(all_courses)} total courses ({len(courses_to_sync)} active for sync).", "normal")))

            # --- PASS 1: SCANNING ALL COURSES ---
            self.q.put(("status", "Step 3/4: Scanning online contents against local drive..."))
            self.q.put(("log", ("\n[STEP 3] Starting pre-sync scan across all selected courses...", "normal")))

            pending_downloads = []
            already_up_to_date_count = 0
            course_manifests = {}
            course_dirs = {}

            for c_idx, course in enumerate(courses_to_sync, 1):
                if self.cancel_event.is_set():
                    self.q.put(("log", ("[CANCELED] Scan stopped by user.", "orange")))
                    self.q.put(("status", "Sync canceled."))
                    return

                cid = course["id"]
                cname = sanitize(course["name"])
                folder_name = f"{course['code']}_{cname}" if course.get("code") else cname

                try:
                    c_dir = safe_join(self.target_dir, sanitize(folder_name))
                except ValueError as e:
                    self.q.put(("log", (f"[SECURITY ERROR] {e}", "red")))
                    scan_failures.append(f"{course['name']}: unsafe course path")
                    continue

                course_dirs[cid] = c_dir

                m_file = os.path.join(c_dir, ".sync_manifest.json")
                manifest = {}
                if os.path.exists(m_file):
                    try:
                        with open(m_file, "r", encoding="utf-8") as f:
                            manifest = json.load(f)
                    except Exception:
                        manifest = {}
                course_manifests[cid] = manifest

                self.q.put(("log", (f"  Scanning course [{c_idx}/{len(courses_to_sync)}]: {course['name']}...", "normal")))
                toc_url = f"{BASE_URL}/d2l/api/le/{API_VERSIONS['le']}/{cid}/content/toc"
                try:
                    toc_resp = session.get(toc_url, timeout=15)
                    if toc_resp.status_code != 200:
                        failure = f"{cname}: HTTP {toc_resp.status_code}"
                        scan_failures.append(failure)
                        self.q.put(("log", (f"  [WARN] Failed to load contents for {failure}", "orange")))
                        continue
                    toc_data = toc_resp.json()
                    if not isinstance(toc_data, dict) or not isinstance(toc_data.get("Modules", []), list):
                        raise ValueError("Unexpected table-of-contents response format")
                except Exception as e:
                    self.q.put(("log", (f"  [WARN] Error fetching table of contents: {e}", "red")))
                    scan_failures.append(f"{cname}: {e}")
                    continue

                to_dl, up_count = self.scan_modules(cid, course["name"], toc_data.get("Modules", []), c_dir, manifest, failed_items)
                pending_downloads.extend(to_dl)
                already_up_to_date_count += up_count

            total_pending = len(pending_downloads)
            self.q.put(("pending_count", total_pending))
            scan_tag = "orange" if scan_failures or failed_items else "green"
            self.q.put(("log", (f"[SCAN COMPLETE] Found {total_pending} item(s) to process; {already_up_to_date_count} already up-to-date.\n", scan_tag)))

            if total_pending == 0:
                if scan_failures or failed_items:
                    summary_msg = "Scan incomplete:"
                    if scan_failures:
                        summary_msg += f" could not inspect {len(scan_failures)} course(s);"
                    if failed_items:
                        summary_msg += f" could not process {len(failed_items)} item(s);"
                    summary_msg += f" {already_up_to_date_count} item(s) were verified where scanning succeeded."
                    self.q.put(("status", "Scan incomplete."))
                    self.q.put(("log", (f"[WARN] {summary_msg}", "orange")))
                else:
                    summary_msg = f"All files are up to date! ({already_up_to_date_count} verified on disk)."
                    self.q.put(("status", "All files already up to date."))
                self.q.put(("done", summary_msg))
                if failed_items:
                    self.q.put(("show_failed_dialog", (failed_items, course_dirs)))
                return

            if self.cancel_event.is_set():
                self.q.put(("log", ("[CANCELED] Sync stopped before download phase.", "orange")))
                self.q.put(("status", "Sync canceled."))
                return

            # --- PASS 2: DOWNLOADING PENDING ITEMS ---
            self.q.put(("status", f"Step 4/4: Processing {total_pending} updated/new items..."))
            self.q.put(("log", (f"[STEP 4] Beginning sync of {total_pending} item(s)...", "normal")))
            self.q.put(("set_max_progress", total_pending))

            downloaded_count = 0
            modified_course_ids = set()

            for idx, item in enumerate(pending_downloads, 1):
                if self.cancel_event.is_set():
                    self.q.put(("log", (f"\n[CANCELED] Sync aborted by user after processing {downloaded_count} items.", "orange")))
                    self.q.put(("status", "Sync canceled by user."))
                    break

                cid = item["course_id"]
                course_name = item.get("course_name", "")
                topic_id = item["topic_id"]
                planned_file = item["planned_file"]
                remote_mod = item["remote_mod"]
                filename = item["filename"]
                raw_url = item["raw_url"]
                is_web_link = item.get("is_web_link", False)
                is_fbf = item.get("is_fbf", False)
                manifest = course_manifests[cid]

                try:
                    os.makedirs(os.path.dirname(planned_file), exist_ok=True)
                except OSError as e:
                    self.q.put(("log", (f"  [FAIL] Could not create folder for {filename}: {e}", "orange")))
                    failed_items.append({
                        "course_id": cid,
                        "course_name": course_name,
                        "topic_id": topic_id,
                        "title": filename,
                        "remote_mod": remote_mod,
                        "reason": f"Could not create download folder: {e}",
                        "color": "orange"
                    })
                    continue

                action_label = "Updating" if item["exists"] else "Downloading"
                self.q.put(("file_progress", idx))
                self.q.put(("file_downloading", f"[{idx}/{total_pending}] {action_label}: {filename}"))
                self.q.put(("chunk_progress", (0, 100, "")))
                self.q.put(("log", (f"  [{idx}/{total_pending}] {action_label}: {filename}", "normal")))

                # --- 1. DIRECT HANDLER: Web Links (.url) ---
                if is_web_link:
                    target_url = raw_url
                    if not target_url.startswith("http"):
                        target_url = f"{BASE_URL}{target_url}" if target_url.startswith("/") else f"{BASE_URL}/{target_url}"

                    shortcut_path = os.path.splitext(planned_file)[0] + self.platform.web_link_extension
                    try:
                        self.platform.write_web_link(shortcut_path, target_url)

                        manifest[topic_id] = {
                            "mod_date": remote_mod,
                            "file_path": shortcut_path,
                            "filename": os.path.basename(shortcut_path),
                            "size": os.path.getsize(shortcut_path),
                        }
                        modified_course_ids.add(cid)
                        downloaded_count += 1
                        self.q.put(("chunk_progress", (100, 100, f"{format_size(os.path.getsize(shortcut_path))} - Saved")))
                        self.q.put(("file_counter_inc", None))
                        self.q.put(("log", (f"  [LINK] Created web shortcut: {os.path.basename(shortcut_path)}", "green")))
                        continue
                    except Exception as e:
                        self.q.put(("log", (f"  [FAIL] Could not write shortcut for {filename}: {e}", "orange")))
                        failed_items.append({
                            "course_id": cid,
                            "course_name": course_name,
                            "topic_id": topic_id,
                            "title": filename,
                            "remote_mod": remote_mod,
                            "reason": f"Shortcut creation failed: {e}",
                            "color": "orange"
                        })
                        continue

                # --- 2. DIRECT HANDLER: FeedbackFruits / LTI Tool (.html launcher) ---
                if is_fbf:
                    activity_url = f"{BASE_URL}/d2l/le/content/{cid}/viewContent/{topic_id}/View"
                    html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta http-equiv="refresh" content="0; url='{activity_url}'" />
    <title>Activity - Redirect</title>
</head>
<body style="font-family: sans-serif; padding: 20px;">
    <h2>Interactive Course Activity</h2>
    <p>This item is hosted directly on DTU Learn / FeedbackFruits.</p>
    <p><a href="{activity_url}">Click here to open the activity in your browser</a></p>
</body>
</html>"""
                    html_path = os.path.splitext(planned_file)[0] + ".html"
                    try:
                        with open(html_path, "w", encoding="utf-8") as f:
                            f.write(html_content)

                        manifest[topic_id] = {
                            "mod_date": remote_mod,
                            "file_path": html_path,
                            "filename": os.path.basename(html_path),
                            "size": os.path.getsize(html_path),
                        }
                        modified_course_ids.add(cid)
                        downloaded_count += 1
                        self.q.put(("chunk_progress", (100, 100, f"{format_size(os.path.getsize(html_path))} - Saved")))
                        self.q.put(("file_counter_inc", None))
                        self.q.put(("log", (f"  [ACTIVITY] Created launcher stub: {os.path.basename(html_path)}", "green")))
                        continue
                    except Exception as e:
                        self.q.put(("log", (f"  [FAIL] Could not write launcher stub for {filename}: {e}", "orange")))
                        failed_items.append({
                            "course_id": cid,
                            "course_name": course_name,
                            "topic_id": topic_id,
                            "title": filename,
                            "remote_mod": remote_mod,
                            "reason": f"Activity stub creation failed: {e}",
                            "color": "orange"
                        })
                        continue

                # --- 3. STANDARD FILE DOWNLOADS ---
                download_candidates = [
                    f"{BASE_URL}/d2l/le/content/{cid}/topics/files/download/{topic_id}/DirectFileTopicDownload",
                    f"{BASE_URL}/d2l/api/le/{API_VERSIONS['le']}/{cid}/content/topics/{topic_id}/file",
                ]
                if raw_url and not raw_url.startswith("http"):
                    download_candidates.append(
                        f"{BASE_URL}{raw_url}" if raw_url.startswith("/") else f"{BASE_URL}/{raw_url}"
                    )

                success = False
                last_err = "No response"
                final_saved_file = planned_file

                for candidate_url in download_candidates:
                    if self.cancel_event.is_set():
                        break
                    try:
                        ok, res, real_name = self._download_stream(session, candidate_url, planned_file)
                        if ok:
                            success = True
                            final_saved_file = res
                            manifest[topic_id] = {
                                "mod_date": remote_mod,
                                "file_path": final_saved_file,
                                "filename": real_name or filename,
                                "size": os.path.getsize(final_saved_file),
                            }
                            modified_course_ids.add(cid)
                            downloaded_count += 1
                            self.q.put(("file_counter_inc", None))
                            break
                        else:
                            last_err = res
                    except Exception as ex:
                        last_err = str(ex)

                if not success and not self.cancel_event.is_set():
                    self.q.put(("log", (f"  [FAIL] Failed downloading {filename} ({last_err})", "orange")))
                    failed_items.append({
                        "course_id": cid,
                        "course_name": course_name,
                        "topic_id": topic_id,
                        "title": filename,
                        "remote_mod": remote_mod,
                        "reason": str(last_err),
                        "color": "orange"
                    })

            for cid in modified_course_ids:
                m_path = os.path.join(course_dirs[cid], ".sync_manifest.json")
                write_json_atomic(m_path, course_manifests[cid])

            if not self.cancel_event.is_set():
                failures_count = len(failed_items)
                summary_msg = f"Sync Finished! Downloaded: {downloaded_count} | Up-to-Date: {already_up_to_date_count} | Failures: {failures_count}."
                if scan_failures:
                    summary_msg += f" Courses not scanned: {len(scan_failures)}."
                has_warnings = failures_count > 0 or bool(scan_failures)
                self.q.put(("log", (f"\n[SUMMARY] {summary_msg}", "orange" if has_warnings else "green")))
                self.q.put(("status", "Sync completed with warnings." if has_warnings else "Sync completed."))
                self.q.put(("done", summary_msg))

                if failed_items:
                    self.q.put(("show_failed_dialog", (failed_items, course_dirs)))

        except Exception as unexpected_err:
            self.q.put(("log", (f"[FATAL ERROR] {unexpected_err}", "red")))
            self.q.put(("error", f"An unexpected error interrupted sync:\n{unexpected_err}"))
        finally:
            self.q.put(("cleanup_done", None))

    def scan_modules(self, course_id, course_name, modules, current_path, manifest, failed_items):
        to_download = []
        up_to_date_count = 0

        for mod in modules:
            if self.cancel_event.is_set():
                break

            mod_title = sanitize(mod.get("Title", "Untitled Module"))
            try:
                mod_path = safe_join(current_path, mod_title)
            except ValueError as e:
                self.q.put(("log", (f"  [SECURITY] Skipped module: {e}", "red")))
                continue

            for topic in mod.get("Topics", []):
                try:
                    if topic.get("IsHidden"):
                        continue

                    topic_id = str(topic.get("TopicId") or "")
                    if not topic_id:
                        continue

                    title = sanitize(topic.get("Title", "Untitled"))
                    raw_url = str(topic.get("Url") or "").strip()
                    topic_type = topic.get("Type")

                    is_web_link = (
                        topic_type == 3
                        or raw_url.startswith("http://")
                        or (raw_url.startswith("https://") and "inside.dtu.dk" not in raw_url and "dtu.dk" not in raw_url)
                    )
                    is_fbf = (
                        "feedbackfruits" in raw_url.lower()
                        or "feedbackfruits" in title.lower()
                        or "quicklink" in raw_url.lower()
                    )

                    if is_web_link:
                        ext = self.platform.web_link_extension
                    elif is_fbf:
                        ext = ".html"
                    else:
                        ext = os.path.splitext(raw_url)[1] if raw_url else ".pdf"
                        if not ext or len(ext) > 5:
                            ext = ".pdf"

                    planned_filename = f"{title}{ext}"

                    try:
                        planned_file = safe_join(mod_path, planned_filename)
                    except ValueError:
                        continue

                    remote_mod = str(topic.get("LastModifiedDate") or topic.get("StartDate") or "static_file")
                    cached_entry = manifest.get(topic_id)
                    already_exists = False
                    is_user_ignored = False

                    if isinstance(cached_entry, dict):
                        is_user_ignored = cached_entry.get("ignored", False)
                        cached_file = cached_entry.get("file_path")
                        cached_mod = cached_entry.get("mod_date")
                        if cached_file and os.path.exists(cached_file):
                            already_exists = True
                        elif os.path.exists(planned_file):
                            already_exists = True
                    else:
                        cached_mod = cached_entry
                        already_exists = os.path.exists(planned_file)

                    if is_user_ignored or (already_exists and cached_mod == remote_mod):
                        up_to_date_count += 1
                    else:
                        to_download.append({
                            "course_id": course_id,
                            "course_name": course_name,
                            "topic_id": topic_id,
                            "planned_file": planned_file,
                            "filename": planned_filename,
                            "remote_mod": remote_mod,
                            "raw_url": raw_url,
                            "is_web_link": is_web_link,
                            "is_fbf": is_fbf,
                            "exists": already_exists,
                        })
                except Exception as item_err:
                    self.q.put(("log", (f"  [ERROR] Skipped topic in '{mod_title}': {item_err}", "red")))
                    failed_items.append({
                        "course_id": course_id,
                        "course_name": course_name,
                        "topic_id": str(topic.get("TopicId") or "unknown"),
                        "title": str(topic.get("Title") or "Corrupted Metadata"),
                        "remote_mod": "error",
                        "reason": f"Metadata parse error: {item_err}",
                        "color": "red"
                    })
                    continue

            if mod.get("Modules"):
                sub_dl, sub_up = self.scan_modules(course_id, course_name, mod["Modules"], mod_path, manifest, failed_items)
                to_download.extend(sub_dl)
                up_to_date_count += sub_up

        return to_download, up_to_date_count

    def _download_stream(self, session, url, planned_path):
        part_path = f"{planned_path}.part"
        try:
            with session.get(url, stream=True, timeout=25, allow_redirects=True) as r:
                if r.status_code != 200:
                    return False, f"HTTP {r.status_code}", None

                content_type = r.headers.get("Content-Type", "").lower()
                if "text/html" in content_type and not planned_path.endswith(".html"):
                    return False, "Returned HTML stub", None

                final_path = planned_path
                disp = r.headers.get("Content-Disposition", "")
                if "filename=" in disp:
                    match = re.findall(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';\r\n]+)', disp)
                    if match:
                        real_name = sanitize(match[0].strip())
                        local_dir = os.path.dirname(planned_path)
                        final_path = safe_join(local_dir, real_name)
                        part_path = f"{final_path}.part"

                total_size = None
                content_len_header = r.headers.get("Content-Length")
                if content_len_header and content_len_header.isdigit():
                    total_size = int(content_len_header)

                downloaded_bytes = 0
                start_time = time.time()
                last_update_time = start_time
                last_downloaded_bytes = 0
                smoothed_speed = 0.0

                with open(part_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=131072):
                        if self.cancel_event.is_set():
                            f.close()
                            if os.path.exists(part_path):
                                os.remove(part_path)
                            return False, "Aborted mid-stream", None
                        if chunk:
                            f.write(chunk)
                            downloaded_bytes += len(chunk)

                            now = time.time()
                            if now - last_update_time >= 0.2:
                                delta_time = now - last_update_time
                                delta_bytes = downloaded_bytes - last_downloaded_bytes
                                instant_speed = delta_bytes / delta_time if delta_time > 0 else 0
                                smoothed_speed = instant_speed if smoothed_speed == 0 else (0.65 * smoothed_speed + 0.35 * instant_speed)
                                speed_str = f"{format_size(smoothed_speed)}/s"

                                if total_size and total_size > 0:
                                    pct = min(100.0, (downloaded_bytes / total_size) * 100)
                                    status_info = f"{format_size(downloaded_bytes)} / {format_size(total_size)} ({speed_str})"
                                else:
                                    pct = 0
                                    status_info = f"{format_size(downloaded_bytes)} ({speed_str})"

                                self.q.put(("chunk_progress", (pct, 100, status_info)))
                                last_update_time = now
                                last_downloaded_bytes = downloaded_bytes

                final_size = format_size(downloaded_bytes)
                self.q.put(("chunk_progress", (100, 100, f"{final_size} / {final_size} (Done)")))

            os.replace(part_path, final_path)
            return True, final_path, os.path.basename(final_path)

        except Exception as e:
            if os.path.exists(part_path):
                try:
                    os.remove(part_path)
                except Exception:
                    pass
            return False, str(e), None
