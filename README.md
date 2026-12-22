# BigSheet

A local spreadsheet for files too big for Excel. Data stays on this computer.

**Start:** open BigSheet from Applications. It keeps its tables in `~/Library/Application Support/BigSheet` (Mac) or `%LOCALAPPDATA%\BigSheet` (Windows).

**Build the app** (no data is ever included):

- Mac: `pip install -r packaging/requirements-app.txt`, then `python packaging/build.py`
- Windows: double-click `packaging\build-windows.bat` (needs Python 3.13)
- Both on GitHub: Actions > Build BigSheet > Run workflow

**Development version:** `start.command` runs the code in this folder in the browser, with its own tables in `data/`.

- Opens xlsx, xlsm, xls, xlsb, ods, csv, tsv, txt and parquet. Original files are never changed.
- Tables are still there next time. Right-click a tab to rename or remove it.
- Click a column heading to sort, filter, group, chart, rename, split, convert or delete it. Double-click a cell to edit.
- Dashboards are saved with the app and recognise new files that have the same columns. Overview works for any file.
- Exports go to Downloads, or to an `exports` folder beside the tables if Downloads is blocked.

**Tests:** `.venv/bin/python tests/test_engine.py`

`engine.py` is the data engine (DuckDB), `server.py` the local server, `app.py` the desktop window, `static/` the interface.
