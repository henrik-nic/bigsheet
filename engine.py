"""Data engine: imports big files into a local DuckDB workspace and queries them."""
import codecs, csv, json, os, re, tempfile, threading, time, uuid, zipfile
from pathlib import Path
from xml.etree.ElementTree import iterparse, fromstring
import datetime as dt
import duckdb

EXCEL_MAX_ROWS = 1_048_576
XL_ERRORS = "('#N/A','#DIV/0!','#REF!','#VALUE!','#NAME?','#NUM!','#NULL!')"
NUMERIC = ("BIGINT", "DOUBLE", "INTEGER", "HUGEINT", "DECIMAL", "FLOAT", "SMALLINT", "TINYINT", "UBIGINT", "UINTEGER")


class UserError(Exception):
    """An error whose message is meant for the person using the app."""


def qi(name):  # quote identifier
    return '"' + str(name).replace('"', '""') + '"'


def ql(s):  # quote literal
    return "'" + str(s).replace("'", "''") + "'"


def is_num(t):
    return t.startswith(NUMERIC)


def is_time(t):
    return t == "DATE" or t.startswith("TIMESTAMP")


def col_letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(ref):
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n


# ---------------------------------------------------------------- xlsx metadata
def _tag(el):
    return el.tag.rsplit("}", 1)[-1]


def xlsx_sheets(path):
    try:
        with zipfile.ZipFile(path) as z:
            wb = fromstring(z.read("xl/workbook.xml"))
            rels = {r.get("Id"): r.get("Target") for r in fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    except (zipfile.BadZipFile, KeyError):
        raise UserError("This file is not a readable .xlsx workbook. It may be damaged, password-protected, or another format.")
    out, d1904 = [], False
    for el in wb.iter():
        if _tag(el) == "workbookPr":
            d1904 = el.get("date1904") in ("1", "true")
        if _tag(el) == "sheet":
            rid = next((v for k, v in el.attrib.items() if k.endswith("}id")), None)
            t = rels.get(rid, "")
            if "worksheets/" in t:
                out.append({"name": el.get("name"), "part": t.lstrip("/") if t.startswith("/") else "xl/" + t})
    return out, d1904


def xlsx_scan(path, part, max_rows=3000):
    """Stream the first rows of a sheet: its width, and which columns hold dates or booleans."""
    with zipfile.ZipFile(path) as z:
        date_styles = set()
        if "xl/styles.xml" in z.namelist():
            st = fromstring(z.read("xl/styles.xml"))
            custom = {}
            for el in st.iter():
                if _tag(el) == "numFmt":
                    code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", el.get("formatCode") or "")
                    custom[int(el.get("numFmtId"))] = bool(re.search(r"[dmyhs]", code, re.I)) and "general" not in code.lower()
            for el in st.iter():
                if _tag(el) == "cellXfs":
                    for i, xf in enumerate(list(el)):
                        f = int(xf.get("numFmtId") or 0)
                        if custom.get(f, 14 <= f <= 22 or 45 <= f <= 47 or 27 <= f <= 36 or 50 <= f <= 58):
                            date_styles.add(str(i))
        width, votes, rows = 0, {}, 0
        with z.open(part) as fh:
            for _, el in iterparse(fh):
                t = _tag(el)
                if t == "dimension":
                    end = (el.get("ref") or "").split(":")[-1]
                    if col_index(end) < 16384:
                        width = max(width, col_index(end))
                elif t == "row":
                    c = 0
                    for cell in el:
                        c = col_index(cell.get("r")) if cell.get("r") else c + 1
                        if len(cell) == 0:
                            continue
                        width = max(width, c)
                        v = votes.setdefault(c, {"date": 0, "bool": 0, "num": 0})
                        ty = cell.get("t", "n")
                        if ty == "b":
                            v["bool"] += 1
                        elif ty == "n":
                            v["date" if cell.get("s") in date_styles else "num"] += 1
                    rows += 1
                    el.clear()
                    if rows >= max_rows:
                        break
    return max(width, 1), votes


# ---------------------------------------------------------------- type detection
SP = r"[ \x{00A0}\x{202F}]"
R_INT = r"-?(0|[1-9]\d{0,17})"
R_INTX = r"-?(0|[1-9]\d{0,17})(\.0+)?"
R_NUM = r"-?((0|[1-9]\d*)(\.\d+)?|\.\d+)([eE][+-]?\d+)?"
R_COMMA = r"-?(0|[1-9]\d*|[1-9]\d{0,2}((\.|" + SP + r")\d{3})+)(,\d+)?"
R_THOU = r"-?([1-9]\d{0,2}(,\d{3})+|0|[1-9]\d*)(\.\d+)?"
DMY = ["%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y"]
MDY = ["%m/%d/%Y"]
HMS = [" %H:%M:%S", " %H:%M"]


def _fmts(base):
    return "[" + ",".join(ql(b + s) for b in base for s in [""] + HMS) + "]"


def full(v, rx):
    return f"regexp_full_match({v},{ql(rx)})"


def checks(v):
    iso = r"\d{4}-\d{2}-\d{2}"
    return {
        "int": full(v, R_INT),
        "intx": full(v, R_INTX),
        "num": f"({full(v, R_NUM)} AND NOT {full(v, r'-?[0-9]{19,}')})",
        "comma": full(v, R_COMMA),
        "thou": full(v, R_THOU),
        "date": f"({full(v, iso)} AND try_cast({v} AS DATE) IS NOT NULL)",
        "ts": f"({full(v, iso + r'([ T][0-9]{2}:[0-9]{2}(:[0-9]{2}([.][0-9]+)?)?Z?)?')} AND try_cast({v} AS TIMESTAMP) IS NOT NULL)",
        "dmy": f"(try_strptime({v},{_fmts(DMY)}) IS NOT NULL)",
        "mdy": f"(try_strptime({v},{_fmts(MDY)}) IS NOT NULL)",
        "bool": f"(lower({v}) IN ('true','false'))",
    }


def any_number(v):
    """Lenient text-to-number, used when the person asks for a conversion."""
    s = f"regexp_replace({v},'[ \\x{{00A0}}\\x{{202F}}]','','g')"
    return (f"try_cast(CASE WHEN contains({s},',') AND contains({s},'.') THEN "
            f"CASE WHEN strpos(reverse({s}),',')<strpos(reverse({s}),'.') THEN replace(replace({s},'.',''),',','.') ELSE replace({s},',','') END "
            f"WHEN length({s})-length(replace({s},',',''))>1 THEN replace({s},',','') "
            f"ELSE replace({s},',','.') END AS DOUBLE)")


def dedupe(names):
    seen, out = set(), []
    for i, n in enumerate(names):
        n = re.sub(r"\s+", " ", str(n or "")).strip() or f"Column {i + 1}"
        n = n.replace("[", "(").replace("]", ")")
        base, k = n, 2
        while n.lower() in seen or n.lower() in ("_rid", "_pos"):
            n, k = f"{base} ({k})", k + 1
        seen.add(n.lower())
        out.append(n)
    return out


def guess_header(rows):
    """1-based header row, or 0 when the first full row already looks like data."""
    if not rows:
        return 0
    fill = [sum(1 for c in r if c not in (None, "")) for r in rows]
    top = max(fill)
    for i, r in enumerate(rows):
        if fill[i] >= max(1, top * 0.8):
            vals = [str(c) for c in r if c not in (None, "")]
            texty = sum(1 for v in vals if not re.fullmatch(r"-?[\d.,/: -]+", v))
            return i + 1 if texty >= len(vals) * 0.6 and len(set(vals)) >= len(vals) * 0.6 else 0
    return 0


# The first dashboard in a new workspace. After that it is an ordinary one: it can be changed or deleted.
PERMISSIONS = {
    "steps": [{"do": "split", "col": "Object Source", "config": {"mode": "between", "after": "ISEC_", "before": "/", "name": "Share"}}],
    "cards": [
        {"kind": "number", "title": "Permission rows", "y": {"agg": "count"}},
        {"kind": "number", "title": "Files and folders", "y": {"agg": "distinct", "col": "Object Source"}},
        {"kind": "number", "title": "Names with access", "y": {"agg": "distinct", "col": "Permission Name"}},
        {"kind": "number", "title": "Unknown accounts", "y": {"agg": "distinct", "col": "Permission Name"}, "filters": [{"col": "Permission Name", "op": "contains", "value": "Account Unknown"}]},
        {"kind": "chart", "title": "Files and folders per share", "type": "bar", "x": {"col": "Share"}, "y": {"agg": "distinct", "col": "Object Source"}},
        {"kind": "chart", "title": "Type of access per share", "type": "stack", "x": {"col": "Share"}, "y": {"agg": "count"}, "split": {"col": "Permission Access"}},
        {"kind": "table", "title": "Names with access to most files", "type": "bar", "x": {"col": "Permission Name"}, "y": {"agg": "distinct", "col": "Object Source"}},
        {"kind": "table", "title": "Unknown accounts by number of files", "type": "bar", "x": {"col": "Permission Name"}, "y": {"agg": "distinct", "col": "Object Source"}, "filters": [{"col": "Permission Name", "op": "contains", "value": "Account Unknown"}]},
    ]}


def step_result(cols, step):
    """Column names after a preparation step, or None when the step cannot run on these columns."""
    cols, do = set(cols), step["do"]
    if do == "rename":
        if step["to"] in cols:
            return cols
        return (cols - {step["col"]}) | {step["to"]} if step["col"] in cols else None
    if do == "split":
        cfg = step["config"]
        names = {f"{cfg['name']} {i}" for i in range(1, int(cfg.get("parts") or 2) + 1)} if cfg.get("mode") == "every" else {cfg["name"]}
        return cols | names if names <= cols or step["col"] in cols else None
    refs = {m.strip().lower() for m in re.findall(r"\[([^\]]+)\]", re.sub(r"'(?:[^']|'')*'", "", step["formula"]))}
    return cols | {step["name"]} if step["name"] in cols or refs <= {c.lower() for c in cols} else None


def card_columns(cards):
    out = set()
    for c in cards:
        out |= {d["col"] for d in (c.get("x"), c.get("y"), c.get("split")) if d and d.get("col")}
        out |= {f["col"] for f in c.get("filters") or []}
    return out


class Engine:
    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        (self.dir / "tmp").mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(self.dir / "workspace.duckdb"))
        self.con.execute(f"SET temp_directory={ql(self.dir / 'tmp')}")
        self.con.execute("SET memory_limit='60%'")
        self.con.execute("SET preserve_insertion_order=true")
        bundled = os.environ.get("BIGSHEET_EXTENSIONS")  # the packaged app brings its own, so it works offline
        if bundled:
            self.con.execute(f"SET extension_directory={ql(self.dir / 'extensions')}")
        for ext in ("excel", "encodings"):
            try:
                self.con.execute(f"LOAD {ext}")
            except duckdb.Error:
                self.con.execute(f"INSTALL {ql(Path(bundled) / (ext + '.duckdb_extension.gz'))}" if bundled else f"INSTALL {ext}")
                self.con.execute(f"LOAD {ext}")
        self.con.execute("ATTACH ':memory:' AS mem")
        self.con.execute("CREATE TABLE IF NOT EXISTS _meta(id VARCHAR PRIMARY KEY, name VARCHAR, kind VARCHAR, source VARCHAR, config VARCHAR, notes VARCHAR, created TIMESTAMP DEFAULT now())")
        if not self.con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='_dash'").fetchone():
            self.con.execute("CREATE TABLE _dash(id VARCHAR PRIMARY KEY, name VARCHAR, def VARCHAR, auto BOOLEAN, created TIMESTAMP DEFAULT now())")
            self.save_dash(None, "File permissions", PERMISSIONS, True)
        # staging tables left behind by an interrupted import
        for (t,) in self.con.execute("SELECT table_name FROM duckdb_tables() WHERE table_name LIKE 'stage\\_%' ESCAPE '\\'").fetchall():
            self.con.execute(f"DROP TABLE {qi(t)}")
        self.lock = threading.RLock()
        self.undo_stack = {}
        self.jobs = {}

    def cur(self):
        return self.con.cursor()

    # ------------------------------------------------------------ tables
    def tables(self):
        c = self.cur()
        out = []
        for i, n, k, s, cfg, notes in c.execute("SELECT id,name,kind,source,config,notes FROM _meta ORDER BY created").fetchall():
            out.append({"id": i, "name": n, "kind": k, "source": s, "config": json.loads(cfg) if cfg else None,
                        "notes": json.loads(notes or "[]"), "rows": c.execute(f"SELECT count(*) FROM {qi(i)}").fetchone()[0],
                        "columns": self.columns(i, c)})
        return out

    def table(self, tid):
        t = next((t for t in self.tables() if t["id"] == tid), None)
        if not t:
            raise UserError("That table no longer exists.")
        return t

    def columns(self, tid, c=None):
        if not re.fullmatch(r"t_[0-9a-f]{12}", tid or ""):
            raise UserError("Unknown table.")
        rows = (c or self.cur()).execute("SELECT column_name,data_type FROM duckdb_columns() WHERE table_name=? AND database_name=current_database() ORDER BY column_index", [tid]).fetchall()
        if not rows:
            raise UserError("That table no longer exists.")
        return [{"name": n, "type": t, "kind": "number" if is_num(t) else "date" if is_time(t) else "text"} for n, t in rows if n != "_rid"]

    def ctype(self, tid, col):
        for c in self.columns(tid):
            if c["name"] == col:
                return c["type"]
        raise UserError(f'There is no column called "{col}".')

    def new_id(self):
        return "t_" + uuid.uuid4().hex[:12]

    def register(self, c, tid, name, kind, source=None, config=None, notes=()):
        names = {r[0].lower() for r in c.execute("SELECT name FROM _meta").fetchall()}
        base, k = name, 2
        while name.lower() in names:
            name, k = f"{base} ({k})", k + 1
        c.execute("INSERT INTO _meta(id,name,kind,source,config,notes) VALUES (?,?,?,?,?,?)",
                  [tid, name, kind, source, json.dumps(config) if config else None, json.dumps(list(notes))])
        return tid

    def rename_table(self, tid, name):
        if not name.strip():
            raise UserError("Give the table a name.")
        self.cur().execute("UPDATE _meta SET name=? WHERE id=?", [name.strip(), tid])

    def drop_table(self, tid):
        self.columns(tid)
        with self.lock:
            c = self.cur()
            c.execute(f"DROP TABLE {qi(tid)}")
            c.execute("DELETE FROM _meta WHERE id=?", [tid])
            c.execute("CHECKPOINT")
            self.undo_stack.pop(tid, None)

    # ------------------------------------------------------------ opening files
    def _csv_encoding(self, path):
        with open(path, "rb") as f:
            head = f.read(4_000_000)
        if head[:2] == b"\x1f\x8b":
            return "utf-8"
        if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return "utf-16"
        try:
            codecs.getincrementaldecoder("utf-8")().decode(head)
            return "utf-8"
        except UnicodeDecodeError:
            return "CP1252"

    def _csv_from(self, path, enc, tolerant=False):
        o = "header=false,all_varchar=true,sample_size=50000,max_line_size=20000000"
        if enc != "utf-8":
            o += f",encoding={ql(enc)}"
        if tolerant:
            o += ",ignore_errors=true,null_padding=true,strict_mode=false,store_rejects=true"
        return f"read_csv({ql(path)},{o})"

    def _legacy_to_csv(self, path, sheet):
        """.xls / .xlsb / .ods go through calamine, one row at a time, to a temporary CSV."""
        import python_calamine as pc
        wb = pc.CalamineWorkbook.from_path(path)
        out = tempfile.NamedTemporaryFile("w", suffix=".csv", dir=self.dir / "tmp", delete=False, newline="", encoding="utf-8")
        with out:
            w = csv.writer(out)
            for r in wb.get_sheet_by_name(sheet).iter_rows():
                w.writerow([int(v) if isinstance(v, float) and v.is_integer() and abs(v) < 1e15 else
                            v.isoformat(" ") if isinstance(v, dt.datetime) else v for v in r])
        return out.name

    def _kind(self, path):
        p = Path(path)
        if not p.is_file():
            raise UserError(f"I can't find a file at {path}")
        try:
            open(p, "rb").close()
        except PermissionError:
            raise UserError(f"This computer doesn't let BigSheet read the file. It may be open in another program, or BigSheet may not be allowed to use the folder {p.parent}. Close the other program, or move the file to another folder.")
        ext = p.suffix.lower()
        if ext == ".gz":
            ext = Path(p.stem).suffix.lower()
        if ext in (".xlsx", ".xlsm"):
            return "xlsx"
        if ext in (".xls", ".xlsb", ".ods"):
            return "legacy"
        if ext == ".parquet":
            return "parquet"
        if ext in (".csv", ".tsv", ".txt", ".tab", ".dat"):
            return "csv"
        raise UserError(f"{ext or 'This file type'} isn't supported. Use xlsx, xlsm, xls, xlsb, ods, csv, tsv, txt or parquet.")

    def _xlsx_from(self, path, sheet, width, first=1, last=None):
        rng = f",range='A{first}:{col_letter(width)}{last}'" if last else ""
        return f"read_xlsx({ql(path)},sheet={ql(sheet)},all_varchar=true,stop_at_empty=false,header=false{rng})"

    def preview(self, path, sheet=None):
        path = os.path.expanduser(path.strip().strip("'\""))
        kind = self._kind(path)
        c = self.cur()
        sheets = []
        if kind == "xlsx":
            infos, _ = xlsx_sheets(path)
            if not infos:
                raise UserError("There are no worksheets in this workbook.")
            sheets = [s["name"] for s in infos]
            if not sheet:  # start on the first sheet that has anything in it
                sheet = next((s["name"] for s in infos if xlsx_scan(path, s["part"], 200)[1]), None)
                if not sheet:
                    raise UserError(f"{Path(path).name} has no data: {'its only sheet is' if len(infos) == 1 else f'all {len(infos)} sheets are'} empty.")
            part = next((s["part"] for s in infos if s["name"] == sheet), None)
            if not part:
                raise UserError(f'There is no sheet called "{sheet}".')
            width, seen = xlsx_scan(path, part, 200)
            # Take one small batch and stop. A 20-row range would still read the sheet to its end.
            reader = c.sql(f"SELECT * FROM {self._xlsx_from(path, sheet, width, 1, EXCEL_MAX_ROWS)}").to_arrow_reader(20)
            rows = [tuple(r.values()) for r in reader.read_next_batch().to_pylist()][:20] if seen else []
            reader.close()
        elif kind == "legacy":
            import python_calamine as pc
            wb = pc.CalamineWorkbook.from_path(path)
            sheets = wb.sheet_names
            sheet = sheet or sheets[0]
            rows = [[None if v == "" else str(v) for v in r] for r in wb.get_sheet_by_name(sheet).to_python(nrows=20)]
        elif kind == "csv":
            enc = self._csv_encoding(path)
            try:
                rows = c.execute(f"SELECT * FROM {self._csv_from(path, enc)} LIMIT 20").fetchall()
            except duckdb.Error:
                rows = c.execute(f"SELECT * FROM {self._csv_from(path, enc, True)} LIMIT 20").fetchall()
        else:
            r = c.execute(f"SELECT * FROM read_parquet({ql(path)}) LIMIT 20")
            names = [d[0] for d in r.description]
            rows = [names] + [[None if v is None else str(v) for v in x] for x in r.fetchall()]
        while rows and all(v in (None, "") for v in rows[-1]):
            rows.pop()
        return {"path": path, "kind": kind, "size": os.path.getsize(path), "sheets": sheets, "sheet": sheet,
                "rows": [list(r) for r in rows], "header": 1 if kind == "parquet" else guess_header(rows)}

    # ------------------------------------------------------------ jobs
    def start(self, fn, *a, **k):
        jid = uuid.uuid4().hex
        job = self.jobs[jid] = {"stage": "Starting", "done": False, "error": None, "result": None, "t0": time.time(), "cur": self.cur(), "cancel": False}

        def run():
            try:
                job["result"] = fn(job, *a, **k)
            except Exception as e:
                job["error"] = "Cancelled." if job["cancel"] else friendly(e)
            finally:
                job["secs"] = round(time.time() - job["t0"], 1)
                job["done"] = True
        threading.Thread(target=run, daemon=True).start()
        return jid

    def cancel(self, jid):
        j = self.jobs[jid]
        j["cancel"] = True
        j["cur"].interrupt()

    # ------------------------------------------------------------ import
    def import_file(self, job, path, sheet=None, header=1, name=None):
        kind, c, notes, tmpcsv = self._kind(path), job["cur"], [], None
        stage, tid = "stage_" + uuid.uuid4().hex[:12], self.new_id()
        name = name or (Path(path).name.split(".")[0] + (f" – {sheet}" if sheet and len(self.preview_sheets(path, kind)) > 1 else ""))
        try:
            if kind == "parquet":
                job["stage"] = "Reading file"
                src = f"read_parquet({ql(path)})"
                cols = c.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()
                names = dedupe([x[0] for x in cols])
                sel = ",".join(f"{qi(o[0])} AS {qi(n)}" for o, n in zip(cols, names))
                c.execute(f"CREATE TABLE {qi(tid)} AS SELECT row_number() OVER () AS _rid,{sel} FROM {src}")
                self.register(c, tid, name, "data", path)
                return tid
            votes, d1904 = {}, False
            job["stage"] = "Reading file"
            if kind == "legacy":
                tmpcsv = self._legacy_to_csv(path, sheet)
            if kind == "xlsx":
                infos, d1904 = xlsx_sheets(path)
                part = next(s["part"] for s in infos if s["name"] == sheet)
                width, votes = xlsx_scan(path, part)
                auto = self._xlsx_from(path, sheet, width)
                # Without a range the reader takes its width from the first row, so only use that when it is wide enough.
                if len(c.execute(f"DESCRIBE SELECT * FROM {auto}").fetchall()) >= width:
                    src = auto
                else:
                    src = self._xlsx_from(path, sheet, width, 1, 20_000_000 if os.path.getsize(path) > 20_000_000 else 1_048_576)
                self._stage(job, stage, src, int(header))
            else:
                p = tmpcsv or path
                enc = "utf-8" if tmpcsv else self._csv_encoding(p)
                try:
                    self._stage(job, stage, self._csv_from(p, enc), int(header))
                except duckdb.InterruptException:
                    raise
                except UserError:
                    raise
                except Exception as e:  # reading errors surface through Arrow as well as DuckDB
                    if job["cancel"]:
                        raise
                    if enc == "utf-8" and re.search(r"utf-?8|unicode", str(e), re.I):
                        enc = "CP1252"
                    job["stage"] = "Reading file (repairing uneven rows)"
                    self._stage(job, stage, self._csv_from(p, enc, True), int(header))
                    bad = c.execute("SELECT count(DISTINCT line), min(line) FROM reject_errors").fetchone()
                    if bad[0]:
                        notes.append(f"{bad[0]:,} damaged lines could not be read and were left out (first one: line {bad[1]:,}).")
            if job["cancel"]:
                raise UserError("Cancelled.")
            self._finish(c, job, stage, tid, header, votes, d1904, notes, kind)
            self.register(c, tid, name, "data", path, None, notes)
            return tid
        except BaseException:
            c.execute(f"DROP TABLE IF EXISTS {qi(tid)}")
            raise
        finally:
            c.execute(f"DROP TABLE IF EXISTS {qi(stage)}")
            c.execute("CHECKPOINT")
            if tmpcsv:
                os.unlink(tmpcsv)

    def preview_sheets(self, path, kind):
        if kind == "xlsx":
            return xlsx_sheets(path)[0]
        if kind == "legacy":
            import python_calamine as pc
            return pc.CalamineWorkbook.from_path(path).sheet_names
        return []

    def _stage(self, job, stage, src, header):
        """Stream the source in batches so the first rows can be looked at while the rest arrives."""
        c, w = job["cur"], self.cur()
        n = len(c.execute(f"DESCRIBE SELECT * FROM {src}").fetchall())
        al = ",".join(f"c{i}" for i in range(1, n + 1))
        w.execute(f"CREATE OR REPLACE TABLE {qi(stage)}(_n BIGINT,{','.join(f'c{i} VARCHAR' for i in range(1, n + 1))})")
        job.update(loaded=0, table=stage, header=header, width=n)
        for batch in c.sql(f"SELECT row_number() OVER () AS _n,* FROM {src} AS s({al})").to_arrow_reader(200_000):
            if job["cancel"]:
                raise UserError("Cancelled.")
            w.register("batch", batch)
            w.execute(f"INSERT INTO {qi(stage)} SELECT * FROM batch")
            w.unregister("batch")
            job["loaded"] += batch.num_rows

    def peek(self, jid, start, n):
        """Raw rows of a file that is still being loaded."""
        j = self.jobs[jid]
        if j["done"] or not j.get("loaded"):
            return None
        c, h, start = self.cur(), j["header"], int(start)
        try:
            head = c.execute(f"SELECT * EXCLUDE(_n) FROM {qi(j['table'])} WHERE _n={h}").fetchone() if h else None
            rows = c.execute(f"SELECT * FROM {qi(j['table'])} WHERE _n>{h + start} AND _n<={h + start + min(int(n), 1000)} ORDER BY _n").fetchall()
        except duckdb.Error:  # the load finished between two requests
            return None
        return {"columns": dedupe(head or [None] * j["width"]), "count": max(0, j["loaded"] - h), "rows": [[r[0] - h, *r[1:]] for r in rows]}

    def _finish(self, c, job, stage, tid, header, votes, d1904, notes, kind):
        cols = [r[0] for r in c.execute(f"DESCRIBE {qi(stage)}").fetchall()][1:]
        head = c.execute(f"SELECT * EXCLUDE(_n) FROM {qi(stage)} WHERE _n={int(header)}").fetchone() if header else None
        body = f"(SELECT * FROM {qi(stage)} WHERE _n>{int(header)})"
        # columns with neither a heading nor any value are padding
        used = c.execute(f"SELECT {','.join(f'count(nullif(trim({x}),{ql('')}))' for x in cols)} FROM {body}").fetchone()
        keep = [i for i, x in enumerate(cols) if used[i] or (head and (head[i] or "").strip())]
        if not keep:
            raise UserError("There is no data below the header row.")
        names = dict(zip(keep, dedupe([(head[i] if head else None) or f"Column {i + 1}" for i in keep])))
        job["stage"] = "Detecting column types"
        V = {i: f"nullif(trim({cols[i]}),'')" for i in keep}
        good = {i: f"({V[i]} NOT IN {XL_ERRORS})" for i in keep}

        def tally(rel, which):
            sel, keys = [], []
            for i, ks in which.items():
                ch = checks(V[i])
                for k in ks:
                    sel.append(f"count(*) FILTER ({good[i]} AND {ch[k]})")
                    keys.append((i, k))
            if not sel:
                return {}
            return dict(zip(keys, c.execute(f"SELECT {','.join(sel)} FROM {rel}").fetchone()))

        def totals(rel):
            r = c.execute(f"SELECT {','.join(f'count(*) FILTER ({good[i]})' for i in keep)} FROM {rel}").fetchone()
            return dict(zip(keep, r))
        sample = f"(SELECT * FROM {qi(stage)} WHERE _n>{int(header)} LIMIT 20000)"
        sn, st = totals(sample), tally(sample, {i: list(checks("x")) for i in keep})
        # A check that fails in the sample fails overall, so the full pass only runs the survivors.
        survive = {i: [k for k in checks("x") if st[i, k] == sn[i] or (k == "num" and st[i, k] > sn[i] * 0.5)] for i in keep}
        n, full_t = totals(body), tally(body, survive)
        exprs = {}
        for i in keep:
            v, total = V[i], n[i]
            ok = {k for k in survive[i] if full_t.get((i, k)) == total}
            vote = votes.get(i + 1, {})
            nums = f"CASE WHEN {good[i]} THEN {v} END"
            serial = f"(try_cast({v} AS DOUBLE){'+1462' if d1904 else ''})"
            to_ts = f"(TIMESTAMP '1899-12-30'+to_seconds(CAST(round({serial}*86400) AS BIGINT)))"
            datey = vote.get("date", 0) > vote.get("num", 0)
            errs = used[i] - total
            typed = True
            if total == 0:
                e, typed = v, False
            elif vote.get("bool") and not vote.get("num") and not datey and "int" in ok:
                e = f"CASE {nums} WHEN '1' THEN true WHEN '0' THEN false END"
            elif datey and "num" in ok:
                whole, small = c.execute(f"SELECT bool_and({serial}=floor({serial})), bool_and({serial}<1) FROM {body} WHERE {good[i]}").fetchone()
                e = f"CASE WHEN {good[i]} THEN CAST({to_ts} AS {'DATE' if whole else 'TIME' if small else 'TIMESTAMP'}) END"
            elif "int" in ok or ("intx" in ok and kind == "xlsx"):
                e = f"CAST(split_part({nums},'.',1) AS BIGINT)"
            elif "num" in ok:
                e = f"CAST({nums} AS DOUBLE)"
            elif "date" in ok:
                e = f"CAST({nums} AS DATE)"
            elif "ts" in ok:
                e = f"CAST({nums} AS TIMESTAMP)"
            elif "bool" in ok:
                e = f"CAST(lower({nums}) AS BOOLEAN)"
            elif "dmy" in ok or "mdy" in ok:
                f = _fmts(DMY if "dmy" in ok else MDY)
                if {"dmy", "mdy"} <= ok:
                    notes.append(f'"{names[i]}": dates like 03/04/2024 were read as day/month/year.')
                whole = c.execute(f"SELECT bool_and(length({v})<=10) FROM {body} WHERE {good[i]}").fetchone()[0]
                e = f"CAST(strptime({nums},{f}) AS {'DATE' if whole else 'TIMESTAMP'})"
            elif "comma" in ok or "thou" in ok:
                dec, us = c.execute(f"SELECT bool_or(regexp_matches({v},',([0-9]{{1,2}}|[0-9]{{4,}})$') OR regexp_matches({v},'{SP}')), bool_or(regexp_matches({v},',.*[,.]')) FROM {body}").fetchone()
                if "comma" in ok and (dec or "thou" not in ok):
                    e = f"CAST(replace(regexp_replace({nums},'[.]|{SP}','','g'),',','.') AS DOUBLE)"
                elif "thou" in ok and us:
                    e = f"CAST(replace({nums},',','') AS DOUBLE)"
                else:
                    e, typed = v, False
                    if c.execute(f"SELECT bool_or(contains({v},',')) FROM {body}").fetchone()[0]:
                        notes.append(f'"{names[i]}" was kept as text: values like 1,234 could mean 1.234 or 1234. Use "Change type" on the column to convert it.')
                    else:
                        notes.append(f'"{names[i]}" was kept as text because its numbers are too long to store without losing digits.')
            else:
                e, typed = v, False
                near = full_t.get((i, "num"), 0)
                if near > total * 0.5:
                    ex = c.execute(f"SELECT any_value({v}) FROM {body} WHERE {good[i]} AND NOT {checks(v)['num']}").fetchone()[0]
                    notes.append(f'"{names[i]}" was kept as text: {total - near:,} of {total:,} values are not plain numbers, for example "{str(ex)[:40]}".')
                if datey:
                    e = f"CASE WHEN {checks(v)['num']} THEN replace(strftime({to_ts},'%Y-%m-%d %H:%M:%S'),' 00:00:00','') ELSE {v} END"
            if not typed:
                e = e if e != v else f"nullif({cols[i]},'')"
            elif errs:
                notes.append(f'"{names[i]}": {errs:,} Excel error cells (such as #N/A) became blank.')
            exprs[i] = f"{e} AS {qi(names[i])}"
        job["stage"] = "Saving table"
        nonblank = f"coalesce({','.join(V[i] for i in keep)}) IS NOT NULL"
        c.execute(f"CREATE TABLE {qi(tid)} AS SELECT row_number() OVER () AS _rid,{','.join(exprs[i] for i in keep)} FROM {body} WHERE {nonblank}")
        got = c.execute(f"SELECT count(*) FROM {qi(tid)}").fetchone()[0]
        # Trailing padding is not worth reporting; blank rows inside the data are.
        inner = c.execute(f"SELECT coalesce(max(_n),0)-{int(header)} FROM {body} WHERE {nonblank}").fetchone()[0] - got
        if inner:
            notes.append(f"{inner:,} completely blank rows were skipped.")

    # ------------------------------------------------------------ filters and views
    def where(self, tid, filters=None, search=None):
        cols = {c["name"]: c for c in self.columns(tid)}
        out = []
        for f in filters or []:
            if f["col"] not in cols:
                raise UserError(f'The filter uses "{f["col"]}", which is no longer in this table.')
            t, k, q, op = cols[f["col"]]["type"], cols[f["col"]]["kind"], qi(f["col"]), f["op"]
            txt = f"CAST({q} AS VARCHAR)"

            def val(x):
                x = str(x if x is not None else "").strip()
                if k == "text" and t == "VARCHAR":
                    return ql(x)
                y = x.replace(" ", "").replace(",", ".") if k == "number" else x
                r = None
                try:
                    r = self.cur().execute(f"SELECT try_cast({ql(y)} AS {'DOUBLE' if k == 'number' and not re.fullmatch('-?[0-9]+', y) else t})").fetchone()[0]
                except duckdb.Error:
                    pass
                if r is None:
                    raise UserError(f'"{x}" is not a valid {"number" if k == "number" else "date (use 2024-12-31)" if k == "date" else "value"} for "{f["col"]}".')
                return f"CAST({ql(y)} AS {'DOUBLE' if k == 'number' and not re.fullmatch('-?[0-9]+', y) else t})"
            v = f.get("value")
            if op in ("contains", "notcontains", "starts"):
                p = str(v or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                e = f"{txt} ILIKE {ql(('' if op == 'starts' else '%') + p + '%')} ESCAPE '\\'"
                out.append(f"NOT coalesce({e},false)" if op == "notcontains" else e)
            elif op in ("eq", "ne"):
                e = f"lower({q})=lower({val(v)})" if t == "VARCHAR" else f"{q}={val(v)}"
                out.append(e if op == "eq" else f"NOT coalesce({e},false)")
            elif op in ("gt", "ge", "lt", "le"):
                out.append(f"{q}{dict(gt='>', ge='>=', lt='<', le='<=')[op]}{val(v)}")
            elif op == "between":
                out.append(f"{q} BETWEEN {val(v)} AND {val(f.get('value2'))}")
            elif op == "blank":
                out.append(f"({q} IS NULL OR {txt}='')")
            elif op == "notblank":
                out.append(f"({q} IS NOT NULL AND {txt}<>'')")
            elif op == "in":
                vs = v or []
                parts = [f"{txt} IN ({','.join(ql(x) for x in vs if x is not None)})"] if any(x is not None for x in vs) else []
                if None in vs:
                    parts.append(f"{q} IS NULL")
                out.append("(" + " OR ".join(parts or ["false"]) + ")")
            else:
                raise UserError("Unknown filter.")
        if search:
            p = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            out.append("(" + " OR ".join(f"CAST({qi(c)} AS VARCHAR) ILIKE {ql('%' + p + '%')} ESCAPE '\\'" for c in cols) + ")")
        return (" WHERE " + " AND ".join(out)) if out else ""

    def make_view(self, tid, filters=None, search=None, sort=None, old=None):
        c = self.cur()
        if old and re.fullmatch(r"v_[0-9a-f]{12}", old):
            c.execute(f"DROP TABLE IF EXISTS mem.{old}")
        w = self.where(tid, filters, search)
        if not w and not sort:
            return {"view": None, "count": c.execute(f"SELECT count(*) FROM {qi(tid)}").fetchone()[0]}
        for s in sort or []:
            self.ctype(tid, s["col"])
        order = ",".join([f"{qi(s['col'])} {'DESC' if s.get('desc') else 'ASC'} NULLS LAST" for s in sort or []] + ["_rid"])
        vid = "v_" + uuid.uuid4().hex[:12]
        c.execute(f"CREATE TABLE mem.{vid} AS SELECT row_number() OVER () AS _pos,_rid FROM (SELECT _rid FROM {qi(tid)}{w} ORDER BY {order})")
        return {"view": vid, "count": c.execute(f"SELECT count(*) FROM mem.{vid}").fetchone()[0]}

    def rows(self, tid, view, start, n):
        c, n, start = self.cur(), min(int(n), 1000), int(start)
        cols = ",".join(qi(x["name"]) for x in self.columns(tid))
        if view:
            if not re.fullmatch(r"v_[0-9a-f]{12}", view):
                raise UserError("Unknown view.")
            ids = [r[0] for r in c.execute(f"SELECT _rid FROM mem.{view} WHERE _pos>{start} AND _pos<={start + n} ORDER BY _pos").fetchall()]
            if not ids:
                return []
            got = {r[0]: r for r in c.execute(f"SELECT _rid,{cols} FROM {qi(tid)} WHERE _rid IN ({','.join(map(str, ids))})").fetchall()}
            data = [got[i] for i in ids if i in got]
        else:
            data = c.execute(f"SELECT _rid,{cols} FROM {qi(tid)} WHERE _rid>{start} AND _rid<={start + n} ORDER BY _rid").fetchall()
        return [[jv(v) for v in r] for r in data]

    def summary(self, tid, col, filters=None, search=None):
        t, q, w = self.ctype(tid, col), qi(col), self.where(tid, filters, search)
        c = self.cur()
        num = is_num(t)
        r = c.execute(f"SELECT count(*),count({q}),approx_count_distinct({q}),min({q}),max({q}),{f'sum({q}),avg({q}),median({q})' if num else 'NULL,NULL,NULL'} FROM {qi(tid)}{w}").fetchone()
        top = c.execute(f"SELECT CAST({q} AS VARCHAR),count(*) n FROM {qi(tid)}{w} GROUP BY ALL ORDER BY n DESC,1 LIMIT 100").fetchall()
        return dict(zip(["rows", "filled", "distinct", "min", "max", "sum", "avg", "median"], map(jv, r)), top=[list(x) for x in top])

    # ------------------------------------------------------------ editing
    def edit(self, tid, rid, col, value, _undo=False):
        t, c = self.ctype(tid, col), self.cur()
        with self.lock:
            old = c.execute(f"SELECT CAST({qi(col)} AS VARCHAR) FROM {qi(tid)} WHERE _rid=?", [rid]).fetchone()
            if not old:
                raise UserError("That row no longer exists.")
            if value in (None, ""):
                new = None
            else:
                v = value.strip().replace(" ", "").replace(",", ".") if is_num(t) else value
                ok = c.execute(f"SELECT try_cast(? AS {t}), try_cast(? AS DOUBLE)", [v, v if is_num(t) else None]).fetchone()
                if ok[0] is None:
                    raise UserError(f'"{value}" doesn\'t fit this column. Change the column type to text first if you need it.')
                if t == "BIGINT" and ok[1] != int(ok[1]):
                    raise UserError(f'"{col}" holds whole numbers. Change its type to decimal number to enter {value}.')
                new = v
            c.execute(f"UPDATE {qi(tid)} SET {qi(col)}=CAST(? AS {t}) WHERE _rid=?", [new, rid])
            if not _undo:
                self.undo_stack.setdefault(tid, []).append((rid, col, old[0]))
            return jv(c.execute(f"SELECT {qi(col)} FROM {qi(tid)} WHERE _rid=?", [rid]).fetchone()[0])

    def undo(self, tid):
        st = self.undo_stack.get(tid)
        if not st:
            raise UserError("Nothing to undo.")
        rid, col, old = st[-1]
        self.edit(tid, rid, col, old, True)
        st.pop()
        return {"rid": rid, "col": col}

    def _rebuild(self, tid, select):
        with self.lock:
            c, tmp = self.cur(), "stage_" + uuid.uuid4().hex[:12]
            try:
                c.execute(f"CREATE TABLE {tmp} AS SELECT {select} FROM {qi(tid)} ORDER BY _rid")
                c.execute("BEGIN")
                c.execute(f"DROP TABLE {qi(tid)}")
                c.execute(f"ALTER TABLE {tmp} RENAME TO {qi(tid)}")
                c.execute("COMMIT")
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except duckdb.Error:
                    pass
                c.execute(f"DROP TABLE IF EXISTS {tmp}")
                raise
            self.undo_stack.pop(tid, None)

    def formula(self, tid, text):
        """Turn  [Price] * [Qty]  into SQL. Text inside quotes is left alone."""
        names = {c["name"].lower(): c["name"] for c in self.columns(tid)}
        text = text.strip().lstrip("=").strip()
        if not text:
            raise UserError("Write a formula, for example [Price] * [Quantity]")
        if ";" in re.sub(r"'(?:[^']|'')*'", "", text) or "--" in text or "/*" in text:
            raise UserError("Formulas use commas between arguments, and cannot contain ; or comments.")

        def rep(m):
            if m.group(0)[0] == "'":
                return m.group(0)
            n = names.get(m.group(1).strip().lower())
            if not n:
                raise UserError(f'There is no column called "{m.group(1)}".')
            return qi(n)
        return "(" + re.sub(r"'(?:[^']|'')*'|\[([^\]]+)\]", rep, text) + "\n)"

    def add_column(self, tid, name, text, test=False):
        e, c = self.formula(tid, text), self.cur()
        try:
            r = c.execute(f"SELECT {e} FROM (SELECT * FROM {qi(tid)} ORDER BY _rid LIMIT 5)").fetchall()
        except duckdb.Error as ex:
            raise UserError("The formula doesn't work: " + str(ex).split("\n")[0].split("Error: ")[-1])
        if test:
            return [jv(x[0]) for x in r]
        name = name.strip().replace("[", "(").replace("]", ")")
        if not name or name.lower() in {x["name"].lower() for x in self.columns(tid)} | {"_rid", "_pos"}:
            raise UserError("Give the new column a name that isn't already used.")
        ty = c.execute(f"SELECT typeof({e}) FROM {qi(tid)} LIMIT 1").fetchone()
        ty = ty[0] if ty else ""
        if ty.startswith("DECIMAL") or ty in ("HUGEINT", "FLOAT"):
            e = f"CAST({e} AS DOUBLE)"
        self._rebuild(tid, f"*,{e} AS {qi(name)}")
        self._remember(tid, {"do": "formula", "name": name, "formula": text})

    # ------------------------------------------------------------ dashboards
    def _remember(self, tid, step):
        """Keep how a column was made, so a dashboard can make it again in the next file."""
        c = self.cur()
        kind, cfg = c.execute("SELECT kind,config FROM _meta WHERE id=?", [tid]).fetchone()
        if kind == "data":
            cfg = json.loads(cfg) if cfg else {}
            cfg.setdefault("steps", []).append(step)
            c.execute("UPDATE _meta SET config=? WHERE id=?", [json.dumps(cfg), tid])

    def save_dash(self, did, name, d, auto):
        c, name = self.con.cursor(), (name or "").strip()
        if not name:
            raise UserError("Give the dashboard a name.")
        if c.execute("SELECT 1 FROM _dash WHERE lower(name)=lower(?) AND id IS DISTINCT FROM ?", [name, did]).fetchone() or name.lower() == "overview":
            raise UserError("There is already a dashboard with that name.")
        body = json.dumps({"steps": d.get("steps") or [], "cards": d["cards"]})
        if did:
            c.execute("UPDATE _dash SET name=?,def=?,auto=? WHERE id=?", [name, body, bool(auto), did])
        else:
            did = "d_" + uuid.uuid4().hex[:12]
            c.execute("INSERT INTO _dash(id,name,def,auto) VALUES (?,?,?,?)", [did, name, body, bool(auto)])
        return did

    def drop_dash(self, did):
        self.cur().execute("DELETE FROM _dash WHERE id=?", [did])

    def dashes(self, tid):
        """Every saved dashboard, and what this table lacks for each of them."""
        have, out = {c["name"] for c in self.columns(tid)}, []
        for i, n, d, a in self.cur().execute("SELECT id,name,def,auto FROM _dash ORDER BY created").fetchall():
            d, need = json.loads(d), None
            need, cols, adds = card_columns(d["cards"]), set(have), []
            if not need <= cols:
                for s in d["steps"]:
                    r = step_result(cols, s)
                    if r is not None:
                        adds += sorted(r - cols)
                        cols = r
            out.append({"id": i, "name": n, "auto": a, **d, "missing": sorted(need - cols), "adds": adds})
        return out

    def prepare(self, tid, did):
        """Run the steps a dashboard needs, only when columns are missing."""
        d = next((x for x in self.dashes(tid) if x["id"] == did), None)
        if not d:
            raise UserError("That dashboard no longer exists.")
        if d["missing"]:
            raise UserError(f"This table has no column called {', '.join(d['missing'])}.")
        if not d["adds"]:
            return
        for s in d["steps"]:
            cols = {c["name"] for c in self.columns(tid)}
            if step_result(cols, s) in (None, cols):
                continue
            if s["do"] == "split":
                self.split_column(tid, s["col"], s["config"])
            elif s["do"] == "rename":
                self.rename_column(tid, s["col"], s["to"])
            else:
                self.add_column(tid, s["name"], s["formula"])

    def overview(self, tid):
        """A dashboard chosen from the columns themselves, for any table."""
        cols = self.columns(tid)
        n, *d = self.cur().execute(f"SELECT count(*),{','.join(f'approx_count_distinct({qi(c['name'])})' for c in cols)} FROM {qi(tid)}").fetchone()
        uniq = {c["name"]: x for c, x in zip(cols, d)}
        idlike = lambda s: re.search(r"(^|[\W_])(id|no|nr|zip|year|code)([\W_]|$)", s, re.I)
        nums = [c["name"] for c in cols if c["kind"] == "number" and not idlike(c["name"]) and uniq[c["name"]] > 1][:2]
        cats = [c["name"] for c in cols if c["kind"] == "text" and 2 <= uniq[c["name"]] <= max(30, min(n * 0.05, 5000))]
        cats.sort(key=lambda x: uniq[x] > 30)
        cards = [{"kind": "number", "title": "Rows", "y": {"agg": "count"}}]
        cards += [{"kind": "number", "title": f"Sum of {x}", "y": {"agg": "sum", "col": x}} for x in nums]
        cards += [{"kind": "number", "title": f"Unique {x}", "y": {"agg": "distinct", "col": x}} for x in [c["name"] for c in cols if c["kind"] == "text"][:3 - len(nums)]]
        cards += [{"kind": "chart", "title": f"Rows by {c['name']} (month)", "type": "line", "x": {"col": c["name"], "bucket": "month"}, "y": {"agg": "count"}} for c in cols if c["kind"] == "date"][:1]
        cards += [{"kind": "chart", "title": f"Rows by {x}", "type": "bar", "x": {"col": x}, "y": {"agg": "count"}} for x in cats[:4]]
        cards += [{"kind": "chart", "title": f"Distribution of {x}", "type": "histogram", "x": {"col": x}, "y": {"agg": "count"}} for x in nums]
        return {"id": None, "name": "Overview", "steps": [], "cards": cards}

    def number(self, tid, card):
        e, _ = self.agg(tid, card["y"])
        return jv(self.cur().execute(f"SELECT {e} FROM {qi(tid)}{self.where(tid, card.get('filters'), card.get('search'))}").fetchone()[0])

    def split_column(self, tid, col, cfg, test=False):
        """New text columns cut out of an existing one. The original column is kept."""
        self.ctype(tid, col)
        v, c = f"CAST({qi(col)} AS VARCHAR)", self.cur()
        name = (cfg.get("name") or "").strip().replace("[", "(").replace("]", ")")
        if cfg.get("mode") == "every":
            d, n = cfg.get("sep") or "", int(cfg.get("parts") or 2)
            if not d:
                raise UserError("Fill in the character to split at, for example /")
            if not 2 <= n <= 20:
                raise UserError("Choose between 2 and 20 columns.")
            exprs = [f"nullif(split_part({v},{ql(d)},{i}),'')" for i in range(1, n)]
            exprs.append(f"nullif(array_to_string(string_split({v},{ql(d)})[{n}:],{ql(d)}),'')")  # nothing is cut off
            names = [f"{name} {i}" for i in range(1, n + 1)]
        else:
            a, b = cfg.get("after") or "", cfg.get("before") or ""
            if not a and not b:
                raise UserError("Fill in at least one of the two boxes.")
            s = f"CASE WHEN contains({v},{ql(a)}) THEN substr({v},strpos({v},{ql(a)})+length({ql(a)})) END" if a else v
            e = f"CASE WHEN contains({s},{ql(b)}) THEN substr({s},1,strpos({s},{ql(b)})-1) ELSE {s} END" if b else s
            exprs, names = [f"nullif(trim({e}),'')"], [name]
        if test:
            top = c.execute(f"SELECT {','.join(exprs)},count(*) n FROM {qi(tid)} GROUP BY ALL ORDER BY n DESC,1 LIMIT 50").fetchall()
            total, blank = c.execute(f"SELECT count(*),count(*) FILTER ({exprs[0]} IS NULL) FROM {qi(tid)}").fetchone()
            return {"top": [[jv(x) for x in r] for r in top], "rows": total, "blank": blank}
        used = {x["name"].lower() for x in self.columns(tid)} | {"_rid", "_pos"}
        if not name or any(n.lower() in used for n in names):
            raise UserError("Give the new column a name that isn't already used.")
        self._rebuild(tid, "*," + ",".join(f"{e} AS {qi(n)}" for e, n in zip(exprs, names)))
        self._remember(tid, {"do": "split", "col": col, "config": {**cfg, "name": name}})
        return {"names": names}

    def change_type(self, tid, col, to, force=False):
        q, t = qi(col), self.ctype(tid, col)
        v = f"nullif(trim(CAST({q} AS VARCHAR)),'')"
        date = f"coalesce(try_cast({v} AS TIMESTAMP),try_strptime({v},{_fmts(DMY)}),try_strptime({v},['%Y/%m/%d','%Y%m%d']))"
        e = {"text": f"CAST({q} AS VARCHAR)",
             "decimal": f"try_cast({q} AS DOUBLE)" if is_num(t) else any_number(v),
             "whole": f"try_cast(round({f'CAST({q} AS DOUBLE)' if is_num(t) else any_number(v)}) AS BIGINT)",
             "date": f"CAST({date} AS DATE)", "datetime": date,
             "exceldate": f"CAST(TIMESTAMP '1899-12-30'+to_seconds(CAST(round(try_cast({v} AS DOUBLE)*86400) AS BIGINT)) AS DATE)"}.get(to)
        if not e:
            raise UserError("Unknown type.")
        if t == "BIGINT" and to == "whole":
            return {"ok": True}
        lost, ex = self.cur().execute(f"SELECT count(*),any_value({v}) FROM {qi(tid)} WHERE {v} IS NOT NULL AND {e} IS NULL").fetchone()
        if lost and not force:
            return {"ok": False, "lost": lost, "example": ex}
        self._rebuild(tid, f"* REPLACE({e} AS {q})")
        return {"ok": True}

    def rename_column(self, tid, col, new):
        self.ctype(tid, col)
        new = new.strip().replace("[", "(").replace("]", ")")
        if not new or new.lower() in {x["name"].lower() for x in self.columns(tid) if x["name"] != col} | {"_rid", "_pos"}:
            raise UserError("That column name is empty or already used.")
        with self.lock:
            self.cur().execute(f"ALTER TABLE {qi(tid)} RENAME COLUMN {qi(col)} TO {qi(new)}")
            self.undo_stack.pop(tid, None)
            self._remember(tid, {"do": "rename", "col": col, "to": new})

    def drop_column(self, tid, col):
        self.ctype(tid, col)
        if len(self.columns(tid)) == 1:
            raise UserError("A table needs at least one column.")
        with self.lock:
            self.cur().execute(f"ALTER TABLE {qi(tid)} DROP COLUMN {qi(col)}")
            self.undo_stack.pop(tid, None)

    # ------------------------------------------------------------ grouping
    def dim(self, tid, d):
        t, q, b = self.ctype(tid, d["col"]), qi(d["col"]), d.get("bucket")
        if b and is_time(t):
            f = {"year": f"CAST(year({q}) AS BIGINT)", "quarter": f"year({q})||'-Q'||quarter({q})", "month": f"strftime({q},'%Y-%m')",
                 "week": f"strftime({q},'%G-W%V')", "day": f"CAST({q} AS DATE)", "weekday": f"isodow({q})||' '||dayname({q})"}
            if b not in f:
                raise UserError("Unknown date grouping.")
            return f[b], f"{d['col']} ({b})"
        return q, d["col"]

    AGG = {"sum": "Sum of", "avg": "Average of", "min": "Smallest", "max": "Largest", "median": "Median of", "count": "Count of", "distinct": "Unique"}

    def agg(self, tid, v):
        a, col = v["agg"], v.get("col")
        if a == "count" and not col:
            return "count(*)", "Count"
        t, q = self.ctype(tid, col), qi(col)
        if a not in self.AGG:
            raise UserError("Unknown calculation.")
        if a in ("sum", "avg", "median") and not is_num(t):
            raise UserError(f'"{col}" is not a number column, so it can\'t be {dict(sum="summed", avg="averaged", median="used for a median")[a]}.')
        e = {"distinct": f"count(DISTINCT {q})", "sum": f"sum({q})"}.get(a, f"{a}({q})")
        return e, f"{self.AGG[a]} {col}"

    def group(self, tid, cfg, replace=None):
        w = self.where(tid, cfg.get("filters"), cfg.get("search"))
        dims = [self.dim(tid, d) for d in cfg.get("rows") or []]
        vals = [self.agg(tid, v) for v in cfg.get("values") or []] or [("count(*)", "Count")]
        if not dims:
            raise UserError("Choose at least one column to group by.")
        c, sel, names = self.cur(), [], []
        T = {"HUGEINT": "BIGINT"}
        if cfg.get("split"):
            se, _ = self.dim(tid, cfg["split"])
            keys = [r[0] for r in c.execute(f"SELECT DISTINCT CAST({se} AS VARCHAR) k FROM {qi(tid)}{w} ORDER BY k NULLS LAST LIMIT 201").fetchall()]
            if len(keys) > 200:
                raise UserError(f'"{cfg["split"]["col"]}" has more than 200 different values, too many to spread across columns. Use it under "Group by" instead.')
            for k in keys:
                for e, n in vals:
                    cond = f"CAST({se} AS VARCHAR) IS NOT DISTINCT FROM {ql(k) if k is not None else 'NULL'}"
                    sel.append(f"{e} FILTER (WHERE {cond})")
                    names.append((k if k is not None else "(blank)") + (f" · {n}" if len(vals) > 1 else ""))
            if len(keys) > 1:
                for e, n in vals:
                    sel.append(e)
                    names.append("All" + (f" · {n}" if len(vals) > 1 else ""))
        else:
            sel, names = [e for e, _ in vals], [n for _, n in vals]
        names = dedupe([n for _, n in dims] + names)
        inner = ",".join(f"{e} AS {qi(n)}" for e, n in zip([e for e, _ in dims] + sel, names))
        gb = ",".join(str(i + 1) for i in range(len(dims)))
        sql = f"SELECT {inner} FROM {qi(tid)}{w} GROUP BY {gb}"
        types = [(r[0], r[1]) for r in c.execute(f"DESCRIBE {sql}").fetchall()]
        cast = ",".join(f"CAST({qi(n)} AS {T.get(t, 'DOUBLE' if t.startswith('DECIMAL') else t)}) AS {qi(n)}" for n, t in types)
        new, order = self.new_id(), ",".join(f"{qi(n)} NULLS LAST" for n in names[:len(dims)])
        c.execute(f"CREATE TABLE {new} AS SELECT row_number() OVER () AS _rid,{cast} FROM (SELECT * FROM ({sql}) ORDER BY {order})")
        if replace and c.execute("SELECT 1 FROM _meta WHERE id=? AND kind='group'", [replace]).fetchone():
            with self.lock:
                c.execute("BEGIN")
                c.execute(f"DROP TABLE {qi(replace)}")
                c.execute(f"ALTER TABLE {new} RENAME TO {qi(replace)}")
                c.execute("UPDATE _meta SET config=? WHERE id=?", [json.dumps(cfg), replace])
                c.execute("COMMIT")
            return replace
        src = self.table(tid)["name"]
        return self.register(c, new, f"{src} by {', '.join(n for _, n in dims)}"[:80], "group", tid, cfg)

    # ------------------------------------------------------------ charts
    def chart(self, tid, cfg):
        w, c, notes = self.where(tid, cfg.get("filters"), cfg.get("search")), self.cur(), []
        T, typ = qi(tid), cfg["type"]
        land = lambda x: (" AND " if w else " WHERE ") + x
        if typ == "histogram":
            q = qi(cfg["x"]["col"])
            if not is_num(self.ctype(tid, cfg["x"]["col"])):
                raise UserError("A histogram needs a number column.")
            fin = land(f"isfinite(CAST({q} AS DOUBLE))")
            lo, hi, n = c.execute(f"SELECT min({q})::DOUBLE,max({q})::DOUBLE,count({q}) FROM {T}{w}{fin}").fetchone()
            if not n:
                raise UserError("There are no numbers to chart.")
            raw = (hi - lo) / 25 or 1
            mag = 10 ** __import__("math").floor(__import__("math").log10(raw))
            step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw * 0.999)
            got = dict(c.execute(f"SELECT CAST(floor({q}/{step!r}) AS BIGINT) b,count(*) FROM {T}{w}{fin} GROUP BY 1").fetchall())
            ks = range(min(got), max(got) + 1)
            f = lambda x: f"{x:,.10g}"
            return {"x": [f"{f(k * step)} – {f((k + 1) * step)}" for k in ks], "series": [{"name": "Rows", "data": [got.get(k, 0) for k in ks]}],
                    "xName": cfg["x"]["col"], "yName": "Rows", "notes": notes, "ordered": True}
        if typ == "scatter":
            x, y = qi(cfg["x"]["col"]), qi((cfg.get("y") or {}).get("col") or "")
            for k in (cfg["x"]["col"], (cfg.get("y") or {}).get("col")):
                if not k or not is_num(self.ctype(tid, k)):
                    raise UserError("A scatter chart needs two number columns.")
            nn = land(f"{x} IS NOT NULL AND {y} IS NOT NULL")
            total = c.execute(f"SELECT count(*) FROM {T}{w}{nn}").fetchone()[0]
            pts = c.execute(f"SELECT * FROM (SELECT {x}::DOUBLE,{y}::DOUBLE FROM {T}{w}{nn}) USING SAMPLE reservoir(3000 ROWS) REPEATABLE(42)").fetchall()
            if total > len(pts):
                notes.append(f"Showing a random sample of {len(pts):,} of {total:,} points.")
            return {"points": [[jv(v) for v in p] for p in pts], "xName": cfg["x"]["col"], "yName": cfg["y"]["col"], "notes": notes}
        xe, xn = self.dim(tid, cfg["x"])
        ye, yn = self.agg(tid, cfg.get("y") or {"agg": "count"})
        xt = c.execute(f"SELECT typeof({xe}) FROM {T} LIMIT 1").fetchone()
        ordered = bool(cfg["x"].get("bucket")) or (xt and (is_num(xt[0]) or is_time(xt[0]))) or typ in ("line", "area")
        total = c.execute(f"SELECT count(DISTINCT coalesce(CAST({xe} AS VARCHAR),'(blank)')) FROM {T}{w}").fetchone()[0]
        lim = 2000 if ordered else 30
        by = "1 NULLS LAST" if ordered else "2 DESC NULLS LAST,1"
        xs = c.execute(f"SELECT {xe},{ye} FROM {T}{w} GROUP BY 1 ORDER BY {by} LIMIT {lim}").fetchall()
        if total > lim:
            notes.append(f"Showing the {'first' if ordered else 'top'} {lim:,} of {total:,} values of {xn}." + (" Group dates by month or year, or filter, to see everything." if ordered else ""))
        cats = [jv(r[0]) for r in xs]
        if not cfg.get("split"):
            return {"x": ["(blank)" if v is None else v for v in cats], "series": [{"name": yn, "data": [jv(r[1]) for r in xs]}], "xName": xn, "yName": yn, "notes": notes, "ordered": ordered}
        se, sn = self.dim(tid, cfg["split"])
        sv = f"coalesce(CAST({se} AS VARCHAR),'(blank)')"
        ranked = [r[0] for r in c.execute(f"SELECT {sv},count(*) FROM {T}{w} GROUP BY 1 ORDER BY 2 DESC,1").fetchall()]
        top = ranked if len(ranked) <= 8 else ranked[:7]
        if len(ranked) > 8:
            notes.append(f"{sn} has {len(ranked):,} values; the 7 with most rows are shown and the rest are combined as Other.")
        case = f"CASE WHEN {sv} IN ({','.join(ql(x) for x in top)}) THEN {sv} ELSE 'Other ' END"
        idx, data = {v: i for i, v in enumerate(cats)}, {}
        for x, s, y in c.execute(f"SELECT {xe},{case},{ye} FROM {T}{w} GROUP BY 1,2").fetchall():
            if jv(x) in idx:
                data.setdefault(s, [None] * len(cats))[idx[jv(x)]] = jv(y)
        return {"x": ["(blank)" if v is None else v for v in cats], "series": [{"name": s.strip() if s == "Other " else s, "data": data[s]} for s in sorted(data, key=lambda s: (s == "Other ", s))],
                "xName": xn, "yName": yn, "splitName": sn, "notes": notes, "ordered": ordered}

    # ------------------------------------------------------------ export and copies
    def _view_sql(self, tid, q):
        order = [f"{qi(tid)}.{qi(s['col'])} {'DESC' if s.get('desc') else 'ASC'} NULLS LAST" for s in q.get("sort") or [] if self.ctype(tid, s["col"])]
        return f"FROM {qi(tid)}{self.where(tid, q.get('filters'), q.get('search'))} ORDER BY {','.join(order + ['_rid'])}"

    def copy_table(self, job, tid, q, name, distinct=False):
        job["stage"], c, new = "Copying", job["cur"], self.new_id()
        cols = ",".join(qi(x["name"]) for x in self.columns(tid))
        if distinct:
            w = self.where(tid, q.get("filters"), q.get("search"))
            body = f"SELECT {cols} FROM (SELECT *,row_number() OVER (PARTITION BY {cols} ORDER BY _rid) AS _pos FROM {qi(tid)}{w}) WHERE _pos=1 ORDER BY _rid"
        else:
            body = f"SELECT {cols} {self._view_sql(tid, q)}"
        c.execute(f"CREATE TABLE {new} AS SELECT row_number() OVER () AS _rid,* FROM ({body})")
        return self.register(c, new, name, "data", None)

    def export(self, job, tid, q, fmt, folder):
        c, t = job["cur"], self.table(tid)
        ext = {"csv": "csv", "csv_semicolon": "csv", "xlsx": "xlsx", "parquet": "parquet"}.get(fmt)
        if not ext:
            raise UserError("Unknown export format.")
        base = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "-", t["name"]).strip(". ") or "export"
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)

        def free(stem):
            p, k = folder / f"{stem}.{ext}", 2
            while p.exists():
                p, k = folder / f"{stem} ({k}).{ext}", k + 1
            return p
        sel = []
        for x in t["columns"]:
            n = qi(x["name"])
            if fmt == "csv_semicolon" and x["type"] == "DOUBLE":
                sel.append(f"replace(CAST({n} AS VARCHAR),'.',',') AS {n}")
            elif fmt == "xlsx" and x["type"] == "BIGINT" and c.execute(f"SELECT coalesce(max(abs({n}::DOUBLE)),0)>=1e15 FROM {qi(tid)}").fetchone()[0]:
                sel.append(f"CAST({n} AS VARCHAR) AS {n}")  # Excel keeps only 15 digits
            else:
                sel.append(n)
        body = f"SELECT {','.join(sel)} {self._view_sql(tid, q)}"
        job["stage"] = "Writing file"
        done = []
        try:
            if fmt == "xlsx":
                total = c.execute(f"SELECT count(*) FROM {qi(tid)}{self.where(tid, q.get('filters'), q.get('search'))}").fetchone()[0]
                per = EXCEL_MAX_ROWS - 1
                parts = max(1, -(-total // per))
                src = body
                if parts > 1:
                    c.execute(f"CREATE OR REPLACE TABLE mem.x_{tid} AS SELECT row_number() OVER () AS _pos,* FROM ({body})")
                for i in range(parts):
                    if parts > 1:
                        job["stage"] = f"Writing Excel file {i + 1} of {parts}"
                        src = f"SELECT * EXCLUDE(_pos) FROM mem.x_{tid} WHERE _pos>{i * per} AND _pos<={(i + 1) * per} ORDER BY _pos"
                    p = free(base + (f" - part {i + 1} of {parts}" if parts > 1 else ""))
                    done.append(p)
                    c.execute(f"COPY ({src}) TO {ql(p)} (FORMAT xlsx, HEADER true)")
            else:
                p = free(base)
                done.append(p)
                o = {"csv": "FORMAT csv, HEADER true", "csv_semicolon": "FORMAT csv, HEADER true, DELIMITER ';'", "parquet": "FORMAT parquet"}[fmt]
                c.execute(f"COPY ({body}) TO {ql(p)} ({o})")
        except BaseException:
            for p in done:
                p.unlink(missing_ok=True)
            raise
        finally:
            c.execute(f"DROP TABLE IF EXISTS mem.x_{tid}")
        return {"files": [str(p) for p in done], "size": sum(p.stat().st_size for p in done)}


def jv(v):
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, int):
        return v if abs(v) < 2 ** 53 else str(v)
    if isinstance(v, float):
        return v if v == v and abs(v) != float("inf") else None if v != v else ("∞" if v > 0 else "-∞")
    if isinstance(v, dt.datetime):
        return v.isoformat(" ").removesuffix("+00:00")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def friendly(e):
    if isinstance(e, UserError):
        return str(e)
    s = str(e).split("\n")[0]
    if "No rows found in xlsx" in s:
        return "This sheet is empty. Choose another sheet or file."
    if "Out of Memory" in s:
        return "This step needed more memory than is available. Filter the data or remove columns, then try again."
    if "No space left" in s:
        return "The disk is full."
    return s or type(e).__name__
