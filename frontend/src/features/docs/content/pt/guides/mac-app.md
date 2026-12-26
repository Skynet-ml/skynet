[Ver todas as plataformas](/download)

O app Skynet para Mac executa o Skynet no seu próprio computador. Nas execuções locais, a sua própria chave do fornecedor paga as chamadas de modelo, e o Skynet não cobra nenhuma taxa de modelo. Um agente de código, como o proponente, pode rodar numa CLI de programação com sessão iniciada no seu Mac, e o plano da sua CLI paga esse agente. Você também pode vincular o app à sua conta hospedada do Skynet.

## Requisitos

- Um Mac com Apple silicon e macOS 26 ou mais recente. Não existe versão para Intel.
- Sem Docker. O app inclui o runtime `container` da Apple. Ele executa o Postgres e o sandbox de cada job, cada um na sua própria VM Linux leve. Você não precisa de senha de administrador.
- Uma conexão de rede na primeira abertura. O app baixa um kernel Linux e a imagem do Postgres.
- Uma CLI de programação com sessão iniciada:
  - Claude Code (`claude`) 2.1.226 ou mais recente, ou
  - Codex (`codex`) 0.160.0 ou mais recente.

> [!WARNING]
> O Codex precisa usar um login do ChatGPT. Um login com chave de API não serve. Um login guardado no Keychain do macOS também não serve.

### Configurar o Codex

O Codex precisa guardar as credenciais em um arquivo. Siga estes passos antes da primeira abertura:

1. Abra `~/.codex/config.toml` e adicione esta linha:

```toml
cli_auth_credentials_store = "file"
```

2. Entre com a sua conta do ChatGPT:

```bash
codex login
```

## Instalar o app

As builds têm assinatura ad hoc e não são notarizadas. O macOS as bloqueia até você remover a marca de quarentena.

1. Abra o arquivo `.dmg`.
2. Arraste **Skynet** para **Aplicativos**.
3. Execute este comando no Terminal:

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Abra o Skynet em **Aplicativos**.

> [!NOTE]
> A primeira abertura leva vários minutos. O app baixa o kernel Linux e a imagem do Postgres, carrega a imagem do sandbox e instala os pacotes Python.

## O que acontece na abertura

O app executa estes passos, nesta ordem:

1. Ele lê o `PATH` do seu shell de login, para encontrar sua CLI.
2. Ele verifica o macOS e inicia o runtime `container` da Apple incluído. Depois, verifica sua CLI de programação.
3. Ele inicia um banco de dados Postgres local na sua própria VM Linux.
4. Ele carrega a imagem de sandbox incluída `skynet-local-sandbox`. Cada job roda na sua própria VM Linux.
5. Atualiza o esquema do banco de dados.
6. Inicia a API local e o app web, e mostra o app web na janela.

### Verificações iniciais

O app mostra uma lista de verificações: **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** e **Account**. Se uma verificação falhar, o app mostra uma tela que explica o que fazer:

| Tela                             | O que fazer                                                                       |
| -------------------------------- | --------------------------------------------------------------------------------- |
| **Update macOS**                 | Atualize para o macOS 26 ou mais recente.                                         |
| **Start the container runtime**  | Verifique sua conexão de rede. A primeira inicialização baixa o kernel Linux.     |
| **The sandbox image is missing** | Instale uma versão completa do app.                                               |
| **Install a coding CLI**         | Instale o Claude Code ou o Codex.                                                 |
| **Update your coding CLI**       | Atualize a CLI para a versão mínima indicada acima.                               |
| **Sign in to your CLI**          | Entre na CLI pelo Terminal.                                                       |
| **Usage limit reached**          | Aguarde o horário de redefinição. Novos jobs podem começar depois da redefinição. |

Clique em **Check again** depois de corrigir o problema. Clique em **Open logs** para ver os arquivos de log. Na tela **Usage limit reached**, você pode clicar em **Open Skynet anyway**.

## Mover seus dados do Docker

As versões anteriores do app guardavam o banco de dados no Docker. Na primeira abertura de uma versão nova, o app copia esses dados uma vez. Ele não altera os dados no Docker.

- Se o Docker estiver rodando e tiver seu banco de dados anterior, o app copia os dados para o novo banco de dados.
- Se o Docker estiver parado ou não estiver instalado, o app mostra um aviso. Para copiar os dados, inicie o Docker Desktop e clique em **Try again**. Para começar com um banco de dados vazio, clique em **Try again** e deixe o Docker parado.
- Se a cópia falhar, corrija o problema e clique em **Try again**. Ou clique em **Start without old data**. Os dados antigos ficam no Docker.

Se você começou com um banco de dados vazio, uma abertura posterior com o Docker rodando mostra a tela **Choose your database**:

- **Keep the current database** mantém o banco de dados que você usa agora.
- **Replace with the earlier data** o substitui pelos dados do Docker.

Antes de uma substituição, o app salva um backup do banco de dados atual na pasta `backups/` dentro de `~/Library/Application Support/Skynet`. Se a substituição falhar, o app restaura o backup. Se o app parar durante uma substituição, a próxima abertura restaura o backup.

> [!NOTE]
> Depois da cópia, você pode remover os dados antigos com `docker volume rm skynet-local-pgdata`. Depois, você pode desinstalar o Docker Desktop.

## Execuções locais

Nas execuções locais, o modelo de otimização usa a sua própria chave do fornecedor. O menu de modelos mostra os modelos das chaves que você salvou e que estão verificadas. A nota do orçamento diz: "A sua chave do fornecedor paga as chamadas ao modelo. Um agente de código no seu plano de CLI usa esse plano. A Skynet não cobra nada." Sem nenhuma chave verificada, o menu fica vazio e a dica diz: "Adicione uma chave do fornecedor para escolher um modelo. Paga a sua chave; a Skynet não cobra nada." Para adicionar uma chave, selecione o botão da chave ao lado da dica (**Gerir chaves**).

Os nomes das CLIs no app são **Claude Code** e **Codex**.

> [!NOTE]
> O app remove as chaves de API do ambiente dos processos que ele inicia. Assim, a CLI usa a sua assinatura, e não uma chave de API.

### Executar o proponente na sua CLI

A configuração **Executar o proponente na minha CLI** controla onde o agente proponente roda. As opções são **Motor do agente (padrão)** e **Desligado (proponente isolado)**.

**Acesso do proponente** define o que a CLI pode acessar:

- **Apenas área de trabalho** é o padrão. Ele depende da sandbox própria de cada CLI.
- **Acesso total** executa a CLI com os seus privilégios de usuário.

> [!WARNING]
> Com **Acesso total**, a CLI pode ler, alterar e excluir qualquer arquivo que você pode, e acessar a rede. O modo acceptEdits do Claude não isola a rede, mesmo com **Apenas área de trabalho**.

## Vincular à sua conta Skynet

Você precisa de uma conta Skynet para usar o app. Quando você entra, o app vincula este Mac à sua conta.

### Entrar neste Mac

1. Clique em **Get started**.
2. Na etapa **Sign in to Skynet**, clique em **Continue with Google** ou **Continue with GitHub**. Seu navegador padrão abre. Entre por lá e clique em **Continuar para a app para Mac**. O navegador leva você de volta ao app.
3. Ou digite seu endereço de e-mail e clique em **Continue with email**. Digite o código que o Skynet envia para você e clique em **Verify code**. Se a sua conta usa um app autenticador, digite o código dele também.

Se o login falhar, o app mostra o erro. Tente de novo.

Quando vinculado, o Mac pode:

- Ver o seu nome e o seu e-mail.
- Ver o seu saldo.
- Sincronizar as suas execuções com a sua conta.
- Usar modelos hospedados, pagos com o seu saldo.
- Usar as suas fontes de dados conectadas.
- Pesquisar e navegar na web pelo Skynet.

O vínculo usa um fluxo de login seguro (OAuth com PKCE). O app guarda os tokens criptografados no seu Mac. Quando você desvincula, o Skynet revoga os tokens.

### Limites do vínculo

| Limite                              | Valor                                      |
| ----------------------------------- | ------------------------------------------ |
| Macs vinculados por conta           | 10                                         |
| Validade do token de acesso         | 1 hora; depois o app o renova              |
| Tempo limite de inatividade         | 30 dias sem uso                            |
| Idade máxima do vínculo             | 365 dias                                   |

Depois do tempo limite de inatividade ou da idade máxima, vincule o Mac de novo.

### Status do vínculo

O app mostra um destes estados: **Modo local**, **Sessão iniciada neste computador**, **Entre para sincronizar** ou **Sessão iniciada (offline)**.

## Serviços e dados locais

Todos os serviços locais escutam apenas em `127.0.0.1`:

| Serviço   | Faixa de portas  |
| --------- | ---------------- |
| API       | 48100 a 48119    |
| App web   | 48120 a 48139    |

O app guarda os dados em `~/Library/Application Support/Skynet`. A pasta `logs/` contém `desktop.log`, `api.log`, `frontend.log`, `migrate.log` e `sandbox-build.log`.

Quando você fecha o app, ele para o app web, a API, o Postgres e todas as VMs de sandbox dos jobs.

### Redefinir o app

> [!WARNING]
> Estes comandos excluem todos os dados locais, incluindo as suas execuções e os seus conjuntos de dados locais.

Feche o app primeiro. Depois execute:

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Próximos passos

- [Inicie uma execução](/docs/guides/submit).
- Leia sobre a [cobrança](/docs/concepts/billing) dos modelos hospedados.
- Leia [Segurança](/docs/security).
