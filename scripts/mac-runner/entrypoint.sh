#!/bin/sh
# JIT 設定は環境変数で受け取り、ジョブの環境変数には残さない（runner の引数としては、同じ
# ユーザーのジョブから読める。1 ジョブ限りの登録なので、漏れても使い道は小さい）
set -eu
jit=$JIT_CONFIG
unset JIT_CONFIG
exec ./run.sh --jitconfig "$jit"
