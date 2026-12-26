import logging
import re
import uuid
import os
import asyncio
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv

load_dotenv(override=True)

# Initialize database connections and create tables on startup
import app.core.db
from app.core import limits
from app.core.models import ASTRO_MODEL_MAP, DEFAULT_ASTRO_MODEL
from app.core.security import MultiTenantSecurityMiddleware, get_tenant_id

logger = logging.getLogger("uvicorn")

# ── File-backed job store (survives uvicorn --reload restarts) ──────────────
_JOBS_FILE = Path(os.getenv("JOBS_FILE", "jobs.json"))
_MAX_JOBS = 300
_jobs_lock = threading.Lock()


def _load_jobs() -> dict:
    if _JOBS_FILE.exists():
        try:
            return json.loads(_JOBS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_job(job_id: str, data: dict):
    with _jobs_lock:
        jobs = _load_jobs()
        # Remember whose job this is, so that no other user can read the result.
        jobs[job_id] = {**data, "tenant": get_tenant_id()}
        for old_id in list(jobs)[:-_MAX_JOBS]:
            del jobs[old_id]
        _JOBS_FILE.write_text(json.dumps(jobs), encoding="utf-8")


def _get_job(job_id: str) -> dict | None:
    with _jobs_lock:
        return _load_jobs().get(job_id)


# ── FastAPI app ─────────────────────────────────────────────────────────────
def _warm_up():
    """Load the AI libraries before the first request, because it takes a while."""
    try:
        import app.agent.graph  # noqa: F401
        import app.services.graph_extractor  # noqa: F401
        import app.services.quiz_generator  # noqa: F401
        from app.services.data_loader import _embedder_ready
        _embedder_ready.wait(timeout=300)
    except Exception as e:
        logger.warning(f"Warm-up failed, the first request will be slow: {e}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(_warm_up)
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

# Add our multi-tenant security layer
app.add_middleware(MultiTenantSecurityMiddleware)

app.add_middleware(
    CORSMiddleware,
    # In production the site and the API share one address, so CORS is not needed.
    allow_origins=os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

from app.core.auth import create_user, get_user, verify_password, get_password_hash, create_access_token

class UserAuth(BaseModel):
    username: str
    password: str

@app.get("/api/health")
def health():
    return {"status": "ok"}

@app.post("/api/register")
def register(user: UserAuth, request: Request):
    if os.getenv("ALLOW_REGISTRATION", "true").lower() != "true":
        raise HTTPException(status_code=403, detail="New registrations are closed")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,32}", user.username):
        raise HTTPException(status_code=400, detail="Username must be 3 to 32 letters, numbers or underscores")
    if len(user.password) < 8 or len(user.password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Password must be 8 to 72 characters")
    if get_user(user.username):
        raise HTTPException(status_code=400, detail="Username already registered")
    limits.check_room_for_user()
    # nginx sets this header itself, so a visitor cannot fake it.
    limits.use("signup", request.headers.get("x-forwarded-for", "unknown"))
    # Create a unique tenant_id for this user
    tenant_id = f"tenant_{user.username}_{uuid.uuid4().hex[:8]}"
    pwd_hash = get_password_hash(user.password)
    success = create_user(user.username, pwd_hash, tenant_id)
    if not success:
        raise HTTPException(status_code=400, detail="Username already registered")
    return {"message": "User created successfully"}

@app.post("/api/login")
def login(user: UserAuth):
    db_user = get_user(user.username)
    if not db_user or not verify_password(user.password, db_user["password_hash"]):
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    
    access_token = create_access_token(
        data={"sub": db_user["username"], "tenant_id": db_user["tenant_id"]}
    )
    return {"access_token": access_token, "token_type": "bearer"}


# One document at a time, because the small server has little memory.
_ingest_slot = asyncio.Semaphore(1)


# ── Background task: ingest a document (PDF or image) ──────────────────────
async def _ingest_document(job_id: str, file_path: str, source_id: str):
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    try:
        from app.services.data_loader import load_and_chunk_pdf, load_and_chunk_image, get_file_type, embed_texts
        from app.services.vector_db import get_storage

        file_type = get_file_type(file_path)
        logger.info(f"[Job {job_id}] Loading file type={file_type} path={file_path}")

        if file_type == "pdf":
            chunks = await asyncio.to_thread(load_and_chunk_pdf, file_path)
        elif file_type == "image":
            chunks = await asyncio.to_thread(load_and_chunk_image, file_path)
        else:
            raise ValueError(f"Unsupported file type: {file_path}")

        if not chunks:
            raise ValueError(
                "No text could be extracted from this document. "
                "If it's a scanned PDF, please try using the Photo Scan (Image OCR) feature instead."
            )

        limits.check_length(chunks)
        logger.info(f"[Job {job_id}] Loaded {len(chunks)} chunks, embedding...")
        async with _ingest_slot:
            vecs = await asyncio.to_thread(embed_texts, chunks)

        ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source_id}:{i}")) for i in range(len(chunks))]
        payloads = [{"source": source_id, "text": chunks[i]} for i in range(len(chunks))]

        logger.info(f"[Job {job_id}] Upserting {len(chunks)} vectors to Qdrant...")
        await asyncio.to_thread(lambda: get_storage().upsert(ids, vecs, payloads))

        logger.info(f"[Job {job_id}] Done! Ingested {len(chunks)} chunks.")
        
        # --- Start Graph RAG extraction (Non-blocking) ---
        try:
            from app.services.graph_extractor import extract_and_save_graph
            full_text = "\n\n".join(chunks)
            # Fire and forget graph extraction
            asyncio.create_task(asyncio.to_thread(extract_and_save_graph, full_text, source_id, source_id))
        except Exception as ge:
            logger.error(f"[Job {job_id}] Failed to trigger graph extraction: {ge}", exc_info=True)
        # --- End Graph RAG extraction ---
        
        _save_job(job_id, {
            "status": "completed",
            "output": {"ingested": len(chunks)},
            "error": None,
        })
    except Exception as e:
        logger.error(f"[Job {job_id}] Ingest failed: {e}", exc_info=True)
        _save_job(job_id, {"status": "failed", "output": None, "error": str(e)})
    finally:
        # The text is in Qdrant now; the original file is not needed again.
        Path(file_path).unlink(missing_ok=True)


async def _ingest_prechunked(job_id: str, chunks: list[str], source_id: str):
    """Background task: embed and upsert pre-extracted chunks (no re-OCR)."""
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    try:
        from app.services.data_loader import ingest_prechunked_chunks

        logger.info(f"[Job {job_id}] Ingesting {len(chunks)} pre-extracted chunks for '{source_id}'...")
        async with _ingest_slot:
            count = await asyncio.to_thread(ingest_prechunked_chunks, chunks, source_id)

        logger.info(f"[Job {job_id}] Done! Ingested {count} chunks.")
        
        # --- Start Graph RAG extraction (Non-blocking) ---
        try:
            from app.services.graph_extractor import extract_and_save_graph
            full_text = "\n\n".join(chunks)
            # Fire and forget graph extraction
            asyncio.create_task(asyncio.to_thread(extract_and_save_graph, full_text, source_id, source_id))
        except Exception as ge:
            logger.error(f"[Job {job_id}] Failed to trigger graph extraction: {ge}", exc_info=True)
        # --- End Graph RAG extraction ---
        
        _save_job(job_id, {
            "status": "completed",
            "output": {"ingested": count},
            "error": None,
        })
    except Exception as e:
        logger.error(f"[Job {job_id}] Pre-chunked ingest failed: {e}", exc_info=True)
        _save_job(job_id, {"status": "failed", "output": None, "error": str(e)})


# ── Background task: answer a question via LangGraph RAG ───────────────────
async def _query_rag(job_id: str, question: str, astro_model: str = DEFAULT_ASTRO_MODEL):
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    try:
        from app.agent.graph import app as langgraph_app
        from langchain_core.messages import HumanMessage

        # Resolve the Astro model name to the underlying Gemini model ID.
        # Unknown names fall back to the default Pulsar model.
        gemini_model = ASTRO_MODEL_MAP.get(astro_model, ASTRO_MODEL_MAP[DEFAULT_ASTRO_MODEL])
        logger.info(f"[Job {job_id}] Astro model='{astro_model}' → Gemini model='{gemini_model}'")

        initial_state = {
            "messages": [
                {"role": "system", "content": "You are a helpful AI assistant. Use tools to search documents or perform calculations if needed. Answer concisely."},
                HumanMessage(content=question),
            ],
            "sources": [],
            "num_contexts": 0,
        }

        # Pass the chosen Gemini model name through LangGraph's configurable dict.
        run_config = {"configurable": {"gemini_model": gemini_model}}

        logger.info(f"[Job {job_id}] Running LangGraph RAG for: {question!r}")
        result = await asyncio.to_thread(langgraph_app.invoke, initial_state, run_config)

        final_message = result["messages"][-1].content
        if isinstance(final_message, list):
            text_blocks = [b["text"] for b in final_message if isinstance(b, dict) and "text" in b]
            text_blocks += [b for b in final_message if isinstance(b, str)]
            final_message = "\n".join(text_blocks)
        elif not isinstance(final_message, str):
            final_message = str(final_message)

        sources = result.get("sources", [])
        logger.info(f"[Job {job_id}] RAG answer generated.")
        _save_job(job_id, {
            "status": "completed",
            "output": {"answer": final_message, "sources": sources},
            "error": None,
        })
    except Exception as e:
        logger.error(f"[Job {job_id}] Query failed: {e}", exc_info=True)
        _save_job(job_id, {"status": "failed", "output": None, "error": str(e)})


async def _generate_quiz_task(job_id: str, filename: str, quiz_type: str, astro_model: str):
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    try:
        from app.services.vector_db import get_storage
        from app.services.quiz_generator import generate_quiz_from_chunks
        
        logger.info(f"[Job {job_id}] Fetching chunks for document '{filename}' from Qdrant...")
        chunks = await asyncio.to_thread(get_storage().get_document_chunks, filename, 100)
        
        if not chunks:
            raise ValueError(f"No indexed content found for '{filename}'. Make sure the document is ingested.")

        logger.info(f"[Job {job_id}] Generating {quiz_type} quiz using {astro_model}...")
        quiz_data = await asyncio.to_thread(generate_quiz_from_chunks, chunks, quiz_type, astro_model)
        
        logger.info(f"[Job {job_id}] Quiz generated successfully.")
        _save_job(job_id, {
            "status": "completed",
            "output": quiz_data,
            "error": None,
        })
    except Exception as e:
        logger.error(f"[Job {job_id}] Quiz generation failed: {e}", exc_info=True)
        _save_job(job_id, {"status": "failed", "output": None, "error": str(e)})


# ── Accepted file extensions ────────────────────────────────────────────────
ACCEPTED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


UPLOAD_ROOT = Path(os.getenv("UPLOAD_DIR", "uploads"))
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024


def _store_upload(file: UploadFile, allowed: set[str]) -> tuple[Path, str]:
    """Save an upload under a random name and return (path, original file name).

    The name the browser sends is only ever used as a label. As a path it could
    point outside the upload folder or overwrite another user's file.
    """
    name = Path((file.filename or "").replace("\\", "/")).name
    ext = Path(name).suffix.lower()
    if ext not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Accepted: {', '.join(sorted(allowed))}",
        )
    if len(name) > 200:
        raise HTTPException(status_code=400, detail="The file name is too long")

    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    path = UPLOAD_ROOT / f"{uuid.uuid4().hex}{ext}"
    size = 0
    with open(path, "wb") as out:
        while block := file.file.read(1024 * 1024):
            size += len(block)
            if size > MAX_UPLOAD_BYTES:
                break
            out.write(block)
    if size > MAX_UPLOAD_BYTES:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=413, detail=f"The file is larger than {MAX_UPLOAD_BYTES // 1024 // 1024} MB")
    return path, name


def _count_and_store(file: UploadFile, allowed: set[str]) -> tuple[Path, str]:
    """Count today's upload first, but not when the file itself is refused."""
    limits.use("upload")
    try:
        return _store_upload(file, allowed)
    except HTTPException:
        limits.give_back("upload")
        raise


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    model: str = DEFAULT_ASTRO_MODEL  # Astro model id: 'nova' | 'pulsar' | 'quasar'

class QuizRequest(BaseModel):
    filename: str
    quiz_type: str = "mcq"  # 'mcq', 'flashcards', 'true_false', or 'all'
    model: str = DEFAULT_ASTRO_MODEL

# ── Routes ───────────────────────────────────────────────────────────────────

@app.post("/api/generate-quiz")
async def generate_quiz(req: QuizRequest, background_tasks: BackgroundTasks):
    """Generate a quiz from an already indexed document. Returns a job_id."""
    limits.use("quiz")
    job_id = str(uuid.uuid4())
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    background_tasks.add_task(_generate_quiz_task, job_id, req.filename, req.quiz_type, req.model)
    return {"event_id": job_id, "message": "Quiz generation started.", "astro_model": req.model}



@app.post("/api/upload")
async def upload_document(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    """Upload a PDF or image file. Returns a job_id to poll for completion."""
    file_path, name = await asyncio.to_thread(_count_and_store, file, ACCEPTED_EXTENSIONS)

    job_id = str(uuid.uuid4())
    # Pre-create job entry so status is immediately "running" not "pending"
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    background_tasks.add_task(_ingest_document, job_id, str(file_path.resolve()), name)

    logger.info(f"Uploaded {name!r} -> job {job_id}")
    return {
        "event_id": job_id,
        "message": "File uploaded - ingestion started.",
        "file_type": "pdf" if file_path.suffix == ".pdf" else "image",
        "filename": name,
    }


@app.post("/api/query")
async def query_pdf(req: QueryRequest, background_tasks: BackgroundTasks):
    """Submit a question. Returns a job_id to poll for the answer."""
    limits.use("question")
    job_id = str(uuid.uuid4())
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    background_tasks.add_task(_query_rag, job_id, req.question, req.model)
    return {"event_id": job_id, "message": "Query started.", "astro_model": req.model}


@app.get("/api/status/{job_id}")
def get_job_status(job_id: str):
    """Poll the status of a background job."""
    job = _get_job(job_id)
    if job is None or job.get("tenant") != get_tenant_id():
        return {"status": "pending"}

    status = job["status"]
    if status == "completed":
        return {"status": "completed", "output": job["output"]}
    elif status == "failed":
        return {"status": "failed", "error": job.get("error")}
    else:
        return {"status": status}


@app.get("/api/graph")
def get_graph_data():
    """Returns all nodes and edges from the MySQL knowledge graph."""
    from app.core.db import SessionLocal
    from app.models.graph import Entity, Relationship
    
    db = SessionLocal()
    try:
        entities = db.query(Entity).all()
        relationships = db.query(Relationship).all()
        
        nodes = [
            {"id": e.id, "name": e.name, "group": e.entity_type, "description": e.description, "val": e.centrality_score}
            for e in entities
        ]
        
        links = [
            {
                "source": r.source_entity_id, 
                "target": r.target_entity_id, 
                "label": r.relationship_type,
                "description": r.description
            }
            for r in relationships
        ]
        
        return {"nodes": nodes, "links": links}
    except Exception as e:
        logger.error(f"Failed to fetch graph data: {e}")
        return {"nodes": [], "links": []}
    finally:
        db.close()


# ── OCR Scan endpoint ────────────────────────────────────────────────────────
IMAGE_OCR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


@app.post("/api/ocr-scan")
async def ocr_scan_image(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    """OCR an image with Gemini Vision and background-ingest the text into Qdrant."""
    file_path, name = await asyncio.to_thread(_count_and_store, file, IMAGE_OCR_EXTENSIONS)

    from app.services.data_loader import load_and_chunk_image
    try:
        chunks = await asyncio.to_thread(load_and_chunk_image, str(file_path))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"OCR failed: {e}")
    finally:
        file_path.unlink(missing_ok=True)

    if not chunks:
        raise HTTPException(status_code=422, detail="No text could be extracted from this image.")

    extracted_text = "\n\n".join(chunks)

    # Use _ingest_prechunked instead of _ingest_document to avoid re-running OCR.
    # The chunks are already extracted above — just embed + upsert them.
    job_id = str(uuid.uuid4())
    _save_job(job_id, {"status": "running", "output": None, "error": None})
    background_tasks.add_task(_ingest_prechunked, job_id, chunks, name)

    return {
        "extracted_text": extracted_text,
        "char_count": len(extracted_text),
        "chunk_count": len(chunks),
        "event_id": job_id,
        "filename": name,
        "message": "OCR complete. Background ingestion started.",
    }