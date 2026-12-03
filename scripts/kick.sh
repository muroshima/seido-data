#!/bin/zsh
# seido の巡回（update）と取り出し（fill）を決まった時刻に起動する。launchd や cron から呼ぶ。
# GitHub の定期実行は数時間遅れたり飛ばされたりするため。runner は 1 台なので、積んでも後ろに並ぶ。
#   kick.sh update  12 時間以内に巡回が始まっていなければ起動する
#   kick.sh fill    fill か update が待ち・実行中なら何もしない。GPU が空いているかは fill 自身が見る
#   kick.sh fill-mac  21〜5 時台でなければ、または fill-mac が待ち・実行中なら何もしない。Mac から
#                     呼び、使い捨てのコンテナで runner を立てる（mac_runner.sh）。眠っていた Mac が
#                     朝に目覚めて起動がずれ込んでも、使う時間に回さない
# gh が認証済みであること
set -u
# launchd から呼ぶと PATH が短いので、Homebrew の gh と Docker を足す
export PATH=/opt/homebrew/bin:/usr/local/bin:$PATH
REPO=${SEIDO_REPO:-muroshima/seido}
echo "== $(date '+%F %T') $1"
case $1 in
  update)
    # 12 時間以内に始まった全件の実行のうち、update ジョブが実際に動いたもの（guard で見送った予備の
    # 定期実行と、取得元を指定した実行は数えない）
    recent=0
    for id in $(gh run list -R $REPO -w update.yml -L 10 --json databaseId,createdAt,conclusion,displayTitle \
      --jq '.[]|select(.conclusion!="cancelled")|select(.displayTitle=="update")|select((.createdAt|fromdateiso8601) > now-12*3600)|.databaseId'); do
      ran=$(gh run view $id -R $REPO --json jobs \
        --jq '[.jobs[]|select(.name=="update")|select(.conclusion!="skipped" and .conclusion!="cancelled")]|length')
      (( recent += ran ))
    done
    if (( recent > 0 )); then
      echo "12 時間以内に巡回が始まっているので見送る"
      exit 0
    fi
    ;;
  fill)
    busy=$(for w in fill.yml update.yml; do
      gh run list -R $REPO -w $w -L 5 --json status --jq '.[]|select(.status!="completed")|.status'
    done)
    if [[ -n $busy ]]; then
      echo "動いている回があるので見送る: $(echo $busy | tr '\n' ' ')"
      exit 0
    fi
    ;;
  fill-mac)
    hour=$(date +%H)
    if (( 10#$hour >= 6 && 10#$hour < 21 )); then
      echo "Mac を使う時間なので見送る"
      exit 0
    fi
    busy=$(gh run list -R $REPO -w fill-mac.yml -L 5 --json status \
      --jq '.[]|select(.status!="completed")|.status')
    if [[ -n $busy ]]; then
      echo "動いている回があるので見送る: $(echo $busy | tr '\n' ' ')"
      exit 0
    fi
    # 使い捨てのコンテナに runner を立ててから起動する（#172）
    exec ${0:A:h}/mac_runner.sh
    ;;
  *)
    echo "使い方: kick.sh update|fill|fill-mac" >&2
    exit 1
    ;;
esac
gh workflow run $1.yml -R $REPO && echo "$1 を起動した"
