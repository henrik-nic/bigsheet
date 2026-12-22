"""Builds BigSheet for the system this runs on: BigSheet.app on a Mac, BigSheet.exe on Windows.

Only the program goes in. The data folder is never included.
"""
import gzip, plistlib, shutil, subprocess, sys
from pathlib import Path
import duckdb

ROOT = Path(__file__).resolve().parent.parent
WORK, DIST = ROOT / "build", ROOT / "dist"
MAC = sys.platform == "darwin"
VERSION = (ROOT / "VERSION").read_text().strip()

ext = WORK / "extensions"
shutil.rmtree(WORK, ignore_errors=True)
ext.mkdir(parents=True)
con = duckdb.connect()
for name in ("excel", "encodings"):
    con.execute(f"INSTALL {name}")
    con.execute(f"LOAD {name}")
    src = con.execute("SELECT install_path FROM duckdb_extensions() WHERE extension_name=?", [name]).fetchone()[0]
    # Compressed, so that signing the app leaves the add-on's own signature intact.
    with open(src, "rb") as a, gzip.open(ext / f"{name}.duckdb_extension.gz", "wb", 6) as b:
        shutil.copyfileobj(a, b)

# What Windows shows under Properties > Details
nums = tuple(int(x) for x in VERSION.split(".")) + (0,)
texts = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in {"ProductName": "BigSheet", "FileDescription": "BigSheet", "ProductVersion": VERSION, "FileVersion": VERSION}.items())
(WORK / "version.txt").write_text(f"""VSVersionInfo(ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
kids=[StringFileInfo([StringTable('040904B0', [{texts}])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])""", encoding="utf-8")

sep = ";" if sys.platform == "win32" else ":"
subprocess.run([
    sys.executable, "-m", "PyInstaller", str(ROOT / "app.py"), "--name", "BigSheet", "--windowed", "--noconfirm", "--clean",
    "--distpath", str(DIST), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
    "--icon", str(ROOT / "packaging" / ("icon.icns" if MAC else "icon.ico")),
    "--add-data", f"{ROOT / 'static'}{sep}static", "--add-data", f"{ext}{sep}extensions",
    "--hidden-import", "server", "--hidden-import", "python_calamine", "--collect-submodules", "uvicorn",
    "--exclude-module", "tkinter", "--exclude-module", "openpyxl", "--exclude-module", "PIL", "--exclude-module", "pyarrow.tests",
    *(["--osx-bundle-identifier", "local.bigsheet"] if MAC else ["--version-file", str(WORK / "version.txt")]),
], check=True)

if MAC:
    app = DIST / "BigSheet.app"
    shutil.rmtree(DIST / "BigSheet", ignore_errors=True)
    p = app / "Contents" / "Info.plist"
    info = plistlib.loads(p.read_bytes())
    why = "BigSheet opens the data files you choose and saves your exports."
    info |= {"CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION, "NSHighResolutionCapable": True, "NSRequiresAquaSystemAppearance": False,
             "NSDownloadsFolderUsageDescription": why, "NSDocumentsFolderUsageDescription": why, "NSDesktopFolderUsageDescription": why,
             "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True}}
    p.write_bytes(plistlib.dumps(info))
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
    print("Built", app)
else:
    print("Built", DIST / "BigSheet" / "BigSheet.exe")
