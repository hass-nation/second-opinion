import asyncio
import collections
import contextvars
import hmac
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, PlainTextResponse, FileResponse
from pydantic import BaseModel, Field
from datetime import datetime, timezone
from decimal import Decimal
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, TextContent
from uagents_core.envelope import Envelope
from uagents_core.identity import Identity
from uagents_core.types import DeliveryStatus
from uagents_core.utils.messages import parse_envelope, send_message_to_agent
from uagents_core.utils.registration import register_chat_agent, RegistrationRequestCredentials

from demo import demo_debate
from engine import debate, ROLES, inference_configured, debate_timeout, inference_summary, infer
from numeric import numeric_checks

app = FastAPI(title="Second Opinion")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS","http://localhost:5173").split(","), allow_methods=["*"], allow_headers=["*"])
DB = os.getenv("SECOND_OPINION_DB", "second_opinion.db")
API_ACCESS_TOKEN = os.getenv("API_ACCESS_TOKEN")
SEED = os.getenv("AGENT_SEED_PHRASE")
AGENTVERSE_KEY = os.getenv("AGENTVERSE_KEY")
AGENTVERSE_AGENT_NAME = os.getenv("AGENTVERSE_AGENT_NAME", "Second Opinion")
AGENTVERSE_AGENT_ENDPOINT = os.getenv(
    "AGENTVERSE_AGENT_ENDPOINT", "https://second-opinion-7egk.onrender.com/chat"
)
agent_identity = Identity.from_seed(SEED, 0) if SEED else None
acp_semaphore = asyncio.Semaphore(2)

AGENT_DESCRIPTION = ("Adversarial due-diligence agent: an advocate, skeptic, researcher and analyst independently review "
                     "a business decision (e.g. an acquisition), deterministic checks find contradictory financial figures, "
                     "and a judge returns a verdict with dissent, unknowns and approvable investigation tasks.")
AGENT_README = """# Second Opinion — never trust a single intelligence

Second Opinion reviews a business decision such as an acquisition, investment or vendor contract.

**How it works**
1. Paste the decision and the supporting documents (for example a management report and an audited financial statement).
2. Four independent AI agents (advocate, skeptic, researcher, analyst) argue the case and cross-examine each other.
3. Deterministic checks compare monetary figures across documents and compute differences and margins, and quotes are matched against the supplied text.
4. A judge returns a verdict with rationale, dissent and unknowns, plus proposed due-diligence investigation tasks linked to evidence.
5. Reply `approve <task ID>` to create a task and `status <task ID>` to check it. Nothing external is executed without approval.

**Example**
Should we acquire Acme Ltd? Management report: Revenue was £10 million. Profit was £2 million. Audited financial statement: Revenue was £7 million. Profit was £1 million.

Use fictional or non-confidential data.
"""
AGENT_STARTER_PROMPTS = [
    "Should we acquire Acme Ltd? Management report: Revenue was £10 million. Profit was £2 million. Audited financial statement: Revenue was £7 million. Profit was £1 million.",
    "Review this investment for contradictions. Acquisition proposal: Valuation was $50 million based on revenue of $12 million. Audited statement: Revenue was $9 million.",
]

# In-memory diagnostics for the ASI:One path (no secrets): registration result and recent chat traffic.
acp_diagnostics = {"registration": {"status": "not_attempted"}, "events": collections.deque(maxlen=30)}

def acp_log(kind, **fields):
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, **fields}
    acp_diagnostics["events"].append(entry)
    print("ACP", json.dumps(entry, default=str))

def short(address):
    address = str(address or "")
    return address[:14] + "…" + address[-6:] if len(address) > 24 else address

def register_with_agentverse():
    if not AGENTVERSE_KEY or not SEED:
        acp_diagnostics["registration"] = {"status": "skipped", "reason": "AGENTVERSE_KEY or AGENT_SEED_PHRASE not set"}
        print("Agentverse registration skipped: credentials are not configured")
        return acp_diagnostics["registration"]
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        register_chat_agent(
            AGENTVERSE_AGENT_NAME,
            AGENTVERSE_AGENT_ENDPOINT,
            active=True,
            credentials=RegistrationRequestCredentials(
                agentverse_api_key=AGENTVERSE_KEY,
                agent_seed_phrase=SEED,
            ),
            description=AGENT_DESCRIPTION,
            readme=AGENT_README,
            starter_prompts=AGENT_STARTER_PROMPTS,
            metadata={"categories": ["finance", "due-diligence", "decision-making"], "tags": ["acquisition", "verification", "multi-agent"], "is_public": "True"},
        )
        acp_diagnostics["registration"] = {"status": "registered", "at": started, "endpoint": AGENTVERSE_AGENT_ENDPOINT}
        print("Agentverse registration succeeded for", AGENTVERSE_AGENT_ENDPOINT)
    except Exception as exc:
        acp_diagnostics["registration"] = {"status": "failed", "at": started, "endpoint": AGENTVERSE_AGENT_ENDPOINT, "error": type(exc).__name__ + ": " + str(exc)[:500]}
        print("Agentverse registration failed:", type(exc).__name__, exc)
    return acp_diagnostics["registration"]

@app.on_event("startup")
async def register_agentverse_agent():
    await asyncio.to_thread(register_with_agentverse)

async def check_inference():
    """One tiny live call so /acp/diagnostics shows whether the provider accepts our key and model."""
    at=datetime.now(timezone.utc).isoformat(timespec="seconds")
    if offline():
        acp_diagnostics["inference_check"]={"status":"not_configured","at":at}
        return
    try:
        await infer("judge","Reply with a JSON object {\"ok\": true}.",{"ping":True})
        acp_diagnostics["inference_check"]={"status":"ok","at":at}
    except Exception as exc:
        acp_diagnostics["inference_check"]={"status":"failed","at":at,"error":(type(exc).__name__+": "+str(exc))[:600]}
    print("Inference check:",json.dumps(acp_diagnostics["inference_check"]))

@app.on_event("startup")
async def startup_inference_check():
    task=asyncio.create_task(check_inference())
    tasks.add(task)
    task.add_done_callback(tasks.discard)

def connect():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c

with closing(connect()) as c, c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, payload TEXT, status TEXT, verdict TEXT, evidence TEXT);
    CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, kind TEXT, payload TEXT);
    CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, case_id TEXT, description TEXT, status TEXT);
    CREATE TABLE IF NOT EXISTS agent_sessions(sender TEXT PRIMARY KEY, case_id TEXT NOT NULL);
    """)
    existing={r["name"] for r in c.execute("PRAGMA table_info(actions)")}
    for column,ddl in (("evidence_ids","TEXT NOT NULL DEFAULT '[]'"),("owner","TEXT"),("created_at","TEXT"),("approved_at","TEXT")):
        if column not in existing:
            c.execute("ALTER TABLE actions ADD COLUMN "+column+" "+ddl)

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def action_row(row):
    """Public task shape: evidence IDs decoded, owner explicit when unassigned."""
    data=dict(row)
    try:
        ids=json.loads(data.get("evidence_ids") or "[]")
    except ValueError:
        ids=[]
    data["evidence_ids"]=ids if isinstance(ids,list) else []
    data["owner"]=data.get("owner") or "unassigned"
    return data

def normalize_proposals(raw, known_ids):
    """Accept judge output as strings or {description, evidence_ids}; drop unknown evidence IDs."""
    proposals=[]
    seen=set()
    for item in raw if isinstance(raw,list) else []:
        if isinstance(item,str):
            description,ids=item,[]
        elif isinstance(item,dict):
            description=item.get("description") or item.get("action") or ""
            ids=item.get("evidence_ids") or []
        else:
            continue
        if not isinstance(description,str) or not description.strip():
            continue
        description=description.strip()[:1000]
        if description.lower() in seen:
            continue
        seen.add(description.lower())
        ids=[i for i in ids if isinstance(i,str) and i in known_ids] if isinstance(ids,list) else []
        proposals.append({"description":description,"evidence_ids":list(dict.fromkeys(ids))})
    return proposals

class Document(BaseModel):
    id: str
    text: str = Field(max_length=50000)

class CaseInput(BaseModel):
    question: str = Field(min_length=1, max_length=10000)
    documents: list[Document] = Field(default_factory=list, max_length=10)

def get_case(case_id):
    with closing(connect()) as c:
        row = c.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Case not found")
    return dict(row)

async def emit(case_id, kind, payload):
    with closing(connect()) as c, c:
        c.execute("INSERT INTO events(case_id,kind,payload) VALUES(?,?,?)", (case_id,kind,json.dumps(payload)))

@app.middleware("http")
async def protect_api(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        token = os.getenv("API_ACCESS_TOKEN")
        if os.getenv("ENVIRONMENT", "").lower() == "production" and not token:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "API access token is not configured"}, status_code=503)
        if token:
            supplied = request.headers.get("authorization", "")
            expected = "Bearer " + token
            if not hmac.compare_digest(supplied, expected):
                from fastapi.responses import JSONResponse
                return JSONResponse({"detail": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
    return await call_next(request)

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).with_name("demo.html"))

def offline():
    return not inference_configured()

@app.get("/health")
def health():
    return {"status":"ok","inference_configured":not offline(),"mode":"offline_demo" if offline() else "live"}

@app.get("/status")
def acp_health():
    return {"status":"OK - Agent is running"}

@app.get("/acp/diagnostics")
def acp_diagnostics_view():
    """Public, secret-free view of the ASI:One path for debugging deployments."""
    return {
        "agent_address": agent_identity.address if agent_identity else None,
        "endpoint": AGENTVERSE_AGENT_ENDPOINT,
        "identity_configured": agent_identity is not None,
        "inference_configured": not offline(),
        "inference": inference_summary(),
        "inference_check": acp_diagnostics.get("inference_check"),
        "registration": acp_diagnostics["registration"],
        "recent_events": list(acp_diagnostics["events"]),
    }

@app.get("/api/agents")
def agents():
    return [{"id":r,"description":p} for r,p in ROLES.items()]+[{"id":"judge","description":"Adjudicate disputed claims"}]

@app.post("/api/cases",status_code=201)
def create_case(body:CaseInput):
    case_id=str(uuid.uuid4())
    with closing(connect()) as c,c:
        c.execute("INSERT INTO cases VALUES(?,?,?,?,?)",(case_id,body.model_dump_json(),"created",None,None))
    return {"id":case_id}

async def run_case(case_id,payload):
    async def publish(kind,data):
        await emit(case_id,kind,data)
    try:
        if offline():
            verdict,evidence=await demo_debate(payload,publish)
        else:
            verdict,evidence=await asyncio.wait_for(
                debate(payload,publish),
                timeout=debate_timeout()+15,
            )
        known_ids={e.get("id") for e in evidence if isinstance(e,dict)}|{f.get("id") for f in verdict.get("numeric_findings",[]) if isinstance(f,dict)}
        with closing(connect()) as c,c:
            for proposal in normalize_proposals(verdict.get("proposed_actions"),known_ids-{None}):
                action={"id":str(uuid.uuid4()),"case_id":case_id,"description":proposal["description"],"status":"proposed","evidence_ids":proposal["evidence_ids"],"owner":"unassigned","created_at":now(),"approved_at":None}
                c.execute("INSERT INTO actions(id,case_id,description,status,evidence_ids,owner,created_at) VALUES(?,?,?,?,?,?,?)",(action["id"],case_id,action["description"],"proposed",json.dumps(action["evidence_ids"]),None,action["created_at"]))
                c.execute("INSERT INTO events(case_id,kind,payload) VALUES(?,?,?)",(case_id,"action_proposed",json.dumps(action)))
            c.execute("UPDATE cases SET verdict=?,evidence=?,status='completed' WHERE id=?",(json.dumps(verdict),json.dumps(evidence),case_id))
    except Exception as exc:
        print("Debate failed for case",case_id,type(exc).__name__,exc)
        acp_log("debate_failed",case_id=case_id,error=type(exc).__name__+": "+str(exc)[:1500])
        await publish("error",{"message":"Debate failed","type":type(exc).__name__})
        with closing(connect()) as c,c:
            c.execute("UPDATE cases SET status='failed' WHERE id=?",(case_id,))
    finally:
        await publish("done",{})

tasks=set()
acp_tasks=set()
@app.post("/api/cases/{case_id}/start")
async def start(case_id:str):
    case=get_case(case_id)
    with closing(connect()) as c,c:
        n=c.execute("UPDATE cases SET status='running' WHERE id=? AND status='created'",(case_id,)).rowcount
    if n:
        task=asyncio.create_task(run_case(case_id,json.loads(case["payload"])))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    return {"status":get_case(case_id)["status"]}

@app.get("/api/cases/{case_id}/stream")
async def stream(case_id:str):
    get_case(case_id)
    async def events():
        last=0
        while True:
            with closing(connect()) as c:
                rows=c.execute("SELECT * FROM events WHERE case_id=? AND seq>? ORDER BY seq",(case_id,last)).fetchall()
            for row in rows:
                last=row["seq"]
                yield "event: "+row["kind"]+"\ndata: "+row["payload"]+"\n\n"
                if row["kind"]=="done":
                    return
            if not rows:
                yield ": heartbeat\n\n"
            await asyncio.sleep(.5)
    return StreamingResponse(events(),media_type="text/event-stream")

@app.get("/api/cases/{case_id}/verdict")
def verdict(case_id:str):
    case=get_case(case_id)
    if not case["verdict"]:
        raise HTTPException(409,"Verdict not available")
    return json.loads(case["verdict"])

@app.get("/api/cases/{case_id}/evidence")
def evidence(case_id:str):
    return json.loads(get_case(case_id)["evidence"] or "[]")

@app.get("/api/cases/{case_id}/actions")
@app.post("/api/cases/{case_id}/actions")
def actions(case_id:str):
    get_case(case_id)
    with closing(connect()) as c:
        return [action_row(r) for r in c.execute("SELECT * FROM actions WHERE case_id=? ORDER BY rowid",(case_id,))]

@app.post("/api/cases/{case_id}/actions/{action_id}/approve")
def approve(case_id:str,action_id:str):
    get_case(case_id)
    with closing(connect()) as c,c:
        row=c.execute("SELECT * FROM actions WHERE id=? AND case_id=?",(action_id,case_id)).fetchone()
        if not row:
            raise HTTPException(404,"Action not found")
        # Approval only records an internal investigation task; no external system is touched.
        # The conditional UPDATE makes repeated or concurrent approvals a no-op.
        changed=c.execute("UPDATE actions SET status='task_created',approved_at=? WHERE id=? AND status='proposed'",(now(),action_id)).rowcount
        result=action_row(c.execute("SELECT * FROM actions WHERE id=?",(action_id,)).fetchone())
        if changed:
            c.execute("INSERT INTO events(case_id,kind,payload) VALUES(?,?,?)",(case_id,"action_completed",json.dumps(result)))
        return {**result,"newly_approved":bool(changed)}

@app.get("/api/cases/{case_id}/report",response_class=PlainTextResponse)
def report(case_id:str):
    return render_report(case_id,verdict(case_id),evidence(case_id),actions(case_id))

def _text(value):
    if value is None or value=="" or value==[]:
        return "None reported."
    if isinstance(value,list):
        return "\n".join("- "+_text(v).replace("\n"," ") for v in value)
    if isinstance(value,dict):
        return json.dumps(value,ensure_ascii=False)
    return str(value)

def _cell(value):
    return str(value).replace("|","\\|").replace("\n"," ")

def render_report(case_id,result,evidence_items,tasks):
    mode="Offline demonstration (scripted roles, no AI inference)" if result.get("mode")=="offline_demo" else "Live multi-agent inference"
    out=["# Second Opinion decision report","","- Case ID: `"+case_id+"`","- Mode: "+mode,"- Generated: "+now(),"",
         "## Verdict","",_text(result.get("verdict")),"","## Rationale","",_text(result.get("rationale")),"",
         "## Dissent","",_text(result.get("dissent")),"","## Unknowns","",_text(result.get("unknowns")),"",
         "## Deterministic numerical checks",""]
    if result.get("judge_status")=="failed":
        out[out.index("## Verdict")+1:out.index("## Verdict")+1]=["","> The judge model failed. This verdict is based on deterministic checks only and contains no AI adjudication."]
    if result.get("agent_failures"):
        out[out.index("## Deterministic numerical checks"):out.index("## Deterministic numerical checks")]=["## Agent failures","",_text([f["agent"]+" ("+f["phase"]+"): "+f["error"] for f in result["agent_failures"]]),""]
    findings=result.get("numeric_findings") or []
    if findings:
        out+=["| ID | Metric | Currency | Document | Quote | Amount |","|---|---|---|---|---|---|"]
        for f in findings:
            for o in f.get("observations",[]):
                out.append("| "+" | ".join(_cell(x) for x in (f.get("id",""),f.get("metric",""),f.get("currency",""),o.get("document_id",""),o.get("quote",""),o.get("amount","")))+" |")
        out+=["","Potential discrepancies only: check reporting periods, entities and accounting definitions before concluding contradiction."]
    else:
        out.append("No cross-document monetary discrepancies detected by the deterministic checker.")
    out+=["","## Evidence",""]
    if evidence_items:
        out+=["| ID | Document | Quote | Status |","|---|---|---|---|"]
        for e in evidence_items:
            out.append("| "+" | ".join(_cell(x) for x in (e.get("id",""),e.get("document_id",""),e.get("quote",""),e.get("status","")))+" |")
        out+=["","`quote_matched` confirms the quote appears verbatim in the named document; it does not prove the claim is true."]
    else:
        out.append("No evidence quotations were returned.")
    out+=["","## Investigation tasks",""]
    if tasks:
        out+=["| Task ID | Description | Evidence | Owner | Status |","|---|---|---|---|---|"]
        for t in tasks:
            out.append("| "+" | ".join(_cell(x) for x in ("`"+t["id"]+"`",t["description"],", ".join(t["evidence_ids"]) or "—",t["owner"],t["status"]))+" |")
        out+=["","Tasks are internal records. No email was sent and no external system was modified."]
    else:
        out.append("No investigation tasks were proposed.")
    return "\n".join(out)+"\n"

def documents_from_chat(text):
    headings = {
        "management report": "management_report",
        "audited financial statement": "audited_financial_statement",
        "audited statement": "audited_financial_statement",
        "acquisition proposal": "acquisition_proposal",
        "supporting document": "supporting_document",
    }
    heading_pattern=re.compile(r"(?i)(?<!\w)(management report|audited financial statement|audited statement|acquisition proposal|supporting document):")
    matches=list(heading_pattern.finditer(text))
    if not matches:
        return [{"id":"asi1_submission","text":text.strip()}]
    documents=[]
    prefix=text[:matches[0].start()].strip()
    if prefix:
        documents.append({"id":"asi1_submission","text":prefix})
    for index,match in enumerate(matches):
        next_start=matches[index+1].start() if index+1<len(matches) else len(text)
        section=text[match.end():next_start].strip()
        if section:
            documents.append({"id":headings[match.group(1).lower()],"text":section})
    return documents[:10]
# ASI:One threads a conversation by the envelope session ID. Replies must reuse the
# incoming session, otherwise send_message_to_agent invents a new one and the reply
# never appears in the user's chat. Set per request in /chat; copied into tasks.
acp_session=contextvars.ContextVar("acp_session",default=None)

def _deliver(destination, msg):
    statuses=send_message_to_agent(
        destination=destination,
        msg=msg,
        sender=agent_identity,
        session_id=acp_session.get(),
    )
    kind=type(msg).__name__
    if not isinstance(statuses,list) or not any(getattr(s,"status",None) in (DeliveryStatus.SENT,DeliveryStatus.DELIVERED) for s in statuses):
        details=[getattr(s,"detail",str(s)) for s in statuses] if isinstance(statuses,list) else [str(statuses)]
        error="; ".join(details) or "no endpoints resolved for destination"
        acp_log("outbound_failed",message=kind,to=short(destination),session=acp_session.get(),error=error[:300])
        raise RuntimeError("ACP delivery to "+destination+" failed: "+error)
    acp_log("outbound_sent",message=kind,to=short(destination),session=acp_session.get(),endpoints=[getattr(s,"endpoint","") for s in statuses])
    return statuses

async def send_acp_reply(destination, text):
    if not agent_identity:
        return
    await asyncio.to_thread(_deliver,destination,ChatMessage([TextContent(text)]))

async def send_acp_ack(destination, message):
    if not agent_identity:
        return
    acknowledgement=ChatAcknowledgement(
        timestamp=datetime.now(timezone.utc),
        acknowledged_msg_id=message.msg_id,
    )
    await asyncio.to_thread(_deliver,destination,acknowledgement)

def quick_financial_summary(documents):
    findings=numeric_checks(documents)
    amounts={}
    for finding in findings:
        metric=finding.get("metric")
        for observation in finding.get("observations",[]):
            doc_id=observation.get("document_id")
            if metric in {"revenue","profit"} and doc_id in {"management_report","audited_financial_statement"}:
                amounts[(metric,doc_id)]=Decimal(observation["amount"])

    lines=["Second Opinion — deterministic preliminary check"]
    for metric in ("revenue","profit"):
        management=amounts.get((metric,"management_report"))
        audited=amounts.get((metric,"audited_financial_statement"))
        if management is not None and audited is not None:
            difference=abs(management-audited)
            lines.append("{} differs by £{:,.0f} (management £{:,.0f}; audited £{:,.0f}).".format(metric.title(),difference,management,audited))
    management_profit=amounts.get(("profit","management_report"))
    management_revenue=amounts.get(("revenue","management_report"))
    audited_profit=amounts.get(("profit","audited_financial_statement"))
    audited_revenue=amounts.get(("revenue","audited_financial_statement"))
    if management_profit is not None and management_revenue:
        lines.append("Management profit margin: {:.2f}%.".format(management_profit/management_revenue*100))
    if audited_profit is not None and audited_revenue:
        lines.append("Audited profit margin: {:.2f}%.".format(audited_profit/audited_revenue*100))
    if len(lines)==1:
        return "Second Opinion received the case. The live review is starting; no investigation task has been executed."
    lines.append("Preliminary arithmetic only. Confirm matching periods and accounting definitions; the live multi-agent verdict will follow.")
    return " ".join(lines)

def session_case(sender):
    with closing(connect()) as c:
        row=c.execute("SELECT case_id FROM agent_sessions WHERE sender=?",(sender,)).fetchone()
    return row["case_id"] if row else None

async def process_acp_message(sender, text, preliminary_sent=False):
    command = re.match(r"^\s*(approve|status)\s+([0-9a-f-]{8,})\s*$", text, re.I)
    if not command and not preliminary_sent:
        try:
            preliminary=quick_financial_summary(documents_from_chat(text))
            await asyncio.wait_for(send_acp_reply(sender,preliminary),timeout=5)
        except Exception as exc:
            print("ACP preliminary response failed:", type(exc).__name__)
    async with acp_semaphore:
        try:
            command = re.match(r"^\s*(approve|status)\s+([0-9a-f-]{8,})\s*$", text, re.I)
            if command:
                verb, supplied_id = command.group(1).lower(), command.group(2)
                case_id = session_case(sender)
                if verb == "approve":
                    with closing(connect()) as c:
                        row=c.execute("SELECT * FROM actions WHERE id=? AND case_id=?",(supplied_id,case_id or "")).fetchone()
                    if not row:
                        await send_acp_reply(sender,"I couldn't find that proposed investigation task in this conversation. Send the task ID shown in my verdict.")
                        return
                    result=approve(case_id,supplied_id)
                    prefix="Investigation task created." if result["newly_approved"] else "This task was already approved; no duplicate was created."
                    await send_acp_reply(sender,prefix+" Task ID: "+result["id"]+". Current status: "+result["status"]+". Owner: "+result["owner"]+". Use status "+result["id"]+" to retrieve it.")
                    return
                with closing(connect()) as c:
                    row=c.execute("SELECT * FROM actions WHERE id=? AND case_id=?",(supplied_id,case_id or "")).fetchone()
                if not row:
                    await send_acp_reply(sender,"I couldn't find that task in this conversation. Check the task ID and try again.")
                else:
                    task=action_row(row)
                    await send_acp_reply(sender,"Task "+task["id"]+" status: "+task["status"]+". Owner: "+task["owner"]+". Evidence: "+(", ".join(task["evidence_ids"]) or "none linked")+". Investigation: "+task["description"])
                return

            if not agent_identity:
                await send_acp_reply(sender,"Second Opinion's ACP identity is not configured yet. The Agentverse deployment must set AGENT_SEED_PHRASE.")
                return
            if offline():
                await send_acp_reply(sender,"Second Opinion is reachable, but live model inference is not configured. I did not substitute the offline scripted demo. Configure ASI_ONE_API_KEY (or an OpenAI-compatible LLM_API_KEY and LLM_BASE_URL), then resend your case.")
                return

            documents=documents_from_chat(text)
            payload={"question":"Independently investigate and adjudicate the decision described in the user's ASI:One message. Treat supplied text as evidence, identify missing context and contradictions, and do not execute proposed actions.","documents":documents}
            case_result=create_case(CaseInput(question=payload["question"],documents=[Document(**d) for d in documents]))
            case_id=case_result["id"]
            with closing(connect()) as c,c:
                c.execute("INSERT OR REPLACE INTO agent_sessions(sender,case_id) VALUES(?,?)",(sender,case_id))
            with closing(connect()) as c,c:
                c.execute("UPDATE cases SET status='running' WHERE id=?",(case_id,))
            await run_case(case_id,payload)
            case=get_case(case_id)
            if case["status"] != "completed":
                reason=next((e.get("error","") for e in reversed(acp_diagnostics["events"]) if e.get("kind")=="debate_failed" and e.get("case_id")==case_id),"")
                await send_acp_reply(sender,"The live debate failed before producing a verdict. No offline response was substituted; please retry shortly."+(" Reason: "+reason[:600] if reason else ""))
                return
            result=json.loads(case["verdict"])
            proposals=[a for a in actions(case_id) if a["status"]=="proposed"]
            lines=["Second Opinion — LIVE multi-agent review", "Case ID: "+case_id, "Verdict: "+str(result.get("verdict","Review complete")), "Rationale: "+str(result.get("rationale","No rationale returned."))]
            if result.get("dissent"):
                lines.append("Dissent: "+str(result["dissent"]))
            if result.get("judge_status")=="failed":
                lines.append("Note: the judge model failed, so this verdict is based on deterministic checks only and contains no AI adjudication.")
            if result.get("agent_failures"):
                lines.append("Agents that failed or were skipped: "+", ".join(f["agent"]+" ("+f["phase"]+")" for f in result["agent_failures"]))
            if result.get("unknowns"):
                lines.append("Unknowns: "+str(result["unknowns"]))
            findings=result.get("numeric_findings",[])
            if findings:
                lines.append("Deterministic numerical checks: "+json.dumps(findings,ensure_ascii=False))
            if proposals:
                lines.append("Proposed internal investigation tasks:")
                for action in proposals:
                    evidence_note=" [evidence "+", ".join(action["evidence_ids"])+"]" if action["evidence_ids"] else ""
                    lines.append("- "+action["description"]+evidence_note+" (task ID "+action["id"]+")")
                lines.append("To approve one, reply: approve <task ID>. To retrieve status: status <task ID>.")
            else:
                lines.append("No investigation task was proposed. No action was executed.")
            lines.append("Evidence quotations are checked for exact presence; that does not prove the quoted claim is true.")
            await send_acp_reply(sender,"\n".join(lines))
        except Exception as exc:
            print("ACP request failed:", type(exc).__name__, exc)
            acp_log("request_failed",sender=short(sender),error=type(exc).__name__+": "+str(exc)[:300])
            try:
                await send_acp_reply(sender,"Second Opinion could not complete this request. Check service logs and retry.")
            except Exception:
                pass

@app.post("/chat")
async def handle_acp_message(env: Envelope):
    if not agent_identity:
        raise HTTPException(503,"Agent identity is not configured")
    acp_session.set(env.session)
    try:
        message = parse_envelope(env, {ChatMessage, ChatAcknowledgement})
    except Exception as exc:
        acp_log("inbound_invalid",sender=short(env.sender),session=env.session,schema=env.schema_digest,error=type(exc).__name__)
        raise HTTPException(400,"Invalid Agent Chat Protocol message") from exc
    acp_log("inbound",message=type(message).__name__ if not isinstance(message,str) else "unknown",sender=short(env.sender),session=env.session,
            text_chars=len(message.text()) if isinstance(message,ChatMessage) else None)
    if isinstance(message, ChatAcknowledgement):
        # ASI:One acknowledges our replies; nothing to do.
        return {"status":"acknowledged"}
    if not isinstance(message, ChatMessage):
        acp_log("inbound_unsupported",sender=short(env.sender),session=env.session,schema=env.schema_digest)
        raise HTTPException(400,"Invalid Agent Chat Protocol message")
    prompt = message.text().strip()
    try:
        await asyncio.wait_for(send_acp_ack(env.sender,message),timeout=8)
    except Exception as exc:
        print("ACP acknowledgement failed:", type(exc).__name__, exc)
    if not prompt:
        # e.g. a start-session message with no text: acknowledge and wait for the case.
        return {"status":"accepted"}
    if len(prompt) > 10000:
        try:
            await send_acp_reply(env.sender,"Your message is over 10,000 characters. Please send a shorter case summary with the key figures and document excerpts.")
        except Exception as exc:
            print("ACP reply failed:", type(exc).__name__, exc)
        return {"status":"rejected","reason":"message too long"}

    preliminary_sent=False
    if not re.match(r"^\s*(approve|status)\s+[0-9a-f-]{8,}\s*$",prompt,re.I):
        try:
            preliminary=quick_financial_summary(documents_from_chat(prompt))
            await asyncio.wait_for(send_acp_reply(env.sender,preliminary),timeout=5)
            preliminary_sent=True
        except Exception as exc:
            print("ACP preliminary response failed:", type(exc).__name__, exc)

    task=asyncio.create_task(process_acp_message(env.sender,prompt,preliminary_sent))
    acp_tasks.add(task)
    task.add_done_callback(acp_tasks.discard)
    return {"status":"accepted"}
