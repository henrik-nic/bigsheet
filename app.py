"""BigSheet as a desktop app: the local server plus its own window. Works on Mac and Windows."""
import os, socket, sys, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def home():
    if os.environ.get("BIGSHEET_HOME"):
        return Path(os.environ["BIGSHEET_HOME"])
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BigSheet"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "BigSheet"
    return Path.home() / ".local" / "share" / "BigSheet"


def main():
    root = home()
    root.mkdir(parents=True, exist_ok=True)
    if getattr(sys, "frozen", False):  # a windowed app has nowhere to print
        sys.stdout = sys.stderr = open(root / "log.txt", "w", encoding="utf-8", buffering=1)
        os.environ["BIGSHEET_EXTENSIONS"] = str(HERE / "extensions")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["BIGSHEET_PORT"] = str(port)
    os.environ["BIGSHEET_DATA"] = str(root / "data")

    import webview
    try:
        import server
    except Exception as e:
        print(repr(e))
        busy = "lock" in str(e).lower() or "being used" in str(e).lower()
        text = "BigSheet is already open. Use the window that is open, or close it first." if busy else f"BigSheet could not start.<br><br>{e}"
        webview.create_window("BigSheet", html=f"<body style='font:15px system-ui;padding:30px'>{text}</body>", width=460, height=220)
        webview.start()
        return

    import uvicorn
    srv = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, log_config=None))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.02)
    window = webview.create_window("BigSheet", f"http://127.0.0.1:{port}/", width=1360, height=860, min_size=(760, 480), text_select=True)

    print(f"port {port}")
    window.events.loaded += lambda: print("window loaded")

    def pick():
        r = window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Data files (*.xlsx;*.xlsm;*.xls;*.xlsb;*.ods;*.csv;*.tsv;*.txt;*.parquet;*.gz)", "All files (*.*)"))
        return str(r[0]) if r else None
    server.pick_file = pick
    webview.start(private_mode=True)

    for j in list(server.eng.jobs.values()):  # window closed: stop unfinished work, then save
        if not j["done"]:
            j["cancel"] = True
            j["cur"].interrupt()
    end = time.time() + 5
    while time.time() < end and any(not j["done"] for j in server.eng.jobs.values()):
        time.sleep(0.05)
    server.eng.con.close()
    os._exit(0)


if __name__ == "__main__":
    main()
