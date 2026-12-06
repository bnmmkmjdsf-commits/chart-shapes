"""ページに埋め込む Firebase の設定（firebase.json）を読む。標準ライブラリだけで動く。

☆と持ち株は Firebase（Firestore）のクラウドの一覧1つだけに置く（どの端末も同じものを見る）。リポジトリには持たない。
"""
import json
from pathlib import Path

FIREBASE = Path(__file__).resolve().parent.parent / "firebase.json"


def firebase_config():
    """ページの Google ログインに使う Firebase の設定を、ページに埋め込む JSON の文字で返す。
    firebase.json が無ければ "null"（ログインのボタンを出さない）。この設定は秘密ではない（ページを開けば誰でも見える前提のもの）"""
    if not FIREBASE.exists():
        return "null"
    return json.dumps(json.loads(FIREBASE.read_text(encoding="utf-8")), ensure_ascii=False).replace("</", "<\\/")
