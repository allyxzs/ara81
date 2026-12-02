from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).parent
DB_PATH = os.getenv("DATABASE_PATH", "./ara81.db")
STAGES = {"Novo": "#8b9bb2", "Em atendimento": "#71a8ff", "Aguardando": "#ffc56e", "Resolvido": "#7bd8ad"}
app = FastAPI(title="ARA 81", description="Conector bidirecional de mensageria e bases de trabalho", version="1.0.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS conversations (
          id TEXT PRIMARY KEY, customer TEXT NOT NULL, contact TEXT NOT NULL,
          channel TEXT NOT NULL, preview TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'Novo',
          unread INTEGER NOT NULL DEFAULT 0, consent INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT NOT NULL, external_id TEXT, last_message_at TEXT
        );
        CREATE TABLE IF NOT EXISTS messages (
          id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
          direction TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'received', external_id TEXT,
          FOREIGN KEY(conversation_id) REFERENCES conversations(id)
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
          detail TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stage_messages (
          stage TEXT PRIMARY KEY, body TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS external_records (
          conversation_id TEXT NOT NULL, provider TEXT NOT NULL, external_id TEXT NOT NULL,
          PRIMARY KEY(conversation_id,provider)
        );
        """)
        defaults = {
          "Em atendimento": "Oi {nome}! Já estamos cuidando da sua solicitação. 😊",
          "Aguardando": "Oi {nome}! Estamos aguardando uma informação para continuar. Pode responder por aqui quando puder.",
          "Resolvido": "Oi {nome}! Sua solicitação foi concluída. Se precisar de mais alguma coisa, é só chamar! ✨"
        }
        for stage, body in defaults.items():
            c.execute("INSERT OR IGNORE INTO stage_messages(stage,body) VALUES (?,?)", (stage, body))
        if c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0:
            seed_demo(c)


def log_event(c, kind: str, detail: str):
    c.execute("INSERT INTO events(kind,detail,created_at) VALUES (?,?,?)", (kind, detail, now()))


def seed_demo(c):
    samples = [
      ("wa-5511998765432", "Mariana Costa", "+55 11 99876-5432", "WhatsApp", "Oi! Gostaria de saber mais sobre o orçamento.", "Novo", 1, 1, "wamid.demo.1"),
      ("ig-mateus", "Mateus Oliveira", "@mateus.oliveira", "Instagram", "Vocês atendem aos sábados?", "Em atendimento", 0, 1, "ig.demo.2"),
      ("wa-5511987654321", "Camila Ferreira", "+55 11 98765-4321", "WhatsApp", "Perfeito, obrigada pela ajuda!", "Aguardando", 0, 1, "wamid.demo.3"),
      ("ig-luiza", "Luiza Martins", "@luiza.martins", "Instagram", "Vi o produto no perfil e tenho uma dúvida.", "Resolvido", 0, 1, "ig.demo.4"),
    ]
    for id_, name, contact, channel, preview, stage, unread, consent, ext in samples:
        c.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?)", (id_, name, contact, channel, preview, stage, unread, now(), ext, now()))
        c.execute("INSERT INTO messages(conversation_id,direction,body,created_at,status) VALUES (?,?,?,?,?)", (id_, "in", preview, now(), "received"))
    log_event(c, "Sistema", "Ambiente de demonstração inicializado")


init_db()


def conversation_dict(row):
    return dict(row)


def get_conversation(c, cid):
    row = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
    if not row:
        raise HTTPException(404, "Conversa não encontrada")
    return row


async def sync_destination(conversation: dict[str, Any]):
    """Push a card to the configured destination; failures are recorded without losing webhook data."""
    async with httpx.AsyncClient(timeout=12) as client:
        token = os.getenv("NOTION_TOKEN")
        database_id = os.getenv("NOTION_DATABASE_ID")
        if token and database_id:
            props = {
              "Nome": {"title": [{"text": {"content": conversation["customer"]}}]},
              "Contato": {"rich_text": [{"text": {"content": conversation["contact"]}}]},
              "Canal": {"select": {"name": conversation["channel"]}},
              "Etapa": {"status": {"name": conversation["stage"]}},
              "Última mensagem": {"rich_text": [{"text": {"content": conversation["preview"][:1800]}}]},
              "ARA ID": {"rich_text": [{"text": {"content": conversation["id"]}}]},
            }
            headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28", "Content-Type": "application/json"}
            with db() as c: record = c.execute("SELECT external_id FROM external_records WHERE conversation_id=? AND provider='notion'", (conversation["id"],)).fetchone()
            r = await (client.patch(f"https://api.notion.com/v1/pages/{record['external_id']}", headers=headers, json={"properties": props}) if record else client.post("https://api.notion.com/v1/pages", headers=headers, json={"parent": {"database_id": database_id}, "properties": props}))
            r.raise_for_status()
            if not record:
                with db() as c: c.execute("INSERT OR REPLACE INTO external_records VALUES (?,?,?)", (conversation["id"], "notion", r.json()["id"]))
        airtable_token, base, table = os.getenv("AIRTABLE_TOKEN"), os.getenv("AIRTABLE_BASE_ID"), os.getenv("AIRTABLE_TABLE", "Leads")
        if airtable_token and base:
            url = f"https://api.airtable.com/v0/{quote(base, safe='')}/{quote(table, safe='')}"
            fields = {"Nome": conversation["customer"], "Contato": conversation["contact"], "Canal": conversation["channel"], "Etapa": conversation["stage"], "Última mensagem": conversation["preview"], "ARA ID": conversation["id"]}
            headers = {"Authorization": f"Bearer {airtable_token}"}
            with db() as c: record = c.execute("SELECT external_id FROM external_records WHERE conversation_id=? AND provider='airtable'", (conversation["id"],)).fetchone()
            r = await (client.patch(f"{url}/{record['external_id']}", headers=headers, json={"fields": fields}) if record else client.post(url, headers=headers, json={"fields": fields}))
            r.raise_for_status()
            if not record:
                with db() as c: c.execute("INSERT OR REPLACE INTO external_records VALUES (?,?,?)", (conversation["id"], "airtable", r.json()["id"]))
        sheets_url = os.getenv("GOOGLE_SHEETS_WEBHOOK_URL")
        if sheets_url:
            r = await client.post(sheets_url, json=conversation)
            r.raise_for_status()


async def send_message(conversation: dict[str, Any], body: str):
    mode = os.getenv("OUTBOUND_MODE", "log").lower()
    token, phone_id = os.getenv("META_ACCESS_TOKEN"), os.getenv("META_PHONE_NUMBER_ID")
    instagram_id = os.getenv("META_INSTAGRAM_ACCOUNT_ID")
    if mode != "meta" or not token or (conversation["channel"] == "WhatsApp" and not phone_id) or (conversation["channel"] == "Instagram" and not instagram_id):
        with db() as c:
            c.execute("INSERT INTO messages(conversation_id,direction,body,created_at,status) VALUES (?,?,?,?,?)", (conversation["id"], "out", body, now(), "simulated"))
            c.execute("UPDATE conversations SET preview=?,updated_at=? WHERE id=?", (body, now(), conversation["id"]))
            log_event(c, "Mensagem simulada", f"{conversation['customer']}: {body}")
        return "simulated"
    version = os.getenv("META_GRAPH_VERSION", "v22.0")
    if conversation["channel"] == "Instagram":
        url = f"https://graph.facebook.com/{version}/{instagram_id}/messages"
        payload = {"recipient": {"id": conversation["contact"]}, "message": {"text": body}}
    else:
        url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
        payload = {"messaging_product": "whatsapp", "to": conversation["contact"].replace("+", "").replace(" ", "").replace("-", ""), "type": "text", "text": {"body": body}}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(url, headers={"Authorization": f"Bearer {token}"}, json=payload)
        if r.is_error:
            with db() as c: log_event(c, "Falha de envio", r.text[:300])
            r.raise_for_status()
        data = r.json()
    external_id = (data.get("messages") or [{}])[0].get("id")
    with db() as c:
        c.execute("INSERT INTO messages(conversation_id,direction,body,created_at,status,external_id) VALUES (?,?,?,?,?,?)", (conversation["id"], "out", body, now(), "sent", external_id))
        c.execute("UPDATE conversations SET preview=?,updated_at=? WHERE id=?", (body, now(), conversation["id"]))
        log_event(c, "Mensagem enviada", f"WhatsApp → {conversation['customer']}")
    return "sent"


@app.get("/")
async def home():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/health")
async def health(): return {"ok": True, "service": "ara81", "time": now()}


@app.get("/api/overview")
async def overview():
    with db() as c:
        rows = [conversation_dict(x) for x in c.execute("SELECT * FROM conversations ORDER BY updated_at DESC")]
        counts = {stage: sum(1 for r in rows if r["stage"] == stage) for stage in STAGES}
        events = [dict(x) for x in c.execute("SELECT * FROM events ORDER BY id DESC LIMIT 8")]
        return {"conversations": rows, "counts": counts, "stages": STAGES, "events": events, "connectors": connector_status()}


def connector_status():
    return [
      {"name": "WhatsApp Cloud API", "ready": bool(os.getenv("META_ACCESS_TOKEN") and os.getenv("META_PHONE_NUMBER_ID")), "type": "channel"},
      {"name": "Instagram Direct", "ready": bool(os.getenv("META_ACCESS_TOKEN") and os.getenv("META_INSTAGRAM_ACCOUNT_ID")), "type": "channel"},
      {"name": "Notion", "ready": bool(os.getenv("NOTION_TOKEN") and os.getenv("NOTION_DATABASE_ID")), "type": "destination"},
      {"name": "Airtable", "ready": bool(os.getenv("AIRTABLE_TOKEN") and os.getenv("AIRTABLE_BASE_ID")), "type": "destination"},
      {"name": "Google Sheets", "ready": bool(os.getenv("GOOGLE_SHEETS_WEBHOOK_URL")), "type": "destination"},
    ]


@app.get("/api/conversations/{cid}")
async def conversation_detail(cid: str):
    with db() as c:
        row = get_conversation(c, cid)
        messages = [dict(m) for m in c.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (cid,))]
        return {"conversation": conversation_dict(row), "messages": messages}


@app.patch("/api/conversations/{cid}/stage")
async def update_stage(cid: str, payload: dict[str, str]):
    stage = payload.get("stage")
    if stage not in STAGES: raise HTTPException(400, "Etapa inválida")
    with db() as c:
        row = get_conversation(c, cid)
        old = row["stage"]
        c.execute("UPDATE conversations SET stage=?,updated_at=? WHERE id=?", (stage, now(), cid))
        log_event(c, "Etapa alterada", f"{row['customer']}: {old} → {stage}")
        updated = conversation_dict(get_conversation(c, cid))
        template = c.execute("SELECT body FROM stage_messages WHERE stage=?", (stage,)).fetchone()
    try: await sync_destination(updated)
    except Exception as exc:
        with db() as c: log_event(c, "Falha na sincronização", str(exc)[:250])
    if stage != old and stage in ("Em atendimento", "Aguardando", "Resolvido") and row["consent"] and template:
        await send_message(updated, template["body"].replace("{nome}", row["customer"].split()[0]))
    return {"ok": True, "conversation": updated}


@app.post("/api/conversations/{cid}/messages")
async def reply(cid: str, payload: dict[str, str]):
    body = payload.get("body", "").strip()
    if not body or len(body) > 4000: raise HTTPException(400, "Mensagem obrigatória (máximo 4.000 caracteres)")
    with db() as c:
        row = get_conversation(c, cid)
        conversation = conversation_dict(row)
    status = await send_message(conversation, body)
    return {"ok": True, "status": status}


@app.get("/api/settings/templates")
async def get_templates():
    with db() as c: return [dict(x) for x in c.execute("SELECT * FROM stage_messages ORDER BY stage")]


@app.put("/api/settings/templates")
async def put_templates(payload: dict[str, str]):
    with db() as c:
        for stage, body in payload.items():
            if stage not in STAGES or stage == "Novo" or len(body) > 1000: continue
            c.execute("INSERT INTO stage_messages(stage,body) VALUES (?,?) ON CONFLICT(stage) DO UPDATE SET body=excluded.body", (stage, body))
        log_event(c, "Automação atualizada", "Mensagens por etapa salvas")
    return {"ok": True}


@app.get("/webhooks/meta", response_class=PlainTextResponse)
async def verify_meta(request: Request, mode: str | None = Query(None, alias="hub.mode"), token: str | None = Query(None, alias="hub.verify_token"), challenge: str | None = Query(None, alias="hub.challenge")):
    if mode == "subscribe" and token == os.getenv("META_VERIFY_TOKEN", "change-this-token"):
        return challenge or ""
    raise HTTPException(403, "Verificação inválida")


@app.post("/webhooks/meta")
async def meta_webhook(request: Request, x_hub_signature_256: str | None = Header(None)):
    raw = await request.body()
    secret = os.getenv("META_APP_SECRET", "")
    if secret:
        expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        if not x_hub_signature_256 or not hmac.compare_digest(expected, x_hub_signature_256): raise HTTPException(401, "Assinatura inválida")
    payload = json.loads(raw or b"{}")
    accepted = 0
    for entry in payload.get("entry", []):
      for change in entry.get("changes", []):
        value = change.get("value", {})
        contacts = {x.get("wa_id"): x.get("profile", {}).get("name", x.get("wa_id")) for x in value.get("contacts", [])}
        for msg in value.get("messages", []):
          sender = msg.get("from", "")
          text = msg.get("text", {}).get("body") or f"[{msg.get('type','message')}]"
          cid = "wa-" + sender
          with db() as c:
            if msg.get("id") and c.execute("SELECT 1 FROM messages WHERE external_id=?", (msg["id"],)).fetchone(): continue
            row = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            if not row:
              c.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?)", (cid, contacts.get(sender, sender), "+"+sender, "WhatsApp", text, "Novo", 1, 0, now(), msg.get("id"), now()))
            else: c.execute("UPDATE conversations SET preview=?,unread=unread+1,updated_at=?,last_message_at=? WHERE id=?", (text, now(), now(), cid))
            c.execute("INSERT INTO messages(conversation_id,direction,body,created_at,status,external_id) VALUES (?,?,?,?,?,?)", (cid, "in", text, now(), "received", msg.get("id")))
            log_event(c, "Nova mensagem", f"WhatsApp ← {contacts.get(sender, sender)}")
            conv = conversation_dict(get_conversation(c, cid))
          accepted += 1
          try: await sync_destination(conv)
          except Exception as exc:
            with db() as c: log_event(c, "Falha na sincronização", str(exc)[:250])
      # Instagram Messaging API sends events as entry[].messaging[].
      for event in entry.get("messaging", []):
        message = event.get("message", {})
        sender = str((event.get("sender") or {}).get("id", ""))
        if not sender or message.get("is_echo") or not message: continue
        text = message.get("text") or f"[{(message.get('attachments') or [{}])[0].get('type','message')}]"
        cid = "ig-" + sender
        with db() as c:
          if message.get("mid") and c.execute("SELECT 1 FROM messages WHERE external_id=?", (message["mid"],)).fetchone(): continue
          row = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
          if not row:
            c.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?)", (cid, "Contato Instagram", sender, "Instagram", text, "Novo", 1, 0, now(), message.get("mid"), now()))
          else: c.execute("UPDATE conversations SET preview=?,unread=unread+1,updated_at=?,last_message_at=? WHERE id=?", (text, now(), now(), cid))
          c.execute("INSERT INTO messages(conversation_id,direction,body,created_at,status,external_id) VALUES (?,?,?,?,?,?)", (cid, "in", text, now(), "received", message.get("mid")))
          log_event(c, "Nova mensagem", "Instagram ← novo contato")
          conv = conversation_dict(get_conversation(c, cid))
        accepted += 1
        try: await sync_destination(conv)
        except Exception as exc:
          with db() as c: log_event(c, "Falha na sincronização", str(exc)[:250])
    return {"ok": True, "accepted": accepted}


@app.post("/api/demo/inbound")
async def demo_inbound(payload: dict[str, str]):
    name, contact, channel, body = (payload.get(x, "").strip() for x in ("customer", "contact", "channel", "body"))
    if not name or not contact or not body or channel not in ("WhatsApp", "Instagram"): raise HTTPException(400, "Informe nome, contato, canal e mensagem")
    cid = f"demo-{channel.lower()}-{abs(hash(contact))}"
    with db() as c:
        c.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET preview=excluded.preview,updated_at=excluded.updated_at,unread=conversations.unread+1", (cid, name, contact, channel, body, "Novo", 1, 1, now(), "demo", now()))
        c.execute("INSERT INTO messages(conversation_id,direction,body,created_at,status) VALUES (?,?,?,?,?)", (cid, "in", body, now(), "received"))
        log_event(c, "Nova mensagem", f"{channel} ← {name}")
        conv = conversation_dict(get_conversation(c, cid))
    try: await sync_destination(conv)
    except Exception as exc:
        with db() as c: log_event(c, "Falha na sincronização", str(exc)[:250])
    return {"ok": True, "conversation": conv}
