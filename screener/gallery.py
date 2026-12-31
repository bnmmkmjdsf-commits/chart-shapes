"""決算の良かった銘柄（業績タブ）と、持ち株・注目の銘柄を、日米それぞれ日足のチャートで並べた HTML ページを作る。

Yahoo Finance と JPX からデータを取って作る。GitHub Actions で平日に動かし、GitHub Pages で公開している。

    python -m screener.gallery                  → site/index.html
    python -m screener.gallery --out page.html
    python -m screener.gallery --markets jp     日本株だけ取り直す（米国株は公開中のページのデータを使う）

見た目だけ変えたときは、株価を取り直さない screener.retemplate で作り直せる。
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import cross, earnings, jpx, news, page, prices, published

# チャートに描く足の本数（日足で約半年）
CHART_BARS = 120
# 銘柄ごとのファイルに入れる足と、描く移動平均の本数（短期・中期・長期）。
# カードのチャートと、持ち株・注目の札の「抜け」（短期線と中期線）は日足で見る。
# 週足などほかの足は、銘柄を押した先の株探で見る。日足は、決算の発表からの値動き・今の株価・売買代金にも使う
FRAMES = {"d": {"label": "日足", "ma": (5, 25, 75)}}
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "site" / "index.html"
# 米国株の業種は Yahoo のセクター（11分類）を日本語にして出す。日本株は JPX の33業種をそのまま使う
US_SECTORS = {
    "Basic Materials": "素材",
    "Communication Services": "通信サービス",
    "Consumer Cyclical": "一般消費財",
    "Consumer Defensive": "生活必需品",
    "Energy": "エネルギー",
    "Financial Services": "金融",
    "Healthcare": "ヘルスケア",
    "Industrials": "資本財",
    "Real Estate": "不動産",
    "Technology": "テクノロジー",
    "Utilities": "公益事業",
}
INFO_COLUMNS = ["code", "name", "sector", "market_cap", "price"]
# 株価を取る銘柄の時価総額の下限（日本株は全銘柄、米国株は3億ドル以上）。
# 業績タブ・持ち株・注目のどの銘柄でもチャートを出せるよう広く取る。米国株は数が多いので下限を置く
HOLD_MIN_MARKET_CAP = {"jp": 0, "us": 3e8}
# 業績タブ（好決算・改善）に載せる銘柄の、1日の売買代金（終値 × 出来高）の下限（日本株は30億円、米国株は2億ドル）。
# 売りたいときにすぐ売れる銘柄だけにする。売買代金は直近 TURNOVER_DAYS 日の中央値で見る
# （平均でなく中央値にするのは、決算の発表の日などに出来高が跳ねた数日だけで入らないようにするため）
MIN_TURNOVER = {"jp": 30e8, "us": 2e8}
# ★注目の「同じ業種」の値動きに数える銘柄の、1日の売買代金の下限（日本株は5億円、米国株は2000万ドル）。業績タブより広く取る
TREND_MIN_TURNOVER = {"jp": 5e8, "us": 2e7}
TURNOVER_DAYS = 20
# 銘柄ごとのチャートのファイルを置くフォルダ（ページと同じ場所の下。その下に市場ごとのフォルダ）
STOCK_DIR = "s"


def _us_info(log):
    """米国株の銘柄の情報（code・name・sector（業種）・market_cap・price）"""
    log("米国株の銘柄と時価総額を取得中...")
    us = prices.fetch_quotes(log)
    us["name"] = us["name"].fillna(us["symbol"])
    # GOOGL / GOOG のように同じ会社の銘柄が複数あるときは、売買代金が大きい方だけ残す
    us["dollar_volume"] = us["avg_volume"] * us["price"]
    us = us.sort_values("dollar_volume", ascending=False).drop_duplicates("name")
    return us.assign(code=us["symbol"], sector=us["sector"].map(US_SECTORS)).set_index("symbol")[INFO_COLUMNS]


def _jp_info(log):
    """日本株の銘柄の情報（code・name・sector（業種）・market_cap・price）"""
    log("日本株の銘柄と時価総額を取得中...")
    jp = jpx.listing().merge(prices.fetch_jp_quotes(log)[["symbol", "market_cap", "price"]], on="symbol", how="left")
    return jp.set_index("symbol")[INFO_COLUMNS]


INFO = {"jp": _jp_info, "us": _us_info}

# 株価の指数。個別銘柄と同じように、持ち株と注目のカードにチャートと抜けの札を出す。
# {表に出すコード: (Yahoo の記号, 名前, 業種欄の表示)}
# 指数と主な指標（コード: (Yahoo の記号, 名前, 業種)）。先頭はその市場の全体を表す指数（★注目の比べる用）。
# 指標タブに並べ、銘柄と同じようにチャートのファイルも作る。コードは本物の銘柄（CL はコルゲートなど）と重ならないものにする。
# 日経平均先物は CME のもの（夜も動くので、朝の米国株の更新で取ると東証が開く前の目安になる）
# グロース250 は Yahoo に無いので、東証のサイトから取る（_fill_growth）。GROWTH はその列の名前
GROWTH = "GROWTH250"
INDEXES = {
    "jp": {"N225": ("^N225", "日経平均", "指数"), "GRT250": (GROWTH, "グロース250", "指数"),
           "USDJPY": ("JPY=X", "ドル円", "為替"), "EURJPY": ("EURJPY=X", "ユーロ円", "為替")},
    "us": {"NDX": ("^NDX", "ナスダック100", "指数"), "SPX": ("^GSPC", "S&P500", "指数"),
           "NKFUT": ("NKD=F", "日経平均先物（CME）", "指数"), "US10Y": ("^TNX", "米国10年債の利回り", "金利"),
           "VIX": ("^VIX", "VIX（恐怖指数）", "指数"), "CRUDE": ("CL=F", "原油（WTI）", "商品"), "XAU": ("GC=F", "金", "商品"),
           "BTCUSD": ("BTC-USD", "ビットコイン", "暗号資産")},
}
INDEX_SYMBOLS = {symbol for table in INDEXES.values() for symbol, _, _ in table.values()}


def _with_indexes(market, info):
    """銘柄の情報の表に、その市場の指数を足す。株価は日足から入れるので、ここでは空"""
    rows = {symbol: {"code": code, "name": name, "sector": sector, "market_cap": np.nan, "price": np.nan}
            for code, (symbol, name, sector) in INDEXES[market].items()}
    if not rows:
        return info
    return pd.concat([info, pd.DataFrame.from_dict(rows, orient="index")[INFO_COLUMNS]])


def _round(value):
    """チャート用に有効数字4桁へ丸める（ページを軽くするため）。値が無い足は None"""
    return None if pd.isna(value) else float(f"{value:.4g}")


def _permille(ratio):
    """比（0.012 なら 12）を千分率の整数にする。値が無い足は None"""
    return [None if not np.isfinite(v) else int(round(v * 1000)) for v in ratio]


def _fill_open(bars):
    """為替・先物・ビットコインの日足の始値を、前の日の終値から作る。どれもほぼ1日じゅう動くので、前の日の終値から始まったとみなす。

    ・為替（記号が =X で終わるもの）は毎日。Yahoo の始値が終値とほぼ同じ値で来るので、そのままだと毎日が横線の足になり、
      陽線・陰線の色も合わない
    ・ほかは始値が空の足だけ。先物は、取引中の日の始値・高値・安値が無いことがある（2026/12/31）
    高値・安値は、始値と終値を含むように広げる
    """
    close, before = bars["close"], bars["close"].ffill().shift(1)
    fx = [str(symbol).endswith("=X") for symbol in close.columns]
    opened = before.where((bars["open"].isna() | fx) & before.notna(), bars["open"]).where(close.notna())
    bars["open"] = opened
    bars["high"] = np.fmax(bars["high"], np.fmax(opened, close)).where(close.notna())
    bars["low"] = np.fmin(bars["low"], np.fmin(opened, close)).where(close.notna())


def _fill_live_close(bars, price):
    """途中の足（今日）の終値が空なら、今の株価で埋める。

    Yahoo（yfinance）が途中の足を始値・高値・安値・出来高だけ入れて終値を空で返すことがある。
    そのままだと全銘柄の直近の終値と移動平均が空になる。
    """
    close = bars["close"]
    last = close.index[-1]
    missing = close.loc[last].isna() & bars["open"].loc[last].notna()
    fill = price.reindex(close.columns)[missing].dropna()
    close.loc[last, fill.index] = fill.to_numpy()


def _fill_index_bar(bars, symbols, log):
    """指数の直近の足に空があれば、その日の1時間足から作って埋める。

    Yahoo は、終わった日の指数の終値を空で返すことがある（2026/12/25 の日経平均）。指数はスクリーナーの株価が無く、
    _fill_live_close では埋まらない。その日の1時間足が無ければ（休みの日など）、空のままにする
    """
    last = bars["close"].index[-1]
    missing = [s for s in symbols if s in bars["close"].columns and pd.isna(bars["close"].at[last, s])]
    if not missing:
        return
    try:
        hours = prices.fetch_bars(missing, "1h", "5d", "指数の1時間足", log)
    except Exception as error:  # 取れなくても、株のほうは作る
        log(f"指数の1時間足が取れませんでした（{error}）")
        return
    pick = {"open": lambda x: x.iloc[0], "high": max, "low": min, "close": lambda x: x.iloc[-1]}
    for symbol in missing:
        if symbol not in hours["close"].columns:
            continue
        for key, choose in pick.items():
            day = hours[key][symbol].dropna()
            day = day[day.index.normalize() == last]
            if len(day) and pd.isna(bars[key].at[last, symbol]):
                bars[key].at[last, symbol] = float(choose(day))
        close = bars["close"].at[last, symbol]
        log(f"  {symbol}: {last:%m/%d} の終値が空" + ("で、1時間足にもありません" if pd.isna(close) else f"なので、1時間足から {close} を入れました"))


# グロース250の足をためておくファイル（ページと同じ場所に置く）と、残す日数（チャートの120本と75日線に足りる長さ）。
# 公開中のページに無いときは、リポジトリの同じ名前のファイル（株探から写した 2026/12/30 までの300日ぶん）から始める
GROWTH_FILE = "growth250.json"
GROWTH_START = Path(__file__).with_name(GROWTH_FILE)
GROWTH_DAYS = 300


def _fill_growth(bars, path, log):
    """グロース250の足を bars に足す。

    東証のサイトに出るのは直近の1日だけなので、日ごとの足 {日付: [始値, 高値, 安値, 終値]} を path にためていく。
    読めなかった日は、ためてある分だけで作る（次に読めたとき、抜けた日は前の日の終値で埋まる）
    """
    close = bars["close"]
    days = json.loads((path if path.exists() else GROWTH_START).read_text(encoding="utf-8"))
    try:
        day, bar, before = jpx.growth250()
        trading = close.index[close.notna().mean(axis=1) > 0.5]  # 東証が開いた日（一部の銘柄だけの行は数えない）
        if day not in trading:
            raise ValueError(f"{day:%m/%d} は、ほかの株の足がまだありません")
        # 前の日の足が無いか、取引中の値のままなら、終値を合わせる（前日比と平均線がずれないように）
        last = f"{trading[trading < day][-1]:%Y-%m-%d}"
        o, h, l, _ = days.get(last, [before] * 4)
        days[last] = [o, max(h, before), min(l, before), before]
        days[f"{day:%Y-%m-%d}"] = bar
    except Exception as error:  # 取れなくても、株のほうは作る
        log(f"グロース250の新しい値が取れませんでした（{error}）")
    days = dict(sorted(days.items())[-GROWTH_DAYS:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(days, separators=(",", ":")), encoding="utf-8")
    table = pd.DataFrame.from_dict(days, orient="index", columns=["open", "high", "low", "close"], dtype=float)
    table.index = pd.to_datetime(table.index)
    for key in table:
        bars[key][GROWTH] = table[key].reindex(close.index)
    bars["volume"][GROWTH] = np.nan
    log(f"グロース250: {len(days)} 日ぶん（最後は {max(days)}）")


# 市場ごとの時間帯と大引けの時刻
MARKET_CLOSE = {"jp": ("Asia/Tokyo", 15, 30), "us": ("America/New_York", 16, 0)}
# 売買代金タブに載せる銘柄の数（日米それぞれ。SBI証券のランキングと同じ50位まで）
RANK_COUNT = 50


def _day_done(day, market):
    """その日の取引が終わったか（大引けを過ぎたか）。祝日は見ない"""
    tz, hour, minute = MARKET_CLOSE[market]
    return pd.Timestamp.now(tz) >= pd.Timestamp(day.date()).tz_localize(tz) + pd.Timedelta(hours=hour, minutes=minute)


def _rank(info, daily, market):
    """売買代金タブ。取引が終わった直近の1日の売買代金（終値 × 出来高）の大きい順に RANK_COUNT 銘柄。指数は入れない。

    返すのは {"date": "2026/11/25", "stocks": [{code, name, sector, turnover（売買代金）, change（前の日からの値動き %）, new}]}。
    new は、前の取引日の上位 RANK_COUNT に入っていなかった銘柄（ページが「新」を付ける）
    """
    close, volume = daily["close"], daily["volume"]
    at = -1 if _day_done(close.index[-1], market) else -2
    turnover = (close.iloc[at] * volume.iloc[at]).reindex(info.index).dropna()
    turnover = turnover[[symbol not in INDEX_SYMBOLS for symbol in turnover.index]]
    before_turnover = (close.iloc[at - 1] * volume.iloc[at - 1]).reindex(info.index).dropna()
    before_top = set(before_turnover[[s not in INDEX_SYMBOLS for s in before_turnover.index]].nlargest(RANK_COUNT).index)
    stocks = []
    for symbol, value in turnover.nlargest(RANK_COUNT).items():
        row, now, before = info.loc[symbol], close.iloc[at][symbol], close.iloc[at - 1][symbol]
        stocks.append({"code": row["code"], "name": row["name"] or row["code"],
                       "sector": "" if pd.isna(row["sector"]) else row["sector"], "turnover": round(float(value)),
                       "change": round(float((now / before - 1) * 100), 1) if before and not pd.isna(before) else None,
                       "new": bool(before_top) and symbol not in before_top})  # 前の日の値が無いときは付けない
    return {"date": f"{close.index[at]:%Y/%m/%d}", "stocks": stocks}


def _crosses(info, daily, market):
    """全銘柄の、日足でのいちばん新しい抜け {コード: {"d": [向き（上抜けが1）, 何本前か]}}。持ち株と注目のカードの札に使う。

    取引中の日は終値がまだ動くので、取引が終わった直近の日までで見る
    """
    close = daily["close"]
    done = len(close) if _day_done(close.index[-1], market) else len(close) - 1
    short, mid, _ = cross.moving_averages(close, FRAMES["d"]["ma"])
    return {info.at[symbol, "code"]: {"d": list(last)}
            for symbol, last in cross.last_cross(short, mid, done).items() if symbol in info.index}


def _charts(frame, bars, symbols):
    """銘柄ごとのファイルに入れる、1つの足の種類のチャート。{銘柄: {c, p, o, h, l, v}}。

    c はチャートに描く終値、p はそれより前の終値（移動平均を描くのに使う）。
    o・h・l は終値からのずれを千分率で持つ（ファイルを軽くするため）:
    始値は終値から、高値は始値と終値の高い方から上へ、安値は低い方から下へ。v は出来高（有効数字4桁）
    """
    close = bars["close"]
    longest = max(FRAMES[frame]["ma"])
    tables = {key: bars[key].to_numpy(dtype=float) for key in ["open", "high", "low", "close", "volume"]}
    charts = {}
    for column, symbol in enumerate(close.columns):
        if symbol not in symbols:
            continue
        # 終値の無い日（休みの日。先物や原油は、土日も動くビットコインと同じ表なので土日が空く）は詰める。
        # 空けたままだとチャートに隙間ができ、移動平均も途切れる
        rows = np.flatnonzero(~np.isnan(tables["close"][:, column]))
        if not len(rows):
            continue
        shown, earlier = rows[-CHART_BARS:], rows[:-CHART_BARS][-longest:]
        o, h, low, c = (tables[key][shown, column] for key in ["open", "high", "low", "close"])
        with np.errstate(invalid="ignore", divide="ignore"):
            charts[symbol] = {
                "c": [_round(v) for v in c],
                "p": [_round(v) for v in tables["close"][earlier, column]],
                "o": _permille(o / c - 1),
                "h": _permille(h / np.maximum(o, c) - 1),
                "l": _permille(1 - low / np.minimum(o, c)),
                "v": [_round(v) for v in tables["volume"][shown, column]],
            }
    return charts


def _write_stock(folder, code, data):
    (folder / f"{code}.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _stock_files(info, frames, folder, extra=None):
    """持ち株と注目のカード用に、株価を取った全銘柄のチャートを、銘柄ごとのファイル（コード.json）に書き出す。

    どの銘柄が登録されるかはページを作る側では分からない。全銘柄ぶんをページに埋め込むと重いので、
    ファイルを分けて、ページが要る銘柄だけ読みに行く。frames は {足の種類: ローソク足の表}。
    ファイルの中身は {name, sector, 足の種類: _charts の1銘柄ぶん}。
    """
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.json"):  # 上場をやめた銘柄のファイルを残さない
        old.unlink()
    stocks = {}
    symbols = set(info.index)
    for source in [frames, extra or {}]:  # extra は株とは別に取った為替などの足（同じ形）
        for frame, bars in source.items():
            for symbol, chart in _charts(frame, bars, symbols).items():
                stocks.setdefault(symbol, {})[frame] = chart
    names = {}
    for symbol, charts in stocks.items():
        row = info.loc[symbol]
        names[row["code"]] = row["name"] or row["code"]
        _write_stock(folder, row["code"],
                     {"name": row["name"] or row["code"], "sector": "" if pd.isna(row["sector"]) else row["sector"], **charts})
    # ページの銘柄検索窓が使う、チャートのある全銘柄の {コード: 名前}（検索窓を使ったときだけ読む）
    (folder / "_names.json").write_text(json.dumps(names, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(stocks)


def _prices(info, daily):
    """注目の銘柄の「☆を付けてからの値動き」用の、全銘柄の今の株価。

    株価を取っていない銘柄（時価総額が下限を割った銘柄など）も、スクリーナーの株価で埋まる。
    ページは、持ち株に足すコードがあるかどうかも、この表で確かめる
    """
    close = daily["close"].iloc[-1].reindex(info.index).fillna(info["price"]).dropna()
    return {info.at[symbol, "code"]: round(float(value), 2) for symbol, value in close.items()}


def _quotes(market, daily):
    """指標タブの、指数と指標の {コード: [今の値, 前の日の値]}（前日比に使う）"""
    out = {}
    for code, (symbol, _, _) in INDEXES[market].items():
        if symbol in daily["close"].columns:
            close = daily["close"][symbol].dropna()
            if len(close) >= 2:
                out[code] = [float(f"{close.iloc[-1]:.6g}"), float(f"{close.iloc[-2]:.6g}")]
    return out


def _build(market, log, site):
    """1つの市場の株価を取り直して、ページに載せるデータを作る。銘柄ごとのチャートのファイルは site の下に書き出す"""
    info = _with_indexes(market, INFO[market](log))
    wide = info.index[(info["market_cap"] >= HOLD_MIN_MARKET_CAP[market]) & info["price"].notna()].tolist()
    # 指数は時価総額も株価も無いので、決め打ちで入れる。為替・先物・暗号資産は土日や祝日にも足があり、
    # 株と同じ表に入れると株の空の日ができてしまうので、別に取る（extra）
    indexes = [symbol for symbol, _, _ in INDEXES[market].values() if symbol != GROWTH]
    off_hours = [symbol for symbol in indexes if "=" in symbol or symbol.endswith("-USD")]
    wide += [symbol for symbol in indexes if symbol not in off_hours]
    log(f"{market}: 株価を取るのは {len(wide):,} 銘柄。日足を取得中...")
    daily = prices.fetch_bars(wide, "1d", "2y", "日足", log)  # ☆を付けてからの値動きにも使うので2年取る
    _fill_live_close(daily, info["price"])
    _fill_index_bar(daily, [symbol for symbol in indexes if symbol not in off_hours], log)
    if market == "jp":
        _fill_growth(daily, site / GROWTH_FILE, log)
    extra_daily = None
    if off_hours:
        try:
            extra_daily = prices.fetch_bars(off_hours, "1d", "2y", "為替など", log)
            _fill_open(extra_daily)
        except Exception as error:  # 取れなくても、株のほうは作る
            log(f"{market}: 為替などが取れませんでした（{error}）")
    count = _stock_files(info, {"d": daily}, site / STOCK_DIR / market, {"d": extra_daily} if extra_daily else None)
    log(f"{market}: 銘柄ごとのチャートのファイルを {count:,} 個書き出しました")
    _write_trend(info, daily, site / STOCK_DIR / market, market, log)
    # cross は持ち株と注目のカードの札、prices は今の株価（☆を付けてからの値動きと、持ち株に足すコードの確かめに使う）
    # built は株価を取り直した時刻。ページは銘柄ごとのファイルをこの値つきで読み、前に読んだ古いファイルを使い回さない
    quotes = {**_quotes(market, daily), **(_quotes(market, extra_daily) if extra_daily else {})}
    result = {"cross": {**_crosses(info, daily, market), **(_crosses(info, extra_daily, market) if extra_daily else {})},
              # 為替などと、今日の値が取れなかった指数の値は、quotes のもの
              "prices": {**{code: round(q[0], 4) for code, q in quotes.items()}, **_prices(info, daily)},
              "quotes": quotes,
              "built": pd.Timestamp.now(tz="UTC").strftime("%Y%m%d%H%M")}
    if market == "jp":
        # 日本株の業績タブ（株探の決算速報で、好決算と、良くなった決算（改善）のあと株価が上がった銘柄）
        earn = earnings.build(info, {"d": daily}, log)
    else:
        # 米国株の業績タブ（Yahoo Finance の決算の予定表で、1株利益が予想を大きく上回った銘柄）。読めなくても止めない
        try:
            earn = earnings.build_us(info, daily["close"], log)
        except Exception as error:
            log(f"米国株の決算が読めませんでした（{error}）。業績タブの米国株は、公開中のページのものを残します")
            earn = _published_us_earn(log)
    result["earn"] = _mark_since(_liquid(earn, market, info, daily, log), market, info, daily["close"], log)
    _mark_next(result["earn"], market, log)
    result["rank"] = _rank(info, daily, market)
    return result


def _guess_since(item, market, info, close):
    """入った日の記録が無い銘柄の、一覧に入った日の見当。今日からさかのぼって、毎日の終値で
    「発表から +MIN_MOVE% 以上、かつ相場全体より +MIN_MOVE% 以上」が続いていた最初の日。分からなければ空"""
    at = item.get("at")
    symbols = {info.at[sym, "code"]: sym for sym in info.index} if market == "us" else {}
    symbol = f"{item['code']}.T" if market == "jp" else symbols.get(item["code"])
    index = earnings.MARKET_INDEX[market]
    if not at or symbol not in close.columns or index not in close.columns:
        return ""
    when = pd.Timestamp(at)
    move = ((lambda c: earnings.move_since(at, c)) if market == "jp"
            else (lambda c: earnings.us_move_since(when, item.get("timing"), c)))
    start = ""
    for day in reversed(close.index[close.index >= pd.Timestamp(when.date())]):
        m, e = move(close[symbol][:day]), move(close[index][:day])
        if m is None or m < earnings.MIN_MOVE or (e is not None and m - e < earnings.MIN_MOVE):
            break
        start = f"{day:%Y-%m-%d}"
    return start


def _mark_since(earn, market, info, close, log):
    """業績タブの銘柄に、一覧に入った日（since。日付の文字列）を付ける。ページが「新」と「11/20から」を出すのに使う。

    公開中のページの同じ一覧（好決算・改善）にもう入っていた銘柄は、そのときの日付を引き継ぐ。新しく入った銘柄は今日。
    前の形のページ（since が無い）に入っていた銘柄は、株価から入った日の見当を付ける（_guess_since）
    """
    today = f"{pd.Timestamp.now(MARKET_CLOSE[market][0]):%Y-%m-%d}"
    try:
        before = json.loads(published.payload())[market]["earn"]
    except Exception as error:
        log(f"  公開中のページの業績タブが読めないので、入った日は今日にします（{error}）")
        before = {}
    out = dict(earn)
    for key in ("stocks", "improve"):
        known = {s["code"]: s.get("since", "") for s in before.get(key, [])}
        out[key] = [{**s, "since": (known[s["code"]] or _guess_since(s, market, info, close)) if s["code"] in known else today}
                    for s in earn.get(key, [])]
    return out


TREND_DAYS = 260  # ★注目の「全体・業種と比べる」に使う日数（約1年）


def _write_trend(info, daily, folder, market, log):
    """★注目のカードで、☆を付けてからの値動きを全体（指数）・同じ業種と比べるための日々の値（_trend.json）。

    業種の値は、売買代金が TREND_MIN_TURNOVER 以上の銘柄の、その日の騰落率の平均を積み上げたもの（どの銘柄も同じ重さ）。
    1日で±50%を超える動きはデータの誤りかもしれないので数えない。{dates, index, sectors: {業種: [値]}}
    """
    close = daily["close"].iloc[-TREND_DAYS:]
    turnover = (daily["close"] * daily["volume"]).iloc[-TURNOVER_DAYS:].median()
    with np.errstate(invalid="ignore", divide="ignore"):
        rets = close.pct_change(fill_method=None)
    rets = rets.where(rets.abs() < 0.5)
    index_symbol = next(iter(INDEXES[market].values()))[0]
    out = {"dates": [d.strftime("%Y-%m-%d") for d in close.index],
           "index": [_round(v) for v in close[index_symbol].ffill()] if index_symbol in close.columns else [],
           "sectors": {}}
    liquid = info[(info.index.isin(turnover[turnover >= TREND_MIN_TURNOVER[market]].index)) & ~info.index.isin(INDEX_SYMBOLS)]
    for sector, members in liquid.groupby("sector").groups.items():
        cols = [c for c in members if c in rets.columns]
        if len(cols) < 3:
            continue
        level = (1 + rets[cols].mean(axis=1).fillna(0)).cumprod() * 100
        out["sectors"][sector] = [_round(v) for v in level]
    (folder / "_trend.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"{market}: 業種ごとの値動き {len(out['sectors'])} 業種（★注目の比べる用）")


def _liquid(earn, market, info, daily, log):
    """業績タブの銘柄を、1日の売買代金（直近 TURNOVER_DAYS 日の中央値）が MIN_TURNOVER 以上の銘柄だけにし、
    売買代金の大きい順に並べる（大型株・よく売買される銘柄が上に来る）"""
    limit = MIN_TURNOVER[market]
    turnover = (daily["close"] * daily["volume"]).iloc[-TURNOVER_DAYS:].median().dropna()
    by_code = {info.at[symbol, "code"]: value for symbol, value in turnover.items() if symbol in info.index}
    keep = lambda items: sorted((s for s in items if by_code.get(s["code"], 0) >= limit),
                                key=lambda s: by_code[s["code"]], reverse=True)
    out = {**earn, "stocks": keep(earn.get("stocks", [])), "improve": keep(earn.get("improve", [])), "min_turnover": limit}
    log(f"{market}: 売買代金で絞った業績タブ: 好決算 {len(earn.get('stocks', []))} → {len(out['stocks'])} 銘柄、"
        f"改善 {len(earn.get('improve', []))} → {len(out['improve'])} 銘柄（1日 {limit:,.0f} 以上）")
    return out


def _mark_next(earn, market, log):
    """業績タブの銘柄に、次の決算の手がかり（earn。形は news.next_earnings）を付ける。
    見出しは上方修正や増配のこともあり、発表の日からは次の決算が分からないので、持ち株・注目と同じやり方で1銘柄ずつ調べる"""
    try:
        before = json.loads(published.payload())[market]["earn"]
        known = {s["code"]: s.get("earn") for s in before.get("stocks", []) + before.get("improve", [])}
    except Exception:
        known = {}
    rows, found = earn["stocks"] + earn["improve"], 0
    for row in rows:
        row["earn"] = news.next_earnings(market, row["code"], known.get(row["code"]), log)
        found += bool(row["earn"].get("next") or row["earn"].get("about"))
        time.sleep(0.5)
    log(f"{market}: 次の決算の日が分かった銘柄 {found} / {len(rows)}")


def _published_us_earn(log):
    """米国株の決算が読めなかったときの代わり。公開中のページの業績タブ（米国株）を、今の決まりで絞り直して使う"""
    empty = {"days": earnings.DAYS, "stocks": [], "improve": []}
    try:
        earn = json.loads(published.payload())["us"]["earn"]
    except Exception as error:
        log(f"  公開中のページの米国株の業績も使えません（{error}）。空にします")
        return empty
    keep = lambda items: [s for s in items if s.get("move") is not None and s["move"] >= earnings.MIN_MOVE
                          and s.get("excess", s["move"]) >= earnings.MIN_MOVE]
    return {"days": earn.get("days", earnings.DAYS), "stocks": keep(earn.get("stocks", [])), "improve": keep(earn.get("improve", []))}


def _published(log):
    """公開中のページのデータ。取れない・形が古いときは空（その市場は取り直すことになる）。

    前の形のページにあった、抜けの一覧（frames）と一覧の銘柄（top）は、もう使わないので捨てる
    """
    try:
        data = json.loads(published.payload())
        return {market: {k: v for k, v in value.items() if k not in ("frames", "top")}
                for market, value in data.items() if "cross" in value and "prices" in value}
    except Exception as error:
        log(f"公開中のページのデータは使えません（{error}）")
        return {}


def main():
    parser = argparse.ArgumentParser(description="日米の業績と、持ち株・注目のページを作る")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT, help="書き出す HTML のパス")
    parser.add_argument("--markets", choices=["both", "jp", "us"], default="both",
                        help="株価を取り直す市場。片方だけのとき、もう片方は公開中のページのデータを使う")
    args = parser.parse_args()
    out = args.out
    published.LOCAL_PAGE = out  # 公開中のページは、gh-pages から取ってきたファイルから読む（URL は古いことがある）

    # 朝は米国市場、夕方は東証が閉じた後に動かすので、動いていない方の市場は取り直さない
    keep = _published(print) if args.markets != "both" else {}
    data = {}
    for market in ["jp", "us"]:
        if args.markets in ("both", market) or market not in keep:
            data[market] = _build(market, print, out.parent)
        else:
            print(f"{market}: 公開中のページのデータを使います")
            data[market] = keep[market]
    for market in data:
        data[market].pop("shared", None)  # 持ち株と注目はクラウド（Firebase）だけに置く。前の作りでページに入れていた一覧は捨てる
    # JSON を <script> に埋め込むので、"</" で script が閉じないようにする
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    out.parent.mkdir(parents=True, exist_ok=True)
    page.write(out, payload)
    for market, label in [("jp", "日本株"), ("us", "米国株")]:
        earn = data[market].get("earn") or {}
        print(f"{label}: 好決算 {len(earn.get('stocks', []))} 銘柄、改善 {len(earn.get('improve', []))} 銘柄")
    print(f"{out} を作りました（{out.stat().st_size / 1024:.0f} KB）")


if __name__ == "__main__":
    main()
