"""ニュースタブのデータを集める。GitHub Actions が1時間ごとに動かす（.github/workflows/news.yml）。

・経済ニュース: いくつかのニュースの RSS をまとめ、新しい順に news.json（公開ページに置く）へ書く
・持ち株・注目のニュース: Firestore の users/{id}（ページで登録した持ち株と注目）を読み、銘柄ごとに
  Google ニュースの検索（と、日本株は適時開示）を集めて、Firestore の news/{id} に書く。
  持ち株が人に見えないよう、公開ページには置かず、本人だけが読める場所に置く

Firestore を読み書きする鍵（サービスアカウントの JSON）は、環境変数 FIREBASE_SERVICE_ACCOUNT で渡す。
無ければ経済ニュースだけ作る。

    python -m screener.news --out site/news.json
"""
import argparse
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

PAGE_URL = "https://bnmmkmjdsf-commits.github.io/chart-shapes/"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; peregraph-news personal-research)"}
# 経済ニュースの出どころ（名前, RSS の URL）
FEEDS = [
    ("Google ニュース", "https://news.google.com/rss/topics/CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx6TVdZU0FtcGhHZ0pLVUNnQVAB?hl=ja&gl=JP&ceid=JP:ja"),
    ("NHK", "https://www3.nhk.or.jp/rss/news/cat5.xml"),
    ("Yahoo!ニュース", "https://news.yahoo.co.jp/rss/categories/business.xml"),
    ("Google ニュース", "https://news.google.com/rss/search?q=%E7%B1%B3%E5%9B%BD%E6%A0%AA+when:1d&hl=ja&gl=JP&ceid=JP:ja"),
]
GENERAL_COUNT = 30     # 経済ニュースに残す本数
GENERAL_DAYS = 1       # 経済ニュースは直近1日
STOCK_COUNT = 8        # 1銘柄に残す本数
STOCK_DAYS = 14        # 銘柄のニュースは直近14日
WAIT = 1               # 1回読むごとに待つ秒数（相手に負担をかけない）


def _get(url):
    """読みすぎで断られた（429）ときは、少し待って3回まで読み直す"""
    for wait in (15, 30, 60, None):
        res = requests.get(url, headers=HEADERS, timeout=30)
        if res.status_code != 429 or wait is None:
            res.raise_for_status()
            return res
        time.sleep(wait)


def _date(text):
    """RSS の日付を UTC の ISO 形式に。読めなければ None"""
    try:
        d = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(text)
        except (TypeError, ValueError):
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone(timedelta(hours=9)))  # 時差の無い日付は日本時間とみなす
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_rss(text, source):
    """RSS の記事を [{t: 見出し, u: URL, s: 出どころ, d: 日時}] に。
    Google ニュースは見出しの後ろに「 - 新聞社」が付き、記事ごとの出どころ（source）もあるので、それを使う"""
    items = []
    for item in ET.fromstring(text).iter("item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        if not title or not url:
            continue
        src = (item.findtext("source") or "").strip() or source
        if src != source and title.endswith(" - " + src):
            title = title[: -len(" - " + src)]
        items.append({"t": title, "u": url, "s": src, "d": _date(item.findtext("pubDate") or "")})
    return items


def _recent(items, days, count):
    """直近 days 日のものを、同じ見出しを除いて新しい順に count 本"""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen, out = set(), []
    for it in sorted(items, key=lambda x: x["d"] or "", reverse=True):
        key = re.sub(r"\s+", "", it["t"])
        if key in seen or (it["d"] and it["d"] < since):
            continue
        seen.add(key)
        out.append(it)
    return out[:count]


def general_news(log):
    items = []
    for name, url in FEEDS:
        try:
            got = parse_rss(_get(url).content, name)
            log(f"  {name}: {len(got)} 本")
            items += got
        except Exception as e:  # 1つ読めなくても、ほかは出す
            log(f"  {name}: 読めませんでした（{e}）")
        time.sleep(WAIT)
    return _recent(items, GENERAL_DAYS, GENERAL_COUNT)


def _google_news(query, lang="ja"):
    q = urllib.parse.quote(f"{query} when:{STOCK_DAYS}d")
    loc = "hl=ja&gl=JP&ceid=JP:ja" if lang == "ja" else "hl=en-US&gl=US&ceid=US:en"
    return parse_rss(_get(f"https://news.google.com/rss/search?q={q}&{loc}").content, "Google ニュース")


def _disclosures(code):
    """日本株の適時開示（TDnet）。やのしんさんの公開 API から"""
    res = _get(f"https://webapi.yanoshin.jp/webapi/tdnet/list/{urllib.parse.quote(code)}.json?limit={STOCK_COUNT}")
    out = []
    for row in res.json().get("items", []):
        t = row.get("Tdnet") or {}
        if t.get("title") and t.get("document_url"):
            out.append({"t": t["title"], "u": t["document_url"], "s": "適時開示", "d": _date(t.get("pubdate", "")), "k": "開示"})
    return out


def _short_name(name):
    """米国株の英語の社名から、Inc. や Corporation などを外す（検索で引っかかりやすくする）"""
    name = re.sub(r"[,.]", " ", name)
    name = re.sub(r"\b(Inc|Corp|Corporation|Co|Company|Ltd|Limited|plc|PLC|Holdings?|Group|Class [A-Z]|The|N\s?V|S\s?A|AG|SE)\b", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def _stock_name(market, code):
    """公開中のページの銘柄ごとのファイルから、銘柄名を引く（無ければコード）"""
    try:
        return _get(f"{PAGE_URL}s/{market}/{urllib.parse.quote(code)}.json").json().get("name") or code
    except Exception:
        return code


# 記事でよく使われる呼び名（社名と違うもの）。見出しにこのどれかがあれば、その銘柄の記事とみなす
ALIASES = {
    "jp": {
        "N225": ["日経平均"], "9020": ["JR東日本"], "9022": ["JR東海"], "9021": ["JR西日本"], "7011": ["三菱重工"],
        "7013": ["IHI"], "278A": ["テラドローン"], "8306": ["三菱UFJ", "MUFG"], "8316": ["三井住友FG", "SMFG"],
        "8411": ["みずほ"], "9984": ["ソフトバンクG", "SBG"], "9432": ["NTT"], "6501": ["日立"], "7203": ["トヨタ"],
        "6758": ["ソニー"], "8058": ["三菱商"], "8031": ["三井物"], "4661": ["OLC", "東京ディズニー"],
    },
    "us": {
        "NDX": ["ナスダック"], "NVDA": ["エヌビディア"], "AAPL": ["アップル"], "MSFT": ["マイクロソフト"],
        "GOOGL": ["アルファベット", "グーグル", "Google"], "GOOG": ["アルファベット", "グーグル", "Google"],
        "AMZN": ["アマゾン"], "META": ["メタ・プラットフォームズ", "フェイスブック"], "TSLA": ["テスラ"],
        "AVGO": ["ブロードコム"], "AMD": ["AMD"], "TSM": ["TSMC"], "PLTR": ["パランティア"], "NFLX": ["ネットフリックス"],
        "MU": ["マイクロン"], "INTC": ["インテル"], "ORCL": ["オラクル"], "COST": ["コストコ"], "LLY": ["イーライリリー"],
        "BRK-B": ["バークシャー"], "JPM": ["JPモルガン"], "V": ["ビザ"], "WMT": ["ウォルマート"], "ARM": ["アーム"],
    },
}


def name_variants(market, code, name):
    """見出しで探す呼び名。社名、社名から「ホールディングス」などを外したもの、よく使われる呼び名、米国株はティッカーも"""
    out = [name]
    if market == "jp":
        short = re.sub(r"ホールディングス|グループ|・|株式会社", "", name)
        out += [short, re.sub(r"工業$", "工", short)]
    else:
        out += [_short_name(name), code]
    out += ALIASES[market].get(code, [])
    seen, result = set(), []
    for v in out:
        v = v.strip()
        if len(v) >= 2 and v.lower() not in seen:  # 1文字の呼び名（ティッカーの V など）は見出しで探さない
            seen.add(v.lower())
            result.append(v)
    return result


def _in_title(title, variants):
    """見出しに呼び名のどれかがあるか。英字の呼び名は大文字・小文字を区別せず、単語として探す（AMD が AMDA に当たらないように）"""
    for v in variants:
        if re.fullmatch(r"[A-Za-z0-9 .&\-]+", v):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])", title, re.I):
                return True
        elif v in title:
            return True
    return False


# スポーツの記事（会社の実業団チームなど）は、株の話ではないので外す。見出しにこのどれかがあれば外す
SPORTS = re.compile(r"マラソン|駅伝|陸上|実業団|選手|監督|優勝|大会|五輪|オリンピック|サッカー|野球|ラグビー|バレー|バスケ|ハンドボール|ホッケー|卓球|柔道|競泳|ゴルフ|リーグ|Ｖリーグ|Bリーグ")


def stock_news(market, code, name, log):
    """1銘柄のニュース。Google ニュースは本文に名前が少し出るだけの記事や、似た言葉の記事も返すので、
    見出しにその銘柄の呼び名がある記事だけを残す。適時開示はその会社のものなので、そのまま入れる"""
    variants = name_variants(market, code, name)
    query = "(" + " OR ".join(f'"{v}"' for v in variants if v != code or market == "us") + ")"
    items = []
    try:
        items += _google_news(query)
        if market == "us" and len([it for it in items if _in_title(it["t"], variants)]) < 3:
            time.sleep(WAIT)  # 日本語の記事が少ない米国株は、英語の記事で足す
            items += _google_news(f"{query} stock", lang="en")
    except Exception as e:
        log(f"  {code}: ニュースが読めませんでした（{e}）")
    items = [it for it in items if _in_title(it["t"], variants) and not SPORTS.search(it["t"])]
    if market == "jp" and code.isalnum() and len(code) == 4:
        time.sleep(WAIT)
        try:
            items += _disclosures(code)
        except Exception as e:
            log(f"  {code}: 開示が読めませんでした（{e}）")
    return _recent(items, STOCK_DAYS, STOCK_COUNT)


# --- Firestore（サービスアカウントで読み書き。ページのルールとは別に、管理者として読み書きできる） ---

class Firestore:
    def __init__(self, info):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        cred = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/datastore"])
        self.session = AuthorizedSession(cred)
        self.base = f"https://firestore.googleapis.com/v1/projects/{info['project_id']}/databases/(default)/documents"

    def users(self):
        """users の全部の文書を {id: 中身} で。中身は {hold: {jp: [コード]}, fav: {jp: [{code, ...}]}}"""
        out, token = {}, None
        while True:
            params = {"pageSize": 300, **({"pageToken": token} if token else {})}
            res = self.session.get(f"{self.base}/users", params=params, timeout=30)
            res.raise_for_status()
            body = res.json()
            for doc in body.get("documents", []):
                out[doc["name"].rsplit("/", 1)[1]] = _plain({"mapValue": {"fields": doc.get("fields", {})}})
            token = body.get("nextPageToken")
            if not token:
                return out

    def write_news(self, uid, data):
        """news/{id} に、中身を JSON の文字のまま1つの欄（data）で置く"""
        body = {"fields": {"data": {"stringValue": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}}}
        res = self.session.patch(f"{self.base}/news/{urllib.parse.quote(uid)}", json=body, timeout=30)
        res.raise_for_status()


def _plain(value):
    """Firestore の型付きの値を、ふつうの dict / list / 文字 / 数に"""
    if "mapValue" in value:
        return {k: _plain(v) for k, v in value["mapValue"].get("fields", {}).items()}
    if "arrayValue" in value:
        return [_plain(v) for v in value["arrayValue"].get("values", [])]
    for key in ("stringValue", "booleanValue"):
        if key in value:
            return value[key]
    if "integerValue" in value:
        return int(value["integerValue"])
    if "doubleValue" in value:
        return value["doubleValue"]
    return None


def watched(doc):
    """1人ぶんの持ち株と注目を [(市場, コード, "hold" か "fav")] に（持ち株を先に、同じ銘柄は1つ）"""
    out, seen = [], set()
    for kind in ("hold", "fav"):
        for market in ("jp", "us"):
            for x in ((doc.get(kind) or {}).get(market) or []):
                code = x.get("code") if isinstance(x, dict) else x
                if isinstance(code, str) and code and (market, code) not in seen:
                    seen.add((market, code))
                    out.append((market, code, kind))
    return out


def main():
    parser = argparse.ArgumentParser(description="ニュースタブのデータを集める")
    parser.add_argument("--out", type=Path, required=True, help="経済ニュースを書き出す JSON のパス")
    parser.add_argument("--sample", default="", help="試し用。銘柄のニュースを集めて出すだけ（例: jp:7011,us:NVDA）")
    args = parser.parse_args()
    out = args.out
    log = lambda s: print(s, flush=True)
    for one in filter(None, args.sample.split(",")):
        market, code = one.split(":")
        name = _stock_name(market, code)
        for it in stock_news(market, code, name, log):
            log(f"  {code} {name} | {it['d']} | {it['s']} | {it['t']}")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    log("経済ニュースを集めています...")
    general = general_news(log)
    if not general:
        raise SystemExit("経済ニュースが1本も読めませんでした（公開中の news.json はそのまま）")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"updated": now, "items": general}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"{out} に {len(general)} 本書きました")

    key = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not key:
        log("鍵（FIREBASE_SERVICE_ACCOUNT）が無いので、持ち株・注目のニュースは作りません")
        return
    store = Firestore(json.loads(key))
    users = store.users()
    log(f"持ち株・注目のニュースを集めています（{len(users)} 人）...")
    cache = {}  # 同じ銘柄は1回だけ読む
    for uid, doc in users.items():
        stocks = {}
        for market, code, kind in watched(doc):
            if (market, code) not in cache:
                name = _stock_name(market, code)
                time.sleep(WAIT)
                cache[(market, code)] = {"name": name, "items": stock_news(market, code, name, log)}
                log(f"  {market} {code} {name}: {len(cache[(market, code)]['items'])} 本")
                time.sleep(WAIT)
            stocks[f"{market}:{code}"] = {**cache[(market, code)], "kind": kind}
        store.write_news(uid, {"updated": now, "stocks": stocks})
    log("持ち株・注目のニュースを書きました")


if __name__ == "__main__":
    main()
