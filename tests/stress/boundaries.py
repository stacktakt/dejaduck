"""Expanded-path guards. Compare stock-mode execution in this instance with cold and repeated calls."""
from common import *
import threading, time
results=[]
def got(c,sql,params=None):
    with recording() as log:
        q=c.execute(sql,params) if params is not None else c.execute(sql)
        schema=[(d[0],str(d[1])) for d in q.description]
        values=q.fetchall()
        es=events(log)
    if 'ORDER BY' not in sql.upper():values.sort(key=repr)
    return (schema,values),es
def check(c,label,q,want='exact_hit',params=None,scope='session'):
    c.execute("SET stacktakt_optimizer_scope='off'")
    ref,es=got(c,q,params)
    assert not es
    c.execute("SET stacktakt_optimizer_scope='"+scope+"'")
    first,a=got(c,q,params)
    again,b=got(c,q,params)
    assert ref==first==again,(label,ref[1][:3],first[1][:3],again[1][:3])
    if want=='none':assert not a and not b,(label,a,b)
    elif want=='skip':assert not any(x.endswith('hit') for x in a+b),(label,a,b)
    else:assert want in b,(label,a,b)
    results.append(dict(name=label,sql=q,expected=want,stock=digest(ref),first=digest(first),repeat=digest(again),events=[a,b],rows=len(ref[1])))
    print(label,a,b,flush=True)
    return a,b
with lake(threads=4,memory="512MB") as c:
    c.execute("""CREATE TABLE sales.events AS SELECT i AS id,(i%3)::INTEGER AS grp,IF(i%13=0,NULL,i%37) AS amt,i%2=0 AS flag FROM range(300000) t(i);
        CREATE TABLE sales.dimension AS SELECT i AS id, 'x'||i AS label FROM range(3) t(i);
        CREATE TABLE sales.huge AS SELECT repeat('a',540000) AS v;
        CREATE TABLE sales.empty AS SELECT * FROM sales.events WHERE false;
        CREATE TABLE sales.nulls AS SELECT NULL::INTEGER AS amount;
        CREATE VIEW sales.v AS SELECT * FROM sales.events WHERE flag;
        CREATE TABLE main.localonly AS SELECT 1 AS amt""")
    tables='lake.sales.events,lake.sales.dimension,lake.sales.huge,lake.sales.empty,lake.sales.nulls'
    enable(c,'shared',tables=tables)
    join="SELECT d.label,COUNT(DISTINCT e.amt) AS buyers FROM sales.events e JOIN sales.dimension d ON e.grp=d.id GROUP BY 1 ORDER BY 1"
    check(c,'join',join)
    c.execute("SET stacktakt_optimizer_tables='lake.sales.events'")
    check(c,'join_unapproved',join,'none')
    enable(c,'shared',tables=tables)
    c.execute("UPDATE sales.dimension SET label='fresh' WHERE id=1")
    a,_=check(c,'dimension_write',join)
    assert 'exact_hit' not in a
    c.execute("BEGIN;DELETE FROM sales.events WHERE grp=0")
    check(c,'local_write',join,'none')
    c.execute("ROLLBACK")
    check(c,'rollback',join)
    check(c,'session_time','SELECT current_date, MAX(amt) FROM sales.events','none')
    check(c,'view','SELECT MAX(amt) FROM sales.v','none')
    check(c,'parameter','SELECT COUNT(DISTINCT amt) FROM sales.events WHERE id<?','none',[20])
    check(c,'parameter_changed','SELECT COUNT(DISTINCT amt) FROM sales.events WHERE id<?','none',[200])
    check(c,'prepared_limit','SELECT grp,MAX(amt) FROM sales.events GROUP BY 1 LIMIT 1','none')
    check(c,'group_filtered','SELECT grp,COUNT(*) AS n FROM sales.events WHERE grp=1 GROUP BY 1 ORDER BY 1')
    a,_=check(c,'group_filtered_changed','SELECT grp,COUNT(*) AS n FROM sales.events WHERE grp=2 GROUP BY 1 ORDER BY 1')
    assert 'hit' in a
    check(c,'all_null','SELECT MAX(amount) FROM sales.nulls')
    check(c,'empty','SELECT grp,COUNT(DISTINCT amt) FROM sales.events WHERE id<0 GROUP BY 1 ORDER BY 1', 'exact_hit')
    check(c,'empty_aggregate','SELECT MAX(amt) FROM sales.empty')
    check(c,'too_wide','SELECT MAX(v) FROM sales.huge','skip')
    check(c,'too_many','SELECT id%1001 AS k,MAX(amt) FROM sales.events GROUP BY 1 ORDER BY 1','skip')
    check(c,'window','SELECT grp,MAX(amt),row_number() OVER (ORDER BY grp) AS k FROM sales.events GROUP BY 1 ORDER BY 1','none')
    check(c,'limit','SELECT grp,MAX(amt) FROM sales.events GROUP BY 1 ORDER BY 2 DESC,1 LIMIT 2')
    check(c,'cte','WITH t AS (SELECT grp, MAX(amt) AS x FROM sales.events GROUP BY 1) SELECT MIN(x) FROM t')
    check(c,'comments','/* widget */ SELECT MAX(amt) FROM sales.events;')
    check(c,'mixed_division','SELECT MAX(amt) / 5 FROM sales.events')
    c.execute("SET integer_division=true")
    check(c,'division_setting','SELECT MAX(amt) / 5 FROM sales.events')
    c.execute("RESET integer_division")
    check(c,'prepared_shadow','SELECT MAX(amt) FROM sales.events')
    c.execute("CREATE TEMP MACRO max(x) AS system.main.max(x)+1")
    check(c,'shadowed','SELECT MAX(amt) FROM sales.events','none')
    c.execute("DROP MACRO max")
    check(c,'unshadowed','SELECT MAX(amt) FROM sales.events')
    c.execute("SET memory_limit='80MB'")
    check(c,'small_memory','SELECT MAX(amt) FROM sales.events','none')
    c.execute("SET memory_limit='512MB'")
    for kind,q in [('volatile','SELECT MAX(amt),random() FROM sales.events'),('unstable','SELECT MAX(amt),current_timestamp FROM sales.events')]:
        a,es1=got(c,q);b,es2=got(c,q)
        assert a!=b and not es1 and not es2,(kind,es1,es2)
        results.append(dict(name=kind,sql=q,events=[es1,es2],changed=True))
    c.execute("CREATE TABLE sales.dense AS SELECT i AS k FROM range(2000000) t(i)")
    enable(c,'shared',tables='lake.sales.dense')
    q="SELECT COUNT(DISTINCT k % 49999) FROM sales.dense"
    cancels=0
    for r in range(4):
        sql=q+' /* run '+str(r)+' */'
        event=threading.Timer(.035,c.interrupt)
        event.start()
        try:c.execute(sql).fetchall()
        except duckdb.InterruptException:cancels+=1
        finally:event.cancel();event.join()
        x,_=check(c,'retry'+str(r),sql)
        if cancels==r+1:assert 'exact_hit' not in x
    assert cancels>0
report("boundaries",dict(cases=results,cancellations=cancels))
