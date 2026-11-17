# Plano: o Harness como agente de prospecção da Scorpion Bits

Objetivo: transformar o Harness em um agente que **encontra possíveis clientes, organiza numa planilha, prepara o contato (e-mail/WhatsApp) e alimenta o setor Comercial do HUB**, sem perder os princípios do projeto (local, privado, aprovação humana).

As etapas continuam a numeração do `PLANO.md` (E14 em diante) e seguem as mesmas regras: só stdlib, textos em pt-BR, README atualizado, testes e commit por etapa.

---

## 1. O que a Scorpion Bits vende (e para quem)

O agente só prospecta bem se souber o que oferecer a cada tipo de cliente. Esta tabela vira o **catálogo** que o modo prospecção recebe no prompt (seção E14).

| Linha | Formato | Público final | Quem paga (cliente-alvo) | Alcance |
|---|---|---|---|---|
| **Cursos de desenvolvimento de jogos** (programação, arte, game design, áudio) | presencial | infantil, adolescente, adulto | escolas particulares (extracurricular/contraturno), secretarias de educação (contraturno, Escola em Tempo Integral), Sesc/Senac, ONGs e projetos sociais, colônias de férias, pais (B2C) | Araraquara e região (Matão, São Carlos, Ibaté, Américo Brasiliense, Rincão, Gavião Peixoto…) |
| | online / EAD | todas as idades | plataformas (DIO, Kultivi, Udemy, Alura…), escolas de programação infantil (parceria de conteúdo), universidades EAD, institutos federais, venda direta (Hotmart/própria) | Brasil |
| **Game jams, oficinas, vivências e palestras** | presencial ou online | jovens, universitários, empresas | Sesc, universidades, FATEC/ETEC, IFs, prefeituras, eventos de tecnologia, empresas (jam corporativa / team building) | região + capitais |
| **Jogos sob encomenda** (serious games, advergames, gamificação, simuladores) | projeto | — | empresas da região (agro, cítricos, usinas, indústria), agências de publicidade, editoras educacionais, saúde (clínicas de terapia/TEA), museus, órgãos públicos, Corpo de Bombeiros | Brasil |
| **SaaS e sites** | projeto / assinatura | — | pequenas empresas sem site ou com site ruim, startups da incubadora, escolas, clínicas | Brasil (foco regional primeiro) |
| **Arte para jogos** (2D, isométrica, personagens, UI) | outsourcing | — | estúdios indie e publishers do Brasil e de fora (Discord, ArtStation, X, LinkedIn) | Brasil e exterior |
| **Editais e fomento** (não é cliente, mas é receita) | inscrição | — | ProAC, PNAB/Aldir Blanc, Lei Rouanet, Ancine/FSA, FAPESP PIPE, Finep, Sebrae, editais municipais | SP e federal |

> Preços de referência (Game Jam, valor/hora de curso, vivência…) ficam **no arquivo local** `prospeccao/catalogo.md` (fora do git), copiados do HUB. Não vão para o repositório.

### O que já existe no HUB (para não repetir)
- O Comercial já tem ~40 organizações e o funil `Lead → Contato feito → Reunião → Proposta → Negociação → Ganho/Perdido`, com os tipos `escola, universidade, sesc, governo, empresa, plataforma, estudio, ong, clinica, incubadora, outro` e as ofertas `game_jam, curso, oficina, palestra, arte, desenvolvimento, parceria, edital, outro`.
- **A planilha do agente usa exatamente esses valores**, para a importação no HUB ser direta.
- A maior parte do funil atual é educação na região. As linhas **menos exploradas** são: jogos sob encomenda para empresas, sites/SaaS, arte para estúdios, cursos online B2C e editais. É onde o agente rende mais.

---

## 2. Como o agente deve funcionar (decisões de arquitetura)

1. **O código conduz, o modelo julga.** O Qwen3 8B com 8k de contexto se perde numa pesquisa longa. Por isso a prospecção em lote (E16) é um *pipeline* no servidor: o código roda a lista de buscas, baixa as páginas e chama o modelo **uma vez por página**, numa chamada curta e isolada (como o `validator.py`), que só extrai e classifica em JSON. O loop de chat continua para pedidos pontuais ("ache 5 escolas em Matão").
2. **Pontuação feita pelo código**, não pelo modelo: regras fixas (tipo × oferta × cidade × tem contato × evidência), para ser estável e explicável.
3. **Nada sai em nome da Scorpion sem um humano aprovar.** O agente pesquisa e escreve rascunhos; enviar é sempre um clique de alguém (como o `sudo` hoje).
4. **Privacidade e LGPD.** Só dados **institucionais e públicos** (e-mail do site, telefone da secretaria, página de contato). Nada de raspar perfis pessoais. Todo lead guarda a **URL de onde o contato veio** (base legal: legítimo interesse B2B). Todo e-mail tem descadastro, e quem pede sai da lista para sempre (`opt_out`).
5. **Rede.** Pesquisa continua pelo `web.py` (com Tor). O envio de e-mail e a sincronização com o HUB **não podem** ir pelo Tor (o Gmail bloqueia, e o remetente é a própria Scorpion): viram saídas novas, explícitas, documentadas na tabela de Privacidade do README, desligadas por padrão.

---

## 3. A planilha de leads

Arquivo local `prospeccao/leads.csv` (UTF-8 com BOM, separador `;`, abre direto no LibreOffice/Excel/Google Planilhas). Fora do git e fora do alcance de `read_file`/`write_file`: só as tools de leads mexem nele.

| coluna | exemplo | quem preenche |
|---|---|---|
| `id` | `L0042` | código |
| `encontrado_em` | `2026-11-17` | código |
| `nome` | Colégio X | modelo |
| `tipo` | `escola` (enum do HUB) | modelo, validado |
| `segmento` | escola particular · fundamental II | modelo |
| `cidade` / `uf` | Matão / SP | modelo |
| `alcance` | `presencial` · `online` | código (pela cidade) |
| `oferta` | `curso` (enum do HUB) | modelo, validado |
| `publico` | infantil · adolescente · adulto · corporativo | modelo |
| `oportunidade` | "Extracurricular de jogos no contraturno 2027" | modelo |
| `evidencia` | "Tem robótica no contraturno, não tem jogos" | modelo |
| `site`, `email`, `telefone`, `whatsapp`, `instagram`, `linkedin` | | modelo, validados (formato) |
| `contato_nome`, `contato_cargo` | coordenação pedagógica | modelo (só se público) |
| `fonte` | URL da página | código (obrigatório) |
| `score` | 0–100 | código |
| `etapa` | `lead` · `contato` · … (enum do HUB) | humano / código |
| `proximo_passo`, `prazo` | | humano / modelo |
| `ultimo_contato`, `canal` | | código (ao enviar) |
| `opt_out` | sim/não | código |
| `no_hub` | sim/não | código (E19) |
| `obs` | | livre |

---

## 4. Etapas

| # | Etapa | Status |
|---|---|---|
| E14 | Catálogo + planilha de leads (tools `salvar_lead` e `buscar_leads`) | ⏳ |
| E15 | Modo Prospecção (perfil, roteiros por segmento, pontuação) | ⏳ |
| E16 | Pesquisa em lote + Caixa de leads na interface | ⏳ |
| E17 | Rascunhos de contato (e-mail e WhatsApp) | ⏳ |
| E18 | Envio de e-mail com aprovação (SMTP) e leitura de respostas (IMAP, opcional) | ⏳ |
| E19 | Sincronização com o setor Comercial do HUB | ⏳ |
| E20 | Vigias: editais, follow-ups atrasados e novas oportunidades | ⏳ |

### E14. Catálogo + planilha de leads
- `prospeccao.py` (novo): ler/gravar o CSV com escrita atômica, validar enums (`tipo`, `oferta`, `etapa` iguais aos do HUB), e-mail, telefone BR, URL.
- **Deduplicação** por domínio do site, e-mail, telefone normalizado e nome+cidade normalizados. Lead repetido não é criado: a tool responde "já existe (L0012)" e oferece complementar os campos vazios.
- Tool `salvar_lead {nome, tipo, cidade, oferta, oportunidade, evidencia, fonte, …}`: `fonte` obrigatória e tem de ser uma URL que veio de busca/página nesta sessão (mesma ideia da trava de URLs de imagens: evita contato inventado).
- Tool `buscar_leads {texto?, tipo?, cidade?, etapa?}`: devolve uma lista compacta (para não estourar o contexto).
- `prospeccao/catalogo.md`: serviços, públicos, preços de referência e diferenciais. Entra no prompt como o AGENTS.md (dados, não regras).
- `prospeccao/` entra no `.gitignore` e no `agent.protected_paths`.
- Botão **Baixar planilha** (CSV) na interface.
- **Pronto quando:** salvar o mesmo lead duas vezes não duplica; enum errado dá erro claro; lead sem `fonte` válida é recusado; testes unitários.

### E15. Modo Prospecção
- Perfil "Prospecção" com prompt próprio e um roteiro fixo e curto, que o 8B consegue seguir: **buscar → abrir o site → confirmar que existe e é da cidade → achar o contato institucional → `salvar_lead` → próximo**. Um lead por vez; no máximo N por pedido.
- **Roteiros por segmento** (`prospeccao/roteiros/*.md`, editáveis): consultas prontas e sinais de oportunidade. Exemplos:
  - *Escolas particulares:* "colégio particular {cidade}", páginas de "extracurricular", "contraturno", "robótica", "maker". Sinal: já vende extracurricular de tecnologia, mas não de jogos.
  - *Prefeituras:* "secretaria de educação {cidade}", "escola em tempo integral {cidade}", "contraturno". Sinal: programa de tempo integral, chamamento público.
  - *Empresas para jogos sob encomenda e gamificação:* indústrias, agro, cooperativas e usinas da região; "treinamento", "integração de funcionários", "segurança do trabalho", "NR". Sinal: área de T&D, programa de treinamento.
  - *Sites/SaaS:* negócios locais que só têm Instagram ou site quebrado/antigo. Sinal: link "site" que aponta para o Instagram, ou site sem HTTPS.
  - *Arte para jogos:* estúdios indie com jogo anunciado na Steam ou em campanha; "procura-se artista", vagas freelance.
  - *Cursos online:* plataformas que publicam "seja instrutor"/"parceiros"; escolas de programação infantil.
  - *Saúde:* clínicas de terapia ocupacional, TEA, fonoaudiologia (jogos terapêuticos).
- **Pontuação (código):** encaixe tipo×oferta, presencial dentro da região ou online, contato institucional achado, evidência de orçamento (programa, edital, área de T&D), tamanho. Nota de 0 a 100, com o motivo de cada ponto.
- Fontes abertas que vale a pena usar: **Catálogo de Escolas do INEP** (escolas por município, com endereço e telefone), **dados abertos de CNPJ** (empresas por CNAE e cidade), portais de transparência e **Diários Oficiais** (chamamentos públicos), agenda do Sesc.

### E16. Pesquisa em lote + Caixa de leads
- `POST /api/prospeccao/lote {segmento, cidades[], limite}`: o servidor gera as consultas a partir do roteiro, roda as buscas pelo `web.py`, baixa até K páginas e, para cada uma, faz uma chamada isolada ao modelo: "é um potencial cliente? extraia os campos em JSON". Progresso em SSE; dá para cancelar.
- Os resultados não vão direto para a planilha: caem na **Caixa de leads**, uma aba na interface com cartões (nome, cidade, oportunidade, evidência, contato, nota, link da fonte) e os botões **Aprovar** / **Descartar** / **Editar**. Aprovar grava na planilha; descartar grava o domínio numa lista de ignorados (não volta no próximo lote).
- Limites: buscas por minuto, páginas por lote, tempo total. Respeita o 🌐 (internet desligada = lote recusado).
- **Pronto quando:** um lote "escolas particulares em Matão" roda do começo ao fim com o Tor ligado, sem duplicar o que já está na planilha nem o que já está no HUB (lista exportada, E19).

### E17. Rascunhos de contato
- Modelos por segmento × oferta em `prospeccao/modelos/` (assunto, corpo, assinatura, link do portfólio), com variáveis (`{nome}`, `{cidade}`, `{gancho}`).
- Tool `rascunhar_contato {lead, canal: email|whatsapp, objetivo: primeiro_contato|follow_up|proposta}`: o modelo escreve só o **gancho** personalizado (1 ou 2 frases a partir da `evidencia`); o resto vem do modelo de texto. Isso segura a qualidade do 8B.
- Na interface: o rascunho fica editável, com os botões **Copiar**, **Abrir no e-mail** (`mailto:`) e **Abrir no WhatsApp** (`https://wa.me/55…?text=…`). Uma pessoa envia; o agente nunca envia WhatsApp nem mensagens no LinkedIn (os termos de uso proíbem automação e as contas são bloqueadas).
- Regras de texto: curto (até 120 palavras), um único pedido claro ("posso mandar a proposta?" / "15 minutos na semana que vem?"), sem anexo no primeiro e-mail, descadastro no rodapé.

### E18. Envio de e-mail com aprovação
- `mailer.py` com `smtplib`/`ssl` da stdlib. Conta própria de prospecção (ex.: `contato@` no domínio da Scorpion), senha de app guardada fora do alcance das tools, como o `settings.json`.
- **Cada envio passa pelo botão Permitir**, como o `run_command`, mostrando o destinatário, o assunto e o corpo. Não há modo bypass para e-mail.
- Travas no código: limite diário (começar com 20–30), envio só em dia útil das 8h às 18h, intervalo aleatório entre os envios, nunca para `opt_out`, nunca duas vezes o mesmo primeiro contato, cadência de follow-up de no máximo 2 (D+4 e D+10).
- Ao enviar: grava `ultimo_contato`, `canal`, `etapa=contato` e o próximo passo (follow-up com data).
- **IMAP (opcional):** lê as respostas da caixa, liga cada uma ao lead pelo endereço e marca "respondeu". Pedidos de descadastro viram `opt_out` automaticamente.
- Antes de ligar: configurar **SPF, DKIM e DMARC** no domínio e aquecer a caixa aos poucos. Sem isso, os e-mails caem no spam.
- README: nova linha na tabela de Privacidade ("SMTP/IMAP: direto, sem Tor, só com o envio ligado").

### E19. Sincronização com o HUB
- Hoje o HUB fala MCP. Duas opções:
  1. **Imediata, sem código:** exportar a planilha e pedir ao Claude (que tem o conector do HUB) para importar: `comercial_criar_cliente` + `comercial_criar_oportunidade` com próximo passo e data, e `comercial_registrar_contato` para os envios.
  2. **No Harness:** um cliente MCP mínimo em stdlib (JSON-RPC por HTTP) ou um endpoint REST do HUB, com token. Botão **Enviar ao HUB** nos leads aprovados; puxa a lista de clientes do HUB para deduplicar antes de pesquisar.
- O token do HUB fica fora do git e fora das tools. A saída nova é documentada e desligada por padrão.

### E20. Vigias
- Agendador simples no servidor (só com o Harness aberto) ou um `cron` que chama a API:
  - **Editais (semanal):** ProAC, PNAB, Rouanet/Salic, Ancine, FAPESP, Finep, Sebrae, prefeituras da região. Edital novo vira um item na Caixa com o prazo.
  - **Follow-ups (diário):** leads com prazo vencido ou sem próximo passo; propõe o rascunho do follow-up.
  - **Novas oportunidades (semanal):** roda o lote de 1 ou 2 segmentos, alternando.
- Resumo na abertura do Harness: "3 follow-ups atrasados, 1 edital novo, 12 leads na Caixa".

---

## 5. Coisas que faltavam na lista (complementos)

- **Sazonalidade:** escolas fecham o extracurricular entre outubro e fevereiro (agora é a hora para 2027); o Sesc fecha a programação do ano seguinte no 2º semestre; dezembro e janeiro são **colônia de férias** (oficina de jogos nas férias é uma oferta fácil para pais e escolas); editais concentram-se no 1º semestre.
- **B2C (pais e alunos):** campanhas no Instagram com página de inscrição para as turmas presenciais em Araraquara e os cursos online. O agente pode ajudar com o público e os textos, cruzando com os números reais do `marketing_redes` do HUB.
- **Indicações:** cada cliente ganho vira pedido de indicação (as pontes atuais, como professores e Sebrae, já foram as melhores fontes).
- **Portfólio por segmento:** uma página ou PDF curto para cada público (escola, empresa, estúdio), para colocar no link do e-mail. Sem isso, a taxa de resposta cai muito.
- **Métricas:** taxa de resposta por segmento e por modelo de e-mail, tempo médio em cada etapa e conversão do funil, para saber onde vale insistir.
- **Parcerias de revenda:** agências de publicidade e software houses da região revendendo jogos e gamificação para os clientes delas.
- **Exterior:** arte para jogos e desenvolvimento em inglês (estúdios da Europa e dos EUA), cobrando em dólar.

---

## 6. Ordem sugerida

1. **Já, sem código:** criar o `catalogo.md` com os preços do HUB e usar o Harness como está (web_search + fetch_url) com um perfil "Prospecção" e um prompt de roteiro. Os leads achados são importados no HUB pelo Claude.
2. **E14 + E15** (a planilha e o modo prospecção): já tornam o agente útil e seguro.
3. **E17** (rascunhos): resolve o gargalo de escrever as mensagens.
4. **E16** (lote + Caixa): escala a pesquisa.
5. **E19** (HUB) e **E18** (envio), só depois do domínio configurado.
6. **E20** (vigias).
