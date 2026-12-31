-- Run with DuckDB 2.0.1 and DuckLake in an empty working directory.
LOAD ducklake;
ATTACH 'ducklake:adhoc.db' AS lake (DATA_PATH 'data/', METADATA_CATALOG 'm', DATA_INLINING_ROW_LIMIT 0);
USE lake;
SET threads=2;
CREATE SCHEMA sales;
        CREATE TABLE sales.events(batch INTEGER, id BIGINT, region INTEGER, product INTEGER, day DATE, amount BIGINT);
        ALTER TABLE sales.events SET PARTITIONED BY (batch);
        CREATE TABLE sales.regions AS SELECT i::INT k, (i%3)::INT AS area FROM range(8) r(i)
            UNION ALL SELECT 2,2 UNION ALL SELECT 2,NULL UNION ALL SELECT NULL,3;
        CREATE TABLE sales.products AS SELECT i::INT k,(i%2)::INT AS family FROM range(5) r(i)
            UNION ALL SELECT 1,1 UNION ALL SELECT 2,1 UNION ALL SELECT NULL,2;
INSERT INTO sales.events
        SELECT (i%8)::INT, i, IF(i%103=0,NULL,i%4 + 4*(hash(i)%2))::INT,
            IF(i%79=0,NULL,hash(i+2)%5)::INT, DATE '2024-03-01' + (hash(i+3)%5)::INT,
            IF(i%71=0 OR i%4=3,NULL,(hash(i+7)%10007)::BIGINT-5000)
        FROM range(2000000) r(i);
INSERT INTO sales.events VALUES
        (0,-1,0,1,'2024-03-02',225179981368790444),
        (0,-2,0,2,'2024-03-02',-9223372036854775808);
UPDATE sales.events SET amount=525, product=1 WHERE batch=0 AND id=-2;

-- query filters
SELECT region, product, sum(amount) AS sales, count(amount) AS paying, count(*) AS n
    FROM sales.events WHERE region >= 1 AND product IN (1,2,4) GROUP BY region, product ORDER BY 1,2;

-- query star
SELECT r.area, p.family, sum(f.amount) AS sales, count(f.amount) AS paying, count(*) AS n
    FROM sales.events f JOIN sales.regions r ON f.region=r.k JOIN sales.products p ON f.product=p.k
    WHERE r.area <= 2 AND p.family=1 GROUP BY r.area,p.family ORDER BY 1,2;

-- query windows
SELECT product, day, sum(amount) AS sales,
    row_number() OVER w AS rn, rank() OVER (PARTITION BY product ORDER BY product,day) AS place,
    lag(sum(amount)) OVER w AS previous, lead(sum(amount)) OVER w AS following,
    sum(sum(amount)) OVER w AS running,
    avg(count(*)) OVER (PARTITION BY product ORDER BY day ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS moving
    FROM sales.events GROUP BY product,day WINDOW w AS (PARTITION BY product ORDER BY day)
    QUALIFY rn<=3 ORDER BY 1,2;

-- query range
SELECT count(*) AS n, sum(amount) AS revenue FROM sales.events
    WHERE product>0 AND region < 5;

-- query detail
SELECT id, day, amount FROM sales.events WHERE region=2 AND product=1 ORDER BY id;

-- query distinct
SELECT product, count(DISTINCT id) AS customers FROM sales.events GROUP BY product ORDER BY 1;
