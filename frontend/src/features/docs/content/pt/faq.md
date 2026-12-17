Esta página responde a perguntas comuns sobre o Skynet. Cada resposta tem um link para a página com todos os detalhes.

## Geral

### O que é o Skynet?

O Skynet é uma plataforma que otimiza repositórios com seus próprios dados e seu avaliador. Você envia um conjunto de dados, descreve a tarefa e inicia uma execução. A execução testa novas versões e as pontua em dados reservados. Para começar, leia o [Início rápido](/docs/quickstart).

### O que o Skynet pode otimizar?

O Skynet é o Optimize Anything: toda execução otimiza um repositório. Use um repositório do GitHub, GitLab ou Bitbucket que você já tem, ou deixe o Skynet criar um novo a partir da sua tarefa e dos seus dados. O código pode usar qualquer biblioteca.

Todos os motores trabalham com repositórios: GEPA, Best-of-N, AutoResearch e ShinkaEvolve.

O **Auto** é o padrão. Ele explora com vários motores e depois continua o GEPA a partir da melhor versão. Leia [Como a otimização funciona](/docs/concepts/optimization) e [Motores](/docs/concepts/engines).

### Quais idiomas a interface suporta?

A interface tem 24 idiomas. O hebraico é o idioma base, e o layout suporta texto da direita para a esquerda. A documentação em hebraico está em [/docs/he](/docs/he).

### O Skynet é open source?

Sim. O código usa a licença AGPL-3.0. Se você oferecer uma versão modificada do Skynet como serviço, a licença exige que você compartilhe as suas alterações.

## Dados

### Quais tipos de arquivo posso enviar?

Você pode enviar arquivos CSV, JSON, `.xlsx` e `.xls`. Em arquivos Excel, o Skynet lê apenas a primeira planilha. Veja [Preparar um conjunto de dados](/docs/guides/datasets).

### Os meus dados não têm rótulos. O que posso fazer?

Peça ao agente para rotular o conjunto de dados. O agente cria uma visualização de rotulagem para ele. Nela, você rotula as linhas por conta própria ou deixa um modelo de IA sugerir rótulos enquanto você os revisa. Veja o [painel do agente](/docs/guides/agent-panel).

### Quem pode ver as minhas execuções e os meus conjuntos de dados?

> [!WARNING]
> Por padrão, novas execuções têm a visibilidade **Pública**. Uma execução pública aparece na pesquisa pública, e qualquer pessoa pode navegar pelos resultados dela.

Defina **Visibilidade** como **Privada** ao enviar uma execução para mantê-la fora da pesquisa pública. Novos conjuntos de dados têm o acesso **Restrito**: só você e as pessoas que você convidar podem abri-los. Veja [Compartilhamento](/docs/guides/sharing) e [Segurança](/docs/security).

### Os provedores de modelos treinam com os meus prompts?

Por padrão, não. A opção padrão de **Privacidade dos dados dos modelos** é **Sem treino**. Ela envia prompts apenas para provedores que não treinam com eles e não os guardam. Essa configuração vale para chamadas que o Skynet cobra do seu saldo. Chamadas BYOK pelo OpenRouter seguem as configurações de privacidade da sua conta OpenRouter. Chamadas BYOK diretas seguem a política de dados do provedor. Veja [Segurança](/docs/security).

## Cobrança

### Como o Skynet cobra pelas execuções?

O Skynet usa um saldo pré-pago. O uso de modelos gerenciados e sua margem, além do uso da sandbox, são medidos. Há uma taxa para recarregar o saldo. Antes de o trabalho pago começar, o Skynet reserva uma margem na sua carteira e no orçamento da execução. Veja [Cobrança](/docs/concepts/billing).

### Posso usar a minha própria chave de provedor de modelos?

Sim. Com sua própria chave (BYOK), o provedor cobra os tokens do modelo na sua chave. Skynet não cobra taxa pelo modelo. O orçamento da execução cobre apenas o uso da sandbox. O Skynet criptografa a sua chave e nunca a mostra de novo. Veja [Cobrança](/docs/concepts/billing) e [Segurança](/docs/security).

### Posso usar o Skynet sem pagar pelas chamadas de modelo?

Não totalmente. Nas execuções locais do [app para Mac](/docs/guides/mac-app), o Skynet não cobra nenhuma taxa de modelo, mas a sua própria chave do fornecedor paga ao seu fornecedor as chamadas de modelo. Um agente de código, como o proponente, pode rodar no Claude Code ou no Codex, com sessão iniciada no seu Mac. Nesse caso, o plano da sua CLI paga esse agente. Se você vincular o Mac à sua conta hospedada, os modelos hospedados são pagos com o seu saldo.

## Ferramentas e integrações

### Posso controlar o Skynet a partir do meu próprio cliente de IA?

Sim. O Skynet tem um servidor MCP em `https://mcp.skynetml.com/mcp`. Você entra com OAuth. O servidor tem estas ferramentas: `check_run`, `start_run`, `get_run`, `list_runs` e `stop_run`. Veja [MCP](/docs/mcp).

### Existe uma API?

Sim. Gere um token de API em Definições e envie-o como `Authorization: Bearer <token>`. Cada usuário tem um token válido por vez. Veja [API](/docs/api).

### O painel do agente pode excluir as minhas execuções?

Só se você permitir. No modo padrão **Perguntar**, o agente pergunta antes de cada ação. No modo **Automático**, ele ainda pergunta antes de ações destrutivas, como excluir ou enviar. Veja [Painel do agente](/docs/guides/agent-panel).
