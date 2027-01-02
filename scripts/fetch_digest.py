import html
import json
import os
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MAX_NEW_ARTICLES = 3
FEEDS_PATH = "scripts/feeds.json"
OUTPUT_PATH = "docs/articles.json"
PAGES_URL = "https://witdadumbass.github.io/daily-ai-digest/"
DEFAULT_FEEDS = [("HN Best", "https://hnrss.org/newest?points=100", "")]
CAT_COLORS = {
    "哲學": 0x7C3AED,
    "邏輯": 0x2563EB,
    "科學思想": 0x059669,
    "AI 原理": 0xD97706,
}


def is_valid_http_url(url: str) -> bool:
    return isinstance(url, str) and url.startswith(("http://", "https://"))


def send_discord_embeds(webhook_url: str, entries: list[dict]) -> None:
    if not webhook_url or not entries:
        return
    for i in range(0, len(entries), 5):
        batch = entries[i:i + 5]
        embeds = []
        for a in batch:
            card = {
                "title": str(a.get("title", "未命名文章"))[:256],
                "description": (
                    f"**核心**：{a.get('core', '')}\n\n"
                    f"**為什麼適合你**：{a.get('why', '')}"
                )[:4096],
                "color": CAT_COLORS.get(a.get("cat", ""), 0x475569),
                "fields": [
                    {
                        "name": "建議閱讀方式",
                        "value": (a.get("how_to_read") or "慢慢讀")[:1024],
                        "inline": False,
                    }
                ],
                "footer": {
                    "text": f"{a.get('source', '')} · {a.get('cat', '')} · {a.get('date', '')}"[:2048]
                },
            }
            url = (a.get("url") or "").strip()
            if is_valid_http_url(url):
                card["url"] = url
            embeds.append(card)

        body = {"embeds": embeds}
        if i == 0:
            body["content"] = (
                f"📚 **今日深度知識精選（共 {len(entries)} 篇）**\n"
                f"🌐 完整清單與歷史回顧：{PAGES_URL}"
            )

        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "DailyAIDigest/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()


def norm_url(url: str) -> str:
    u = (url or "").strip()
    return ("https://" + u) if u and not u.startswith(("http://", "https://")) else u


def load_feeds() -> list[tuple[str, str, str]]:
    if not os.path.exists(FEEDS_PATH):
        return DEFAULT_FEEDS
    with open(FEEDS_PATH, "r", encoding="utf-8") as f:
        raw_feeds = json.load(f)
    feeds = [
        ((x.get("name") or "").strip(), norm_url(x.get("url") or ""), (x.get("defaultCat") or "").strip())
        for x in raw_feeds
    ]
    return [f for f in feeds if f[0] and f[1]] or DEFAULT_FEEDS


def fetch_rss_items(name: str, url: str, default_cat: str = "") -> list[dict]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/rss+xml, application/xml, text/xml, */*"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
        if "<item" not in raw.lower() and "<entry" not in raw.lower():
            print(f"[DEBUG] {name} (HTTP {getattr(resp, 'status', '?')}) 非標準條目開頭: {raw.lstrip()[:120]}")

    cleaned = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", html.unescape(raw))
    try:
        root = ET.fromstring(cleaned)
    except Exception:
        return []

    ns = "{http://www.w3.org/2005/Atom}"
    nodes = root.findall(".//item") or root.findall(f".//{ns}entry")
    items = []
    for n in nodes:
        def txt(tags):
            for t in tags:
                el = n.find(t)
                if el is not None and el.text:
                    return re.sub(r"<[^>]+>", " ", el.text).strip()
            return ""
        title = txt(["title", f"{ns}title"])
        desc = txt(["description", "summary", f"{ns}summary"])
        link = txt(["link", f"{ns}link"])
        if not link:
            el = n.find(f"{ns}link")
            link = el.attrib.get("href", "") if el is not None else ""
        if title and link:
            items.append({"title": title, "url": link.strip(), "raw_desc": desc[:600], "source": name, "default_cat": default_cat})
    return items


def summarize_with_gemini(api_key: str, article: dict) -> dict | None:
    model = "gemini-3.5-flash-lite"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    prompt = f"""
你是一位專為我設計的「深度知識編輯」。你的任務是從指定網站中挑選適合我的文章，並用簡潔有力的方式評估後輸出嚴格 JSON（不要用 markdown 包住）。

我的需求與閱讀目標：
- 目前對哲學、邏輯、科學、科技、AI 幾乎是零基礎。
- 希望建立真正有深度的理解，而不是淺薄的知識點或新聞摘要。
- 特別想累積能「講出有學問的話」的底蘊，例如科學的前提、歸納問題、認識論、論證結構等核心概念。
- 內容要能激發興趣，讓人想繼續深入，而不是枯燥的教科書式寫作。
- 優先選擇長文、有思想深度、能連結多個領域的文章。

挑選標準（按優先順序）：
1. 深度優先：有清楚的論證、概念釐清或思想史脈絡。
2. 可入門性：用詞與結構不過度艱澀，零基礎讀得下去。
3. 啟發性：能產生「原來是這樣」或「我能跟別人講這件事」的感覺。
4. 主題相關性：哲學（尤其認識論、科學哲學）、邏輯、科學思想、AI 相關哲學或技術深層原理。
- 避免：純新聞快訊、過度技術細節卻無思想、情緒化或標題黨。

規則：
- 若不符合深度標準，請將 "keep" 設為 false，寧可不推薦也不要湊數。
- 全文使用繁體中文，簡潔有洞察力，避免空泛形容詞。
- 嚴格輸出 JSON 格式：
{{"keep": true/false, "cat": "哲學|邏輯|科學思想|AI 原理|其他", "core": "1句話精準核心（不爆雷）", "why": "2-3句說明為何適合零基礎與底蘊累積", "how_to_read": "簡短閱讀提醒"}}

文章資訊：
標題：{article['title']}
來源：{article['source']}
網址：{article['url']}
摘要線索：{article['raw_desc']}
""".strip()
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }).encode("utf-8")

    parsed = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = json.loads(resp.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(raw)
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")[:200]
            if e.code == 503:
                wait = 5 * (attempt + 1)
                print(f"[WARN] {model} HTTP 503，等 {wait}s 重試...")
                time.sleep(wait)
                continue
            if e.code == 429:
                print(f"[WARN] {model} HTTP 429（配額/頻率上限），停止本輪重試")
                return None
            raise RuntimeError(f"Gemini HTTP {e.code}: {body}")

    if not parsed or not parsed.get("keep"):
        return None
    core = (parsed.get("core") or "").strip()
    why = (parsed.get("why") or "").strip()
    return {
        "cat": (parsed.get("cat") or "AI 原理").strip(),
        "core": core,
        "why": why,
        "how_to_read": (parsed.get("how_to_read") or "").strip(),
        "summary": f"一句話核心：{core}｜{why}",
    }


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("缺少 GEMINI_API_KEY")
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    if os.path.exists(OUTPUT_PATH):
        with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
            existing = json.load(f)
    else:
        existing = []
    seen = {a.get("url") for a in existing}

    per_feed = []
    for name, url, default_cat in load_feeds():
        try:
            got = fetch_rss_items(name, url, default_cat)
            print(f"[INFO] {name}: {len(got)} 筆")
            per_feed.append(got)
        except Exception as e:
            print(f"[ERR] {name}: {type(e).__name__}: {e}")

    candidates = [g[i] for i in range(max((len(g) for g in per_feed), default=0)) for g in per_feed if i < len(g)]
    unseen = [c for c in candidates if c["url"] not in seen]
    print(f"[INFO] 候選: {len(candidates)}，未讀: {len(unseen)}")

    new_entries = []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for item in unseen:
        try:
            ai = summarize_with_gemini(api_key, item)
        except urllib.error.HTTPError as e:
            print(f"[ERR] Gemini HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')[:200]}")
            continue
        except Exception as e:
            print(f"[ERR] 摘要失敗: {type(e).__name__}: {e}")
            continue
        if not ai:
            continue
        new_entries.append({
            "id": int(datetime.now(timezone.utc).timestamp() * 1000) + len(new_entries),
            "cat": ai["cat"],
            "customCat": item.get("default_cat", ""),
            "title": item["title"],
            "summary": ai["summary"],
            "core": ai["core"],
            "why": ai["why"],
            "how_to_read": ai["how_to_read"],
            "url": item["url"],
            "source": item["source"],
            "date": today,
        })
        seen.add(item["url"])
        if len(new_entries) >= MAX_NEW_ARTICLES:
            break

    if not new_entries:
        print("沒有新文章需要更新。")
        return

    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump((new_entries + existing)[:60], f, ensure_ascii=False, indent=2)

    send_discord_embeds(webhook_url, new_entries)


if __name__ == "__main__":
    main()
