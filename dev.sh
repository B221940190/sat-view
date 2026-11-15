#!/bin/bash
# SatView — Mac дээр код бичиж, iPhone дээр HTTPS-ээр турших
# Ашиглах:  chmod +x dev.sh && ./dev.sh
# Гарч ирэх https://….trycloudflare.com хаягийг iPhone-ийн Safari дээр нээнэ.
cd "$(dirname "$0")" || exit 1
PORT=8000

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared олдсонгүй. Суулгах:  brew install cloudflared"
  exit 1
fi

python3 -m http.server "$PORT" --bind 127.0.0.1 >/dev/null 2>&1 &
SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT

echo "Локал:  http://localhost:$PORT"
echo "Доорх логт гарах  https://xxxx.trycloudflare.com  хаягийг iPhone дээр нээнэ үү."
echo "Код засаад iPhone дээр хуудсаа refresh хийхэд шинэчлэгдэнэ. Зогсоох: Ctrl+C"
echo
cloudflared tunnel --url "http://localhost:$PORT"
