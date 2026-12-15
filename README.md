# Bitrix24 MCP: converse com o seu CRM no Claude

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![Licença MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-green)
![Somente leitura](https://img.shields.io/badge/Bitrix24-somente%20leitura-orange)

Servidor [MCP](https://modelcontextprotocol.io) que conecta o **Claude Desktop** a um portal **Bitrix24 (cloud)**.
Você faz perguntas em português e o Claude consulta leads, negócios, funis, conversas de WhatsApp, chamadas e o
histórico de etapas, sempre em **modo somente leitura**.

```
Você:   Quantos leads entraram este mês e quantos já foram qualificados? Compare com o mês passado.
Claude: (conta os leads, lê o histórico de etapas e responde com os números, o período e o critério usado)
```

**Destaques**

- 🔒 **Somente leitura, com defesa em profundidade.** Nenhuma ferramenta cria, altera ou exclui dados.
- 📦 **Instalação sem terminal.** Uma extensão `.mcpb` para o Claude Desktop (Mac e Windows): você só informa o
  webhook do portal. Sem Docker e sem Python instalado.
- 💬 **Além do CRM.** Conversas de Canais Abertos (WhatsApp, Instagram, chat do site), chamadas e transcrições.
- 🛡️ **Privacidade.** Campos sensíveis são removidos e e-mails/CPFs/telefones são mascarados nos textos.
- 🏢 **Vários portais, se precisar.** Via Docker, o mesmo servidor atende vários portais independentes.

---

## Sumário

1. [O que dá para perguntar](#1-o-que-dá-para-perguntar)
2. [Como funciona a segurança](#2-como-funciona-a-segurança)
3. [Passo 1: criar o webhook no Bitrix24](#3-passo-1-criar-o-webhook-no-bitrix24)
4. [Passo 2: instalar a extensão `.mcpb`](#4-passo-2-instalar-a-extensão-mcpb)
5. [Personalizar a extensão (`manifest.json`)](#5-personalizar-a-extensão-manifestjson)
6. [Docker e vários portais](#6-docker-e-vários-portais)
7. [Ferramentas disponíveis](#7-ferramentas-disponíveis)
8. [Privacidade e LGPD](#8-privacidade-e-lgpd)
9. [Desenvolvimento](#9-desenvolvimento)

---

## 1. O que dá para perguntar

- "Quantos leads entraram este mês, por origem?"
- "Liste os 20 negócios mais recentes do funil *Vendas*, com etapa e responsável."
- "Quantos negócios entraram na etapa *Proposta enviada* em novembro, independentemente de quando foram criados?"
- "Quais campos personalizados existem em Leads? Qual deles é o *Segmento*?"
- "Quantos atendimentos de WhatsApp tivemos na semana passada, e qual o tempo médio de primeira resposta por operador?"
- "Leia as conversas do lead 1234 e resuma o que o cliente pediu."
- "Quantas chamadas recebidas foram perdidas em novembro, por operador?"
- "Resuma a transcrição da última ligação com o negócio 987."
- "Quais templates de WhatsApp foram enviados em novembro, com qual taxa de leitura, e quantos leads responderam depois?"

---

## 2. Como funciona a segurança

São **duas camadas independentes**:

1. **No servidor (este código):**
   - Uma *allowlist* explícita de métodos REST de leitura. Qualquer outro método é recusado antes de sair
     qualquer requisição.
   - Métodos com `add`, `update`, `delete`, `set`, `bind`, `unbind`, `start`, `complete`, `send`, `import` ou
     `attach` no nome são bloqueados **mesmo que alguém os coloque na allowlist por engano**.
   - Cada comando dentro de um `batch` também é validado, e `batch` aninhado é proibido.
   - Não existe ferramenta genérica do tipo "chamar qualquer método".
   - Webhooks nunca aparecem em respostas nem em logs. Tudo isso é coberto por testes automatizados.
2. **No Bitrix24:** o webhook herda as permissões do usuário que o criou. Criando-o com um **usuário técnico
   com papel somente leitura** (passo 1), o próprio Bitrix24 recusa qualquer escrita, mesmo que a primeira
   camada falhasse.

---

## 3. Passo 1: criar o webhook no Bitrix24

Faça isto no portal que você quer conectar.

### 3.1 Usuário técnico somente leitura (recomendado)

1. Convide um usuário dedicado, por exemplo `integracao.claude@suaempresa.com.br`. Evite usar uma conta pessoal
   ou de administrador.
2. Em **CRM → Configurações → Permissões de acesso**, crie um papel **"Somente leitura"**:
   - **Ler**: o escopo desejado em cada entidade (Leads, Negócios, Contatos, Empresas, Smart Processes...),
     normalmente "Todos".
   - **Adicionar / Editar / Excluir / Exportar / Importar**: **Nenhum**.
3. Atribua esse papel ao usuário técnico.
4. *(Opcional, para conversas)* Em **Contact Center → Canais Abertos → Permissões de acesso**, dê ao usuário
   técnico permissão para **ver o histórico de todas as conversas** e **ver estatísticas**. Não conceda
   "entrar na conversa", "transferir" nem permissões de configuração.
5. *(Opcional, para chamadas)* Em **Telefonia → Permissões de acesso**, conceda **Estatísticas de chamadas →
   Ver → Todos**.
6. Transcrições de chamadas exigem leitura no registro do CRM vinculado e o recurso de transcrição por IA
   habilitado no portal.

### 3.2 Webhook de entrada (logado como o usuário técnico)

1. Acesse **Aplicativos → Recursos para desenvolvedores → Outro → Webhook de entrada**
   (em versões mais antigas: *Aplicativos → Webhooks → Adicionar webhook → Webhook de entrada*).
2. Em **Permissões**, marque somente:

   | Escopo | Para quê | Obrigatório? |
   |---|---|---|
   | **CRM** (`crm`) | Leads, negócios, contatos, empresas, funis, atividades, timeline, transcrições | Sim |
   | **Usuários** (`user`) | Nomes dos responsáveis | Sim |
   | **Canais Abertos** (`imopenlines`) | Conversas de WhatsApp, Instagram, chat do site | Só se for usar conversas |
   | **Telefonia** (`telephony`) | Histórico de chamadas | Só se for usar chamadas |

3. Salve e copie a URL gerada:

   ```
   https://seu-portal.bitrix24.com.br/rest/<id_usuario>/<token>/
   ```

   > ⚠️ **Essa URL é uma senha.** Quem tem a URL lê o seu CRM. Não cole em chats, e-mails, prints ou no
   > repositório. Se ela vazar, apague o webhook no Bitrix24 e crie outro.

---

## 4. Passo 2: instalar a extensão `.mcpb`

A extensão `.mcpb` é um pacote que o Claude Desktop instala com poucos cliques. Ele traz o servidor e a tela de
configuração. **Não é preciso ter Python, Docker nem usar o terminal**: o Claude Desktop baixa e gerencia o
Python e as dependências da extensão.

### 4.1 Obter o arquivo

- **Opção A, pronto:** baixe o `bitrix24.mcpb` da página de [**Releases**](../../releases/latest).
- **Opção B, gerar o seu** (para personalizar, veja a [seção 5](#5-personalizar-a-extensão-manifestjson)).
  Requer [Node.js](https://nodejs.org):

  ```bash
  git clone <url-deste-repositorio>
  cd mcp_bitrix24_default
  bash extensao/build.sh        # gera dist/bitrix24.mcpb
  ```

### 4.2 Instalar no Claude Desktop

1. Atualize o Claude Desktop para a versão mais recente.
2. Abra **Configurações → Extensões**.
3. Clique em **Configurações avançadas → Instalar extensão...** e escolha o `bitrix24.mcpb`.
   No Mac, também dá para dar dois cliques no arquivo. No Windows, dois cliques às vezes não abrem nada:
   use o caminho pelas configurações.
4. Confirme a instalação e preencha a tela de configuração (próximo item).
5. Garanta que a extensão está **ativada** e abra uma conversa nova. As ferramentas aparecem no menu de
   ferramentas/conectores.

### 4.3 Preencher a tela de configuração

Só o webhook é obrigatório. Os demais campos já vêm com valores padrão.

| Campo | O que preencher | Exemplo |
|---|---|---|
| **Webhook de entrada do Bitrix24** | URL do webhook criado no passo 1 (**obrigatório**) | `https://seu-portal.bitrix24.com.br/rest/12/abc.../` |
| **Fuso horário de referência** | Fuso usado nos filtros de período | `America/Sao_Paulo` |
| **Campos ocultos** | Campos removidos de todas as respostas | `PHONE,EMAIL,UF_CRM_CPF` |
| **Mascarar dados pessoais em textos** | Troca e-mails, CPFs e telefones por marcadores em conversas e transcrições | ativado |
| **Máximo de registros por consulta** | Teto por chamada de ferramenta | `500` |

- O webhook é marcado como **sensível**: o Claude Desktop o guarda no cofre de senhas do sistema (Keychain no
  Mac, Credential Manager no Windows), e não no pacote.
- Para mudar algo depois: **Configurações → Extensões → Bitrix24 CRM → Configurar**.

### 4.4 Testar

Numa conversa nova, pergunte: **"Quantos leads foram criados este mês no Bitrix24?"** e depois
**"Liste os funis e etapas de negócios."**.

### 4.5 Problemas comuns

| Sintoma | Causa provável e solução |
|---|---|
| "Nenhuma conta válida configurada" | Webhook vazio ou fora do formato `https://.../rest/<número>/<token>/`. Copie a URL de novo, inteira. |
| "Acesso negado pelo Bitrix24 (... INSUFFICIENT_SCOPE)" | Falta um escopo no webhook (ex.: `imopenlines` para conversas). Edite o webhook no Bitrix24 e marque o escopo; a URL costuma continuar a mesma. |
| "Acesso negado" em registros específicos | O papel do usuário técnico não permite ler aquela entidade ou funil. |
| As ferramentas não aparecem | Confira se a extensão está ativada e abra uma conversa nova. Reinicie o Claude Desktop. |
| Atualizei a extensão e nada mudou | Aumente `version` no `manifest.json` antes de gerar o pacote de novo. |
| Ver logs | Mac: `~/Library/Logs/Claude/` · Windows: `%APPDATA%\Claude\logs\` (arquivos `mcp*.log`). Webhooks nunca aparecem nos logs. |

---

## 5. Personalizar a extensão (`manifest.json`)

Tudo o que a extensão faz na instalação está em [`extensao/manifest.json`](extensao/manifest.json). Depois de
editar, gere o pacote de novo com `bash extensao/build.sh`. Três partes importam:

```jsonc
{
  "version": "1.0.0",                         // ① aumente a cada nova distribuição
  "server": {
    "mcp_config": {
      "env": {                                // ② variáveis que o servidor recebe
        "BITRIX_CONTAS": "conta1",
        "BITRIX_CONTA1_WEBHOOK": "${user_config.webhook}",
        "BITRIX_CONTA1_NOME": "Bitrix24",
        ...
      }
    }
  },
  "user_config": {                            // ③ campos da tela de configuração
    "webhook": { "type": "string", "sensitive": true, "required": true, ... },
    ...
  }
}
```

`${user_config.X}` é substituído pelo que a pessoa preencheu no campo `X` da tela de configuração.

O que costuma valer a pena ajustar:

- `display_name`, `description` e `author`: o que aparece na lista de extensões.
- `default` de `campos_ocultos`, `fuso_horario` e `max_registros`: valores pré-preenchidos para o seu time.
- `BITRIX_CONTA1_NOME`: como o Claude se refere ao portal nas respostas (padrão `Bitrix24`).
- Antes de redistribuir, **aumente `version`** para o Claude Desktop reconhecer a atualização.
- A especificação completa do formato está em
  [github.com/modelcontextprotocol/mcpb](https://github.com/modelcontextprotocol/mcpb).

> A extensão conecta **um portal**, de propósito: fica mais simples de instalar e de explicar. Para conectar
> vários portais, use o Docker ([seção 6](#6-docker-e-vários-portais)).

> Nunca escreva o **webhook** no manifesto. Ele precisa continuar como campo `sensitive` preenchido por cada
> pessoa. O `build.sh` aborta se encontrar algo parecido com uma URL de webhook nos arquivos do pacote.

---

## 6. Docker e vários portais

Útil para quem prefere rodar o servidor em container, usar outro cliente MCP ou conectar **mais de um portal**.

```bash
cp .env.example .env                       # preencha os webhooks
docker build -t bitrix24-mcp-readonly .
```

A imagem usa `python:3.12-slim` em multi-stage, roda como usuário não-root e conversa por stdio.

No `claude_desktop_config.json` (Mac: `~/Library/Application Support/Claude/`;
Windows: `%APPDATA%\Claude\`):

```json
{
  "mcpServers": {
    "bitrix24": {
      "command": "docker",
      "args": ["run", "-i", "--rm",
               "--env-file", "/caminho/para/mcp_bitrix24_default/.env",
               "bitrix24-mcp-readonly"]
    }
  }
}
```

No Windows, use caminhos como `C:\\Users\\voce\\mcp_bitrix24_default\\.env`. Se o Claude Desktop não achar o
`docker`, use o caminho absoluto (`which docker`).

### 6.1 Vários portais

- Liste os aliases em `BITRIX_CONTAS` (ex.: `vendas,suporte`) e preencha um bloco `BITRIX_<ALIAS>_*` para cada
  portal (veja o [`.env.example`](.env.example)). Aliases: minúsculos, sem espaço, até 32 caracteres (letras,
  números e `_`). `todas` é reservado.
- Com mais de um portal, o Claude **sempre pergunta qual usar** quando você não diz. `contar` e
  `listar_funis_e_etapas` aceitam `conta="todas"` para comparar os portais lado a lado.
- IDs **não** são comparáveis entre portais: o negócio 10 de um não tem relação com o negócio 10 de outro.

### 6.2 Variáveis de ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `BITRIX_CONTAS` | (obrigatória) | Aliases das contas, separados por vírgula |
| `BITRIX_<ALIAS>_WEBHOOK` | (obrigatória) | URL do webhook de entrada da conta |
| `BITRIX_<ALIAS>_NOME` | o alias | Nome legível |
| `BITRIX_<ALIAS>_DESCRICAO` | vazio | Finalidade da conta (ajuda o Claude a sugerir a certa) |
| `FUSO_HORARIO` | `America/Sao_Paulo` | Fuso de referência dos filtros de período (nome IANA) |
| `MAX_REGISTROS` | `500` | Teto de registros (ou mensagens) por chamada |
| `CAMPOS_OCULTOS` | `PHONE,EMAIL` | Campos removidos de todas as respostas |
| `MASCARAR_DADOS_EM_TEXTO` | `true` | Mascara e-mails, CPFs e telefones em mensagens, transcrições e comentários |
| `LOG_LEVEL` | `INFO` | Nível de log (stderr) |

Uma conta com alias inválido ou duplicado, ou com webhook ausente ou fora do formato, gera um erro no log e fica
de fora; as demais continuam funcionando.

---

## 7. Ferramentas disponíveis

Todas recebem `conta` (o alias do portal), exceto `listar_contas`. Com um único portal configurado, como na
extensão, `conta` é opcional. Com vários portais, é obrigatória, e só `contar` e `listar_funis_e_etapas` aceitam
`conta="todas"`.

| Ferramenta | Para que serve |
|---|---|
| `listar_contas` | Portais configurados (alias, nome e descrição). Nunca mostra webhooks |
| `listar_leads` / `listar_negocios` / `listar_contatos` / `listar_empresas` | Listagem com filtro, campos, ordenação, período e limite. Acrescenta o nome do responsável (`ASSIGNED_BY_NOME`) |
| `obter_lead` / `obter_negocio` / `obter_contato` / `obter_empresa` | Registro completo por ID |
| `listar_campos` | Código, título, tipo e opções dos campos, inclusive personalizados (`UF_CRM_*`) |
| `listar_funis_e_etapas` | Funis de negócios e etapas, com semântica (em andamento, ganho, perdido) |
| `listar_status` | Listas de referência (`STATUS`, `SOURCE`, `DEAL_TYPE`...) |
| `listar_smart_processes` / `listar_itens_smart_process` | Smart processes e seus itens |
| `listar_atividades` | Atividades do CRM |
| `listar_usuarios` | Só ID, nome, sobrenome, e-mail corporativo e departamentos |
| `contar` | Só o total, sem baixar registros (inclui chamadas) |
| `listar_historico_etapas` | Quando cada lead/negócio entrou em cada etapa, com agregação por etapa |
| `listar_canais_abertos` | Canais Abertos configurados (WhatsApp, chat...) |
| `listar_atendimentos` | Atendimentos num período: canal, operador, tempos, avaliação, vínculo com o CRM |
| `obter_conversa` | Mensagens de um atendimento, com lado (cliente, operador, bot) |
| `listar_conversas_do_registro` | Conversas vinculadas a um lead, negócio, contato ou empresa |
| `listar_chamadas` | Histórico de chamadas: tipo, resultado, duração, operador, gravação, transcrição |
| `obter_transcricao_chamada` | Transcrição de uma chamada |
| `listar_comentarios_timeline` | Comentários da timeline de um registro |
| `analisar_mensagens_whatsapp` | Mensagens de WhatsApp registradas como comentário na timeline (padrão de alguns apps do Marketplace): agrupa templates, totais por usuário, status e dia, e cruza com as respostas no Canal Aberto |

**Comportamento da API:** paginação automática (via `batch`, e pela técnica `>ID` acima de 2.500 registros);
cerca de 2 requisições por segundo por portal; novas tentativas com backoff em `QUERY_LIMIT_EXCEEDED`; timeout
de 30 s; erros claros sem stack trace nem token; aviso quando o resultado é truncado.

**Datas:** `data_inicio`/`data_fim` sem fuso usam o `FUSO_HORARIO` (`2026-11-01` = meia-noite nesse fuso). Uma
data com fuso explícito é respeitada. As datas devolvidas vêm no fuso do portal.

---

## 8. Privacidade e LGPD

Este servidor **expõe dados pessoais ao modelo de IA**: nomes, cargos, endereços e observações de leads,
contatos e empresas, além de conversas e transcrições.

- **Ajuste `CAMPOS_OCULTOS`** à política da sua empresa. Inclua os `UF_CRM_*` que guardam CPF, RG, data de
  nascimento, dados bancários ou de saúde (use `listar_campos` para descobrir os códigos). Os campos ocultos
  saem de **todas** as respostas, inclusive de listas, campos múltiplos e smart processes, e nem chegam a ser
  baixados.
- **Textos livres:** com `MASCARAR_DADOS_EM_TEXTO=true` (padrão), e-mails, CPFs e telefones dentro de mensagens,
  transcrições e comentários viram `[EMAIL]`, `[CPF]` e `[TELEFONE]`. A máscara é conservadora: números longos,
  como protocolos, podem ser mascarados como telefone.
- O código interno do cliente do WhatsApp (que contém o número) e os links de gravação nunca são expostos.
- **Princípio da necessidade:** restrinja o papel do usuário técnico às entidades necessárias.
- Antes de liberar para outras pessoas, alinhe com o time de TI/Segurança da Informação e com o encarregado
  de dados (DPO) da sua empresa, e confira os termos de uso de dados do seu plano do Claude.

---

## 9. Desenvolvimento

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q          # usa um portal Bitrix24 simulado; não acessa a internet
```

Testar com o [MCP Inspector](https://github.com/modelcontextprotocol/inspector) (requer Node.js):

```bash
npx @modelcontextprotocol/inspector docker run -i --rm --env-file .env bitrix24-mcp-readonly
```

**Publicar uma versão:** aumente `version` em `extensao/manifest.json` e `pyproject.toml`, crie uma tag
(`git tag v1.0.1 && git push --tags`) e o GitHub Actions roda os testes, gera o `.mcpb` e o anexa a um Release.

### Estrutura

```
src/bitrix24_mcp/
  server.py        # servidor MCP (stdio), instruções ao modelo e schema de `conta`
  config.py        # leitura e validação das contas
  registry.py      # um cliente isolado por conta + validação de `conta`
  client.py        # HTTP: allowlist, ritmo, novas tentativas, paginação/batch, erros
  allowlist.py     # métodos permitidos, termos proibidos, validação de batch
  sanitize.py      # CAMPOS_OCULTOS e mascaramento de segredos e dados pessoais
  fuso.py          # fuso horário de referência (FUSO_HORARIO)
  tools/           # ferramentas MCP (crm, catálogos, conversas, histórico, mensagens...)
tests/             # pytest com portal Bitrix24 simulado
extensao/          # manifest.json e build.sh da extensão .mcpb
```

### Contribuindo

Issues e pull requests são bem-vindos. Ao propor uma nova ferramenta, mantenha a regra de ouro: **somente
leitura**. Todo método REST novo precisa entrar na allowlist e ter teste.

---

## Licença

[MIT](LICENSE). Projeto independente, sem afiliação com a Bitrix24 ou com a Anthropic. Bitrix24 é marca
registrada de seus respectivos donos.
