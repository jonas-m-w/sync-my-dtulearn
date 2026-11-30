import importlib.util
import json
import os
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


SOURCE_PATH = Path(__file__).resolve().parents[1] / "src" / "sync-dtu_gui.py"
SPEC = importlib.util.spec_from_file_location("sync_dtu_gui", SOURCE_PATH)
sync_dtu_gui = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync_dtu_gui)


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


class SyncHelpersTests(unittest.TestCase):
    def test_enrollment_fetch_uses_one_request_and_returns_courses(self):
        session = FakeSession()

        courses, error = sync_dtu_gui.get_enrolled_courses(session, timeout=15)

        self.assertIsNone(error)
        self.assertEqual(courses, [{"OrgUnit": {"Id": 123}}])
        self.assertEqual(session.calls, [(sync_dtu_gui.ENROLLMENTS_URL, 15)])

    def test_legacy_manifest_string_still_marks_existing_topic_up_to_date(self):
        worker = sync_dtu_gui.SyncWorker.__new__(sync_dtu_gui.SyncWorker)
        worker.cancel_event = threading.Event()
        worker.q = queue.Queue()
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

    def test_scan_does_not_create_directories_for_pending_items(self):
        worker = sync_dtu_gui.SyncWorker.__new__(sync_dtu_gui.SyncWorker)
        worker.cancel_event = threading.Event()
        worker.q = queue.Queue()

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
            worker = sync_dtu_gui.SyncWorker(messages, temp_dir, [], threading.Event())
            with patch.object(sync_dtu_gui, "create_authenticated_session", return_value=(FailedTocSession(), None)):
                with patch.object(
                    sync_dtu_gui,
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

    def test_atomic_manifest_write_preserves_old_file_on_serialization_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = os.path.join(temp_dir, ".sync_manifest.json")
            original = {"legacy-topic": "old-date"}
            with open(manifest_path, "w", encoding="utf-8") as file:
                json.dump(original, file)

            with self.assertRaises(TypeError):
                sync_dtu_gui.write_json_atomic(manifest_path, {"invalid": object()})

            with open(manifest_path, "r", encoding="utf-8") as file:
                self.assertEqual(json.load(file), original)
            self.assertEqual(os.listdir(temp_dir), [".sync_manifest.json"])


if __name__ == "__main__":
    unittest.main()
