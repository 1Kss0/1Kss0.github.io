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
}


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

        self.build_ui()
        self.start_watcher()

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

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        pos = self.cfg.get("pos")
        if pos:
            x, y = pos
        else:
            x, y = 24, sh - 250
        self.root.geometry("330x196+%d+%d" % (x, y))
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

        self.num = tk.Label(self.root, text="—", bg=BG, fg=FG,
                            font=("Segoe UI Semibold", 46))
        self.num.pack(anchor="w", padx=13, pady=(0, 0))

        self.sub = tk.Label(self.root, text="等待截图…", bg=BG, fg=DIM,
                            font=("Microsoft YaHei UI", 10))
        self.sub.pack(anchor="w", padx=15)

        self.status = tk.Label(self.root, text="", bg=BG, fg=DIM,
                               font=("Microsoft YaHei UI", 8), justify="left",
                               wraplength=300, anchor="w")
        self.status.pack(anchor="w", padx=15, pady=(6, 0))

        self.drag = None
        for w in (self.num, self.sub, self.status):
            w.bind("<Button-1>", self.start_drag)
            w.bind("<B1-Motion>", self.do_drag)
            w.bind("<ButtonRelease-1>", self.end_drag)

        self.root.after(100, self.pump)

    def start_drag(self, e):
        self.drag = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y())

    def do_drag(self, e):
        if not self.drag:
            return
        x0, y0, wx, wy = self.drag
        self.root.geometry("+%d+%d" % (wx + e.x_root - x0, wy + e.y_root - y0))

    def end_drag(self, e=None):
        self.drag = None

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
        self.root.after(120, self.pump)

    def show_result(self, r):
        c = r.get("chosen")
        if not r.get("ok") or not c:
            self.num.config(text="—", fg=DIM)
            self.sub.config(text="没测出来")
            self.status.config(text="；".join(r.get("warnings") or ["未知问题"]))
            return

        d = c["dist_m"]
        brg = c["bearing"]
        marks = sorted(int(m) for m in (self.cfg.get("marks") or []))
        mark, off = self.nearest_mark(d, marks)
        if mark is not None and marks and not (marks[0] <= d <= marks[-1]):
            mark, off = None, 0
        in_range = True
        note = ""
        if d > self.cfg["max_r"]:
            in_range = False
            note = "超出射程"
        elif d < self.cfg["min_r"]:
            in_range = False
            note = "低于最小射程"

        self.num.config(text="%d" % round(d), fg=OK if in_range else BAD)
        sub = "刻度 %s　方位 %03d°" % (mark if mark is not None else "—", round(brg) % 360)
        if mark is not None:
            if abs(off) < 0.5:
                sub += "　精确"
            else:
                sub += "　%s %dm" % ("偏远" if off > 0 else "偏近", int(round(abs(off))))
        if note:
            sub += "　· " + note
        self.sub.config(text=sub)
        bits = []
        if r.get("spacing"):
            bits.append("一格 %.0fpx" % r["spacing"])
        if r.get("cells"):
            bits.append("视野 %.0f m" % ((r["box"][2] - r["box"][0]) / r["px_per_m"]))
        if len(r.get("pins") or []) > 1:
            bits.append("%d 个标记" % len(r["pins"]))
        if mark is None and marks:
            bits.append("刻度表只到 %.0fm，缺 %.0f–%.0f 的刻度" % (marks[-1], marks[-1] + 1, self.cfg["max_r"]))
        msg = " · ".join(bits)
        if r.get("warnings"):
            msg += "  ⚠ " + "；".join(r["warnings"])
        self.status.config(text=msg)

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
        self.num.config(text="—", fg=BAD)
        self.sub.config(text="出错了")
        self.status.config(text=msg[:180])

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
            save_cfg(self.cfg)
            self.root.attributes("-alpha", self.cfg["alpha"])
            self.seen = set(self.list_files())
            w.destroy()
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
            print("num   =", app.num.cget("text"))
            print("sub   =", app.sub.cget("text"))
            print("stat  =", app.status.cget("text"))
            app.stop = True
            app.root.destroy()
            return

        App().root.mainloop()
    except Exception as e:
        _crash(e)
        raise


if __name__ == "__main__":
    main()
