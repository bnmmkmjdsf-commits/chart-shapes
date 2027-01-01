#!/bin/bash
# 更新を始めて、終わるまで待ち、結果を1行で出す。Claude の定期タスク（RIDGELINE 定時更新）が使う。
#   scripts/update_and_wait.sh jp | us | news | page
# jp・us は株価の取り直し、news はニュース、page は公開中のデータでページだけ作り直す（見た目を変えたとき）。
# ニュースは短い間に何度も動かすと Google に読めなくされるので、動いている途中か、20分以内に動いていれば見送る。
R=repos/bnmmkmjdsf-commits/chart-shapes
case "$1" in
  jp)   NAME=日本株の更新; W=update.yml; IN=(-f 'inputs[markets]=jp') ;;
  us)   NAME=米国株の更新; W=update.yml; IN=(-f 'inputs[markets]=us') ;;
  news) NAME=ニュースの更新; W=news.yml; IN=() ;;
  page) NAME=ページの作り直し; W=update.yml; IN=(-f 'inputs[reuse_data]=true') ;;
  *) echo "使い方: update_and_wait.sh jp | us | news | page"; exit 2 ;;
esac
clock() { TZ=Asia/Tokyo date -d "$1" +%-H:%M; }

if [ "$1" = news ]; then
  read -r status conclusion started < <(gh api "$R/actions/workflows/$W/runs?per_page=1" --jq '.workflow_runs[0] | "\(.status) \(.conclusion // "-") \(.run_started_at)"')
  if [ -n "$started" ]; then
    ago=$(( ($(date +%s) - $(date -d "$started" +%s)) / 60 ))
    [ "$status" != completed ] && { echo "$NAME、いま動いている途中なので見送りました（$(clock "$started") に開始）"; exit 0; }
    [ "$conclusion" = success ] && [ "$ago" -lt 20 ] && { echo "$NAME、直前に済んでいるので見送りました（$(clock "$started")）"; exit 0; }
  fi
fi

since=$(date -u -d '10 seconds ago' +%FT%TZ)
sent=
for _ in 1 2 3; do gh api -X POST "$R/actions/workflows/$W/dispatches" -f ref=main "${IN[@]}" >/dev/null && { sent=1; break; }; sleep 30; done
[ -z "$sent" ] && { echo "$NAME、始められませんでした（GitHub につながりません）"; exit 1; }

id=
for _ in $(seq 12); do
  sleep 5
  id=$(gh api "$R/actions/workflows/$W/runs?event=workflow_dispatch&per_page=5" --jq "[.workflow_runs[] | select(.created_at >= \"$since\")][-1].id // empty")
  [ -n "$id" ] && break
done
[ -z "$id" ] && { echo "$NAME、動き始めませんでした"; exit 1; }

# 8分ほど待つ（ふだんはニュースが3分、株価が5分前後）
state=
for _ in $(seq 24); do
  now=$(gh api "$R/actions/runs/$id" --jq '"\(.status) \(.conclusion // "-") \(.updated_at)"') && state=$now
  [[ $state == completed* ]] && break
  sleep 20
done
read -r status conclusion ended <<<"$state"
if [ -z "$status" ]; then
  echo "$NAME、結果を確かめられませんでした（GitHub につながりません。番号 $id）"; exit 1
elif [ "$status" != completed ]; then
  echo "$NAME、いつもより時間がかかっています（$(clock "$since") に開始）。GitHub で動き続けているので、このままで大丈夫です"
elif [ "$conclusion" = success ]; then
  echo "$NAME、完了（$(clock "$ended")）"
else
  step=$(gh api "$R/actions/runs/$id/jobs" --jq '[.jobs[].steps[] | select(.conclusion == "failure") | .name][0] // "分かりません"')
  echo "$NAME、失敗しました（$(clock "$ended")。止まったところ: $step。番号 $id）"; exit 1
fi
