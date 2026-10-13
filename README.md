# Harness

Agente local com tools, usando um modelo rodando no Ollama (API nativa `/api/chat`).

## Uso

```bash
ollama pull qwen3:8b
python3 server.py            # abre em http://127.0.0.1:8000
```

Sem dependências além do Python 3.8+.

## Como funciona

- `server.py` serve a UI e expõe `/api/chat` (stream de eventos SSE) e `/api/approve`.
- `agent.py` tem o loop: chama o modelo → executa as tools pedidas → devolve os resultados → repete até o modelo responder sem tools (máx. 15 passos).
- O histórico (incluindo chamadas e resultados de tools) fica no `localStorage` do navegador e é reenviado a cada mensagem. O raciocínio (`<think>`) não entra no contexto.

## Tools

| tool | o que faz | confirmação |
|---|---|---|
| `list_dir` | lista uma pasta do workspace | não |
| `read_file` | lê um arquivo do workspace | não |
| `write_file` | cria/sobrescreve um arquivo no workspace | não |
| `run_command` | roda um comando de shell (timeout 60s) | **sim**, botão Permitir/Negar na UI |

As tools de arquivo ficam restritas ao workspace (`./workspace`). **`run_command` não é um sandbox:** o comando roda com as suas permissões e só começa no workspace. Por isso a confirmação vem ligada; só use `AUTO_APPROVE=1` dentro de um container/VM.

## Configuração (variáveis de ambiente)

`OLLAMA_URL` (`http://localhost:11434`), `MODEL` (`qwen3:8b`), `NUM_CTX` (`12288`), `THINK` (`1`; `0` desliga o raciocínio), `WORKSPACE` (`./workspace`), `AUTO_APPROVE` (`0`), `HOST`, `PORT`.

`NUM_CTX` importa: o padrão do Ollama é 4096 tokens, pouco para loops de agente. Em 8 GB de VRAM, 12288 com o Qwen3 8B Q4 cabe por pouco; reduza se o Ollama começar a usar a CPU.
