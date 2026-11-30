"""LegalDoc Analyzer - academic prototype (rule-based, no external LLM).
Run: uvicorn main:app --reload   then open http://127.0.0.1:8000"""
import io, re, json, math, time, uuid, hashlib, difflib, html
from collections import Counter
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, Header, Form
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE = Path(__file__).parent
app = FastAPI(title="LegalDoc Analyzer")
USERS = {"reviewer": ("review123", "Reviewer"), "admin": ("admin123", "Administrator")}
TOKENS, DOCS, AUDIT, ACTIONS = {}, {}, [], []
RULES = json.loads((BASE / "data" / "rule_pack.json").read_text(encoding="utf-8"))

def audit(user, event, detail=""):
    AUDIT.append({"time": time.strftime("%d %b %Y %H:%M:%S"), "user": user, "event": event, "detail": detail})

def auth(token):
    if token not in TOKENS: raise HTTPException(401, "Please sign in")
    return TOKENS[token]

class Login(BaseModel): username: str; password: str; role: str = "Reviewer"
class Q(BaseModel): query: str
class Check(BaseModel): doc_id: str
class Cmp(BaseModel): old_id: str; new_id: str
class Act(BaseModel): item: str; action: str; note: str = ""

@app.post("/api/login")
def login(b: Login):
    u = USERS.get(b.username)
    if not u or u[0] != b.password or u[1] != b.role:
        audit(b.username, "LOGIN_FAILED"); raise HTTPException(401, "Invalid credentials or role")
    t = uuid.uuid4().hex; TOKENS[t] = {"name": b.username, "role": u[1]}
    audit(b.username, "LOGIN", u[1]); return {"token": t, "role": u[1]}

# ---------- ingestion ----------
def extract_pages(raw, ext):
    if ext == ".pdf":
        from pypdf import PdfReader
        out = []
        for i, p in enumerate(PdfReader(io.BytesIO(raw)).pages, 1):
            t = (p.extract_text() or "").strip()
            out.append({"page": i, "text": t, "source": "text" if len(t) >= 30 else "ocr-needed"})
        return out
    if ext == ".docx":
        from docx import Document
        t = "\n\n".join(p.text for p in Document(io.BytesIO(raw)).paragraphs if p.text.strip())
    else:
        t = raw.decode("utf-8", "ignore")
    # plain text / docx: treat every ~3000 chars as a "page"
    chunks = [t[i:i + 3000] for i in range(0, len(t), 3000)] or [""]
    return [{"page": i, "text": c, "source": "text"} for i, c in enumerate(chunks, 1)]

def segment(pages):
    segs = []
    for p in pages:
        for para in re.split(r"\n\s*\n|\n(?=\d+(?:\.\d+)+\s)", p["text"]):
            para = " ".join(para.split())
            if len(para) < 25: continue
            m = re.match(r"^(\d+(?:\.\d+)*)\s", para)
            segs.append({"page": p["page"], "label": m.group(1) if m else "-", "text": para})
    return segs

@app.post("/api/upload")
async def upload(file: UploadFile = File(...), x_token: str = Header("")):
    u = auth(x_token)
    ext = Path(file.filename).suffix.lower()
    if ext not in {".pdf", ".docx", ".txt"}: raise HTTPException(400, "Only PDF, DOCX or TXT allowed")
    raw = await file.read()
    if len(raw) > 25 * 1024 * 1024: raise HTTPException(400, "File larger than 25 MB")
    pages = extract_pages(raw, ext); segs = segment(pages)
    did = uuid.uuid4().hex[:8]
    DOCS[did] = {"id": did, "name": file.filename, "pages": pages, "segs": segs,
                 "sha": hashlib.sha256(raw).hexdigest()[:12], "owner": u["name"]}
    audit(u["name"], "UPLOAD", f"{file.filename} ({did})")
    return {"doc_id": did, "name": file.filename, "pages": pages, "sections": len(segs),
            "ocr_pages": [p["page"] for p in pages if p["source"] != "text"]}

@app.get("/api/docs")
def docs(x_token: str = Header("")):
    auth(x_token)
    return [{"id": d["id"], "name": d["name"], "sections": len(d["segs"])} for d in DOCS.values()]

def get(did):
    if did not in DOCS: raise HTTPException(404, "Document not found")
    return DOCS[did]

# ---------- summary ----------
DATE_RE = r"\b\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b"
def ref(s): return f"p.{s['page']} §{s['label']}"

@app.post("/api/summary")
def summary(b: Check, x_token: str = Header("")):
    u = auth(x_token); d = get(b.doc_id); segs = d["segs"]; full = " ".join(s["text"] for s in segs)
    parties = []
    m = re.search(r"between\s+(.+?)\s*\(the\s+.(\w[\w ]*).\)\s+and\s+(.+?)\s*\(the\s+.(\w[\w ]*).\)", full)
    if m: parties = [{"text": f"{m.group(1)} ({m.group(2)})", "ref": "p.1"}, {"text": f"{m.group(3)} ({m.group(4)})", "ref": "p.1"}]
    dates = [{"text": x, "ref": ref(s)} for s in segs for x in re.findall(DATE_RE, s["text"])]
    oblig = [{"text": s["text"][:230], "ref": ref(s)} for s in segs if re.search(r"\bshall\b", s["text"])][:8]
    exc = [{"text": s["text"][:230], "ref": ref(s)} for s in segs if re.search(r"\bunless\b|\bexcept\b|provided that", s["text"], re.I)]
    dl = [{"text": re.search(r"[^.]*within[^.]*", s["text"]).group(0).strip()[:200], "ref": ref(s)} for s in segs if re.search(r"within\s", s["text"])]
    openq = []
    if not re.search(r"governing law|governed by", full, re.I): openq.append("Governing law / dispute forum not found in the uploaded text.")
    for a in set(re.findall(r"(Annexure\s+\w+|Schedule\s+\w+)", full)): openq.append(f"{a} is referenced but may be missing from the upload.")
    audit(u["name"], "SUMMARY", d["name"])
    return {"parties": parties, "dates": dates, "obligations": oblig, "exceptions": exc, "deadlines": dl, "open_questions": openq}

# ---------- clauses ----------
CLAUSES = [
 ("Limitation of Liability", r"liability shall not exceed|aggregate liability|excludes? indirect|limit(?:ed)? (?:of )?liability", "High", "Caps or excludes liability; check adequacy."),
 ("Unilateral Termination", r"(?:Service Provider|Customer|Vendor|Supplier) may terminate[^.]*(?:without cause|\d+\)? days)", "High", "One party can end the contract on short notice."),
 ("Auto-Renewal", r"renews? automatically|auto-?renew", "Medium", "Contract renews unless notice is given in time."),
 ("Indemnity", r"indemnif", "Medium", "Shifts third-party claim risk; check scope."),
 ("Data Breach Notice", r"data breach|personal data breach", "Low", "Breach notification duty present."),
 ("Confidentiality", r"confidential", "Low", "Confidentiality obligation present."),
 ("Payment Terms", r"pay .*invoices?|within .*days of receipt", "Low", "Payment timeline defined."),
 ("Governing Law", r"governing law|governed by the laws", "Low", "Governing law stated."),
]
@app.post("/api/clauses")
def clauses(b: Check, x_token: str = Header("")):
    u = auth(x_token); d = get(b.doc_id); out = []
    for s in d["segs"]:
        for lab, rx, risk, why in CLAUSES:
            if re.search(rx, s["text"], re.I):
                conf = round(min(0.97, 0.72 + 0.05 * len(re.findall(rx, s["text"], re.I)) + (0.1 if risk != "Low" else 0.15)), 2)
                out.append({"id": f"C-{len(out)+1:02d}", "label": lab, "risk": risk, "reason": why, "excerpt": s["text"][:200], "page": s["page"], "ref": ref(s), "confidence": conf})
    if not any(c["label"] == "Governing Law" for c in out):
        out.append({"id": f"C-{len(out)+1:02d}", "label": "Governing Law", "risk": "Medium", "reason": "No governing-law clause found.", "excerpt": "(not found)", "page": 0, "ref": "-", "confidence": 0.62})
    order = {"High": 0, "Medium": 1, "Low": 2}; out.sort(key=lambda c: order[c["risk"]])
    audit(u["name"], "CLAUSES", f"{d['name']}: {len(out)} flags"); return out

# ---------- compare ----------
def wdiff(a, b):
    A, B = a.split(), b.split(); sm = difflib.SequenceMatcher(None, A, B); o, n = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        x, y = html.escape(" ".join(A[i1:i2])), html.escape(" ".join(B[j1:j2]))
        if tag == "equal": o.append(x); n.append(y)
        else:
            if x: o.append(f'<span class="del">{x}</span>')
            if y: n.append(f'<span class="ins">{y}</span>')
    return " ".join(o), " ".join(n)

@app.post("/api/compare")
def compare(b: Cmp, x_token: str = Header("")):
    u = auth(x_token); old, new = get(b.old_id), get(b.new_id)
    key = lambda s: s["label"] if s["label"] != "-" else s["text"][:30]
    O = {key(s): s for s in old["segs"]}; N = {key(s): s for s in new["segs"]}; rows = []
    for k in list(O) + [k for k in N if k not in O]:
        if k in O and k in N:
            if O[k]["text"] != N[k]["text"]:
                a, c = wdiff(O[k]["text"], N[k]["text"]); rows.append({"label": k, "type": "Modified", "old": a, "new": c})
        elif k in O: rows.append({"label": k, "type": "Removed", "old": f'<span class="del">{html.escape(O[k]["text"])}</span>', "new": ""})
        else: rows.append({"label": k, "type": "Added", "old": "", "new": f'<span class="ins">{html.escape(N[k]["text"])}</span>'})
    for r in rows:
        t = (r["old"] + r["new"]).lower()
        r["note"] = "Possible meaning change: review whether this is material." if re.search(r"terminat|liabil|indemn|renew|exclude|shall not|may terminate", t) else "Minor / numeric change."
    audit(u["name"], "COMPARE", f"{old['name']} -> {new['name']}: {len(rows)} changes"); return rows

# ---------- search (BM25 + abstention) ----------
STOP = set("a an the of to in is are be for and or on by with as at it this that is a any from".split())
tok = lambda t: [w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP]

@app.post("/api/search")
def search(b: Q, x_token: str = Header("")):
    u = auth(x_token); corpus = [(d["name"], s) for d in DOCS.values() for s in d["segs"]]
    qt = tok(b.query); audit(u["name"], "SEARCH", b.query)
    if not corpus or not qt: return {"status": "INSUFFICIENT_EVIDENCE", "answer": None, "results": []}
    toks = [tok(s["text"]) for _, s in corpus]; N = len(corpus); avg = sum(map(len, toks)) / N or 1
    df = Counter(w for t in toks for w in set(t)); res = []
    for (name, s), t in zip(corpus, toks):
        tf = Counter(t); sc = 0.0
        for w in qt:
            if tf[w]:
                idf = math.log(1 + (N - df[w] + .5) / (df[w] + .5))
                sc += idf * tf[w] * 2.2 / (tf[w] + 1.2 * (0.25 + 0.75 * len(t) / avg))
        if sc > 0: res.append({"doc": name, "ref": ref(s), "text": s["text"][:260], "score": round(sc, 2)})
    res.sort(key=lambda r: -r["score"]); res = res[:5]
    if not res or res[0]["score"] < 1.0:
        return {"status": "INSUFFICIENT_EVIDENCE", "answer": None, "results": res}
    top = [r for r in res if r["score"] >= 0.5 * res[0]["score"]][:3]
    ans = " ".join(f"{r['text'][:160]}... [{i}]" for i, r in enumerate(top, 1))
    return {"status": "OK", "answer": ans, "citations": [f"[{i}] {r['doc']} {r['ref']}" for i, r in enumerate(top, 1)], "results": res}

# ---------- compliance ----------
@app.post("/api/compliance")
def compliance(b: Check, x_token: str = Header("")):
    u = auth(x_token); d = get(b.doc_id); out = []
    for r in RULES["rules"]:
        best, hit = 0, None
        for s in d["segs"]:
            n = sum(1 for p in r["patterns"] if re.search(p, s["text"], re.I))
            if n > best: best, hit = n, s
        status = "Not found" if best == 0 else ("Found" if best >= r.get("need", 1) else "Unclear")
        out.append({"id": r["id"], "requirement": r["requirement"], "version": RULES["version"], "result": status,
                    "evidence": f"{ref(hit)}: {hit['text'][:110]}" if hit else "No matching passage"})
    audit(u["name"], "COMPLIANCE", f"{d['name']} / {RULES['name']} v{RULES['version']}"); return out

# ---------- review actions & report ----------
@app.post("/api/action")
def action(b: Act, x_token: str = Header("")):
    u = auth(x_token); ACTIONS.append({"time": time.strftime("%H:%M:%S"), "user": u["name"], "item": b.item, "action": b.action, "note": b.note})
    audit(u["name"], "ACTION", f"{b.item}: {b.action}"); return {"ok": True}

@app.get("/api/report")
def report(x_token: str = Header("")):
    u = auth(x_token)
    return {"id": "RPT-" + time.strftime("%Y%m%d-%H%M%S"), "generated": time.strftime("%d %b %Y, %H:%M"), "reviewer": f"{u['name']} ({u['role']})",
            "rule_pack": f"{RULES['name']} v{RULES['version']}", "engine": "Rule-based prototype v0.1 (no external LLM)",
            "documents": [{"name": d["name"], "sha": d["sha"], "sections": len(d["segs"])} for d in DOCS.values()],
            "actions": ACTIONS, "audit": AUDIT[-25:]}

app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
@app.get("/")
def index(): return FileResponse(BASE / "static" / "index.html")
