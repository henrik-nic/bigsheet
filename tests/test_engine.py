"""Run: .venv/bin/python tests/test_engine.py   (small, awkward files; takes a few seconds)"""
import datetime as d, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
import duckdb, openpyxl
from engine import Engine, UserError

tmp = Path(tempfile.mkdtemp())
eng = Engine(tmp / "data")
fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print("ok  " if ok else "FAIL", name, "" if ok else f"\n     got  {got}\n     want {want}")


def wait(j):
    while not eng.jobs[j]["done"]:
        time.sleep(.02)
    j = eng.jobs[j]
    if j["error"]:
        raise UserError(j["error"])
    return j["result"]


def load(p, header=None):
    pv = eng.preview(str(p))
    return eng.table(wait(eng.start(eng.import_file, pv["path"], pv["sheet"], pv["header"] if header is None else header)))


def types(t): return {c["name"]: c["type"] for c in t["columns"]}
def data(t): return [r[1:] for r in eng.rows(t["id"], None, 0, 1000)]
def text(name, s, enc="utf-8"): p = tmp / name; p.write_bytes(s.encode(enc)); return p


def fails_with(name, fn):
    try:
        fn(); check(name, "no error", "a clear error")
    except UserError as e:
        check(f"{name}: {e}", True, True)


# Excel: title row, blank row in the middle, dates, booleans, leading zeros, errors, mixed, big ids
wb = openpyxl.Workbook(); w = wb.active
w.append(["Sales report"]); w.append([])
w.append(["id", "when", "mixed", "flag", "zip", "amt", "ts", "err", "id"])
w.append([1, d.date(2024, 1, 31), 5, True, "00123", 1.5, d.datetime(2024, 1, 31, 13, 45, 10), 7, "1234567890123456789012"])
w.append([2, None, "abc", False, "01234", 0.1, None, "#N/A", "2234567890123456789012"]); w.append([])
w.append([4, d.date(2025, 2, 1), "x", None, "99999", -3, d.datetime(2025, 1, 1), 9, "3"])
w["H5"].data_type = "e"; wb.save(tmp / "a.xlsx")
t = load(tmp / "a.xlsx")
check("xlsx types", types(t), {"id": "BIGINT", "when": "DATE", "mixed": "VARCHAR", "flag": "BOOLEAN", "zip": "VARCHAR", "amt": "DOUBLE", "ts": "TIMESTAMP", "err": "BIGINT", "id (2)": "VARCHAR"})
check("xlsx rows", data(t), [[1, "2024-01-31", "5", True, "00123", 1.5, "2024-01-31 13:45:10", 7, "1234567890123456789012"], [2, None, "abc", False, "01234", 0.1, None, None, "2234567890123456789012"], [4, "2025-02-01", "x", None, "99999", -3.0, "2025-01-01 00:00:00", 9, "3"]])
print("     notes:", t["notes"])

t = load(text("sv.csv", "Namn;Belopp;Datum;Antal\nÅsa;1 234,50;31.12.2024;3\nÖrjan;-7,5;01.02.2025;4\n", "cp1252"))
check("Swedish CSV", (types(t), data(t)), ({"Namn": "VARCHAR", "Belopp": "DOUBLE", "Datum": "DATE", "Antal": "BIGINT"}, [["Åsa", 1234.5, "2024-12-31", 3], ["Örjan", -7.5, "2025-02-01", 4]]))
t = load(text("us.csv", 'a,b,c\n"1,234.50",12/31/2024,"1,234"\n"2,000,000",01/02/2025,"5,678"\n'))
check("US CSV", (types(t), data(t)), ({"a": "DOUBLE", "b": "DATE", "c": "VARCHAR"}, [[1234.5, "2024-12-31", "1,234"], [2000000.0, "2025-01-02", "5,678"]]))
check("ambiguous number explained", any('"c"' in n for n in t["notes"]), True)
t = load(text("bad.csv", "a,b,c\n" + "".join(f"{i},x{i},{i}\n" for i in range(50)) + "50,short\n51,x51,51\n"))
check("uneven row kept or reported", t["rows"] == 52 or any("left out" in n for n in t["notes"]), True)
late = text("late.csv", "a,b\n" + "1,2\n" * 30000 + "oops,2\n" + "1,2\n" * 10)
t = load(late); check("late text value keeps column as text", (types(t)["a"], t["rows"]), ("VARCHAR", 30011))
t = load(text("nohead.csv", "1,2\n3,4\n")); check("no header", (list(types(t)), t["rows"]), (["Column 1", "Column 2"], 2))
fails_with("missing file", lambda: eng.preview("/nope.csv"))
(tmp / "fake.xlsx").write_text("not excel"); fails_with("not really xlsx", lambda: eng.preview(str(tmp / "fake.xlsx")))

# empty sheets
wb = openpyxl.Workbook(); wb.active.title = "Empty"; w = wb.create_sheet("Data"); w.append(["a", "b"]); w.append([1, 2]); wb.save(tmp / "e.xlsx")
p = eng.preview(str(tmp / "e.xlsx")); check("skips empty first sheet", (p["sheet"], p["rows"]), ("Data", [["a", "b"], ["1", "2"]]))
check("empty sheet previews as empty", eng.preview(str(tmp / "e.xlsx"), "Empty")["rows"], [])
fails_with("importing an empty sheet", lambda: wait(eng.start(eng.import_file, str(tmp / "e.xlsx"), "Empty", 0)))
openpyxl.Workbook().save(tmp / "e2.xlsx"); fails_with("whole file empty", lambda: eng.preview(str(tmp / "e2.xlsx")))

# filters, sorting, grouping, editing
t = load(text("s.csv", "Region,Day,Qty,Price\nNorth,2024-01-05,2,1.5\nsouth,2024-01-20,3,2\nNorth,2024-02-01,,4\n,2024-02-02,5,10\n100%,2024-02-03,1,1\n")); i = t["id"]
def n(*f, s=None): return eng.make_view(i, list(f), s)["count"]
check("filters", [n({"col": "Region", "op": "eq", "value": "NORTH"}), n({"col": "Region", "op": "ne", "value": "North"}), n({"col": "Region", "op": "contains", "value": "%"}), n({"col": "Region", "op": "blank"}), n({"col": "Qty", "op": "ge", "value": "2,5"}), n({"col": "Day", "op": "between", "value": "2024-01-20", "value2": "2024-02-01"}), n({"col": "Region", "op": "in", "value": ["south", None]}), n(s="ort"), n({"col": "Region", "op": "eq", "value": "x' OR 1=1 --"})], [2, 3, 1, 1, 2, 2, 2, 2, 0])
fails_with("bad filter value", lambda: n({"col": "Qty", "op": "gt", "value": "abc"}))
v = eng.make_view(i, sort=[{"col": "Qty", "desc": True}])["view"]
check("sort, blanks last", [r[3] for r in eng.rows(i, v, 0, 10)], [5, 3, 2, 1, None])
g = eng.table(eng.group(i, {"rows": [{"col": "Day", "bucket": "month"}], "values": [{"agg": "sum", "col": "Qty"}, {"agg": "count"}]}))
check("group by month", data(g), [["2024-01", 5, 2], ["2024-02", 6, 3]])
g2 = eng.group(i, {"rows": [{"col": "Day", "bucket": "month"}], "values": [{"agg": "sum", "col": "Qty"}], "split": {"col": "Region"}}, g["id"])
check("spread across, same tab", (g2 == g["id"], [c["name"] for c in eng.columns(g2)], data(eng.table(g2))), (True, ["Day (month)", "100%", "North", "south", "(blank)", "All"], [["2024-01", None, 2, 3, None, 5], ["2024-02", 1, None, None, 5, 6]]))
fails_with("sum of text", lambda: eng.group(i, {"rows": [{"col": "Day"}], "values": [{"agg": "sum", "col": "Region"}]}))
eng.edit(i, 1, "Qty", "9"); check("edit", data(eng.table(i))[0][2], 9); eng.undo(i); check("undo", data(eng.table(i))[0][2], 2)
fails_with("edit wrong type", lambda: eng.edit(i, 1, "Qty", "abc")); fails_with("edit decimal in whole column", lambda: eng.edit(i, 1, "Qty", "1.5"))
eng.add_column(i, "Total", "=[Qty] * [Price]"); check("formula", [r[4] for r in data(eng.table(i))], [3.0, 6.0, None, 50.0, 1.0])
eng.add_column(i, "Size", "if([Qty] > 2, 'big [x]', 'small')"); check("formula with text", [r[5] for r in data(eng.table(i))][:2], ["small", "big [x]"])
fails_with("bad formula", lambda: eng.add_column(i, "z", "[Nope]+1")); fails_with("two statements", lambda: eng.add_column(i, "z", "1); DROP TABLE x; --"))
check("lossy type change asks", eng.change_type(i, "Region", "decimal"), {"ok": False, "lost": 4, "example": "North"})
eng.rename_column(i, "Total", "Sum"); eng.drop_column(i, "Size"); check("rename and drop", list(types(eng.table(i))), ["Region", "Day", "Qty", "Price", "Sum"])
ch = eng.chart(i, {"type": "bar", "x": {"col": "Region"}, "y": {"agg": "sum", "col": "Price"}}); check("chart", (ch["x"], ch["series"][0]["data"]), (["(blank)", "North", "south", "100%"], [10.0, 5.5, 2.0, 1.0]))
check("histogram counts all", sum(eng.chart(i, {"type": "histogram", "x": {"col": "Price"}})["series"][0]["data"]), 5)
for f in ("csv", "csv_semicolon", "xlsx", "parquet"):
    r = wait(eng.start(eng.export, i, {"filters": [{"col": "Qty", "op": "notblank"}], "sort": [{"col": "Price", "desc": True}]}, f, tmp / "out"))
    b = load(r["files"][0]); check(f"export {f} reads back", [x[3] for x in data(b)], [10, 2, 1.5, 1])
sp = load(text("sp.csv", "src\nSMB-x.TEAM_Research/a/b.txt\nSMB-x.TEAM_Försäljning/TEAM_c/d.txt\nSMB-x.TEAM_Rot\nother/x\n"))["id"]
eng.split_column(sp, "src", {"after": "TEAM_", "before": "/", "name": "Share"}); check("split between", [r[1] for r in data(eng.table(sp))], ["Research", "Försäljning", "Rot", None])
eng.split_column(sp, "src", {"mode": "every", "sep": "/", "parts": 2, "name": "P"}); check("split at every, rest kept", [r[2:] for r in data(eng.table(sp))][1], ["SMB-x.TEAM_Försäljning", "TEAM_c/d.txt"])
fails_with("split name taken", lambda: eng.split_column(sp, "src", {"after": "TEAM_", "name": "share"}))
# dashboards: made on one file, reused on the next
a = load(text("d1.csv", "Path,Amt\nX_One/a,5\nX_Two/b,7\n"))["id"]
eng.split_column(a, "Path", {"after": "X_", "before": "/", "name": "Part"}); eng.rename_column(a, "Part", "Area"); eng.add_column(a, "Dbl", "[Amt]*2")
steps = eng.table(a)["config"]["steps"]; check("steps remembered", [s["do"] for s in steps], ["split", "rename", "formula"])
did = eng.save_dash(None, "Mine", {"steps": steps, "cards": [{"kind": "chart", "type": "bar", "title": "t", "x": {"col": "Area"}, "y": {"agg": "sum", "col": "Dbl"}}]}, True)
b2 = load(text("d2.csv", "Path,Amt\nX_Three/a,1\nX_Three/b,2\n"))["id"]
m = next(d for d in eng.dashes(b2) if d["id"] == did); check("fits the next file", (m["missing"], m["adds"]), ([], ["Part", "Area", "Dbl"]))
eng.prepare(b2, did); check("prepared columns", data(eng.table(b2)), [["X_Three/a", 1, "Three", 2], ["X_Three/b", 2, "Three", 4]])
eng.prepare(b2, did); check("preparing twice changes nothing", [c["name"] for c in eng.columns(b2)], ["Path", "Amt", "Area", "Dbl"])
o = load(text("d3.csv", "Other\n1\n2\n"))["id"]; check("does not fit another file", next(d for d in eng.dashes(o) if d["id"] == did)["missing"], ["Area", "Dbl"])
fails_with("prepare on wrong file", lambda: eng.prepare(o, did)); fails_with("same dashboard name", lambda: eng.save_dash(None, "mine", {"cards": []}, True))
check("starter dashboard present", [d["name"] for d in eng.dashes(o)], ["File permissions", "Mine"])
check("number card with filter", eng.number(b2, {"y": {"agg": "sum", "col": "Amt"}, "filters": [{"col": "Amt", "op": "gt", "value": "1"}]}), 2)
for x in (a, o, i):
    for card in eng.overview(x)["cards"]: eng.number(x, card) if card["kind"] == "number" else eng.chart(x, card)
check("overview works on any table", True, True)
dup = load(text("dup.csv", "a,b\n1,x\n1,x\n2,x\n")); check("remove duplicates", eng.table(wait(eng.start(eng.copy_table, dup["id"], {}, "u", True)))["rows"], 2)
print("\n" + ("ALL PASSED" if not fails else f"{fails} FAILED")); sys.exit(bool(fails))
