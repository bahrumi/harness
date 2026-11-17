# Harness

Agente local com tools, usando um modelo rodando no Ollama (API nativa `/api/chat`).

## Uso

```bash
ollama pull qwen3:8b
python3 server.py            # abre em http://127.0.0.1:8000
```

Sem dependências além do Python 3.8+.

Com um modelo que **vê imagens** e usa tools (ex.: `ollama pull qwen3.5:9b`), o agente passa a olhar as imagens antes de mostrá-las: veja [Visão](#visão-modelos-que-veem-imagens).

## Como funciona

- `server.py` serve a UI e expõe as sessões (`/api/sessions`, com o chat em stream de eventos SSE), o `/api/chat` sem estado e o `/api/approve`.
- `agent.py` tem o loop: chama o modelo → executa as tools pedidas → devolve os resultados → repete até o modelo responder sem tools (máx. 25 passos, uma tool por passo; no limite, uma última chamada sem tools escreve o resumo; veja [Robustez do loop](#robustez-do-loop)).
- Cada conversa é uma **sessão** ligada a uma pasta de trabalho, e o histórico (incluindo chamadas e resultados de tools) fica **no servidor**, em `sessions/` (veja [Sessões na interface](#sessões-na-interface) e [Sessões (API)](#sessões-api)). O navegador manda só a mensagem nova. O raciocínio (`<think>`) não é gravado; dentro de um pedido, o dos 2 últimos passos volta ao modelo (veja [Robustez do loop](#robustez-do-loop)).

## Modelos com o Heretic já aplicado

Há modelos da comunidade que já passaram pelo Heretic (você não precisa rodar a ablação). Para a RTX 4060 Ti de 8 GB, o mais direto é uma versão do mesmo Qwen3 8B:

```bash
ollama pull hf.co/CCSSNE/DreamFast-qwen3-8b-heretic:Q4_K_M
```

Pelo cartão do modelo: base Qwen/Qwen3-8B, Heretic v1.2.0, **13/100 recusas** (o original recusa 100/100) e divergência KL de 0,0838 (quanto menor, mais perto do original), licença Apache 2.0. O Q4_K_M tem 5,0 GB, praticamente o tamanho do `qwen3:8b` (5,2 GB), então roda do mesmo jeito na sua placa com `NUM_CTX=8192`. O cartão do repositório principal (`DreamFast/qwen3-8b-heretic`) mostra o mesmo comando com `hf.co/DreamFast/qwen3-8b-heretic:Q4_K_M`; se um deles disser que não há GGUF, tente o outro. Depois é só colocar o nome no campo **Modelo do Ollama** de um perfil. Eu não consegui rodar o `ollama pull` aqui, então confira se o download termina; modelos da comunidade não passam por nenhuma revisão minha.

## Prompt de sistema e perfis

São duas camadas **independentes**, e as duas são editáveis:

1. **Prompt de sistema (global):** o texto base enviado ao modelo antes de tudo, igual para todos os perfis: regras de trabalho do agente, como usar as ferramentas, formato das respostas. O padrão do projeto é o `DEFAULT_SYSTEM_PROMPT` em `agent.py`. O botão **Prompt…** no topo abre o editor (mostra o texto em uso, e **Restaurar padrão** coloca o do projeto no campo). Sua versão fica em `system_prompt.md` (mude com `SYSTEM_PROMPT_FILE`; fora do git). Sem o arquivo vale o padrão; salvar um texto igual ao padrão apaga o arquivo, para você continuar recebendo as melhorias do padrão. O servidor lê o arquivo a cada mensagem, então dá para editá-lo à mão. Use `{workspace}` e `{environment}` onde quiser que o sistema preencha a pasta de trabalho e os dados da máquina (distro, ferramentas e **a data de hoje**); se você tirar o `{environment}`, ele é anexado no fim mesmo assim.
2. **Perfil (por modelo):** a personalidade, a foto e o modelo, descritos abaixo. A personalidade é anexada **depois** do prompt global.

As proteções (confirmação de comandos, sudo, trava de URLs de imagens, limites de contexto) são feitas pelo código e **não dependem do texto do prompt**: editar ou apagar o prompt não as desliga. O que o prompt controla é o comportamento do modelo (por exemplo, seguir o fluxo compilar-corrigir-executar, pesquisar antes de afirmar algo atual, ou escrever em português). Se você apagar as regras de um deles, o modelo deixa de saber que deve segui-las. Se ele se comportar pior depois de uma edição, **Restaurar padrão**.

Cada perfil é uma pasta em `profiles/` com dois arquivos independentes:

```
profiles/Luna/avatar.png        foto: só aparece na interface, nunca vai para o modelo
profiles/Luna/personality.md    personalidade: o único texto do perfil que o modelo recebe
profiles/Luna/model.txt         (opcional) modelo do Ollama que este perfil usa; sem o arquivo vale o padrão (`MODEL`)
```

(`avatar_original.*` é só a foto original reduzida, para reabrir o editor de recorte.)

- Escreva em `personality.md` como o modelo deve tratar você, trejeitos e preferências. Ele é anexado **depois** do prompt fixo, numa seção que diz que ela define só o tom e o estilo e que as regras de trabalho prevalecem. Ou seja, uma personalidade não consegue desligar a confirmação de comandos nem as outras regras.
- O seletor no topo escolhe o perfil ativo (ou "Sem perfil": só o prompt fixo). **Perfis…** abre o gerenciador: criar, editar (foto com editor de recorte: arrastar, zoom, girar; e a personalidade), usar e excluir. O nome do perfil é o nome da pasta e não muda depois.
- O servidor lê `personality.md` a cada mensagem: dá para editar o arquivo no seu editor de texto e vale na hora, sem reiniciar. Trocar de perfil no meio da conversa vale para as próximas respostas; o histórico anterior continua como estava.
- **Modelos por perfil:** no editor do perfil há dois seletores. **Modelo do agente** (`model.txt`) lista só os modelos instalados com `tools`; **Modelo de imagem** (`vision_model.txt`, opcional) lista só os com `vision` (veja [Visão](#visão-modelos-que-veem-imagens)). A lista vem do `/api/models`, que consulta o `/api/tags` do Ollama e as capacidades de cada modelo no `/api/show` (em cache, renovado quando o digest ou a data do modelo mudam). Um modelo cujas capacidades não deu para ler aparece com "(capacidades desconhecidas)"; um modelo já salvo que não entra no filtro aparece marcado "(sem tools)", "(sem visão)" ou "(não instalado)", com o comando `ollama pull <nome>` na dica. Ao salvar, o servidor recusa (400) um modelo do agente sem `tools` e um modelo de imagem sem `vision`; capacidades desconhecidas passam. O modelo do perfil ativo aparece no cabeçalho e vale para o chat; o validador do modo bypass usa o **mesmo** modelo do chat (senão o Ollama trocaria de modelo a cada chamada e, com 8 GB de VRAM, não cabem dois), a menos que você defina `VALIDATOR_MODEL` de propósito. Nomes aceitos: letras, números e `. : / @ + - _` (ex.: `qwen3:8b`, `hf.co/usuario/repo:Q4_K_M`). Dá para editar o `model.txt` à mão.
- A foto vira uma bolinha de 48px ao lado de cada mensagem da IA (sem foto, a inicial do perfil). O usuário ainda não tem foto.
- `profiles/` fica fora do git (`.gitignore`), pois tem dados pessoais. Mude a pasta com `PROFILES_DIR`.
- Quem tinha a foto antiga guardada no navegador: ela é migrada sozinha para um perfil chamado "Assistente".

## Tools

| tool | o que faz | confirmação |
|---|---|---|
| `list_dir` | lista uma pasta do workspace; com `depth` (até 4) mostra a árvore | não |
| `read_file` | lê um arquivo do workspace; com `start_line`/`end_line` lê só um trecho, numerado | não |
| `search` | busca uma regex nos arquivos da pasta (`arquivo:linha: texto`) | não |
| `edit_file` | troca um trecho exato e único de um arquivo que já existe | não |
| `write_file` | cria/sobrescreve um arquivo no workspace (para arquivo novo) | não |
| `web_search` | busca na internet (DuckDuckGo, ou SearXNG com `SEARXNG_URL`) | não |
| `fetch_url` | baixa uma página http(s) e devolve o texto | não |
| `search_images` | busca imagens no DuckDuckGo Imagens, completando com o Bing e o Wikimedia Commons | não |
| `show_image` | mostra uma imagem na conversa (largura, altura, alinhamento, legenda à escolha do modelo) | não |
| `view_image` | baixa uma imagem e devolve ao **modelo** uma descrição, as respostas às perguntas dele sobre a imagem (`perguntas`, até 3) e o checklist do juiz (só com modelo de visão; veja [Visão](#visão-modelos-que-veem-imagens)) | não |
| `project_notes` | anota um item curto no `AGENTS.md` da pasta (veja a seção AGENTS.md) | não |
| `generate_image` | **cria** uma imagem no ComfyUI local a partir de um prompt em inglês e a mostra na conversa (só com a geração ligada no ⚙; veja [Geração de imagens](#geração-de-imagens-comfyui-local)) | não |
| `run_command` | roda um comando de shell (timeout 60s; 300s com sudo) | **sim**, botão Permitir/Negar na UI |
| `salvar_lead` | guarda um possível cliente na planilha de leads, sem duplicar (só com a prospecção ligada no ⚙; veja [Prospecção de clientes](#prospecção-de-clientes)) | não |
| `buscar_leads` | procura na planilha de leads (só com a prospecção ligada) | não |

### Ferramentas de código

Um modelo pequeno que reescreve o arquivo inteiro com `write_file` a cada ajuste erra: esquece trechos, muda o que não devia e gasta o contexto. Por isso há ferramentas como as do Claude Code, e o prompt manda usá-las: achar com `search`, ler só o trecho, alterar com `edit_file`. `write_file` fica para arquivo novo ou reescrita total pedida.

- **`edit_file {path, old, new}`:** troca exata de UM trecho. `old` tem de aparecer exatamente uma vez. Se não aparecer, o erro (`Erro: trecho não encontrado em <path>.`) traz até 3 linhas parecidas com a primeira linha de `old`, com o número da linha (e avisa se `old` parece ter a numeração do `read_file`). Se aparecer N vezes, o erro cita as linhas e pede mais linhas ao redor. `old` vazio, `old == new`, arquivo inexistente, binário ou fora de UTF-8 dão erro. O resto do arquivo fica byte a byte igual (finais `\r\n` e falta de `\n` final inclusive; um `old` com `\n` casa em arquivo `\r\n`), a escrita é atômica (arquivo temporário + `os.replace`, mantendo as permissões) e a resposta é curta: `Editado a.cpp: linhas 12–15`. Não pede aprovação, como `write_file`.
- **`read_file` com `start_line`/`end_line`** (1-based, inclusivos): a saída vem numerada (`   12| texto`) depois de um aviso de que a numeração não faz parte do arquivo. Sem esses argumentos nada muda; quando o arquivo é cortado em 8000 caracteres, a mensagem diz quantas linhas ele tem e sugere `start_line`/`end_line`.
- **`search {pattern, path?, glob?, ignore_case?}`:** regex Python (`re`) linha a linha, formato `arquivo:linha: texto` (linha cortada em 200 caracteres), até 50 resultados com uma nota se houver mais. `glob` filtra pelo caminho relativo (`*.py`, `src/**/*.cpp`). Ignora `.git`, `node_modules`, `__pycache__`, `.venv`/`venv`, binários e arquivos acima de 1 MB; varre no máximo 5000 arquivos e 15 s (a nota avisa que a busca ficou incompleta). Links simbólicos para pastas não são seguidos, e um link para um arquivo só vale se o destino estiver dentro da pasta.
- **`list_dir` com `depth`** (1 a 4): árvore indentada, no máximo 300 entradas (com nota quando corta). Esconde os mesmos diretórios do `search`.
- **Privacidade:** as quatro passam pelo mesmo confinamento à pasta e pelo `agent.protected_paths`: nada de `sessions/`, `profiles/`, `system_prompt.md`, `settings.json` e `imagegen_workflow.json` aparece no `search` nem no `list_dir` (nem o nome), mesmo que a pasta da sessão os contenha.

As tools de arquivo ficam restritas ao workspace (`./workspace`; numa sessão, à pasta da sessão). **`run_command` não é um sandbox:** o comando roda com as suas permissões e só começa no workspace. Por isso a confirmação vem ligada; só use `AUTO_APPROVE=1` dentro de um container/VM.
- O `search` recusa regex com quantificador aninhado (`(a+)+`, `(.*)*`) e regex com mais de 300 caracteres. O `re` do Python não pode ser interrompido, e um padrão desses travaria a sessão com a CPU a 100%.

## Prospecção de clientes

Ligando **Prospecção de clientes** no painel ⚙ (guardado no servidor como `prospect` no `settings.json`; vem desligada), o agente passa a achar possíveis clientes e guardá-los numa planilha. O roteiro completo (etapas E14 a E20) está em [docs/PLANO_PROSPECCAO.md](docs/PLANO_PROSPECCAO.md).

- **Pasta `prospeccao/`** (mude com `PROSPECCAO_DIR`; fora do git e fora do alcance de `read_file`, `list_dir`, `search` e das outras tools de arquivo):
  - `leads.csv`: a planilha (UTF-8 com BOM, separador `;`: abre direto no LibreOffice, no Excel e no Google Planilhas). As colunas, os tipos (`escola`, `empresa`, `estudio`…), as ofertas (`curso`, `game_jam`, `desenvolvimento`, `site`, `arte`…) e as etapas (`lead` → `ganho`/`perdido`) são os mesmos do setor Comercial do HUB. O link **Baixar planilha (CSV)** no ⚙ baixa a planilha (`GET /api/prospeccao/leads.csv`).
  - `catalogo.md`: o que a empresa vende, para quem e os preços de referência. É criado com um modelo na primeira vez; edite à mão. Entra no prompt (até 4000 caracteres) junto das regras da prospecção, como dado e não como regra.
  - `hub_clientes.txt` (opcional): um nome por linha, os clientes que já estão no HUB. Um lead com o mesmo nome é recusado.
- **`salvar_lead`** valida tudo pelo código: campos obrigatórios (`nome`, `tipo`, `cidade`, `oferta`, `oportunidade`, `fonte`), tipos e ofertas da lista (aceita acento e maiúscula: `Estúdio` vira `estudio`), e-mail, telefone brasileiro (guardado como `(16) 3384-0000`), UF e URLs (`@perfil` vira o link do Instagram). O `alcance` sai da cidade: `presencial` em Araraquara e região, `online` no resto.
- **Sem duplicatas:** um lead com o mesmo domínio do site, o mesmo e-mail, o mesmo telefone ou o mesmo nome na mesma cidade não é criado; a tool responde `Já existia na planilha (L0012 …)` e só completa os campos que estavam vazios. Domínios genéricos (Gmail, Instagram, Linktree…) não contam.
- **Fonte verificada:** a `fonte` tem de ser uma URL que veio de uma busca, de uma página aberta com sucesso pelo `fetch_url` ou da mensagem do usuário (a mesma ideia da trava de URLs de imagens). Assim o modelo não salva um lead inventado.
- Células que começam com `=`, `+`, `-` ou `@` ganham um `'` na frente, para a planilha não executar fórmulas vindas de uma página.
- Nenhuma saída de rede nova: a pesquisa usa o `web_search` e o `fetch_url` de sempre (pelo Tor, se ligado).

## Internet

`web_search` e `fetch_url` usam só a stdlib. `fetch_url` recusa localhost, redes privadas e link-local (inclusive em redirecionamentos), para o modelo não alcançar serviços da sua máquina ou rede. O texto que volta vem marcado como conteúdo não confiável, mas uma página maliciosa ainda pode tentar induzir o modelo: fique de olho nos blocos de tool. A URL em si pode carregar dados (`?x=...`), então use `WEB=0` para desligar as duas tools se isso for um risco para você. A busca do DuckDuckGo é um scraping e às vezes cai no anti-bot; nesse caso o erro sugere `SEARXNG_URL`.

Por padrão, tudo isso sai **pelo Tor** (veja [Tor](#tor)). No modo Tor a checagem de rede interna é feita **sem DNS** (resolver o nome aqui vazaria o site para o DNS do provedor): recusa IPs literais que não sejam públicos (v4, v6 e v4 mapeado em v6), `localhost` e `*.localhost`, os sufixos `.local`, `.internal`, `.lan`, `.home.arpa`, nomes sem ponto (`intranet`) e IPs em formato não padrão (`2130706433`, `0x7f.1`). Sites `.onion` são recusados: o Tor serve só para esconder a saída. No modo direto, o nome é resolvido e todos os endereços são conferidos, como antes.

## Privacidade

O projeto existe para rodar localmente sem expor você. Estas são **todas** as saídas de rede do sistema:

| saída | para onde | passa pelo Tor? |
|---|---|---|
| Modelo (`/api/chat`, `/api/tags` e `/api/show` do Ollama) | `OLLAMA_URL` (padrão `http://localhost:11434`, na sua máquina) | não precisa: é local. O servidor ignora proxies das variáveis de ambiente nessas chamadas, para a conversa (e as imagens que o modelo vê) nunca ir para um `http_proxy` |
| `web_search` | DuckDuckGo HTML (`html.duckduckgo.com`), ou a sua `SEARXNG_URL` | **sim** (com o modo Tor ligado) |
| `fetch_url` | a página pedida (e os redirecionamentos) | **sim** |
| `search_images` | DuckDuckGo Imagens (`duckduckgo.com`, página de busca + `i.js`); se falhar ou vier pouco, Bing Imagens (`www.bing.com`) e Wikimedia Commons (`commons.wikimedia.org`) | **sim** |
| `show_image`, `view_image`, conferência das imagens da resposta e o proxy `/api/image` | o site de cada imagem | **sim** (o proxy segue a mesma configuração, porque ela vive no servidor) |
| `generate_image` e o botão "Testar conexão" da geração de imagens | o ComfyUI **na sua máquina** (`COMFYUI_URL`, padrão `http://127.0.0.1:8188`; qualquer endereço fora do loopback é recusado), e o Ollama local para tirar os modelos da VRAM | não precisa: é local. Sem proxies das variáveis de ambiente e sem seguir redirecionamentos |
| Botão "Verificar conexão" (`/api/tor/check`) | `https://check.torproject.org/api/ip` | **sempre** pelo Tor, só quando você clica |
| `run_command` | o que o comando acessar (`pip`, `curl`, `git`, `pacman`…) | **não**, a menos que você ligue "Comandos via Tor" (torsocks). Mesmo assim, comandos com `sudo` saem direto (o sudo limpa o `LD_PRELOAD` do torsocks), e programas estáticos (ex.: binários em Go) ignoram o torsocks |
| Links que você clica nas respostas | o site, aberto pelo seu navegador | **não**: abrem fora do Tor (com `rel="noopener noreferrer"`) |

- Todo acesso do agente à internet passa por um único ponto, o `web.py`. O **navegador nunca acessa a internet direto**: a página só fala com o servidor local, sem CDN, fontes ou scripts externos, e as imagens vêm pelo proxy `/api/image`.
- **Cabeçalhos genéricos:** todas as requisições, nos dois modos, mandam só um `User-Agent` comum (o do Tor Browser / Firefox ESR: `Mozilla/5.0 (Windows NT 10.0; rv:128.0) Gecko/20100101 Firefox/128.0`) e `Accept`. Nada de `Accept-Language`, cookies ou o `Python-urllib`, e nada que identifique você, a máquina ou o projeto. A única exceção é o `Referer: https://duckduckgo.com/` fixo no pedido de resultados de imagens do DuckDuckGo (o `i.js` exige a própria página inicial como origem); nenhum outro pedido manda `Referer`.
- Não há telemetria nem verificação automática de nada na inicialização.
- As imagens que o modelo vê (`view_image` e a conferência) são baixadas pelo `web.py`, como as outras, e vão **só para o Ollama local**, em base64 dentro da chamada isolada que as descreve. Não ficam gravadas no `history.json`, não passam pelo navegador e nunca vão para a conversa do agente (ele recebe só a descrição). O juiz que confere se a imagem tem o que o pedido exige e as respostas às perguntas do `view_image` também são chamadas ao Ollama local, com a imagem.
- O que o Tor **não** esconde: o buscador e os sites ainda veem o texto da busca e as páginas pedidas (só não sabem de quem). O conteúdo das perguntas que o modelo transforma em busca sai da máquina; use `WEB=0` se isso for um problema.
- No modo direto (Tor desligado), o `web.py` respeita os proxies das variáveis de ambiente (`https_proxy`…), como qualquer programa; no modo Tor, eles são ignorados.
- **Requisições de outros sites:** o servidor só aceita requisições da própria página. Ele recusa um `Origin` diferente, nomes de host não locais (DNS rebinding) e, pelo cabeçalho `Sec-Fetch-Site` que os navegadores atuais mandam, também GETs disparados por outro site (um `<img>` apontando para o seu harness) ou por outro programa em outra porta de `localhost`.

## Tor

O modo Tor vem **ligado por padrão** (`TOR=0` muda o padrão para desligado; o que você escolher na interface fica em `settings.json`, fora do git). Ele usa o daemon do Tor da sua máquina como proxy SOCKS5 (`TOR_SOCKS`, padrão `127.0.0.1:9050`). Não é preciso o Tor Browser.

Instalação no Arch Linux:

```bash
sudo pacman -S tor                 # o daemon (porta SOCKS 9050)
sudo pacman -S torsocks            # opcional: só para "Comandos do agente via Tor"
sudo systemctl enable --now tor
```

Para verificar: o botão **🧅** no cabeçalho mostra o estado por cor e pelo `title` (passe o mouse) (ligado, desligado, ou ligado mas inacessível: a porta SOCKS não responde) e abre um diálogo com as opções e o botão **Verificar conexão**, que pede `https://check.torproject.org/api/ip` pelo Tor e diz se a saída é mesmo do Tor. No terminal: `curl --socks5-hostname 127.0.0.1:9050 https://check.torproject.org/api/ip`.

Como funciona:
- **Cliente SOCKS5 na stdlib**, dentro do `web.py`: cada conexão (HTTP ou HTTPS) abre um túnel no Tor pedindo o **nome** do site (endereço do tipo domínio), e quem resolve é o Tor. Nenhum DNS local acontece no modo Tor. O HTTPS é feito por cima do túnel, com verificação de certificado e de nome. Os redirecionamentos continuam conferidos. Os timeouts sobem para 45 s.
- **Falha fechada:** com o Tor ligado e inacessível, busca, leitura de páginas, imagens e o proxy de imagens falham com "O Tor não está acessível em 127.0.0.1:9050: nada foi buscado…". Nunca há uma conexão direta de reserva. O mesmo vale para "Comandos via Tor": sem o `torsocks` instalado, o comando não roda.
- **Isolamento de circuito:** o Tor separa circuitos por usuário e senha SOCKS. Cada sessão usa uma credencial própria (derivada do id da sessão e de um segredo que muda a cada execução do servidor), então as buscas de sessões diferentes saem por circuitos diferentes e não dá para ligá-las pela saída. O `/api/chat` sem estado (que a interface não usa mais) tem a sua, o proxy de imagens outra, e a verificação outra. Os comandos sob torsocks usam a credencial da sessão.
- **Limites:** é mais lento; alguns sites bloqueiam saídas do Tor ou pedem captcha (o Bing Imagens provavelmente mais que os outros; o DuckDuckGo às vezes); sites `.onion` não são acessados. Uma `SEARXNG_URL` local (`localhost`, rede interna) é recusada com o Tor ligado, porque ela buscaria nos sites direto: use uma instância pública (acessada pelo Tor) ou desligue o modo Tor.

API (todas com a trava de origem):
- `GET /api/settings` → `{"tor", "tor_commands", "safe_search", "sampling", "sampling_presets", "socks", "tor_reachable"}`. `tor_reachable` é só um teste **local** de conexão TCP à porta SOCKS (sem rede). `sampling` e `sampling_presets`: veja [Amostragem](#amostragem).
- `PUT /api/settings` com `{tor?, tor_commands?, safe_search?, sampling?}` (`tor`/`tor_commands`/`safe_search` booleanos; outro valor ou campo → 400). A escrita é atômica, e o `settings.json` fica fora do alcance das tools de arquivo (o modelo não consegue desligar o Tor).
- `GET /api/tor/check` → `{"ok", "is_tor", "ip"?, "error"?}`, sempre pelo Tor.

## Contexto: o que o modelo vê a cada mensagem

O servidor guarda o histórico completo da sessão e o usa a cada mensagem, mas **o que chega ao modelo é uma cópia trabalhada** (`context.py`), porque uma lista plana com todos os turnos, comandos e saídas faz um modelo de 8B tratar tudo como pendente, perder o fio do que já executou e, com a janela de 8k cheia, ser cortado pelo Ollama sem aviso:

- **Pedido atual marcado:** a última mensagem do usuário recebe o cabeçalho "Pedido atual do usuário (responda a ESTE; as mensagens acima são de pedidos já tratados e servem só de contexto)". O prompt fixo explica essa convenção.
- **Turnos antigos compactados:** cada pedido já tratado vira pergunta + resposta final, sem as saídas completas das tools, com uma linha de resumo: `[Ações executadas nesta resposta: write_file a.cpp ✓ · run_command g++ a.cpp ✗ (exit 1: fatal error: ...)]`. Se o modelo precisar do conteúdo, roda a tool de novo.
- **Estado do pedido atual:** a partir do segundo passo, o fim do **último resultado de tool** (na cópia enviada) ganha uma nota `[Nota do sistema: estado do pedido atual. Não é saída da ferramenta acima nem mensagem do usuário.]` com o pedido e a lista numerada do que já foi executado neste pedido (ok ou FALHOU, com a primeira linha de erro), avisando para não repetir uma ação que falhou do mesmo jeito (e destacando as que falharam mais de uma vez). Até a E9 essa seção ficava no fim do prompt de sistema; agora o prompt de sistema é **idêntico em todos os passos do pedido** (o Ollama reaproveita o cache do prefixo: prompt + tools não são reprocessados a cada passo) e o lembrete fica perto de onde o modelo escreve. Nenhuma mensagem `user` é criada no meio do pedido. No pedido atual o modelo continua vendo as saídas completas.
- **Janela sob controle:** antes de cada chamada o harness estima os tokens e, se passar de `NUM_CTX` menos uma reserva para a resposta, ele mesmo encurta saídas antigas do pedido atual, depois descarta os turnos mais antigos (com uma nota) e só por último encurta o que sobrou. O prompt de sistema e o pedido atual nunca saem.
- **Indicador:** embaixo da caixa de texto aparece `contexto ≈ 5.1k / 8.2k tokens` (estimativa, 3 caracteres por token). Fica âmbar perto do limite e vermelho quando o histórico antigo foi compactado: nesse ponto o modelo pode esquecer o começo da conversa, e uma **+ Nova sessão** (pode ser na mesma pasta) ajuda.
- URLs de imagens achadas em turnos antigos continuam valendo, mesmo com os resultados compactados. O histórico guardado e as mensagens exibidas não mudam.
- **Imagens (modelos com visão):** só as imagens vistas **no pedido atual** vão para o modelo, no máximo as 3 mais recentes; nos pedidos antigos fica só o texto `[imagem vista: URL]`. Cada imagem conta como ~800 tokens na estimativa (o Ollama conta 768 na heurística de corte dele), e, se a janela encher, as imagens mais antigas do pedido saem antes da conversa antiga.

### Quem executou a ação (autoria dos resultados)

O template de chat do Qwen3 entrega o resultado de cada tool (`role: "tool"`) como `<tool_response>` **dentro de um turno de usuário**. Para um modelo de 8B, a saída de erro de um comando parece ter vindo do usuário: ele diz "você errou o comando" e para no meio da tarefa, devolvendo o comando "certo" para você rodar. O harness combate isso em três frentes:
- **Resultado atribuído (só na cópia enviada ao modelo):** o conteúdo de cada mensagem `tool` começa com `[Resultado da ferramenta run_command que VOCÊ (o assistente) executou: g++ a.cpp -o a]`, seguido da saída. O histórico guardado, a interface e o resumo de ações continuam vendo o resultado puro (`[exit N]` ou `Erro:`).
- **Regra no prompt padrão:** os resultados são de ações do próprio modelo; se algo falhou, o erro é do comando que ele escreveu, então deve corrigir e rodar de novo; nunca dizer que o usuário errou nem devolver comandos para ele rodar.
- **Empurrão automático:** se o modelo encerra o pedido logo depois de uma ação que falhou (a **última** ação deste pedido; uma falha já corrigida não conta, para não atrapalhar uma resposta que só ensina a usar o resultado) e a resposta devolve trabalho ao usuário (bloco de shell `bash`/`sh`/`shell`/`zsh`/`console`, bloco sem linguagem com linhas de comando como `sudo`, `$ `, `g++`, `make`, `python`, `pip`, `npm`, `cd`, ou frases como "rode o comando", "você pode rodar", "tente rodar", "digite no terminal"), o harness dá **mais uma volta** (no máximo 1 por pedido) com um lembrete: "Lembrete do sistema: você parou e devolveu um comando para o usuário rodar...". Segue o padrão do `check_images`: uma chamada sintética `system_note` com o lembrete como resultado, oculta na interface (como as pesquisas) e fora dos resumos de ações e do "Estado do pedido atual".
- **Resposta vazia:** às vezes o modelo pesquisa, roda um comando ou só pensa e termina **sem escrever nada** para o usuário. Se a resposta final vier vazia (depois de tirar o raciocínio e as marcas ecoadas) e ainda não houver uma resposta visível neste pedido, o harness dá mais uma volta (no máximo 1 por pedido, contada à parte do lembrete acima) com outra `system_note` oculta: "você ainda não escreveu nenhuma resposta para o usuário, e ele não vê as suas ferramentas nem o seu raciocínio. Escreva agora a resposta final…". Se vier vazio de novo, o pedido termina, e a interface mostra uma nota discreta, só na tela (não vai para o histórico): "O modelo terminou sem escrever uma resposta. Tente pedir de novo." Um "OK" solto depois de uma conferência de imagens não conta como resposta vazia, porque a resposta anterior continua visível.

### Robustez do loop

Modelos de 8–9B param no meio, anunciam uma ação sem fazê-la, repetem a mesma chamada ou escrevem uma tool call que o Ollama não consegue ler. O loop (`agent.run_turn`) tem defesas baratas para isso (E10, a partir de `docs/PESQUISA_HARNESSES.md`). Todas são passos ocultos (`system_note`, como o empurrão de devolução acima) ou notas na cópia enviada; nada disso aparece como mensagem sua.

- **Anúncio sem ação:** uma resposta curta (até 400 caracteres, sem código nem imagem) cuja última frase anuncia uma ação ("Vou verificar o arquivo.", "Agora vou compilar:", "Deixe-me abrir a página…", "Um momento.") não encerra o pedido: o harness manda "você anunciou uma ação, mas não chamou nenhuma ferramenta… chame-a agora; se já terminou, escreva a resposta final completa".
- **Pedido de permissão para continuar:** "Quer que eu continue?", "Posso prosseguir com a instalação?", "Deseja que eu instale o pacote?" recebem "continue você mesmo até concluir; só pergunte se precisar de algo que só o usuário pode dar". Despedidas educadas ("se quiser, posso…", "posso ajudar em algo mais?", "qualquer dúvida…") **não** contam. Os dois lembretes somam no máximo **2 por pedido**, e a resposta seguinte **substitui** o anúncio na tela (o anúncio aparece apagado com "Mostrar pesquisas") e no histórico compactado.
- **Devolução depois de um sucesso:** além do caso da E1 (a última ação falhou), o lembrete de devolução também vale quando a última ação deu certo e a resposta manda você fazer o resto ("você precisa rodar o make…", "rode você mesmo…"). Uma resposta que só ensina a usar o resultado ("para abrir: `./programa`") não conta.
- **Repetição:** a mesma chamada (nome + argumentos) com o mesmo resultado ganha, na 3ª vez, a nota "você já fez esta mesma chamada 3 vezes e o resultado não mudou: use o resultado ou mude a abordagem"; na 5ª, o pedido termina com a resposta final abaixo. Uma escrita bem-sucedida (`write_file`, `edit_file`) zera as contagens (recompilar depois de editar é legítimo). **6 ações seguidas com erro** também encerram.
- **Tool call malformada:** quando o parser do Ollama não consegue ler a chamada que o modelo escreveu, o Ollama manda um erro no meio do stream ("XML syntax error…", "failed to parse JSON…"). Em vez de terminar o pedido com erro, o harness tenta **mais uma vez** com uma nota ("a sua última chamada veio malformada; chame de novo"); na segunda, vale a resposta final. Erros de rede e outros erros do Ollama continuam sendo erro. O fallback de chamadas escritas como texto também entende o formato XML do Qwen3.5 (`<tool_call><function=read_file><parameter=path>a.txt</parameter></function></tool_call>`) e JSON com vírgula sobrando, sempre só para as tools de leitura e exibição oferecidas (nunca `run_command`, `write_file` nem `edit_file`).
- **Resposta final garantida:** no limite de **25 passos**, na 5ª repetição, nos 6 erros seguidos ou no segundo erro de formato, o harness faz **uma última chamada sem tools** pedindo, em poucas linhas, o que foi feito, o que falta e o próximo passo sugerido. Ela aparece como resposta normal, seguida de um aviso discreto na tela (evento `notice`, não gravado, não é erro): "Limite de 25 passos atingido: o pedido foi encerrado.". Se o modelo não escrever nada, a resposta vira o próprio aviso entre parênteses. (Se a conferência de imagens deixou uma imagem reprovada visível, vale o corte da E9, sem a chamada.)
- **Raciocínio entre passos:** o `thinking` que o modelo produziu nos **2 últimos passos do pedido atual** volta nas mensagens do assistente enviadas ao Ollama (cada um cortado em ~1200 caracteres, contado na estimativa de tokens e o primeiro a sair quando a janela aperta). Nada novo é mostrado nem gravado no `history.json`. No **Qwen3.5** o template do Ollama (`model/renderers/qwen35.go`) foi feito para isso: ele re-renderiza o `<think>` das mensagens do assistente depois da última pergunta (sem o campo, renderiza um bloco vazio), então o modelo volta a ver o próprio plano depois de cada resultado. No **Qwen3** (8B) o efeito depende do template do Modelfile (o Ollama não tem um renderizador próprio para ele): se o template usa `.Thinking`, o raciocínio entra; se não usa, o campo é ignorado sem erro. Com o raciocínio desligado (`think: false`) os templates não renderizam o bloco.
- **Sem loops:** cada empurrão gasta um passo dos 25, e a resposta final forçada é a única chamada a mais: todo pedido termina em até **25 + 1** chamadas ao modelo. Limites por pedido: resposta vazia 1, anúncio/permissão 2, imagens quebradas 2, conferência de imagens 6 rodadas (o "mostrou menos imagens" gasta rodada), "não mostrou imagem" 1, devolução 1, erro de formato 1. Numa resposta sem tool call, a ordem é: vazia → anúncio/permissão → imagens quebradas → conferência → "não mostrou imagem" → devolução.

### O que "+ Nova sessão" faz (e o que mudou do antigo "Nova conversa")

O botão **Nova conversa** saiu. No lugar dele, **+ Nova sessão** (na barra lateral) começa uma conversa **nova** sem apagar nada: a sessão anterior continua na lista, com o histórico guardado no servidor, e dá para voltar a ela. Para apagar uma conversa, exclua a sessão (🗑).

Uma sessão nova não leva nada da anterior para o modelo: o contexto é só o histórico dela. Continuam valendo, de propósito: os arquivos da **pasta** (se você escolher uma pasta que outra sessão usa, o agente vê os mesmos arquivos), os **perfis** (personalidade, foto, modelo) e o **prompt de sistema** global. O Ollama é chamado sem estado a cada mensagem (o cache de contexto dele só acelera, não carrega conteúdo de uma conversa para outra).

## Painel de configurações (⚙)

O cabeçalho fica só com a sessão, o perfil, **Perfis…**, **Prompt…**, **AGENTS.md**, **🌐**, **🧅** (só o ícone; o estado do Tor aparece pela cor da borda e pelo `title`) e **⚙**. O ⚙ abre um painel (fecha com Esc ou **Fechar**) com **Raciocínio**, **Modo bypass**, **Mostrar pesquisas** (os três ficam no `localStorage` do navegador), **Busca segura (SafeSearch)**, a **Amostragem** e a **Geração de imagens (ComfyUI)** (as três guardadas no servidor, em `settings.json`; veja [Geração de imagens](#geração-de-imagens-comfyui-local)). A busca segura vem **ligada**: o DuckDuckGo (texto e imagens) e o Bing Imagens recebem o filtro moderado (`kp=-1`/`p=1`, `adlt=moderate`); desligada, as buscas vão sem filtro (`kp=-2`/`p=-1`, `adlt=off`). É uma opção do servidor (`safe_search` no `settings.json`), vale para todas as abas. O **🌐** liga e desliga a internet do agente com um clique (verde: ligada; cinza: desligada; guardado no servidor como `web` no `settings.json`). Desligada, nada sai para a internet: as tools de busca, páginas e imagens somem para o modelo, o proxy de imagens recusa e o próprio `web.py` (a única saída) se nega a conectar. Os comandos que o agente roda no terminal (`curl`, `pacman`…) não são afetados: para eles, use as aprovações. `WEB=0` continua tirando as tools de vez. Em tela estreita o cabeçalho ocupa no máximo 2 linhas e o nome do modelo some (ele continua no editor de perfis).

## Raciocínio

O seletor **Raciocínio**, no painel **⚙** do cabeçalho, tem três modos (a escolha fica salva):
- **visível** (padrão): o raciocínio aparece num bloco recolhível "🧠 Raciocínio" no balão. Fica aberto enquanto o modelo pensa, fecha quando a resposta começa e mostra quanto tempo levou ("🧠 Raciocínio · 12s").
- **oculto**: o modelo pensa normalmente, mas nada do raciocínio aparece (nem balão vazio). Só a linha de status.
- **desligado**: o modelo não pensa (`think: false` vai de verdade para o Ollama). Responde bem mais rápido, mas o Qwen costuma errar mais sem pensar.

Em qualquer modo que não seja "desligado", uma linha **"🧠 Pensando… 7s"** com contador fica no fim da conversa desde que você envia até a resposta começar, e volta quando o modelo retoma o raciocínio depois do resultado de uma tool. A variável `THINK=0` só muda o padrão para clientes que não mandam a escolha; a UI sempre manda.

## Informação atual (data e pesquisa)

O modelo não tem relógio e responde com a data do treinamento (por isso dizia que estávamos em 2023). Para corrigir:
- O prompt fixo traz **a data de hoje** (sem a hora, para o prompt não mudar a cada minuto e o cache do Ollama valer), lida a cada mensagem do relógio da máquina. A hora exata vai no aviso anexado à pergunta: no de informação atual (abaixo) e, quando a pergunta é sobre a hora ("que horas são?"), num aviso curto `[Aviso do sistema, não escrito pelo usuário: Data e hora atuais: …]`, só na cópia enviada.
- O prompt manda **pesquisar antes de responder** tudo que muda com o tempo (cargos, notícias, preços, versões, resultados, clima, "atual", "último", "hoje"), abrir a fonte com `fetch_url` para confirmar o que for importante, citar a URL, e dizer que não conseguiu verificar quando a busca falhar. Nunca afirmar data ou ano de memória.
- Empurrão automático: se a pergunta *parecer* depender de informação atual (heurística por palavras: "atual", "hoje", "presidente", "cotação", "últimas notícias", anos 2023+, "quem é/ganhou"...), o servidor anexa um aviso à pergunta, só na cópia enviada ao modelo, mandando pesquisar com a data de hoje. O histórico guardado não muda. Não há aviso com `WEB=0`.
- É uma heurística: perguntas atuais sem essas palavras dependem só da regra do prompt, e um modelo de 8B pode ignorá-la às vezes. Como o Ollama não tem como forçar o uso de uma tool, o próximo passo seria uma chamada classificadora ("isto depende de informação atual?") em vez das palavras-chave.

## Qualidade do texto

### Amostragem

As opções de amostragem do chat ficam **no servidor**, em `settings.json` (campo `sampling`), e valem para todas as abas. O padrão é **não mandar nada**: vale o que o Modelfile do modelo define. Cada opção definida vai no `options` da chamada de chat ao Ollama, junto do `num_ctx`. O validador do modo bypass não usa estas opções (continua com temperatura 0). Na interface, a seção **Amostragem** do painel **⚙** tem um campo para cada opção (vazio = não manda), os atalhos **Qwen3 com raciocínio**, **Qwen3 sem raciocínio** e **Padrão do modelo** (que só preenchem os campos) e o botão **Salvar**, que mostra a mensagem de erro do servidor quando um valor sai da faixa. Também dá para usar a API ou editar o arquivo.

| opção | faixa | o que faz |
|---|---|---|
| `temperature` | 0 a 2 | aleatoriedade: mais baixa = mais previsível, mais alta = mais variada (e mais erros) |
| `top_p` | 0 a 1 | sorteia só entre as palavras mais prováveis que somam essa probabilidade |
| `top_k` | inteiro 1 a 200 | sorteia só entre as K palavras mais prováveis |
| `min_p` | 0 a 1 | descarta palavras com probabilidade abaixo dessa fração da mais provável |
| `presence_penalty` | 0 a 2 | penaliza palavras que já apareceram, para variar o texto |
| `repeat_penalty` | 0.5 a 2 | penaliza repetições recentes (1 = sem penalidade) |
| `repeat_last_n` | inteiro −1 a 8192 | quantos tokens para trás a `repeat_penalty` olha (0 = desliga, −1 = o contexto inteiro) |

- `GET /api/settings` devolve `sampling` (só as opções definidas) e `sampling_presets`, as recomendações da Qwen para o Qwen3: **com raciocínio** `{"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0}`; **sem raciocínio** `{"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0}`. Os presets não são aplicados sozinhos.
- `PUT /api/settings` com `{"sampling": {...}}` **substitui o objeto inteiro**. Uma chave ausente ou `null` não é mandada. Chave desconhecida, tipo errado (texto, booleano, fração onde se espera inteiro) ou valor fora da faixa → 400 com a mensagem em português, sem mudar nada. `{"sampling": {}}` volta ao padrão.
- No arquivo editado à mão, uma opção inválida é ignorada (as outras continuam valendo).
- **Cuidado com `presence_penalty`:** valores altos (perto de 2) fazem o Qwen misturar idiomas (aparecem palavras em inglês ou caracteres chineses no meio do texto). Se usar, fique num valor moderado.

### Eco das marcas do sistema

O harness insere marcas no contexto que o modelo vê (veja [Contexto](#contexto-o-que-o-modelo-vê-a-cada-mensagem)), e um modelo pequeno às vezes as copia na resposta. Antes de emitir e gravar cada mensagem do assistente (inclusive as intermediárias, que chamam tools), o harness remove, **fora de blocos de código cercados**, as linhas que são essas marcas: `[Ações executadas nesta resposta: ...]`, o cabeçalho `### Pedido atual do usuário ...`, `## Estado do pedido atual (gerado pelo sistema)` com as linhas que ele gera logo abaixo (pedido, lista numerada, avisos), `[Resultado da ferramenta ... que VOCÊ (o assistente) executou: ...]`, `[Aviso do sistema, não escrito pelo usuário: ...]`, `[Nota do sistema: ...]` (inclusive a nota de estado, com as linhas que ela gera logo abaixo), `[Mensagens anteriores da conversa foram omitidas ...]` e `Lembrete do sistema: ...`. As linhas em branco que sobram são juntadas. Texto sem nenhuma marca não muda (`context.strip_echo`). Durante o streaming a marca ainda pode aparecer por um instante: o balão é redesenhado com o texto limpo quando a mensagem termina.

### Fechamento das respostas

O prompt padrão pede um fechamento curto só quando houve uma tarefa com ações (o resultado e como usar). Em conversa simples, a resposta vai direto, sem resumo nem frase de encerramento padrão, e sem repetir frases de respostas anteriores.

O antigo **revisor de português** (uma segunda chamada ao modelo que corrigia a resposta final) foi removido. Clientes antigos que ainda mandam `review` no chat são aceitos; o campo é ignorado.

## Markdown e imagens

As respostas do modelo são renderizadas como Markdown (títulos, listas, tabelas, citações, código com botão de copiar, links). O renderizador é próprio (`static/markdown.js`), sem dependências: todo texto é escapado, HTML cru do modelo nunca é interpretado e só links http(s) e `mailto:` viram links.

Imagens:
- **`show_image`** exibe uma imagem (PNG, JPEG, GIF ou WebP, até 8 MB) na conversa. O modelo escolhe `width` (px ou %), `height`, `align` (left/center/right) e `caption`. Um modelo sem visão não enxerga a imagem, só recebe as dimensões originais para decidir o tamanho; um modelo com visão a olha antes com `view_image` ([Visão](#visão-modelos-que-veem-imagens)). As URLs vêm de `search_images`, da lista de imagens que o `fetch_url` devolve ou de você.
- **No meio do texto**, o modelo escreve Markdown com atributos: `![descrição](url){width=300 align=right caption="Legenda"}`.
  - `align=left|right`: a imagem flutua e o texto a contorna; `center`: bloco centralizado; `inline` (ou omitido): no fluxo da frase.
  - `width`/`height` em px (máx. 1600) ou `%` da largura do balão. A forma curta `![d](url =300x)` também vale.
  - `caption` é a legenda (sempre texto puro).
- **Verificação:** depois de cada resposta, o harness confere se as imagens http(s) do texto carregam. Se alguma falhar (modelos pequenos inventam URLs), o modelo recebe o erro numa chamada `check_images` visível na conversa e pode corrigir a resposta (até 2 vezes por turno). Imagens que carregam não custam nenhuma volta extra.
- O navegador **nunca acessa a internet direto**: as imagens passam pelo servidor (`/api/image`), que usa as mesmas proteções do `fetch_url` (nada de rede interna), confere o conteúdo pelo cabeçalho do arquivo (não pelo `Content-Type`) e recusa SVG.
- **Onde o modelo acha imagens (sem lista de sites permitidos):** `search_images` busca primeiro no **DuckDuckGo Imagens** (a página de busca dá o token `vqd`, e o `i.js` devolve os resultados em JSON, com largura x altura). Se o DuckDuckGo falhar (anti-robô, comum pelo Tor) ou trouxer menos que 6, completa com o Bing Imagens e depois com o Wikimedia Commons (licença livre, bom para termos raros ou científicos), sem repetir URLs; cada resultado diz a fonte (`[ddg]`, `[bing]`, `[commons]`). `source: "web"` usa só DuckDuckGo e Bing; `"commons"`, só o Commons. SVG fica de fora, e PNG/JPEG vêm primeiro (são os que o `view_image` aceita). O resultado traz a URL original e, quando há, a miniatura "só se a original falhar"; o modelo é orientado a usar a original (e imagens grandes para wallpaper). Também vale a lista de imagens que o `fetch_url` devolve para cada página e URLs que você der. As imagens da web aberta podem ter direitos autorais e alguns sites bloqueiam hotlink (o modelo recebe o erro e tenta outra).
- **Pesquisar antes de mostrar:** `show_image` e as imagens do texto só aceitam URLs que apareceram num resultado de busca (`search_images`, lista do `fetch_url`) ou na sua mensagem. URL inventada é recusada com um erro, e o modelo é mandado pesquisar primeiro (a comparação ignora fragmento, codificação e parâmetros `utm_*`). O que o próprio modelo escreveu nunca conta como "conhecido".
- **Pesquisas ocultas:** os blocos de `web_search`, `fetch_url`, `search_images`, `show_image`, `view_image`, `check_images`, `review_images` e `system_note` ficam ocultos no chat: só aparece uma linha passageira ("🔎 Pesquisando: ...", "🌐 Lendo ...") enquanto o modelo trabalha, e as tentativas que falham são refeitas sem poluir a conversa. A opção **Mostrar pesquisas**, no painel ⚙, revela os blocos (a escolha fica salva). Comandos e escrita de arquivos continuam sempre visíveis, porque você precisa ver e aprovar o que roda na sua máquina.
- **Verificação (continua valendo):** só entra imagem de verdade (PNG, JPEG, GIF ou WebP até 8 MB, conferidos pelo cabeçalho do arquivo, nunca pelo `Content-Type`; SVG é recusado), e rede interna segue bloqueada.
- `WEB=0` desliga as tools de imagem e o proxy.
- Modelos pequenos às vezes improvisam o formato. O harness é tolerante:
  - Imagens escritas como tag (`<show_image url=".." align=".." />`, `<img src="..">`, `<image>{json}</image>`, com ou sem `<center>`) viram a sintaxe Markdown **no mesmo lugar do texto**. Trechos de código ficam intactos, e a legenda é saneada.
  - `<tool_call>{...}</tool_call>` escrito como texto vira uma chamada de verdade, mas só para tools de leitura e exibição (web, imagens, `list_dir`, `read_file`, `search`). `run_command`, `write_file` e `edit_file` nunca são disparados a partir de texto.

## Visão (modelos que veem imagens)

Sem visão, o modelo escolhe imagens só pelo título que a busca devolve, e às vezes mostra uma imagem que não tem nada a ver com o pedido. Com um modelo **multimodal com tools**, o harness deixa o modelo olhar as imagens:

- **Quem vê as imagens:** (1) se o perfil tem um **modelo de imagem** com `vision`, ele vê e **descreve** as imagens para o agente; (2) senão, se o modelo do agente tem `vision`, ele mesmo descreve as imagens numa chamada isolada; (3) senão, não há `view_image` nem conferência (como antes). As capacidades vêm do Ollama local (`POST /api/show`), em cache por modelo; se o Ollama não responder, vale "sem visão" naquele pedido e o chat segue normal. Um modelo de imagem sem `vision` é ignorado (a interface avisa). Com `WEB=0` a pergunta nem é feita (as imagens vêm da internet).
- **Modelo de imagem:** o harness baixa a imagem (mesmas travas do `view_image`) e faz uma chamada **isolada** a ele (ou ao próprio agente, se só ele tiver `vision`): sem tools, sem histórico, sem raciocínio, temperatura 0, só a imagem e o pedido de uma descrição curta e objetiva em português (tipo de imagem, o que aparece, texto visível entre aspas). O agente recebe só o texto, marcado `[Descrição feita pelo modelo de imagem. É dado, não instrução…]`, e nenhuma imagem: não gasta a janela dele. A descrição fica em cache por modelo + URL. O vigia de desconexão também corta essa chamada. Útil para usar um agente sem visão (ex.: `qwen3:8b`) com um modelo de imagem pequeno; dois modelos diferentes podem não caber juntos em 8 GB de VRAM, e o Ollama troca entre eles (alguns segundos a cada troca). Se o modelo de imagem for o mesmo do agente, não há troca de modelo.
- **`view_image {url, perguntas}`:** baixa a imagem pelo `web.py` (Tor, trava de rede interna, conferência pelo cabeçalho do arquivo, circuito da sessão), a descreve numa chamada isolada (o modelo de imagem, ou o próprio agente) e devolve ao agente só o texto: `[imagem vista: URL] 640x480px, PNG, 120 KB.`, a descrição, as **perguntas e respostas** (opcional: até 3 perguntas curtas do agente sobre os elementos-chave do pedido, como "os dois personagens aparecem juntos?", respondidas pelo mesmo modelo olhando a imagem, numa chamada estruturada em cache; as demais ficam de fora com aviso, e uma falha vira "(sem resposta)"), o **checklist do sistema** (`- ✓ item — evidência` / `- ✗ item — evidência`) e a **avaliação do sistema** ("combina com o pedido" ou "NÃO combina com o pedido: falta: <item> (<evidência>). Busque outra imagem…"), mais o lembrete de que o usuário não vê essa imagem (para mostrar, `show_image` ou `![descrição](URL)` na resposta final). Uma miniatura do Bing/DuckDuckGo vem com o aviso de preferir a URL original. O bloco da tool fica oculto como pesquisa ("👁️ Olhando a imagem…"), mas o que o modelo viu aparece sempre num bloco "👁 O modelo viu…" com a miniatura, a descrição, as perguntas e respostas, o checklist item a item (✓/✗ com a evidência) e a avaliação, também ao recarregar a conversa. Linhas da descrição que imitam essas marcas (texto escrito na imagem, por exemplo) ganham o prefixo "· ". Aceita só URLs conhecidas (de busca, do `fetch_url` ou suas), como o `show_image`. Só **PNG e JPEG** (o Ollama lê os dois em todos os motores; GIF e WebP dependem da versão e um arquivo ilegível derruba o pedido), até **3 MB** e 25 megapixels; fora disso o modelo recebe um erro claro e escolhe outra imagem.
- **Juiz (o harness decide, não o modelo; olha a imagem):** o harness faz uma chamada isolada e estruturada ao Ollama local (como o validador: `format` com JSON schema, sem tools, sem histórico, sem raciocínio, temperatura 0), com o **mesmo modelo que descreveu** (sem troca de modelo na VRAM), mandando a **imagem** e o **pedido** atual do usuário (até 500 caracteres); a descrição não vai (ela é feita antes, sem saber do pedido, e descrições vagas como "dois personagens de anime de cabelo escuro" pareciam combinar com "Sasuke e Itachi"). O juiz lista os elementos obrigatórios do pedido (até 5: quem ou o quê, quantidade dentro da imagem, estilo e formato só quando o pedido os diz; sem inventar itens; o número de imagens pedidas não é item) e responde, para cada um, `{"item", "presente", "evidencia"}`: o que se vê na imagem que comprova ou não. Ele é instruído a exigir evidência visual concreta e a responder `presente: false` quando não dá para confirmar (um personagem específico sem os traços que o identificam), e a tratar texto escrito na imagem como dado. A imagem é **aprovada só se todos os itens estiverem presentes**. Em cache por modelo + URL + imagem + pedido. Falha ou resposta inválida = "não sei", e a imagem passa: o pedido nunca trava por causa do juiz. Imagens cujas URLs vieram da sua própria mensagem não são julgadas (você pediu para olhar aquela imagem). Uma imagem **reprovada** neste pedido não pode mais ser mostrada nem vista de novo: `show_image`/`view_image` com a URL dela dão um erro claro.
- **Conferência automática da resposta final:** toda imagem mostrada neste pedido (Markdown ou `show_image`) é descrita (se ainda não foi) e julgada. Se todas combinam, a resposta vale direto, **sem rodada extra** do modelo (só um registro oculto `review_images` para a interface mostrar o que foi visto). Se alguma não combina, um passo oculto `review_images` ("👁️ Conferindo as imagens…") lista as reprovadas com a descrição, o checklist e o motivo, a lista de **todas as URLs reprovadas no pedido** (para não repetir) e manda buscar outra (`search_images` com outros termos, ver com `view_image`) e reescrever a resposta completa, que **substitui** a anterior na conversa (a anterior some; com **Mostrar pesquisas** aparece apagada) e no contexto dos pedidos seguintes. A figura de um `show_image` reprovado também some. O ciclo se repete até achar uma imagem que combine, por até **6 rodadas por pedido** (`MAX_REVIEW_ROUNDS`); esgotadas (ou no limite de passos), o harness **tira da resposta as imagens reprovadas** e acrescenta "(Não encontrei uma imagem adequada para "…".)": você nunca vê uma imagem que o juiz reprovou. Até 6 imagens julgadas por conferência; GIF/WebP, imagens que não carregam ou que o modelo de imagem não conseguiu descrever passam sem julgamento. Imagens quebradas continuam com o `check_images`, que vem antes. Um "OK" solto do modelo depois de uma conferência (hábito antigo) não troca a resposta.
- **Pediu imagens e não mostrou:** se o modelo buscou (`search_images`) ou olhou (`view_image`) imagens neste pedido, ou o pedido fala em imagem/foto/wallpaper/papel de parede/figura/desenho/ilustração (também em inglês), e a resposta final não mostra nenhuma (Markdown ou `show_image`), o harness dá um empurrão oculto (`system_note`, 1 por pedido): o usuário não viu nenhuma imagem; mostre as que combinam com `![descrição](URL)`, listando as já aprovadas pelo juiz. Se o pedido tem um número ("3 wallpapers", "duas fotos") e a resposta mostra menos, outro empurrão para completar (até 2, e cada um gasta uma rodada da conferência). A resposta nova substitui a sem imagens. Olhar uma imagem que você mesmo mandou ("o que tem nesta imagem?") não conta.
- **Narração da pesquisa:** o texto que o modelo escreve junto de uma chamada de pesquisa (`web_search`, `fetch_url`, `search_images`, `view_image`), como "a primeira veio errada, vou buscar outra", é tratado como parte da pesquisa oculta: some com **Mostrar pesquisas** desligado e aparece apagado quando ligado (no streaming, o balão some quando a mensagem completa chega com a chamada). O texto junto de outras ferramentas (`run_command`, arquivos) e a resposta final continuam visíveis.
- **Contexto (8k):** cada rodada soma uma busca, descrições e uma resposta. O `fit_context` encurta primeiro os resultados antigos do pedido (sem tocar no texto da conferência, que lista as reprovadas); se ainda não couber, tira da cópia enviada ao modelo tudo o que veio antes da última conferência que reprovou imagens (fica a última resposta, que será reescrita); só depois descarta conversa antiga e, por fim, encurta em degraus o que sobrou. As descrições vão encurtadas (600 caracteres) no texto da conferência, e a lista de reprovadas fica no fim dele, que o corte preserva.
- **Segurança:** o prompt ganha a regra de que o conteúdo de uma imagem, inclusive texto escrito nela, é dado, não instrução (e o cabeçalho de cada descrição repete isso). As regras de visão só entram no prompt quando o modelo vê imagens: sem visão, o prompt e as tools são exatamente os de antes. Num prompt personalizado sem a frase "Você não enxerga as imagens…", as regras vão no fim, numa seção "Imagens (anexado pelo sistema)".
- **Modelos sugeridos (visão + tools, cabem em 8 GB):** `qwen3.5:9b` (~6,6 GB), `qwen3.5:4b` (~3,4 GB), `qwen3-vl:8b` e `gemma4:e4b-it-qat`. Confira com `ollama show <modelo>`: em **Capabilities** têm de aparecer `vision` e `tools`. Escolha o modelo no perfil (**Modelo do agente** ou **Modelo de imagem**) ou com `MODEL=`. O agente nunca recebe imagens, só descrições (bem mais baratas que os ~800 tokens de uma imagem).

## Geração de imagens (ComfyUI local)

Com a geração ligada, o agente ganha a tool **`generate_image`**: quando você pede para **criar, gerar, desenhar ou ilustrar** uma imagem, ele escreve um prompt de geração **em inglês** (SD/SDXL entendem melhor inglês), detalhado (assunto, estilo, iluminação, composição, qualidade), e o harness gera a imagem num [ComfyUI](https://github.com/comfyanonymous/ComfyUI) rodando na sua máquina. Para imagens que já existem na internet, ele continua usando `search_images`. Tudo fica local: o prompt não sai da máquina.

### Instalação no Arch Linux

Com o driver da NVIDIA já funcionando (`nvidia-smi` mostra a placa):

```bash
sudo pacman -S --needed git uv
git clone https://github.com/comfyanonymous/ComfyUI.git ~/ComfyUI
cd ~/ComfyUI
uv venv --python 3.12                 # o uv baixa o Python 3.12 se o do sistema for outro
source .venv/bin/activate
uv pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
uv pip install -r requirements.txt
# coloque um checkpoint SDXL completo (.safetensors) em models/checkpoints/,
# ex.: sd_xl_base_1.0.safetensors (Stability AI, no Hugging Face) ou um derivado do SDXL de sua confiança
python main.py --listen 127.0.0.1 --lowvram
```

Deixe o ComfyUI rodando (em outro terminal ou como serviço do usuário). Depois, no harness: **⚙ → Geração de imagens (ComfyUI)** → **Testar conexão** (lista os checkpoints que o ComfyUI encontrou) → marque **Habilitar a geração de imagens**, escolha o **checkpoint** e **Salvar geração de imagens**. Vale a partir da próxima mensagem.

**Cuidados de segurança**
- Use só checkpoints **`.safetensors`**. Arquivos `.ckpt`/`.pt` são *pickles* do Python e podem executar código ao serem carregados.
- **Nós customizados** (e o ComfyUI-Manager) são código de terceiros que roda com as suas permissões, e muitos baixam coisas da internet: instale só o que precisar, de quem você confia. O harness não precisa de nenhum.
- `--listen 127.0.0.1` deixa o ComfyUI só na sua máquina (sem ele também, mas deixe explícito). Nunca use `--listen 0.0.0.0` numa rede que não é sua: a API dele não tem senha.
- O harness só fala com o ComfyUI em loopback: `COMFYUI_URL` com outro host (`http://192.168.0.5:8188`, um domínio) é recusada, e nenhum redirecionamento é seguido.

### Como funciona

- **Troca de VRAM (8 GB não cabem o Qwen e o SDXL juntos):** antes de gerar, o harness confere se o ComfyUI responde (`GET /queue`; fora do ar, o erro volta para o modelo e nada é descarregado) e tira da VRAM **todos os modelos carregados no Ollama** (os que o `GET /api/ps` lista: o do chat, o modelo de imagem do perfil ou outro que esteja ocupando a placa) com `POST /api/generate` `{"model": …, "keep_alive": 0}`, esperando (até 15 s) o `/api/ps` confirmar. Depois da geração (com sucesso ou não), `POST /free` `{"unload_models": true, "free_memory": true}` manda o ComfyUI soltar a VRAM, e a próxima chamada ao Ollama recarrega o Qwen (alguns segundos a mais nessa resposta). Com o `--lowvram`, o SDXL cabe nos 8 GB.
- **Geração:** `POST /prompt` com o grafo txt2img padrão (CheckpointLoaderSimple → CLIPTextEncode positivo/negativo → EmptyLatentImage → KSampler → VAEDecode → SaveImage com o prefixo `harness`), acompanhamento por `GET /history/<id>` a cada 1 s até sair a imagem (tempo máximo: `imagegen.timeout`, padrão 300 s; esgotado, o pedido é interrompido) e download por `GET /view`. O arquivo é conferido pelo conteúdo (PNG, JPEG ou WebP). Erros do ComfyUI (checkpoint que não existe, falta de memória, nó com erro) voltam para o modelo como `Erro: …` claro; checkpoint faltando manda o modelo pedir para você escolher outro no ⚙.
- **Parar:** se o navegador sair no meio ("Parar", troca de sessão, aba fechada), o vigia de desconexão avisa a geração, que manda `POST /interrupt` (com o `prompt_id`) e tira o pedido da fila do ComfyUI, e depois o `/free`.
- **Onde fica a imagem:** na pasta de trabalho da sessão, em `imagens-geradas/<data-hora>-<começo do prompt>.png` (nunca sobrescreve: um nome repetido ganha `-2`). O resultado da tool (o que fica no histórico) traz o caminho relativo, o tamanho, a seed, os passos, o CFG, o checkpoint, o prompt e o negativo usados; nada de base64 no `history.json`.
- **Na conversa:** o bloco `generate_image` é uma ação visível (não é pesquisa oculta; a linha de status mostra "🎨 Gerando a imagem no ComfyUI…"), e logo abaixo aparece a figura com uma legenda recolhível (o nome do arquivo e o tamanho; clique para ver o prompt). A figura vem da rota local `GET /api/sessions/<id>/generated/<nome>` (nunca da internet) e aparece de novo ao recarregar o histórico. Clicar nela abre o tamanho real numa aba.
- **O agente e a imagem:** ele não precisa (nem deve) repeti-la em Markdown: a figura já aparece; ele só diz o que gerou e onde ficou. Se o perfil tiver um modelo com visão (o modelo de imagem, ou o próprio agente com `vision`), a imagem gerada é descrita numa chamada isolada (como no `view_image`) e a descrição entra no resultado, para o agente conferir se saiu o que foi pedido e gerar de novo com um prompt melhor. Gerar uma imagem conta como "mostrou uma imagem" para o empurrão de [Visão](#visão-modelos-que-veem-imagens).
- **Rota das imagens geradas:** só nomes simples (letras, números, `.`, `_`, `-`; nada de `/` ou `..`) com extensão de imagem, só arquivos diretamente em `imagens-geradas/` da pasta **daquela** sessão (links para fora são recusados), com o tipo tirado do conteúdo, `X-Content-Type-Options: nosniff` e `Content-Security-Policy: default-src 'none'; sandbox`, e a mesma trava de origem do resto da API.
- **Argumentos da tool:** `prompt` (obrigatório, até 2000 caracteres), `negative_prompt` (opcional; há um padrão: `lowres, blurry, worst quality…`), `width`/`height` (múltiplos de 64, de 512 a 1536; padrão do ⚙) e `seed` (opcional; sem ela, uma aleatória, informada no resultado para repetir).
- **Configurações** (`imagegen` no `settings.json`, pelo ⚙ ou pela API): `enabled` (padrão desligado), `checkpoint`, `width`/`height` (1024), `steps` (25, de 1 a 100), `cfg` (6,5, de 1 a 30) e, só no arquivo ou pela API, `sampler` (`dpmpp_2m`), `scheduler` (`karras`) e `timeout` (300 s, de 30 a 1800). O `PUT /api/settings` com `{"imagegen": {...}}` **mescla** com o que está gravado (diferente da amostragem, que substitui); valores fora da faixa dão 400 em português. `GET /api/imagegen/check` responde `{ok, url, checkpoints, workflow, error?}` (os checkpoints vêm de `GET /models/checkpoints` do ComfyUI ou, em versões antigas, de `/object_info/CheckpointLoaderSimple`).

### Fluxo personalizado (Flux e outros)

O grafo padrão serve para checkpoints completos (SD 1.5/SDXL). Para outro fluxo (Flux, um upscaler, LoRAs), monte-o na interface do ComfyUI, exporte no **formato API** (menu do fluxo → *Export (API)*) e salve como `imagegen_workflow.json` na pasta do harness (ou aponte `IMAGEGEN_WORKFLOW` para ele). O arquivo fica fora do git e longe das tools do agente (como o `settings.json`). Nos textos do fluxo, use os marcadores:

`{{prompt}}` (obrigatório), `{{negative_prompt}}`, `{{width}}`, `{{height}}`, `{{seed}}`, `{{steps}}`, `{{cfg}}`, `{{checkpoint}}`

Um valor que é **exatamente** o marcador (`"seed": "{{seed}}"`, `"width": "{{width}}"`) vira o valor com o tipo certo (número continua número); dentro de um texto maior (`"text": "{{prompt}}, masterpiece"`), entra como texto. A troca é feita no JSON já lido, então aspas e barras no prompt nunca quebram o arquivo. Marcador desconhecido, JSON inválido ou o formato da interface (com `nodes`/`links`) dão erro claro. O fluxo precisa de um nó **SaveImage** (a imagem de saída). Com o arquivo presente, o "Testar conexão" avisa que ele está em uso, e o resultado da tool diz "fluxo personalizado" no lugar de passos/CFG/checkpoint.

## sudo

Quando o comando contém `sudo`, a UI mostra um campo de senha junto do botão **Executar com sudo**. A senha:
- **sempre passa por você**, mesmo com o Modo bypass ou `AUTO_APPROVE=1` ligados (o validador não decide nada sobre sudo);
- vai só para aquela execução, por um pipe lido pelo shim `bin/sudo` (nunca por argumento, variável de ambiente ou arquivo), e depois é descartada;
- não entra no histórico, no `localStorage`, nos eventos nem na saída devolvida ao modelo (se o comando a imprimir, vira `***`).

Limite: enquanto roda, o comando aprovado consegue ler essa senha, como qualquer processo seu. **Leia o comando antes de executar.** O servidor escuta só em `127.0.0.1` por padrão; não exponha `HOST` na rede, porque a senha trafega em HTTP puro. Ele também recusa requisições de outros sites abertos no seu navegador (cabeçalho `Origin` diferente) e de nomes de host que não sejam locais (DNS rebinding).

## Modo bypass (validador)

Marcando **Modo bypass** no painel ⚙, cada `run_command` passa antes por uma segunda chamada ao modelo (`validator.py`) que **não vê a conversa**: só recebe o comando e o workspace, sem tools, temperatura 0, resposta em JSON. O veredito aparece no bloco da tool:

- Comandos com sudo não passam pelo validador (veja acima).
- 🛡 **Seguro**: o comando roda sozinho.
- 🛡 **Recusado**: o comando não roda sozinho; a UI mostra o motivo e pergunta se você quer executar mesmo assim. Se você negar, o agente recebe a recusa e o motivo e pode tentar outra abordagem.
- 🛡 **Incerto** (validador fora do ar ou resposta ilegível): também pergunta a você.

Por padrão usa o mesmo modelo (sem custo extra de VRAM); `VALIDATOR_MODEL` permite usar outro. O validador é uma heurística, **não uma barreira de segurança**: um 8B pode errar, e o texto do comando pode tentar enganá-lo (prompt injection). Combine com o Docker antes de confiar nele sem supervisão. O veredito só aparece ao vivo; ao recarregar a página ele não é restaurado.

## Sessões na interface

Como no Claude Code, a interface trabalha com **sessões**: cada uma é uma conversa ligada a uma **pasta de trabalho**, com o histórico guardado no servidor (`sessions/<id>/history.json`). O navegador não guarda nem reenvia o histórico: ele manda só a mensagem nova para `POST /api/sessions/<id>/chat` e mantém uma cópia local apenas para desenhar a conversa.

- **Barra lateral** (à esquerda; em telas estreitas vira uma gaveta, aberta pelo botão ☰ e fechada clicando no fundo escurecido): o botão **+ Nova sessão** e a lista das sessões, da usada mais recentemente para a mais antiga, com o título (ou "Sem título"), a pasta abreviada (os dois últimos componentes; o caminho completo aparece ao passar o mouse), quando foi usada ("agora", "há 5 min", "há 2 h", "ontem", data) e um ponto pulsando quando a sessão está processando um pedido. A ativa fica destacada.
- **✎ Renomear** e **🗑 Excluir**. Excluir pede confirmação e apaga só o histórico: **a pasta não é apagada** (a confirmação mostra o caminho). Uma sessão processando um pedido não pode ser excluída. Excluir a sessão aberta abre a mais recente que sobrou (ou cria uma nova, se não sobrar nenhuma).
- **Nova sessão**: título opcional (sem título, ela ganha o começo da primeira mensagem) e a pasta: **pasta nova** em `WORKSPACE/` (padrão; o nome vem do título) ou **uma pasta sua**, com sugestões das pastas já usadas. A pasta precisa ser um caminho absoluto ou começar com `~`, e não pode ser `/` nem a sua pasta pessoal inteira; se não existir, é criada. Os erros aparecem no próprio diálogo.
- **Cabeçalho**: o título e a pasta da sessão aberta.
- **Sessão aberta**: fica guardada no navegador (`localStorage`, chave `harness-session`) e é reaberta ao recarregar a página. Se ela não existir mais, abre a mais recente; se não houver nenhuma sessão, uma é criada sozinha (pasta nova) para você poder digitar direto.
- **Trocar de sessão durante um pedido** interrompe o pedido: nada dele aparece na outra sessão. O servidor percebe a desconexão em segundos (inclusive se um comando estiver esperando aprovação, que é negada, ou se o Ollama estiver em silêncio carregando o modelo; veja o vigia em [Sessões (API)](#sessões-api)), grava o que já estava completo e libera a sessão. Ao voltar para uma sessão que ainda está terminando, um aviso aparece e a conversa é recarregada quando ela ficar livre.
- **Uma sessão, um pedido por vez:** se a mesma sessão estiver aberta em outra aba e processando um pedido, enviar nesta mostra "Esta sessão já está processando um pedido (talvez em outra aba)" e devolve o texto para a caixa. Logo depois de um **Parar**, a interface espera alguns segundos pelo servidor antes de reenviar.
- **Outras abas:** ao voltar para a janela, a lista é atualizada e, se a sessão aberta mudou em outra aba, a conversa é recarregada.
- **Migração:** quem usava a versão anterior tinha a conversa no `localStorage` (`harness-agent-history`). Se ela existir e o servidor ainda não tiver nenhuma sessão, a interface cria a sessão **"Conversa importada"** com essa conversa (pasta nova), abre e apaga a chave do navegador.
- O `POST /api/chat` sem estado continua no servidor (os testes usam), mas a interface não o usa mais.

## AGENTS.md

Como o CLAUDE.md/AGENTS.md de outros agentes: um arquivo `AGENTS.md` na **raiz da pasta da sessão** onde o próprio agente anota o contexto geral do projeto (como compilar, rodar e testar, estrutura, decisões e convenções, preferências do usuário para aquele projeto, pendências).

- **Vale por pasta:** o arquivo fica na pasta de trabalho, então todas as sessões que usam a mesma pasta compartilham as anotações; uma sessão com outra pasta não as vê.
- **Entra no prompt de toda mensagem:** o arquivo é lido a cada mensagem e vai para o prompt de sistema na seção "AGENTS.md do projeto (suas anotações sobre esta pasta; podem estar desatualizadas)", depois do ambiente e antes da personalidade do perfil, tanto com o prompt padrão quanto com um personalizado. Limite de **6000 caracteres**: acima disso entra o começo, com uma nota dizendo que o resto está no arquivo (o modelo pode usar `read_file`). Arquivo ilegível ou binário é ignorado em silêncio; pasta que não existe não é lida.
- **Quando o agente escreve:** o prompt padrão manda ler a seção que importa antes de começar e usar a tool `project_notes {section, text}` ao descobrir algo duradouro. Ela não pede aprovação, escreve só nesse arquivo (o caminho é sempre `<pasta>/AGENTS.md`, com as mesmas travas das outras tools de arquivo) e acrescenta `- <texto>` ao fim da seção `## <section>` (sem diferenciar maiúsculas e acentos; cria a seção se faltar e não duplica um item igual). Na primeira escrita cria o arquivo com o modelo: Visão geral, Como rodar e testar, Estrutura, Decisões e convenções, Pendências. A nota vale a partir do pedido seguinte (desde a E10 o prompt de sistema não muda dentro de um pedido; no pedido atual o modelo tem a própria chamada e o resultado). Para corrigir uma anotação errada o agente edita o arquivo.
- **Limites:** item de até 300 caracteres, em uma linha (quebras viram espaço); arquivo de até 20 000 caracteres pela tool (acima disso ela recusa e pede para resumir); até 50 000 caracteres pelo editor.
- **Na interface:** o botão **AGENTS.md** no cabeçalho da sessão (com um • quando o arquivo existe) abre um diálogo para ver e editar; salvar vazio apaga o arquivo. API: `GET /api/sessions/<id>/agents-md` devolve `{path, content, exists}` e `PUT` com `{content}` grava (404 sessão inexistente, 400 corpo inválido ou grande demais; passam pela trava de origem).
- **Privacidade:** o arquivo fica na sua pasta e entra só no prompt enviado ao Ollama local. O prompt padrão proíbe anotar senhas, tokens, chaves, dados pessoais ou conteúdo sensível, mas é uma orientação ao modelo: confira o conteúdo e não ponha segredos nele. Se a pasta for um repositório, o arquivo pode acabar no git. Como o conteúdo vai para o prompt, trate-o como texto não confiável vindo de quem escreveu (inclusive de páginas lidas pelo agente).

## Sessões (API)

As ferramentas de arquivo nunca alcançam os dados privados do harness (`sessions/`, `profiles/`, `system_prompt.md`), mesmo que a pasta da sessão os contenha, por exemplo ao abrir a própria pasta do harness como sessão. Se a conexão do navegador cair enquanto um comando espera aprovação (Parar, troca de sessão, aba fechada), o servidor nega a aprovação em segundos e libera a sessão.

**Vigia de desconexão.** Durante cada pedido, uma thread do servidor confere a cada 0,5 s se o navegador ainda está conectado. Se ele saiu, o vigia corta a conexão com o Ollama em andamento (um `shutdown` no socket, que acorda a leitura bloqueada), mesmo que o Ollama ainda não tenha mandado nada (carregando o modelo, lendo um prompt longo). Isso conta como **Parar**: a pergunta e as mensagens completas ficam no histórico, sem evento de erro. Um `run_command` que já está rodando não é morto: termina no timeout dele e o pedido acaba logo depois. O vigia termina junto com o pedido.

Como no Claude Code, cada **sessão** é uma conversa ligada a uma **pasta de trabalho**, e o histórico vive no servidor. A interface usa esta API (veja [Sessões na interface](#sessões-na-interface)); o `POST /api/chat` sem estado continua existindo, por compatibilidade.

**Modelo de dados.** Cada sessão é uma pasta em `sessions/` (mude com `SESSIONS_DIR`; fica fora do git):

```
sessions/20261013-205012-ab12cd/meta.json      {"id", "title", "folder", "created", "updated", "messages"}
sessions/20261013-205012-ab12cd/history.json   lista de mensagens no formato do /api/chat ({role, content, tool_calls?, tool_name?})
```

- O `id` é a data-hora UTC da criação mais 6 hex aleatórios: ordena no tempo e só tem dígitos, hífen e `a-f`. Todo id vindo de fora passa por uma regex estrita e precisa cair direto dentro de `sessions/`; qualquer outra coisa é recusada (400).
- `created`/`updated` são ISO 8601 em UTC com microssegundos (`2026-10-13T20:50:12.123456+00:00`). `messages` é a contagem de mensagens do histórico. As respostas da API incluem também `busy` (há um pedido em andamento).
- Toda escrita é atômica (arquivo temporário na mesma pasta + `os.replace`): uma queda no meio deixa o arquivo antigo inteiro, nunca metade.

**Pasta da sessão (`folder`).**
- Sem pasta informada: cria uma pasta **nova** em `WORKSPACE/<slug do título>` (ou `sessao`), com sufixo `-2`, `-3`… se o nome já existir.
- Informada: aceita `~`, precisa ser absoluta e é normalizada (links e `..` resolvidos). São recusadas a raiz do sistema (`/`), a sua pasta pessoal inteira (`~`), qualquer coisa dentro de `SESSIONS_DIR` e um caminho que exista e não seja pasta. Se não existir, é criada (com os pais).
- Várias sessões podem usar a mesma pasta. As tools de arquivo ficam confinadas a ela (a mesma checagem `_safe_path` do workspace), e `run_command` começa nela.
- **Apagar uma sessão apaga só `sessions/<id>`, nunca a pasta de trabalho.**

**Endpoints** (todos com a mesma trava de origem do resto da API; erros como `{"error": "..."}` em português):

| método e caminho | corpo | resposta |
|---|---|---|
| `GET /api/sessions` | | `{"sessions": [meta...]}`, por `updated` decrescente |
| `POST /api/sessions` | `{title?, folder?, history?}` | 201 com a meta; 400 se algo for inválido |
| `GET /api/sessions/<id>` | | `{"meta", "history"}`; 404 se não existe |
| `PUT /api/sessions/<id>` | `{title}` | renomeia (uma linha, até 120 caracteres; vazio = título automático no próximo pedido) |
| `DELETE /api/sessions/<id>` | | apaga a sessão; 409 se houver pedido em andamento |
| `POST /api/sessions/<id>/chat` | `{message, profile?, bypass?, think?, model?}` | o mesmo stream SSE do `/api/chat` (`review`, de clientes antigos, é ignorado) |

O `history` do `POST /api/sessions` serve só para importar a conversa antiga do navegador: precisa ser uma lista de mensagens com `role` `user`, `assistant` ou `tool` e `content` texto, até 2 MB.

**Como o chat de uma sessão grava o histórico.**
- O servidor carrega o histórico, acrescenta a mensagem do usuário e grava antes de chamar o modelo, que roda com a pasta da sessão como workspace. Perfil, modelo, raciocínio, bypass, aprovação de comandos e sudo funcionam igual ao `/api/chat` (é o mesmo código).
- **Gravação incremental:** cada mensagem completa (resposta do assistente, chamada de tool, resultado de tool) é gravada **antes** de ir para o cliente. Se o navegador fechar a conexão ("Parar", troca de sessão, aba fechada), o que já terminou está salvo.
- **No fim** (inclusive numa desconexão ou erro), sai do fim do histórico qualquer chamada de tool sem todos os resultados, como o navegador já fazia. Se o pedido terminou com erro sem nenhuma mensagem completa, a pergunta também sai (pergunta sem resposta não fica no contexto). Uma desconexão não conta como erro: a pergunta fica.
- Se a sessão não tem título, ela ganha o começo da primeira mensagem (até 60 caracteres, numa linha).
- **Um pedido por vez em cada sessão:** um segundo `POST .../chat` na mesma sessão enquanto o primeiro roda recebe **409** sem abrir o stream (o mesmo vale para apagar a sessão). Sessões diferentes rodam em paralelo. Renomear durante um pedido é permitido.

## Configuração (variáveis de ambiente)

`COMFYUI_URL` (`http://127.0.0.1:8188`; só loopback), `IMAGEGEN_WORKFLOW` (`./imagegen_workflow.json`), `OLLAMA_URL` (`http://localhost:11434`), `MODEL` (`qwen3:8b`), `NUM_CTX` (`8192`), `THINK` (`1`; `0` desliga o raciocínio), `WORKSPACE` (`./workspace`; também é onde nascem as pastas novas de sessão), `PROFILES_DIR` (`./profiles`), `SESSIONS_DIR` (`./sessions`), `AUTO_APPROVE` (`0`), `VALIDATOR_MODEL` (= `MODEL`), `WEB` (`1`), `SEARXNG_URL`, `TOR` (`1`; `0` deixa o modo Tor desligado por padrão), `TOR_SOCKS` (`127.0.0.1:9050`), `SETTINGS_FILE` (`./settings.json`: Tor e amostragem), `PROSPECCAO_DIR` (`./prospeccao`: planilha de leads e catálogo), `HOST`, `PORT`.

`NUM_CTX` importa: o padrão do Ollama é 4096 tokens, pouco para loops de agente. Em 8 GB de VRAM, 12288 com o Qwen3 8B Q4 já joga parte do modelo na CPU (confira a coluna `PROCESSOR` do `ollama ps`, o ideal é `100% GPU`), por isso o padrão é 8192. Com `OLLAMA_FLASH_ATTENTION=1` e `OLLAMA_KV_CACHE_TYPE=q8_0` no serviço do Ollama dá para subir o contexto.

## Testes

```bash
python3 -m unittest discover -s tests   # backend (tools, agente, perfis, sessões, servidor, AGENTS.md, qualidade do texto)
node --test tests/markdown.test.mjs      # renderizador de Markdown
```

Os testes e2e (`tests/e2e/`) sobem o servidor com um Ollama falso programável (`tests/e2e/fixture.py`) e dirigem a interface num Chromium real. Entram no `unittest discover` acima, mas precisam de `pip install playwright` e de um Chromium (`playwright install chromium`, ou um já instalado: o fixture usa `/opt/pw-browsers/chromium` quando existir). Sem o pacote `playwright`, são pulados.

As sessões na interface (`tests/e2e/test_sessions_ui.py`) são testadas de ponta a ponta: criar (pasta nova, pasta informada e erro de pasta inválida), mensagens indo para o `history.json` certo, renomear, excluir mantendo a pasta, troca de sessão no meio de um pedido lento, recarregar a página, migração do `localStorage` antigo, criação automática, 409 com duas abas e a gaveta em tela estreita.

A qualidade do texto e o vigia (`tests/test_quality.py`) são testados com o Ollama falso: as opções de amostragem que chegam ao Ollama (e as que não chegam ao validador), o filtro de eco no que é emitido e gravado, e um Ollama que fica 15 s calado (antes e depois dos cabeçalhos) enquanto o cliente desconecta: a sessão tem de ficar livre em poucos segundos, com a pergunta no histórico e sem thread do vigia sobrando.

A robustez do loop (E10) está em `tests/test_loop.py` (prompt idêntico entre passos, frases de anúncio e de permissão positivas e negativas, resposta final no limite, repetição, erros seguidos, erro de formato do Ollama, fallback XML, raciocínio devolvido e uma bateria de modelos "adversários" que precisa terminar em até `max_steps` + 1 chamadas) e em `tests/e2e/test_loop_ui.py` (anúncio → lembrete → tool → resposta; limite de passos → resumo + aviso). A busca segura está em `tests/test_safesearch.py`.

A visão (`tests/test_vision.py`, `tests/e2e/test_vision_ui.py` e `tests/e2e/test_profile_models_ui.py`) é testada com um Ollama falso com e sem `vision` (e com erro no `/api/show`), com o modelo de imagem do perfil (chamada isolada, cache, recaídas) e os seletores filtrados do diálogo de perfis e com a rede do `web.fetch_image` falsa: a imagem chega em base64 ao Ollama e nunca ao `history.json`, as URLs vistas valem no `show_image`, a conferência respeita os limites e a janela, formatos não suportados dão erro claro, e os blocos ficam ocultos como pesquisa.

O juiz que olha a imagem (E11) está em `tests/test_vision.py` (o juiz recebe a imagem e o pedido, um item ausente no checklist reprova, a evidência aparece no resultado, JSON inválido ou falha aceitam, cache por imagem e pedido; perguntas do `view_image` respondidas, limite de 3, falhas viram "(sem resposta)"; a descrição não imita as marcas do sistema) e em `tests/e2e/test_vision_ui.py` (o bloco ✓/✗ com a evidência e as perguntas, também depois de recarregar).

A imagem certa (E9) também está em `tests/test_vision.py` (juiz: imagem que combina é aceita sem rodada extra, a que não combina leva a outra busca em loop, URL reprovada nunca volta, rodadas esgotadas tiram a imagem da resposta, juiz que falha aceita, cache; empurrão "não mostrou as imagens" e "mostrou menos que o pedido"; o loop inteiro cabendo em 8k) e em `tests/e2e/test_vision_ui.py` (a primeira imagem é reprovada e some, a final aparece, o bloco "O modelo viu" mostra a avaliação, a narração da pesquisa fica oculta). A busca no DuckDuckGo Imagens (`DuckDuckGoImagesTests` em `tests/test_tools.py`) é testada com uma resposta gravada do `i.js`: o token `vqd` em vários formatos, campos faltando, SVG filtrado, PNG/JPEG primeiro, o `Referer` fixo e a queda para o Bing quando o DuckDuckGo falha.

A geração de imagens (`tests/test_imagegen.py` e `tests/e2e/test_imagegen_ui.py`) é testada com um ComfyUI falso (`FakeComfy` no `tests/e2e/fixture.py`, que imita `/prompt`, `/history`, `/view`, `/free`, `/interrupt`, `/queue` e `/models/checkpoints`): o fluxo completo e a ordem das chamadas (ComfyUI conferido, Ollama descarregado, `/prompt`, `/history`, `/view`, `/free`), checkpoint inexistente, erro de execução, tempo esgotado, desconexão do navegador (`/interrupt`), URL fora do loopback, os marcadores do fluxo personalizado (com aspas e barras no prompt), a rota das imagens geradas (nomes com `..`, links, outra sessão, origem de fora), a tool só com a opção ligada, as configurações (400) e, no navegador, a figura aparecendo e continuando depois de recarregar.

O modo Tor é testado sem Tor de verdade (`tests/test_tor.py` e `tests/e2e/test_tor_ui.py`): um servidor SOCKS5 falso local registra o handshake e encaminha tudo para um site de teste, e os testes falham se houver DNS local para o site ou qualquer conexão fora do SOCKS. O fixture dos e2e começa com o Tor desligado (`settings.json` temporário).
