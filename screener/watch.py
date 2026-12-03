"""持ち株と注目の銘柄（watch.json）を読む。標準ライブラリだけで動く。

どの端末で開いても同じ銘柄が出るよう、持ち株と注目はブラウザではなく watch.json に持つ。
{"hold": {"jp": [コード, ...], "us": [...]}, "fav": {"jp": [{"code", "price", "from"}, ...], "us": [...]}}
注目の price と from は、☆を付けた日の株価と日付。
"""
import json
from pathlib import Path

WATCH = Path(__file__).resolve().parent.parent / "watch.json"


def shared(market):
    """ページに持たせる、その市場の持ち株と注目 {"hold": [コード, ...], "fav": [{"code", "price", "from"}, ...]}"""
    watch = json.loads(WATCH.read_text(encoding="utf-8"))
    return {"hold": watch["hold"].get(market, []), "fav": watch["fav"].get(market, [])}


FIREBASE = Path(__file__).resolve().parent.parent / "firebase.json"


def firebase_config():
    """ページの Google ログイン（☆と持ち株をどの端末でも同じにする）に使う Firebase の設定を、ページに埋め込む JSON の文字で返す。
    firebase.json が無ければ "null"（ログインのボタンを出さない）。この設定は秘密ではない（ページを開けば誰でも見える前提のもの）"""
    if not FIREBASE.exists():
        return "null"
    return json.dumps(json.loads(FIREBASE.read_text(encoding="utf-8")), ensure_ascii=False).replace("</", "<\\/")
