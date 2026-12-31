import hashlib

orders = "FACT_ORDER_LINES"
ships = "FACT_SHIPMENTS"


def insert(table, start, size):
    # Deterministic fixture, with repeated products and nullable inputs.
    attrs = (
        "IF(i%29=0,NULL,i), IF(i%31=0,NULL,CAST(hash(i+7)%90000 AS BIGINT)-2000), "
        "CAST(1+hash(i+77)%10 AS INTEGER), 's'||(hash(i+21)%5), "
        "'c'||(hash(i+45)%4), 'k'||(hash(i+81)%10), 'p'||(hash(i+81)%100)"
        if table == orders
        else "IF(i%53=0,NULL,i), IF(i%77=0,NULL,hash(i+5)%10<8)"
    )
    return (
        f"INSERT INTO lake.gold.{table} SELECT DATE '2025-01-01'+(hash(i+2)%365)::INT,"
        f"'r'||(hash(i+12)%8), {attrs} FROM range({start},{start + size}) t(i)"
    )


def digest(c, sql):
    q = c.execute(sql)
    fields = [(d[0], str(d[1])) for d in q.description]
    rows = q.fetchall()
    # The capture has no partial result sets on this bounded fixture.
    if len(rows) >= int(sql.split(" LIMIT ")[-1]):
        raise RuntimeError("Unsafe truncated output")
    if " ORDER BY " not in sql:
        rows.sort(key=repr)
    return hashlib.sha256(repr((fields, rows)).encode()).hexdigest()


def setup(c, n):
    c.execute("CREATE SCHEMA lake.gold")
    c.execute("CREATE SCHEMA gold")
    c.execute("""CREATE TABLE lake.gold.fact_order_lines(order_date DATE, region VARCHAR,
        line_id BIGINT, revenue_cents BIGINT, units INTEGER, segment VARCHAR,
        channel VARCHAR, category VARCHAR, product VARCHAR)""")
    c.execute("""CREATE TABLE lake.gold.fact_shipments(order_date DATE, region VARCHAR,
        shipment_id BIGINT, on_time BOOLEAN)""")
    for t, scale in ((orders, 1), (ships, 4)):
        c.execute(insert(t, 0, n // scale))
        c.execute(f"CREATE VIEW gold.{t} AS SELECT * FROM lake.gold.{t}")
