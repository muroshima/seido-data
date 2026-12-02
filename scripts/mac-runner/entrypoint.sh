#!/bin/sh
# JIT 設定は環境変数で受け取り、ジョブに引き継がないよう消してから runner を起動する
set -eu
jit=$JIT_CONFIG
unset JIT_CONFIG
exec ./run.sh --jitconfig "$jit"
