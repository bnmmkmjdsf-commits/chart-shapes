"""株価の更新の予定と、公開中のページの株価がもう新しいかの判定。標準ライブラリだけで動く。

GitHub の定期実行（予備）は何時間も遅れて動くことがあるので、update.yml がこれで見て、もう済んでいれば休む。

    python3 -m screener.slots us     # 取り直すなら yes、もう済んでいれば no
"""
import json
import sys
from datetime import datetime, timedelta, timezone

from . import published

JST = timezone(timedelta(hours=9))
# 更新の予定（日本時間）。曜日（月曜が0）、この時刻より後に作られていれば動いたとみなす、この時刻を過ぎたら点検する（check.py）
SLOTS = {
    "us": ("米国株の更新", {1, 2, 3, 4, 5}, (6, 30), (7, 45)),
    "jp": ("日本株の更新", {0, 1, 2, 3, 4}, (16, 0), (17, 10)),
}


def built(data):
    """それぞれの市場の株価を取り直した時刻。data は公開中のページのデータ"""
    return {m: datetime.strptime(data[m]["built"], "%Y%m%d%H%M").replace(tzinfo=timezone.utc) for m in SLOTS}


def last_slot(key, now, finished):
    """予定 key の直近の回が、いつより後に動いたはずか。finished なら、もう終わっているはずの回だけを見る。now は日本時間の今"""
    _, weekdays, since, due = SLOTS[key]
    for back in range(8):
        day = now - timedelta(days=back)
        start, end = (day.replace(hour=h, minute=m, second=0, microsecond=0) for h, m in (since, due))
        if day.weekday() in weekdays and now >= (end if finished else start):
            return start


def main():
    key = sys.argv[1]
    at, since = built(json.loads(published.payload()))[key], last_slot(key, datetime.now(JST), finished=False)
    done = at >= since
    print(f"{SLOTS[key][0]}: 最後は {at.astimezone(JST):%-m/%-d %H:%M}（{since:%-m/%-d %H:%M} より後なら済み）", file=sys.stderr)
    print("no" if done else "yes")


if __name__ == "__main__":
    main()
