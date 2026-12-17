#!/usr/bin/env python3
"""hitomi 다운로더 GUI (tkinter + Pillow). 최초 1회: pip install pillow"""
import io, json, os, queue, re, threading, tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from hitomi_dl import DOMAIN, http, load_gg, parse_ids, safe

CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hitomi_config.json")
DEF = {"url": "https://hitomi.la/index-english.html?page=6747",
       "save_dir": os.path.join(os.path.expanduser("~"), "Downloads", "hitomi"),
       "rule": "{id}_{title}", "threads": 4, "thumb": 150, "preview": 5, "cols": 5}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Hitomi Downloader")
        self.geometry("1000x700")
        self.cfg = dict(DEF)
        if os.path.exists(CFG):
            self.cfg.update(json.load(open(CFG, encoding="utf-8")))
        self.q, self.cards, self.gg = queue.Queue(), [], None
        self.pool = ThreadPoolExecutor(8)
        top = ttk.Frame(self); top.pack(fill="x", padx=6, pady=6)
        self.url = tk.StringVar(value=self.cfg["url"])
        ttk.Entry(top, textvariable=self.url).pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="불러오기", command=self.load).pack(side="left", padx=3)
        ttk.Button(top, text="설정", command=self.settings).pack(side="left")
        bar = ttk.Frame(self); bar.pack(fill="x", padx=6)
        ttk.Button(bar, text="전체선택", command=lambda: self.sel(True)).pack(side="left")
        ttk.Button(bar, text="전체해제", command=lambda: self.sel(False)).pack(side="left", padx=3)
        ttk.Button(bar, text="선택 다운로드", command=self.download).pack(side="left")
        self.status = tk.StringVar(value="대기")
        ttk.Label(bar, textvariable=self.status).pack(side="right")
        self.prog = ttk.Progressbar(self); self.prog.pack(fill="x", padx=6, pady=4)
        wrap = ttk.Frame(self); wrap.pack(fill="both", expand=True)
        self.cv = tk.Canvas(wrap)
        sb = ttk.Scrollbar(wrap, command=self.cv.yview)
        self.cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); self.cv.pack(side="left", fill="both", expand=True)
        self.grid_f = ttk.Frame(self.cv)
        self.cv.create_window(0, 0, window=self.grid_f, anchor="nw")
        self.grid_f.bind("<Configure>", lambda e: self.cv.configure(scrollregion=self.cv.bbox("all")))
        self.cv.bind_all("<MouseWheel>", lambda e: self.cv.yview_scroll(-1 * (e.delta // 120), "units"))
        self.after(100, self.poll)

    def save_cfg(self):
        json.dump(self.cfg, open(CFG, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def poll(self):
        try:
            while True:
                self.q.get_nowait()()
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def ui(self, fn):
        self.q.put(fn)

    # 갤러리 정보/URL
    def info(self, gid):
        raw = http(f"https://ltn.{DOMAIN}/galleries/{gid}.js").decode()
        return json.loads(raw[raw.index("=") + 1:].strip().rstrip(";"))

    def img_url(self, h):
        default, cases, hit, b = self.gg
        m = re.search(r"(..)(.)$", h)
        g = int(m.group(2) + m.group(1), 16)
        return f"https://w{(hit if g in cases else default) + 1}.{DOMAIN}/{b}{g}/{h}.webp"

    def thumb_url(self, h):
        return f"https://tn.{DOMAIN}/webpbigtn/{h[-1]}/{h[-3:-1]}/{h}.webp"

    def to_photo(self, data, size):
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((size, size * 1.4))
        return ImageTk.PhotoImage(im)

    # 목록
    def load(self):
        self.cfg["url"] = self.url.get(); self.save_cfg()
        for w in self.grid_f.winfo_children():
            w.destroy()
        self.cards = []
        self.status.set("불러오는 중...")
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            self.gg = self.gg or load_gg()
            ids = parse_ids(self.url.get().strip())
        except Exception as e:
            self.ui(lambda: self.status.set(f"실패: {e}")); return
        self.ui(lambda: self.build(ids))

    def build(self, ids):
        self.status.set(f"{len(ids)}개")
        cols = self.cfg["cols"]
        for n, gid in enumerate(ids):
            f = ttk.Frame(self.grid_f, relief="groove", padding=3)
            f.grid(row=n // cols, column=n % cols, padx=3, pady=3, sticky="n")
            var = tk.BooleanVar(value=True)
            img = tk.Label(f, text="...", width=18, height=8)
            img.pack()
            ttk.Checkbutton(f, variable=var, text=str(gid)).pack(anchor="w")
            lb = ttk.Label(f, text="", wraplength=self.cfg["thumb"] + 20)
            lb.pack()
            card = {"id": gid, "var": var, "info": None}
            self.cards.append(card)
            img.bind("<Button-1>", lambda e, c=card: self.preview(c))
            self.pool.submit(self._card, card, img, lb)

    def _card(self, card, img, lb):
        try:
            inf = self.info(card["id"]); card["info"] = inf
            h = inf["files"][0]["hash"]
            data = http(self.thumb_url(h))
        except Exception:
            return
        def done():
            ph = self.to_photo(data, self.cfg["thumb"])
            img.configure(image=ph, text="", width=0, height=0); img.image = ph
            lb.configure(text=f'{inf.get("title", "")[:40]}\n{len(inf["files"])}p')
        self.ui(done)

    def sel(self, v):
        for c in self.cards:
            c["var"].set(v)

    # 미리보기 (설정한 장수)
    def preview(self, card):
        if not card["info"]:
            return
        w = tk.Toplevel(self); w.title(card["info"].get("title", ""))
        fr = ttk.Frame(w); fr.pack()
        for i, f in enumerate(card["info"]["files"][: self.cfg["preview"]]):
            lb = tk.Label(fr, text="..."); lb.grid(row=0, column=i)
            def job(f=f, lb=lb):
                try:
                    d = http(self.img_url(f["hash"]))
                except Exception:
                    return
                def done():
                    ph = self.to_photo(d, 300); lb.configure(image=ph, text=""); lb.image = ph
                self.ui(done)
            self.pool.submit(job)

    # 다운로드
    def download(self):
        todo = [c for c in self.cards if c["var"].get() and c["info"]]
        if not todo:
            return
        os.makedirs(self.cfg["save_dir"], exist_ok=True)
        threading.Thread(target=self._dl, args=(todo,), daemon=True).start()

    def _dl(self, todo):
        total = sum(len(c["info"]["files"]) for c in todo)
        done = [0]
        self.ui(lambda: self.prog.configure(maximum=total, value=0))
        for c in todo:
            inf = c["info"]
            name = safe(self.cfg["rule"].format(id=c["id"], title=inf.get("title", ""),
                                                 type=inf.get("type", ""), pages=len(inf["files"])))
            d = os.path.join(self.cfg["save_dir"], name)
            os.makedirs(d, exist_ok=True)
            def one(a):
                i, f = a
                p = os.path.join(d, f"{i + 1:04d}.webp")
                try:
                    if not (os.path.exists(p) and os.path.getsize(p) > 0):
                        open(p, "wb").write(http(self.img_url(f["hash"])))
                except Exception:
                    if os.path.exists(p):
                        os.remove(p)
                done[0] += 1
                n = done[0]
                self.ui(lambda: (self.prog.configure(value=n), self.status.set(f"{n}/{total}  {name[:30]}")))
            with ThreadPoolExecutor(self.cfg["threads"]) as ex:
                list(ex.map(one, enumerate(inf["files"])))
        self.ui(lambda: self.status.set(f"완료 {total}장 → {self.cfg['save_dir']}"))

    # 설정
    def settings(self):
        w = tk.Toplevel(self); w.title("설정")
        vars_ = {}
        rows = [("save_dir", "저장 폴더"), ("rule", "폴더명 규칙 {id} {title} {type} {pages}"),
                ("threads", "동시 다운로드 수"), ("thumb", "썸네일 크기(px)"),
                ("preview", "미리보기 장수"), ("cols", "한 줄 카드 수")]
        for r, (k, t) in enumerate(rows):
            ttk.Label(w, text=t).grid(row=r, column=0, sticky="w", padx=6, pady=3)
            vars_[k] = tk.StringVar(value=str(self.cfg[k]))
            ttk.Entry(w, textvariable=vars_[k], width=40).grid(row=r, column=1, padx=6)
        ttk.Button(w, text="폴더 선택", command=lambda: vars_["save_dir"].set(
            filedialog.askdirectory() or vars_["save_dir"].get())).grid(row=0, column=2)
        def ok():
            for k, v in vars_.items():
                self.cfg[k] = int(v.get()) if isinstance(DEF[k], int) else v.get()
            self.save_cfg(); w.destroy()
        ttk.Button(w, text="저장", command=ok).grid(row=len(rows), column=1, pady=6)


if __name__ == "__main__":
    App().mainloop()
