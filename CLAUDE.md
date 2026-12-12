# PEREGRAPH の決まり

## カードの基本形（どのタブも同じ形にする）

上から順に:

1. **上（数字）**: ☆（持ち株タブは ×）・銘柄名・札（新・逆行高など）
   → コード・値段・業種
   → そのタブの数字の行（例: 「決算の発表から +7.9%（相場より +16.6%）・次の決算 2月ごろ」「今日の記事 3本（いつもは1日 1本）」「12/1 に☆を付けてから +6.1%」「前日比 +0.9%」「次の決算 2/3」）
2. **真ん中（チャート）**: 週足のローソク足と 13・26・52 週線、その下に出来高
3. **下（記事）**: 記事の見出し（押すと記事が開く）と、その下に小さく出どころ・いつ。多いときは3本まで出し、残りは「あと○本」で開く

- 新しいタブや新しい情報も、この形に合わせる（数字はチャートの上、記事はチャートの下）
- 同じ話題の記事は1本だけにする
- カードを押したときは株探を開く（株探に無い指標だけ Yahoo Finance）
- 作りは `screener/gallery_template.html` の `card()`（持ち株・注目などは `ownCard()` から呼ぶ）

## 進め方

- main に直接コミット・push してよい（プルリクエストは作らない）。変えたことは短く報告する
- `screener/gallery_template.html` だけを変えたときは、`update.yml` を `reuse_data=true` で動かしてページを作り直す
  （`gh api -X POST repos/bnmmkmjdsf-commits/chart-shapes/actions/workflows/update.yml/dispatches -f ref=main -f 'inputs[reuse_data]=true'`）
- ページに持たせるデータを変えたときは、`update.yml` を普通に動かす（片方の市場だけなら `inputs[markets]=jp` か `us`）
- `news.yml` を短い間に何度も動かさない（Google ニュースに読めなくされる）
