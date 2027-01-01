import html
import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MAX_NEW_ARTICLES = 5
FEEDS_PATH = "scripts/feeds.json"
OUTPUT_PATH = "docs/articles.json"
DEFAULT_FEEDS = [("HN Best", "https://hnrss.org/newest?points=100", "")]


def norm_url(url: str) -> str:
    u = (url or "").strip()
    return ("https://" + u) if u and not u.startswith(("http://", "https://")) else u


def load_feeds() -> list[tuple[str, str, str]]:
    if not os.path.exists(FEEDS_PATH):
        return DEFAULT_FEEDS
    feeds = [
        ((x.get("name") or "").strip(), norm_url(x.get("url") or ""), (x.get("defaultCat") or "").strip())
        for x in json.load(open(FEEDS_PATH, "r", encoding="utf-8"))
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


import time

def summarize_with_gemini(api_key: str, article: dict) -> dict | None:
    model = "gemini-3.5-flash-lite"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    prompt = (
        "你是專為零基礎讀者設計的深度知識編輯，請評估文章並嚴格輸出 JSON（不要 markdown）："
        '{"keep":bool,"cat":"哲學|邏輯|科學思想|AI 原理|其他","core":"1句話核心","why":"2-3句適合零基礎理由","how_to_read":"簡短閱讀提醒"}。\n'
        "優先長文與思想深度，避免快訊與標題黨；不符則 keep=false；全程繁體中文。\n"
        f"標題：{article['title']}\n來源：{article['source']}\n網址：{article['url']}\n摘要：{article['raw_desc']}"
    )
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


def send_discord(webhook_url: str, text: str) -> None:
    if not webhook_url:
        return
    for i in range(0, len(text), 1900):
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps({"content": text[i:i + 1900]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "DailyAIDigest/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("缺少 GEMINI_API_KEY")
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    existing = json.load(open(OUTPUT_PATH, "r", encoding="utf-8")) if os.path.exists(OUTPUT_PATH) else []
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
            "cat": ai["cat"], "customCat": item.get("default_cat", ""),
            "title": item["title"], "summary": ai["summary"],
            "core": ai["core"], "why": ai["why"], "how_to_read": ai["how_to_read"],
            "url": item["url"], "source": item["source"], "date": today,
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

    lines = ["**今日深度知識精選**"] + [
        f"\n**{a['title']}**\n• **一句話核心**：{a['core']}\n• **為什麼適合你**：{a['why']}\n• **建議閱讀方式**：{a['how_to_read']}\n• **原文連結**：<{a['url']}>"
        for a in new_entries
    ]
    send_discord(webhook_url, "\n".join(lines))


if __name__ == "__main__":
    main()