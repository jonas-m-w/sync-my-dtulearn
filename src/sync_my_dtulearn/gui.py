import json
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from .brightspace import create_authenticated_session, get_authenticated_session, get_enrolled_courses
from .storage import DEFAULT_TARGET_DIR, load_config, save_config, write_json_atomic
from .sync_engine import SyncWorker


class IgnoredItemsReviewDialog(tk.Toplevel):
    def __init__(self, parent, ignored_items, platform):
        super().__init__(parent)
        self.platform = platform
        self.title("Sync-My-DTULearn v1.2.0 - Review Ignored Files")
        self.geometry("720x460")
        self.minsize(580, 360)
        self.transient(parent)
        self.grab_set()

        self.platform.set_window_icon(self)

        self.ignored_items = ignored_items
        self.check_vars = {}

        self.create_widgets()

    def create_widgets(self):
        header_frame = ttk.Frame(self, padding="10")
        header_frame.pack(fill=tk.X)

        lbl_title = ttk.Label(
            header_frame,
            text="Currently Ignored Files in Download Directory:",
            font=("Helvetica", 10, "bold")
        )
        lbl_title.pack(anchor="w")

        lbl_desc = ttk.Label(
            header_frame,
            text="Uncheck items that you want to re-enable (un-ignore) so they will download during the next sync:",
            font=("Helvetica", 9)
        )
        lbl_desc.pack(anchor="w", pady=(3, 0))

        btn_box = ttk.Frame(self, padding="10 5")
        btn_box.pack(fill=tk.X)

        ttk.Button(btn_box, text="Keep All Ignored", command=self.select_all).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_box, text="Un-ignore All", command=self.deselect_all).pack(side=tk.LEFT)

        list_container = ttk.Frame(self, padding="10")
        list_container.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(list_container, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_container, orient=tk.VERTICAL, command=canvas.yview)
        scroll_frame = ttk.Frame(canvas)

        scroll_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        for idx, item in enumerate(self.ignored_items):
            var = tk.BooleanVar(value=True)
            self.check_vars[idx] = (var, item)

            item_frame = ttk.Frame(scroll_frame, padding="2 4")
            item_frame.pack(fill=tk.X, anchor="w")

            cb = ttk.Checkbutton(item_frame, variable=var)
            cb.pack(side=tk.LEFT, padx=(0, 5))

            txt_label = f"[{item['course_folder']}] {item['title']}"
            lbl = tk.Label(item_frame, text=txt_label, fg="#2563eb", font=("Consolas", 8), anchor="w", justify=tk.LEFT)
            lbl.pack(side=tk.LEFT, fill=tk.X)

        bottom_frame = ttk.Frame(self, padding="10")
        bottom_frame.pack(fill=tk.X)

        ttk.Button(bottom_frame, text="Save Changes", command=self.save_changes).pack(side=tk.RIGHT, padx=(5, 0))
        ttk.Button(bottom_frame, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)

    def select_all(self):
        for var, _ in self.check_vars.values():
            var.set(True)

    def deselect_all(self):
        for var, _ in self.check_vars.values():
            var.set(False)

    def save_changes(self):
        unignored_count = 0
        manifests_to_update = {}

        for var, item in self.check_vars.values():
            if not var.get():
                m_path = item["manifest_path"]
                if m_path not in manifests_to_update:
                    try:
                        with open(m_path, "r", encoding="utf-8") as f:
                            manifests_to_update[m_path] = json.load(f)
                    except Exception:
                        manifests_to_update[m_path] = {}

                topic_id = item["topic_id"]
                manifest = manifests_to_update[m_path]
                if topic_id in manifest:
                    del manifest[topic_id]
                    unignored_count += 1

        for m_path, updated_manifest in manifests_to_update.items():
            try:
                write_json_atomic(m_path, updated_manifest)
            except OSError as e:
                messagebox.showerror("Could Not Update Ignored Items", f"Failed to save {m_path}:\n{e}")
                return

        if unignored_count > 0:
            messagebox.showinfo("Ignored List Updated", f"{unignored_count} item(s) un-ignored. They will download on your next sync.")
        else:
            messagebox.showinfo("No Changes", "No files were un-ignored.")
        self.destroy()

class FailedItemsDialog(tk.Toplevel):
    def __init__(self, parent, failed_items, course_dirs, platform):
        super().__init__(parent)
        self.platform = platform
        self.title("Sync-My-DTULearn v1.2.0 - Sync Issues Review")
        self.geometry("720x460")
        self.minsize(580, 360)
        self.transient(parent)
        self.grab_set()

        self.platform.set_window_icon(self)

        self.failed_items = failed_items
        self.course_dirs = course_dirs
        self.check_vars = {}

        self.create_widgets()

    def create_widgets(self):
        header_frame = ttk.Frame(self, padding="10")
        header_frame.pack(fill=tk.X)

        lbl_title = ttk.Label(
            header_frame,
            text="The following items could not be downloaded or had errors:",
            font=("Helvetica", 10, "bold")
        )
        lbl_title.pack(anchor="w")

        lbl_desc = ttk.Label(
            header_frame,
            text="Select items you would like to permanently ignore in future scans (treated as up-to-date):",
            font=("Helvetica", 9)
        )
        lbl_desc.pack(anchor="w", pady=(3, 0))

        btn_box = ttk.Frame(self, padding="10 5")
        btn_box.pack(fill=tk.X)

        ttk.Button(btn_box, text="Select All", command=self.select_all).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_box, text="Deselect All", command=self.deselect_all).pack(side=tk.LEFT)

        list_container = ttk.Frame(self, padding="10")
        list_container.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(list_container, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_container, orient=tk.VERTICAL, command=canvas.yview)
        scroll_frame = ttk.Frame(canvas)

        scroll_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        for idx, item in enumerate(self.failed_items):
            var = tk.BooleanVar(value=False)
            self.check_vars[idx] = (var, item)

            item_frame = ttk.Frame(scroll_frame, padding="2 4")
            item_frame.pack(fill=tk.X, anchor="w")

            cb = ttk.Checkbutton(item_frame, variable=var)
            cb.pack(side=tk.LEFT, padx=(0, 5))

            color_code = "#dc2626" if item.get("color") == "red" else "#d97706"
            txt_label = f"[{item['course_name']}] {item['title']}  —  {item['reason']}"
            lbl = tk.Label(item_frame, text=txt_label, fg=color_code, font=("Consolas", 8), anchor="w", justify=tk.LEFT)
            lbl.pack(side=tk.LEFT, fill=tk.X)

        bottom_frame = ttk.Frame(self, padding="10")
        bottom_frame.pack(fill=tk.X)

        ttk.Button(bottom_frame, text="Ignore Selected in Future", command=self.save_ignored).pack(side=tk.RIGHT, padx=(5, 0))
        ttk.Button(bottom_frame, text="Close Without Ignoring", command=self.destroy).pack(side=tk.RIGHT)

    def select_all(self):
        for var, _ in self.check_vars.values():
            var.set(True)

    def deselect_all(self):
        for var, _ in self.check_vars.values():
            var.set(False)

    def save_ignored(self):
        ignored_count = 0
        grouped_by_course = {}

        for var, item in self.check_vars.values():
            if var.get():
                cid = item["course_id"]
                grouped_by_course.setdefault(cid, []).append(item)
                ignored_count += 1

        for cid, items in grouped_by_course.items():
            c_dir = self.course_dirs.get(cid)
            if not c_dir:
                continue

            manifest_path = os.path.join(c_dir, ".sync_manifest.json")
            manifest = {}
            if os.path.exists(manifest_path):
                try:
                    with open(manifest_path, "r", encoding="utf-8") as f:
                        manifest = json.load(f)
                except Exception:
                    manifest = {}

            for it in items:
                topic_id = it["topic_id"]
                manifest[topic_id] = {
                    "mod_date": it.get("remote_mod", "ignored"),
                    "ignored": True,
                    "title": it["title"],
                }

            write_json_atomic(manifest_path, manifest)

        messagebox.showinfo("Ignored Updated", f"{ignored_count} item(s) will be ignored in future scans.")
        self.destroy()

class DTUSyncApp(tk.Tk):
    def __init__(self, platform):
        super().__init__()
        self.platform = platform
        self.title("Sync-My-DTULearn v1.2.0")
        self.geometry("780x760")
        self.minsize(680, 580)

        self.platform.set_window_icon(self, default=True)

        self.config_data = load_config()
        self.msg_queue = queue.Queue()
        self.total_downloaded = 0
        self.course_vars = {}

        self.sync_cancel_event = threading.Event()
        self.worker = None

        self.create_widgets()
        self.after(100, self.process_queue)

        threading.Thread(target=self.check_auth_status_manual, daemon=True).start()

    def create_widgets(self):
        # 1. Settings & Directory
        settings_frame = ttk.LabelFrame(self, text="Settings & Directory", padding="10")
        settings_frame.pack(fill=tk.X, padx=10, pady=(10, 5))

        lbl_dir = ttk.Label(settings_frame, text="Download Folder:")
        lbl_dir.grid(row=0, column=0, sticky=tk.W, padx=(0, 5))

        self.var_dir = tk.StringVar(value=self.config_data["target_dir"])
        ent_dir = ttk.Entry(settings_frame, textvariable=self.var_dir)
        ent_dir.grid(row=0, column=1, sticky="ew", padx=5)

        btn_browse = ttk.Button(settings_frame, text="Browse...", command=self.browse_directory)
        btn_browse.grid(row=0, column=2, padx=(5, 0))
        settings_frame.columnconfigure(1, weight=1)

        # 2. Course Selection Checklist
        courses_box = ttk.LabelFrame(self, text="Course Selection (Uncheck to Exclude)", padding="10")
        courses_box.pack(fill=tk.X, padx=10, pady=5)

        container = ttk.Frame(courses_box)
        container.pack(fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(container, height=110, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(container, orient=tk.VERTICAL, command=self.canvas.yview)
        self.scrollable_frame = ttk.Frame(self.canvas)

        self.scrollable_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )
        self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.lbl_courses_empty = ttk.Label(self.scrollable_frame, text="Log in or click 'Start Sync' to populate courses...")
        self.lbl_courses_empty.pack(anchor="w")

        # 3. Actions Toolbar
        toolbar = ttk.Frame(self, padding="10")
        toolbar.pack(fill=tk.X, padx=5)

        self.btn_login = ttk.Button(toolbar, text="Log In to DTU Learn", command=self.trigger_login)
        self.btn_login.pack(side=tk.LEFT, padx=(0, 10))

        # Status Badge Frame
        status_badge_frame = ttk.Frame(toolbar)
        status_badge_frame.pack(side=tk.LEFT, padx=(0, 10))

        self.lbl_auth_badge = tk.Label(
            status_badge_frame,
            text="● Checking...",
            font=("Helvetica", 9, "bold"),
            fg="#888888",
            padx=4,
        )
        self.lbl_auth_badge.pack(side=tk.LEFT)

        self.btn_check_auth = ttk.Button(
            status_badge_frame,
            text="Check Status",
            width=11,
            command=self.trigger_manual_auth_check
        )
        self.btn_check_auth.pack(side=tk.LEFT, padx=(4, 0))

        # Review and un-ignore previously ignored files
        self.btn_review_ignored = ttk.Button(
            toolbar,
            text="Ignored Files",
            width=13,
            command=self.open_ignored_review_dialog
        )
        self.btn_review_ignored.pack(side=tk.LEFT, padx=(0, 10))

        # Start & Stop Buttons
        self.btn_sync = ttk.Button(toolbar, text="Start Sync", command=self.start_sync)
        self.btn_sync.pack(side=tk.LEFT, padx=(0, 5))

        self.btn_stop = ttk.Button(toolbar, text="Stop Sync", command=self.stop_sync, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT)

        # Counter display frame
        counter_frame = ttk.Frame(toolbar)
        counter_frame.pack(side=tk.RIGHT)

        self.lbl_counter = ttk.Label(counter_frame, text="Files downloaded: 0", font=("Helvetica", 9, "bold"))
        self.lbl_counter.pack(anchor="e")

        self.lbl_pending = ttk.Label(
            counter_frame,
            text="Pending download: -",
            font=("Helvetica", 8, "italic"),
            foreground="#555555"
        )
        self.lbl_pending.pack(anchor="e")

        # 4. Status & Progress Bars (Total + Per-File with Speed)
        status_frame = ttk.Frame(self, padding="10")
        status_frame.pack(fill=tk.X, padx=5)

        self.lbl_status = ttk.Label(status_frame, text="Ready.", anchor="w")
        self.lbl_status.pack(fill=tk.X, pady=(0, 2))

        # Total Progress Bar
        self.progress = ttk.Progressbar(status_frame, orient=tk.HORIZONTAL, mode="determinate")
        self.progress.pack(fill=tk.X, pady=(0, 4))

        # Current File Label & Speed/Size Info
        file_info_frame = ttk.Frame(status_frame)
        file_info_frame.pack(fill=tk.X, pady=(2, 2))

        self.lbl_current_file = ttk.Label(file_info_frame, text="", font=("Helvetica", 8, "italic"), foreground="#444")
        self.lbl_current_file.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.lbl_file_speed = ttk.Label(file_info_frame, text="", font=("Helvetica", 8), foreground="#2563eb")
        self.lbl_file_speed.pack(side=tk.RIGHT)

        # Single File Progress Bar
        self.file_progress = ttk.Progressbar(status_frame, orient=tk.HORIZONTAL, mode="determinate")
        self.file_progress.pack(fill=tk.X)

        # 5. Activity Log (with Color Tagging)
        log_frame = ttk.LabelFrame(self, text="Activity Log", padding="10")
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        self.txt_log = scrolledtext.ScrolledText(log_frame, wrap=tk.WORD, font=("Consolas", 9))
        self.txt_log.pack(fill=tk.BOTH, expand=True)

        self.txt_log.tag_config("normal", foreground="#1e293b")
        self.txt_log.tag_config("green", foreground="#16a34a")
        self.txt_log.tag_config("orange", foreground="#d97706")
        self.txt_log.tag_config("red", foreground="#dc2626")

    def browse_directory(self):
        chosen = filedialog.askdirectory(initialdir=self.var_dir.get(), title="Select Download Folder")
        if chosen:
            self.var_dir.set(chosen)
            self.config_data["target_dir"] = chosen
            save_config(self.config_data)

    def open_ignored_review_dialog(self):
        """Scans all course manifests in the target directory for ignored items and opens the review dialog."""
        target_dir = self.var_dir.get().strip() or DEFAULT_TARGET_DIR
        if not os.path.exists(target_dir):
            messagebox.showinfo("Ignored Files", "Download directory does not exist yet. Run a sync first.")
            return

        ignored_items = []
        try:
            for item in os.listdir(target_dir):
                course_path = os.path.join(target_dir, item)
                if not os.path.isdir(course_path):
                    continue
                m_path = os.path.join(course_path, ".sync_manifest.json")
                if os.path.isfile(m_path):
                    try:
                        with open(m_path, "r", encoding="utf-8") as f:
                            manifest = json.load(f)
                        for topic_id, data in manifest.items():
                            if isinstance(data, dict) and data.get("ignored", False):
                                ignored_items.append({
                                    "course_folder": item,
                                    "topic_id": topic_id,
                                    "title": data.get("title", f"Topic #{topic_id}"),
                                    "manifest_path": m_path,
                                })
                    except Exception:
                        pass
        except Exception as e:
            messagebox.showerror("Error", f"Failed scanning course manifests:\n{e}")
            return

        if not ignored_items:
            messagebox.showinfo("Ignored Files", "There are currently no files marked as ignored in your download folders.")
            return

        IgnoredItemsReviewDialog(self, ignored_items, self.platform)

    def trigger_manual_auth_check(self):
        self.btn_check_auth.config(state=tk.DISABLED)
        self.lbl_auth_badge.config(text="● Checking...", fg="#888888")
        threading.Thread(target=self.check_auth_status_manual, daemon=True).start()

    def check_auth_status_manual(self):
        session, _ = create_authenticated_session(self.platform.load_session_cookies)
        items = None
        if session:
            items, _ = get_enrolled_courses(session, timeout=10)
        is_valid = items is not None
        self.msg_queue.put(("auth_status", is_valid))

        if is_valid and not self.course_vars:
            courses = [
                {
                    "id": str(it.get("OrgUnit", {}).get("Id")),
                    "name": it.get("OrgUnit", {}).get("Name"),
                    "code": it.get("OrgUnit", {}).get("Code", ""),
                }
                for it in items
            ]
            self.msg_queue.put(("course_list", courses))

        self.msg_queue.put(("auth_check_finished", None))

    def update_auth_badge(self, is_logged_in: bool):
        if is_logged_in:
            self.lbl_auth_badge.config(text="● Logged In", fg="#1b873f")
        else:
            self.lbl_auth_badge.config(text="● Not Logged In", fg="#c82333")

    def trigger_login(self):
        self.btn_login.config(state=tk.DISABLED)
        self.lbl_status.config(text="Opening sign-in window...")

        def runner():
            try:
                p = self.platform.launch_login_process()
                p.wait()

                session, err = get_authenticated_session(self.platform.load_session_cookies)
                if session:
                    self.msg_queue.put(("login_success", None))
                else:
                    self.msg_queue.put(("login_cancel", err))
            except Exception as e:
                self.msg_queue.put(("error", f"Login window process failed:\n{e}"))
                self.msg_queue.put(("login_cancel", None))

        threading.Thread(target=runner, daemon=True).start()

    def update_course_list_ui(self, courses):
        if not courses:
            return
        if self.lbl_courses_empty.winfo_exists():
            self.lbl_courses_empty.destroy()

        saved_excluded = set(self.config_data.get("excluded_courses", []))
        for c in courses:
            cid = c["id"]
            if cid in self.course_vars:
                continue

            var = tk.BooleanVar(value=cid not in saved_excluded)
            self.course_vars[cid] = var
            label = f"{c['code']} - {c['name']}" if c.get("code") else c["name"]
            cb = ttk.Checkbutton(
                self.scrollable_frame,
                text=label,
                variable=var,
                command=self.persist_excluded_courses
            )
            cb.pack(anchor="w", padx=5, pady=2)

    def persist_excluded_courses(self):
        self.config_data["excluded_courses"] = [cid for cid, var in self.course_vars.items() if not var.get()]
        save_config(self.config_data)

    def start_sync(self):
        self.btn_sync.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.sync_cancel_event.clear()

        self.total_downloaded = 0
        self.lbl_counter.config(text="Files downloaded: 0")
        self.lbl_pending.config(text="Scanning...")
        self.progress["value"] = 0
        self.file_progress["value"] = 0
        self.lbl_file_speed.config(text="")
        self.txt_log.delete("1.0", tk.END)

        target_dir = self.var_dir.get().strip() or DEFAULT_TARGET_DIR
        excluded = [cid for cid, var in self.course_vars.items() if not var.get()]

        self.worker = SyncWorker(self.msg_queue, target_dir, excluded, self.sync_cancel_event, self.platform)
        self.worker.start()

    def stop_sync(self):
        if self.worker and self.worker.is_alive():
            self.lbl_status.config(text="Stopping sync... please wait.")
            self.btn_stop.config(state=tk.DISABLED)
            self.sync_cancel_event.set()

    def process_queue(self):
        try:
            while True:
                msg_type, payload = self.msg_queue.get_nowait()

                if msg_type == "auth_status":
                    self.update_auth_badge(payload)
                elif msg_type == "auth_check_finished":
                    self.btn_check_auth.config(state=tk.NORMAL)
                elif msg_type == "status":
                    self.lbl_status.config(text=payload)
                elif msg_type == "pending_count":
                    self.lbl_pending.config(text=f"Pending download: {payload}")
                elif msg_type == "file_downloading":
                    self.lbl_current_file.config(text=payload)
                    self.lbl_file_speed.config(text="")
                    self.file_progress["value"] = 0
                elif msg_type == "chunk_progress":
                    val, max_val, speed_label = payload
                    self.file_progress["maximum"] = max_val
                    self.file_progress["value"] = val
                    self.lbl_file_speed.config(text=speed_label)
                elif msg_type == "file_counter_inc":
                    self.total_downloaded += 1
                    self.lbl_counter.config(text=f"Files downloaded: {self.total_downloaded}")
                elif msg_type == "set_max_progress":
                    self.progress["maximum"] = payload
                elif msg_type == "file_progress":
                    self.progress["value"] = payload
                elif msg_type == "course_list":
                    self.update_course_list_ui(payload)
                elif msg_type == "login_success":
                    self.btn_login.config(state=tk.NORMAL)
                    self.update_auth_badge(True)
                    self.lbl_status.config(text="Authenticated.")
                    messagebox.showinfo("Logged In", "Authentication successful! Your session is encrypted and ready.")
                    threading.Thread(target=self.check_auth_status_manual, daemon=True).start()
                elif msg_type == "login_cancel":
                    self.btn_login.config(state=tk.NORMAL)
                    self.update_auth_badge(False)
                    self.lbl_status.config(text="Login closed or canceled.")
                elif msg_type == "log":
                    if isinstance(payload, tuple):
                        text, tag = payload
                    else:
                        text, tag = payload, "normal"
                    self.txt_log.insert(tk.END, text + "\n", tag)
                    self.txt_log.see(tk.END)
                elif msg_type == "error":
                    messagebox.showerror("Sync Error", payload)
                    self.lbl_status.config(text="Sync stopped due to an error.")
                elif msg_type == "cleanup_done":
                    self.btn_sync.config(state=tk.NORMAL)
                    self.btn_stop.config(state=tk.DISABLED)
                    self.lbl_current_file.config(text="")
                    self.lbl_file_speed.config(text="")
                    self.file_progress["value"] = 0
                elif msg_type == "done":
                    if payload:
                        messagebox.showinfo("Finished", payload)
                elif msg_type == "show_failed_dialog":
                    failed_items, course_dirs = payload
                    FailedItemsDialog(self, failed_items, course_dirs, self.platform)
        except queue.Empty:
            pass

        self.after(100, self.process_queue)
