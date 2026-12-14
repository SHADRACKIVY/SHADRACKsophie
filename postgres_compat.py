"""SQLite API shim backed by PostgreSQL for MONTEZ."""
import re
import psycopg
from psycopg.rows import dict_row

AUTO_ID = {"branches","users","products","customers","sales","sale_lines","sale_payments","credit_accounts","credit_payments","purchases","suppliers","purchase_lines","expenses","stock_movements","audit_log","mpesa_stk_requests","pending_payment_batches","pending_payment_allocations","mpesa_transactions","financial_transfers","financial_opening_balances","financial_manual_entries","stock_transfers","cash_paybill_requests","paybill_cash_requests"}

class Row(dict):
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key,int) else super().__getitem__(key)

def _qmark(sql):
    out=[]; quote=None; i=0
    while i<len(sql):
        ch=sql[i]
        if quote:
            if ch == quote:
                out.append(ch)
                if i+1<len(sql) and sql[i+1]==quote:
                    out.append(sql[i+1]); i+=1
                else:
                    quote=None
            elif ch == "%":
                out.append("%%")
            else:
                out.append(ch)
        elif ch in ("'", '"'):
            quote=ch; out.append(ch)
        elif ch == "?":
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
        i+=1
    return "".join(out)

def rewrite(sql):
    raw=sql.strip()
    if raw.upper().rstrip(";").strip()=="BEGIN IMMEDIATE":
        return ("BEGIN",False)
    m=re.match(r"PRAGMA\s+table_info\s*\(\s*(\w+)\s*\)",raw,re.I)
    if m:
        t=m.group(1).replace("'","''")
        return (f"""SELECT c.ordinal_position AS cid,c.column_name AS name,c.data_type AS type,
                       CASE WHEN c.is_nullable='NO' THEN 1 ELSE 0 END AS notnull,
                       c.column_default AS dflt_value,COALESCE(pk.pk_position,0) AS pk
                FROM information_schema.columns c
                LEFT JOIN (
                    SELECT kcu.column_name,kcu.ordinal_position AS pk_position
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_catalog=kcu.constraint_catalog
                     AND tc.constraint_schema=kcu.constraint_schema
                     AND tc.constraint_name=kcu.constraint_name
                     AND tc.table_name=kcu.table_name
                    WHERE tc.constraint_type='PRIMARY KEY'
                      AND tc.table_schema='public' AND tc.table_name='{t}'
                ) pk ON pk.column_name=c.column_name
                WHERE c.table_schema='public' AND c.table_name='{t}'
                ORDER BY c.ordinal_position""",False)
    if re.match(r"PRAGMA\s+integrity_check",raw,re.I):
        return ("SELECT 'ok' AS integrity_check",False)
    if re.match(r"PRAGMA\b",raw,re.I):
        return ("SELECT 1 AS pragma_ignored",False)
    if "sqlite_master" in raw.lower():
        m=re.search(r"\bname\s*=\s*'([^']+)'",raw,re.I)
        where=f" AND table_name='{m.group(1)}'" if m else ""
        return ("SELECT table_name AS name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'"+where,False)

    raw=re.sub(r"\bname\s+TEXT\s+NOT\s+NULL\s+COLLATE\s+NOCASE\s+UNIQUE","name CITEXT NOT NULL UNIQUE",raw,flags=re.I)
    raw=re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b","BIGSERIAL PRIMARY KEY",raw,flags=re.I)
    raw=re.sub(r"\bREAL\b","DOUBLE PRECISION",raw,flags=re.I)

    ignore=bool(re.search(r"INSERT\s+OR\s+IGNORE\s+INTO",raw,re.I))
    raw=re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO","INSERT INTO",raw,flags=re.I)
    if re.search(r"INSERT\s+OR\s+REPLACE\s+INTO",raw,re.I):
        m=re.search(r"INSERT\s+OR\s+REPLACE\s+INTO\s+(\w+)\s*\(([^)]+)\)",raw,re.I)
        raw=re.sub(r"INSERT\s+OR\s+REPLACE\s+INTO","INSERT INTO",raw,flags=re.I)
        if m:
            cols=[c.strip() for c in m.group(2).split(",")]
            key="id" if "id" in cols else cols[0]
            vals=[c for c in cols if c.lower()!=key.lower()]
            if vals:
                raw=raw.rstrip(";")+" ON CONFLICT ("+key+") DO UPDATE SET "+", ".join(c+"=EXCLUDED."+c for c in vals)
            else:
                raw=raw.rstrip(";")+" ON CONFLICT ("+key+") DO NOTHING"

    # SQLite's date('now', ...) uses the application's Kenya-local business day.
    raw=re.sub(r"date\s*\(\s*'now'\s*,\s*'-13 day'\s*,\s*'localtime'\s*\)", "TO_CHAR((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Nairobi')::date - INTERVAL '13 days','YYYY-MM-DD')", raw, flags=re.I)
    raw=re.sub(r"date\s*\(\s*'now'\s*,\s*'localtime'\s*\)", "(CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Nairobi')::date", raw, flags=re.I)
    raw=re.sub(r"date\s*\(\s*\?\s*,\s*'\+1 month'\s*\)", "TO_CHAR(CAST(? AS DATE) + INTERVAL '1 month','YYYY-MM-DD')", raw, flags=re.I)
    raw=re.sub(r"printf\(\s*'%0(\d+)d'\s*,\s*([^)]+)\)", r"LPAD(CAST(\2 AS TEXT),\1,'0')", raw, flags=re.I)

    raw=re.sub(r"GROUP_CONCAT\(\s*DISTINCT\s+([^)]+?)\s*\)", r"STRING_AGG(DISTINCT CAST(\1 AS TEXT), ',')", raw, flags=re.I)
    def _group_concat(match):
        expr=match.group(1).strip()
        separator=match.group(2).strip()
        expr=re.sub(r"\b(sl|pl)\.qty\b", r"CAST(\1.qty AS TEXT)", expr, flags=re.I)
        return "STRING_AGG(CAST("+expr+" AS TEXT), "+separator+")"
    raw=re.sub(r"GROUP_CONCAT\(\s*(?!DISTINCT\b)([^,]+?)\s*,\s*([^)]+?)\s*\)", _group_concat, raw, flags=re.I)

    raw=re.sub(r"\bdate\s*\(\s*([\w.]+)\s*\)",r"CAST(\1 AS DATE)",raw,flags=re.I)
    raw=re.sub(r"CAST\(([^()]+) AS DATE\)\s+day\b",r'CAST(\1 AS DATE) AS "day"',raw,flags=re.I)
    raw=re.sub(r"\bMAX\s*\(\s*([^(),]+),\s*([^()]+)\)",r"GREATEST(\1,\2)",raw,flags=re.I)
    raw=re.sub(r"([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*\?\s+COLLATE\s+NOCASE",r"LOWER(\1)=LOWER(?)",raw,flags=re.I)
    raw=re.sub(r"([A-Za-z_][A-Za-z0-9_.]*)\s+COLLATE\s+NOCASE",r"LOWER(\1)",raw,flags=re.I)
    raw=re.sub(r"\bCOLLATE\s+NOCASE\b","",raw,flags=re.I)
    raw=re.sub(r"\bLIKE\b","ILIKE",raw,flags=re.I)
    raw=re.sub(r'"([A-Z][A-Z0-9_ -]*)"',r"'\1'",raw)

    m=re.match(r"INSERT\s+INTO\s+(\w+)",raw,re.I)
    ret=bool(m and m.group(1).lower() in AUTO_ID and "RETURNING" not in raw.upper())
    if ignore and "ON CONFLICT" not in raw.upper():
        raw=raw.rstrip(";")+" ON CONFLICT DO NOTHING"
    if ret:
        raw=raw.rstrip(";")+" RETURNING id"
    return _qmark(raw),ret

def split_sql(s):
    # Schema DDL contains no procedural bodies; semicolon splitting is safe here.
    return [x.strip() for x in s.split(";") if x.strip()]

class Cursor:
    def __init__(self,c,lastrowid=None): self.c=c; self.lastrowid=lastrowid
    def fetchone(self):
        r=self.c.fetchone(); return Row(r) if r is not None else None
    def fetchall(self): return [Row(r) for r in self.c.fetchall()]
    def __iter__(self):
        for r in self.c: yield Row(r)
    def __getattr__(self,n): return getattr(self.c,n)

class Connection:
    def __init__(self,url): self.c=psycopg.connect(url,row_factory=dict_row)
    def execute(self,sql,params=None):
        s,ret=rewrite(sql); cur=self.c.execute(s,params or ()); lid=None
        if ret:
            rows=cur.fetchall()
            if rows: lid=rows[-1].get("id")
        return Cursor(cur,lid)
    def executescript(self,script):
        statements=split_sql(script); delayed=[]; ordered=[]
        for s in statements:
            if re.search(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+branch_mpesa_settings\b",s,re.I): delayed.append(s)
            else:
                ordered.append(s)
                if re.search(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+users\b",s,re.I):
                    ordered.extend(delayed); delayed=[]
        ordered.extend(delayed)
        for s in ordered: self.execute(s)
        return self
    def __getattr__(self,n): return getattr(self.c,n)

def connect(url): return Connection(url)
