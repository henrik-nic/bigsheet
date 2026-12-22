"""Local web server. Listens on this computer only."""
import base64, os, re, subprocess, sys, tempfile, threading, webbrowser
from pathlib import Path
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from engine import Engine, friendly

HERE = Path(__file__).parent
PORT = int(os.environ.get("BIGSHEET_PORT", 8765))
EXPORTS = Path(os.environ.get("BIGSHEET_EXPORTS", Path.home() / "Downloads"))
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
DATA = Path(os.environ.get("BIGSHEET_DATA", HERE / "data"))
eng = Engine(DATA)
pick_file = None  # the desktop app puts its own file window here
exported = set()


@app.middleware("http")
async def guard(req: Request, call_next):
    # Other websites open in the browser must not be able to reach this app.
    if req.headers.get("host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
        return JSONResponse({"error": "Not allowed"}, 403)
    if req.url.path.startswith("/api/") and req.headers.get("x-bigsheet") != "1":
        return JSONResponse({"error": "Not allowed"}, 403)
    res = await call_next(req)
    res.headers["Cache-Control"] = "no-cache"
    return res


@app.exception_handler(Exception)
async def oops(req, e):
    return JSONResponse({"error": friendly(e)}, 400)


def choose_file():
    if pick_file:
        return {"path": pick_file()}
    if sys.platform != "darwin":
        code = "import tkinter as t,tkinter.filedialog as f;r=t.Tk();r.withdraw();r.attributes('-topmost',1);print(f.askopenfilename(),end='')"
        r = subprocess.run([sys.executable, "-X", "utf8", "-c", code], capture_output=True, text=True, encoding="utf-8")
        return {"path": r.stdout.strip() or None}
    r = subprocess.run(["osascript", "-e", 'POSIX path of (choose file with prompt "Choose a data file")'], capture_output=True, text=True)
    return {"path": r.stdout.strip() or None}


def reveal(path):
    if path in exported:
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", path])
        elif sys.platform == "win32":
            subprocess.run(f'explorer /select,"{path}"')
        else:
            subprocess.run(["xdg-open", str(Path(path).parent)])


def save_image(b):
    name = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "-", b["name"]).strip(". ")[:120] or "chart"
    folder = export_folder()
    folder.mkdir(parents=True, exist_ok=True)
    p, k = folder / f"{name}.png", 2
    while p.exists():
        p, k = folder / f"{name} ({k}).png", k + 1
    p.write_bytes(base64.b64decode(b["png"]))
    exported.add(str(p))
    return {"path": str(p), "name": p.name}


def export_folder():
    """Downloads, or an exports folder beside the data when Downloads is blocked."""
    try:
        EXPORTS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=EXPORTS):
            pass
        os.listdir(EXPORTS)
        return EXPORTS
    except OSError:
        return DATA.parent / "exports"


def export(b):
    def run(job):
        r = eng.export(job, b["table"], b["query"], b["format"], export_folder())
        exported.update(r["files"])
        return r
    return {"job": eng.start(run)}


def job(b):
    j = eng.jobs[b["id"]]
    return {k: j.get(k) for k in ("stage", "done", "error", "result", "secs", "loaded")}


ACTIONS = {
    "tables": lambda b: eng.tables(),
    "choose": lambda b: choose_file(),
    "preview": lambda b: eng.preview(b["path"], b.get("sheet")),
    "import": lambda b: {"job": eng.start(eng.import_file, b["path"], b.get("sheet"), int(b["header"]), b.get("name"))},
    "job": job,
    "peek": lambda b: eng.peek(b["id"], b["start"], b["n"]),
    "cancel": lambda b: eng.cancel(b["id"]),
    "view": lambda b: eng.make_view(b["table"], b.get("filters"), b.get("search"), b.get("sort"), b.get("old")),
    "rows": lambda b: eng.rows(b["table"], b.get("view"), b["start"], b["n"]),
    "summary": lambda b: eng.summary(b["table"], b["col"], b.get("filters"), b.get("search")),
    "edit": lambda b: {"value": eng.edit(b["table"], int(b["rid"]), b["col"], b["value"])},
    "undo": lambda b: eng.undo(b["table"]),
    "formula_test": lambda b: eng.add_column(b["table"], "", b["formula"], True),
    "add_column": lambda b: eng.add_column(b["table"], b["name"], b["formula"]),
    "split": lambda b: eng.split_column(b["table"], b["col"], b["config"], b.get("test", False)),
    "change_type": lambda b: eng.change_type(b["table"], b["col"], b["to"], b.get("force", False)),
    "rename_column": lambda b: eng.rename_column(b["table"], b["col"], b["name"]),
    "drop_column": lambda b: eng.drop_column(b["table"], b["col"]),
    "rename_table": lambda b: eng.rename_table(b["table"], b["name"]),
    "drop_table": lambda b: eng.drop_table(b["table"]),
    "group": lambda b: {"table": eng.group(b["table"], b["config"], b.get("replace"))},
    "chart": lambda b: eng.chart(b["table"], b["config"]),
    "dashes": lambda b: eng.dashes(b["table"]),
    "dash_overview": lambda b: eng.overview(b["table"]),
    "dash_prepare": lambda b: eng.prepare(b["table"], b["id"]),
    "dash_save": lambda b: {"id": eng.save_dash(b.get("id"), b["name"], b["def"], b.get("auto", True))},
    "dash_drop": lambda b: eng.drop_dash(b["id"]),
    "number": lambda b: eng.number(b["table"], b["card"]),
    "copy": lambda b: {"job": eng.start(eng.copy_table, b["table"], b["query"], b["name"], b.get("distinct", False))},
    "export": export,
    "save_image": save_image,
    "export_folder": lambda b: {"folder": str(export_folder())},
    "reveal": lambda b: reveal(b["path"]),
}


@app.post("/api/{action}")
def api(action: str, body: dict):
    if action not in ACTIONS:
        return JSONResponse({"error": "Unknown action"}, 404)
    try:
        return JSONResponse(ACTIONS[action](body))
    except Exception as e:
        return JSONResponse({"error": friendly(e)}, 400)


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html")


app.mount("/static", StaticFiles(directory=HERE / "static"))

if __name__ == "__main__":
    if "--open" in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
