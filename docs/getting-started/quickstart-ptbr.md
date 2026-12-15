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

## Inicializar Configuração

Comece detectando seu hardware e gerando um arquivo de configuração:

```bash
jarvis init
```

Isto executa detecção automática de hardware (GPU vendor, VRAM, CPU, RAM) e escreve um arquivo de config para `~/.openjarvis/config.toml` com padrões sensatos para seu sistema. Também seleciona a engine de inferência recomendada.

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

## Próximos Passos

- [Configuração](configuration-ptbr.md) — Fine-tune hosts de engine, roteamento de modelo, configurações de memória e mais
- [Referência da CLI](../user-guide/cli-ptbr.md) — Referência completa para todos os comandos CLI
- [SDK Python](../user-guide/python-sdk-ptbr.md) — Documentação detalhada do SDK
- [Visão Geral de Arquitetura](../architecture/overview-ptbr.md) — Compreenda como as peças se encaixam
