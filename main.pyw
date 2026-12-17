#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""pc-template: 순수 PC 데스크톱 유틸리티 베이스 (단일 파일)

kdw0724/my-secrets 저장소와 두 종류로 동기화한다.
  - secrets.json          : 여러 앱이 공유하는 API 키 등
  - data/<REPO_SLUG>/data.json : 이 앱 전용 데이터(저장소명으로 자동 격리)

토큰은 이 파일이나 저장소에 절대 적지 않는다. 실행 시 다음 순서로 찾는다:
  1) 환경변수 GITHUB_TOKEN 또는 GH_TOKEN
  2) 로컬 PC에 저장된 설정(%APPDATA%/pc-template-apps/<REPO_SLUG>/config.json, 이 앱 전용, 커밋되지 않음)
  3) `gh auth token` (GitHub CLI 로그인 상태)
찾지 못하면 설정 팝업에서 1회 입력하면 2)에 저장된다.
"""

import base64
import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

APP_TITLE = "PC Template"
SECRETS_REPO = "kdw0724/my-secrets"
REPO_SLUG = Path(__file__).resolve().parent.name or "app"
CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "pc-template-apps" / REPO_SLUG
CONFIG_PATH = CONFIG_DIR / "config.json"

# ---------- 로컬 설정 (토큰은 여기, 이 폴더 밖으로 절대 나가지 않음) ----------


def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text("utf-8"))
    except Exception:
        return {}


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


def get_token(config):
    return (
        os.environ.get("GITHUB_TOKEN")
        or os.environ.get("GH_TOKEN")
        or config.get("token", "")
        or gh_cli_token()
    )


# ---------- GitHub Contents API 동기화 ----------


class GithubSync:
    """kdw0724/my-secrets의 secrets.json, data/<REPO_SLUG>/data.json과 읽기·쓰기 동기화."""

    def __init__(self, token_getter):
        self._token_getter = token_getter

    def _request(self, path, method="GET", body=None):
        token = self._token_getter()
        if not token:
            raise RuntimeError("토큰이 없습니다 (설정에서 입력하세요)")
        url = f"https://api.github.com/repos/{SECRETS_REPO}/contents/{path}"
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
            raise RuntimeError(f"GitHub 오류 {e.code}") from e

    def read(self, path):
        j = self._request(path)
        return json.loads(base64.b64decode(j["content"]).decode("utf-8")), j["sha"]

    def write(self, path, data, message="sync from pc-template"):
        sha = None
        try:
            _, sha = self.read(path)
        except FileNotFoundError:
            pass
        content = base64.b64encode(
            json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")
        body = {"message": message, "content": content}
        if sha:
            body["sha"] = sha
        return self._request(path, method="PUT", body=body)

    # 공용 비밀키
    def read_secrets(self):
        try:
            data, _ = self.read("secrets.json")
            return data
        except FileNotFoundError:
            return {}

    def write_secrets(self, data):
        return self.write("secrets.json", data)

    # 이 앱 전용 데이터 (data/<REPO_SLUG>/data.json)
    def _data_path(self):
        return f"data/{REPO_SLUG}/data.json"

    def read_data(self):
        try:
            data, _ = self.read(self._data_path())
            return data
        except FileNotFoundError:
            return {}

    def write_data(self, data):
        return self.write(self._data_path(), data)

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


class SettingsDialog:
    """토큰 / 연동 저장소 주소를 입력하는 팝업."""

    def __init__(self, parent, config, on_save):
        self.config = config
        self.on_save = on_save
        if HAS_CTK:
            win = ctk.CTkToplevel(parent)
            win.title("설정")
            win.geometry("420x220")
            win.grab_set()
            ctk.CTkLabel(win, text="GitHub Personal Access Token").pack(
                anchor="w", padx=16, pady=(16, 4)
            )
            self.token_var = ctk.StringVar(value=config.get("token", ""))
            ctk.CTkEntry(win, textvariable=self.token_var, show="*", width=380).pack(
                padx=16
            )
            ctk.CTkLabel(win, text=f"동기화 대상: {SECRETS_REPO}  /  data/{REPO_SLUG}/").pack(
                anchor="w", padx=16, pady=(12, 4)
            )
            ctk.CTkButton(win, text="저장", command=lambda: self._save(win)).pack(
                pady=16
            )
            self.win = win
        else:
            win = tk.Toplevel(parent)
            win.title("설정")
            win.configure(bg="#1e1e1e")
            win.geometry("420x220")
            win.grab_set()
            fg = "#e5e5e5"
            tk.Label(
                win, text="GitHub Personal Access Token", bg="#1e1e1e", fg=fg
            ).pack(anchor="w", padx=16, pady=(16, 4))
            self.token_var = tk.StringVar(value=config.get("token", ""))
            tk.Entry(
                win, textvariable=self.token_var, show="*", width=48, bg="#2b2b2b", fg=fg,
                insertbackground=fg,
            ).pack(padx=16)
            tk.Label(
                win,
                text=f"동기화 대상: {SECRETS_REPO}  /  data/{REPO_SLUG}/",
                bg="#1e1e1e",
                fg="#9a9a9a",
            ).pack(anchor="w", padx=16, pady=(12, 4))
            tk.Button(win, text="저장", command=lambda: self._save(win)).pack(pady=16)
            self.win = win

    def _save(self, win):
        self.config["token"] = self.token_var.get().strip()
        save_config(self.config)
        self.on_save(self.config)
        win.destroy()


class App:
    def __init__(self):
        self.config = load_config()
        self.sync = GithubSync(lambda: get_token(self.config))

        if HAS_CTK:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("blue")
            self.root = ctk.CTk()
        else:
            self.root = tk.Tk()
            self.root.configure(bg="#1e1e1e")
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
            bar.pack(fill="x", padx=0, pady=0)
            ctk.CTkLabel(bar, text=APP_TITLE, font=("", 16, "bold")).pack(
                side="left", padx=16
            )
            ctk.CTkButton(bar, text="⚙ 설정", width=80, command=self._open_settings).pack(
                side="right", padx=8, pady=8
            )
            ctk.CTkButton(
                bar, text="🔄 동기화", width=90, command=self._manual_sync
            ).pack(side="right", padx=8, pady=8)
            self.status = ctk.CTkLabel(self.root, text="대기 중", text_color="#9a9a9a")
            self.status.pack(anchor="w", padx=16, pady=(8, 0))
            self.body = ctk.CTkFrame(self.root)
            self.body.pack(fill="both", expand=True, padx=16, pady=16)
        else:
            bar = tk.Frame(self.root, bg="#141416", height=48)
            bar.pack(fill="x")
            tk.Label(
                bar, text=APP_TITLE, bg="#141416", fg="#e5e5e5", font=("", 13, "bold")
            ).pack(side="left", padx=16, pady=10)
            tk.Button(bar, text="⚙ 설정", command=self._open_settings).pack(
                side="right", padx=8, pady=8
            )
            tk.Button(bar, text="🔄 동기화", command=self._manual_sync).pack(
                side="right", padx=8, pady=8
            )
            self.status = tk.Label(
                self.root, text="대기 중", bg="#1e1e1e", fg="#9a9a9a", anchor="w"
            )
            self.status.pack(fill="x", padx=16, pady=(8, 0))
            self.body = tk.Frame(self.root, bg="#1e1e1e")
            self.body.pack(fill="both", expand=True, padx=16, pady=16)

    def _set_status(self, text):
        self.root.after(0, lambda: self.status.configure(text=text))

    def _open_settings(self):
        SettingsDialog(self.root, self.config, self._on_config_saved)

    def _on_config_saved(self, config):
        self.config = config
        self._manual_sync()

    def _auto_sync(self):
        if get_token(self.config):
            self._manual_sync()
        else:
            self._set_status("토큰 없음 — ⚙ 설정에서 입력하세요")

    def _manual_sync(self):
        threading.Thread(target=self._sync_worker, daemon=True).start()

    def _sync_worker(self):
        self._set_status("동기화 중...")
        try:
            self.sync.sync_data({})
            self.sync.read_secrets()
            self._set_status("동기화 완료")
        except Exception as e:
            self._set_status(f"동기화 실패: {e}")

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
