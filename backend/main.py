import asyncio
import json
import sqlite3
import uuid
import os
from contextlib import closing
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, PlainTextResponse, FileResponse
from pathlib import Path
from demo import demo_debate
from pydantic import BaseModel, Field
from engine import debate, ROLES

app = FastAPI(title="Second Opinion")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS","http://localhost:5173").split(","), allow_methods=["*"], allow_headers=["*"])
DB = os.getenv("SECOND_OPINION_DB", "second_opinion.db")

def connect():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c

with closing(connect()) as c, c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, payload TEXT, status TEXT, verdict TEXT, evidence TEXT);
    CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, kind TEXT, payload TEXT);
    CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, case_id TEXT, description TEXT, status TEXT);
    """)

class Document(BaseModel):
    id: str
    text: str = Field(max_length=50000)
class CaseInput(BaseModel):
    question: str = Field(min_length=1,max_length=10000)
    documents: list[Document] = Field(default_factory=list,max_length=10)

def get_case(case_id):
    with closing(connect()) as c:
        row = c.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not row:
        raise HTTPException(404,"Case not found")
    return dict(row)

async def emit(case_id, kind, payload):
    with closing(connect()) as c, c:
        c.execute("INSERT INTO events(case_id,kind,payload) VALUES(?,?,?)",(case_id,kind,json.dumps(payload)))

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).with_name("demo.html"))

def offline():
    return not (os.getenv("NEBIUS_API_KEY") and os.getenv("NEBIUS_MODEL"))

@app.get("/health")
def health():
    return {"status":"ok","inference_configured":not offline(),"mode":"offline_demo" if offline() else "live"}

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
        verdict,evidence=await (demo_debate if offline() else debate)(payload,publish)
        with closing(connect()) as c,c:
            for description in verdict.get("proposed_actions",[]):
                if isinstance(description,str) and description.strip():
                    action_id=str(uuid.uuid4())
                    c.execute("INSERT INTO actions VALUES(?,?,?,?)",(action_id,case_id,description,"proposed"))
                    c.execute("INSERT INTO events(case_id,kind,payload) VALUES(?,?,?)",(case_id,"action_proposed",json.dumps({"id":action_id,"description":description,"status":"proposed"})))
            c.execute("UPDATE cases SET verdict=?,evidence=?,status='completed' WHERE id=?",(json.dumps(verdict),json.dumps(evidence),case_id))
    except Exception as exc:
        await publish("error",{"message":"Debate failed","type":type(exc).__name__})
        with closing(connect()) as c,c:
            c.execute("UPDATE cases SET status='failed' WHERE id=?",(case_id,))
    finally:
        await publish("done",{})

tasks=set()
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
        return [dict(r) for r in c.execute("SELECT * FROM actions WHERE case_id=?",(case_id,))]

@app.post("/api/cases/{case_id}/actions/{action_id}/approve")
def approve(case_id:str,action_id:str):
    get_case(case_id)
    with closing(connect()) as c,c:
        row=c.execute("SELECT * FROM actions WHERE id=? AND case_id=?",(action_id,case_id)).fetchone()
        if not row:
            raise HTTPException(404,"Action not found")
        # Approval creates an internal investigation task only; never sends external messages.
        changed=c.execute("UPDATE actions SET status='task_created' WHERE id=? AND status='proposed'",(action_id,)).rowcount
        result={**dict(row),"status":"task_created"}
        if changed:
            c.execute("INSERT INTO events(case_id,kind,payload) VALUES(?,?,?)",(case_id,"action_completed",json.dumps(result)))
        return result

@app.get("/api/cases/{case_id}/report",response_class=PlainTextResponse)
def report(case_id:str):
    result=verdict(case_id)
    return "# Second Opinion decision report\n\n"+json.dumps(result,indent=2)+"\n\n## Evidence\n"+json.dumps(evidence(case_id),indent=2)+"\n\n## Investigation tasks\n"+json.dumps(actions(case_id),indent=2)
