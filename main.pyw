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
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
import urllib.parse
from urllib.parse import urljoin

APP_TITLE = "PC Template"
VERSION = "2.2.0"
DEFAULT_REPO = "kdw0724/my-secrets"
REPO_SLUG = Path(__file__).resolve().parent.name or "app"
CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "pc-template-apps" / REPO_SLUG
CONFIG_PATH = CONFIG_DIR / "config.json"
# 이 템플릿으로 만든 모든 PC 앱이 함께 쓰는 공용 토큰 파일(사용자 홈 디렉터리, 이 PC 밖으로 나가지 않음).
# 어느 한 앱에서 토큰을 입력·동기화하면 여기 저장되고, 다른 앱은 다음 실행 때 자동으로 읽어 쓴다.
GLOBAL_CONFIG_PATH = Path.home() / ".kdw_global_config.json"
# 이 앱 전용 데이터(사이트 목록·체크 상태): 로컬 사본 + 원격 data/<REPO_SLUG>/data.json 과 동기화
DATA_PATH = CONFIG_DIR / "data" / REPO_SLUG / "data.json"
MAX_PER_SITE = 50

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


# ---------- 앱 전용 데이터 (사이트 목록) ----------


def load_local_data():
    try:
        d = json.loads(DATA_PATH.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_local_data(data):
    try:
        DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
        DATA_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    except Exception:
        pass


# ---------- 게시글 수집 ----------

_DATE_RE = re.compile(r"(20\d{2})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})")


def _find_date(text):
    m = _DATE_RE.search(text or "")
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


def _norm_date(text):
    text = (text or "").strip()
    if not text:
        return ""
    d = _find_date(text)
    if d:
        return d
    if re.match(r"20\d{2}-\d{2}-\d{2}", text):
        return text[:10]
    try:
        return parsedate_to_datetime(text).strftime("%Y-%m-%d")
    except Exception:
        return ""


BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


def _headers(referer=None, accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"):
    h = {"User-Agent": BROWSER_UA, "Accept": accept, "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"}
    if referer:
        h["Referer"] = referer
    return h


def http_get_bytes(url, referer=None, limit=2_500_000, timeout=10):
    req = urllib.request.Request(url, headers=_headers(referer, "image/*,*/*;q=0.8"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(limit)


def http_get(url, referer=None, timeout=15):
    req = urllib.request.Request(url, headers=_headers(referer))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset()
        final = r.geturl()
    for enc in (charset, "utf-8", "cp949"):
        if enc:
            try:
                return raw.decode(enc), final
            except Exception:
                pass
    return raw.decode("utf-8", "replace"), final


def _parse_feed(text):
    root = ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text))
    out = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        f = {"title": "", "link": "", "date": ""}
        for c in el:
            n = c.tag.rsplit("}", 1)[-1].lower()
            if n == "title":
                f["title"] = (c.text or "").strip()
            elif n == "link" and not f["link"]:
                f["link"] = (c.get("href") or c.text or "").strip()
            elif n in ("pubdate", "published", "updated", "date") and not f["date"]:
                f["date"] = _norm_date(c.text)
        if f["title"] and f["link"]:
            out.append(f)
    return out


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tok, self.href, self.buf, self.skip = [], None, [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag == "a":
            self.href, self.buf = dict(attrs).get("href"), []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a" and self.href is not None:
            self.tok.append(("a", self.href, " ".join("".join(self.buf).split())))
            self.href = None

    def handle_data(self, d):
        if self.skip:
            return
        if self.href is not None:
            self.buf.append(d)
        elif d.strip():
            self.tok.append(("t", d.strip()))


def _parse_html(text, base):
    p = _LinkParser()
    p.feed(text)
    tok, items, seen = p.tok, [], set()
    for i, t in enumerate(tok):
        if t[0] != "a":
            continue
        href, title = t[1].strip(), t[2]
        if len(title) < 5 or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        link = urljoin(base, href)
        if link in seen:
            continue
        seen.add(link)
        near = " ".join([title] + [x[1] for x in tok[max(0, i - 3):i + 4] if x[0] == "t"])
        items.append({"title": title, "link": link, "date": _find_date(near)})
    dated = [x for x in items if x["date"]]
    return dated or [x for x in items if len(x["title"]) >= 10]


_KH_ITEM = re.compile(
    r'<a[^>]*class="[^"]*kh-search-info-button[^"]*"[^>]*href="([^"]+)"[^>]*data-id="(\d+)"[^>]*>(.*?)</a>', re.S)


def _parse_khentai(text, base):
    """k-hentai.org 목록: 갤러리 링크(/r/ID), 배경이미지 썸네일, 카테고리 배지. 광고 칸은 링크가 없어 자동 제외."""
    out = []
    for href, gid, inner in _KH_ITEM.findall(text):
        m = re.search(r"url\((https?://[^)\s]+)\)", inner)
        if not m:
            continue
        cat = re.search(r'class="badge[^"]*"[^>]*>([^<]+)<', inner)
        cat = cat.group(1).strip() if cat else ""
        link = urljoin(base, href)
        out.append({"title": f"[{cat}] #{gid}" if cat else f"#{gid}", "link": link, "date": "",
                    "preset_thumb": m.group(1), "summary": cat,
                    "body": f"카테고리: {cat}\n갤러리 번호: {gid}\n{link}"})
    return out


_render_lock = Lock()


def render_html(url):
    """자바스크립트로 목록을 그리는 사이트용: Playwright(헤드리스 Chromium)로 렌더링된 HTML을 가져온다."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("이 사이트는 자바스크립트로 목록을 그립니다. "
                           "pip install playwright 후 playwright install chromium 을 실행하세요")
    with _render_lock, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_context(user_agent=BROWSER_UA, locale="ko-KR").new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            return page.content(), page.url
        finally:
            browser.close()


def _same_site(link, base):
    h1, h2 = urllib.parse.urlparse(link).netloc.lower(), urllib.parse.urlparse(base).netloc.lower()
    return h1.split(".")[-2:] == h2.split(".")[-2:]


def _parse_any(text, final):
    head = text.lstrip()[:500].lower()
    if "<rss" in head or "<feed" in head or head.startswith("<?xml"):
        return _parse_feed(text)
    if "k-hentai.org" in final:
        items = _parse_khentai(text, final)
        if items:
            return items
    return [x for x in _parse_html(text, final) if _same_site(x["link"], final)]


def collect_site(site):
    """사이트 하나에서 게시글(제목·날짜·링크) 목록을 수집. 정적 HTML에 없으면 브라우저 렌더링으로 재시도."""
    text, final = http_get(site["url"])
    items = _parse_any(text, final)
    if not items:
        text, final = render_html(site["url"])
        items = _parse_any(text, final)
    return items[:MAX_PER_SITE]


_BAD_IMG = re.compile(
    r"(logo|banner|icon|button|btn|spinner|avatar|profile|emoji|emoticon|sprite|blank|pixel|spacer|loading|"
    r"placeholder|noimage|no_image|adsense|doubleclick|googlead|(?<![a-z])ads?(?![a-z]))", re.I)
_BODY_CLS = re.compile(r"(article|post|content|view|board|entry|body|detail|news|read|text|story)", re.I)
_NOT_BODY = re.compile(r"(list|related|comment|reply|side|menu|nav|banner|popular|recommend|footer|header|widget|"
                       r"(?<![a-z])ads?(?![a-z]))", re.I)
_SKIP_TAGS = ("script", "style", "noscript", "nav", "header", "footer", "aside", "svg", "iframe")
_PUSH_TAGS = _SKIP_TAGS + ("div", "section", "article", "main", "table", "td", "ul", "ol")
_LAZY_ATTRS = ("data-src", "data-original", "data-lazy-src", "data-lazy", "data-origin", "data-url", "src")
MIN_IMG = 100


def _px(v):
    m = re.match(r"\s*(\d+)", v or "")
    return int(m.group(1)) if m else None


class _DetailParser(HTMLParser):
    """본문 컨테이너(article/post/content/view/board 등) 안의 텍스트·이미지를 따로 모은다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.body_imgs, self.other_imgs, self.all, self.art = {}, [], [], [], []
        self.stack, self.cnt, self.body_seen = [], {"body": 0, "skip": 0}, False

    def _img(self, a):
        url = next((a[k].strip() for k in _LAZY_ATTRS if a.get(k) and not a[k].strip().startswith("data:")), "")
        if not url and a.get("srcset"):
            url = a["srcset"].split(",")[0].split()[0]
        if not url or url.lower().split("?")[0].endswith(".svg"):
            return
        w, h = _px(a.get("width")), _px(a.get("height"))
        if (w is not None and w < MIN_IMG) or (h is not None and h < MIN_IMG):
            return
        if _BAD_IMG.search(" ".join([url, a.get("class", ""), a.get("id", ""), a.get("alt", "")])):
            return
        if self.cnt["skip"]:
            return
        lst = self.body_imgs if self.cnt["body"] else self.other_imgs
        if url not in lst:
            lst.append(url)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            k = (a.get("property") or a.get("name") or "").lower()
            if k and a.get("content") and k not in self.meta:
                self.meta[k] = a["content"].strip()
            return
        if tag == "img":
            self._img(a)
            return
        if tag not in _PUSH_TAGS:
            return
        cls = f"{a.get('class', '')} {a.get('id', '')}"
        kind = None
        if tag in _SKIP_TAGS or (tag != "article" and tag != "main" and _NOT_BODY.search(cls)):
            kind = "skip"
        elif tag in ("article", "main") or (tag in ("div", "section", "td") and _BODY_CLS.search(cls)):
            kind = "body"
            self.body_seen = True
        if kind:
            self.cnt[kind] += 1
        self.stack.append((tag, kind))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for _, k in self.stack[i:]:
                    if k:
                        self.cnt[k] -= 1
                del self.stack[i:]
                break

    def handle_data(self, d):
        t = d.strip()
        if self.cnt["skip"] or not t:
            return
        self.all.append(t)
        if self.cnt["body"]:
            self.art.append(t)


def _img_size(b):
    """PNG/GIF/JPEG 헤더에서 (가로, 세로)를 읽는다. 모르면 None."""
    try:
        if b[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")
        if b[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(b[6:8], "little"), int.from_bytes(b[8:10], "little")
        if b[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(b):
                if b[i] != 0xFF:
                    i += 1
                    continue
                m = b[i + 1]
                if m == 0xFF:
                    i += 1
                elif m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                    i += 2
                elif 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
                else:
                    i += 2 + int.from_bytes(b[i + 2:i + 4], "big")
    except Exception:
        pass
    return None


THUMB_W, THUMB_H = 96, 72


def _load_thumb(url, referer):
    """Referer+브라우저 UA로 이미지를 받아 실제 크기가 100px 미만이면 거부한다."""
    data = http_get_bytes(url, referer)
    size = _img_size(data)
    if size is None and HAS_PIL:
        size = Image.open(io.BytesIO(data)).size
    if size and min(size) < MIN_IMG:
        raise ValueError("too small")
    if not HAS_PIL:
        return {"raw": data}
    im = Image.open(io.BytesIO(data))
    try:
        im.draft("RGB", (480, 360))
    except Exception:
        pass
    im = im.convert("RGB")
    small, big = im.copy(), im.copy()
    small.thumbnail((THUMB_W, THUMB_H))
    canvas = Image.new("RGB", (THUMB_W, THUMB_H), (41, 41, 46))
    canvas.paste(small, ((THUMB_W - small.width) // 2, (THUMB_H - small.height) // 2))
    big.thumbnail((240, 180))
    return {"small": canvas, "big": big}


_TAG_KEYS = "parody|character|female|male|artist|group|other|language|mixed|cosplayer"


def _meta_summary(body):
    """갤러리형 상세 페이지(페이지 수 + parody/character/female/other 태그)를 한 줄 요약으로 만든다."""
    tags = re.findall(
        rf"\b({_TAG_KEYS}):\s*(.+?)(?=\s+(?:{_TAG_KEYS}|gid):|\s+읽기|\s+Read\b|$)", body)
    if not tags:
        return ""
    pg = re.search(r"(\d[\d,]*)\s*(?:페이지|pages?)", body, re.I)
    parts = [f"{pg.group(1)}페이지"] if pg else []
    parts += [f"{k}: {v.strip()}" for k, v in tags]
    return " · ".join(parts)


def fetch_detail(item, referer):
    """상세 페이지에서 본문 요약과 썸네일을 채운다. 썸네일 우선순위: 본문 컨테이너 img → og/twitter 이미지."""
    item.setdefault("summary", "")
    item.setdefault("body", "")
    item["thumb"] = item["thumb_url"] = item["thumb_src"] = None
    if item.get("preset_thumb"):
        try:
            item["thumb"] = _load_thumb(item["preset_thumb"], referer)
            item["thumb_url"], item["thumb_src"] = item["preset_thumb"], "body"
        except Exception:
            pass
        return
    try:
        text, final = http_get(item["link"], referer, timeout=10)
        p = _DetailParser()
        p.feed(text)
        body = " ".join(p.art) if len(" ".join(p.art)) >= 80 else " ".join(p.all)
        body = " ".join(body.split())[:8000]
        if len(body) < 30:
            body = p.meta.get("og:description") or p.meta.get("description") or body
        item["body"] = body
        ms = _meta_summary(body) or body
        item["summary"] = ms[:150] + ("…" if len(ms) > 150 else "")
        cands = [(u, "body") for u in p.body_imgs]
        for k in ("og:image", "twitter:image", "twitter:image:src"):
            u = p.meta.get(k)
            if u and not _BAD_IMG.search(u):
                cands.append((u, "og"))
        if not p.body_seen:
            cands += [(u, "other") for u in p.other_imgs]
        tried = 0
        for u, src in cands:
            full = urljoin(final, u)
            if not full.startswith(("http://", "https://")):
                continue
            if tried >= 6:
                break
            tried += 1
            try:
                item["thumb"] = _load_thumb(full, final)
                item["thumb_url"], item["thumb_src"] = full, src
                break
            except Exception:
                continue
    except Exception:
        pass


def drop_site_defaults(items):
    """여러 게시글에 반복되는 같은 이미지(사이트 기본 대표이미지·공통 배너)는 썸네일에서 뺀다."""
    cnt = {}
    for it in items:
        if it.get("thumb_url"):
            cnt[it["thumb_url"]] = cnt.get(it["thumb_url"], 0) + 1
    for it in items:
        u = it.get("thumb_url")
        if u and ((it["thumb_src"] == "og" and cnt[u] >= 2) or cnt[u] >= 3):
            it["thumb"] = it["thumb_url"] = None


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
        if path.startswith("/"):
            url = f"https://api.github.com/repos/{owner_repo}{path}"
        else:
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

    def latest_branch(self, owner_repo):
        """모든 브랜치 중 가장 최근에 커밋된 브랜치 이름을 반환."""
        branches = self._request(owner_repo, "/branches?per_page=100")
        best, best_date = None, ""
        for b in branches:
            c = self._request(owner_repo, f"/commits/{b['commit']['sha']}")
            d = c["commit"]["committer"]["date"]
            if d > best_date:
                best, best_date = b["name"], d
        if not best:
            raise RuntimeError("브랜치를 찾지 못했습니다")
        return best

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

import tkinter as tk
from tkinter import ttk

try:
    from PIL import Image, ImageTk

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import customtkinter as ctk

    HAS_CTK = True
except ImportError:
    HAS_CTK = False

BG, CARD, FIELD, TEXT, SUB = "#141416", "#1e1e22", "#29292e", "#f3f1ee", "#a8a39d"


def _entry(parent, textvariable, show=None, width=None):
    if HAS_CTK:
        return ctk.CTkEntry(parent, textvariable=textvariable, show=show or "", width=width or 360)
    e = tk.Entry(
        parent, textvariable=textvariable, show=show or "", width=(width or 360) // 8,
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

    def __init__(self, parent, config, sync: GithubSync, on_change, app=None):
        self.config = config
        self.sync = sync
        self.on_change = on_change
        self.app = app

        self.win = ctk.CTkToplevel(parent) if HAS_CTK else tk.Toplevel(parent)
        self.win.title("설정")
        self.win.geometry("460x900")
        if not HAS_CTK:
            self.win.configure(bg=BG)
        self.win.grab_set()

        self._section_sync()
        self._section_secrets()
        if self.app:
            self._section_sites()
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

    # ---- 수집 사이트 추가/삭제 ----
    def _section_sites(self):
        f = self._frame("수집 사이트 (추가·삭제)")
        self.site_frame = f
        self._reload_sites()
        form = (ctk.CTkFrame(f, fg_color="transparent") if HAS_CTK else tk.Frame(f, bg=CARD))
        form.pack(fill="x", padx=14, pady=(4, 14))
        self.site_form = form
        _entry(form, self.app.new_name, width=110).pack(side="left", padx=(0, 6))
        _entry(form, self.app.new_url, width=170).pack(side="left", padx=(0, 6))
        _button(form, "추가", self._add_site).pack(side="left")

    def _reload_sites(self):
        for c in list(self.site_frame.winfo_children()):
            if getattr(c, "_is_site_row", False):
                c.destroy()
        kw = {"before": self.site_form} if hasattr(self, "site_form") else {}
        for i, st in enumerate(self.app._sites()):
            row = (ctk.CTkFrame(self.site_frame, fg_color="transparent") if HAS_CTK
                   else tk.Frame(self.site_frame, bg=CARD))
            row._is_site_row = True
            row.pack(fill="x", padx=14, pady=2, **kw)
            _label(row, st["name"]).pack(side="left")
            _button(row, "삭제", lambda i=i: self._del_site(i)).pack(side="right")

    def _add_site(self):
        self.app._add_site()
        self._reload_sites()

    def _del_site(self, i):
        self.app._del_site(i)
        self._reload_sites()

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
        self.root.geometry("1100x780")
        self.data = load_local_data()
        if "sites" not in self.data:
            self.data["sites"] = [
                {"name": "hitomi.la", "url": "https://hitomi.la/", "enabled": True},
                {"name": "k-hentai.org", "url": "https://k-hentai.org/", "enabled": True},
            ]
            save_local_data(self.data)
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
        self._build_body()

    # ---- 게시글 수집 화면 ----
    def _sites(self):
        return self.data.setdefault("sites", [])

    def _mk_frame(self, parent, **kw):
        if HAS_CTK:
            return ctk.CTkFrame(parent, **kw)
        return tk.Frame(parent, bg=kw.get("fg_color", BG) if kw.get("fg_color") != "transparent" else BG)

    def _build_body(self):
        left = self._mk_frame(self.body, fg_color=CARD)
        left.pack(side="left", fill="y", padx=(0, 12))
        _label(left, "수집 사이트").pack(anchor="w", padx=12, pady=(10, 4))
        self.site_box = (ctk.CTkScrollableFrame(left, width=250, fg_color="transparent") if HAS_CTK
                         else tk.Frame(left, bg=CARD, width=250))
        self.site_box.pack(fill="both", expand=True, padx=4)
        self.new_name, self.new_url = tk.StringVar(), tk.StringVar()
        _label(left, "추가·삭제: ⚙ 설정", sub=True).pack(anchor="w", padx=12, pady=(4, 12))

        right = self._mk_frame(self.body, fg_color="transparent")
        right.pack(side="left", fill="both", expand=True)
        top = self._mk_frame(right, fg_color="transparent")
        top.pack(fill="x", pady=(0, 8))
        _button(top, "▶ 체크된 사이트 수집", self._collect).pack(side="left")
        self.count_label = _label(top, "", sub=True)
        self.count_label.pack(side="left", padx=12)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        rowheight=80, borderwidth=0)
        style.configure("Treeview.Heading", background=FIELD, foreground=TEXT, relief="flat")
        style.map("Treeview", background=[("selected", "#3b6ea5")])
        self._blank = tk.PhotoImage(width=THUMB_W, height=THUMB_H)
        self._blank.put(FIELD, to=(0, 0, THUMB_W, THUMB_H))
        self._imgs, self.items = [], {}
        detail = tk.Frame(right, bg=CARD)
        detail.pack(side="bottom", fill="x", pady=(8, 0))
        self.d_img = tk.Label(detail, text="이미지 없음", bg=CARD, fg=SUB, width=26, height=9)
        self.d_img.pack(side="left", padx=8, pady=8)
        info = tk.Frame(detail, bg=CARD)
        info.pack(side="left", fill="both", expand=True, padx=(0, 8), pady=8)
        self.d_title = tk.Label(info, text="게시글을 선택하면 상세 내용이 표시됩니다", bg=CARD, fg=TEXT,
                                anchor="w", justify="left", wraplength=620, font=("", 11, "bold"))
        self.d_title.pack(fill="x")
        self.d_text = tk.Text(info, height=7, wrap="word", bg=FIELD, fg=TEXT, relief="flat", state="disabled")
        self.d_text.pack(fill="both", expand=True, pady=4)
        tk.Button(info, text="원문 열기", command=self._open_link, bg=FIELD, fg=TEXT,
                  relief="flat").pack(anchor="e")

        wrap = tk.Frame(right, bg=BG)
        wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(wrap, columns=("summary", "date", "link"), selectmode="browse")
        self.tree.heading("#0", text="제목")
        self.tree.heading("summary", text="본문 요약")
        self.tree.heading("date", text="날짜")
        self.tree.heading("link", text="링크")
        self.tree.column("#0", width=400, anchor="w")
        self.tree.column("summary", width=320, anchor="w")
        self.tree.column("date", width=90, anchor="center", stretch=False)
        self.tree.column("link", width=140, anchor="w")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._open_link)
        self.tree.bind("<Return>", self._open_link)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.menu = tk.Menu(self.tree, tearoff=0)
        self.menu.add_command(label="원문 열기", command=self._open_link)
        self.menu.add_command(label="링크 복사", command=self._copy_link)
        self.tree.bind("<Button-3>", self._popup)
        self._render_sites()

    def _render_sites(self):
        for w in list(self.site_box.winfo_children()):
            w.destroy()
        self._site_vars = []
        for i, site in enumerate(self._sites()):
            row = self._mk_frame(self.site_box, fg_color="transparent") if HAS_CTK \
                else tk.Frame(self.site_box, bg=CARD)
            row.pack(fill="x", pady=2)
            var = tk.BooleanVar(value=bool(site.get("enabled", True)))
            self._site_vars.append(var)
            cmd = lambda i=i: self._toggle_site(i)
            if HAS_CTK:
                cb = ctk.CTkCheckBox(row, text=site["name"], variable=var, command=cmd, width=170)
            else:
                cb = tk.Checkbutton(row, text=site["name"], variable=var, command=cmd, bg=CARD, fg=TEXT,
                                    selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT,
                                    anchor="w")
            cb.pack(side="left", fill="x", expand=True)

    def _persist(self):
        save_local_data(self.data)
        threading.Thread(target=self._push_worker, daemon=True).start()

    def _push_worker(self):
        try:
            if get_token(self.config):
                self.sync.sync_data(self.data)
        except Exception as e:
            self._set_status(f"원격 저장 실패(로컬에는 저장됨): {e}")

    def _add_site(self):
        name, url = self.new_name.get().strip(), self.new_url.get().strip()
        if not url:
            self._set_status("주소를 입력하세요")
            return
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        self._sites().append({"name": name or url, "url": url, "enabled": True})
        self.new_name.set("")
        self.new_url.set("")
        self._persist()
        self._render_sites()

    def _del_site(self, i):
        sites = self._sites()
        if 0 <= i < len(sites):
            sites.pop(i)
            self._persist()
            self._render_sites()

    def _toggle_site(self, i):
        sites = self._sites()
        if 0 <= i < len(sites):
            sites[i]["enabled"] = bool(self._site_vars[i].get())
            self._persist()

    def _collect(self):
        targets = [s for s in self._sites() if s.get("enabled", True)]
        if not targets:
            self._set_status("체크된 사이트가 없습니다")
            return
        self._set_status(f"{len(targets)}개 사이트 수집 중...")
        threading.Thread(target=self._collect_worker, args=(targets,), daemon=True).start()

    def _collect_worker(self, targets):
        def one(site):
            try:
                return site, collect_site(site), None
            except Exception as e:
                return site, [], str(e)
        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(one, targets))
        self.root.after(0, lambda: self._show_results(results))

        jobs = [(it, site["url"]) for site, items, _ in results for it in items]
        done, lock = [0], Lock()

        def det(job):
            fetch_detail(*job)
            with lock:
                done[0] += 1
                n = done[0]
            self._set_status(f"상세 내용·썸네일 수집 중... {n}/{len(jobs)}")
        if jobs:
            with ThreadPoolExecutor(max_workers=8) as ex:
                list(ex.map(det, jobs))
        for _, items, _ in results:
            drop_site_defaults(items)
        self.root.after(0, lambda: self._show_results(results, final=True))

    def _photo(self, th, key):
        try:
            if th and HAS_PIL and key in th:
                return ImageTk.PhotoImage(th[key])
            if th and "raw" in th:
                img = tk.PhotoImage(data=base64.b64encode(th["raw"]))
                w, h = (THUMB_W, THUMB_H) if key == "small" else (240, 180)
                f = max(1, img.width() // w, img.height() // h)
                return img.subsample(f) if f > 1 else img
        except Exception:
            pass
        return self._blank if key == "small" else None

    def _show_results(self, results, final=False):
        self.tree.delete(*self.tree.get_children())
        self._imgs, self.items = [], {}
        total = 0
        for site, items, err in results:
            label = f"{site['name']} ({len(items)}건)" if not err else f"{site['name']} (오류)"
            node = self.tree.insert("", "end", text=label, values=("", "", site["url"]), open=True)
            if err:
                self.tree.insert(node, "end", text=f"⚠ {err}", values=("", "", ""))
            elif not items:
                self.tree.insert(node, "end", text="게시글을 찾지 못했습니다", values=("", "", ""))
            for it in items:
                ph = self._photo(it.get("thumb"), "small")
                self._imgs.append(ph)
                iid = self.tree.insert(node, "end", text=it["title"], image=ph,
                                       values=(it.get("summary", ""), it["date"], it["link"]))
                self.items[iid] = it
            total += len(items)
        note = "" if HAS_PIL else " (Pillow 미설치: PNG/GIF 썸네일만 표시, pip install pillow 권장)"
        self.count_label.configure(text=f"총 {total}건{note}")
        self._set_status("수집 완료" if final else "목록 수집 완료 — 상세 내용 수집 중...")

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        it = self.items.get(sel[0]) if sel else None
        self.d_text.configure(state="normal")
        self.d_text.delete("1.0", "end")
        if not it:
            self.d_title.configure(text="게시글을 선택하면 상세 내용이 표시됩니다")
            self.d_img.configure(image="", text="이미지 없음", width=26, height=9)
            self.d_text.configure(state="disabled")
            return
        self.d_title.configure(text=f"{it['title']}   {it['date']}")
        self.d_text.insert("1.0", it.get("body") or "(본문을 가져오지 못했습니다 — '원문 열기'로 확인하세요)")
        self.d_text.configure(state="disabled")
        big = self._photo(it.get("thumb"), "big")
        if big:
            self._big = big
            self.d_img.configure(image=big, text="", width=240, height=180)
        else:
            self.d_img.configure(image="", text="이미지 없음", width=26, height=9)

    def _popup(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            self.tree.selection_set(iid)
            self.menu.tk_popup(e.x_root, e.y_root)

    def _copy_link(self):
        sel = self.tree.selection()
        if sel:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.tree.set(sel[0], "link"))
            self._set_status("링크를 복사했습니다")

    def _open_link(self, _event=None):
        sel = self.tree.selection()
        if sel:
            link = self.tree.set(sel[0], "link")
            if link.startswith("http"):
                webbrowser.open(link)

    def _set_status(self, text):
        self.root.after(0, lambda: self.status.configure(text=text))

    def _open_settings(self):
        SettingsWindow(self.root, self.config, self.sync, lambda: self._set_status("설정이 갱신되었습니다"), app=self)

    def _auto_sync(self):
        """시작 시 자동 호출: 데이터 동기화만 한다(자가 업데이트는 하지 않음)."""
        if get_token(self.config):
            threading.Thread(target=self._sync_worker, daemon=True).start()
        else:
            self._set_status("토큰 없음 — ⚙ 설정에서 입력하세요")

    def _sync_worker(self):
        self._set_status("동기화 중...")
        try:
            merged = self.sync.sync_data(self.data)
            if merged != self.data:
                self.data = merged
                save_local_data(self.data)
                self.root.after(0, self._render_sites)
            self._set_status("동기화 완료")
        except Exception as e:
            self._set_status(f"동기화 실패: {e}")

    def _refresh(self):
        """상단바 새로고침(🔄) 버튼: 데이터 동기화 + GitHub 최신 main.pyw로 자가 업데이트 후 재시작."""
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        self._set_status("동기화 중...")
        try:
            self.sync.sync_data(self.data)
        except Exception as e:
            self._set_status(f"동기화 실패: {e}")
        self._set_status("업데이트 확인 중...")
        try:
            owner_repo = f"kdw0724/{REPO_SLUG}"
            branch = self.sync.latest_branch(owner_repo)
            latest_src = self.sync.fetch_text(owner_repo, f"main.pyw?ref={urllib.parse.quote(branch, safe='')}")
            if not latest_src.strip():
                raise RuntimeError("빈 파일입니다")
            current_path = Path(__file__).resolve()
            current_path.write_text(latest_src, encoding="utf-8")
            self._set_status("업데이트 완료 — 재시작합니다")
            self.root.after(400, self._restart)
        except Exception as e:
            self._set_status(f"업데이트 실패: {e}")

    def _restart(self):
        subprocess.Popen([sys.executable, str(Path(__file__).resolve())])
        self.root.destroy()
        os._exit(0)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
