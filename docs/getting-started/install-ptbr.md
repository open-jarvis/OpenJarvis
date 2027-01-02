# Instalação

## Guias específicos por plataforma

| Plataforma | Comando | Guia Detalhado |
|---|---|---|
| **macOS** | `curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh \| bash` | [Instalação macOS](macos.md) |
| **Linux** | `curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh \| bash` | [Instalação Linux](linux.md) |
| **WSL2 no Windows** | `curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh \| bash` (executar dentro de Ubuntu) | [Instalação WSL2](wsl2.md) |
| **Windows Nativo** | `irm https://open-jarvis.github.io/OpenJarvis/install.ps1 \| iex` | [Instalação Windows Nativa](windows-native.md) |
| **Interface Gráfica Desktop** | Baixar da [versão mais recente](https://github.com/open-jarvis/OpenJarvis/releases) | — |

Os instaladores bash e PowerShell fazem a mesma coisa em seus respectivos hosts. O resto desta página documenta o instalador bash em detalhes; o [guia Windows nativo](windows-native.md) é a referência equivalente para PowerShell.

## Instalador Bash

```bash
curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh | bash
```

O instalador baixa tudo para você — incluindo [uv](https://docs.astral.sh/uv/)
(o gerenciador de pacotes Python), o venv Python, Ollama e um pequeno modelo
inicial. **Você não precisa instalar uv ou qualquer outro pré-requisito primeiro.**

!!! info "URL de Instalação"
    Este script é servido diretamente do site GitHub Pages do projeto,
    então HTTPS sempre funciona. Você também pode ver `https://openjarvis.ai/install.sh`
    referenciado em docs mais antigas — esse domínio é operado pela comunidade e teve
    problemas intermitentes de TLS ([#337](https://github.com/open-jarvis/OpenJarvis/issues/337)).
    A URL `open-jarvis.github.io` acima é a canônica.

Cerca de 3 minutos em uma conexão banda larga típica. Digite `jarvis` para começar a conversar.

Antes de enviar qualquer análise de instalação, o instalador Bash exibe um
aviso dedicado compartilhamento opcional: **Pressione Enter ou Y para consentir, ou N para
recusar**. A escolha também controla análise em tempo de execução. Sem terminal, EOF ou
entrada cancelada deixa compartilhamento desligado. Veja [Telemetria](../telemetry.md) para detalhes.

### Revisar antes de executar

Use um diretório novo e vazio para baixar e revisar o instalador. Se o download falhar, pare aí.

```bash
curl -fsSL https://open-jarvis.github.io/OpenJarvis/install.sh -o install.sh && less install.sh
```

Após revisar o script salvo, execute-o do mesmo diretório:

```bash
bash install.sh
```

No Windows nativo, baixe e abra o script no Notepad:

```powershell
Invoke-WebRequest -UseBasicParsing -Uri 'https://open-jarvis.github.io/OpenJarvis/install.ps1' -OutFile '.\install.ps1' -ErrorAction Stop
notepad '.\install.ps1'
```

Após revisar o arquivo, execute-o do mesmo diretório. O flag de política de execução
se aplica ao novo processo PowerShell. Group Policy ainda tem precedência.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Ambos os scripts buscam fonte OpenJarvis no momento da instalação. Se ferramentas estiverem faltando,
o script Bash pode baixar instaladores uv, Ollama e Rust. No Windows, o
script pode baixar o instalador uv e `OllamaSetup.exe`, e usar `winget` para
instalar Python ou Git. Revisar o script salvo cobre apenas o
download inicial. Veja [O que o instalador faz](#o-que-o-instalador-faz) e o
[guia Windows nativo](windows-native.md) para o resto da configuração.

## O que o instalador faz

| Fase | Passo | Onde |
|---|---|---|
| Foreground | Instalar `uv` (gerenciador de pacotes Python) | `~/.cargo/bin/` ou `~/.local/bin/` |
| Foreground | Clonar repo OpenJarvis | `~/.openjarvis/src/` |
| Foreground | Criar venv Python 3.11 | `~/.openjarvis/.venv/` |
| Foreground | `uv pip install -e .` (instalação editável) | venv |
| Foreground | Instalar Ollama | padrão do sistema |
| Foreground | Iniciar `ollama serve` | systemd-user / launchd / nohup |
| Foreground | Puxar `qwen3.5:2b` (~1.5 GB) | Loja de modelos Ollama |
| Foreground | Escrever `config.toml` (hardware + engine + modelo auto-detectados) | `~/.openjarvis/config.toml` |
| Foreground | Symlink `jarvis` e `jarvis-uninstall` | `~/.local/bin/` |
| Foreground | Adicionar `~/.local/bin` a PATH se faltando (com aviso na tela) | `~/.bashrc` ou `~/.zshrc` |
| Background | Instalar toolchain Rust via rustup | `~/.cargo/` |
| Background | Construir extensão maturin (memória + recursos de segurança) | venv |
| Background | Puxar modelos de hardware-tier e tier+1 | Loja de modelos Ollama |

## O que o instalador NÃO toca

- Suas instalações Python existentes
- Seu `~/.bashrc` / `~/.zshrc` exceto adicionar uma linha PATH (com aviso na tela)
- Seus modelos Ollama existentes
- Qualquer outra ferramenta ou dotfile

## Re-execuções idempotentes

Re-executar a linha curl é seguro. O instalador lê `~/.openjarvis/.state/install-state.json` e pula passos completados. Se seu venv foi destruído, re-executar o conserta.

## Caminho rápido de nuvem

Se qualquer uma dessas variáveis env estiver definida quando você instalar ou executar `jarvis init`, o instalador/init propõe nuvem como padrão e escreve o provedor correspondente em `config.toml`:

- `OPENROUTER_API_KEY`
- `ANTHROPIC_API_KEY`
- `OPENAI_API_KEY`
- `GOOGLE_API_KEY` (ou `GEMINI_API_KEY`)

Local-first permanece o padrão quando nenhuma chave está em env. Precedência é OpenRouter > Anthropic > OpenAI > Google.

## Flags

| Flag | Efeito |
|---|---|
| `--minimal` | Pular o pull de modelo foreground. Primeiro chat precisará esperar o pull bg terminar. |
| `--no-bg-orchestrator` | Não desanexar o pipeline de trabalho em background. (Principalmente para testes.) |
| `--force` | Re-executar todos os passos mesmo se `install-state.json` diz que estão feitos. |
| `--analytics` | Consentir a análise de instalação e uso em tempo de execução sem solicitar. |
| `--no-analytics` | Recusar análise sem solicitar. |

## Sobrescritas de Ambiente

| Variável | Padrão | Propósito |
|---|---|---|
| `OPENJARVIS_HOME` | `$HOME/.openjarvis` | Local de instalação. |
| `OPENJARVIS_REPO_URL` | `https://github.com/open-jarvis/OpenJarvis.git` | Repo de fonte para passo de clone. |

## Desinstalar

```bash
jarvis-uninstall
```

Remove `~/.openjarvis/`, `~/.local/bin/jarvis` e `~/.local/bin/jarvis-uninstall`. Deixa Ollama, uv e toolchain Rust no lugar (podem ser usados por outras ferramentas); o script imprime dicas de remoção.

## Atualizando

```bash
jarvis self-update
```

Busca histórico de tags de lançamento, puxa o fonte mais recente com atualização
somente fast-forward, e reconstrói OpenJarvis no ambiente Python que iniciou Jarvis.
Extras previamente instalados são preservados. Instalações shallow mais antigas são consertadas
automaticamente então `jarvis --version` relata uma versão derivada de tags de lançamento.

Use `jarvis self-update --check` para visualizar o plano de atualização, ou `--yes` para pular
o aviso de confirmação. Se Git relata um conflito ou branch divergido, resolva
antes de tentar novamente; self-update não reseta mudanças locais.

## Solução de Problemas

### "command not found: jarvis"

`~/.local/bin` não está em seu PATH. Execute `source ~/.bashrc` (ou `~/.zshrc`) ou abra um novo terminal.

### "memory features unavailable"

Extensão Rust ainda não terminou de construir (ou falhou). Verifique status:

```bash
jarvis doctor
```

Tente manualmente novamente:

```bash
~/.openjarvis/.scripts/install-rust.sh && ~/.openjarvis/.scripts/build-extension.sh
```

### Um modelo maior falhou em fazer download

Verifique status e tente novamente:

```bash
jarvis doctor
~/.openjarvis/.scripts/pull-model.sh qwen3.5:9b
```

### Atrás de um proxy corporativo

Defina `HTTPS_PROXY` e `CURL_CA_BUNDLE` em seu ambiente antes de executar o instalador.
