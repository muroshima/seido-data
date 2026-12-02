#!/bin/zsh
# fill-mac を使い捨てのコンテナで 1 回だけ回す。kick.sh fill-mac から呼ぶ（#172）。
# 1. Docker が止まっていれば起動する（終わったら止める）
# 2. Ollama を Mac の 127.0.0.1 で起動する。GPU を使うためコンテナの外で動かす
# 3. 1 ジョブで消える runner の設定（JIT）を作り、コンテナで runner を起動する
# 4. fill-mac を起動し、コンテナが終わるのを待つ
# コンテナには Mac のファイルを渡さない。gh の認証も渡さない
set -u
REPO=${SEIDO_REPO:-muroshima/seido}
HERE=${0:A:h}
IMAGE=seido-mac-runner
NAME=seido-mac-runner
OLLAMA=${SEIDO_OLLAMA_BIN:-/opt/homebrew/bin/ollama}
OLLAMA_ADDR=127.0.0.1:11435
LIMIT=$((3 * 3600))  # ジョブの上限（150 分）に余裕を足した待ち時間

started_docker=0
ollama_pid=
runner_id=
cleanup() {
  docker rm -f $NAME >/dev/null 2>&1
  [[ -n $runner_id ]] && gh api -X DELETE repos/$REPO/actions/runners/$runner_id >/dev/null 2>&1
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

if ! curl -sf http://$OLLAMA_ADDR/api/version >/dev/null; then
  OLLAMA_HOST=$OLLAMA_ADDR $OLLAMA serve >/dev/null 2>&1 &
  ollama_pid=$!
fi

jit=$(gh api -X POST repos/$REPO/actions/runners/generate-jitconfig \
  -f name="seido-mac-$(date +%Y%m%d%H%M)" -F runner_group_id=1 \
  -f 'labels[]=self-hosted' -f 'labels[]=seido-mac' -f work_folder=_work) || { echo "JIT を作れない"; exit 1; }
runner_id=$(print -r -- $jit | jq -r .runner.id)
# 値はコマンドラインに載せず、環境変数として渡す
JIT_CONFIG=$(print -r -- $jit | jq -r .encoded_jit_config) docker run -d --name $NAME \
  -e JIT_CONFIG --cap-drop ALL --security-opt no-new-privileges \
  --memory 4g --pids-limit 1024 $IMAGE >/dev/null || { echo "コンテナを起動できない"; exit 1; }
unset jit

gh workflow run fill-mac.yml -R $REPO || { echo "fill-mac を起動できない"; exit 1; }
echo "fill-mac を起動した（コンテナ）"
start=$SECONDS
while [[ $(docker inspect -f '{{.State.Running}}' $NAME 2>/dev/null) == true ]]; do
  if (( SECONDS - start > LIMIT )); then
    echo "$LIMIT 秒で終わらないので止める"
    break
  fi
  sleep 30
done
echo "終了: $(docker inspect -f '{{.State.ExitCode}}' $NAME 2>/dev/null)"
