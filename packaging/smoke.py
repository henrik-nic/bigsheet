"""Starts the finished app with an empty home, checks that its window loads, and imports a small file."""
import json, os, re, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

root = Path(__file__).resolve().parent.parent / "dist"
exe = root / "BigSheet" / "BigSheet.exe" if sys.platform == "win32" else root / "BigSheet.app/Contents/MacOS/BigSheet"
home = Path(tempfile.mkdtemp())
app = subprocess.Popen([str(exe)], env={**os.environ, "BIGSHEET_HOME": str(home)})
log = home / "log.txt"


def text():
    return log.read_text(encoding="utf-8") if log.exists() else ""


try:
    end = time.time() + 60
    while time.time() < end and app.poll() is None and not ("window loaded" in text() and "port " in text()):
        time.sleep(0.5)
    print("log:", text())
    port = re.search(r"port (\d+)", text())[1]
    assert "window loaded" in text(), "the window never loaded"

    def api(action, **body):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/{action}", json.dumps(body).encode(), {"X-BigSheet": "1", "content-type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=30))
    assert api("tables") == [], "the app must start empty"
    f = home / "Försäljning.csv"
    f.write_bytes("Namn;Belopp\nÅsa;1 234,50\n".encode("cp1252"))
    p = api("preview", path=str(f))
    job = api("import", path=p["path"], header=p["header"])["job"]
    while not (j := api("job", id=job))["done"]:
        time.sleep(0.1)
    assert not j["error"], j["error"]
    rows = api("rows", table=j["result"], start=0, n=5)
    assert rows == [[1, "Åsa", 1234.5]], rows
    print("The finished app works.")
finally:
    app.kill()
