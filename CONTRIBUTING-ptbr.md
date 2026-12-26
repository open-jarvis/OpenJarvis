# Contribuindo para o OpenJarvis

Obrigado pelo interesse em contribuir para o OpenJarvis! Este guia cobre tudo que você precisa saber — desde por que contribuir até como enviar seu primeiro pull request.

---

## Por que Contribuir?

Contribuir para o OpenJarvis não é apenas sobre código — é sobre construir o futuro da IA em dispositivos juntos. Aqui está o que você recebe:

### Reconhecimento no Artigo

Todos os contribuidores com pull requests mesclados serão reconhecidos como contribuidores no lançamento do artigo OpenJarvis.

### Sorteio do Mac Mini

Estamos dando um Mac Mini para um contribuidor sortudo! Instale OpenJarvis no seu computador pessoal e opte por compartilhar dados anônimos de economia (FLOPs, custo em dólares, energia) via app desktop para ter uma chance de ganhar. Seus dados são totalmente anônimos — sem IP, sem informações de hardware além de métricas de economia. Você deve compartilhar seu email via app desktop para ser elegível.

Veja o [Ranking de Economia](https://open-jarvis.github.io/OpenJarvis/leaderboard/) para detalhes.

### Caminho para Manutenção

Contribuidores consistentes podem se tornar mantenedores do projeto:

- **Contribuidor** — qualquer pessoa com um PR mesclado
- **Revisor** — convidado após 3+ PRs mesclados em uma área de domínio, pode revisar PRs
- **Mantenedor** — revisores que demonstram envolvimento sustentado e bom julgamento

### Reconhecimento

Contribuidores são reconhecidos nas notas de lançamento e no repositório GitHub.

---

## Formas de Contribuir

### Boas Primeiras Contribuições

Estes são ótimos pontos de partida para novos contribuidores:

- Melhorias na documentação e correção de erros de digitação
- Relatórios de bugs com passos reprodutíveis
- Novos datasets de avaliação e scorers
- Melhorias na cobertura de testes

Procure por issues com rótulo [`good-first-issue`](https://github.com/open-jarvis/OpenJarvis/labels/good-first-issue).

### Contribuições Ideais

- Correções de bugs com testes
- Melhorias de desempenho
- Novas ferramentas, engines ou agentes seguindo o [padrão de registro](docs/development/contributing.md#registry-pattern)
- Novas integrações de canais (Telegram, Discord, Slack, etc.)

### Mais Difíceis de Revisar

Estes requerem mais contexto e tempo de revisão. **Abra uma issue para discussão antes de iniciar um PR:**

- Novas primitivas ou grandes extensões das existentes
- Grandes refactorings
- Mudanças em abstrações principais (`BaseAgent`, `InferenceEngine`, etc.)

### Pode Não Ser Aceito

Para evitar esforço desperdiçado, note que PRs nessas categorias são improváveis de serem mesclados:

- Mudanças que quebram compatibilidade com versões anteriores na API pública
- Mudanças que adicionam dependências significativas novas sem justificativa
- Mudanças que adicionam atrito à experiência do usuário

---

## Começando

### Pré-requisitos

| Requisito | Versão | Notas |
|-----------|--------|-------|
| Python | 3.11–3.13 | Obrigatório |
| [uv](https://docs.astral.sh/uv/) | Mais recente | Gerenciador de pacotes |
| Node.js | 22+ | Apenas necessário para ClaudeCodeAgent e canal WhatsApp |

### Configuração

```bash
git clone https://github.com/open-jarvis/OpenJarvis.git
cd OpenJarvis
uv sync --locked --extra dev
```

Use `git worktree move` para mover uma worktree vinculada. Se moveu manualmente,
execute `git worktree repair <destination>` do checkout principal.

No destino, coloque o `.venv` antigo de lado. Scripts de console e instalações
editáveis contêm caminhos absolutos. Execute `uv sync --locked` com os mesmos extras
e grupos que usou antes da mudança, depois repita esse comando com `--check`.
Execute `uv run --no-sync jarvis --version` para verificar a CLI instalada sem
alterar esses extras. Se usar o grupo de dependência `desktop-native`,
também execute `uv run --no-sync python -c "import openjarvis_rust"`.

### Pre-commit Hooks

Usamos [pre-commit](https://pre-commit.com/) para executar verificações de linting e formatação antes de cada commit:

```bash
uv run pre-commit install
```

Isso instala Git hooks que executam automaticamente [Ruff](https://docs.astral.sh/ruff/) em cada commit. Se os hooks falharem, corrija os problemas e faça o commit novamente.

Para configuração de desenvolvimento detalhada, convenções de código e estrutura do projeto, veja o [Guia de Desenvolvimento](docs/development/contributing.md).

---

## Reivindicando Issues

1. Navegue pelo [Roadmap](https://open-jarvis.github.io/OpenJarvis/development/roadmap/) para encontrar um item que te interessa
2. Verifique se já existe uma [issue no GitHub](https://github.com/open-jarvis/OpenJarvis/issues) para isso — se não, [abra uma](https://github.com/open-jarvis/OpenJarvis/issues/new/choose) descrevendo em que gostaria de trabalhar
3. Comente **"take"** na issue para ser auto-atribuído
4. Fork, crie uma branch e comece a trabalhar

Se reivindicou uma issue mas não consegue terminá-la, deixe um comentário para que outra pessoa possa pegá-la.

---

## Propondo Mudanças

### Mudanças Triviais

Para pequenas correções (erros de digitação, melhorias na documentação, correções de bugs simples), abra um PR diretamente.

### Mudanças Não-Triviais

Para mudanças maiores — novos recursos, refactorings, novas dependências — **abra uma issue primeiro** para discutir a abordagem. Isso economiza tempo de todos capturando problemas de design cedo.

Use o [template de issue](https://github.com/open-jarvis/OpenJarvis/issues/new/choose) apropriado:
- **Bug Report** — para bugs com passos de reprodução
- **Feature Request** — para nova funcionalidade
- **New Eval Dataset** — para contribuição de benchmarks

---

## Processo de Pull Request

### Antes de Enviar

1. Execute a suíte completa de testes:
   ```bash
   uv run pytest tests/ -v
   ```
2. Execute o linter:
   ```bash
   uv run ruff check src/ tests/
   ```
3. Execute o formatador:
   ```bash
   uv run ruff format --check src/ tests/
   ```
4. Adicione testes para nova funcionalidade
5. Siga o [padrão de registro](docs/development/contributing.md#registry-pattern) para novos componentes

### Mensagens de Commit

Usamos [Conventional Commits](https://www.conventionalcommits.org/):

```
feat: adicionar backend de memória FAISS
fix: lidar com respostas vazias de ferramenta no orquestrador
docs: atualizar documentação de descoberta de engine
test: adicionar cobertura para backend BM25
refactor: simplificar helpers de classe base de agente
```

Mantenha a primeira linha com menos de 72 caracteres. Faça referência a issues relevantes (ex: `fixes #42`).

### O que Faz um Bom PR

- **Focado** — um recurso, correção ou refactor por PR
- **Testado** — inclui testes unitários cobrindo novos caminhos de código
- **Documentado** — atualiza docstrings e docs se adicionando API pública
- **Compatível com versões anteriores** — evita quebrar interfaces existentes sem discussão

---

## Áreas de Contribuição

OpenJarvis é construído em primitivas compostas. Aqui está onde você pode contribuir:

| Área | O que Construir | Guia |
|------|-----------------|------|
| **Intelligence** | Entradas de catálogo de modelo, estratégias de roteamento | [Dev Guide](docs/development/contributing.md) |
| **Engines** | Novos backends de inferência (ex: TensorRT, ONNX) | [Dev Guide](docs/development/contributing.md) |
| **Agents** | Novos tipos de agentes, melhorias de agentes | [Dev Guide](docs/development/contributing.md) |
| **Tools** | Novas ferramentas (navegador, clientes de API, etc.) | [Dev Guide](docs/development/contributing.md) |
| **Learning** | Políticas de roteador, funções de recompensa, treinamento | [Dev Guide](docs/development/contributing.md) |
| **Evals** | Novos datasets, scorers, configs de benchmark | [Dev Guide](docs/development/contributing.md) |
| **Channels** | Integrações de plataforma de chat | [Dev Guide](docs/development/contributing.md) |
| **Rust Port** | Ligações PyO3, paridade de crate com Python | Veja diretório `rust/` |

---

## Código de Conduta

Este projeto segue o [Código de Conduta do Contributor Covenant](CODE_OF_CONDUCT.md). Ao participar, você concorda em cumprir este código.

---

## Dúvidas?

- Abra uma [Discussion](https://github.com/open-jarvis/OpenJarvis/discussions) para perguntas e ajuda
- Verifique a [documentação](https://open-jarvis.github.io/OpenJarvis/) para guias e referência de API
