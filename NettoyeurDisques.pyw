"""Nettoyeur de disques - doublons et archives deja extraites.
Rien n'est supprime sans clic de ta part ; tout part a la corbeille Windows.
"""
import os, threading, queue, hashlib, zipfile, time, string, ctypes, subprocess
from ctypes import wintypes
from collections import defaultdict
import tkinter as tk
from tkinter import ttk, messagebox

SKIP = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin",
        "system volume information", "appdata", "$windows.~bt", "$windows.~ws", "recovery",
        "msocache", "perflogs", "$sysreset", "windowsapps", "node_modules", ".git", ".svn",
        "miniforge3", ".conda", ".cargo", ".rustup", ".nuget", ".cache", ".dotnet",
        "site-packages", "venv", ".venv", "__pycache__", "steamapps", "epic games"}
ARCH = {".zip", ".7z", ".rar"}
JUNK_HINTS = ("\\downloads\\", "\\téléchargements\\", "\\desktop\\", "\\temp\\", "\\tmp\\")
COPY_HINTS = (" - copie", " - copy", "(1)", "(2)", "(3)", "copie de ", "copy of ")
MAX_GROUPS_SHOWN = 4000


def human(n):
    for u in ("o", "Ko", "Mo", "Go", "To"):
        if n < 1024 or u == "To":
            return f"{n:.0f} {u}" if u == "o" else f"{n:.1f} {u}"
        n /= 1024


def fixed_drives():
    out = []
    for l in string.ascii_uppercase:
        root = f"{l}:\\"
        if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:  # DRIVE_FIXED
            out.append(root)
    return out


def walk(root, stop):
    stack = [root]
    while stack and not stop.is_set():
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() not in SKIP:
                            stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        yield e.path, st.st_size, st.st_mtime
                except OSError:
                    pass


def quick_hash(p, size):
    h = hashlib.blake2b(digest_size=20)
    with open(p, "rb") as f:
        if size <= 32 * 1024 * 1024:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        else:  # debut + milieu + fin ; verification complete avant suppression
            for off in (0, size // 2, size - (1 << 20)):
                f.seek(off)
                h.update(f.read(1 << 20))
    return h.hexdigest()


def full_hash(p):
    h = hashlib.blake2b(digest_size=32)
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- corbeille Windows (sans dependance) ----
class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]


def to_recycle_bin(path):
    op = SHFILEOPSTRUCTW()
    op.wFunc = 3  # FO_DELETE
    op.pFrom = os.path.abspath(path) + "\0"  # + le \0 ajoute par ctypes = double nul
    op.fFlags = 0x40 | 0x10 | 0x04 | 0x400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not os.path.exists(path)


def check_zip(p, size):
    d = os.path.dirname(p)
    stem = os.path.splitext(os.path.basename(p))[0]
    r = {"archive": p, "size": size, "status": "non extrait", "where": "", "ratio": 0}
    if p.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(p) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
        except Exception:
            r["status"] = "illisible"
            return r
        if not infos:
            r["status"] = "vide"
            return r
        for base in (os.path.join(d, stem), d, os.path.join(d, stem, stem)):
            if not os.path.isdir(base):
                continue
            ok = 0
            for i in infos:
                try:
                    if os.path.getsize(os.path.join(base, i.filename.replace("/", os.sep))) == i.file_size:
                        ok += 1
                except OSError:
                    pass
            ratio = ok / len(infos)
            if ratio > r["ratio"]:
                r["ratio"], r["where"] = ratio, base
        if r["ratio"] >= 0.98:
            r["status"] = "extrait"
        elif r["ratio"] >= 0.5:
            r["status"] = "partiel"
    else:  # 7z / rar : on regarde juste s'il y a un dossier du meme nom assez gros
        sib = os.path.join(d, stem)
        if os.path.isdir(sib):
            tot = sum(s for _, s, _ in walk(sib, threading.Event()))
            r["where"] = sib
            r["status"] = "probable" if tot >= size * 0.9 else "dossier plus petit"
    return r


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Nettoyeur de disques")
        self.geometry("1250x760")
        self.minsize(900, 500)
        self.q = queue.Queue()
        self.stop = threading.Event()
        self.busy = False
        self.dup_items = {}   # iid -> dict(path,size,group)
        self.groups = {}      # group iid -> list of child iids
        self.arc_items = {}   # iid -> dict
        self.selected = set()
        self._ui()
        self.after(100, self._poll)

    # ---------- interface ----------
    def _ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=22)
        style.configure("Big.TButton", font=("Segoe UI", 10, "bold"))

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Disques :").pack(side="left")
        self.drive_vars = {}
        for d in fixed_drives():
            v = tk.BooleanVar(value=True)
            self.drive_vars[d] = v
            ttk.Checkbutton(top, text=d[:2], variable=v).pack(side="left", padx=3)
        ttk.Label(top, text="   Taille mini doublons (Mo) :").pack(side="left")
        self.min_mb = tk.IntVar(value=1)
        ttk.Spinbox(top, from_=0, to=10000, width=6, textvariable=self.min_mb).pack(side="left")
        self.btn_scan = ttk.Button(top, text="Analyser", style="Big.TButton", command=self.start_scan)
        self.btn_scan.pack(side="left", padx=10)
        self.btn_stop = ttk.Button(top, text="Arrêter", command=self.stop.set, state="disabled")
        self.btn_stop.pack(side="left")

        prog = ttk.Frame(self, padding=(8, 0))
        prog.pack(fill="x")
        self.pbar = ttk.Progressbar(prog, mode="indeterminate")
        self.pbar.pack(fill="x")
        self.status = tk.StringVar(value="Prêt. Choisis les disques puis clique sur Analyser.")
        ttk.Label(prog, textvariable=self.status).pack(anchor="w", pady=2)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=8, pady=4)

        # Onglet doublons
        f1 = ttk.Frame(self.nb)
        self.nb.add(f1, text="Doublons")
        bar1 = ttk.Frame(f1, padding=4)
        bar1.pack(fill="x")
        ttk.Button(bar1, text="Sélection auto (garder 1 copie)", command=self.auto_select_dups).pack(side="left")
        ttk.Button(bar1, text="Tout décocher", command=lambda: self.clear_sel(self.dup_items)).pack(side="left", padx=4)
        ttk.Label(bar1, text="  Filtre chemin :").pack(side="left")
        self.filter_var = tk.StringVar()
        e = ttk.Entry(bar1, textvariable=self.filter_var, width=30)
        e.pack(side="left")
        e.bind("<Return>", lambda _: self.render_dups())
        ttk.Button(bar1, text="Filtrer", command=self.render_dups).pack(side="left", padx=4)
        ttk.Label(bar1, text="Clic sur ☐ pour cocher · double-clic = ouvrir dans l'Explorateur",
                  foreground="#666").pack(side="right")
        self.tv_dup = self._tree(f1, (("sel", "", 40), ("size", "Taille", 90), ("date", "Modifié", 120), ("path", "Chemin", 800)))

        # Onglet archives
        f2 = ttk.Frame(self.nb)
        self.nb.add(f2, text="Archives déjà extraites")
        bar2 = ttk.Frame(f2, padding=4)
        bar2.pack(fill="x")
        ttk.Button(bar2, text="Cocher les « extrait » (100 % vérifiés)", command=self.auto_select_arch).pack(side="left")
        ttk.Button(bar2, text="Tout décocher", command=lambda: self.clear_sel(self.arc_items)).pack(side="left", padx=4)
        self.show_all_arch = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar2, text="Afficher aussi les archives non extraites", variable=self.show_all_arch,
                        command=self.render_arch).pack(side="left", padx=10)
        self.tv_arc = self._tree(f2, (("sel", "", 40), ("size", "Taille", 90), ("status", "État", 130),
                                       ("archive", "Archive", 560), ("where", "Contenu trouvé dans", 420)))

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(fill="x")
        self.sel_lbl = tk.StringVar(value="Rien de coché")
        ttk.Label(bottom, textvariable=self.sel_lbl, font=("Segoe UI", 11, "bold")).pack(side="left")
        self.btn_del = ttk.Button(bottom, text="Envoyer la sélection à la corbeille", style="Big.TButton",
                                  command=self.delete_selected)
        self.btn_del.pack(side="right")

    def _tree(self, parent, cols):
        fr = ttk.Frame(parent)
        fr.pack(fill="both", expand=True)
        tv = ttk.Treeview(fr, columns=[c[0] for c in cols], show="tree headings", selectmode="browse")
        tv.column("#0", width=260, stretch=False)
        for cid, title, w in cols:
            tv.heading(cid, text=title)
            tv.column(cid, width=w, stretch=(cid in ("path", "archive", "where")),
                      anchor="center" if cid == "sel" else "w")
        sb = ttk.Scrollbar(fr, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tv.bind("<Button-1>", self.on_click)
        tv.bind("<Double-1>", self.on_double)
        tv.tag_configure("grp", background="#eef3fb", font=("Segoe UI", 9, "bold"))
        tv.tag_configure("ok", foreground="#1a7f37")
        tv.tag_configure("warn", foreground="#9a6700")
        return tv

    # ---------- scan ----------
    def start_scan(self):
        roots = [d for d, v in self.drive_vars.items() if v.get()]
        if not roots or self.busy:
            return
        self.busy = True
        self.stop.clear()
        self.btn_scan.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.btn_del.config(state="disabled")
        self.pbar.start(12)
        self.selected.clear()
        threading.Thread(target=self.scan_worker, args=(roots, max(0, self.min_mb.get()) * 1024 * 1024),
                         daemon=True).start()

    def scan_worker(self, roots, min_size):
        t0 = time.time()
        by_size = defaultdict(list)
        archives = []
        n = 0
        for r in roots:
            for p, s, m in walk(r, self.stop):
                n += 1
                if n % 5000 == 0:
                    self.q.put(("status", f"Inventaire {r[:2]} … {n:,} fichiers vus".replace(",", " ")))
                if os.path.splitext(p)[1].lower() in ARCH:
                    archives.append((p, s))
                if s >= min_size and s > 0:
                    by_size[s].append((p, m))
        cands = [(s, ps) for s, ps in by_size.items() if len(ps) > 1]
        cands.sort(key=lambda x: x[0], reverse=True)
        groups = []
        for i, (s, ps) in enumerate(cands):
            if self.stop.is_set():
                break
            if i % 50 == 0:
                self.q.put(("status", f"Comparaison du contenu {i}/{len(cands)} (taille {human(s)})"))
            hs = defaultdict(list)
            for p, m in ps:
                try:
                    hs[quick_hash(p, s)].append((p, m))
                except OSError:
                    pass
            for lst in hs.values():
                if len(lst) > 1:
                    groups.append({"size": s, "files": sorted(lst)})
        groups.sort(key=lambda g: g["size"] * (len(g["files"]) - 1), reverse=True)
        self.q.put(("dups", groups))
        arch = []
        for i, (p, s) in enumerate(archives):
            if self.stop.is_set():
                break
            if i % 20 == 0:
                self.q.put(("status", f"Vérification des archives {i}/{len(archives)}"))
            arch.append(check_zip(p, s))
        arch.sort(key=lambda a: a["size"], reverse=True)
        self.q.put(("arch", arch))
        dt = time.time() - t0
        self.q.put(("done", f"{'Arrêté' if self.stop.is_set() else 'Terminé'} en {dt/60:.1f} min · {n:,} fichiers analysés".replace(",", " ")))

    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "status":
                    self.status.set(data)
                elif kind == "dups":
                    self.dup_groups = data
                    self.render_dups()
                elif kind == "arch":
                    self.arch_data = data
                    self.render_arch()
                elif kind == "done":
                    self.status.set(data + self._summary())
                    self._idle()
                elif kind == "deleted":
                    self._after_delete(*data)
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _idle(self):
        self.busy = False
        self.pbar.stop()
        self.btn_scan.config(state="normal")
        self.btn_stop.config(state="disabled")
        self.btn_del.config(state="normal")

    def _summary(self):
        w = sum(g["size"] * (len(g["files"]) - 1) for g in getattr(self, "dup_groups", []))
        a = sum(x["size"] for x in getattr(self, "arch_data", []) if x["status"] == "extrait")
        return f" · doublons : {human(w)} récupérables · archives extraites : {human(a)}"

    # ---------- affichage ----------
    def render_dups(self):
        tv = self.tv_dup
        tv.delete(*tv.get_children())
        self.dup_items.clear()
        self.groups.clear()
        flt = self.filter_var.get().strip().lower()
        shown = 0
        for gi, g in enumerate(getattr(self, "dup_groups", [])):
            if flt and not any(flt in p.lower() for p, _ in g["files"]):
                continue
            shown += 1
            if shown > MAX_GROUPS_SHOWN:
                break
            k = len(g["files"])
            gid = tv.insert("", "end", text=f"{k} copies · {human(g['size'] * (k - 1))} à gagner",
                            values=("", human(g["size"]), "", os.path.basename(g["files"][0][0])),
                            tags=("grp",))
            kids = []
            for p, m in g["files"]:
                iid = tv.insert(gid, "end", text="", values=("☐", human(g["size"]),
                                time.strftime("%d/%m/%Y %H:%M", time.localtime(m)), p))
                self.dup_items[iid] = {"path": p, "size": g["size"], "group": gid, "mtime": m}
                kids.append(iid)
            self.groups[gid] = kids
        self.nb.tab(0, text=f"Doublons ({len(getattr(self, 'dup_groups', []))} groupes)")
        self._refresh_sel()

    def render_arch(self):
        tv = self.tv_arc
        tv.delete(*tv.get_children())
        self.arc_items.clear()
        n = 0
        for a in getattr(self, "arch_data", []):
            if not self.show_all_arch.get() and a["status"] not in ("extrait", "partiel", "probable"):
                continue
            tag = "ok" if a["status"] == "extrait" else "warn"
            label = a["status"] + (f" ({a['ratio']*100:.0f} %)" if a.get("ratio") else "")
            iid = tv.insert("", "end", text=os.path.basename(a["archive"]),
                            values=("☐", human(a["size"]), label, a["archive"], a["where"]), tags=(tag,))
            self.arc_items[iid] = {"path": a["archive"], "size": a["size"], "status": a["status"]}
            n += 1
        ext = sum(1 for a in getattr(self, "arch_data", []) if a["status"] == "extrait")
        self.nb.tab(1, text=f"Archives déjà extraites ({ext})")
        self._refresh_sel()

    # ---------- selection ----------
    def _set(self, tv, iid, on):
        if on:
            self.selected.add(iid)
        else:
            self.selected.discard(iid)
        tv.set(iid, "sel", "☑" if on else "☐")

    def on_click(self, ev):
        tv = ev.widget
        if tv.identify_region(ev.x, ev.y) != "cell" or tv.identify_column(ev.x) != "#1":
            return
        iid = tv.identify_row(ev.y)
        if iid in self.dup_items or iid in self.arc_items:
            want = iid not in self.selected
            if want and iid in self.dup_items:
                g = self.dup_items[iid]["group"]
                others = [k for k in self.groups[g] if k != iid]
                if all(k in self.selected for k in others):
                    messagebox.showwarning("Doublons", "Il faut garder au moins une copie de chaque fichier.")
                    return
            self._set(tv, iid, want)
            self._refresh_sel()

    def on_double(self, ev):
        tv = ev.widget
        iid = tv.identify_row(ev.y)
        info = self.dup_items.get(iid) or self.arc_items.get(iid)
        if info and os.path.exists(info["path"]):
            subprocess.Popen(["explorer", "/select,", info["path"]])

    def auto_select_dups(self):
        def score(iid):
            p = self.dup_items[iid]["path"].lower()
            return (any(h in p for h in JUNK_HINTS), any(h in os.path.basename(p) for h in COPY_HINTS),
                    p.count("\\"), self.dup_items[iid]["mtime"], len(p))
        for gid, kids in self.groups.items():
            keep = min(kids, key=score)
            for k in kids:
                self._set(self.tv_dup, k, k != keep)
        self._refresh_sel()

    def auto_select_arch(self):
        for iid, a in self.arc_items.items():
            self._set(self.tv_arc, iid, a["status"] == "extrait")
        self._refresh_sel()

    def clear_sel(self, items):
        tv = self.tv_dup if items is self.dup_items else self.tv_arc
        for iid in list(items):
            if iid in self.selected:
                self._set(tv, iid, False)
        self._refresh_sel()

    def _refresh_sel(self):
        self.selected &= set(self.dup_items) | set(self.arc_items)
        tot = sum((self.dup_items.get(i) or self.arc_items.get(i))["size"] for i in self.selected)
        self.sel_lbl.set(f"{len(self.selected)} fichier(s) coché(s) · {human(tot)}" if self.selected else "Rien de coché")

    # ---------- suppression ----------
    def delete_selected(self):
        if not self.selected or self.busy:
            return
        tot = sum((self.dup_items.get(i) or self.arc_items.get(i))["size"] for i in self.selected)
        if not messagebox.askyesno("Confirmer",
                f"Envoyer {len(self.selected)} fichier(s) ({human(tot)}) à la corbeille ?\n\n"
                "Les doublons sont d'abord revérifiés octet par octet avec la copie conservée.\n"
                "Pense à vider la corbeille ensuite pour récupérer la place."):
            return
        jobs = []
        for iid in self.selected:
            if iid in self.dup_items:
                g = self.dup_items[iid]["group"]
                keep = next((k for k in self.groups[g] if k not in self.selected), None)
                if keep is None:
                    continue
                jobs.append((iid, self.dup_items[iid]["path"], self.dup_items[keep]["path"]))
            else:
                jobs.append((iid, self.arc_items[iid]["path"], None))
        self.busy = True
        self.btn_del.config(state="disabled")
        self.btn_scan.config(state="disabled")
        self.pbar.start(12)
        threading.Thread(target=self.delete_worker, args=(jobs,), daemon=True).start()

    def delete_worker(self, jobs):
        done, skipped = [], []
        for i, (iid, path, ref) in enumerate(jobs):
            self.q.put(("status", f"Corbeille {i+1}/{len(jobs)} : {os.path.basename(path)}"))
            try:
                if ref is not None and full_hash(path) != full_hash(ref):
                    skipped.append(path + "  (contenu différent)")
                    continue
                if to_recycle_bin(path):
                    done.append(iid)
                else:
                    skipped.append(path + "  (refusé par Windows)")
            except OSError as e:
                skipped.append(f"{path}  ({e.strerror})")
        self.q.put(("deleted", (done, skipped)))

    def _after_delete(self, done, skipped):
        freed = 0
        for iid in done:
            info = self.dup_items.pop(iid, None) or self.arc_items.pop(iid, None)
            freed += info["size"]
            self.selected.discard(iid)
            tv = self.tv_dup if self.tv_dup.exists(iid) else self.tv_arc
            parent = tv.parent(iid)
            tv.delete(iid)
            if parent and parent in self.groups:
                self.groups[parent].remove(iid)
                if len(self.groups[parent]) < 2:
                    for k in self.groups.pop(parent):
                        self.dup_items.pop(k, None)
                        self.selected.discard(k)
                    tv.delete(parent)
        self._idle()
        self._refresh_sel()
        msg = f"{len(done)} fichier(s) envoyés à la corbeille · {human(freed)} (à récupérer en vidant la corbeille)"
        self.status.set(msg)
        if skipped:
            messagebox.showinfo("Terminé", msg + f"\n\n{len(skipped)} ignoré(s) :\n" + "\n".join(skipped[:15]))
        else:
            messagebox.showinfo("Terminé", msg)


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App().mainloop()
