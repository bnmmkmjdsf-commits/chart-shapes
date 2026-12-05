"""ページ（index.html）をテンプレートから書き出す。標準ライブラリだけで動く。

株価を取り直したとき（gallery.py）も、見た目だけ作り直すとき（retemplate.py）も、ここで書き出す。
書き出すたびに版（作った時刻）を変え、同じ値を index.html の BUILD と version.json に入れる。
ページは version.json を時々読み、自分より新しい版があれば読み直す（iPhone の Safari などは、前に開いたページを読み直さずに出し続けるため）。
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import watch

TEMPLATE = Path(__file__).with_name("gallery_template.html")


def write(out, payload):
    """payload（ページに埋め込む DATA の JSON 文字）でページを書き出し、同じフォルダに version.json を置く"""
    build = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    html = (TEMPLATE.read_text(encoding="utf-8")
            .replace("__DATA__", payload)
            .replace("__FIREBASE_CONFIG__", watch.firebase_config())
            .replace("__BUILD__", build))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    (out.parent / "version.json").write_text(json.dumps({"build": build}), encoding="utf-8")
    return build
