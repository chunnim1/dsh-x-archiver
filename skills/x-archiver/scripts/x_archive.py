#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
X (Twitter) 博主推文 + 原图/原视频 存档下载器
================================================
功能：抓取某个 X 博主的全部推文（时间线），对每条推文：
  1. 用 GraphQL 拿到全文、绝对发布时间、博主显示名/handle、媒体清单；
  2. 下载原图（media_url_https + ':orig'）、原视频/动图（variants 里最高码率 mp4）；
  3. 按油猴脚本 "twitter-media-downloader" 的命名规则命名并存到 G:\\推特；
  4. 把推文按时间正序写入 G:\\推特\\<博主名>推文.TXT（时间行 + 正文，每条间隔两行）；
  5. 靠 manifest 去重（status_id + 媒体 URL），重复执行不会重复存；
  6. 任务结束后删除 G:\\推特 下所有 "(N)" 重复文件并清空回收站。

用法：
  python x_archive.py <handle>              # 完整：抓取+下载+TXT+清理
  python x_archive.py <handle> --limit 50   # 只抓最近 50 条（测试）
  python x_archive.py <handle> --dedup-only # 只做去重排查 + 清重复文件 + 清回收站
  python x_archive.py <handle> --no-clean   # 抓取下载但不清理重复文件/回收站

依赖：Python 3.9+、selenium、Firefox（默认 profile 已登录 x.com）、geckodriver。
除 selenium 外全部用标准库，跨机器只需 `pip install --user selenium` + geckodriver。
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量（与油猴脚本 twitter-media-downloader 一致）
# ---------------------------------------------------------------------------
BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
    "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)
GRAPHQL_QUERY_ID = "2ICDjqPd81tulZcYrtpTuQ"  # TweetResultByRestId 的 queryId
GRAPHQL_ENDPOINT = (
    "https://x.com/i/api/graphql/" + GRAPHQL_QUERY_ID + "/TweetResultByRestId"
)
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) "
    "Gecko/20100101 Firefox/130.0"
)
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))  # 中国时区（TXT 用）

OUT_DIR = Path(r"G:\推特")
MANIFEST_FILE = OUT_DIR / ".archive_manifest.json"

# Windows 文件名非法字符 → 全角（与油猴脚本 invalid_chars 一致）
_INVALID_TRANS = str.maketrans(
    {
        "\\": "＼",
        "/": "／",
        "|": "｜",
        "<": "＜",
        ">": "＞",
        ":": "：",
        "*": "＊",
        "?": "？",
        '"': "＂",
    }
)
_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\ufeff\ufe0f]")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def log(msg):
    print(msg, flush=True)


def sanitize(name: str, max_len: int = 100) -> str:
    """清洗博主显示名，使其可作为 Windows 文件名片段。"""
    if not name:
        return "unknown"
    s = _ZERO_WIDTH.sub("", name)
    s = s.translate(_INVALID_TRANS)
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = s.strip()
    return s[:max_len] or "unknown"


UNKNOWN_TS = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


def parse_created_at(s: str) -> datetime.datetime:
    """解析 X 的 created_at（UTC）。兼容 'Tue Nov 20 15:34:56 +0000 2026' 与 ISO。
    解析失败/缺失时返回 1970 占位——绝不用下载时间冒充博主发推时间。"""
    if not s:
        return UNKNOWN_TS
    for fmt in (
        "%a %b %d %H:%M:%S %z %Y",  # legacy 格式
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
    ):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return UNKNOWN_TS


# ---------------------------------------------------------------------------
# 1. Firefox 登录态读取（auth_token / ct0 / gt / lang）
# ---------------------------------------------------------------------------
def find_firefox_profiles() -> list:
    """返回 Firefox 所有 profile 目录（按 profiles.ini）。"""
    ini = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox" / "profiles.ini"
    if not ini.exists():
        return []
    base = ini.parent
    profiles = []
    cur = None
    for line in ini.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1]
            continue
        if cur and "=" in line and cur.lower().startswith("profile"):
            k, _, v = line.partition("=")
            if k.strip() == "Path":
                p = Path(v.strip())
                if not p.is_absolute():
                    p = base / p
                if p.exists():
                    profiles.append(p)
    return profiles


def read_cookie_from_db(db_path: Path, name: str) -> str:
    """从 cookies.sqlite 读指定 cookie（host 匹配 .x.com）。"""
    if not db_path.exists():
        return ""
    # Firefox 可能占用 cookies.sqlite，复制出来读
    tmp = Path(tempfile.mktemp(suffix=".sqlite"))
    try:
        shutil.copy2(db_path, tmp)
        conn = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT value FROM moz_cookies "
                "WHERE name=? AND host LIKE '%.x.com' "
                "ORDER BY creationTime DESC LIMIT 1",
                (name,),
            ).fetchone()
            return row[0] if row else ""
        finally:
            conn.close()
    except Exception as e:
        log(f"  [警告] 读 cookie {name} 失败：{e}")
        return ""
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def load_cookies() -> dict:
    """返回 {auth_token, ct0, gt, lang}。遍历所有 profile 取第一个有 auth_token 的。"""
    profiles = find_firefox_profiles()
    if not profiles:
        return {}
    for prof in profiles:
        cookies = {}
        for name in ("auth_token", "ct0", "gt", "lang", "twid"):
            v = read_cookie_from_db(prof / "cookies.sqlite", name)
            if v:
                cookies[name] = v
        if cookies.get("auth_token"):
            log(f"  [登录态] 使用 Firefox profile: {prof}")
            return cookies
    return {}


def cookie_header(cookies: dict) -> str:
    parts = []
    for k in ("auth_token", "ct0", "gt", "lang", "twid"):
        if cookies.get(k):
            parts.append(f"{k}={cookies[k]}")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# 2. Selenium 滚动抓时间线 status_id
# ---------------------------------------------------------------------------
EXTRACT_IDS_JS = """
var out = [];
var seen = {};
document.querySelectorAll('article a[href*="/status/"]').forEach(function(a){
  var m = (a.getAttribute('href')||'').match(/\\/status\\/(\\d+)/);
  if (m && !seen[m[1]]) { seen[m[1]] = 1; out.push(m[1]); }
});
return out;
"""


def find_geckodriver() -> str:
    candidates = [
        Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "geckodriver.exe",
        Path(r"C:\Users\Admin\.local\bin\geckodriver.exe"),
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    which = shutil.which("geckodriver")
    return which or "geckodriver"


def build_temp_profile(src_profile: Path) -> Path:
    """复制登录所需的少量文件到临时目录，Selenium 用它启动（不锁原 profile）。"""
    tmp = Path(tempfile.mkdtemp(prefix="xarch_"))
    for name in (
        "cookies.sqlite",
        "cookies.sqlite-wal",
        "cookies.sqlite-shm",
        "prefs.js",
        "places.sqlite",
        "permissions.sqlite",
        "containers.json",
        "logins.json",
    ):
        p = src_profile / name
        if p.exists():
            try:
                shutil.copy2(p, tmp / name)
            except Exception:
                pass
    return tmp


def scroll_collect_ids(
    handle: str, profile: Path, limit: int, max_scrolls: int, known_ids: set = None
) -> list:
    """用 headless Firefox 滚动博主页，收集时间线上的 status_id（去重、保序）。
    时间线按时间倒序；连续两轮新增 id 全为已存（known_ids）时提前停止，实现增量抓取。"""
    known = known_ids or set()
    try:
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
        from selenium.webdriver.firefox.service import Service
    except ImportError:
        log("  [错误] 缺少 selenium，请先运行：python -m pip install --user selenium")
        return []

    tmp_profile = build_temp_profile(profile)
    opts = Options()
    opts.add_argument("-headless")
    opts.profile = str(tmp_profile)
    service = Service(executable_path=find_geckodriver())

    driver = None
    ids = {}
    try:
        driver = webdriver.Firefox(options=opts, service=service)
        log(f"  [抓取] 打开 https://x.com/{handle} ...")
        driver.get(f"https://x.com/{handle}")
        time.sleep(6)  # 等时间线首屏渲染

        last_height = 0
        known_streak = 0
        for _ in range(max_scrolls):
            round_ids = driver.execute_script(EXTRACT_IDS_JS) or []
            new_in_round = [s for s in round_ids if s not in ids]
            for s in new_in_round:
                ids[s] = True
            if limit and len(ids) >= limit:
                break
            # 增量：连续两轮新增 id 全是已存档的旧推文 → 滚到旧区，停（容忍置顶旧推文只命中一轮）
            if known and new_in_round and all(s in known for s in new_in_round):
                known_streak += 1
                if known_streak >= 2:
                    log(f"  [增量] 已滚到已存档旧推文区，提前停止（本轮新增 {len(new_in_round)} 条全为旧推文）")
                    break
            else:
                known_streak = 0
            h = driver.execute_script("return document.body.scrollHeight")
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(1.8)
            h2 = driver.execute_script("return document.body.scrollHeight")
            if h2 == h:
                time.sleep(2.5)
                h3 = driver.execute_script("return document.body.scrollHeight")
                if h3 == h2:  # 到底了
                    for sid in driver.execute_script(EXTRACT_IDS_JS) or []:
                        ids[sid] = True
                    break
            last_height = h
    except Exception as e:
        log(f"  [错误] 滚动抓取失败：{e}")
    finally:
        try:
            if driver:
                driver.quit()
        except Exception:
            pass
        shutil.rmtree(tmp_profile, ignore_errors=True)

    result = list(ids.keys())
    log(f"  [抓取] 共发现 {len(result)} 条推文")
    return result


# ---------------------------------------------------------------------------
# 3. GraphQL 抓取单条推文详情
# ---------------------------------------------------------------------------
def graphql_fetch_tweet(tweet_id: str, cookies: dict) -> dict:
    """调 TweetResultByRestId，返回推文 result 对象（tweet 或 result）。"""
    variables = {
        "tweetId": tweet_id,
        "with_rux_injections": False,
        "includePromotedContent": True,
        "withCommunity": True,
        "withQuickPromoteEligibilityTweetFields": True,
        "withBirdwatchNotes": True,
        "withVoice": True,
        "withV2Timeline": True,
    }
    features = {
        "articles_preview_enabled": True,
        "c9s_tweet_anatomy_moderator_badge_enabled": True,
        "communities_web_enable_tweet_community_results_fetch": False,
        "creator_subscriptions_quote_tweet_preview_enabled": False,
        "creator_subscriptions_tweet_preview_api_enabled": False,
        "freedom_of_speech_not_reach_fetch_enabled": True,
        "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
        "longform_notetweets_consumption_enabled": False,
        "longform_notetweets_inline_media_enabled": True,
        "longform_notetweets_rich_text_read_enabled": False,
        "premium_content_api_read_enabled": False,
        "profile_label_improvements_pcf_label_in_post_enabled": True,
        "responsive_web_edit_tweet_api_enabled": False,
        "responsive_web_enhance_cards_enabled": False,
        "responsive_web_graphql_exclude_directive_enabled": False,
        "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
        "responsive_web_graphql_timeline_navigation_enabled": False,
        "responsive_web_grok_analysis_button_from_backend": False,
        "responsive_web_grok_analyze_button_fetch_trends_enabled": False,
        "responsive_web_grok_analyze_post_followups_enabled": False,
        "responsive_web_grok_image_annotation_enabled": False,
        "responsive_web_grok_share_attachment_enabled": False,
        "responsive_web_grok_show_grok_translated_post": False,
        "responsive_web_jetfuel_frame": False,
        "responsive_web_media_download_video_enabled": False,
        "responsive_web_twitter_article_tweet_consumption_enabled": True,
        "rweb_tipjar_consumption_enabled": True,
        "rweb_video_screen_enabled": False,
        "standardized_nudges_misinfo": True,
        "tweet_awards_web_tipping_enabled": False,
        "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
        "tweetypie_unmention_optimization_enabled": False,
        "verified_phone_label_enabled": False,
        "view_counts_everywhere_api_enabled": True,
    }
    qs = urllib.parse.urlencode(
        {
            "variables": json.dumps(variables, separators=(",", ":")),
            "features": json.dumps(features, separators=(",", ":")),
        }
    )
    url = f"{GRAPHQL_ENDPOINT}?{qs}"
    headers = {
        "authorization": f"Bearer {BEARER}",
        "x-twitter-active-user": "yes",
        "x-twitter-client-language": cookies.get("lang", "en"),
        "x-csrf-token": cookies.get("ct0", ""),
        "User-Agent": UA,
        "Referer": "https://x.com/",
        "Cookie": cookie_header(cookies),
    }
    if cookies.get("gt"):
        headers["x-guest-token"] = cookies["gt"]
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300]
        log(f"  [GraphQL HTTP {e.code}] tweetId={tweet_id}: {body}")
        return {}
    except Exception as e:
        log(f"  [GraphQL 失败] tweetId={tweet_id}: {e}")
        return {}

    result = data.get("data", {}).get("tweetResult", {}).get("result")
    if not result:
        return {}
    return result.get("tweet") or result


# ---------------------------------------------------------------------------
# 4. 解析推文 → 结构化数据 + 媒体清单
# ---------------------------------------------------------------------------
def extract_tweet(tweet_id: str, result: dict) -> dict:
    """从 GraphQL result 提取 {status_id, text, created_at, name, screen_name, media}。"""
    legacy = result.get("legacy", {}) or {}
    core = result.get("core", {}) or {}
    user = ((core.get("user_results") or {}).get("result") or {}).get("legacy", {}) or {}

    name = user.get("name", "")
    screen_name = user.get("screen_name", "")
    text = legacy.get("full_text", "") or ""
    # 长文（>280 字）的完整文本在 note_tweet，legacy.full_text 会被截断
    note = (result.get("note_tweet") or {}).get("note_tweet_results") or {}
    note_text = (note.get("result") or {}).get("text") or ""
    if note_text:
        text = note_text
    created_at = legacy.get("created_at", "") or ""

    media = []
    entities = legacy.get("extended_entities") or legacy.get("entities") or {}
    for m in entities.get("media", []) or []:
        mtype = m.get("type", "")  # photo / video / animated_gif
        url = ""
        ext = ""
        if mtype == "photo":
            base = m.get("media_url_https", "")
            if base:
                url = base + ":orig"  # 原图
                ext = Path(urllib.parse.urlparse(base).path).suffix or ".jpg"
        elif mtype in ("video", "animated_gif"):
            variants = ((m.get("video_info") or {}).get("variants")) or []
            mp4 = [v for v in variants if v.get("content_type") == "video/mp4"]
            if mp4:
                best = max(mp4, key=lambda v: v.get("bitrate", 0))
                url = best.get("url", "")
                ext = ".mp4"
        if url:
            media.append({"type": mtype, "url": url, "ext": ext or ".jpg"})

    return {
        "status_id": tweet_id,
        "text": text,
        "created_at": created_at,
        "name": name,
        "screen_name": screen_name,
        "media": media,
    }


# ---------------------------------------------------------------------------
# 5. 命名 + 下载媒体
# ---------------------------------------------------------------------------
def build_filename(tweet: dict, mtype: str, index: int, media_count: int, url: str) -> str:
    """按油猴模板 twitter_{name}(@{handle})_{UTC}_{status}_{type}[(-N)].{ext} 命名。"""
    name = sanitize(tweet["name"])
    screen = sanitize(tweet["screen_name"])
    dt_utc = parse_created_at(tweet["created_at"])
    ts = dt_utc.astimezone(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    status_id = tweet["status_id"]
    file_type = mtype.replace("animated_", "")  # animated_gif → gif
    ext = Path(urllib.parse.urlparse(url).path).suffix or ".jpg"
    base = f"twitter_{name}(@{screen})_{ts}_{status_id}_{file_type}"
    if media_count > 1:
        base += f"-{index}"
    return f"{base}{ext}"


def http_download(url: str, dest: Path, cookies: dict) -> bool:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": "https://x.com/",
            "Cookie": cookie_header(cookies),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as r, open(dest, "wb") as f:
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        return True
    except Exception as e:
        log(f"    [下载失败] {url} → {e}")
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def download_media(tweet: dict, cookies: dict, manifest: dict) -> list:
    """下载该推文的全部媒体，返回本次新下载的文件名列表。"""
    downloaded = []
    items = tweet["media"]
    n = len(items)
    for i, m in enumerate(items):
        url, mtype, ext = m["url"], m["type"], m["ext"]
        # URL 去重：同一媒体 URL 只下一次
        if url in manifest["media_urls"]:
            continue
        fname = build_filename(tweet, mtype, i, n, url)
        dest = OUT_DIR / fname
        if dest.exists():
            manifest["media_urls"][url] = fname
            continue
        log(f"    ↓ {fname}")
        if http_download(url, dest, cookies):
            manifest["media_urls"][url] = fname
            downloaded.append(fname)
    return downloaded


# ---------------------------------------------------------------------------
# 6. manifest 读写
# ---------------------------------------------------------------------------
def load_manifest() -> dict:
    if MANIFEST_FILE.exists():
        try:
            return json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"version": 1, "tweets": {}, "media_urls": {}}


def save_manifest(m: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_FILE.write_text(
        json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# 7. 写 TXT（时间正序 + 去重 + 间隔两行）
# ---------------------------------------------------------------------------
def write_txt(handle: str, name: str, manifest: dict) -> None:
    """重写 <博主名>推文.TXT：该博主全部推文按时间正序，无重复。"""
    handle_l = handle.lower()
    tweets = [
        t for t in manifest["tweets"].values() if t.get("handle", "").lower() == handle_l
    ]
    tweets.sort(key=lambda t: parse_created_at(t.get("created_at", "")))

    txt_name = f"{sanitize(name)}推文.TXT"
    txt_path = OUT_DIR / txt_name

    lines = []
    for t in tweets:
        local = parse_created_at(t.get("created_at", "")).astimezone(TZ_CN)
        lines.append(local.strftime("%Y-%m-%d %H:%M:%S"))
        lines.append("")
        lines.append(t.get("text", "").strip())
        lines.append("")
        lines.append("")
    content = "\n".join(lines).rstrip("\n") + ("\n" if lines else "")
    txt_path.write_text(content, encoding="utf-8")
    log(f"  [TXT] 写入 {txt_path}（共 {len(tweets)} 条推文，按时间正序）")


# ---------------------------------------------------------------------------
# 8. 去重排查 + 清理重复文件 + 清空回收站
# ---------------------------------------------------------------------------
def dedup_tweets(manifest: dict) -> list:
    """排查 manifest 里 text+created_at 完全相同的重复推文，删除多余项。"""
    seen = {}
    dups = []
    for sid, t in list(manifest["tweets"].items()):
        key = (t.get("created_at", ""), t.get("text", ""))
        if key in seen:
            dups.append(sid)
        else:
            seen[key] = sid
    for sid in dups:
        del manifest["tweets"][sid]
    return dups


def cleanup_duplicate_files(out_dir: Path) -> list:
    """删除 G:\\推特 下所有 '(N)' 重复文件（去掉 (N) 后同名文件存在才删）。"""
    removed = []
    pat = re.compile(r"^(.*)\(\d+\)(\.[^.]+)$")
    for p in out_dir.rglob("*"):
        if not p.is_file():
            continue
        m = pat.match(p.name)
        if not m:
            continue
        base = p.with_name(m.group(1) + m.group(2))
        if base.exists():
            try:
                p.unlink()
                removed.append(str(p))
            except Exception as e:
                log(f"  [清理失败] {p}: {e}")
    return removed


def empty_recycle_bin() -> None:
    """清空回收站（用户要求；会清空所有盘符回收站）。"""
    try:
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Clear-RecycleBin -Force -ErrorAction SilentlyContinue",
            ],
            capture_output=True,
            timeout=120,
        )
        log("  [清理] 已执行清空回收站")
    except Exception as e:
        log(f"  [清理] 清空回收站失败：{e}")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def archive(handle: str, limit: int, dedup_only: bool, do_clean: bool) -> None:
    handle = handle.strip().lstrip("@")
    if not handle:
        log("用法：python x_archive.py <handle> [选项]")
        sys.exit(2)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest()

    if dedup_only:
        log(f"== 去重排查模式：handle={handle} ==")
        dups = dedup_tweets(manifest)
        save_manifest(manifest)
        log(f"  排查到 {len(dups)} 条重复推文已删除")
        # 重写 TXT
        name = ""
        for t in manifest["tweets"].values():
            if t.get("handle", "").lower() == handle.lower():
                name = t.get("name", "") or handle
                break
        write_txt(handle, name or handle, manifest)
        if do_clean:
            removed = cleanup_duplicate_files(OUT_DIR)
            log(f"  删除 {len(removed)} 个 (N) 重复文件")
            for r in removed:
                log(f"    已删 {r}")
            empty_recycle_bin()
        log("== 去重排查完成 ==")
        return

    log(f"== 开始存档：@{handle} ==")

    # 1. 登录态
    cookies = load_cookies()
    if not cookies.get("auth_token"):
        log("  [错误] 未在 Firefox 默认 profile 找到 x.com 登录态（auth_token）。")
        log("  请先用 Firefox 登录 https://x.com 后重试。")
        sys.exit(3)
    if not cookies.get("ct0"):
        log("  [警告] 未找到 ct0 cookie，GraphQL 可能失败。")

    # 2. 滚动抓 status_id
    profiles = find_firefox_profiles()
    if not profiles:
        log("  [错误] 找不到 Firefox profile。")
        sys.exit(4)
    known_ids = {sid for sid in manifest["tweets"]}
    ids = scroll_collect_ids(handle, profiles[0], limit, max_scrolls=500, known_ids=known_ids)

    if not ids:
        log("  [错误] 没有抓到任何推文。")
        sys.exit(5)

    # 3. 逐条抓详情 + 下载媒体 + 写入 manifest
    if limit:
        ids = ids[:limit]
    total = len(ids)
    new_tweets = 0
    new_media = 0
    blogger_name = handle  # 兜底，抓到后更新
    for idx, sid in enumerate(ids, 1):
        # 已处理过则跳过（靠 status_id 去重）
        if sid in manifest["tweets"]:
            continue
        result = graphql_fetch_tweet(sid, cookies)
        if not result:
            continue
        tweet = extract_tweet(sid, result)
        # 只收当前博主的推文（转推的作者是别人，跳过）
        if tweet["screen_name"].lower() != handle.lower():
            continue
        if not tweet.get("text") and not tweet.get("media"):
            continue
        blogger_name = tweet["name"] or blogger_name
        log(f"  [{idx}/{total}] {tweet['status_id']} {tweet['created_at']} "
            f"文字{len(tweet['text'])}字 媒体{len(tweet['media'])}个")

        dl = download_media(tweet, cookies, manifest)
        new_media += len(dl)

        manifest["tweets"][sid] = {
            "handle": tweet["screen_name"],
            "name": tweet["name"],
            "created_at": tweet["created_at"],
            "text": tweet["text"],
            "media": [
                {"type": m["type"], "url": m["url"],
                 "file": build_filename(tweet, m["type"], i, len(tweet["media"]), m["url"])}
                for i, m in enumerate(tweet["media"])
            ],
        }
        new_tweets += 1
        save_manifest(manifest)  # 每抓一条就落盘，中断不丢

    log(f"== 抓到新推文 {new_tweets} 条，新下载媒体 {new_media} 个 ==")

    # 4. 写 TXT
    write_txt(handle, blogger_name, manifest)

    # 5. 去重排查 + 清理
    dups = dedup_tweets(manifest)
    if dups:
        log(f"  排查到 {len(dups)} 条重复推文已删除")
        save_manifest(manifest)
        write_txt(handle, blogger_name, manifest)

    if do_clean:
        removed = cleanup_duplicate_files(OUT_DIR)
        log(f"== 删除 {len(removed)} 个 (N) 重复文件 ==")
        for r in removed:
            log(f"    已删 {r}")
        empty_recycle_bin()

    log("== 完成 ==")


def archive_many(handles, limit: int, dedup_only: bool, do_clean: bool) -> None:
    """批量：依次处理多个博主，最后统一清一次重复文件+回收站。"""
    results = []
    total = len(handles)
    for i, h in enumerate(handles, 1):
        hh = h.strip().lstrip("@")
        log(f"\n########## [{i}/{total}] 博主 @{hh} ##########")
        try:
            archive(h, limit, dedup_only, do_clean=False)  # 每个博主不单独清，留到最后
            results.append((hh, "完成"))
        except SystemExit as e:
            results.append((hh, f"退出(码{e.code})"))
        except Exception as e:
            log(f"  [错误] @{hh} 失败：{e}")
            results.append((hh, f"失败：{e}"))

    if do_clean:
        log("\n== 全部博主处理完毕，统一清理 (N) 重复文件 + 清空回收站 ==")
        removed = cleanup_duplicate_files(OUT_DIR)
        log(f"  删除 {len(removed)} 个 (N) 重复文件")
        for r in removed:
            log(f"    已删 {r}")
        empty_recycle_bin()

    log("\n== 批量完成，汇总 ==")
    for hh, status in results:
        log(f"  @{hh}: {status}")


def main() -> None:
    ap = argparse.ArgumentParser(description="X 博主推文+媒体存档下载器")
    ap.add_argument("handle", nargs="+", help="博主 handle，可给多个（空格分隔），如 ria_reigns elonmusk")
    ap.add_argument("--limit", type=int, default=0, help="最多抓多少条（0=全部，测试用）")
    ap.add_argument("--dedup-only", action="store_true", help="只做去重排查+清重复文件+清回收站")
    ap.add_argument("--no-clean", action="store_true", help="不删除 (N) 重复文件、不清回收站")
    args = ap.parse_args()
    do_clean = not args.no_clean
    if len(args.handle) == 1:
        archive(args.handle[0], args.limit, args.dedup_only, do_clean=do_clean)
    else:
        archive_many(args.handle, args.limit, args.dedup_only, do_clean=do_clean)


if __name__ == "__main__":
    main()
