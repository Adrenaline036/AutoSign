import json

from .contracts import RESULTS, iso, keys, number, require


def row_view(row):
    return dict(id=row["id"], account_id=row["account_id"], label=row["label"],
                plugin_id=row["plugin_id"], site=row["site"], at=iso(row["finished"]),
                count=row["attempt"], status=row["status"], summary=RESULTS[row["status"]],
                trigger=row["trigger"], ms=row["ms"])


def history(db, query):
    filters = ("plugin_id", "account_id", "status")
    keys(query, (), (*filters, "page", "page_size"))
    try:
        page = number(int(query.get("page", "1")), 1, 100000000)
        size = number(int(query.get("page_size", "8")), 1, 100)
    except ValueError:
        require(False)
    require(not query.get("status") or query["status"] in RESULTS)
    where = "finished IS NOT NULL"
    values = []
    for key in filters:
        if query.get(key):
            where += f" AND {key}=?"
            values.append(query[key])
    total = db.execute(f"SELECT COUNT(*) FROM runs WHERE {where}", values).fetchone()[0]
    rows = db.execute(f"""SELECT * FROM runs WHERE {where}
                           ORDER BY finished DESC,seq DESC LIMIT ? OFFSET ?""",
                      (*values, size, (page-1)*size))
    return dict(total=total, items=[row_view(row) for row in rows])


def detail(db, key):
    row = db.execute("SELECT * FROM runs WHERE id=? AND finished IS NOT NULL", (key,)).fetchone()
    require(row, "MISSING", 404)
    attempts = db.execute("SELECT * FROM attempts WHERE run_id=? ORDER BY ordinal", (key,))
    return dict(row_view(row), receipt=row["receipt"], forums=json.loads(row["forums"]),
                attempts=[dict(summary=r["summary"], stages=json.loads(r["stages"]))
                          for r in attempts])


def retention(db, data):
    keys(data, ("days", "limit"))
    days = number(data["days"], 1, 3650)
    limit = number(data["limit"], 1, 10000)
    db.execute("UPDATE settings SET days=?,max_items=? WHERE id=1", (days, limit))
    return dict(days=days, limit=limit)


def cleanup(db, now):
    days, limit = db.execute("SELECT days,max_items FROM settings").fetchone()
    db.execute("""DELETE FROM runs WHERE seq IN (
        SELECT seq FROM (
          SELECT seq,finished,row_number() OVER (
             PARTITION BY account_id ORDER BY finished DESC,seq DESC
          ) AS position FROM runs WHERE finished IS NOT NULL
        ) WHERE finished < ? OR position > ?
    )""", (now-days*86400, limit))
    db.execute("DELETE FROM notices WHERE created<? AND state IN ('done','unknown','failed')",
               (now-90*86400,))
    db.execute("DELETE FROM summaries WHERE cutoff<? AND state!='waiting'", (now-90*86400,))
