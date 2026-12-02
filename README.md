<div align="center">
  <img src="assets/ara-81-logo.png" alt="ARA 81" width="360" />
  <h1>ARA 81 · Messaging Hub</h1>
  <p><strong>Conversas organizadas. Atendimento conectado.</strong></p>
  <p>Conector bidirecional entre WhatsApp e Instagram Direct e suas bases de trabalho.</p>
  <p><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" /> <img src="https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white" /> <img src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white" /> <img src="https://img.shields.io/badge/License-MIT-green.svg" /></p>
</div>

---

## Visão geral

O ARA 81 transforma mensagens recebidas em conversas rastreáveis. Cada conversa ocupa um card no quadro de atendimento; ao mudar sua etapa, o sistema atualiza as bases conectadas e pode enviar uma resposta automática ao cliente.

![Prévia do painel ARA 81](assets/ara81-preview.png)

### Fluxo de atendimento

![Demonstração animada do fluxo](assets/ara81-flow.gif)

## Recursos

- Quadro Kanban com etapas **Novo**, **Em atendimento**, **Aguardando** e **Resolvido**.
- Endpoint Meta para eventos do WhatsApp Cloud API e Instagram Messaging API, com validação HMAC opcional.
- Sincronização de cards com Notion, Airtable ou Google Sheets via webhook Apps Script.
- Atualização de registros existentes no Notion e Airtable para evitar duplicar um card por atualização.
- Mensagem de saída ao mudar de etapa, com modelos editáveis e variável `{nome}`.
- Modo de demonstração que funciona sem credenciais externas.
- SQLite persistente, API REST, registro de atividade e interface responsiva.
- Docker Compose com volume persistente para o banco.

## Interface

A caixa de entrada reúne os canais em um só quadro. Abra um card para consultar o histórico, responder ou alterar a etapa. O painel de automações permite editar o texto enviado em cada transição.

## Integrações

| Serviço | Direção | Configuração |
|---|---|---|
| WhatsApp Cloud API | Entrada e saída | `META_ACCESS_TOKEN`, `META_PHONE_NUMBER_ID` |
| Instagram Direct | Entrada e saída via Meta | `META_ACCESS_TOKEN`, `META_INSTAGRAM_ACCOUNT_ID` |
| Notion | Criação e atualização de páginas | `NOTION_TOKEN`, `NOTION_DATABASE_ID` |
| Airtable | Criação e atualização de registros | `AIRTABLE_TOKEN`, `AIRTABLE_BASE_ID`, `AIRTABLE_TABLE` |
| Google Sheets | Evento JSON de saída | `GOOGLE_SHEETS_WEBHOOK_URL` |

O modelo do Notion deve conter propriedades `Nome` (title), `Contato` (rich text), `Canal` (select), `Etapa` (status), `Última mensagem` (rich text) e `ARA ID` (rich text). No Airtable, crie campos com esses mesmos nomes. O endpoint de Sheets recebe um objeto JSON por POST; pode ser ligado a um Apps Script próprio.

## API

| Método | Rota | Uso |
|---|---|---|
| `GET` | `/health` | Estado do serviço |
| `GET` | `/api/overview` | Conversas, etapas e conectores |
| `GET` | `/api/conversations/{id}` | Conversa e mensagens |
| `PATCH` | `/api/conversations/{id}/stage` | Mudar etapa e executar automações |
| `POST` | `/api/conversations/{id}/messages` | Registrar/enviar resposta |
| `GET` / `POST` | `/webhooks/meta` | Verificação e recebimento de eventos Meta |
| `POST` | `/api/demo/inbound` | Criar conversa demonstrativa |

A documentação interativa da API fica disponível em `/docs` quando o serviço está em execução.

## Configuração

As variáveis aceitas estão listadas em [`.env.example`](.env.example). `OUTBOUND_MODE=log` mantém as saídas simuladas; `OUTBOUND_MODE=meta` habilita envio real pelos canais Meta configurados.

`META_VERIFY_TOKEN` valida a inscrição do webhook. `META_APP_SECRET`, quando definido, exige assinatura `X-Hub-Signature-256`. O serviço valida e persiste a mensagem recebida antes de tentar sincronizar os destinos, então uma indisponibilidade externa não descarta o evento.

## Privacidade e limites de envio

O envio automático depende do consentimento registrado no contato. Mensagens livres do WhatsApp respeitam a janela de atendimento da Meta; fora dela, a empresa precisa usar modelos aprovados. A aplicação não contorna limites ou políticas dos provedores. Credenciais ficam em variáveis de ambiente e não são gravadas no banco.

## Estrutura

```text
app/
  main.py              API, webhooks, automações e conectores
  static/              painel responsivo
assets/                logo e mídia de apresentação
Dockerfile             imagem do serviço
docker-compose.yml     serviço e volume persistente
```

## Licença

MIT. Consulte [`LICENSE`](LICENSE).
