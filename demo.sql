-- Run in an empty directory with DuckLake and dejaduck loaded.
ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/');
USE lake;
CREATE SCHEMA sales;
CREATE TABLE sales.events (amount BIGINT, delivered BOOLEAN);
INSERT INTO sales.events VALUES (7,TRUE),(3,FALSE),(2,TRUE),(NULL,TRUE);
SET dejaduck_tables='lake.sales.events';
SET dejaduck_scope='session';
SET dejaduck_min_rows=0;
SET dejaduck_mode='hybrid';
SET dejaduck_trace=true;

-- First query fills both caches. The repeat should hit the final answer.
SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE;
SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE;
-- The next filter should hit grouped totals.
EXPLAIN SELECT SUM(amount) AS total FROM sales.events WHERE delivered = FALSE;
SELECT SUM(amount) AS total FROM sales.events WHERE delivered = FALSE;
INSERT INTO sales.events VALUES (5,TRUE);
SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE;
SET dejaduck_scope='off';
SELECT COUNT(DISTINCT amount) AS unique_amounts FROM sales.events;
