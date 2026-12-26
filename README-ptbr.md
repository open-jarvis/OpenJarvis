<div align="center">
  <img alt="OpenJarvis" src="assets/OpenJarvis_Horizontal_Logo.png" width="400">

  <p><i>IA Pessoal, nos Seus Dispositivos.</i></p>

  <p>
    <a href="https://arxiv.org/abs/2605.17172"><img src="https://img.shields.io/badge/arXiv-2605.17172-b31b1b.svg" alt="arXiv"></a>
    <a href="https://openjarvis.stanford.edu/"><img src="https://img.shields.io/badge/project-OpenJarvis-blue" alt="Project"></a>
    <a href="https://open-jarvis.github.io/OpenJarvis/"><img src="https://img.shields.io/badge/docs-mkdocs-blue" alt="Docs"></a>
    <img src="https://img.shields.io/badge/python-%3E%3D3.11-blue" alt="Python">
    <img src="https://img.shields.io/badge/license-Apache%202.0-green" alt="License">
    <a href="https://discord.gg/CMVBmDQ5Fj"><img src="https://img.shields.io/badge/discord-join-7289da?logo=discord&logoColor=white" alt="Discord"></a>
    <a href="https://x.com/OpenJarvisAI"><img src="https://img.shields.io/badge/X-@OpenJarvisAI-black?logo=x&logoColor=white" alt="X / Twitter"></a>
  </p>
</div>

---

<div align="center">
  <img alt="OpenJarvis demo reel" src="assets/openjarvis_demo_reel.webp" width="75%">
</div>

---

> **[Documentação](https://open-jarvis.github.io/OpenJarvis/)**
>
> **[Site do Projeto](https://openjarvis.stanford.edu/)**
>
> **[Artigo](https://arxiv.org/abs/2605.17172)**
>
> **[Ranking](https://open-jarvis.github.io/OpenJarvis/leaderboard/)**
>
> **[Roadmap](https://open-jarvis.github.io/OpenJarvis/development/roadmap/)**

## Por que OpenJarvis?

Agentes de IA pessoal estão explodindo em popularidade, mas quase todos ainda roteiam inteligência através de APIs na nuvem. Sua IA "pessoal" continua dependendo do servidor de outra pessoa. Ao mesmo tempo, nossa pesquisa [Intelligence Per Watt](https://www.intelligence-per-watt.ai/) mostrou que modelos de linguagem locais já lidam com 88,7% de consultas de chat de turno único e raciocínio, com eficiência de inteligência melhorando 5,3× de 2023 a 2025. Os modelos e hardware estão cada vez mais prontos. O que faltava era o stack de software para tornar a IA pessoal local-first prática.

OpenJarvis é esse stack. É um framework para IA pessoal local-first, construído em torno de três ideias principais: primitivas compartilhadas para construir agentes no dispositivo; avaliações que tratam energia, FLOPs, latência e custo em dólares como restrições de primeira classe ao lado da precisão; e um loop de aprendizado que melhora modelos usando dados de rastreamento locais. O objetivo é simples: tornar possível construir agentes de IA pessoal que rodem localmente por padrão, chamando a nuvem apenas quando realmente necessário. OpenJarvis visa ser tanto uma plataforma de pesquisa quanto uma base de produção para IA local, no espírito do PyTorch.

## Instalação

Escolha sua plataforma e execute um comando. Cada instalador cuida de [uv](https://docs.astral.sh/uv/), do Python venv, Ollama e um modelo inicial — cerca de 3 minutos em banda larga.

| Plataforma | Comando |
|---|---|
| **macOS · Linux · WSL2** | `curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh \| bash` |
| **Windows Nativo** | `irm https://open-jarvis.github.io/OpenJarvis/install.ps1 \| iex` |
| **Interface Gráfica Desktop** | Baixe `.exe` / `.dmg` / `.deb` / `.rpm` / `.AppImage` da [versão mais recente](https://github.com/open-jarvis/OpenJarvis/releases/latest) |

Então execute `jarvis` para iniciar. A extensão Rust e modelos maiores continuam sendo baixados em segundo plano; `jarvis doctor` mostra o status.

Prefere ler o instalador antes de executá-lo? Veja [Revisar antes de executar](https://open-jarvis.github.io/OpenJarvis/getting-started/install/#review-before-you-run).

Notas específicas da plataforma (configuração WSL2, serviço de tarefa programada nativo do Windows, pré-requisitos de desktop, instalação manual / contribuidor): veja a [documentação de instalação](https://open-jarvis.github.io/OpenJarvis/getting-started/install/).

## Início Rápido

```bash
jarvis                          # começar a conversar (padrão: chat-simple)
jarvis gui                      # iniciar a interface gráfica do navegador
jarvis init --preset <name> --force  # substituir config por um preset inicial
```

`jarvis gui` inicia o servidor de API local e frontend, depois abre a interface
gráfica de chat no seu navegador padrão. Requer Node.js 22+ e está
disponível a partir de um checkout de código-fonte; instaladores desktop
empacotados estão disponíveis na [versão mais recente](https://github.com/open-jarvis/OpenJarvis/releases/latest).

> Prefixe `jarvis ...` com `uv run`, ou execute `source .venv/bin/activate` primeiro.

| Preset | O que faz |
|---|---|
| `morning-digest-mac` / `morning-digest-linux` / `morning-digest-minimal` | Briefing diário falado de email, calendário, saúde, notícias |
| `deep-research` | Pesquisa multi-hop em docs indexados com citações |
| `code-assistant` | Agente com execução de código, I/O de arquivo e acesso shell |
| `scheduled-monitor` | Agente com estado em agendamento com memória |
| `chat-simple` | Conversa leve, sem ferramentas |

Exemplo:

```bash
jarvis init --preset morning-digest-mac --force
jarvis connect gdrive          # um OAuth cobre Gmail / Calendário / Tarefas
jarvis digest --fresh          # gerar e reproduzir seu primeiro briefing
```

Aprofundamentos por preset: [morning digest](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/) · [deep research](https://open-jarvis.github.io/OpenJarvis/user-guide/deep-research/) · [code assistant](https://open-jarvis.github.io/OpenJarvis/user-guide/code-assistant/) · [scheduled monitor](https://open-jarvis.github.io/OpenJarvis/user-guide/scheduled-monitor/) · [chat simple](https://open-jarvis.github.io/OpenJarvis/user-guide/chat-simple/) · ou o [guia de início rápido](https://open-jarvis.github.io/OpenJarvis/getting-started/quickstart/) completo.

### Habilidades

Habilidades ensinam agentes como usar melhor as ferramentas e melhorar seu raciocínio. Cada habilidade é uma ferramenta — agentes as descobrem de um catálogo e as invocam sob demanda.

```bash
# Instalar habilidades de fontes públicas
jarvis skill install hermes:arxiv
jarvis skill sync hermes --category research

# Usar habilidades com qualquer agente
jarvis ask "Use the code-explainer skill to explain this Python code: for i in range(5): print(i*2)"

# Otimizar habilidades do seu histórico de rastreamento
jarvis optimize skills --policy dspy

# Avaliar o impacto
jarvis bench skills --max-samples 5 --seeds 42
```

Importe de [Hermes Agent](https://github.com/NousResearch/hermes-agent) (~150 habilidades), [OpenClaw](https://github.com/openclaw/skills) (~13.700 habilidades da comunidade), ou qualquer repositório GitHub. Habilidades seguem o padrão aberto [agentskills.io](https://agentskills.io/specification).

Veja o [Guia de Usuário de Habilidades](https://open-jarvis.github.io/OpenJarvis/user-guide/skills/) e [Tutorial de Habilidades](https://open-jarvis.github.io/OpenJarvis/tutorials/skills-workflow/) para detalhes.

### Agentes Embutidos

OpenJarvis vem com oito agentes embutidos em três modos de execução (sob demanda, agendado, contínuo):

| Agente | Tipo | O que faz |
|--------|------|----------|
| `morning_digest` | Agendado | Briefing diário de email, calendário, saúde, notícias — com áudio TTS |
| `deep_research` | Sob demanda | Pesquisa multi-hop com citações em web e docs locais |
| `monitor_operative` | Contínuo | Monitoramento de longo horizonte com memória, compressão e recuperação |
| `orchestrator` | Sob demanda | Raciocínio multi-turno com seleção automática de ferramentas |
| `native_react` | Sob demanda | Agente loop ReAct (Pensamento-Ação-Observação) |
| `operative` | Contínuo | Agente autônomo persistente com gerenciamento de estado |
| `native_openhands` | Sob demanda | CodeAct — gera e executa código Python |
| `simple` | Sob demanda | Chat de turno único, sem ferramentas |

Veja o [Guia de Usuário](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/) e [Tutoriais](https://open-jarvis.github.io/OpenJarvis/tutorials/) para instruções de configuração detalhadas.

Documentação completa — incluindo deployment Docker, engines em nuvem, configuração de desenvolvimento e tutoriais — em **[open-jarvis.github.io/OpenJarvis](https://open-jarvis.github.io/OpenJarvis/)**.

## Comunidade

- **GitHub:** [github.com/open-jarvis/OpenJarvis](https://github.com/open-jarvis/OpenJarvis)
- **Discord:** [discord.gg/CMVBmDQ5Fj](https://discord.gg/CMVBmDQ5Fj)
- **X / Twitter:** [@OpenJarvisAI](https://x.com/OpenJarvisAI)
- **Docs:** [open-jarvis.github.io/OpenJarvis](https://open-jarvis.github.io/OpenJarvis/)

## Contribuindo

Bem-vindos contribuições! Veja o [Guia de Contribuição](CONTRIBUTING.md) para incentivos, tipos de contribuição e processo de PR.

Início rápido para contribuidores:

```bash
git clone https://github.com/open-jarvis/OpenJarvis.git
cd OpenJarvis
uv sync --extra dev
uv run pre-commit install
uv run pytest tests/ -v
```

Navegue pelo [Roadmap](https://open-jarvis.github.io/OpenJarvis/development/roadmap/) para áreas onde ajuda é necessária. Comente **"take"** em qualquer issue para ser auto-atribuído.

## Sobre

OpenJarvis é parte de [Intelligence Per Watt](https://www.intelligence-per-watt.ai/), uma iniciativa de pesquisa estudando a eficiência de inteligência de sistemas de IA. O projeto é desenvolvido em [Hazy Research](https://hazyresearch.stanford.edu/) e no [Scaling Intelligence Lab](https://scalingintelligence.stanford.edu/) em [Stanford SAIL](https://ai.stanford.edu/).

## Patrocinadores

<p>
  <a href="https://www.laude.org/">Laude Institute</a> &bull;
  <a href="https://datascience.stanford.edu/marlowe">Stanford Marlowe</a> &bull;
  <a href="https://cloud.google.com/">Google Cloud Platform</a> &bull;
  <a href="https://lambda.ai/">Lambda Labs</a> &bull;
  <a href="https://ollama.com/">Ollama</a> &bull;
  <a href="https://research.ibm.com/">IBM Research</a> &bull;
  <a href="https://hai.stanford.edu/">Stanford HAI</a>
</p>

## Citação

```bibtex
@misc{saadfalcon2026openjarvispersonalaipersonal,
      title={OpenJarvis: Personal AI, On Personal Devices}, 
      author={Jon Saad-Falcon and Avanika Narayan and Robby Manihani and Tanvir Bhathal and Herumb Shandilya and Hakki Orhun Akengin and Gabriel Bo and Andrew Park and Matthew Hart and Caia Costello and Chuan Li and Christopher Ré and Azalia Mirhoseini},
      year={2026},
      eprint={2605.17172},
      archivePrefix={arXiv},
      primaryClass={cs.LG},
      url={https://arxiv.org/abs/2605.17172}, 
}
```

## Licença

[Apache 2.0](LICENSE)
