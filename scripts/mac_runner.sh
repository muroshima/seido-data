#!/bin/zsh
# fill-mac を使い捨てのコンテナで 1 回だけ回す。kick.sh fill-mac から呼ぶ（#172・#202）。
# 1. Docker が止まっていれば起動する（終わったら止める）
# 2. Ollama を Mac の 127.0.0.1 で起動する。GPU を使うためコンテナの外で動かす
# 3. 関所のコンテナを起動する。LAN・Mac への通信を落とし、Ollama へは /api/chat と /api/version
#    だけを中継する（scripts/mac-runner/gate/）
# 4. 1 ジョブで消える runner の設定（JIT）を作り、関所とネットワークを共有するコンテナで
#    runner を起動する
# 5. fill-mac を起動し、コンテナが終わるのを待つ。その間は Mac を眠らせない
# コンテナには Mac のファイルも gh の認証も渡さない
set -u
REPO=${SEIDO_REPO:-muroshima/seido}
HERE=${0:A:h}
IMAGE=seido-mac-runner
NAME=seido-mac-runner
GATE=seido-mac-gate
OLLAMA=${SEIDO_OLLAMA_BIN:-/opt/homebrew/bin/ollama}
OLLAMA_ADDR=127.0.0.1:11435
LIMIT=$((3 * 3600))  # ジョブの上限（150 分）に余裕を足した待ち時間

started_docker=0
ollama_pid=
runner_id=
run_id=
cleanup() {
  docker rm -f $NAME $GATE >/dev/null 2>&1
  [[ -n $runner_id ]] && gh api -X DELETE repos/$REPO/actions/runners/$runner_id >/dev/null 2>&1
  # runner が先に消えると、起動した回が待ちのまま残り、次の回が「動いている回がある」で見送られる
  if [[ -n $run_id ]] && [[ $(gh run view $run_id -R $REPO --json status --jq .status 2>/dev/null) != completed ]]; then
    gh run cancel $run_id -R $REPO >/dev/null 2>&1 && echo "終わっていない回 $run_id を取り消した"
  fi
  [[ -n $ollama_pid ]] && kill $ollama_pid 2>/dev/null
  (( started_docker )) && osascript -e 'quit app "Docker"' >/dev/null 2>&1
}
trap cleanup EXIT
trap 'exit 1' INT TERM

if ! docker info >/dev/null 2>&1; then
  open -a Docker && started_docker=1
  for i in {1..60}; do docker info >/dev/null 2>&1 && break; sleep 3; done
  docker info >/dev/null 2>&1 || { echo "Docker が起動しない"; exit 1; }
fi
docker build -q -t $IMAGE $HERE/mac-runner >/dev/null || { echo "イメージを作れない"; exit 1; }
docker build -q -t $GATE $HERE/mac-runner/gate >/dev/null || { echo "関所のイメージを作れない"; exit 1; }
docker rm -f $NAME $GATE >/dev/null 2>&1  # 前の回が途中で落ちて残ったもの

if ! curl -sf http://$OLLAMA_ADDR/api/version >/dev/null; then
  OLLAMA_HOST=$OLLAMA_ADDR $OLLAMA serve >/dev/null 2>&1 &
  ollama_pid=$!
fi

docker run -d --name $GATE --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 $GATE >/dev/null || { echo "関所を起動できない"; exit 1; }
for i in {1..20}; do docker logs $GATE 2>&1 | grep -q "通信の規則を入れた" && break; sleep 1; done
docker logs $GATE 2>&1 | grep -q "通信の規則を入れた" || { echo "関所の規則が入らない"; docker logs $GATE; exit 1; }

jit=$(gh api -X POST repos/$REPO/actions/runners/generate-jitconfig \
  -f name="seido-mac-$(date +%Y%m%d%H%M)" -F runner_group_id=1 \
  -f 'labels[]=self-hosted' -f 'labels[]=seido-mac' -f work_folder=_work) || { echo "JIT を作れない"; exit 1; }
runner_id=$(print -r -- $jit | jq -r .runner.id)
# 値はコマンドラインに載せず、環境変数として渡す
JIT_CONFIG=$(print -r -- $jit | jq -r .encoded_jit_config) docker run -d --name $NAME \
  --network container:$GATE -e JIT_CONFIG --cap-drop ALL --security-opt no-new-privileges \
  --memory 4g --pids-limit 1024 $IMAGE >/dev/null || { echo "コンテナを起動できない"; exit 1; }
unset jit

url=$(gh workflow run fill-mac.yml -R $REPO 2>&1) || { echo "fill-mac を起動できない: $url"; exit 1; }
run_id=$(print -r -- $url | grep -oE 'runs/[0-9]+' | head -1 | cut -d/ -f2)
echo "fill-mac を起動した（コンテナ）: $url"
# 待つ間は Mac を眠らせない（眠ると朝に再開して、Mac を使う時間に GPU を使う）
caffeinate -i -w $$ &
start=$SECONDS
while [[ $(docker inspect -f '{{.State.Running}}' $NAME 2>/dev/null) == true ]]; do
  if (( SECONDS - start > LIMIT )); then
    echo "$LIMIT 秒で終わらないので止める"
    break
  fi
  sleep 30
done
echo "終了: $(docker inspect -f '{{.State.ExitCode}}' $NAME 2>/dev/null)"
