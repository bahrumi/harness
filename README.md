# Harness

Agente de código local, no estilo do Claude Code, que roda modelos abertos **no seu computador**. Ele roda comandos
no terminal, lê, cria e edita arquivos, busca no código, vê imagens, tira print da tela e de páginas web, pesquisa
na internet e trabalha em loop até terminar a tarefa. Tudo acontece numa interface web local.

Não precisa instalar mais nada: o harness detecta a sua máquina (GPU, memória de vídeo, RAM), recomenda o melhor
modelo que roda bem nela, instala o [llama.cpp](https://github.com/ggml-org/llama.cpp) e baixa o modelo. Quem já usa
o **Ollama** ou outro servidor pode continuar usando.

O núcleo usa só a biblioteca padrão do Python. As dependências opcionais servem para o print da tela e o
navegador.

## Começo rápido

1. Clone e rode:

   ```bash
   git clone https://github.com/neverevis/harness
   cd harness
   ./run.sh
   ```

   No **Windows**, dê dois cliques em `run.bat`. No **macOS**, `./run.sh` ou dois cliques em `run.command`.

2. A tela **Modelos** abre sozinha, mostrando a sua máquina e os modelos em ordem: o recomendado no topo.
   Clique em **Instalar e usar**. O harness baixa o llama.cpp certo para o seu sistema (CUDA na NVIDIA, Vulkan na
   AMD/Intel, Metal no Mac) e o modelo, e o carrega quando você mandar a primeira mensagem.

Na primeira vez o script cria um ambiente Python em `.venv` e instala o `mss` e o `Pillow`. Depois ele abre
<http://127.0.0.1:8765> no navegador.

Para ativar o `browser_screenshot` (abrir páginas num Chromium invisível, ver o resultado e os erros do console),
rode uma vez:

```bash
HARNESS_BROWSER=1 ./run.sh
```

No Windows: `set HARNESS_BROWSER=1` e depois `run.bat`.

## Interface

- **Conversas** na barra lateral. Cada uma tem sua **pasta de trabalho** (o 📁 no topo; clique para trocar). O
  histórico fica salvo em `data/sessions/` e sobrevive a reinícios. Dá para recarregar a página no meio de uma
  tarefa: ela continua rodando no servidor e a tela se reconecta.
- **Modelo** e **modo** no topo. A troca de modo vale na hora, até no meio de uma tarefa.
- **Imagens**: cole (Ctrl+V), arraste ou use o 📎.
- Cada ferramenta aparece como um cartão com os argumentos, a saída ao vivo (comandos), o diff (edições) e as
  imagens (prints).
- **Pedidos de aprovação** aparecem no próprio cartão: *Permitir*, *Sempre permitir nesta conversa*, *Negar*, ou
  escrever ao agente o que fazer em vez disso.
- **Lista de tarefas** do agente acima da caixa de texto, **uso do contexto** e velocidade em tokens/s.
- **Parar** interrompe na hora: a geração e o comando em execução. **Editar** uma mensagem sua refaz a conversa a
  partir dela.
- Se a aba não estiver visível, uma notificação avisa quando o agente termina ou precisa de aprovação.

## Modos

| Modo | Ler e buscar | Editar arquivos | Rodar comandos | Internet |
| --- | --- | --- | --- | --- |
| **Leitura** | sozinho | não pode | não pode | sozinho |
| **Perguntar** | sozinho | pergunta | pergunta | pergunta |
| **Auto-editar** | sozinho | sozinho (dentro da pasta) | pergunta | sozinho |
| **Automático** | sozinho | sozinho | sozinho | sozinho |

Em **qualquer** modo, comandos que parecem perigosos pedem confirmação: `rm -rf /`, `sudo`, `mkfs`, `dd` em disco,
`git push --force`, `git reset --hard`, `curl … | sh`, desligar a máquina e outros (veja `DANGEROUS` em
`harness/tools.py`). Isso é uma rede de segurança, não um sandbox: no modo Automático o agente pode fazer o que
o seu usuário pode fazer. Use numa pasta de projeto e com git.

## Ferramentas

| Ferramenta | O que faz |
| --- | --- |
| `bash` | Roda um comando (bash no Linux/macOS, PowerShell no Windows), com saída ao vivo e tempo limite. `background=true` para servidores e watchers. |
| `process_output` / `process_kill` / `process_list` | Ler o log, parar e listar os processos em segundo plano. |
| `read_file` | Lê com números de linha (`offset`/`limit`). Em imagens, mostra a imagem ao modelo. |
| `write_file` / `edit_file` | Cria/reescreve; troca um trecho exato (com diff na interface). Lida com arquivos CRLF. |
| `list_dir` / `glob` / `grep` | Árvore de pastas, busca por nome, busca por conteúdo (usa `ripgrep` se houver). Ignoram `.git`, `node_modules`, etc. |
| `view_image` | Mostra ao modelo uma imagem do disco ou de uma URL. |
| `screenshot` | Print da tela inteira (`mss`; sem ele, `grim`/`gnome-screenshot`/`scrot`/`screencapture`/PowerShell). |
| `browser_screenshot` | Abre uma URL (ex.: `http://localhost:5173`) num Chromium invisível: print + mensagens e erros do console. |
| `web_search` / `web_fetch` | Busca na web (DuckDuckGo) e baixa o texto de uma página. |
| `todo_write` | Lista de tarefas do agente, mostrada na interface. |

As ferramentas de imagem só aparecem para modelos com `vision`, e as de internet somem quando a internet está
desligada nas Configurações.

### Quando o modelo para no meio

Modelos locais às vezes encerram a resposta no meio da tarefa. Pela regra do loop, uma resposta sem ferramentas
significa "terminei". O harness detecta as paradas suspeitas e pede para o modelo continuar:

- a resposta foi **cortada** (limite de tamanho) ou a **conexão com o Ollama caiu** no meio;
- a resposta veio **vazia**;
- o modelo **anunciou o próximo passo** ("agora vou…", "let me…") e não chamou nenhuma ferramenta;
- a **lista de tarefas** ainda tem itens pendentes (só uma vez por pedido).

Cada continuação aparece na conversa ("↻ Harness: motivo"). Se o modelo terminar com uma
pergunta para você, o harness não insiste. O limite padrão é de 3 continuações seguidas sem nenhuma ferramenta, e
depois disso aparece um aviso para mandar "continue". Dá para mudar o limite em Configurações (0 desliga). Chamadas de
ferramenta escritas dentro do raciocínio também são reconhecidas.

### Foco no objetivo

Modelos locais se perdem com mais facilidade em tarefas longas. O harness acompanha o andamento de cada pedido e
intervém com uma nota curta (que repete o pedido e os itens pendentes) quando:

- **várias ferramentas falham em sequência** (3): pede para parar de repetir e mudar de abordagem;
- **muitos passos sem progresso** (10 passos sem alterar arquivo nem concluir item da lista): relembra o objetivo
  e, se o pedido era só uma pergunta, pede a resposta em vez de mais exploração;
- **faltam poucos passos** para o limite: pede para priorizar, verificar e resumir;
- **o modelo alterou código e quer encerrar sem rodar nada**: pede uma vez para testar (testes, build, o programa);
- **o limite de passos acaba**: faz uma última chamada, sem ferramentas, para o modelo escrever o que fez, como
  verificou e o que falta, em vez de parar no meio.

Quando o contexto enche e as mensagens antigas são cortadas ou resumidas, o **pedido atual continua fixado** no
contexto. Dá para desligar o foco e a verificação em Configurações → Ajudas para modelos pequenos.

### Memória do projeto (AGENTS.md)

O `AGENTS.md` da pasta de trabalho é a memória do agente nesse projeto. Ele vai no prompt de sistema a cada passo,
e o agente é instruído a **registrar lá** o que vale guardar: comandos de build e teste, estrutura, convenções,
decisões e preferências suas (diga "lembre que…"). O arquivo sobrevive ao resumo automático e a conversas novas.
Um `CLAUDE.md` também é lido.

## Conversas do harness antigo

Na primeira vez que sobe, o harness importa as conversas da versão anterior (`sessions/<id>/meta.json` +
`history.json`, na pasta do repositório) para `data/sessions/`. A pasta `sessions/` original não é alterada. Ao
iniciar, toda conversa que já passou do limite de resumo é **resumida em segundo plano**, uma de cada vez, assim
que o Ollama responder. Com isso dá para continuar um projeto cuja conversa tinha estourado o contexto: abra a
conversa e peça para continuar.

## Modelos locais

A tela **Modelos** (barra lateral, ou o nome do modelo na caixa de mensagem) mostra:

- **a sua máquina**, detectada sem instalar nada: GPU e memória de vídeo (`nvidia-smi` na NVIDIA, o registro do
  Windows ou o `/sys` do Linux na AMD/Intel, memória unificada no Mac), RAM e espaço em disco;
- **os modelos do catálogo** (`harness/catalog.py`), cada um com a velocidade estimada nesta máquina, quanto dele
  fica na GPU e uma nota de qualidade como agente. Os que rodam bem vêm primeiro, do melhor para o pior; os lentos e
  os que não cabem ficam no fim;
- botões para **baixar** (com retomada: se a internet cair, continua de onde parou), **usar** e **apagar**.

Os arquivos ficam em `data/models/` e o llama.cpp em `data/llamacpp/`. O harness inicia o `llama-server` sozinho
quando chega a primeira mensagem e o troca quando você muda de modelo ou de janela de contexto. A divisão entre
GPU e RAM fica com o `--fit` do próprio llama.cpp, que preenche a VRAM e manda o resto (primeiro os especialistas
dos modelos MoE) para a RAM. É isso que deixa uma GPU de 8-16 GB rodar um modelo MoE de 35B.

Em Configurações dá para apontar um `llama-server` próprio e passar opções extras (ex.: `--rpc` para usar GPUs de
outras máquinas). O catálogo e as notas refletem os modelos de novembro de 2026; edite `harness/catalog.py` quando
sair modelo melhor.

## Outros servidores de modelo (Ollama, LM Studio, vLLM)

Instalações de antes desta versão continuam no **Ollama**. Para mudar, use Configurações → Servidor do modelo.

Além do Ollama, o harness fala com qualquer servidor com API compatível com OpenAI (`/v1/chat/completions` com
tools): o `llama-server` do llama.cpp, LM Studio, vLLM, LocalAI, Jan. Em Configurações, escolha **Servidor do
modelo → Compatível com OpenAI** e informe a URL (ex.: `http://127.0.0.1:8080/v1`). Com o `llama-server` o harness
lê o contexto real (`-c`) e se o modelo tem visão; nos outros, ajuste a janela de contexto à mão.

```bash
llama-server -m modelo.gguf --jinja -c 32768 -ngl 99 --port 8080
```

O `--jinja` é necessário para as chamadas de ferramenta funcionarem.

### Juntar GPUs de mais de um computador

O Ollama não divide um modelo entre máquinas, mas o llama.cpp divide, com o backend **RPC**: cada computador
extra roda um `rpc-server` com a própria GPU (CUDA na NVIDIA, Vulkan na AMD) e o principal roda o `llama-server`
com `--rpc ip1:50052,ip2:50052`. As camadas do modelo são repartidas entre as GPUs, e o harness conversa com o
`llama-server` como acima.

```bash
# em cada máquina extra (llama.cpp compilado com -DGGML_RPC=ON e o backend da GPU)
rpc-server -H 0.0.0.0 -p 50052
```

```bash
# na máquina principal
llama-server -m modelo.gguf --jinja -c 32768 -ngl 99 --rpc 192.168.0.20:50052 --port 8080
```

Funciona bem numa **rede local cabeada**. Pela internet a latência de cada token derruba a velocidade. O
`rpc-server` **não tem senha nem criptografia**: nunca o deixe exposto na internet; entre casas, use uma VPN (ex.:
WireGuard/Tailscale).

## Configurações

Em ⚙ **Configurações** (salvas em `data/settings.json`):

- **Janela de contexto (`num_ctx`)**: o Ollama usa um contexto pequeno por padrão, e um agente precisa de muito.
  O padrão aqui é 32768. As Configurações mostram o **máximo que o modelo aguenta** (lido do Ollama), com um botão
  para usar esse valor. O harness nunca pede mais que o máximo. Mais contexto ocupa mais memória de vídeo.
- **Resumo automático**: quando a conversa passa de 75% do contexto (ajustável), o próprio modelo resume a parte
  antiga: pedidos, estado atual, arquivos, comandos, erros, decisões, pendências e o próximo passo. As mensagens
  recentes continuam inteiras. O histórico completo continua salvo e visível, com uma divisória mostrando o resumo.
  O botão **⇣ Compactar** no topo (ou digitar `/compact`) faz isso na hora. Com o agente trabalhando, ele compacta
  antes do próximo passo. Se mesmo assim não couber, o harness encurta
  as saídas antigas de ferramentas.
- **Raciocínio (thinking)**: liga o `think` dos modelos que suportam. O pensamento aparece recolhido na interface.
- **Imagens mantidas no contexto**: só as N mais recentes vão ao modelo (as outras viram um aviso), para não
  estourar o contexto. As imagens são reduzidas para o **lado máximo** antes de ir.
- Temperatura, máximo de passos, tempo limite dos comandos, `keep_alive`, internet e instruções extras para o
  prompt de sistema.

Variáveis de ambiente:

| Variável | Uso |
| --- | --- |
| `OLLAMA_HOST` | URL do Ollama na primeira execução (depois vale a das Configurações). |
| `HARNESS_PORT` / `HARNESS_HOST` | Porta/endereço da interface (ou `--port`, `--host`). |
| `HARNESS_DATA` | Pasta dos dados (padrão: `./data`). |
| `HARNESS_BROWSER=1` | Instala Playwright + Chromium na próxima execução do `run.sh`/`run.bat`. |
| `HARNESS_CHROMIUM` | Caminho de um Chromium já instalado, para o `browser_screenshot`. |

### Acessar de outro computador

Por padrão a interface só aceita conexões da própria máquina, e a API recusa pedidos vindos de outros sites. Para
abrir na rede, use `./run.sh --host 0.0.0.0`. **Não há senha**, e quem acessar pode mandar o agente rodar comandos
no seu computador. Faça isso só numa rede em que você confia.

## Estrutura

```
harness/
  __main__.py   ponto de entrada (python -m harness)
  server.py     HTTP + API JSON + eventos ao vivo (SSE)
  agent.py      loop do agente, contexto, aprovações, parada
  tools.py      ferramentas e regras de permissão
  ollama.py     cliente do /api/chat, /api/tags, /api/show
  openai_compat.py  cliente de servidores compatíveis com OpenAI (llama.cpp, LM Studio, vLLM)
  focus.py      foco no objetivo: lembretes, verificação antes de encerrar
  local.py      modo local: instala o llama.cpp, baixa modelos e roda o llama-server
  hardware.py   detecção de GPU, VRAM, RAM e sistema
  catalog.py    catálogo de modelos e a recomendação para a máquina
  sessions.py   conversas em disco + estado ao vivo
  prompt.py     prompt de sistema (ambiente + AGENTS.md)
  config.py     configurações
static/         interface (HTML/CSS/JS puro, sem build)
tests/          testes com um Ollama falso
```

Como o loop funciona: o histórico vai para o `/api/chat` com as ferramentas → o modelo responde em stream
(pensamento, texto, `tool_calls`) → cada chamada passa pela regra de permissão e roda → os resultados voltam como
mensagens `tool` (as imagens vão numa mensagem logo depois) → repete até o modelo responder sem ferramentas. Se
um modelo escrever a chamada como texto (`<tool_call>…</tool_call>` ou `<function=…>`) em vez de usar o campo
`tool_calls`, o harness reconhece também.

## Testes

```bash
python3 -m unittest discover -s tests -t .
```

Os testes sobem um Ollama falso (e um llama-server falso) e cobrem ferramentas, permissões, contexto, o loop completo pela API HTTP,
aprovações, a parada e o SSE.
