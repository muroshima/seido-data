# runner のコンテナとネットワークを共有する関所（#202）。runner は特権を持たないので、
# ここで入れた通信の規則を変えられない。
# - LAN・Mac（host.docker.internal）・リンクローカルへの通信を落とす。外のインターネットだけ通す
# - Mac の Ollama へは、ここの中継（uid 0）だけが /api/chat と /api/version を通す
FROM ubuntu:24.04@sha256:261d8cb462e9e7dba34577fd5e443220b1d9cc650157958bbab4523a5c5124e2

RUN apt-get update \
 && apt-get install -y --no-install-recommends iptables python3 \
 && rm -rf /var/lib/apt/lists/*

COPY --chmod=755 gate.sh /gate.sh
COPY ollama_relay.py /ollama_relay.py
ENTRYPOINT ["/gate.sh"]
