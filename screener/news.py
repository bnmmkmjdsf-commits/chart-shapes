"""ニュースタブのデータを集める。GitHub Actions（.github/workflows/news.yml）で動かす。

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
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path

import requests

from .slots import JST

PAGE_URL = "https://bnmmkmjdsf-commits.github.io/chart-shapes/"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; stock-news personal-research)"}
# 経済ニュースの出どころ（名前, RSS の URL）。広く集めてから、信頼できる出どころに絞り、大事な話を上にする
FEEDS = [
    ("Google ニュース", "https://news.google.com/rss/topics/CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx6TVdZU0FtcGhHZ0pLVUNnQVAB?hl=ja&gl=JP&ceid=JP:ja"),
    ("NHK", "https://www3.nhk.or.jp/rss/news/cat5.xml"),
    ("Yahoo!ニュース", "https://news.yahoo.co.jp/rss/categories/business.xml"),
    ("Google ニュース", "https://news.google.com/rss/search?q=%E6%97%A5%E7%B5%8C%E5%B9%B3%E5%9D%87%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
    ("Google ニュース", "https://news.google.com/rss/search?q=%E6%97%A5%E9%8A%80%20OR%20FRB%20OR%20%E9%95%B7%E6%9C%9F%E9%87%91%E5%88%A9%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
    ("Google ニュース", "https://news.google.com/rss/search?q=%E5%86%86%E7%9B%B8%E5%A0%B4%20OR%20%E7%82%BA%E6%9B%BF%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
    ("Google ニュース", "https://news.google.com/rss/search?q=%E7%B1%B3%E5%9B%BD%E6%A0%AA%20OR%20%E3%83%80%E3%82%A6%20OR%20%E3%83%8A%E3%82%B9%E3%83%80%E3%83%83%E3%82%AF%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
]
# 信頼できる出どころ（記事の出どころの名前に、このどれかが入っていれば残す）。Yahoo!ニュースは、見出しの後ろの元の出どころで見る
TRUSTED = ["日本経済新聞", "日経", "ロイター", "Reuters", "Bloomberg", "ブルームバーグ", "NHK", "時事", "共同通信", "朝日新聞", "読売新聞",
           "毎日新聞", "産経", "東洋経済", "ダイヤモンド", "株探", "ウォール・ストリート・ジャーナル", "WSJ", "日刊工業新聞", "QUICK",
           "テレ東", "日テレ", "TBS", "ANN", "FNN", "東京新聞", "中日新聞", "フィナンシャル・タイムズ", "Forbes JAPAN",
           "ITmedia", "日経クロステック", "モーニングスター", "ミンカブ", "トレーダーズ・ウェブ", "Investing.com"]
# 大事な言葉。見出しに入っていると上に来る
IMPORTANT = re.compile(r"日銀|FRB|利上げ|利下げ|金利|為替|円安|円高|円相場|日経平均|ダウ|ナスダック|S&P|GDP|雇用統計|CPI|物価|関税|原油|決算|最高益|上方修正|下方修正|政策|首相|大統領|財政|半導体")
# 話題の銘柄を数えるためだけに足す出どころ（個別の銘柄の記事を多く拾う）。経済ニュースの一覧には使わない
BUZZ_FEEDS = [
    ("Google ニュース", "https://news.google.com/rss/search?q=%E6%A0%AA%E4%BE%A1%20OR%20%E9%8A%98%E6%9F%84%20OR%20%E3%82%B9%E3%83%88%E3%83%83%E3%83%97%E9%AB%98%20OR%20%E6%80%A5%E9%A8%B0%20OR%20%E6%80%A5%E8%90%BD%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
    ("Google ニュース", "https://news.google.com/rss/search?q=%E6%A5%AD%E7%B8%BE%20OR%20%E5%8F%97%E6%B3%A8%20OR%20%E6%8F%90%E6%90%BA%20OR%20%E8%B2%B7%E5%8F%8E%20OR%20%E6%96%B0%E8%A3%BD%E5%93%81%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
    # 値動きの大きかった銘柄（小さめの会社の記事は、上の2つにはあまり入ってこない）
    ("Google ニュース", "https://news.google.com/rss/search?q=%28%E5%8B%95%E6%84%8F%E6%A0%AA%20OR%20%E3%82%AB%E3%82%A4%E6%B0%97%E9%85%8D%20OR%20%E3%82%B9%E3%83%88%E3%83%83%E3%83%97%E9%AB%98%20OR%20%E6%80%A5%E4%BC%B8%20OR%20%E7%B6%9A%E6%80%A5%E9%A8%B0%29%20when%3A1d&hl=ja&gl=JP&ceid=JP:ja"),
]
GENERAL_COUNT = 30     # 経済ニュースに残す本数
GENERAL_DAYS = 1       # 経済ニュースは直近1日
STOCK_COUNT = 8        # 1銘柄に残す本数
STOCK_DAYS = 14        # 銘柄のニュースは直近14日
WAIT = 1               # 1回読むごとに待つ秒数（相手に負担をかけない）


PATIENCE = 180         # 1回の更新で、1つの相手（サイト）の返事を待つ秒数の合計。超えたら、この回はもう聞かない（前に読んだものを残す）
waited = {}            # 相手ごとの、返事を待った秒数（ふだんは1分もかからない。記録の最後に出す）


class Skipped(Exception):
    """この回はもう聞かないと決めた相手"""


def _get(url):
    """読みすぎで断られた（429）・相手が混んでいる（5xx）ときは、少し待って2回まで読み直す。
    それでも Google ニュースが駄目なときと、どの相手でも待った時間の合計が PATIENCE を超えたときは、
    この回はもう聞かない（相手が重い日に、更新が何十分もかからないように）"""
    host = urllib.parse.urlsplit(url).netloc
    if waited.get(host, 0) > PATIENCE:
        raise Skipped(f"{host} が読めない・重い回なので飛ばしました")
    start = time.monotonic()
    try:
        for wait in (20, 40, None):
            res = requests.get(url, headers=HEADERS, timeout=30)
            busy = res.status_code == 429 or res.status_code >= 500
            if not busy or wait is None:
                if busy and host == "news.google.com":
                    waited[host] = float("inf")
                res.raise_for_status()
                return res
            time.sleep(wait)
    finally:
        waited[host] = waited.get(host, 0) + time.monotonic() - start


def _why(error):
    """読めなかったわけ（記録用）。銘柄名の入った URL は出さず、種類と番号だけ"""
    return f"{type(error).__name__} {getattr(getattr(error, 'response', None), 'status_code', '')}".strip()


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
        d = d.replace(tzinfo=JST)  # 時差の無い日付は日本時間とみなす
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 前に出た記事の写真を集め直したページ（「… フォトギャラリー | TBS CROSS DIG」など）。
# Google ニュースでは集め直した日の記事になり、何日も前の話が「8時間前」に見えるので外す
PHOTO_PAGE = re.compile(r"フォトギャラリー|写真特集")


def _drop_site(title):
    """見出しの後ろに付いたサイト名（「… | TBS CROSS DIG with Bloomberg」など）を外す。
    残すと、サイト名に入った「TBS」で TBS の記事として数えてしまう"""
    m = re.search(r"\s*[|｜]\s*([^|｜]{1,40})$", title)
    return title[: m.start()].strip() if m and m.start() >= 10 else title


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
        if source == "Yahoo!ニュース":  # Yahoo!ニュースは見出しの後ろの「(時事通信)」が本当の出どころ
            m = re.search(r"[（(]([^（）()]+)[）)]\s*$", title)
            if m:
                src, title = m.group(1), title[: m.start()].strip()
        if PHOTO_PAGE.search(title):  # 前の記事の写真を集めたページ。日付は新しいが中身は古い記事
            continue
        title = _drop_site(title)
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


def trusted(item):
    return any(t in item["s"] for t in TRUSTED)


def _bigrams(title):
    """見出しの2文字ずつの組。後ろに付いた出どころ（「（時事通信）」「| ロイター」など）は外して比べる"""
    title = re.sub(r"\s[|｜-]\s.*$", "", title)
    while re.search(r"[（(][^（）()]*[）)]", title):  # かっこの中（入れ子も）は外す
        title = re.sub(r"[（(][^（）()]*[）)]", "", title)
    t = re.sub(r"[“”\"'\s　「」『』【】（）()、。・:：!！?？\-－—|｜]", "", title)
    return {t[i:i + 2] for i in range(len(t) - 1)}


# 会員にならないと全文を読めないことが多い出どころ。同じ話題の記事では後ろに回す
MEMBERS_ONLY = ["日本経済新聞", "日経", "Bloomberg", "ブルームバーグ", "ウォール・ストリート・ジャーナル", "WSJ", "東洋経済", "ダイヤモンド",
                "朝日新聞", "毎日新聞", "読売新聞", "産経", "信濃毎日", "中日新聞", "フィナンシャル・タイムズ", "QUICK"]


def _members_only(source):
    return any(m in source for m in MEMBERS_ONLY)


def _similar(a, b):
    """2文字ずつの組 a と b が、同じ話題の見出しといえるほど重なっているか"""
    both = len(a & b)
    return bool(a and b) and (both / len(a | b) >= 0.35 or (both >= 8 and both / min(len(a), len(b)) >= 0.5))


def _distinct_titles(items, names, count):
    """似た見出し（同じ話題）を1本にして、新しい順に count 本。銘柄名はどの見出しにも入っているので、外して比べる"""
    picked, grams_seen = [], []
    for it in items:
        t = it["t"]
        for n in names:
            t = t.replace(n, "")
        grams = _bigrams(t)
        if any(_similar(grams, g) for g in grams_seen):
            continue
        grams_seen.append(grams)
        picked.append(it)
        if len(picked) == count:
            break
    return picked


def _cluster(items):
    """同じ話題の記事（見出しの2文字ずつの重なりが半分ほどあるもの）を1つにまとめる。
    返すのは、まとめた記事ごとに、代表の1本（信頼できる出どころの、いちばん新しいもの）と、報じた出どころの数（n）"""
    similar = _similar

    groups = []
    for it in sorted(items, key=lambda x: x["d"] or "", reverse=True):
        grams = _bigrams(it["t"])
        for g in groups:
            if any(similar(grams, other) for other in g["grams"]):  # まとめたどれか1本と似ていれば同じ話題
                g["items"].append(it)
                g["grams"].append(grams)
                break
        else:
            groups.append({"grams": [grams], "items": [it]})
    out = []
    for g in groups:
        # 代表は、会員でなくても読めることが多い出どころを先に選ぶ
        ok = sorted((it for it in g["items"] if trusted(it)), key=lambda it: _members_only(it["s"]))
        if not ok:
            continue
        best = ok[0]
        # 同じ話題を報じたほかの記事（出どころごとに1本、読めることが多い出どころを先に）。代表が会員向けでも、こちらで読める
        others, seen = [], {best["s"]}
        for it in sorted(g["items"], key=lambda it: (_members_only(it["s"]), not trusted(it))):
            if it["s"] not in seen:
                seen.add(it["s"])
                others.append({"t": it["t"], "u": it["u"], "s": it["s"]})
        out.append({**best, "n": len(seen), **({"o": others[:8]} if others else {})})
    return out


# 市況（日経平均の上げ下げ・寄り付き・前引け・為替相場など）と、決算短信。大事な1本と新しい1本だけ残す
ROUTINE = re.compile(r"(日経平均|ＮＹダウ|NYダウ|TOPIX|東証).*(続落|続伸|反発|反落|上げ幅|下げ幅|プラス転換|マイナス転換|寄り付|円高|円安|ドル高|ドル安|突破|割れ)|決算短信|米国市場データ|寄り付き|前引け|大引け|後場|前場|\d+時の日経平均|時点|為替相場|先物|午前の日経平均|日経平均.*\d+日|市況|株式市場・(序盤|中盤|終盤|引け)|東京外為|NY(外為|株|円)|ＮＹ(外為|株|円)")


def _score(item, now):
    """大事さ。何社が報じたか（いちばん効く）、大事な言葉、新しさ"""
    hours = (now - datetime.fromisoformat(item["d"].replace("Z", "+00:00"))).total_seconds() / 3600 if item["d"] else 24
    return 3 * (item["n"] - 1) + 2 * min(3, len(IMPORTANT.findall(item["t"]))) + (2 if hours < 3 else 1 if hours < 8 else 0)


def general_news(log):
    """大事な順の経済ニュースと、話題の銘柄を数えるための記事の全部（直近1日）。
    Google ニュースの半分以上が読めなかったときは (None, None)（公開中のものを残す）"""
    items, failed, extra = [], 0, []
    for name, url in BUZZ_FEEDS:
        try:
            extra += parse_rss(_get(url).content, name)
        except Exception as e:
            log(f"  {name}（話題の銘柄用）: 読めませんでした（{e}）")
        time.sleep(WAIT)
    for name, url in FEEDS:
        try:
            got = parse_rss(_get(url).content, name)
            log(f"  {name}: {len(got)} 本")
            items += got
        except Exception as e:  # 1つ読めなくても、ほかは出す
            log(f"  {name}: 読めませんでした（{e}）")
            failed += "google" in url
        time.sleep(WAIT)
    if failed * 2 > sum("google" in url for _, url in FEEDS):
        return None, None
    since = (datetime.now(timezone.utc) - timedelta(days=GENERAL_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = [it for it in items if it["d"] and it["d"] >= since and not SPORTS.search(it["t"])]
    pool = items + [it for it in extra if it["d"] and it["d"] >= since and not SPORTS.search(it["t"])]
    now = datetime.now(timezone.utc)
    clustered = sorted(_cluster(items), key=lambda it: (_score(it, now), it["d"]), reverse=True)
    routine = [it for it in clustered if ROUTINE.search(it["t"])]
    picked = [it for it in clustered if not ROUTINE.search(it["t"])]
    if routine:
        # 今の相場が分かるよう、市況はいちばん大事な1本（routine は大事な順）と、いちばん新しい1本だけを、3番目あたりに入れる
        keep = [routine[0]] + [it for it in [max(routine, key=lambda it: it["d"])] if it is not routine[0]]
        picked[2:2] = keep
    log(f"  {len(items)} 本 → 話題 {len(clustered)} 個（信頼できる出どころのもの。うち市況 {len(routine)} 個は1本に）")
    return picked[:GENERAL_COUNT], pool


# --- 話題の銘柄（記事の見出しに名前が出てきた回数が、いつもより急に増えた銘柄） ---

BUZZ_URL = PAGE_URL + "buzz.json"
BUZZ_DAYS = 14        # いつもの回数を見る日数
BUZZ_MIN = 2          # 今日の記事がこれより少ない銘柄は出さない
BUZZ_COUNT = 20       # 出す銘柄の数


def _buzz_names():
    """全銘柄の、見出しで探す呼び名 [(市場, コード, 名前, [呼び名])]。
    短すぎる呼び名（日本語2文字、英字3文字まで）は、ほかの言葉に当たりやすいので使わない（よく使われる呼び名は別）"""
    out = []
    for market in ("jp", "us"):
        for code, name in _all_names(market).items():
            if code in ("N225", "NDX", "GRT250"):
                continue
            aliases = ALIASES[market].get(code, [])
            if market == "jp":
                short = _short_jp(name)
                variants = [v for v in {name, short} if _distinct(v)] + aliases
            else:
                short = _short_name(name)
                variants = ([short] if len(short) >= 4 and not short.isupper() or len(short) >= 5 else []) + aliases
            for short in short_name(market, code):
                # ここでは全部の記事から探すので、ほかの言葉に当たりにくい略称だけを使う。英字（EDP など）は、株の記事が使う
                # 全角（ＥＤＰ）のときだけ。3文字までの略称と、社名の一部を切り取っただけのカタカナ（ロードスター〔車の名前〕など）は使わない
                if short.isascii():
                    variants = variants + [_full_width(short)]
                elif len(short) >= 4 and not (re.fullmatch(r"[ァ-ヶー]+", short) and short in name):
                    variants = variants + [short]
            if variants:
                out.append((market, code, name, variants))
    return out


def _full_width(text):
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def _title_key(title):
    """同じ見出しかを比べる形。後ろの「(フィスコ)」のような出どころと空白を外す"""
    return re.sub(r"\s+", "", re.sub(r"\s*[（(][^（）()]*[）)]\s*$", "", title))


def _distinct(v):
    """ほかの言葉と取り違えにくい呼び名か。カタカナだけなら5文字以上（「オープン」「キング」「ベース」などを外す）、
    英字だけなら3文字以上、漢字が入っていれば3文字以上"""
    if re.fullmatch(r"[ァ-ヶー]+", v):
        return len(v) >= 5
    return len(v) >= 3


# 見出しが銘柄や投資信託のページそのもの（「○○(株)【1234】：株価・株式情報」「○○（1234）の業績・財務」「○○の保有銘柄一覧」など）の記事は外す
QUOTE_PAGE = re.compile(r"株価・株(式|主)|投資信託情報|の業績・財務|の記事・開示|保有銘柄一覧|の株主優待\s*$|【[0-9A-Z]{3,8}】[：:]|^\d{3}[0-9A-Z]\s+\S+$")


def buzz(pool, log):
    """記事の見出しに名前が出てきた回数を数え、公開中の buzz.json の日ごとの回数と比べて、いつもより急に増えた銘柄を選ぶ。
    返すのは buzz.json の中身 {updated, days: {日付: {"jp:7011": 回数}}, stocks: [{market, code, name, count, usual, titles}]}"""
    try:
        old = _get(BUZZ_URL).json()
    except Exception:
        old = {}
    names = _buzz_names()
    titles = {}
    for it in pool:  # 同じ見出しは1回だけ数える。後ろの「(フィスコ)」のような出どころは外して比べる
        if QUOTE_PAGE.search(it["t"]) or _sns(it):
            continue
        t = re.sub(r"\s*[（(][^（）()]*[）)]\s*$", "", it["t"])
        titles.setdefault(_title_key(t), {**it, "t": t})
    hits, variants_of = {}, {}
    for market, code, name, variants in names:
        found = [it for it in titles.values() if _in_title(it["t"], variants) and _not_clash(market, code, it["t"])]
        if found:  # 名前の似た別の会社の記事を外す（全銘柄で比べると重いので、記事のあった銘柄だけ）
            others = other_names(market, code, name, variants)
            found = [it for it in found if _in_title(it["t"], variants, others)]
        if found:
            hits[f"{market}:{code}"] = (market, code, name, found)
            variants_of[f"{market}:{code}"] = variants
    today = datetime.now(JST).strftime("%Y-%m-%d")
    days = {d: c for d, c in (old.get("days") or {}).items() if d != today}
    days = dict(sorted(days.items())[-BUZZ_DAYS:])
    days[today] = {k: len(v[3]) for k, v in hits.items()}
    stocks = []
    for key, (market, code, name, found) in hits.items():
        count = len(found)
        past = [c.get(key, 0) for d, c in days.items() if d != today]
        usual = sum(past) / len(past) if past else 0
        if count >= BUZZ_MIN:
            found.sort(key=lambda it: it["d"] or "", reverse=True)
            stocks.append({"market": market, "code": code, "name": name, "count": count, "usual": round(usual, 1),
                           "titles": [{"t": it["t"], "u": it["u"], "s": it["s"], "d": it.get("d")}
                                      for it in _distinct_titles(found, variants_of[key], 3)]})
    # いつもより何倍か（いつもが0回のときは1回とみなす）で並べ、同じなら回数の多い順
    stocks.sort(key=lambda x: (-(x["count"] / max(1, x["usual"])), -x["count"]))
    log(f"  話題の銘柄: 記事 {len(titles)} 本から {len(hits)} 銘柄、{BUZZ_MIN} 本以上は {len(stocks)} 銘柄（{len(days) - 1} 日ぶんの記録と比べる）")
    return {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "history_days": len(days) - 1,
            "days": days, "stocks": stocks[:BUZZ_COUNT]}


# 持ち株のテーマ。業種ごとに（見出し, 探す言葉）。探す言葉のどれかが見出しにある記事だけを残す。
# ここに無い業種は、業種の名前で探す
THEMES = {
    "電気機器": ("半導体・電子部品", ["半導体", "電子部品"]), "非鉄金属": ("非鉄・資源", ["非鉄", "銅価格", "金価格", "レアメタル", "銅相場"]),
    "機械": ("機械・防衛", ["工作機械", "建機", "防衛"]), "輸送用機器": ("自動車", ["自動車", "EV"]),
    "陸運業": ("鉄道・運輸", ["鉄道", "運賃", "物流"]), "卸売業": ("商社", ["商社"]), "建設業": ("建設", ["ゼネコン", "建設"]),
    "情報・通信業": ("通信・IT", ["通信", "生成AI", "データセンター"]), "サービス業": ("サービス・観光", ["インバウンド", "訪日客", "レジャー"]),
    "食料品": ("食品", ["食品", "値上げ", "たばこ"]), "化学": ("化学・素材", ["化学", "素材"]), "医薬品": ("医薬品", ["製薬", "新薬", "医薬品"]),
    "銀行業": ("銀行・金利", ["銀行", "利上げ", "長期金利"]), "精密機器": ("精密機器", ["光学", "医療機器", "精密機器"]),
    "小売業": ("小売・消費", ["小売", "個人消費", "百貨店"]), "不動産業": ("不動産", ["不動産", "地価"]), "鉄鋼": ("鉄鋼", ["鉄鋼", "粗鋼"]),
    "電気・ガス業": ("電力・エネルギー", ["電力", "原発", "LNG"]), "石油・石炭製品": ("エネルギー", ["原油", "石油"]),
    "鉱業": ("資源", ["原油", "資源"]), "海運業": ("海運", ["海運"]), "空運業": ("航空", ["航空"]),
    "証券、商品先物取引業": ("証券", ["証券"]), "保険業": ("保険", ["保険"]),
    "テクノロジー": ("米ハイテク", ["半導体", "ハイテク", "生成AI"]), "通信サービス": ("米ネット・通信", ["SNS", "動画配信", "ネット広告"]),
    "一般消費財": ("米消費", ["個人消費", "小売"]), "ヘルスケア": ("ヘルスケア", ["製薬", "新薬", "ヘルスケア"]),
    "金融": ("米金融", ["米銀", "金融株"]), "エネルギー": ("エネルギー", ["原油", "天然ガス"]), "資本財": ("資本財", ["航空機", "防衛", "インフラ"]),
}
THEME_COUNT = 6


def theme_of(sector):
    if not sector or sector == "指数":
        return None
    return THEMES.get(sector, (sector, [sector]))


def theme_news(label, words, log):
    """テーマのニュース。直近1日で、見出しに探す言葉がある、信頼できる出どころの記事を、大事な順に"""
    query = "(" + " OR ".join(f'"{w}"' for w in words) + ")"
    try:
        q = urllib.parse.quote(f"{query} when:1d")
        items = parse_rss(_get(f"https://news.google.com/rss/search?q={q}&hl=ja&gl=JP&ceid=JP:ja").content, "Google ニュース")
    except Exception as e:
        log(f"  テーマ {label}: 読めませんでした（{e}）")
        return None  # 前のものを残す
    items = [it for it in items if it["d"] and any(w in it["t"] for w in words) and not SPORTS.search(it["t"])]
    now = datetime.now(timezone.utc)
    return sorted(_cluster(items), key=lambda it: (_score(it, now), it["d"]), reverse=True)[:THEME_COUNT]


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


def _short_jp(name):
    """日本株の社名から、「ホールディングス」などを外す"""
    return re.sub(r"ホールディングス|グループ|・|株式会社", "", name)


@lru_cache(maxsize=None)
def _all_names(market):
    """チャートのある全銘柄の {コード: 名前}"""
    return _get(f"{PAGE_URL}s/{market}/_names.json").json()


@lru_cache(maxsize=None)
def _short_names():
    """株探やみんかぶが見出しで使う略称 {コード: 略称}（ＥＤＰ・浜ホトなど。社名と違うものだけ）。
    株探の決算速報の見出しから拾ったもの。作り直すときは python -m screener.earnings --names"""
    return json.loads((Path(__file__).parent / "short_names.json").read_text(encoding="utf-8"))


def short_name(market, code):
    """見出しで使われる略称を [略称] で（無ければ空）。英字2文字までは、ほかの言葉に当たりやすいので使わない"""
    short = _short_names().get(code, "") if market == "jp" else ""
    return [short] if len(short) >= 3 or len(short) == 2 and not short.isascii() else []


def _stock_info(market, code):
    """公開中のページの銘柄ごとのファイルから、銘柄名と業種を引く（無ければコードと空）"""
    try:
        data = _get(f"{PAGE_URL}s/{market}/{urllib.parse.quote(code)}.json").json()
        return data.get("name") or code, data.get("sector") or ""
    except Exception:
        return code, ""


def _stock_name(market, code):
    return _stock_info(market, code)[0]


# 記事でよく使われる呼び名（社名と違うもの）。見出しにこのどれかがあれば、その銘柄の記事とみなす
ALIASES = {
    "jp": {
        "N225": ["日経平均"], "9020": ["JR東日本"], "9022": ["JR東海"], "9021": ["JR西日本"], "7011": ["三菱重工"],
        "7013": ["IHI"], "278A": ["テラドローン"], "8306": ["三菱UFJ", "MUFG"], "8316": ["三井住友FG", "SMFG"],
        "8411": ["みずほ"], "9984": ["ソフトバンクG", "SBG"], "9432": ["NTT"], "6501": ["日立"], "7203": ["トヨタ"],
        "6758": ["ソニー"], "8058": ["三菱商"], "8031": ["三井物"], "4661": ["OLC", "東京ディズニー"],
        "2702": ["マクドナルド"],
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
        short = _short_jp(name)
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


def other_names(market, code, name, variants):
    """呼び名を中に含む、別の会社の名前（クリエイト → カッパ・クリエイト、クリエイトSD など）。日本株だけ"""
    if market != "jp":
        return []
    out = set()
    for c, n in _all_names(market).items():
        if c == code:
            continue
        for w in (n, _short_jp(n), re.sub(r"・?(ホールディングス|グループ)$", "", n), *ALIASES[market].get(c, [])):
            if w not in name and any(v in w and v != w for v in variants):
                out.add(w)
    return sorted(out, key=len, reverse=True)  # 長い名前から先に消す


@lru_cache(maxsize=50000)
def _plain_width(text):
    """全角の英数字や半角カナを、ふつうの幅にそろえる"""
    return unicodedata.normalize("NFKC", text)


def _in_title(title, variants, others=()):
    """見出しに呼び名のどれかがあるか。others（名前の似た別の会社）のところは、無いものとして見る。

    英字の呼び名は大文字・小文字を区別せず、単語として探す（AMD が AMDA に当たらないように）。
    カタカナで始まる呼び名は、すぐ前もカタカナなら別の名前とみなす（クリエイトが「サウンドクリエイト」に当たらないように）
    """
    raw, title = title, _plain_width(title)
    for w in others:
        title = title.replace(_plain_width(w), " ")
    lower = title.lower()
    for v in variants:
        if re.match(r"[！-～]", v) and v not in raw:  # 全角の英字で渡された呼び名は、見出しも全角のときだけ
            continue
        v = _plain_width(v)
        if v.lower() not in lower:  # 全銘柄 × 全部の見出しで呼ばれるので、まず軽く見る
            continue
        if re.fullmatch(r"[A-Za-z0-9 .&\-]+", v):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])", title, re.I):
                return True
        elif re.search((r"(?<![ァ-ヶー])" if re.match(r"[ァ-ヶ]", v) else "") + re.escape(v), title):
            return True
    return False


# 呼び名が、ほかの会社や言葉とそっくり同じ銘柄。need は見出しに要る言葉（無ければ外す）、drop は見出しにあったら外す言葉
CLASH = {
    "jp:3024": {"need": r"3024|管材|管工機材"},  # クリエイト: 記事の「クリエイト」は、ほぼドラッグストアのクリエイトSD
    "jp:4631": {"drop": r"DIG(?![A-Za-z])|退職給付信託"},  # DIC: ベトナムの DIC Corp（DIG）
    "jp:6315": {"drop": r"&TOWA|KO1KEYZ|ゆず|YUZU|セットリスト|TOWA内"},  # TOWA: 歌手やツアーの名前、同じ名前の別会社
}


def _not_clash(market, code, title):
    rule = CLASH.get(f"{market}:{code}", {})
    title = _plain_width(title)
    return ("need" not in rule or bool(re.search(rule["need"], title))) and not ("drop" in rule and re.search(rule["drop"], title))


# スポーツと芸能の記事（会社の実業団チームや、お笑いの「ダウ90000」など）は、株の話ではないので外す。見出しにこのどれかがあれば外す
SPORTS = re.compile(r"ダウ90000|ダウ９００００|芸人|お笑い|コント|漫才|俳優|女優|ドラマ|アイドル|歌手|紅白|マラソン|駅伝|陸上|実業団|選手|優勝|大会|五輪|オリンピック|サッカー|野球|ラグビー|バレー|バスケ|ハンドボール|ホッケー|卓球|柔道|競泳|ゴルフ|リーグ|Ｖリーグ|Bリーグ")

# X（旧 Twitter）などの SNS の投稿をまとめたページ。アカウント名に銘柄名が入っているだけのことが多いので外す。
# 「$三井金属 (5706.JP)$」のように銘柄を $ で書くのは、moomoo などの掲示板の投稿
SNS_TITLE = re.compile(r"\$[^$()（）]+[(（][0-9A-Za-z.]+\.[A-Z]{2}[)）]|\(@\w+\)|（@\w+）|\bon (X|Twitter|Instagram|Threads)\s*$|^@\w+", re.I)
SNS_SOURCE = ["Howl.Link", "X.com", "Twitter", "Instagram", "Threads", "TikTok", "Facebook", "Weverse"]


def _sns(item):
    return bool(SNS_TITLE.search(item["t"])) or any(s.lower() in item["s"].lower() for s in SNS_SOURCE)


def stock_news(market, code, name, log, before=()):
    """1銘柄のニュースと、日ごとの記事の本数。(記事, {日付: 本数}) を返す。
    before は前の回の記事。Google ニュースと適時開示は別々のサイトなので、読めなかった方だけ前のものを残す
    （開示が消えると、次の回にまた新しい開示として知らせてしまう）。ニュースが読めなかったときの本数は None。
    Google ニュースは本文に名前が少し出るだけの記事や、似た言葉の記事も返すので、
    見出しにその銘柄の呼び名か略称がある記事だけを残す。適時開示はその会社のものなので、そのまま入れる。
    略称（ＥＤＰ など）は検索の言葉には足さない（正式な名前で見つかった記事の見出しを見るときだけ使う。別のものに当たらないように）"""
    variants = name_variants(market, code, name)
    query = "(" + " OR ".join(f'"{v}"' for v in variants if v != code or market == "us") + ")"
    items, days = [], None
    try:
        items += _google_news(query)
        if market == "us" and len([it for it in items if _in_title(it["t"], variants)]) < 3:
            time.sleep(WAIT)  # 日本語の記事が少ない米国株は、英語の記事で足す
            items += _google_news(f"{query} stock", lang="en")
    except Exception as e:
        log(f"  {code}: ニュースが読めませんでした [{_why(e)}]（{e}）")
        items = None
    variants = variants + short_name(market, code)
    if items is None:
        items = [it for it in before if it.get("k") != "開示"]
    else:
        try:
            others = other_names(market, code, name, variants)
        except Exception as e:  # 全銘柄の名前が読めなくても、ニュースは出す
            log(f"  名前の似た会社を調べられませんでした（{type(e).__name__}）")
            others = []
        items = [it for it in items if _in_title(it["t"], variants, others) and _not_clash(market, code, it["t"])
                 and not SPORTS.search(it["t"]) and not QUOTE_PAGE.search(it["t"]) and not _sns(it)]
        days = _per_day(items)
    if market == "jp" and code.isalnum() and len(code) == 4:
        time.sleep(WAIT)
        try:
            items += _disclosures(code)
        except Exception as e:
            log(f"  {code}: 開示が読めませんでした [{_why(e)}]（{e}）")
            items += [it for it in before if it.get("k") == "開示"]
    names = variants + [_full_width(v) for v in variants if v.isascii()]
    return _distinct_titles(_recent(items, STOCK_DAYS, 100), names, STOCK_COUNT), days  # 同じ話題の記事は新しい1本だけ


def _per_day(items):
    """日ごと（日本時間）の記事の本数 {"2026-12-29": 12}。同じ見出しは1回だけ数える（話題タブと同じ）。
    今日と、その前の BUZZ_DAYS 日ぶん。記事の無い日は0"""
    today = datetime.now(JST)
    seen = {(today - timedelta(days=n)).strftime("%Y-%m-%d"): set() for n in range(BUZZ_DAYS + 1)}
    for it in items:
        if it["d"]:
            day = datetime.fromisoformat(it["d"].replace("Z", "+00:00")).astimezone(JST).strftime("%Y-%m-%d")
            if day in seen:
                seen[day].add(_title_key(it["t"]))
    return {d: len(t) for d, t in sorted(seen.items())}


def _merge_days(now, before):
    """日ごとの本数を、前の回までの記録と合わせる（検索で出てこなくなった古い記事を、減らさないように多いほうを取る）"""
    before = before or {}
    return {d: max(n, before.get(d) or 0) for d, n in now.items()} if now else before


def _about_next(days):
    """決算短信の日（"2026-11-12" など）から、次の決算の見当の日。前の年の同じ時期の日にちを使う（決算の日は毎年ほぼ同じ）。
    前の年のぶんが無ければ None。土日に当たるときは前の金曜にする"""
    days = sorted({datetime.strptime(d, "%Y-%m-%d") for d in days})
    for d in days:
        year_later = d.replace(year=d.year + 1, day=min(d.day, 28) if d.month == 2 else d.day)
        if timedelta(days=45) < year_later - days[-1] < timedelta(days=130):
            return (year_later - timedelta(days=max(0, year_later.weekday() - 4))).strftime("%Y-%m-%d")
    return None


@lru_cache(maxsize=None)
def _filed_days():
    """会社が東証に届け出た決算の予定日（jpx.earnings_days）。読めないときは空（1回の更新で何度も試さない）"""
    try:
        from . import jpx
        return jpx.earnings_days()
    except Exception as e:
        print(f"  東証の決算の予定日が読めませんでした（{type(e).__name__}）", flush=True)
        return {}


def next_earnings(market, code, prev, log):
    """次の決算の手がかり。{"next": 予定日} か {"last": 前回の決算短信の日, "about": 次の見当の日（分からなければ None）}、と {"checked": 調べた日}。
    1日1回だけ調べる（同じ日は前のものを使う）。予定日は、日本株は会社が東証に届け出た日、無ければ Yahoo Finance。
    どちらにも無い日本株は、適時開示の決算短信の日から見当を付ける"""
    today = datetime.now(JST).strftime("%Y-%m-%d")
    if prev and prev.get("checked") == today and ("last" not in prev or "about" in prev):
        return prev
    filed = [d for d in _filed_days().get(code, ()) if d >= today] if market == "jp" else []
    out = {"next": min(filed)} if filed else {}
    if not out:
        try:
            import yfinance as yf
            dates = (yf.Ticker(f"{code}.T" if market == "jp" else code).calendar or {}).get("Earnings Date") or []
            coming = sorted(str(d) for d in dates if str(d) >= today)
            if coming:
                out = {"next": coming[0]}
        except Exception as e:
            log(f"  {code}: 決算の予定日が読めませんでした（{e}）")
    if not out and market == "jp" and code.isalnum() and len(code) == 4:
        try:
            res = _get(f"https://webapi.yanoshin.jp/webapi/tdnet/list/{urllib.parse.quote(code)}.json?limit=300")  # 開示の多い会社でも、前の年のぶんまで届くように
            days = [(row.get("Tdnet") or {}).get("pubdate", "")[:10] for row in res.json().get("items", [])
                    if "決算短信" in ((row.get("Tdnet") or {}).get("title") or "") and "訂正" not in row["Tdnet"]["title"]]
            if days:
                out = {"last": max(days), "about": _about_next(days)}
        except Exception as e:
            log(f"  {code}: 決算短信の日が読めませんでした（{e}）")
    if not out:
        return prev or {}
    return {**out, "checked": today}


# --- Firestore（サービスアカウントで読み書き。ページのルールとは別に、管理者として読み書きできる） ---

class Firestore:
    def __init__(self, info):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        cred = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/datastore", "https://www.googleapis.com/auth/firebase.messaging"])
        self.session = AuthorizedSession(cred)
        self.base = f"https://firestore.googleapis.com/v1/projects/{info['project_id']}/databases/(default)/documents"
        self.fcm = f"https://fcm.googleapis.com/v1/projects/{info['project_id']}/messages:send"

    def send(self, token, title, body):
        """1つの端末に通知を送る。宛先がもう無い（アプリを消した・通知を止めた）ときは False"""
        message = {"token": token, "webpush": {
            "notification": {"title": title, "body": body, "icon": f"{PAGE_URL}icon-180.png"},
            "fcm_options": {"link": PAGE_URL}}}
        res = self.session.post(self.fcm, json={"message": message}, timeout=30)
        if res.status_code in (400, 404) and ("UNREGISTERED" in res.text or "registration token" in res.text):
            return False
        res.raise_for_status()
        return True

    def write_push(self, uid, tokens):
        """users/{id} の push（通知の宛先）だけを書き換える（持ち株などほかの欄はそのまま）"""
        body = {"fields": {"push": {"arrayValue": {"values": [{"stringValue": t} for t in tokens]}}}}
        res = self.session.patch(f"{self.base}/users/{urllib.parse.quote(uid)}", params={"updateMask.fieldPaths": "push"},
                                 json=body, timeout=30)
        res.raise_for_status()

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

    def read_news(self, uid):
        """news/{id} の中身（無ければ空）"""
        res = self.session.get(f"{self.base}/news/{urllib.parse.quote(uid)}", timeout=30)
        if res.status_code == 404:
            return {}
        res.raise_for_status()
        try:
            return json.loads(res.json()["fields"]["data"]["stringValue"])
        except (KeyError, ValueError):
            return {}

    def write_news(self, uid, data):
        """news/{id} に、中身を JSON の文字のまま1つの欄（data）で置く"""
        body = {"fields": {"data": {"stringValue": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}}}
        res = self.session.patch(f"{self.base}/news/{urllib.parse.quote(uid)}", json=body, timeout=30)
        res.raise_for_status()


PUSH_DAYS = 2        # 通知するのは、この日数より新しい記事だけ（前から出ていた記事を、見つけ直しただけで知らせない）
PUSH_MAX = 6         # 1人に1回の更新で送る、記事の通知の数（多いときは、残りを1つにまとめる）
EVE_HOUR = 17        # 決算の前の日のお知らせは、この時刻（日本時間）を過ぎて最初の回に送る（ふだんは 20:13 の回）
KIND = {"hold": "持ち株", "fav": "注目"}


def new_items(before, items, names):
    """前の回に無かった記事。URL が新しくても、前の記事と同じ話題（見出しが似ている）なら外す"""
    old_urls = {it.get("u") for it in before}
    old_grams = []
    for it in before:
        t = it.get("t", "")
        for n in names:
            t = t.replace(n, "")
        old_grams.append(_bigrams(t))
    since = (datetime.now(timezone.utc) - timedelta(days=PUSH_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for it in items:
        if it.get("u") in old_urls or not it.get("d") or it["d"] < since:
            continue
        t = it["t"]
        for n in names:
            t = t.replace(n, "")
        if any(_similar(_bigrams(t), g) for g in old_grams):
            continue
        out.append(it)
    return out


def news_notes(prev, stocks):
    """持ち株・注目の銘柄に、前の回から新しく出た記事・適時開示の通知 [(見出し, 本文)]。
    銘柄ごとに1つ（開示を先に、いちばん新しい見出しを本文に）。初めて集めた銘柄は、前と比べられないので知らせない"""
    notes = []
    for key, now in stocks.items():
        before = (prev.get("stocks") or {}).get(key)
        if before is None:
            continue
        market, code = key.split(":", 1)
        fresh = new_items(before.get("items") or [], now.get("items") or [],
                          [now.get("name") or "", code, *short_name(market, code), *map(_full_width, short_name(market, code))])
        if not fresh:
            continue
        fresh = sorted(fresh, key=lambda it: it.get("d") or "", reverse=True)
        fresh.sort(key=lambda it: it.get("k") != "開示")  # 開示を先に（その中では新しい順）
        top = fresh[0]
        title = f"{now.get('name') or code}（{code}）・{KIND.get(now.get('kind'), '注目')}"
        body = ("【開示】" if top.get("k") == "開示" else "") + top["t"] + (f"（ほか{len(fresh) - 1}本）" if len(fresh) > 1 else "")
        notes.append((title, body))
    if len(notes) > PUSH_MAX:
        rest = notes[PUSH_MAX - 1:]
        notes = notes[:PUSH_MAX - 1] + [(f"ほか{len(rest)}銘柄に新しい記事", "、".join(t.split("（")[0] for t, _ in rest))]
    return notes


def eve_notes(prev, stocks, started):
    """持ち株・注目の銘柄の決算が、次の平日までにあるときの通知 [(見出し, 本文)]。1日ぶんを1つにまとめる。
    平日の夜（EVE_HOUR 時を過ぎて最初の回）にだけ出し、月曜の決算は金曜の夜に知らせる。
    started はこの回が始まった時刻（ニュースの updated と同じもの。前の回が今夜のうちなら、もう知らせてある）"""
    now = started.astimezone(JST)
    evening = now.replace(hour=EVE_HOUR, minute=0, second=0, microsecond=0)
    if now.weekday() >= 5 or now < evening:
        return []
    if prev.get("updated") and datetime.fromisoformat(prev["updated"].replace("Z", "+00:00")) >= evening:
        return []
    today, until = str(now.date()), str(now.date() + timedelta(days=3 if now.weekday() == 4 else 1))
    days = {}
    for key, s in stocks.items():
        earn = s.get("earn") or {}
        day = earn.get("next") or earn.get("about")  # about は、前の年の同じ時期の日にちから付けた見当
        if day and today < day <= until:
            name = (s.get("name") or key.split(":", 1)[1]) + ("" if earn.get("next") else "（見込み）")
            days.setdefault(day, {}).setdefault(KIND.get(s.get("kind"), "注目"), []).append(name)
    notes = []
    for day, kinds in sorted(days.items()):
        d = datetime.strptime(day, "%Y-%m-%d").date()
        when = "あす" if d == now.date() + timedelta(days=1) else f"{'月火水木金土日'[d.weekday()]}曜"
        notes.append((f"{when}（{d.month}/{d.day}）は決算の予定",
                      "\n".join(f"{kind}: {'、'.join(kinds[kind])}" for kind in KIND.values() if kind in kinds)))
    return notes


def push(store, uid, doc, notes, log):
    """通知 [(見出し, 本文)] を、その人の全部の端末に送る。使われなくなった宛先は消す"""
    tokens = [t for t in (doc.get("push") or []) if isinstance(t, str) and t]
    if not tokens or not notes:
        return
    alive = list(tokens)
    for title, body in notes:
        for token in list(alive):
            try:
                if not store.send(token, title, body):
                    alive.remove(token)
            except Exception as e:
                log(f"  通知が送れませんでした（{type(e).__name__}）")
                return
    log(f"  通知 {len(notes)} 件を {len(alive)} 台に送りました")
    if len(alive) != len(tokens):
        try:
            store.write_push(uid, alive)
        except Exception as e:
            log(f"  使われなくなった通知の宛先を消せませんでした（{type(e).__name__}）")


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
        items, days = stock_news(market, code, name, log)
        log(f"  {code} {name} | 日ごとの本数 {days}")
        for it in items or []:
            log(f"  {code} {name} | {it['d']} | {it['s']} | {it['t']}")
    started = datetime.now(timezone.utc)
    now = started.strftime("%Y-%m-%dT%H:%M:%SZ")

    log("経済ニュースを集めています...")
    general, pool = general_news(log)
    if pool:
        try:
            (out.parent / "buzz.json").write_text(json.dumps(buzz(pool, log), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        except Exception as e:  # 話題の銘柄が作れなくても、ニュースは出す
            log(f"  話題の銘柄が作れませんでした（{e}）")
    if general:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"updated": now, "items": general}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        log(f"{out} に {len(general)} 本書きました")
    else:
        log("経済ニュースが十分に読めなかったので、公開中の news.json をそのまま残します")

    key = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not key:
        log("鍵（FIREBASE_SERVICE_ACCOUNT）が無いので、持ち株・注目のニュースは作りません")
        return
    store = Firestore(json.loads(key))
    users = store.users()
    log(f"持ち株・注目のニュースを集めています（{len(users)} 人）...")
    cache = {}  # 同じ銘柄は1回だけ読む
    theme_cache = {}
    # この記録（GitHub Actions のログ）は誰でも読めるので、持ち株・注目の銘柄やテーマの名前は出さない。
    # 「7011: ニュースが読めませんでした（…）」は、銘柄と、銘柄名の入った URL を外して出す
    quiet = lambda s: log("  " + re.sub(r"^[^:]*: ", "", s.strip()).split("（")[0])
    for uid, doc in users.items():
        prev = store.read_news(uid)  # 読めなかった銘柄・テーマは、前のものを残す
        stocks = {}
        for market, code, kind in watched(doc):
            if (market, code) not in cache:
                name, sector = _stock_info(market, code)
                time.sleep(WAIT)
                before = (prev.get("stocks") or {}).get(f"{market}:{code}") or {}
                got, days = stock_news(market, code, name, quiet, before.get("items") or [])
                days = _merge_days(days, before.get("days"))
                earn = next_earnings(market, code, before.get("earn"), quiet)
                cache[(market, code)] = {"name": name, "sector": sector, "items": got, **({"days": days} if days else {}), **({"earn": earn} if earn else {})}
                time.sleep(WAIT)
            stocks[f"{market}:{code}"] = {**cache[(market, code)], "kind": kind}
        # 持ち株のテーマ（持ち株の業種から。持ち株の多い業種を先に、4つまで）
        counts = {}
        for market, code, kind in watched(doc):
            theme = theme_of(cache[(market, code)]["sector"]) if kind == "hold" else None
            if theme:
                counts.setdefault(theme[0], [theme[1], 0])[1] += 1
        themes = []
        for label, (words, _) in sorted(counts.items(), key=lambda kv: -kv[1][1])[:4]:
            if label not in theme_cache:
                got = theme_news(label, words, quiet)
                if got is None:
                    got = next((th.get("items") or [] for th in prev.get("themes") or [] if th.get("name") == label), [])
                theme_cache[label] = got
                time.sleep(WAIT)
            themes.append({"name": label, "items": theme_cache[label]})
        store.write_news(uid, {"updated": now, "stocks": stocks, "themes": themes})
        try:
            push(store, uid, doc, news_notes(prev, stocks) + eve_notes(prev, stocks, started), log)
        except Exception as e:  # 通知が送れなくても、ニュースは書けている
            log(f"  通知でつまずきました（{type(e).__name__}）")
    log(f"持ち株・注目のニュースを書きました（{len(cache)} 銘柄・記事 {sum(len(c['items']) for c in cache.values())} 本、"
        f"記事の無い銘柄 {sum(not c['items'] for c in cache.values())}、"
        f"決算の日が分かる銘柄 {sum(bool((c.get('earn') or {}).get('next')) for c in cache.values())}・見当 {sum(bool((c.get('earn') or {}).get('about')) for c in cache.values())}、テーマ {len(theme_cache)} 個）")
    log("返事を待った秒数: " + "・".join(f"{host} {sec:.0f}" for host, sec in sorted(waited.items(), key=lambda x: -x[1])))


if __name__ == "__main__":
    main()
