"""公開中のページから、埋め込まれているデータ（JSON）を取り出す。標準ライブラリだけで動く"""
import re
import urllib.request

PAGE_URL = "https://bnmmkmjdsf-commits.github.io/chart-shapes/"
# gh-pages から取ってきた index.html の場所（ページを作る処理が最初に入れる）。あれば URL の代わりにこれを読む
LOCAL_PAGE = None


def payload(path=None):
    """テンプレートの「const DATA = __DATA__;」に入っている JSON を、文字列のまま返す。
    path を渡すとそのファイル（gh-pages から取ってきた index.html）から読む。公開ページの URL は、
    直前の更新がまだ配られていない古い中身を返すことがあるので、ファイルがあればそちらを使う"""
    path = path or LOCAL_PAGE
    if path is not None and path.exists():
        page = path.read_text(encoding="utf-8")
    else:
        with urllib.request.urlopen(PAGE_URL, timeout=60) as res:
            page = res.read().decode("utf-8")
    return re.search(r"const DATA = (.*?);\nconst STEP", page, re.S).group(1)
