"""PUBG 迫击炮测距 · 后台常驻版

启动后挂在后台，盯着 Steam 截图文件夹。
你在游戏里按 F12，它自动读最新一张截图 → 找小地图 → 找标记 pin → 报距离。

不读游戏内存、不注入、不联网。
"""
import os
import sys
import re
import json
import time
import queue
import threading
import glob
import traceback
import ctypes
from ctypes import wintypes

import tkinter as tk
from tkinter import filedialog, messagebox

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core  # noqa: E402

CONFIG_PATH = os.path.join(HERE, "config.json")
LAST_PATH = os.path.join(HERE, "last_result.json")

BG = "#0e141b"
BG2 = "#16202b"
FG = "#e8f0f8"
DIM = "#7d8b9a"
ACC = "#ffb02e"
OK = "#4ade80"
BAD = "#f87171"
OFF = "#38434f"          # 没有该颜色标记时的暗色

# 队伍标记颜色：1 号黄、2 号橙、3 号蓝、4 号绿
SLOT_DEFS = (
    (1, "黄", "#ffd400"),
    (2, "橙", "#ff8f1f"),
    (3, "蓝", "#4da3ff"),
    (4, "绿", "#35d07f"),
)

DEFAULT_CFG = {
    "folder": "",
    "anchor": "tip",
    "cell_m": 100.0,
    "min_r": 121,
    "max_r": 700,
    "marks": [121, 133, 145, 157, 169, 181, 193, 204, 216, 228, 239, 250,
              262, 273, 284, 295, 307, 317, 328, 339, 350, 360, 371],
    "alpha": 0.95,
    "pos": None,
    "box": None,
    "hotkey": "F8",          # 最小化/还原热键
}

# 允许绑定的按键（避免占用普通字母/数字，影响打字）
HK_KEYS = {
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
    "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    "Insert": 0x2D, "Delete": 0x2E, "Home": 0x24, "End": 0x23,
    "Prior": 0x21, "Next": 0x22, "Print": 0x2C, "Pause": 0x13,
    "Scroll_Lock": 0x91,
}
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


class GlobalHotkey:
    """用 Win32 RegisterHotKey 注册全局热键（Tk 的绑定只在窗口有焦点时有效）"""

    def __init__(self, name, callback, queue_):
        self.name = name
        self.callback = callback        # 收到热键时调用的函数（在 Tk 主线程执行）
        self.q = queue_
        self.ok = False
        self.error = ""
        self._thread = None
        self._tid = None
        self._id = 0xB0B
        self._user32 = ctypes.windll.user32

    def start(self):
        vk = HK_KEYS.get(self.name)
        if vk is None:
            self.error = "不支持的按键：%s" % self.name
            return False
        self._thread = threading.Thread(target=self._run, args=(vk,), daemon=True)
        self._thread.start()
        self._thread.join(1.0)          # 等它注册完，好把失败原因带回界面
        return self.ok

    def _run(self, vk):
        user32 = self._user32
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, self._id, 0, vk):
            self.error = "热键 %s 注册失败（可能被其他程序占用）" % self.name
            return
        self.ok = True
        self.q.put(("hotkey-state", {"ok": True, "name": self.name}))
        msg = wintypes.MSG()
        try:
            while True:
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r == 0 or r == -1:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self._id:
                    self.q.put(("hotkey", None))
        finally:
            user32.UnregisterHotKey(None, self._id)

    def stop(self):
        try:
            if self._tid:
                self._user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        except Exception:
            pass


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


def save_cfg(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def find_steam_screenshots():
    """从注册表找 Steam，再找 PUBG(578080) 的截图目录"""
    roots = []
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam")
        p = winreg.QueryValueEx(k, "SteamPath")[0]
        roots.append(p)
    except Exception:
        pass
    roots += [r"D:\Steam", r"C:\Program Files (x86)\Steam", r"E:\Steam"]

    best, best_t = None, 0
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        pat = os.path.join(root, "userdata", "*", "760", "remote", "578080", "screenshots")
        for d in glob.glob(pat):
            try:
                files = [f for f in os.listdir(d) if f.lower().endswith((".jpg", ".png"))]
                if not files:
                    continue
                t = max(os.path.getmtime(os.path.join(d, f)) for f in files)
                if t > best_t:
                    best, best_t = os.path.normpath(d), t
            except Exception:
                pass
    return best


class App:
    def __init__(self):
        self.cfg = load_cfg()
        if not self.cfg["folder"] or not os.path.isdir(self.cfg["folder"]):
            self.cfg["folder"] = find_steam_screenshots() or ""
        save_cfg(self.cfg)

        self.q = queue.Queue()
        self.stop = False
        self.last_file = None
        self.pending = {}          # path -> [第一次看到的时间, 上次大小]
        self.seen = set()
        self.latest = None         # 最新一张截图路径（不管分析成功与否）
        self.hotkey = None
        self.minimized = False

        self.build_ui()
        self.start_watcher()
        self.root.after(300, self.start_hotkey)

    # ------------------------------------------------------------ UI
    def build_ui(self):
        self.root = tk.Tk()
        self.root.title("迫击炮测距")
        self.root.configure(bg=BG)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", float(self.cfg["alpha"]))
        except Exception:
            pass
        self.root.resizable(False, False)

        self.sw = self.root.winfo_screenwidth()
        self.sh = self.root.winfo_screenheight()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(head, text="迫击炮测距", bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        tk.Button(head, text="⚙", command=self.open_settings, bg=BG, fg=DIM,
                  activebackground=BG2, activeforeground=FG, bd=0, relief="flat",
                  font=("Segoe UI", 11), cursor="hand2").pack(side="right")
        tk.Button(head, text="↻", command=self.reanalyze_latest, bg=BG, fg=DIM,
                  activebackground=BG2, activeforeground=FG, bd=0, relief="flat",
                  font=("Segoe UI", 11), cursor="hand2").pack(side="right", padx=(0, 6))

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="x", padx=12, pady=(2, 0))
        body.grid_columnconfigure(2, minsize=92)

        self.rows = {}
        for i, (no, name, color) in enumerate(SLOT_DEFS):
            dot = tk.Label(body, text="●", bg=BG, fg=color,
                           font=("Segoe UI", 12))
            dot.grid(row=i, column=0, sticky="w")
            cap = tk.Label(body, text="%d号%s" % (no, name), bg=BG, fg=DIM,
                           font=("Microsoft YaHei UI", 9), width=5, anchor="w")
            cap.grid(row=i, column=1, sticky="w")
            dist = tk.Label(body, text="—", bg=BG, fg=OFF, width=4, anchor="e",
                            font=("Segoe UI Semibold", 22))
            dist.grid(row=i, column=2, sticky="e")
            unit = tk.Label(body, text="m", bg=BG, fg=DIM,
                            font=("Microsoft YaHei UI", 8))
            unit.grid(row=i, column=3, sticky="w", padx=(2, 6))
            detail = tk.Label(body, text="", bg=BG, fg=DIM,
                              font=("Microsoft YaHei UI", 8), anchor="w")
            detail.grid(row=i, column=4, sticky="w")
            self.rows[no] = {"dot": dot, "dist": dist, "detail": detail}
            for w in (dot, cap, dist, unit, detail):
                w.bind("<Button-1>", self.start_drag)
                w.bind("<B1-Motion>", self.do_drag)
                w.bind("<ButtonRelease-1>", self.end_drag)

        self.status = tk.Label(self.root, text="等待截图…", bg=BG, fg=DIM,
                               font=("Microsoft YaHei UI", 8), justify="left",
                               wraplength=316, anchor="nw", height=2)
        self.status.pack(anchor="w", padx=14, pady=(8, 0))
        self.status.bind("<Button-1>", self.start_drag)
        self.status.bind("<B1-Motion>", self.do_drag)
        self.status.bind("<ButtonRelease-1>", self.end_drag)

        self.drag = None

        self.fit_window()
        self.root.after(100, self.pump)

    def fit_window(self, grow_only=False):
        """按实际字体与 DPI 把窗口撑到能完整放下四行，不写死尺寸"""
        self.root.update_idletasks()
        w = max(360, self.root.winfo_reqwidth() + 8)
        if grow_only and getattr(self, "_w", 0):
            w = max(w, self._w)
        self.status.config(wraplength=max(180, w - 30))
        self.root.update_idletasks()
        h = max(250, self.root.winfo_reqheight() + 10)
        if grow_only and getattr(self, "_h", 0):
            h = max(h, self._h)
        self._w, self._h = w, h

        pos = self.cfg.get("pos")
        if pos:
            x, y = int(pos[0]), int(pos[1])
        else:
            x, y = 24, self.sh - h - 90
        x = max(0, min(x, self.sw - w))
        y = max(0, min(y, self.sh - h - 48))     # 别让任务栏挡住第四行
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))

    def start_drag(self, e):
        self.drag = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y())

    def do_drag(self, e):
        if not self.drag:
            return
        x0, y0, wx, wy = self.drag
        self.root.geometry("+%d+%d" % (wx + e.x_root - x0, wy + e.y_root - y0))

    def end_drag(self, e=None):
        self.drag = None

    # ------------------------------------------------------------ 热键
    def start_hotkey(self):
        """注册全局热键；换绑时先停旧的再起新的"""
        if self.hotkey is not None:
            self.hotkey.stop()
            self.hotkey = None
        name = (self.cfg.get("hotkey") or "F8").strip()
        hk = GlobalHotkey(name, lambda: None, self.q)
        hk.start()
        self.hotkey = hk
        if not hk.ok:
            self.status.config(text="⚠ " + (hk.error or ("热键 %s 不可用" % name)))

    def toggle_minimize(self):
        """F8：最小化 / 还原（来回切换）"""
        try:
            if self.root.state() == "iconic" or self.minimized:
                self.root.deiconify()
                self.minimized = False
                self.root.attributes("-topmost", True)
                self.root.lift()
                self.fit_window(grow_only=True)
            else:
                self.minimized = True
                self.root.iconify()
        except Exception:
            self.minimized = False

    def pump(self):
        while True:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            if kind == "result":
                self.show_result(payload)
            elif kind == "error":
                self.show_error(payload)
            elif kind == "hotkey":
                self.toggle_minimize()
            elif kind == "hotkey-state":
                if payload.get("ok"):
                    self.status.config(text="热键 %s 已生效（最小化 / 还原）" % payload["name"])
        self.root.after(120, self.pump)

    def show_result(self, r):
        marks = sorted(int(m) for m in (self.cfg.get("marks") or []))
        slots = r.get("slots") or {}

        if not r.get("ok"):
            for no, name, color in SLOT_DEFS:
                row = self.rows[no]
                row["dist"].config(text="—", fg=OFF)
                row["dot"].config(fg=OFF)
                row["detail"].config(text="")
            self.status.config(text="；".join(r.get("warnings") or ["没测出来"]))
            return

        found = 0
        for no, name, color in SLOT_DEFS:
            row = self.rows[no]
            p = slots.get(str(no))
            if not p:
                row["dist"].config(text="—", fg=OFF)
                row["dot"].config(fg=OFF)
                row["detail"].config(text="", fg=DIM)
                continue
            found += 1
            d = p["dist_m"]
            mark, off = self.nearest_mark(d, marks)
            if mark is not None and marks and not (marks[0] <= d <= marks[-1]):
                mark, off = None, 0
            in_range = self.cfg["min_r"] <= d <= self.cfg["max_r"]
            row["dot"].config(fg=color)
            row["dist"].config(text="%d" % round(d), fg=FG if in_range else BAD)
            bits = []
            if mark is None:
                bits.append("刻度—")
            elif abs(off) < 0.5:
                bits.append("刻度%d 精确" % mark)
            else:
                bits.append("刻度%d %s%d" % (mark, "偏远" if off > 0 else "偏近",
                                             int(round(abs(off)))))
            bits.append("方位%03d°" % (round(p["bearing"]) % 360))
            if not in_range:
                bits.append("超程")
            row["detail"].config(text=" · ".join(bits),
                                 fg=DIM if in_range else BAD)

        msg = []
        if r.get("spacing"):
            msg.append("一格 %.0fpx" % r["spacing"])
        if r.get("view_m"):
            msg.append("视野 %.0f m" % r["view_m"])
        msg.append("%d/4 个标记" % found)
        text = " · ".join(msg)
        if not found:
            text = "没找到标记（右键地图打点，1黄2橙3蓝4绿）" + (
                "　⚠ " + "；".join(r["warnings"]) if r.get("warnings") else "")
        elif r.get("warnings"):
            text += "　⚠ " + "；".join(r["warnings"])
        self.status.config(text=text)
        if not self.minimized:
            self.fit_window(grow_only=True)

    def nearest_mark(self, d, marks):
        """返回 (最接近的刻度, 偏差=刻度-真距)。刻度表为空返回 (None, 0)"""
        if not marks:
            return None, 0
        marks = sorted(marks)
        lo, hi = 0, len(marks) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if marks[mid] < d:
                lo = mid
            else:
                hi = mid
        cand = [marks[lo], marks[hi]]
        best = min(cand, key=lambda m: abs(m - d))
        return best, best - d

    def show_error(self, msg):
        for no, name, color in SLOT_DEFS:
            self.rows[no]["dist"].config(text="—", fg=OFF)
            self.rows[no]["dot"].config(fg=OFF)
            self.rows[no]["detail"].config(text="")
        self.status.config(text=msg[:180])
        if not self.minimized:
            self.fit_window(grow_only=True)

    # ------------------------------------------------------------ 监视
    def start_watcher(self):
        self.thread = threading.Thread(target=self.watch_loop, daemon=True)
        self.thread.start()

    def log(self, msg):
        try:
            lp = os.path.join(HERE, "debug.log")
            try:
                if os.path.getsize(lp) > 200 * 1024:
                    os.remove(lp)
            except OSError:
                pass
            with open(os.path.join(HERE, "debug.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")
        except Exception:
            pass

    def list_files(self):
        folder = self.cfg["folder"]
        out = []
        if not folder or not os.path.isdir(folder):
            return out
        try:
            for name in os.listdir(folder):
                if name.lower().endswith((".jpg", ".jpeg", ".png")):
                    out.append(os.path.join(folder, name))
        except Exception:
            pass
        return out

    def watch_loop(self):
        # 启动时把已有的都记为“已见”，只处理之后新产生的
        for f in self.list_files():
            self.seen.add(f)
        self.log("watch start, folder=%s, seen=%d" % (self.cfg["folder"], len(self.seen)))
        while not self.stop:
            try:
                for f in self.list_files():
                    if f in self.seen:
                        continue
                    now = time.time()
                    try:
                        size = os.path.getsize(f)
                    except OSError:
                        continue
                    st = self.pending.get(f)
                    if st is None:
                        self.pending[f] = [now, size]
                        self.log("new file: %s (%d bytes)" % (f, size))
                        continue
                    if size != st[1]:
                        st[1] = size
                        st[0] = now
                        continue
                    if now - st[0] < 0.45:
                        continue
                    self.seen.add(f)
                    self.pending.pop(f, None)
                    self.latest = f
                    self.log("process: %s" % f)
                    self.process(f)
            except Exception as ex:
                self.log("watch error: %r" % (ex,))
            time.sleep(0.30)

    def process(self, path):
        try:
            r = core.analyze(path, anchor=self.cfg["anchor"], cell_m=self.cfg["cell_m"],
                             box=self.cfg.get("box"))
            r["at"] = time.strftime("%H:%M:%S")
            self.log("result ok=%s dist=%s warns=%s" %
                     (r.get("ok"), (r.get("chosen") or {}).get("dist_m"), r.get("warnings")))
            try:
                with open(LAST_PATH, "w", encoding="utf-8") as f:
                    json.dump(r, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
            self.q.put(("result", r))
        except Exception:
            self.log("analyze error:\n" + traceback.format_exc(limit=3))
            self.q.put(("error", traceback.format_exc(limit=2)))

    def reanalyze_latest(self):
        files = self.list_files()
        if not files:
            messagebox.showwarning("没有截图", "截图文件夹是空的：\n%s" % self.cfg["folder"])
            return
        f = max(files, key=os.path.getmtime)
        self.latest = f
        self.status.config(text="重新分析 " + os.path.basename(f))
        threading.Thread(target=self.process, args=(f,), daemon=True).start()

    # ------------------------------------------------------------ 设置
    def open_settings(self):
        w = tk.Toplevel(self.root)
        w.title("设置")
        w.configure(bg=BG)
        w.geometry("+%d+%d" % (self.root.winfo_x() + 30, self.root.winfo_y() + 30))
        w.attributes("-topmost", True)
        w.grab_set()

        pad = {"padx": 14, "pady": 4, "anchor": "w"}

        tk.Label(w, text="Steam 截图文件夹", bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 2))
        e = tk.Entry(w, width=46, bg=BG2, fg=FG, insertbackground=FG, bd=0,
                     font=("Consolas", 9))
        e.insert(0, self.cfg["folder"])
        e.grid(row=1, column=0, sticky="w", padx=14)

        def browse():
            d = filedialog.askdirectory(initialdir=self.cfg["folder"] or "C:/")
            if d:
                e.delete(0, "end")
                e.insert(0, d)

        tk.Button(w, text="浏览…", command=browse, bg=BG2, fg=FG, bd=0,
                  font=("Microsoft YaHei UI", 9)).grid(row=1, column=1, padx=(6, 14))

        row = 2
        tk.Label(w, text="pin 锚点（默认尖端 = 落点）", bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).grid(row=row, column=0, sticky="w", padx=14, pady=(12, 2))
        anchor_var = tk.StringVar(value=self.cfg["anchor"])
        fr = tk.Frame(w, bg=BG)
        fr.grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=14)
        for val, txt in (("tip", "尖端"), ("head", "头部中心")):
            tk.Radiobutton(fr, text=txt, variable=anchor_var, value=val, bg=BG, fg=FG,
                           selectcolor=BG2, activebackground=BG, activeforeground=FG,
                           font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 12))

        row += 2
        tk.Label(w, text="一格 = 米　/　射程范围 米", bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).grid(row=row, column=0, sticky="w", padx=14, pady=(12, 2))
        fr2 = tk.Frame(w, bg=BG)
        fr2.grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=14)
        cell = tk.Entry(fr2, width=5, bg=BG2, fg=FG, insertbackground=FG, bd=0, font=("Consolas", 10))
        cell.insert(0, str(int(self.cfg["cell_m"])))
        cell.pack(side="left")
        tk.Label(fr2, text="  m    射程", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9)).pack(side="left")
        mn = tk.Entry(fr2, width=5, bg=BG2, fg=FG, insertbackground=FG, bd=0, font=("Consolas", 10))
        mn.insert(0, str(int(self.cfg["min_r"])))
        mn.pack(side="left", padx=(6, 2))
        tk.Label(fr2, text="—", bg=BG, fg=DIM).pack(side="left")
        mx = tk.Entry(fr2, width=5, bg=BG2, fg=FG, insertbackground=FG, bd=0, font=("Consolas", 10))
        mx.insert(0, str(int(self.cfg["max_r"])))
        mx.pack(side="left", padx=(2, 0))

        row += 2
        tk.Label(w, text="迫击炮刻度表（从小到大，逗号/空格分隔）", bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).grid(row=row, column=0, sticky="w", padx=14, pady=(12, 2))
        mt = tk.Text(w, width=48, height=4, bg=BG2, fg=FG, insertbackground=FG, bd=0,
                     font=("Consolas", 9), wrap="word")
        mt.insert("1.0", ", ".join(str(m) for m in sorted(self.cfg.get("marks") or [])))
        mt.grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=14)

        row += 2
        tk.Label(w, text="窗口透明度 %.2f" % self.cfg["alpha"], bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).grid(row=row, column=0, sticky="w", padx=14, pady=(12, 0))
        al = tk.Scale(w, from_=0.45, to=1.0, resolution=0.05, orient="horizontal",
                      bg=BG, fg=FG, highlightthickness=0, troughcolor=BG2, length=260,
                      showvalue=0)
        al.set(self.cfg["alpha"])
        al.grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=14)

        row += 2
        tk.Label(w, text="最小化 / 还原热键", bg=BG, fg=DIM,
                 font=("Microsoft YaHei UI", 9)).grid(row=row, column=0, sticky="w",
                                                      padx=14, pady=(12, 2))
        hk_var = tk.StringVar(value=(self.cfg.get("hotkey") or "F8"))
        hk_fr = tk.Frame(w, bg=BG)
        hk_fr.grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=14)
        hk_btn = tk.Button(hk_fr, textvariable=hk_var, bg=BG2, fg=FG, bd=0, width=12,
                           font=("Consolas", 10, "bold"))
        hk_btn.pack(side="left")
        hk_tip = tk.Label(hk_fr, text="点一下再按功能键（F1–F12 等）", bg=BG, fg=DIM,
                          font=("Microsoft YaHei UI", 8))
        hk_tip.pack(side="left", padx=(8, 0))

        def capture(ev=None):
            keysym = getattr(ev, "keysym", None)
            if keysym in HK_KEYS:
                hk_var.set(keysym)
                hk_tip.config(text="已设为 %s" % keysym, fg=OK)
            elif keysym is not None:
                hk_tip.config(text="%s 不支持，换 F1–F12 / Insert / Home 等" % keysym, fg=BAD)
            return "break"

        def begin_capture():
            hk_tip.config(text="现在按下要绑定的按键…", fg=DIM)
            w.bind("<KeyPress>", capture)

        hk_btn.config(command=begin_capture)

        def apply():
            folder = e.get().strip()
            if folder and not os.path.isdir(folder):
                messagebox.showerror("路径不对", "找不到这个文件夹：\n" + folder)
                return
            self.cfg["folder"] = folder
            self.cfg["anchor"] = anchor_var.get()
            try:
                self.cfg["cell_m"] = float(cell.get())
                self.cfg["min_r"] = float(mn.get())
                self.cfg["max_r"] = float(mx.get())
                marks = [int(x) for x in re.split(r"[,\s，、]+", mt.get("1.0", "end").strip()) if x]
            except ValueError:
                messagebox.showerror("数字不对", "数字框和刻度表里都只能填数字")
                return
            self.cfg["marks"] = sorted(marks)
            self.cfg["alpha"] = round(float(al.get()), 2)
            self.cfg["hotkey"] = hk_var.get()
            save_cfg(self.cfg)
            self.root.attributes("-alpha", self.cfg["alpha"])
            self.seen = set(self.list_files())
            w.destroy()
            self.start_hotkey()
            self.reanalyze_latest()

        row += 2
        fr3 = tk.Frame(w, bg=BG)
        fr3.grid(row=row, column=0, columnspan=2, sticky="e", padx=14, pady=14)
        tk.Button(fr3, text="手动框选小地图", bg=BG2, fg=DIM, bd=0,
                  font=("Microsoft YaHei UI", 9),
                  command=lambda: self.pick_box(w)).pack(side="left", padx=(0, 8))
        tk.Button(fr3, text="取消", bg=BG2, fg=FG, bd=0, font=("Microsoft YaHei UI", 9),
                  command=w.destroy).pack(side="left", padx=(0, 8))
        tk.Button(fr3, text="保存", bg=ACC, fg="#221500", bd=0,
                  font=("Microsoft YaHei UI", 9, "bold"),
                  command=apply).pack(side="left")

    def pick_box(self, parent):
        """手动框选：兜底方案，自动识别失败时用"""
        files = self.list_files()
        if not files:
            messagebox.showwarning("没有截图", "文件夹里没有截图")
            return
        path = max(files, key=os.path.getmtime)
        try:
            from PIL import Image, ImageTk
        except Exception as ex:
            messagebox.showerror("缺 Pillow", str(ex))
            return

        img = Image.open(path)
        iw, ih = img.size
        maxw, maxh = 1100, 720
        k = min(maxw / iw, maxh / ih, 1.0)
        disp = img.resize((int(iw * k), int(ih * k)), Image.LANCZOS)

        win = tk.Toplevel(parent)
        win.title("框选小地图 · 拖一个框把右下角小地图圈住")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        cv = tk.Canvas(win, width=disp.width, height=disp.height, bg="#000",
                       cursor="crosshair", highlightthickness=0)
        cv.pack()
        photo = ImageTk.PhotoImage(disp)
        cv.create_image(0, 0, image=photo, anchor="nw")
        cv.image = photo

        st = {}

        def down(ev):
            st["x0"], st["y0"] = ev.x, ev.y
            if "rect" in st:
                cv.delete(st["rect"])
            st["rect"] = cv.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline=ACC, width=2)

        def move(ev):
            if "rect" in st:
                cv.coords(st["rect"], st["x0"], st["y0"], ev.x, ev.y)

        def up(ev):
            x0, y0, x1, y1 = st["x0"], st["y0"], ev.x, ev.y
            L, T = int(min(x0, x1) / k), int(min(y0, y1) / k)
            R, B = int(max(x0, x1) / k), int(max(y0, y1) / k)
            if R - L < 60 or B - T < 60:
                messagebox.showwarning("框太小", "再框大一点")
                return
            self.cfg["box"] = [L, T, R, B]
            save_cfg(self.cfg)
            win.destroy()
            messagebox.showinfo("已保存", "小地图框：%d,%d - %d,%d\n下次识别失败会用它"
                                % (L, T, R, B))

        cv.bind("<Button-1>", down)
        cv.bind("<B1-Motion>", move)
        cv.bind("<ButtonRelease-1>", up)

    def on_close(self):
        self.cfg["pos"] = [self.root.winfo_x(), self.root.winfo_y()]
        save_cfg(self.cfg)
        self.stop = True
        if self.hotkey is not None:
            self.hotkey.stop()
            self.hotkey = None
        self.root.destroy()


def _crash(exc):
    log = os.path.join(HERE, "崩溃日志.txt")
    try:
        with open(log, "a", encoding="utf-8") as f:
            f.write("\n" + time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            f.write(traceback.format_exc())
    except Exception:
        pass
    try:
        import tkinter.messagebox as mb
        root = tk.Tk()
        root.withdraw()
        mb.showerror("迫击炮测距 · 启动失败",
                     "程序启动时出错，详情已写入：\n%s\n\n%s" % (log, exc))
        root.destroy()
    except Exception:
        pass


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    try:
        if len(sys.argv) > 1 and sys.argv[1] in ("-d", "--dump"):
            path = sys.argv[2]
            r = core.analyze(path, anchor="tip", cell_m=100)
            print(json.dumps(r, ensure_ascii=False, indent=2))
            return

        if "--selftest" in sys.argv:
            app = App()
            app.stop = True
            app.root.withdraw()
            app.root.update()
            print("folder =", app.cfg["folder"])
            sample = sys.argv[sys.argv.index("--selftest") + 1]
            app.process(sample)
            for _ in range(12):
                app.root.update()
                app.pump()
                time.sleep(0.05)
            for no, name, color in SLOT_DEFS:
                print("%d号%s = %s m   %s" % (no, name,
                                              app.rows[no]["dist"].cget("text"),
                                              app.rows[no]["detail"].cget("text")))
            print("stat  =", app.status.cget("text"))
            if app.hotkey is not None:
                app.hotkey.stop()
            app.stop = True
            app.root.destroy()
            return

        App().root.mainloop()
    except Exception as e:
        _crash(e)
        raise


if __name__ == "__main__":
    main()
