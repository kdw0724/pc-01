#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""pc-template: 순수 PC 데스크톱 유틸리티 베이스 (단일 파일)

kdw0724/webview-template의 설정 모달·동기화 로직을 Python GUI로 포팅한 것:
  - "비공개 저장소 동기화" : 저장소 주소(기본 kdw0724/my-secrets) + PAT 입력 →
    해당 저장소가 비공개인지 확인한 뒤 secrets.json을 읽어 로컬 암호키에 합친다.
  - "암호키"               : 이름/값 쌍을 추가·목록·삭제 (로컬에만 저장).
  - "백업"                 : 설정 전체(저장소 주소/토큰/암호키)를 JSON으로
                             클립보드에 복사(내보내기) / 붙여넣기(복구)한다.
  - data/<REPO_SLUG>/data.json : 이 앱 전용 데이터(storage.js와 동일한 경로 규칙).
  - 동기화 성공 시 TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID 환경변수가 있으면 텔레그램 알림.

토큰은 이 파일이나 저장소에 절대 적지 않는다. 실행 시 다음 순서로 찾는다:
  1) 환경변수 GITHUB_TOKEN 또는 GH_TOKEN
  2) 로컬 설정 파일(%APPDATA%/pc-template-apps/<REPO_SLUG>/config.json, 이 앱 전용, 커밋되지 않음)
  3) `gh auth token` (GitHub CLI 로그인 상태)
찾지 못하면 설정 창에서 1회 입력하면 2)에 저장된다.

* 참고: webview-template의 현재 app.js/storage.js에는 localStorage 전체를 뒤져
  토큰을 자동 감지·전역 공유하는 로직(kdw_global_pat)이 있는데, 이 파일은 그 부분은
  의도적으로 포팅하지 않았다(PC 전체를 뒤지는 건 범위가 다르고 위험도 더 크다).
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

APP_TITLE = "pc-02"
HOST_REPO = "kdw0724/pc-01"  # 이 앱이 들어있는 통합 저장소(앱은 pc-02/ 하위 폴더)
VERSION = "2.2.0"
DEFAULT_REPO = "kdw0724/my-secrets"
REPO_SLUG = Path(__file__).resolve().parent.name or "app"
CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "pc-template-apps" / REPO_SLUG
CONFIG_PATH = CONFIG_DIR / "config.json"
# 이 템플릿으로 만든 모든 PC 앱이 함께 쓰는 공용 토큰 파일(사용자 홈 디렉터리, 이 PC 밖으로 나가지 않음).
# 어느 한 앱에서 토큰을 입력·동기화하면 여기 저장되고, 다른 앱은 다음 실행 때 자동으로 읽어 쓴다.
GLOBAL_CONFIG_PATH = Path.home() / ".kdw_global_config.json"

# ---------- 로컬 설정 (localStorage 대응, 이 PC 밖으로 나가지 않음) ----------


def load_config():
    try:
        data = json.loads(CONFIG_PATH.read_text("utf-8"))
    except Exception:
        data = {}
    data.setdefault("repo", DEFAULT_REPO)
    data.setdefault("token", "")
    data.setdefault("secrets", {})
    return data


def save_config(data):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def gh_cli_token():
    if not shutil.which("gh"):
        return ""
    try:
        out = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, timeout=5
        )
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def load_global_token():
    try:
        return str(json.loads(GLOBAL_CONFIG_PATH.read_text("utf-8")).get("token", "")).strip()
    except Exception:
        return ""


def save_global_token(token):
    try:
        GLOBAL_CONFIG_PATH.write_text(
            json.dumps({"token": token}, ensure_ascii=False, indent=2), "utf-8"
        )
    except Exception:
        pass


def get_token(config):
    """공용 토큰 파일 → 환경변수 → 이 앱 설정 → gh CLI 순서로 찾는다.
    찾은 토큰이 아직 공용 파일에 없으면(다른 경로로 얻은 것이면) 공용 파일에 저장해
    다음부터는 이 템플릿의 다른 모든 앱이 바로 재사용하게 한다."""
    shared = load_global_token()
    if shared:
        return shared
    token = (
        os.environ.get("GITHUB_TOKEN")
        or os.environ.get("GH_TOKEN")
        or config.get("token", "")
        or gh_cli_token()
    )
    if token:
        save_global_token(token)
    return token


def parse_owner_repo(url, default=DEFAULT_REPO):
    s = (url or default).strip()
    s = s.replace("https://github.com/", "").strip("/")
    if s.endswith(".git"):
        s = s[:-4]
    parts = s.split("/")
    if len(parts) != 2 or not all(parts):
        raise ValueError("저장소 주소를 확인하세요")
    return parts[0], parts[1]


def send_telegram(text):
    """TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID 환경변수가 있을 때만, 실패해도 무시."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        body = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass


# ---------- GitHub Contents API 동기화 ----------


class GithubSync:
    """비공개 저장소의 secrets.json(공용) 및 data/<REPO_SLUG>/data.json(앱 전용)과 동기화."""

    def __init__(self, config_getter):
        self._config = config_getter

    def _token(self):
        return get_token(self._config())

    def _request(self, owner_repo, path, method="GET", body=None):
        token = self._token()
        if not token:
            raise RuntimeError("토큰이 없습니다 (설정에서 입력하세요)")
        url = f"https://api.github.com/repos/{owner_repo}/contents/{path}" if path \
            else f"https://api.github.com/repos/{owner_repo}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", "application/vnd.github+json")
        try:
            with urllib.request.urlopen(req, timeout=15) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise FileNotFoundError(path) from e
            msg = {401: "토큰이 잘못되었거나 만료되었습니다", 403: "토큰 권한이 없거나 요청 한도를 넘었습니다"}
            raise RuntimeError(msg.get(e.code, f"GitHub 오류 {e.code}")) from e
        except urllib.error.URLError as e:
            raise RuntimeError("GitHub에 연결할 수 없습니다") from e

    def _read(self, owner_repo, path):
        j = self._request(owner_repo, path)
        return json.loads(base64.b64decode(j["content"]).decode("utf-8")), j["sha"]

    def fetch_text(self, owner_repo, path):
        """JSON이 아닌 원본 텍스트 파일(예: main.pyw)을 그대로 읽는다."""
        j = self._request(owner_repo, path)
        return base64.b64decode(j["content"]).decode("utf-8")

    def _write(self, owner_repo, path, data, message="sync from pc-template"):
        sha = None
        try:
            _, sha = self._read(owner_repo, path)
        except FileNotFoundError:
            pass
        content = base64.b64encode(
            json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")
        body = {"message": message, "content": content}
        if sha:
            body["sha"] = sha
        return self._request(owner_repo, path, method="PUT", body=body)

    def sync_secrets(self):
        """설정창의 '저장소'가 비공개인지 확인 후 secrets.json을 읽어 로컬 암호키에 합친다."""
        config = self._config()
        owner_repo = f"{parse_owner_repo(config.get('repo'))[0]}/{parse_owner_repo(config.get('repo'))[1]}"
        repo_info = self._request(owner_repo, "")
        if not repo_info.get("private"):
            raise RuntimeError("공개 저장소는 사용할 수 없습니다")
        try:
            data, _ = self._read(owner_repo, "secrets.json")
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict):
            raise RuntimeError("secrets.json은 JSON 객체여야 합니다")
        config.setdefault("secrets", {}).update(data)
        save_config(config)
        return len(data)

    # 이 앱 전용 데이터 (항상 DEFAULT_REPO의 data/<REPO_SLUG>/data.json)
    def _data_path(self):
        return f"data/{REPO_SLUG}/data.json"

    def read_data(self):
        try:
            data, _ = self._read(DEFAULT_REPO, self._data_path())
            return data
        except FileNotFoundError:
            return {}

    def write_data(self, data):
        return self._write(DEFAULT_REPO, self._data_path(), data)

    def sync_data(self, local):
        """원격을 읽어 local과 병합(로컬 값 우선), 달라졌으면 씀. 병합 결과 반환."""
        remote = self.read_data()
        merged = {**remote, **local}
        if merged != remote:
            self.write_data(merged)
        return merged


# ---------- GUI ----------

try:
    import customtkinter as ctk

    HAS_CTK = True
except ImportError:
    HAS_CTK = False
    import tkinter as tk
    from tkinter import ttk

BG, CARD, FIELD, TEXT, SUB = "#141416", "#1e1e22", "#29292e", "#f3f1ee", "#a8a39d"


def _entry(parent, textvariable, show=None):
    if HAS_CTK:
        return ctk.CTkEntry(parent, textvariable=textvariable, show=show or "", width=360)
    e = tk.Entry(
        parent, textvariable=textvariable, show=show or "", width=48,
        bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
    )
    return e


def _label(parent, text, sub=False):
    if HAS_CTK:
        return ctk.CTkLabel(parent, text=text, text_color=(SUB if sub else TEXT), anchor="w")
    return tk.Label(parent, text=text, bg=parent["bg"] if "bg" in parent.keys() else BG,
                     fg=(SUB if sub else TEXT), anchor="w")


def _button(parent, text, command):
    if HAS_CTK:
        return ctk.CTkButton(parent, text=text, command=command)
    return tk.Button(parent, text=text, command=command, bg=FIELD, fg=TEXT, relief="flat")


class SettingsWindow:
    """비공개 저장소 동기화 / 암호키 / 백업 — webview-template 설정 모달과 동일한 3섹션."""

    def __init__(self, parent, config, sync: GithubSync, on_change):
        self.config = config
        self.sync = sync
        self.on_change = on_change

        self.win = ctk.CTkToplevel(parent) if HAS_CTK else tk.Toplevel(parent)
        self.win.title("설정")
        self.win.geometry("460x620")
        if not HAS_CTK:
            self.win.configure(bg=BG)
        self.win.grab_set()

        self._section_sync()
        self._section_secrets()
        self._section_backup()

    def _frame(self, title):
        if HAS_CTK:
            f = ctk.CTkFrame(self.win, fg_color=CARD, corner_radius=16)
            f.pack(fill="x", padx=16, pady=(16, 0))
            ctk.CTkLabel(f, text=title, font=("", 14, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        else:
            f = tk.Frame(self.win, bg=CARD)
            f.pack(fill="x", padx=16, pady=(16, 0))
            tk.Label(f, text=title, bg=CARD, fg=TEXT, font=("", 12, "bold")).pack(
                anchor="w", padx=14, pady=(12, 6)
            )
        return f

    # ---- 1. 비공개 저장소 동기화 ----
    def _section_sync(self):
        f = self._frame("비공개 저장소 동기화")
        self.repo_var = (ctk.StringVar if HAS_CTK else tk.StringVar)(value=self.config.get("repo", DEFAULT_REPO))
        self.token_var = (ctk.StringVar if HAS_CTK else tk.StringVar)(
            value=self.config.get("token", "") or load_global_token()
        )
        _label(f, "저장소 주소").pack(anchor="w", padx=14)
        _entry(f, self.repo_var).pack(fill="x", padx=14, pady=(0, 8))
        _label(f, "Personal Access Token").pack(anchor="w", padx=14)
        _entry(f, self.token_var, show="*").pack(fill="x", padx=14, pady=(0, 8))
        self.sync_status = _label(f, "", sub=True)
        self.sync_status.pack(anchor="w", padx=14)
        _button(f, "secrets.json 동기화", self._run_sync).pack(anchor="e", padx=14, pady=(4, 14))

    def _run_sync(self):
        self.config["repo"] = self.repo_var.get().strip()
        self.config["token"] = self.token_var.get().strip()
        save_config(self.config)
        # 여기서 직접 입력한 토큰은 공용 파일에도 즉시 반영해, 다른 PC 앱이 바로 재사용하게 한다
        if self.config["token"]:
            save_global_token(self.config["token"])
        threading.Thread(target=self._sync_worker, daemon=True).start()

    def _sync_worker(self):
        self._set_sync_status("동기화 중...")
        try:
            n = self.sync.sync_secrets()
            self._set_sync_status(f"{n}개 항목을 동기화했습니다")
            send_telegram(f"🔄 [{REPO_SLUG}] secrets.json 동기화 완료 ({n}개)")
            self.win.after(0, self._reload_secret_list)
            self.win.after(0, self.on_change)
        except Exception as e:
            self._set_sync_status(str(e))

    def _set_sync_status(self, text):
        self.win.after(0, lambda: self.sync_status.configure(text=text))

    # ---- 2. 암호키 ----
    def _section_secrets(self):
        f = self._frame("암호키")
        self.secret_list = f
        self._reload_secret_list()
        form = (ctk.CTkFrame(f, fg_color="transparent") if HAS_CTK else tk.Frame(f, bg=CARD))
        form.pack(fill="x", padx=14, pady=(4, 14))
        self.name_var = (ctk.StringVar if HAS_CTK else tk.StringVar)()
        self.value_var = (ctk.StringVar if HAS_CTK else tk.StringVar)()
        _entry(form, self.name_var).pack(side="left", padx=(0, 6))
        _entry(form, self.value_var, show="*").pack(side="left", padx=(0, 6))
        _button(form, "추가", self._add_secret).pack(side="left")

    def _reload_secret_list(self):
        for child in list(self.secret_list.winfo_children()):
            if getattr(child, "_is_secret_row", False):
                child.destroy()
        for name, value in self.config.get("secrets", {}).items():
            row = (ctk.CTkFrame(self.secret_list, fg_color="transparent") if HAS_CTK
                   else tk.Frame(self.secret_list, bg=CARD))
            row._is_secret_row = True
            row.pack(fill="x", padx=14, pady=2)
            _label(row, name).pack(side="left")
            _button(row, "삭제", lambda n=name: self._del_secret(n)).pack(side="right")

    def _add_secret(self):
        name = self.name_var.get().strip()
        if not name:
            return
        self.config.setdefault("secrets", {})[name] = self.value_var.get()
        save_config(self.config)
        self.name_var.set("")
        self.value_var.set("")
        self._reload_secret_list()
        self.on_change()

    def _del_secret(self, name):
        self.config.get("secrets", {}).pop(name, None)
        save_config(self.config)
        self._reload_secret_list()
        self.on_change()

    # ---- 3. 백업 ----
    def _section_backup(self):
        f = self._frame("백업")
        _label(f, "내보낸 텍스트에는 토큰과 암호키가 그대로 들어 있습니다.", sub=True).pack(
            anchor="w", padx=14
        )
        _button(f, "전체 복사 (내보내기)", self._export).pack(anchor="w", padx=14, pady=(6, 6))
        self.import_box = (
            ctk.CTkTextbox(f, height=70) if HAS_CTK
            else tk.Text(f, height=4, bg=FIELD, fg=TEXT, insertbackground=TEXT)
        )
        self.import_box.pack(fill="x", padx=14)
        _button(f, "복구 (가져오기)", self._import).pack(anchor="e", padx=14, pady=(6, 14))

    def _export(self):
        text = json.dumps(self.config, ensure_ascii=False, indent=2)
        self.win.clipboard_clear()
        self.win.clipboard_append(text)
        self._set_sync_status("설정을 복사했습니다")

    def _import(self):
        text = (self.import_box.get("1.0", "end") if HAS_CTK else self.import_box.get("1.0", "end")).strip()
        try:
            data = json.loads(text)
            if not isinstance(data, dict) or not any(k in data for k in ("repo", "token", "secrets")):
                raise ValueError
        except Exception:
            self._set_sync_status("올바른 백업 JSON을 붙여넣으세요")
            return
        for k in ("repo", "token"):
            if isinstance(data.get(k), str):
                self.config[k] = data[k]
        if isinstance(data.get("secrets"), dict):
            self.config["secrets"] = data["secrets"]
        save_config(self.config)
        self.repo_var.set(self.config.get("repo", DEFAULT_REPO))
        self.token_var.set(self.config.get("token", ""))
        self._reload_secret_list()
        self._set_sync_status("설정을 복구했습니다")
        self.on_change()


class App:
    def __init__(self):
        self.config = load_config()
        self.sync = GithubSync(lambda: self.config)

        if HAS_CTK:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("blue")
            self.root = ctk.CTk()
        else:
            self.root = tk.Tk()
            self.root.configure(bg=BG)
            style = ttk.Style(self.root)
            try:
                style.theme_use("clam")
            except Exception:
                pass

        self.root.title(f"{APP_TITLE} — {REPO_SLUG}")
        self.root.geometry("720x480")
        self._build_ui()
        self.root.after(200, self._auto_sync)

    def _build_ui(self):
        if HAS_CTK:
            bar = ctk.CTkFrame(self.root, height=48)
            bar.pack(fill="x")
            ctk.CTkButton(
                bar, text=f"v{VERSION} 🔄", width=100, fg_color="transparent",
                command=self._refresh,
            ).pack(side="left", padx=8, pady=8)
            ctk.CTkButton(bar, text="✕ 종료", width=80, command=self.root.destroy).pack(
                side="right", padx=8, pady=8
            )
            ctk.CTkButton(bar, text="⚙ 설정", width=80, command=self._open_settings).pack(
                side="right", padx=8, pady=8
            )
            self.status = ctk.CTkLabel(self.root, text="대기 중", text_color=SUB)
            self.status.pack(anchor="w", padx=16, pady=(8, 0))
            self.body = ctk.CTkFrame(self.root)
            self.body.pack(fill="both", expand=True, padx=16, pady=16)
        else:
            bar = tk.Frame(self.root, bg=BG, height=48)
            bar.pack(fill="x")
            tk.Button(bar, text=f"v{VERSION} 🔄", command=self._refresh).pack(
                side="left", padx=8, pady=8
            )
            tk.Button(bar, text="✕ 종료", command=self.root.destroy).pack(
                side="right", padx=8, pady=8
            )
            tk.Button(bar, text="⚙ 설정", command=self._open_settings).pack(
                side="right", padx=8, pady=8
            )
            self.status = tk.Label(self.root, text="대기 중", bg=BG, fg=SUB, anchor="w")
            self.status.pack(fill="x", padx=16, pady=(8, 0))
            self.body = tk.Frame(self.root, bg=BG)
            self.body.pack(fill="both", expand=True, padx=16, pady=16)

    def _set_status(self, text):
        self.root.after(0, lambda: self.status.configure(text=text))

    def _open_settings(self):
        SettingsWindow(self.root, self.config, self.sync, lambda: self._set_status("설정이 갱신되었습니다"))

    def _auto_sync(self):
        """시작 시 자동 호출: 데이터 동기화만 한다(자가 업데이트는 하지 않음)."""
        if get_token(self.config):
            threading.Thread(target=self._sync_worker, daemon=True).start()
        else:
            self._set_status("토큰 없음 — ⚙ 설정에서 입력하세요")

    def _sync_worker(self):
        self._set_status("동기화 중...")
        try:
            self.sync.sync_data({})
            self._set_status("동기화 완료")
        except Exception as e:
            self._set_status(f"동기화 실패: {e}")

    def _refresh(self):
        """상단바 새로고침(🔄) 버튼: 데이터 동기화 + GitHub 최신 main.pyw로 자가 업데이트 후 재시작."""
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        self._set_status("동기화 중...")
        try:
            self.sync.sync_data({})
        except Exception as e:
            self._set_status(f"동기화 실패: {e}")
        self._set_status("업데이트 확인 중...")
        try:
            latest_src = self._fetch_latest_src()
            if not latest_src.strip():
                raise RuntimeError("빈 파일입니다")
            current_path = Path(__file__).resolve()
            current_path.write_text(latest_src, encoding="utf-8")
            self._set_status("업데이트 완료 — 재시작합니다")
            self.root.after(400, self._restart)
        except Exception as e:
            self._set_status(f"업데이트 실패: {e}")

    def _fetch_latest_src(self):
        """가장 최근 커밋된 브랜치의 raw 코드를 받는다(실패 시 main 폴백)."""
        def get(url):
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "pc-app"}), timeout=15) as r:
                return r.read().decode("utf-8")
        branch = "main"
        try:
            brs = json.loads(get(f"https://api.github.com/repos/{HOST_REPO}/branches?per_page=100"))
            best = ""
            for b in brs:
                c = json.loads(get(f"https://api.github.com/repos/{HOST_REPO}/commits/{b['name']}"))
                d = c["commit"]["committer"]["date"]
                if d > best:
                    best, branch = d, b["name"]
        except Exception:
            branch = "main"
        return get(f"https://raw.githubusercontent.com/{HOST_REPO}/{branch}/{REPO_SLUG}/main.pyw")

    def _restart(self):
        subprocess.Popen([sys.executable, str(Path(__file__).resolve())])
        self.root.destroy()
        os._exit(0)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
