---
title: Início Rápido
description: Comece a usar OpenJarvis em minutos
search:
  boost: 3
---

# Início Rápido

!!! tip "Executando comandos `jarvis`"
    Cada exemplo `jarvis ...` abaixo assume que você tenha ativado o venv do projeto
    (`source .venv/bin/activate`) ou está prefixando cada comando com `uv run`. Um
    `jarvis init --preset ...` bare de um clone fresco falhará com `command not found`.

## O que você pode construir

OpenJarvis é um framework de assistente de IA modular. Aqui está o que desenvolvedores constroem com ele:

=== "Chat com Qualquer Modelo"

    ```bash
    jarvis ask "Explique entrelaçamento quântico" -m qwen3.5:4b   # use qwen3.5:9b ou maior em GPU
    ```

=== "Agente + Ferramentas"

    ```bash
    jarvis ask --agent orchestrator --tools calculator,web_search "Qual é o PIB da França em USD?"
    ```

=== "Indexar Docs & Perguntar"

    ```bash
    jarvis memory index ./docs/
    jarvis ask "Como configuro a engine?"
    ```

    !!! warning "Requer extensão Rust"
        `jarvis memory index` e `jarvis memory search` importam `openjarvis_rust`. Se você
        pulou o passo `uv run maturin develop -m rust/crates/openjarvis-python/Cargo.toml`
        em [Instalação](installation-ptbr.md), estes comandos falham com
        `ModuleNotFoundError: No module named 'openjarvis_rust'`. Construa a extensão
        uma vez e qualquer preset (incluindo `deep-research`) funcionará.

=== "SDK Python de 5 linhas"

    ```python
    from openjarvis import Jarvis
    with Jarvis() as j:
        print(j.ask("Olá!"))
    ```

=== "Servidor de API"

    ```bash
    jarvis serve --port 8000
    # Agora use qualquer cliente compatível com OpenAI
    ```

=== "Morning Digest"

    ```bash
    cp configs/openjarvis/examples/morning-digest-mac.toml ~/.openjarvis/config.toml
    jarvis connect gdrive       # um fluxo OAuth para Gmail, Calendário, Tarefas
    CARTESIA_API_KEY="..." jarvis digest --fresh
    # Reproduz um briefing diário falado com seu email, calendário, saúde e notícias
    ```

=== "Deep Research"

    ```bash
    jarvis init --preset deep-research --force
    jarvis memory index ~/Documents/papers/
    jarvis ask "Resuma todos os documentos sobre arquiteturas de transformador"
    # Busca multi-hop em seus docs indexados com citações
    ```

=== "Assistente de Código"

    ```bash
    jarvis init --preset code-assistant --force
    jarvis ask "Escreva um script Python que parse arquivos CSV"
    # Agente orquestrador com execução de código, I/O de arquivo e acesso shell
    ```

=== "Monitor Agendado"

    ```bash
    jarvis init --preset scheduled-monitor --force
    jarvis memory index ~/Documents/
    jarvis scheduler start
    jarvis scheduler create \
      --prompt "Verificar novos emails sobre Projeto X" \
      --schedule "0 9 * * 1-5" --agent operative
    # Agente persistente que roda em agendamento cron
    ```

Para padrões completos copy-paste, veja [Code Snippets](snippets-ptbr.md).

## Configs Iniciais

Copie uma destas para `~/.openjarvis/config.toml` para obter uma configuração pré-configurada:

| Config | Para | O que faz |
|--------|------|----------|
| [`chat-simple.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/chat-simple.toml) | Qualquer máquina | Chat leve, sem ferramentas -- setup mais simples |
| [`code-assistant.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/code-assistant.toml) | Qualquer máquina | Agente orquestrador com execução de código, I/O de arquivo, shell |
| [`deep-research.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/deep-research.toml) | Qualquer máquina | Pesquisa multi-hop em documentos indexados com citações |
| [`scheduled-monitor.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/scheduled-monitor.toml) | Qualquer máquina | Agente operative persistente em agendamento cron |
| [`morning-digest-mac.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/morning-digest-mac.toml) | Mac (Apple Silicon) | Briefing diário falado de email, calendário, saúde, notícias |
| [`morning-digest-linux.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/morning-digest-linux.toml) | Linux / Servidor GPU | Mesmo, com suporte vLLM |
| [`morning-digest-minimal.toml`](https://github.com/open-jarvis/OpenJarvis/blob/main/configs/openjarvis/examples/morning-digest-minimal.toml) | Qualquer máquina | Apenas Gmail + Calendário |

Ou gere uma config com digest incluído:

```bash
jarvis init --digest
```

Este guia percorre os workflows principais do OpenJarvis: app de navegador, CLI, SDK Python, agentes com ferramentas, memória, benchmarks e servidor de API.

!!! info "Pré-requisitos"
    Certifique-se de ter [instalado OpenJarvis](installation-ptbr.md) e tenha pelo menos um backend de inferência rodando (ex: `ollama serve`).

## App de Navegador

A forma mais rápida de experimentar OpenJarvis é a UI de chat completa rodando em seu navegador:

```bash
git clone https://github.com/open-jarvis/OpenJarvis.git
cd OpenJarvis
./scripts/quickstart.sh
```

Isso inicia o servidor de API backend e um frontend React em [http://localhost:5173](http://localhost:5173).
Você obtém uma interface tipo ChatGPT com respostas em streaming, uso de ferramentas, monitoramento de energia e um dashboard de telemetria — tudo rodando localmente em seu hardware.

Busca na web funciona sem configuração: consultas vão para o nível keyless gratuito da You.com,
que tem rate limit por IP e não precisa de signup. Para aumentar esses
limites, ou usar Tavily, Serply ou Firecrawl em vez disso, adicione `YOUDOTCOM_API_KEY`,
`TAVILY_API_KEY`, `SERPLY_API_KEY` ou `FIRECRAWL_API_KEY` em
**Settings → Tools → Web Search** após a app iniciar, ou exporte um antes de
iniciar quickstart:

```bash
export YOUDOTCOM_API_KEY="..."   # chave gratuita: https://you.com/platform
export SERPLY_API_KEY="..."      # nível gratuito: https://serply.io
export FIRECRAWL_API_KEY="..."   # nível gratuito: https://www.firecrawl.dev/app/api-keys?utm_source=openjarvis&utm_medium=integration
./scripts/quickstart.sh
```

Defina `OPENJARVIS_WEB_SEARCH_ENGINE` para escolher uma engine explicitamente — `youcom`,
`tavily`, `serply`, `firecrawl` ou `duckduckgo`. O padrão, `auto`, usa
Tavily quando `TAVILY_API_KEY` está definido, depois You.com, depois Serply, depois Firecrawl,
e cai no nível keyless da You.com quando nenhuma chave está definida. DuckDuckGo
permanece o fallback para toda engine; cair nela é registrado como `WARNING`,
já que seus resultados raspados não são rankeados.

Serply proxies o próprio Google, então operadores de busca Google atingem o índice
inalterado: `site:arxiv.org` restringe o corpus e `after:2026-01-01` limita
resultados por data, nenhum dos quais um índice de busca de IA pode honrar. Defina
`SERPLY_PROXY_LOCATION` para um código de país de duas letras como `BR` para pedir
o conjunto de resultado desse país em vez da região padrão. Chaves e opções de requisição
estão documentadas em [serply.io](https://serply.io) e
[serply.io/docs](https://serply.io/docs).

Firecrawl também muda o que acontece quando uma consulta é uma URL: em vez do strip HTML local, a página
vem de volta como markdown, incluindo páginas renderizadas por JavaScript e PDFs. Defina
`FIRECRAWL_API_URL` para usar um [Firecrawl auto-hospedado](https://docs.firecrawl.dev/contributing/self-host)
em vez da API hospedada; nenhuma chave é necessária se sua instância roda sem
auth. Fetches de página então rodam em sua instância, e consultas de busca vão para o
backend de busca com o qual está configurado. Chaves:
[firecrawl.dev](https://www.firecrawl.dev/app/api-keys?utm_source=openjarvis&utm_medium=integration).

O script não faz source automático de arquivos `.env`. Execute `source .env`
primeiro se é aí que você mantém a chave. Pare qualquer servidor OpenJarvis existente
antes de reiniciar para que herde o ambiente atualizado.

Para parar todos os serviços, pressione ++ctrl+c++ no terminal.

!!! tip "Variável de ambiente"
    Defina `OPENJARVIS_MODEL` para mudar o modelo padrão: `OPENJARVIS_MODEL=deepseek-r1:14b ./scripts/quickstart.sh`

## Inicializar Configuração

Comece detectando seu hardware e gerando um arquivo de configuração:

```bash
jarvis init
```

Isso executa detecção automática de hardware (GPU vendor, VRAM, CPU, RAM) e escreve um arquivo de config para `~/.openjarvis/config.toml` com padrões sensatos para seu sistema. Também seleciona a engine de inferência recomendada.

```
Detectando hardware...
  Platform : linux
  CPU      : AMD EPYC 7763 (128 cores)
  RAM      : 512.0 GB
  GPU      : NVIDIA A100 (80.0 GB VRAM, x8)

Config escrita com sucesso.
```

Para sobrescrever uma config existente:

```bash
jarvis init --force
```

Veja [Configuração](configuration-ptbr.md) para a referência de config completa.

## Sua Primeira Pergunta

### Via CLI

A forma mais simples de interagir com OpenJarvis é o comando `ask`:

```bash
jarvis ask "Qual é a capital da França?"
```

OpenJarvis irá auto-detectar uma engine rodando, selecionar um modelo usando a política de roteador configurada e retornar a resposta.

#### Opções da CLI

| Opção | Descrição | Exemplo |
|-------|-----------|---------|
| `-m`, `--model` | Sobrescrever seleção de modelo | `jarvis ask -m qwen3:8b "Olá"` |
| `-e`, `--engine` | Forçar uma engine específica | `jarvis ask -e ollama "Olá"` |
| `-t`, `--temperature` | Temperatura de sampling (padrão: 0.7) | `jarvis ask -t 0.2 "Olá"` |
| `--max-tokens` | Tokens máximos a gerar (padrão: 1024) | `jarvis ask --max-tokens 2048 "Olá"` |
| `--json` | Saída resultado JSON bruto | `jarvis ask --json "Olá"` |
| `--no-stream` | Desabilitar streaming | `jarvis ask --no-stream "Olá"` |
| `--no-context` | Desabilitar injeção de contexto de memória | `jarvis ask --no-context "Olá"` |
| `-a`, `--agent` | Usar um agente | `jarvis ask -a orchestrator "Olá"` |
| `--tools` | Ferramentas separadas por vírgula | `jarvis ask --tools calculator,think "2+2"` |
| `--router` | Política de roteador para seleção de modelo | `jarvis ask --router heuristic "Olá"` |

### Via SDK Python

A classe `Jarvis` fornece uma interface Python de alto nível:

```python
from openjarvis import Jarvis

j = Jarvis()
response = j.ask("Qual é a capital da França?")
print(response)
j.close()
```

Para resultados detalhados incluindo uso de tokens e info de modelo:

```python
result = j.ask_full("Qual é a capital da França?")
print(result["content"])  # O texto de resposta
print(result["model"])    # Modelo que lidou com a consulta
print(result["engine"])   # Engine que executou inferência
print(result["usage"])    # Estatísticas de uso de tokens
```

#### Opções do Construtor SDK

```python
# Usar config padrão (hardware auto-detectado, ~/.openjarvis/config.toml)
j = Jarvis()

# Sobrescrever o modelo
j = Jarvis(model="qwen3:8b")

# Sobrescrever a engine
j = Jarvis(engine_key="ollama")

# Usar um arquivo de config customizado
j = Jarvis(config_path="/path/to/config.toml")
```

!!! warning "Sempre chame `close()`"
    A instância `Jarvis` mantém referências a armazéns de telemetria e backends de memória. Chame `j.close()` quando terminar para liberar recursos.

## Usando Agentes com Ferramentas

Agentes adicionam capacidades de raciocínio multi-turno e chamada de ferramentas. O agente `orchestrator` executa um loop de chamada de ferramenta, invocando ferramentas conforme necessário para responder à consulta.

### Agentes Disponíveis

| Agente | Descrição |
|--------|-----------|
| `simple` | Turno único, sem ferramentas. Envia a consulta diretamente ao modelo. |
| `orchestrator` | Loop de chamada de ferramenta multi-turno. Invoca ferramentas iterativamente até ter uma resposta. |
| `custom` | Template para lógica de agente definida pelo usuário. |
| `operative` | Agente orientado a tarefas com planejamento e execução estruturados. |

### Ferramentas Embutidas Disponíveis

| Ferramenta | Descrição |
|------------|-----------|
| `calculator` | Avaliação segura de expressão matemática (baseada em ast). |
| `think` | Scratchpad de raciocínio para chain-of-thought. |
| `retrieval` | Buscar o armazém de memória por contexto relevante. |
| `llm` | Fazer sub-consultas a outro modelo. |
| `file_read` | Ler arquivos com validação de caminho. |
| `web_search` | Busca na web via You.com (keyless por padrão), Tavily, Serply ou Firecrawl, com fallback DuckDuckGo. |

### Exemplo da CLI

```bash
jarvis ask --agent orchestrator --tools calculator,think "Quanto é 137 * 42?"
```

### Exemplo SDK

```python
from openjarvis import Jarvis

j = Jarvis()
result = j.ask_full(
    "Qual é a raiz quadrada de 144?",
    agent="orchestrator",
    tools=["calculator", "think"],
)
print(result["content"])
print(result["tool_results"])  # Lista de invocações de ferramenta e resultados
print(result["turns"])         # Número de turnos do agente
j.close()
```

## Memória: Indexação e Busca

O sistema de memória permite indexar documentos e injetar contexto relevante em consultas automaticamente.

### Indexar Documentos

Indexe um arquivo ou diretório. OpenJarvis particiona o conteúdo e o armazena no backend de memória configurado (SQLite/FTS5 por padrão).

=== "CLI"

    ```bash
    # Indexar um diretório
    jarvis memory index ./docs/

    # Indexar um arquivo único com tamanho de chunk customizado
    jarvis memory index ./paper.txt --chunk-size 256 --chunk-overlap 32
    ```

=== "SDK Python"

    ```python
    from openjarvis import Jarvis

    j = Jarvis()
    result = j.memory.index("./docs/", chunk_size=512, chunk_overlap=64)
    print(f"Indexados {result['chunks']} chunks")
    j.close()
    ```

### Buscar Memória

Consulte o armazém de memória para encontrar chunks relevantes:

=== "CLI"

    ```bash
    jarvis memory search "opções de configuração"
    jarvis memory search -k 10 "como fazer deploy"
    ```

=== "SDK Python"

    ```python
    results = j.memory.search("opções de configuração", top_k=5)
    for r in results:
        print(f"[{r['score']:.4f}] {r['source']}: {r['content'][:100]}")
    ```

### Verificar Estatísticas de Memória

=== "CLI"

    ```bash
    jarvis memory stats
    ```

=== "SDK Python"

    ```python
    stats = j.memory.stats()
    print(f"Backend: {stats['backend']}, Documentos: {stats.get('count', 'N/A')}")
    ```

### Injeção Automática de Contexto

Quando você tem documentos indexados, OpenJarvis automaticamente injeta contexto relevante em suas consultas. O sistema de memória busca por chunks correspondendo sua consulta e os prepõe como contexto de sistema antes de enviar ao modelo.

Para desabilitar este comportamento:

=== "CLI"

    ```bash
    jarvis ask --no-context "Olá"
    ```

=== "SDK Python"

    ```python
    response = j.ask("Olá", context=False)
    ```

Injeção de contexto é controlada por `agent.context_from_memory` em `config.toml`. Os parâmetros de recuperação (`context_top_k`, `context_min_score`, `context_max_tokens`) vivem sob `[tools.storage]`. Veja [Configuração](configuration-ptbr.md) para detalhes.

## Gerenciamento de Modelo

### Listar Modelos Disponíveis

Veja todos os modelos disponíveis em engines rodando:

```bash
jarvis model list
```

Isso produz uma tabela mostrando cada modelo, sua engine, contagem de parâmetros, comprimento de contexto e requisitos de VRAM.

### Obter Detalhes de Modelo

```bash
jarvis model info qwen3:8b
```

### Puxar um Modelo (Ollama)

```bash
jarvis model pull qwen3:8b
```

### SDK Model Listing

```python
from openjarvis import Jarvis

j = Jarvis()
models = j.list_models()
engines = j.list_engines()
print(f"Modelos: {models}")
print(f"Engines: {engines}")
j.close()
```

## Executando Benchmarks

O framework de benchmark mede latência de inferência e throughput contra sua engine.

=== "Todos os benchmarks"

    ```bash
    jarvis bench run
    ```

=== "Benchmark específico"

    ```bash
    jarvis bench run -b latency
    jarvis bench run -b throughput
    ```

=== "Opções customizadas"

    ```bash
    # 20 amostras, saída JSON
    jarvis bench run -n 20 --json

    # Modelo e engine específicos, escrever em arquivo
    jarvis bench run -m qwen3:8b -e ollama -o results.jsonl
    ```

Saída de exemplo:

```
Executando 2 benchmark(s) em ollama/qwen3:8b (10 amostras)...

latency (10 amostras, 0 erros)
  mean_ms: 245.3200
  p50_ms: 238.1000
  p95_ms: 312.4500
  min_ms: 201.2000
  max_ms: 345.6000

throughput (10 amostras, 0 erros)
  tokens_per_second: 42.1500
  total_tokens: 4215
  total_seconds: 100.0000
```

## Iniciando o Servidor de API

OpenJarvis fornece um servidor de API compatível com OpenAI para integração com ferramentas e frontends existentes.

!!! note "Requer o extra `server`"
    ```bash
    uv sync --extra server
    ```

### Iniciar o Servidor

```bash
jarvis serve --port 8000
```

Com opções customizadas:

```bash
jarvis serve --host 0.0.0.0 --port 8000 --engine ollama --model qwen3:8b --agent orchestrator
```

### Endpoints da API

| Endpoint | Método | Descrição |
|----------|--------|-----------|
| `/v1/chat/completions` | `POST` | Chat completions (streaming e não-streaming) |
| `/v1/models` | `GET` | Listar modelos disponíveis |
| `/health` | `GET` | Verificação de saúde |

### Usar com Qualquer Cliente Compatível com OpenAI

Uma vez que o servidor está rodando, aponte qualquer cliente compatível com OpenAI para ele:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
response = client.chat.completions.create(
    model="qwen3:8b",
    messages=[{"role": "user", "content": "Olá!"}],
)
print(response.choices[0].message.content)
```

Ou com `curl`:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3:8b",
    "messages": [{"role": "user", "content": "Olá!"}]
  }'
```

## Telemetria

OpenJarvis registra telemetria para cada chamada de inferência (timing, tokens, custo). Veja estatísticas agregadas:

```bash
jarvis telemetry stats
```

Exporte dados de telemetria:

```bash
jarvis telemetry export --format json
jarvis telemetry export --format csv -o telemetry.csv
```

Limpe todos os registros de telemetria:

```bash
jarvis telemetry clear --yes
```

## Exemplo Completo Funcional

Aqui há uma sessão end-to-end completa combinando múltiplos recursos:

```python
from openjarvis import Jarvis

# Inicializar com padrões (auto-detectar hardware e engine)
j = Jarvis()

# 1. Indexar alguma documentação
index_result = j.memory.index("./docs/", chunk_size=512)
print(f"Indexados {index_result['chunks']} chunks de {index_result['path']}")

# 2. Buscar memória
results = j.memory.search("como configurar engines")
for r in results:
    print(f"  [{r['score']:.3f}] {r['source']}")

# 3. Fazer uma pergunta (contexto de memória é injetado automaticamente)
answer = j.ask("Como configuro o host da engine Ollama?")
print(f"\nResposta: {answer}")

# 4. Usar um agente com ferramentas
calc_result = j.ask_full(
    "Calcule os juros compostos em $10.000 a 5% por 10 anos",
    agent="orchestrator",
    tools=["calculator", "think"],
)
print(f"\nCálculo: {calc_result['content']}")
print(f"Ferramentas usadas: {[t['tool_name'] for t in calc_result['tool_results']]}")
print(f"Turnos do agente: {calc_result['turns']}")

# 5. Listar modelos disponíveis
models = j.list_models()
print(f"\nModelos disponíveis: {models}")

# 6. Limpar
j.close()
```

## Próximos Passos

- [Configuração](configuration-ptbr.md) — Fine-tune hosts de engine, roteamento de modelo, configurações de memória e mais
- [Referência da CLI](../user-guide/cli-ptbr.md) — Referência completa para todos os comandos e opções da CLI
- [SDK Python](../user-guide/python-sdk-ptbr.md) — Documentação detalhada do SDK
- [Visão Geral de Arquitetura](../architecture/overview-ptbr.md) — Compreenda o design de cinco primitivas
