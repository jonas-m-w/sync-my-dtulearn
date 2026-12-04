import json
import os
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


SRC_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

from sync_my_dtulearn import brightspace, storage, sync_engine
from sync_my_dtulearn.platform import windows


class FakePlatform:
    web_link_extension = ".url"

    def load_session_cookies(self):
        return {"d2lSessionVal": "test-cookie"}

    def write_web_link(self, path, url):
        with open(path, "w", encoding="utf-8") as file:
            file.write(f"[InternetShortcut]\nURL={url}\n")


class FakeResponse:
    status_code = 200

    def json(self):
        return {"Items": [{"OrgUnit": {"Id": 123}}]}


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, timeout):
        self.calls.append((url, timeout))
        return FakeResponse()


class FailedTocSession:
    def get(self, url, timeout):
        response = FakeResponse()
        response.status_code = 503
        return response


class CourseContentsResponse:
    status_code = 200

    def json(self):
        return {
            "Modules": [{
                "Title": "Module",
                "Topics": [{
                    "TopicId": 42,
                    "Title": "Lecture",
                    "Url": "lecture.pdf",
                    "LastModifiedDate": "2025-01-02T03:04:05Z",
                }],
            }],
        }


class CourseContentsSession:
    def get(self, url, timeout, **kwargs):
        if kwargs.get("stream"):
            raise AssertionError("A current manifest entry should prevent a download.")
        return CourseContentsResponse()


class SyncHelpersTests(unittest.TestCase):
    def test_enrollment_fetch_uses_one_request_and_returns_courses(self):
        session = FakeSession()

        courses, error = brightspace.get_enrolled_courses(session, timeout=15)

        self.assertIsNone(error)
        self.assertEqual(courses, [{"OrgUnit": {"Id": 123}}])
        self.assertEqual(session.calls, [(brightspace.ENROLLMENTS_URL, 15)])

    def test_legacy_manifest_string_still_marks_existing_topic_up_to_date(self):
        worker = sync_engine.SyncWorker.__new__(sync_engine.SyncWorker)
        worker.cancel_event = threading.Event()
        worker.q = queue.Queue()
        worker.platform = FakePlatform()
        modified = "2025-01-02T03:04:05Z"

        with tempfile.TemporaryDirectory() as temp_dir:
            module_dir = os.path.join(temp_dir, "Course", "Module")
            os.makedirs(module_dir)
            with open(os.path.join(module_dir, "Lecture.pdf"), "wb") as file:
                file.write(b"existing file")

            pending, up_to_date = worker.scan_modules(
                "course-id",
                "Course",
                [{
                    "Title": "Module",
                    "Topics": [{
                        "TopicId": 42,
                        "Title": "Lecture",
                        "Url": "lecture.pdf",
                        "LastModifiedDate": modified,
                    }],
                }],
                os.path.join(temp_dir, "Course"),
                {"42": modified},
                [],
            )

        self.assertEqual(pending, [])
        self.assertEqual(up_to_date, 1)

    def test_ignored_manifest_record_still_skips_topic(self):
        worker = sync_engine.SyncWorker.__new__(sync_engine.SyncWorker)
        worker.cancel_event = threading.Event()
        worker.q = queue.Queue()
        worker.platform = FakePlatform()
        modified = "2025-01-02T03:04:05Z"

        pending, up_to_date = worker.scan_modules(
            "course-id",
            "Course",
            [{
                "Title": "Module",
                "Topics": [{
                    "TopicId": 42,
                    "Title": "Lecture",
                    "Url": "lecture.pdf",
                    "LastModifiedDate": modified,
                }],
            }],
            os.path.join("unused", "Course"),
            {"42": {"mod_date": modified, "ignored": True, "title": "Lecture"}},
            [],
        )

        self.assertEqual(pending, [])
        self.assertEqual(up_to_date, 1)

    def test_existing_config_format_still_loads(self):
        existing_config = {"target_dir": "courses", "excluded_courses": ["123"]}
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = os.path.join(temp_dir, "config.json")
            with open(config_path, "w", encoding="utf-8") as file:
                json.dump(existing_config, file)

            with patch.object(storage, "CONFIG_FILE", config_path):
                loaded = storage.load_config()

        self.assertEqual(loaded["target_dir"], "courses")
        self.assertEqual(loaded["excluded_courses"], ["123"])

    def test_windows_platform_keeps_internet_shortcut_format(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            shortcut_path = os.path.join(temp_dir, "Link.url")
            windows.WindowsPlatform().write_web_link(shortcut_path, "https://example.test/course")

            with open(shortcut_path, "r", encoding="utf-8") as file:
                self.assertEqual(file.read(), "[InternetShortcut]\nURL=https://example.test/course\n")

    def test_windows_login_process_uses_new_entry_point(self):
        expected_entry_point = SRC_DIR / "main.py"
        with patch.object(windows.subprocess, "Popen") as popen:
            windows.WindowsPlatform().launch_login_process()

        command = popen.call_args.args[0]
        self.assertEqual(command[1], str(expected_entry_point))
        self.assertEqual(command[2], "--login")

    def test_dpapi_does_not_fall_back_to_plaintext_off_windows(self):
        with patch.object(windows.sys, "platform", "linux"):
            with self.assertRaises(RuntimeError):
                windows._dpapi_encrypt(b"session")

    def test_scan_does_not_create_directories_for_pending_items(self):
        worker = sync_engine.SyncWorker.__new__(sync_engine.SyncWorker)
        worker.cancel_event = threading.Event()
        worker.q = queue.Queue()
        worker.platform = FakePlatform()

        with tempfile.TemporaryDirectory() as temp_dir:
            course_dir = os.path.join(temp_dir, "Course")
            pending, up_to_date = worker.scan_modules(
                "course-id",
                "Course",
                [{
                    "Title": "Module",
                    "Topics": [{
                        "TopicId": 42,
                        "Title": "Lecture",
                        "Url": "lecture.pdf",
                        "LastModifiedDate": "2025-01-02T03:04:05Z",
                    }],
                }],
                course_dir,
                {},
                [],
            )

            self.assertEqual(len(pending), 1)
            self.assertEqual(up_to_date, 0)
            self.assertFalse(os.path.exists(os.path.dirname(pending[0]["planned_file"])))

    def test_failed_course_scan_is_not_reported_as_up_to_date(self):
        messages = queue.Queue()
        with tempfile.TemporaryDirectory() as temp_dir:
            worker = sync_engine.SyncWorker(messages, temp_dir, [], threading.Event(), FakePlatform())
            with patch.object(sync_engine, "create_authenticated_session", return_value=(FailedTocSession(), None)):
                with patch.object(
                    sync_engine,
                    "get_enrolled_courses",
                    return_value=([{"OrgUnit": {"Id": 123, "Name": "Course", "Code": "C1"}}], None),
                ):
                    worker.run()

            queued = []
            while not messages.empty():
                queued.append(messages.get_nowait())

            done_message = next(payload for kind, payload in queued if kind == "done")
            status_messages = [payload for kind, payload in queued if kind == "status"]
            self.assertIn("Scan incomplete", done_message)
            self.assertNotIn("All files are up to date", done_message)
            self.assertIn("Scan incomplete.", status_messages)
            self.assertEqual(os.listdir(temp_dir), [])

    def test_run_reads_existing_manifest_before_scheduling_downloads(self):
        messages = queue.Queue()
        modified = "2025-01-02T03:04:05Z"
        with tempfile.TemporaryDirectory() as temp_dir:
            course_dir = os.path.join(temp_dir, "C1_Course")
            module_dir = os.path.join(course_dir, "Module")
            os.makedirs(module_dir)
            file_path = os.path.join(module_dir, "Lecture.pdf")
            with open(file_path, "wb") as file:
                file.write(b"existing file")
            manifest_path = os.path.join(course_dir, ".sync_manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as file:
                json.dump({
                    "42": {
                        "mod_date": modified,
                        "file_path": file_path,
                        "filename": "Lecture.pdf",
                        "size": os.path.getsize(file_path),
                    },
                }, file)

            worker = sync_engine.SyncWorker(
                messages,
                temp_dir,
                [],
                threading.Event(),
                FakePlatform(),
            )
            with patch.object(
                sync_engine,
                "create_authenticated_session",
                return_value=(CourseContentsSession(), None),
            ):
                with patch.object(
                    sync_engine,
                    "get_enrolled_courses",
                    return_value=([{"OrgUnit": {"Id": 123, "Name": "Course", "Code": "C1"}}], None),
                ):
                    worker.run()

            queued = []
            while not messages.empty():
                queued.append(messages.get_nowait())

        self.assertNotIn("file_downloading", [kind for kind, _ in queued])
        self.assertTrue(any(kind == "done" and "up to date" in payload for kind, payload in queued))

    def test_atomic_manifest_write_preserves_old_file_on_serialization_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = os.path.join(temp_dir, ".sync_manifest.json")
            original = {"legacy-topic": "old-date"}
            with open(manifest_path, "w", encoding="utf-8") as file:
                json.dump(original, file)

            with self.assertRaises(TypeError):
                storage.write_json_atomic(manifest_path, {"invalid": object()})

            with open(manifest_path, "r", encoding="utf-8") as file:
                self.assertEqual(json.load(file), original)
            self.assertEqual(os.listdir(temp_dir), [".sync_manifest.json"])


if __name__ == "__main__":
    unittest.main()
