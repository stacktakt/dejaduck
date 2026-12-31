CREATE TABLE mart.sales AS
       SELECT i::BIGINT AS line_id, (hash(i+437)%10000)::INTEGER AS buyer_id,
              DATE '2025-01-01'+(hash(i+421)%365)::INT AS sold_on,
              'area-' || (hash(i+12)%8) AS region,
              'sku-' || (hash(i+53)%200) AS sku,
              (hash(i+80)%12)::INTEGER AS segment_id,
              CASE WHEN i%113=0 THEN NULL ELSE (hash(i+7)%97500)::BIGINT-3000 END AS net_cents,
              CASE WHEN i%11=0 THEN NULL ELSE (hash(i+14)%10)<8 END AS delivered
       FROM range(1000000) r(i);
CREATE TABLE mart.segments AS SELECT i::INTEGER AS segment_id, 'segment-'||i AS label FROM range(12) t(i);
