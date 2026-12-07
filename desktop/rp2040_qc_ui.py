"""Desktop QC monitor for a Waveshare RP2040-Zero running MicroPython.

Requires Python 3 and pyserial. Run with ``python rp2040_qc_ui.py``.
"""

import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk, filedialog

try:
    import serial
    from serial.tools import list_ports
except ImportError as exc:
    raise SystemExit("缺少 pyserial。請使用 Thonny Python 執行，或安裝 requirements.txt。") from exc


HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_SCRIPT = os.path.join(HERE, "rp2040_qc_burnin.py")
DEVICE_RECORD_TIMEOUT_S = 5.0
APP_VERSION = "0.1.0-beta.1"


class MicroPythonLink:
    def __init__(self, port):
        self.ser = serial.Serial(port, 115200, timeout=0.1, write_timeout=2)
        self.rx = bytearray()
        self.ser.dtr = False
        self.ser.rts = False
        time.sleep(0.2)
        self.ser.reset_input_buffer()
        self._enter_raw_repl()

    def close(self):
        if self.ser and self.ser.is_open:
            try:
                self.ser.write(b"\x03\x02")  # stop test, return to friendly REPL
                self.ser.flush()
            except Exception:
                pass
            self.ser.close()

    def _read_until(self, needle, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            index = self.rx.find(needle)
            if index >= 0:
                end = index + len(needle)
                result = bytes(self.rx[:end])
                del self.rx[:end]
                return result
            chunk = self.ser.read(128)
            if chunk:
                self.rx.extend(chunk)
        raise TimeoutError("序列埠逾時，沒有收到 RP2040 回應。")

    def _read_exact(self, count, timeout=3):
        deadline = time.monotonic() + timeout
        while len(self.rx) < count and time.monotonic() < deadline:
            chunk = self.ser.read(max(1, count - len(self.rx)))
            if chunk:
                self.rx.extend(chunk)
        if len(self.rx) < count:
            raise TimeoutError("等待 MicroPython raw REPL 回應逾時。")
        result = bytes(self.rx[:count])
        del self.rx[:count]
        return result

    def _enter_raw_repl(self):
        # Interrupt a running user program (including an infinite LED loop),
        # then switch the CDC console to raw mode without resetting the board.
        self.ser.write(b"\x03\x03")
        self.ser.flush()
        time.sleep(0.12)
        self.ser.reset_input_buffer()
        self.ser.write(b"\x01")
        response = self._read_until(b"raw REPL; CTRL-B to exit\r\n>", timeout=5)
        if b"raw REPL; CTRL-B to exit\r\n>" not in response:
            raise RuntimeError("無法進入 MicroPython raw REPL。")

    def _send_raw(self, source):
        data = source.encode("utf-8") if isinstance(source, str) else source
        self.ser.write(b"\x05A\x01")  # negotiate raw-paste mode
        response = self._read_exact(2, timeout=2)
        if response == b"R\x01":
            window_size = int.from_bytes(self._read_exact(2), "little")
            remaining = window_size
            offset = 0
            while offset < len(data):
                if remaining == 0:
                    ack = self._read_exact(1, timeout=5)
                    if ack != b"\x01":
                        raise RuntimeError("MicroPython raw-paste 傳輸中止。")
                    remaining += window_size
                part = data[offset:offset + remaining]
                self.ser.write(part)
                offset += len(part)
                remaining -= len(part)
            self.ser.write(b"\x04")
            # A full final window can leave one flow-control ACK queued ahead
            # of the end-of-paste marker, so consume through the marker.
            ack = self._read_until(b"\x04", timeout=5)
            if not ack.endswith(b"\x04"):
                raise RuntimeError("MicroPython 沒有確認程式傳輸完成。")
        elif response == b"R\x00":
            # Firmware supports raw REPL but not raw-paste; use its 256-byte
            # line buffer protocol with a short pause between chunks.
            for offset in range(0, len(data), 256):
                self.ser.write(data[offset:offset + 256])
                time.sleep(0.01)
            self.ser.write(b"\x04")
        else:
            raise RuntimeError("MicroPython raw REPL 協商失敗：{}".format(repr(response)))

    def execute_and_wait(self, source, timeout=5):
        self._send_raw(source)
        stdout = bytearray()
        stderr = bytearray()
        for target in (stdout, stderr):
            target.extend(self._read_until(b"\x04", timeout=timeout).split(b"\x04", 1)[0])
        self._read_until(b">", timeout=2)
        return bytes(stdout), bytes(stderr)

    def start(self, duration_s):
        self._send_raw("run({})\n".format(int(duration_s)))

    def stop(self):
        self.ser.write(b"\x03")
        self.ser.flush()


class DeviceWorker(threading.Thread):
    def __init__(self, port, events):
        super().__init__(daemon=True)
        self.port = port
        self.events = events
        self.commands = queue.Queue()
        self.link = None
        self.running_test = False
        self.closed = False
        self.partial = bytearray()
        self.eot_count = 0
        self.last_record_at = None

    def command(self, name, value=None):
        self.commands.put((name, value))

    def _event(self, name, value=None):
        self.events.put((name, value))

    def _handle_bytes(self, chunk):
        for byte in chunk:
            if byte == 4:
                self.eot_count += 1
                if self.eot_count >= 2:
                    self.running_test = False
                    self._event("run_done")
                    self.eot_count = 0
                continue
            if byte in (0, 1):
                continue
            if byte == 10:
                line = bytes(self.partial).replace(b"\r", b"").decode("utf-8", "replace")
                self.partial.clear()
                parsed = self._extract_records(line)
                if parsed:
                    self.last_record_at = time.monotonic()
                    for record in parsed:
                        self._event("record", record)
                elif line.strip() and line.strip() not in ("OK", ">", "="):
                    self._event("log", line.strip())
                continue
            if len(self.partial) < 4096:
                self.partial.append(byte)

    def run(self):
        try:
            self.link = MicroPythonLink(self.port)
            with open(BOARD_SCRIPT, "r", encoding="utf-8-sig") as file:
                source = file.read()
            stdout, stderr = self.link.execute_and_wait(source, timeout=8)
            if stderr.strip():
                raise RuntimeError(stderr.decode("utf-8", "replace"))
            self._event("connected", self.port)
            out, err = self.link.execute_and_wait("snapshot()\n", timeout=5)
            if err.strip():
                raise RuntimeError(err.decode("utf-8", "replace"))
            for record in self._read_snapshot(out):
                self._event("record", record)
            self._event("log", "已載入板端診斷；沒有覆寫板上 main.py。")

            while not self.closed:
                try:
                    name, value = self.commands.get_nowait()
                    if name == "start" and not self.running_test:
                        self.eot_count = 0
                        self.partial.clear()
                        self.last_record_at = time.monotonic()
                        self.link.start(value)
                        self.running_test = True
                        self._event("started", value)
                    elif name == "stop" and self.running_test:
                        self.link.stop()
                        self._event("log", "已送出停止命令；等待板端安全關閉 LED。")
                    elif name == "close":
                        self.closed = True
                except queue.Empty:
                    pass
                if self.running_test:
                    chunk = self.link.ser.read(256)
                    if chunk:
                        self._handle_bytes(chunk)
                    elif (self.last_record_at is not None and
                          time.monotonic() - self.last_record_at > DEVICE_RECORD_TIMEOUT_S):
                        raise RuntimeError(
                            "燒機期間超過 {:.0f} 秒未收到板端狀態；裝置可能已 Reset、拔除或 USB 重新連線。"
                            .format(DEVICE_RECORD_TIMEOUT_S)
                        )
                else:
                    time.sleep(0.04)
        except Exception as exc:
            self._event("error", str(exc))
        finally:
            if self.link:
                self.link.close()
            self._event("closed")

    @staticmethod
    def _read_snapshot(output):
        text = output.decode("utf-8", "replace")
        records = DeviceWorker._extract_records(text)
        records = [record for record in records if record.get("type") in ("snapshot", "metrics")]
        if any(record.get("type") == "snapshot" for record in records):
            return records
        raise RuntimeError("板子沒有回傳狀態資料：" + text[-300:])

    @staticmethod
    def _extract_records(text):
        # USB CDC can truncate the "QC:" prefix or concatenate records around
        # a short-buffer boundary. Scan for every self-contained typed JSON
        # object, even when the diagnostic prefix itself was lost.
        records = []
        decoder = json.JSONDecoder()
        offset = 0
        while True:
            start = text.find("{", offset)
            if start < 0:
                break
            try:
                value, end = decoder.raw_decode(text[start:])
                if isinstance(value, dict) and "type" in value:
                    records.append(value)
                offset = start + max(1, end)
            except json.JSONDecodeError:
                offset = start + 1
        return records

    @staticmethod
    def _parse_record(line):
        records = DeviceWorker._extract_records(line)
        return records[-1] if records else None


class QCApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("RP2040-Zero QC / Burn-in Monitor v{}".format(APP_VERSION))
        self.geometry("980x720")
        self.minsize(860, 620)
        self.configure(bg="#f3f6fa")
        self.events = queue.Queue()
        self.worker = None
        self.records = []
        self.tests = {}
        self.started_at = None
        self.qc_active = False
        self.duration_s = 0
        self.machine_result = None
        self._build_ui()
        self.refresh_ports()
        self.after(150, self._poll_events)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background="#f3f6fa")
        style.configure("Card.TFrame", background="white")
        style.configure("TLabel", background="#f3f6fa", foreground="#1f2937", font=("Segoe UI", 10))
        style.configure("CardValue.TLabel", background="white", foreground="#111827", font=("Segoe UI", 17, "bold"))
        style.configure("CardTitle.TLabel", background="white", foreground="#64748b", font=("Segoe UI", 9))
        style.configure("Treeview", rowheight=25, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

        header = ttk.Frame(self, padding=(16, 14))
        header.pack(fill="x")
        ttk.Label(header, text="RP2040-Zero QC", font=("Segoe UI", 20, "bold")).pack(side="left")
        self.connection_var = tk.StringVar(value="未連線")
        ttk.Label(header, textvariable=self.connection_var).pack(side="right", padx=8)

        controls = ttk.Frame(self, padding=(16, 0, 16, 12))
        controls.pack(fill="x")
        ttk.Label(controls, text="序列埠").pack(side="left")
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(controls, textvariable=self.port_var, width=16, state="readonly")
        self.port_combo.pack(side="left", padx=(8, 4))
        ttk.Button(controls, text="重新掃描", command=self.refresh_ports).pack(side="left", padx=4)
        self.connect_button = ttk.Button(controls, text="連線並讀取狀態", command=self.connect)
        self.connect_button.pack(side="left", padx=8)
        ttk.Label(controls, text="燒機時間（分鐘）").pack(side="left", padx=(16, 6))
        self.minutes_var = tk.StringVar(value="10")
        ttk.Spinbox(controls, from_=1, to=1440, textvariable=self.minutes_var, width=6).pack(side="left")
        self.start_button = ttk.Button(controls, text="開始 QC 燒機", command=self.start_test, state="disabled")
        self.start_button.pack(side="left", padx=(12, 4))
        self.stop_button = ttk.Button(controls, text="停止", command=self.stop_test, state="disabled")
        self.stop_button.pack(side="left", padx=4)
        ttk.Button(controls, text="匯出報告", command=self.export_report).pack(side="right")

        self.identity_var = tk.StringVar(value="尚未讀取裝置資料")
        ttk.Label(self, textvariable=self.identity_var, padding=(18, 0, 18, 12)).pack(fill="x")

        cards = ttk.Frame(self, padding=(12, 0, 12, 8))
        cards.pack(fill="x")
        self.metrics = {}
        for col, (key, title) in enumerate((
            ("cpu_temp_c", "晶片溫度估值"), ("cpu_hz", "CPU 頻率"),
            ("ram_free", "可用 RAM"), ("flash_free", "Flash 檔案空間"),
            ("elapsed_s", "燒機時間"), ("loop_count", "運算迴圈"),
        )):
            card = ttk.Frame(cards, style="Card.TFrame", padding=(12, 10))
            card.grid(row=col // 3, column=col % 3, sticky="nsew", padx=4, pady=4)
            cards.columnconfigure(col % 3, weight=1)
            ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
            value = tk.StringVar(value="—")
            ttk.Label(card, textvariable=value, style="CardValue.TLabel").pack(anchor="w", pady=(4, 0))
            self.metrics[key] = value

        middle = ttk.Frame(self, padding=(16, 0, 16, 8))
        middle.pack(fill="both", expand=True)
        left = ttk.Frame(middle)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        ttk.Label(left, text="QC 項目", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 5))
        self.checks = ttk.Treeview(left, columns=("status", "detail"), show="headings", height=7)
        self.checks.heading("status", text="結果")
        self.checks.heading("detail", text="說明")
        self.checks.column("status", width=95, stretch=False)
        self.checks.column("detail", width=390)
        self.checks.pack(fill="both", expand=True)
        self.check_ids = {}
        for name, label, detail in (
            ("identity", "晶片識別", "唯一識別碼與韌體資訊"),
            ("ram_integrity", "RAM 圖樣測試", "反覆寫入／讀回 2 KiB RAM 區塊"),
            ("flash_readback", "Flash 讀寫", "單次寫入、讀回驗證並移除暫存檔"),
            ("cpu_load", "CPU 壓力", "持續整數運算與 rolling checksum"),
            ("ws2812_command", "內建 RGB LED", "GPIO16 WS2812 命令；需肉眼確認發光"),
            ("temperature_limit", "溫度保護", "晶片溫度估值達 80°C 即停止"),
        ):
            iid = self.checks.insert("", "end", values=("待測", detail))
            self.check_ids[name] = iid
        right = ttk.Frame(middle, width=260)
        right.pack(side="right", fill="y")
        ttk.Label(right, text="操作員確認", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 5))
        self.led_visible = tk.BooleanVar(value=False)
        ttk.Checkbutton(right, text="我看見 RGB LED 依序變色", variable=self.led_visible,
                        command=self._update_overall).pack(anchor="w", pady=4)
        self.overall_var = tk.StringVar(value="等待連線")
        self.overall_label = ttk.Label(right, textvariable=self.overall_var,
                                       font=("Segoe UI", 13, "bold"), wraplength=240)
        self.overall_label.pack(anchor="w", pady=(12, 6))
        self.progress = ttk.Progressbar(right, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=5)
        self.progress_var = tk.StringVar(value="尚未執行")
        ttk.Label(right, textvariable=self.progress_var, wraplength=245).pack(anchor="w", pady=3)
        note = ("限制：沒有板載電壓分壓器，不能讀取 VSYS/USB 電壓。\n"
                "不掃描外接 GPIO，避免影響外接電路。\n"
                "Flash 僅做一次 512-byte 暫存檔讀寫；不擦除韌體，也不覆寫 main.py。")
        ttk.Label(right, text=note, wraplength=250, foreground="#475569").pack(anchor="w", pady=(14, 0))

        log_frame = ttk.Frame(self, padding=(16, 0, 16, 14))
        log_frame.pack(fill="both")
        ttk.Label(log_frame, text="測試紀錄", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 5))
        self.log = tk.Text(log_frame, height=8, wrap="word", font=("Consolas", 9),
                           bg="#111827", fg="#d1fae5", insertbackground="white", state="disabled")
        self.log.pack(fill="both")

    def refresh_ports(self):
        ports = list(list_ports.comports())
        values = ["{} — {}".format(p.device, p.description or "USB serial") for p in ports]
        self.port_combo["values"] = values
        if values:
            self.port_var.set(values[0])
        else:
            self.port_var.set("")
        self._log("掃描到 {} 個序列埠。".format(len(values)))

    def _port_name(self):
        return self.port_var.get().split(" — ", 1)[0].strip()

    def connect(self):
        if self.worker and self.worker.is_alive():
            self._log("目前已有連線。")
            return
        if not self._port_name():
            messagebox.showwarning("找不到序列埠", "請確認板子已連接，然後按「重新掃描」。")
            return
        self.connect_button.configure(state="disabled")
        self.connection_var.set("連線中…")
        self.overall_var.set("讀取裝置狀態中…")
        self.worker = DeviceWorker(self._port_name(), self.events)
        self.worker.start()

    def start_test(self):
        if not self.worker or not self.worker.is_alive():
            messagebox.showwarning("尚未連線", "先連線並讀取板子狀態。")
            return
        try:
            minutes = float(self.minutes_var.get())
            if not 1 <= minutes <= 1440:
                raise ValueError
        except ValueError:
            messagebox.showwarning("時間格式錯誤", "燒機時間請輸入 1 到 1440 分鐘。")
            return
        self.duration_s = int(minutes * 60)
        self.qc_active = True
        self.started_at = time.monotonic()
        self.machine_result = None
        self.led_visible.set(False)
        self.progress.configure(value=0)
        for key in ("ram_integrity", "flash_readback", "cpu_load", "ws2812_command", "temperature_limit"):
            iid = self.check_ids[key]
            old = self.checks.item(iid, "values")
            self.checks.item(iid, values=("測試中" if key == "cpu_load" else "待測", old[1]))
        self.worker.command("start", self.duration_s)
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")

    def stop_test(self):
        if self.worker and self.worker.is_alive():
            self.worker.command("stop")
            self.stop_button.configure(state="disabled")

    def _poll_events(self):
        try:
            while True:
                name, value = self.events.get_nowait()
                self._handle_event(name, value)
        except queue.Empty:
            pass
        if self.started_at and self.machine_result is None:
            elapsed = max(0, time.monotonic() - self.started_at)
            pct = min(100, elapsed / max(1, self.duration_s) * 100)
            self.progress.configure(value=pct)
            self.progress_var.set("已執行 {:.0f}s / {}s".format(elapsed, self.duration_s))
        self.after(150, self._poll_events)

    def _handle_event(self, name, value):
        if name == "connected":
            self.connection_var.set("已連線：" + value)
            self.connect_button.configure(text="已連線", state="disabled")
            self.start_button.configure(state="normal")
            self._log("已開啟 {}，進入 MicroPython raw REPL。".format(value))
        elif name == "record":
            self.records.append(value)
            self._show_record(value)
        elif name == "started":
            self.started_at = time.monotonic()
            self.machine_result = None
            self.overall_var.set("燒機執行中")
            self._log("開始 {} 分鐘燒機。".format(round(value / 60, 1)))
        elif name == "run_done":
            if self.qc_active and self.machine_result is None:
                self._mark_qc_failed("板端結束回應，但沒有收到完整測試結果")
            self.stop_button.configure(state="disabled")
            self.start_button.configure(state="normal")
            self.progress.configure(value=100 if self.machine_result and self.machine_result.get("passed") else self.progress["value"])
            if self.machine_result:
                self._log("板端測試結束：{}。".format("PASS" if self.machine_result.get("passed") else "FAIL / STOPPED"))
            self._update_overall()
        elif name == "log":
            self._log(value)
        elif name == "error":
            self._mark_qc_failed(value)
            self.connection_var.set("連線錯誤")
            self.overall_var.set("連線失敗")
            self.connect_button.configure(state="normal", text="重新連線")
            self.start_button.configure(state="disabled")
            self.stop_button.configure(state="disabled")
            self._log("錯誤：" + value)
            messagebox.showerror("RP2040 連線錯誤", value + "\n\n若 Thonny 正連著板子，請先關閉它的序列埠連線。")
        elif name == "closed":
            if self.qc_active:
                self._mark_qc_failed("USB 序列連線已關閉")
            self.connection_var.set("未連線")
            self.connect_button.configure(state="normal", text="連線並讀取狀態")
            self.start_button.configure(state="disabled")

    def _mark_qc_failed(self, reason):
        if not self.qc_active:
            return
        self.qc_active = False
        elapsed = max(0.0, time.monotonic() - (self.started_at or time.monotonic()))
        self.machine_result = {
            "passed": False,
            "aborted": True,
            "duration_s": self.duration_s,
            "elapsed_s": round(elapsed, 1),
            "errors": ["device_disconnected"],
            "reason": str(reason),
        }
        self.metrics["elapsed_s"].set("{:.1f} s（中斷）".format(elapsed))
        self.overall_var.set("裝置中斷；QC FAIL")
        self.progress_var.set("測試因裝置／USB 中斷而中止")
        self.stop_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        for key, iid in self.check_ids.items():
            status, detail = self.checks.item(iid, "values")
            if status in ("待測", "測試中"):
                self.checks.item(iid, values=("中止", str(reason)))
        self._log("QC 中止／FAIL：" + str(reason))

    def _show_record(self, row):
        typ = row.get("type")
        if typ == "snapshot":
            self.identity_var.set("{}  |  MicroPython {}  |  ID {}".format(
                row.get("board", "RP2040"), row.get("firmware", "未知韌體"), row.get("unique_id", "—")))
            self.metrics["cpu_hz"].set(self._freq_text(row.get("cpu_hz")))
            self.checks.item(self.check_ids["identity"], values=("PASS", "唯一識別碼、韌體、CPU 與記憶體已讀取"))
            self._log("狀態快照：{}，CPU {:.0f} MHz。".format(
                row.get("board", "RP2040"), (row.get("cpu_hz") or 0) / 1e6))
        elif typ == "metrics":
            self.metrics["cpu_temp_c"].set(self._temp_text(row.get("cpu_temp_c")))
            self.metrics["ram_free"].set(self._bytes_text(row.get("ram_free")))
            self.metrics["flash_free"].set(self._bytes_text(row.get("flash_free")))
            self._log("RAM 可用 {}；Flash 檔案空間可用 {}。".format(
                self._bytes_text(row.get("ram_free")), self._bytes_text(row.get("flash_free"))))
        elif typ == "start":
            self._log("板端測試啟動；溫度中止門檻 {}°C。".format(row.get("temp_abort_c")))
        elif typ == "check":
            key = row.get("name")
            if key in self.check_ids:
                detail = row.get("detail", "")
                if key == "cpu_load":
                    detail = "rolling checksum 正在持續變化"
                self.checks.item(self.check_ids[key], values=("PASS" if row.get("passed") else "FAIL", detail))
            self._log("{}：{} — {}".format(key, "PASS" if row.get("passed") else "FAIL", row.get("detail", "")))
        elif typ == "telemetry":
            self.metrics["cpu_temp_c"].set(self._temp_text(row.get("cpu_temp_c")))
            self.metrics["ram_free"].set(self._bytes_text(row.get("ram_free")))
            self.metrics["elapsed_s"].set("{} s".format(row.get("elapsed_s", 0)))
            self.metrics["loop_count"].set(str(row.get("loop_count", 0)))
            self.checks.item(self.check_ids["ram_integrity"], values=("PASS", "已完成 {} 次圖樣寫入／讀回".format(row.get("ram_checks", 0))))
            self.checks.item(self.check_ids["cpu_load"], values=("PASS", "checksum {}；迴圈 {}".format(row.get("cpu_checksum"), row.get("loop_count"))))
            temp = row.get("cpu_temp_c")
            if temp is not None and temp >= 65:
                self.metrics["cpu_temp_c"].set("{:.1f} °C ⚠".format(temp))
        elif typ == "result":
            self.machine_result = row
            self.qc_active = False
            self.metrics["elapsed_s"].set("{} s".format(row.get("elapsed_s", 0)))
            passed = row.get("passed")
            self.overall_var.set("機器測試 PASS" if passed else ("測試已停止／FAIL"))
            self._log("結果：{}；RAM checks={}；errors={}".format(
                "PASS" if passed else "FAIL / STOPPED", row.get("ram_checks"), row.get("errors")))
            errors = set(row.get("errors") or [])
            for key in ("ram_integrity", "flash_readback", "ws2812_command", "temperature_limit"):
                if key in errors:
                    self.checks.item(self.check_ids[key], values=("FAIL", "板端回報測試錯誤：" + key))
            if passed:
                self.checks.item(
                    self.check_ids["temperature_limit"],
                    values=("PASS", "完整測試期間溫度估值低於 80°C 停止門檻"),
                )
            else:
                # Do not leave a completed run looking as if these rows never
                # started; distinguish a missing result from a performed pass.
                for key in ("flash_readback", "temperature_limit"):
                    status, detail = self.checks.item(self.check_ids[key], "values")
                    if status == "待測":
                        self.checks.item(
                            self.check_ids[key],
                            values=("未回報", "測試結束前未收到此項結果"),
                        )
        self._update_overall()

    def _update_overall(self):
        if self.machine_result is None:
            return
        if self.machine_result.get("passed") and self.led_visible.get():
            self.overall_var.set("QC PASS（含 LED 肉眼確認）")
        elif self.machine_result.get("passed"):
            self.overall_var.set("機器測試 PASS；待確認 LED 發光")
        else:
            self.overall_var.set("QC FAIL／測試中止")

    @staticmethod
    def _temp_text(value):
        return "—" if value is None else "{:.1f} °C*".format(value)

    @staticmethod
    def _freq_text(value):
        return "—" if value is None else "{:.0f} MHz".format(value / 1e6)

    @staticmethod
    def _bytes_text(value):
        if value is None:
            return "—"
        return "{} KiB".format(round(value / 1024, 1))

    def _log(self, text):
        timestamp = time.strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", "[{}] {}\n".format(timestamp, text))
        self.log.see("end")
        self.log.configure(state="disabled")

    def export_report(self):
        report = {
            "created_local": time.strftime("%Y-%m-%d %H:%M:%S"),
            "port": self._port_name(),
            "machine_result": self.machine_result,
            "operator_confirmed_led_visible": bool(self.led_visible.get()),
            "records": self.records,
        }
        path = filedialog.asksaveasfilename(
            title="匯出 RP2040 QC 報告", defaultextension=".json",
            initialfile="rp2040_qc_report.json",
            filetypes=[("JSON", "*.json"), ("所有檔案", "*.*")],
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=2)
        messagebox.showinfo("報告已匯出", path)

    def on_close(self):
        if self.worker and self.worker.is_alive():
            self.worker.command("close")
            self.worker.join(timeout=0.5)
        self.destroy()


if __name__ == "__main__":
    QCApp().mainloop()
