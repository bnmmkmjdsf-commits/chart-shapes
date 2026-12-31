"""ページの自動点検。GitHub Actions の check.yml が動かし、結果をスマホに通知する（通知の仕組みは news.py と同じ）。

・daily（平日の夕方）: 株価・決算・ニュースが、予定どおり動いたか。おかしいときだけ通知する
・weekly（土曜の朝）: daily の点検に加えて、データの中身が古くないか・減っていないか。異常が無くても一言通知する
  （何も来なければ、点検そのものが止まったと分かる）

点検するのは、公開中のページ（人が見るのと同じ URL）と、リポジトリの earnings.json、本人のニュース（Firestore）。
祝日も更新は動くので「動いたか」は祝日を気にしなくてよい。中身の日付は、連休ぶんの余裕を見て判断する。

    python -m screener.check --kind weekly
"""
import argparse
import json
import os
import re
from datetime import datetime, timedelta, timezone

import requests

from . import earnings, news, published

JST = timezone(timedelta(hours=9))
# 更新の予定（日本時間）。曜日（月曜が0）、この時刻より後に作られていれば動いたとみなす、この時刻を過ぎたら点検する
SLOTS = {
    "us": ("米国株の更新", {1, 2, 3, 4, 5}, (6, 30), (7, 45)),
    "jp": ("日本株の更新", {0, 1, 2, 3, 4}, (16, 0), (17, 10)),
}
NEWS_HOURS = 24        # ニュースがこの時間より古ければ止まったとみなす（GitHub の遅れで、ふだんは4〜8時間、長いと21時間あいた）
MARKET_DAYS = 4        # 売買代金の日付がこの日数より前なら古い（祝日と週末が続いても届かない日数）
HEADLINE_DAYS = 10     # 株探の決算の見出しが、この日数ひとつも増えていなければ、読めていないとみなす（年末年始より長く）
MIN_STOCKS = {"jp": 3300, "us": 3100}  # チャートのある銘柄の数（2026年12月は 3,685 と 3,491）。急に減ったら取り損ねている
# 中身を確かめる見本（チャートの最後の値が、ページの今の値段と合うか）
SAMPLES = {"jp": {"N225": "日経平均", "GRT250": "グロース250", "USDJPY": "ドル円", "7203": "トヨタ"},
           "us": {"SPX": "S&P500", "BTCUSD": "ビットコイン", "NVDA": "NVIDIA"}}
MARKET = {"jp": "日本株", "us": "米国株"}


def when(t):
    return f"{t.astimezone(JST):%-m/%-d %H:%M}"


def last_slot(key, now):
    """予定 key の、もう終わっているはずの直近の回が、いつより後に動いたはずか"""
    _, weekdays, since, due = SLOTS[key]
    for back in range(8):
        day = now - timedelta(days=back)
        if day.weekday() in weekdays and now >= day.replace(hour=due[0], minute=due[1], second=0, microsecond=0):
            return day.replace(hour=since[0], minute=since[1], second=0, microsecond=0)


def _iso(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _json(path):
    res = requests.get(f"{published.PAGE_URL}{path}", params={"t": int(datetime.now().timestamp())}, timeout=60)
    res.raise_for_status()
    return res.json()


def check_ran(data, saved, now):
    """株価と決算が、予定の時刻のあとに動いたか"""
    built = {m: datetime.strptime(data[m]["built"], "%Y%m%d%H%M").replace(tzinfo=timezone.utc) for m in ("jp", "us")}
    out = [f"{SLOTS[key][0]}が止まっています（最後は {when(t)}）" for key, t in built.items() if t < last_slot(key, now)]
    # 決算の取り込みは、新しい見出しが無い日は earnings.json を変えない。祝日や年末年始がそうなので、
    # 東証が開いた直近の日（売買代金の日付）の夕方より後に変わったかを見る
    read = datetime.strptime(saved["updated"], "%Y-%m-%d %H:%M").replace(tzinfo=JST)
    if read < min(last_slot("jp", now), datetime.strptime(data["jp"]["rank"]["date"], "%Y/%m/%d").replace(hour=16, tzinfo=JST)):
        out.append(f"決算の取り込みが止まっているようです（最後は {when(read)}）")
    return out


def check_news(now):
    out = []
    for path, name in (("news.json", "経済ニュース"), ("buzz.json", "話題の銘柄")):
        updated = _iso(_json(path)["updated"])
        if now - updated > timedelta(hours=NEWS_HOURS):
            out.append(f"{name}が止まっています（最後は {when(updated)}）")
    return out


def check_own_news(store, uid, doc, now):
    """本人の持ち株・注目のニュース（通知のもと）"""
    if not news.watched(doc):
        return []
    mine = store.read_news(uid)
    if not mine.get("updated") or now - _iso(mine["updated"]) > timedelta(hours=NEWS_HOURS):
        return ["持ち株・注目のニュースと通知が止まっています" + (f"（最後は {when(_iso(mine['updated']))}）" if mine.get("updated") else "")]
    if not any(s.get("items") for s in (mine.get("stocks") or {}).values()):
        return ["持ち株・注目のニュースが1本も取れていません"]
    return []


def check_contents(data, saved, now):
    """中身が古くないか・減っていないか"""
    out = []
    for m, label in MARKET.items():
        date = (data[m].get("rank") or {}).get("date")
        day = datetime.strptime(date, "%Y/%m/%d").replace(tzinfo=JST) if date else None
        if day is None or (now.date() - day.date()).days > MARKET_DAYS:
            out.append(f"{label}の株価が古いままです（{date or '日付なし'}）")
        count = len(_json(f"s/{m}/_names.json"))
        if count < MIN_STOCKS[m]:
            out.append(f"{label}の銘柄が {count:,} に減っています")
        for code, name in SAMPLES[m].items():
            closes = _json(f"s/{m}/{code}.json")["d"]["c"]
            price = (data[m].get("prices") or {}).get(code)
            if len(closes) < 100 or None in closes:
                out.append(f"{name}のチャートが欠けています")
            elif not price:
                out.append(f"{name}の最新の値が抜けています")
            elif abs(closes[-1] / price - 1) > 0.02:
                out.append(f"{name}のチャートと値段が合っていません")
    # グロース250だけは東証のサイトから毎日ためているので、株の日付に追いついているかも見る
    growth = max(_json("growth250.json")).replace("-", "/")
    if growth < data["jp"]["rank"]["date"]:
        out.append(f"グロース250が古いままです（最後は {growth}）")
    heads = [m.group(1) for m in (re.match(r"k(\d{8})", i) for i in saved.get("seen", [])) if m]
    newest = datetime.strptime(max(heads), "%Y%m%d").replace(tzinfo=JST) if heads else None
    if newest is None or (now.date() - newest.date()).days > HEADLINE_DAYS:
        out.append("株探の決算の見出しが増えていません" + (f"（最後は {newest:%-m/%-d}）" if newest else ""))
    items = [it["d"] for it in _json("news.json")["items"] if it.get("d")]
    if not items or now - _iso(max(items)) > timedelta(hours=NEWS_HOURS + 12):
        out.append("経済ニュースの記事が古いままです")
    return out


def attempt(name, check, *args):
    """1つの点検が読めずに転んでも、ほかの点検は続ける。転んだこと自体も知らせる"""
    try:
        return check(*args)
    except Exception as e:
        # 記録は誰でも読めるので、URL（本人の番号が入ることがある）は出さない
        status = getattr(getattr(e, "response", None), "status_code", "")
        print(f"{name}: {type(e).__name__} {status}", flush=True)
        return [f"{name}を確かめられませんでした"]


def already_done(kind):
    """GitHub の定期実行は予備。Claude の定期タスクから同じ点検が動いていれば、何もしない（同じ通知を2回出さない）"""
    res = requests.get(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/check.yml/runs",
                       params={"event": "workflow_dispatch", "status": "success", "per_page": 10},
                       headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"}, timeout=30)
    res.raise_for_status()
    since = datetime.now(timezone.utc) - timedelta(hours=14)
    return any(kind in run["display_title"] and _iso(run["created_at"]) > since for run in res.json()["workflow_runs"])


def main():
    parser = argparse.ArgumentParser(description="ページの自動点検")
    parser.add_argument("--kind", choices=["daily", "weekly"], default="daily")
    parser.add_argument("--backup", action="store_true", help="予備の定期実行。同じ点検がもう動いていれば何もしない")
    args = parser.parse_args()
    if args.backup and already_done(args.kind):
        print("同じ点検がもう動いているので、何もしません")
        return
    now = datetime.now(JST)
    problems = ["Claude の定期タスクから点検が動きませんでした"] if args.backup else []

    try:
        data = json.loads(published.payload())
        saved = json.loads(earnings.SAVED.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"ページが読めません: {type(e).__name__}: {e}", flush=True)
        problems.append("ページか earnings.json が読めませんでした")
    else:
        problems += attempt("株価と決算の更新", check_ran, data, saved, now)
        if args.kind == "weekly":
            problems += attempt("データの中身", check_contents, data, saved, now)
    problems += attempt("ニュース", check_news, now)

    key = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not key:
        print("\n".join(problems) or "異常なし")
        raise SystemExit("鍵（FIREBASE_SERVICE_ACCOUNT）が無いので、通知できません")
    store = news.Firestore(json.loads(key))
    sent = 0
    for uid, doc in store.users().items():
        tokens = [t for t in (doc.get("push") or []) if isinstance(t, str) and t]
        if not tokens:
            continue
        found = problems + attempt("持ち株・注目のニュース", check_own_news, store, uid, doc, now)
        print("\n".join(found) or "異常なし", flush=True)
        if not found and args.kind == "daily":
            sent += len(tokens)
            continue
        title = f"PEREGRAPH の点検: {len(found)}件おかしいです" if found else "PEREGRAPH の点検: 今週も異常なし"
        body = "\n".join(f"・{p}" for p in found) + "\nClaude に「点検して」と伝えてください" if found \
            else "株価・決算・ニュースは予定どおり動いていて、データも新しいです"
        for token in tokens:
            try:
                sent += bool(store.send(token, title, body))
            except Exception as e:
                print(f"通知が送れませんでした（{type(e).__name__}: {e}）", flush=True)
    if not sent:
        raise SystemExit("通知を受け取れる端末がありませんでした")
    print(f"点検を終えました（{args.kind}・端末 {sent} 台）")


if __name__ == "__main__":
    main()
