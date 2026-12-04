#!/bin/sh
# 通信の規則を入れてから、Ollama の中継を動かし続ける
set -eu
host=$(getent ahostsv4 host.docker.internal | awk 'NR==1{print $1}')
dns=$(awk '/^nameserver/{print $2; exit}' /etc/resolv.conf)

iptables -P OUTPUT ACCEPT
iptables -F OUTPUT
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
# 名前解決（Docker の DNS はプライベートのアドレスにある）
iptables -A OUTPUT -d "$dns" -p udp --dport 53 -j ACCEPT
iptables -A OUTPUT -d "$dns" -p tcp --dport 53 -j ACCEPT
# Mac の Ollama へは、この関所の中継（root）だけ
iptables -A OUTPUT -d "$host" -p tcp --dport 11435 -m owner --uid-owner 0 -j ACCEPT
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10 127.0.0.0/8 "$host/32"; do
  iptables -A OUTPUT -d "$net" -j REJECT
done
echo "通信の規則を入れた（Mac: $host、DNS: $dns）"
exec python3 /ollama_relay.py "$host:11435"
