# Harness

Chat local simples para conversar com um modelo rodando no Ollama.

## Uso

```bash
ollama pull qwen3:8b
python3 server.py            # abre em http://127.0.0.1:8000
```

Variáveis opcionais: `OLLAMA_URL` (padrão `http://localhost:11434`), `MODEL` (padrão `qwen3:8b`), `HOST`, `PORT`.

Sem dependências além do Python 3.8+. O histórico da conversa fica no `localStorage` do navegador e é reenviado ao modelo a cada mensagem; "Nova conversa" apaga tudo.
