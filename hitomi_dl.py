#!/usr/bin/env python3
"""hitomi.la 다운로더 (표준 라이브러리만 사용)

사용:
  python hitomi_dl.py "https://hitomi.la/index-english.html?page=6747"   # 목록 페이지 전체
  python hitomi_dl.py "https://hitomi.la/doujinshi/xxxx-1234567.html"    # 단일 갤러리
  python hitomi_dl.py 1234567 7654321                                     # ID 직접 지정
옵션: -o 저장폴더(기본 downloads)  -t 동시 다운로드 수(기본 4)
"""
import argparse, json, os, re, sys, time
import urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

DOMAIN = "gold-usergeneratedcontent.net"
SITE = "https://hitomi.la"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
PER_PAGE = 25


def http(url, headers=None, retries=4):
    h = {"User-Agent": UA, "Referer": SITE + "/"}
    h.update(headers or {})
    for i in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
                return r.read()
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(1.5 * (i + 1))


def load_gg():
    """gg.js의 m/s/b 로직 파싱"""
    js = http(f"https://ltn.{DOMAIN}/gg.js?_={int(time.time())}").decode()
    default = int(re.search(r"var o = (\d+)", js).group(1))
    b = re.search(r"b: '([^']*)'", js).group(1)
    cases, hit, body = set(), [], js[js.index("switch"):]
    pending = []
    for tok in re.finditer(r"case (\d+):|o = (\d+);", body):
        if tok.group(1):
            pending.append(int(tok.group(1)))
        else:
            if int(tok.group(2)) != default:
                cases.update(pending)
            pending = []
    # 일부 버전은 case 집합이 값 1로 매핑됨
    val = [int(x) for x in re.findall(r"o = (\d+);\s*break", body)]
    hit_val = val[0] if val else 1 - default
    return default, cases, hit_val, b


def parse_ids(arg):
    if re.fullmatch(r"\d+", arg):
        return [int(arg)]
    u = urllib.parse.urlparse(arg)
    if "index-" in u.path and u.path.endswith(".html"):
        lang = re.search(r"index-([^/]+)\.html", u.path).group(1)
        page = int(urllib.parse.parse_qs(u.query).get("page", ["1"])[0])
        start = (page - 1) * PER_PAGE * 4
        end = start + PER_PAGE * 4 - 1
        data = http(f"https://ltn.{DOMAIN}/index-{lang}.nozomi",
                    {"Range": f"bytes={start}-{end}"})
        return [int.from_bytes(data[i:i + 4], "big") for i in range(0, len(data), 4)]
    m = re.search(r"(\d+)\.html", u.path)
    if m:
        return [int(m.group(1))]
    raise SystemExit(f"인식 불가: {arg}")


def safe(s):
    return re.sub(r'[\\/:*?"<>|]', "_", s).strip()[:100] or "untitled"


def download_gallery(gid, out, threads, gg):
    default, cases, hit_val, b = gg
    raw = http(f"https://ltn.{DOMAIN}/galleries/{gid}.js").decode()
    info = json.loads(raw[raw.index("=") + 1:].strip().rstrip(";"))
    title = info.get("title") or str(gid)
    d = os.path.join(out, f"{gid}_{safe(title)}")
    os.makedirs(d, exist_ok=True)
    files = info["files"]
    print(f"[{gid}] {title} ({len(files)}p)")

    def url_for(h):
        m = re.search(r"(..)(.)$", h)
        g = int(m.group(2) + m.group(1), 16)
        sub = (hit_val if g in cases else default) + 1
        return f"https://w{sub}.{DOMAIN}/{b}{g}/{h}.webp"

    def fetch(item):
        i, f = item
        path = os.path.join(d, f"{i + 1:04d}.webp")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return
        try:
            with open(path, "wb") as fp:
                fp.write(http(url_for(f["hash"])))
        except Exception as e:
            if os.path.exists(path):
                os.remove(path)
            print(f"  실패 {i + 1}: {e}")

    with ThreadPoolExecutor(threads) as ex:
        list(ex.map(fetch, enumerate(files)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("targets", nargs="*")
    ap.add_argument("-o", "--out", default="downloads")
    ap.add_argument("-t", "--threads", type=int, default=4)
    a = ap.parse_args()
    if not a.targets:  # 더블클릭 실행 시 입력 받기
        d = f"{SITE}/index-english.html?page=6747"
        a.targets = [input(f"URL/ID [{d}]: ").strip() or d]
    ids = []
    for t in a.targets:
        ids += parse_ids(t)
    gg = load_gg()
    for gid in ids:
        try:
            download_gallery(gid, a.out, a.threads, gg)
        except Exception as e:
            print(f"[{gid}] 실패: {e}", file=sys.stderr)
    if len(sys.argv) == 1:
        input("완료. Enter로 종료")


if __name__ == "__main__":
    main()
