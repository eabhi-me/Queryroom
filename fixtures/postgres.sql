CREATE TABLE orders (
    id integer PRIMARY KEY,
    customer text NOT NULL,
    status text NOT NULL,
    total numeric(12,2) NOT NULL
);
INSERT INTO orders VALUES (1, 'Avery Chen', 'shipped', 124.00),
    (2, 'Rohan Mehta', 'pending', 78.50), (3, 'Mina Park', 'shipped', 210.25),
    (4, 'Sam Rivera', 'cancelled', 42.00), (5, 'Tara Singh', 'pending', 95.75);
CREATE ROLE demo_reader LOGIN PASSWORD 'demo-read';
CREATE ROLE demo_writer LOGIN PASSWORD 'demo-write';
GRANT SELECT ON orders TO demo_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON orders TO demo_writer;
ALTER ROLE demo_reader SET default_transaction_read_only = on;
