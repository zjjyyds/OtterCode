from __future__ import annotations
import json
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from ottercode.api.sessions import SessionManager
from ottercode.persistence.tasks import list_tasks
from ottercode.team.board import scan_unclaimed_tasks


class MessageIn(BaseModel):
    content: str


def create_app(default_config=None) -> FastAPI:
    from pathlib import Path
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse

    app = FastAPI(title="OtterCode API")
    manager = SessionManager(default_config)

    web_dir = Path(__file__).resolve().parent.parent.parent / "web"
    if web_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

        @app.get("/")
        def index():
            return FileResponse(str(web_dir / "index.html"))

    @app.post("/sessions")
    def create_session():
        sid = manager.create()
        return {"session_id": sid}

    @app.get("/sessions")
    def list_sessions():
        return {"sessions": manager.list()}

    @app.post("/sessions/{sid}/messages")
    def send_message(sid: str, msg: MessageIn):
        try:
            session = manager.get(sid)
        except KeyError:
            raise HTTPException(status_code=404, detail="session not found")

        def event_stream():
            for event in session.send(msg.content):
                payload = json.dumps({"type": event.type, "data": event.data},
                                     ensure_ascii=False)
                yield f"data: {payload}\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.get("/tasks")
    def get_tasks():
        return {"tasks": [{"id": t.id, "subject": t.subject,
                           "status": t.status, "owner": t.owner}
                          for t in list_tasks()]}

    @app.get("/tasks/unclaimed")
    def get_unclaimed_tasks():
        return {"tasks": scan_unclaimed_tasks()}

    return app


# Module-level default app for `uvicorn ottercode.api.server:app`.
# The SessionManager lives in create_app's closure; there is no module-level
# handle to it. main() builds a fresh app with env-loaded config instead.
app = create_app()


def main():
    import os
    import uvicorn
    from dotenv import load_dotenv
    from ottercode import paths
    from ottercode.core.config import load_config
    load_dotenv(override=True)
    # Honor OTTER_WORKDIR / OTTER_LLM_BACKEND / OTTER_MODEL from the env.
    # Previously main() never called paths.set_workdir() and SessionManager
    # used the bare Config() dataclass, silently ignoring .env settings.
    paths.set_workdir(os.getenv("OTTER_WORKDIR", "."))
    cfg = load_config()
    host = os.getenv("OTTER_API_HOST", "127.0.0.1")
    port = int(os.getenv("OTTER_API_PORT", "8000"))
    uvicorn.run(create_app(default_config=cfg), host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
