"""JPX（日本取引所グループ）のサイトから、東証上場銘柄の一覧（日本語の銘柄名・市場区分・業種）・グロース250の値・決算の予定日を取る"""
import io
import json
import re
import unicodedata

import pandas as pd
import requests

BASE_URL = "https://www.jpx.co.jp"
PAGE_URL = BASE_URL + "/markets/statistics-equities/misc/01.html"
# 「リアルタイム株価指数値一覧」のページが読んでいるファイル（.txt が値、.time.txt が更新の時刻。1分おきで、大引けのあとはその日の確かな値）
INDEX_URL = BASE_URL + "/market/indices/indices_stock_price3"
# 「決算発表予定日」のページ。会社が東証に届け出た予定日の表（Excel）が、四半期末の月ごとに、翌月の上旬に載る
EARNINGS_URL = BASE_URL + "/listing/event-schedules/financial-announcement/index.html"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; us-screener personal-research)"}


def listing():
    """東証の内国株式（プライム・スタンダード・グロース）の一覧。

    一覧ファイルは場所や形式（.xls → .xlsx）が変わることがあるので、毎回掲載ページからリンクを探す。
    """
    page = requests.get(PAGE_URL, headers=HEADERS, timeout=60)
    page.raise_for_status()
    link = re.search(r'href="([^"]*data_j\.xlsx?)"', page.text).group(1)
    res = requests.get(BASE_URL + link, headers=HEADERS, timeout=60)
    res.raise_for_status()

    df = pd.read_excel(io.BytesIO(res.content), dtype=str)
    df["market"] = df["市場・商品区分"].str.extract(r"^(プライム|スタンダード|グロース)（内国株式）$")[0]
    df = df.dropna(subset=["market"])
    return pd.DataFrame({
        "symbol": df["コード"] + ".T",
        "code": df["コード"],
        # 全角の英数字（ＫＤＤＩ など）を半角にそろえる
        "name": df["銘柄名"].map(lambda s: unicodedata.normalize("NFKC", s)),
        "market": df["market"],
        "sector": df["33業種区分"],
    })


def growth250():
    """東証グロース市場250指数の、直近の1日。(日付, [始値, 高値, 安値, 終値], 前の取引日の終値) を返す"""
    stamp, table = (requests.get(INDEX_URL + tail, headers=HEADERS, timeout=60) for tail in (".time.txt", ".txt"))
    stamp.raise_for_status()
    table.raise_for_status()
    row = json.loads(table.content.decode("utf-8-sig"))["MainStockIndex"]["TseGrowth250Index"]
    # 寄り付く前などで値が「--」のときは、ここで ValueError になる
    *bar, change = (float(row[key].replace(",", "")) for key in
                    ("openingPrice", "highPrice", "lowPrice", "currentPrice", "previousDayComparison"))
    return pd.Timestamp(stamp.text.strip()[:8]), bar, round(bar[3] - change, 2)


def earnings_days():
    """会社が東証に届け出た決算の予定日 {コード: {"2027-02-03", …}}。過ぎた日も入っている"""
    page = requests.get(EARNINGS_URL, headers=HEADERS, timeout=30)
    page.raise_for_status()
    days = {}
    for link in sorted(set(re.findall(r'href="([^"]+\.xlsx?)"', page.text))):
        res = requests.get(BASE_URL + link, headers=HEADERS, timeout=30)
        res.raise_for_status()
        rows = pd.read_excel(io.BytesIO(res.content), header=None, dtype=str).fillna("").to_numpy().tolist()
        date = code = None  # 見出しの行から、予定日とコードの列を探す
        for row in rows:
            if date is None:
                starts = lambda word: next((i for i, cell in enumerate(row) if cell.startswith(word)), None)
                if starts("決算発表予定日") is not None and starts("コード") is not None:
                    date, code = starts("決算発表予定日"), starts("コード")
            elif re.fullmatch(r"\d{4}-\d\d-\d\d.*", row[date]):  # 「未定」などは飛ばす
                days.setdefault(row[code].strip(), set()).add(row[date][:10])
    return days
