---
title: Configuração
description: Referência completa para configuração do OpenJarvis
---

# Configuração

OpenJarvis usa um arquivo de configuração TOML para controlar seleção de engine, identidade de modelo, backends de memória, comportamento de agente e mais. Esta página é a referência completa para cada opção de configuração, organizada por primitiva.

## Localização do Arquivo de Configuração

O arquivo de configuração fica em:

```
~/.openjarvis/config.toml
```

OpenJarvis cria o diretório `~/.openjarvis/` e o popula com uma config padrão quando você executa `jarvis init`.

## Relocalizando o diretório do OpenJarvis

OpenJarvis mantém **todo** seu estado — config, databases, caches, logs,
credenciais, skills, recipes, connectors — sob um **único raiz** então nunca
enche seu diretório home além de uma pasta. Por padrão esse raiz é
`~/.openjarvis`, mas você pode movê-lo.

O raiz é resolvido em ordem de prioridade:

1. **`$OPENJARVIS_HOME`** — override explícito. Honrado tanto pelo instalador
   quanto pelo runtime Python.
2. **`$XDG_DATA_HOME/openjarvis`** — usado quando `$XDG_DATA_HOME` está definido (um único
   diretório `openjarvis` aninhado sob ele, por XDG Base Directory spec).
3. **`~/.openjarvis`** — o padrão. Sem nenhuma variável ambiente definida, o
   caminho resolvido é exatamente este, então installs existentes não são tocados.

```bash
# Relocalize toda a árvore de install + runtime no tempo de instalação:
OPENJARVIS_HOME=~/apps/openjarvis curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh | bash

# Ou para uma única execução / seu shell profile:
export OPENJARVIS_HOME=~/apps/openjarvis
```

Confirme onde seus dados vivem com:

```bash
jarvis config path
```

!!! note "Migração"
    Como o padrão é inalterado, **nenhuma migração de dados é necessária** para
    installs existentes. Se você definir `OPENJARVIS_HOME` (ou `XDG_DATA_HOME`) em uma
    máquina que já tenha dados em `~/.openjarvis`, OpenJarvis procurará no
    novo local e não verá seus dados antigos — mova você mesmo se quiser
    mantê-los: `mv ~/.openjarvis "$OPENJARVIS_HOME"`.

`$OPENJARVIS_CONFIG` ainda aponta para um arquivo `config.toml` explícito
independentemente do raiz, se você precisar sobrescrever apenas o caminho do arquivo de config.

## Gerando Configuração

### Setup Primeira Vez

```bash
jarvis init
```

Este comando:

1. Executa detecção automática de hardware (GPU vendor/model/VRAM, CPU brand/cores, RAM)
2. Seleciona a engine recomendada baseada em seu hardware
3. Escreve `~/.openjarvis/config.toml` com padrões sensatos

### Regenerando Configuração

Para sobrescrever uma config existente:

```bash
jarvis init --force
```

!!! warning
    `--force` sobrescreve seu arquivo de config existente. Faça backup de sua config primeiro se você tem configurações customizadas.

## Seções de Configuração

O arquivo de config é organizado em seções TOML correspondendo às cinco primitivas. Cada campo tem um valor padrão, então você apenas precisa especificar valores que quer mudar.

---

### `[engine]` — Engine de Inferência

Controla qual engine de inferência é usada e como cada engine é alcançada. Configurações de engine agora são **aninhadas** sob sub-seções per-engine em vez de campos planos.

```toml
[engine]
default = "ollama"

[engine.ollama]
host = "http://localhost:11434"

[engine.vllm]
host = "http://localhost:8000"

[engine.sglang]
host = "http://localhost:30000"
```

| Variável | Padrão | Descrição |
|----------|--------|-----------|
| `default` | Auto-detectada | Backend engine padrão. Chaves registradas incluem `ollama`, `vllm`, `sglang`, `llamacpp` e mais. |

---

### `[intelligence]` — Identidade de Modelo e Padrões de Geração

Controla qual modelo é usado, seus caminhos de peso, quantização e os parâmetros de sampling padrão para geração.

```toml
[intelligence]
default_model = ""
fallback_model = ""
temperature = 0.7
max_tokens = 1024
```

| Campo | Tipo | Padrão | Descrição |
|-------|------|--------|-----------|
| `default_model` | string | `""` | Identificador de modelo preferido (ex: `qwen3:8b`). |
| `fallback_model` | string | `""` | Modelo a usar se o padrão não estiver disponível. |
| `temperature` | float | `0.7` | Temperatura de sampling. Valores menores produzem output mais determinístico. |
| `max_tokens` | int | `1024` | Número máximo de tokens a gerar por chamada. |

---

### `[agent]` — Comportamento do Agente

Controla o agente padrão, limites de turnos, seleção de ferramentas, prompt de sistema e injeção de contexto de memória.

```toml
[agent]
default_agent = "simple"
max_turns = 10
tools = ""
context_from_memory = true
```

| Campo | Tipo | Padrão | Descrição |
|-------|------|--------|-----------|
| `default_agent` | string | `"simple"` | Agente padrão a usar. Disponível: `simple`, `orchestrator`, `react`, `operative`. |
| `max_turns` | int | `10` | Número máximo de turnos de chamada de ferramenta. |
| `tools` | string | `""` | Lista de ferramentas separadas por vírgula a habilitar por padrão. |
| `context_from_memory` | bool | `true` | Se injetar automaticamente contexto de memória relevante em consultas. |

---

### `[tools.storage]` — Backend de Armazenamento

Controla o backend de armazenamento usado para memória de documento e injeção de contexto.

```toml
[tools.storage]
default_backend = "sqlite"
db_path = "~/.openjarvis/memory.db"
context_top_k = 5
context_min_score = 0.1
context_max_tokens = 2048
chunk_size = 512
chunk_overlap = 64
```

| Campo | Tipo | Padrão | Descrição |
|-------|------|--------|-----------|
| `default_backend` | string | `"sqlite"` | Backend de armazenamento. Disponível: `sqlite`, `faiss`, `bm25`, `hybrid`. |
| `db_path` | string | `~/.openjarvis/memory.db` | Caminho para o banco de dados de memória SQLite. |
| `context_top_k` | int | `5` | Número de resultados de memória top a injetar como contexto. |
| `chunk_size` | int | `512` | Tamanho de chunks de documento (em tokens) quando indexando. |
| `chunk_overlap` | int | `64` | Sobreposição entre chunks adjacentes (em tokens). |

---

### `[server]` — Servidor de API

Controla o servidor de API compatível com OpenAI iniciado por `jarvis serve`.

```toml
[server]
host = "127.0.0.1"
port = 8000
agent = "orchestrator"
model = ""
workers = 1
```

| Campo | Tipo | Padrão | Descrição |
|-------|------|--------|-----------|
| `host` | string | `"127.0.0.1"` | Endereço de bind para o servidor. |
| `port` | int | `8000` | Número de porta para o servidor. |
| `agent` | string | `"orchestrator"` | Agente a usar para requisições de chat completion. |
| `model` | string | `""` | Modelo padrão para o servidor. |
| `workers` | int | `1` | Número de processos workers do uvicorn. |

---

### `[telemetry]` — Persistência de Telemetria

Controla se telemetria de inferência é registrada e onde é armazenada.

```toml
[telemetry]
enabled = true
db_path = "~/.openjarvis/telemetry.db"
```

| Campo | Tipo | Padrão | Descrição |
|-------|------|--------|-----------|
| `enabled` | bool | `true` | Se registrar telemetria para cada chamada de inferência. |
| `db_path` | string | `~/.openjarvis/telemetry.db` | Caminho para o banco de dados de telemetria SQLite. |

---

### `[learning]` — Políticas de Aprendizado

Controla se o sistema de aprendizado está habilitado e configura políticas per-primitiva.

```toml
[learning]
enabled = false
update_interval = 100

[learning.routing]
policy = "heuristic"
min_samples = 5
```

| Campo | Tipo | Padrão | Descrição |
|-------|------|--------|-----------|
| `enabled` | bool | `false` | Se o sistema de aprendizado está ativo. |
| `update_interval` | int | `100` | Número de traces entre atualizações automáticas de política. |
| `policy` | string | `"heuristic"` | Política de roteador para seleção de modelo. |

---

## Auto-Detecção de Hardware

Quando você executa `jarvis init`, OpenJarvis testa seu sistema para detectar hardware disponível.

| Hardware | Engine Recomendada | Razão |
|----------|-------------------| -------|
| Sem GPU | `llamacpp` | Inferência CPU eficiente com modelos quantizados GGUF |
| Apple Silicon | `mlx` | Inferência nativa através do framework MLX |
| NVIDIA consumer GPU (RTX 3090, 4090, etc.) | `ollama` | Setup simples, bom desempenho para single-user |
| NVIDIA datacenter GPU (A100, H100, etc.) | `vllm` | Serving de alto throughput, batching contínuo |

---

## Exemplos de Configuração

### Mac Apple Silicon

```toml
[engine]
default = "mlx"

[engine.mlx]
host = "http://localhost:8080"

[intelligence]
default_model = "mlx-community/Qwen2.5-7B-4bit"
temperature = 0.7
max_tokens = 1024

[agent]
default_agent = "simple"
context_from_memory = true

[tools.storage]
default_backend = "sqlite"

[telemetry]
enabled = true
```

### NVIDIA Datacenter (Multi-GPU)

```toml
[engine]
default = "vllm"

[engine.vllm]
host = "http://localhost:8000"

[intelligence]
default_model = "Qwen/Qwen2.5-72B-Instruct"
fallback_model = "Qwen/Qwen2.5-7B-Instruct"
temperature = 0.5
max_tokens = 4096

[agent]
default_agent = "orchestrator"
max_turns = 15
tools = "calculator,think,retrieval"
context_from_memory = true

[tools.storage]
default_backend = "faiss"
context_top_k = 10
chunk_size = 1024
chunk_overlap = 128

[server]
host = "0.0.0.0"
port = 8000
workers = 1

[telemetry]
enabled = true
```

### CPU-Only (Sem GPU)

```toml
[engine]
default = "llamacpp"

[engine.llamacpp]
host = "http://localhost:8080"

[intelligence]
temperature = 0.7
max_tokens = 512

[agent]
default_agent = "simple"
context_from_memory = true

[tools.storage]
default_backend = "sqlite"
context_top_k = 3
chunk_size = 256

[telemetry]
enabled = true
```

---

## Configuração Programática

Você pode configurar OpenJarvis inteiramente de Python sem um arquivo TOML:

```python
from openjarvis import Jarvis
from openjarvis.core.config import (
    AgentConfig,
    EngineConfig,
    IntelligenceConfig,
    JarvisConfig,
    OllamaEngineConfig,
    StorageConfig,
    ToolsConfig,
)

config = JarvisConfig(
    engine=EngineConfig(
        default="ollama",
        ollama=OllamaEngineConfig(host="http://my-server:11434"),
    ),
    intelligence=IntelligenceConfig(
        default_model="qwen3:8b",
        temperature=0.7,
        max_tokens=2048,
    ),
    agent=AgentConfig(
        default_agent="orchestrator",
        context_from_memory=True,
    ),
)

j = Jarvis(config=config)
response = j.ask("Olá")
j.close()
```

---

## Variáveis de Ambiente

OpenJarvis respeita as seguintes variáveis de ambiente:

| Variável | Descrição |
|----------|-----------|
| `OPENAI_API_KEY` | Chave de API para inferência em nuvem OpenAI. |
| `ANTHROPIC_API_KEY` | Chave de API para inferência em nuvem Anthropic. |
| `GOOGLE_API_KEY` | Chave de API para inferência Google Gemini. |
| `TAVILY_API_KEY` | Chave de API para engine de busca web Tavily. |
| `YOUDOTCOM_API_KEY` | Chave de API para engine de busca web You.com. |
| `OPENJARVIS_WEB_SEARCH_ENGINE` | Engine de busca web para ferramenta `web_search`: `auto`, `youcom`, `tavily` ou `duckduckgo`. |

---

## Próximos Passos

- [Início Rápido](quickstart-ptbr.md) — Execute sua primeira consulta
- [Referência da CLI](../user-guide/cli-ptbr.md) — Referência completa para todos os comandos CLI
- [Visão Geral de Arquitetura](../architecture/overview-ptbr.md) — Compreenda como as peças se encaixam
