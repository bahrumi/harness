#!/usr/bin/env bash
# Sobe o harness: cria o ambiente Python na primeira vez e abre a interface no navegador.
# Uso: ./run.sh [--port 8765] [--host 127.0.0.1] [--no-browser]
set -e
cd "$(dirname "$0")"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then PY="$c"; break; fi
  done
fi
if [ -z "$PY" ]; then
  echo "Preciso do Python 3.9 ou mais novo. Instale e rode de novo." >&2
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "Criando ambiente Python em .venv (só na primeira vez)…"
  if ! "$PY" -m venv .venv 2>/dev/null; then
    rm -rf .venv
    echo "Aviso: não consegui criar o venv (no Debian/Ubuntu: sudo apt install python3-venv)."
    echo "Rodando sem as dependências opcionais (o print da tela usa ferramentas do sistema)."
    exec "$PY" -m harness "$@"
  fi
  .venv/bin/python -m pip install -q --upgrade pip >/dev/null 2>&1 || true
fi

# instala (ou atualiza) as dependências quando o requirements.txt muda
if ! cmp -s requirements.txt .venv/requirements.installed; then
  if .venv/bin/python -m pip install -q -r requirements.txt; then
    cp requirements.txt .venv/requirements.installed
  else
    echo "Aviso: dependências opcionais não instaladas; o harness funciona sem elas."
  fi
fi

if [ "${HARNESS_BROWSER:-0}" = "1" ] && ! .venv/bin/python -c 'import playwright' 2>/dev/null; then
  echo "Instalando Playwright + Chromium (browser_screenshot)…"
  .venv/bin/python -m pip install -q playwright && .venv/bin/python -m playwright install chromium
fi

exec .venv/bin/python -m harness "$@"
