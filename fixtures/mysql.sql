USE workspace_demo;
CREATE TABLE orders (
    id integer PRIMARY KEY,
    customer varchar(100) NOT NULL,
    status varchar(20) NOT NULL,
    total decimal(12,2) NOT NULL
) ENGINE=InnoDB;
INSERT INTO orders VALUES (1, 'Avery Chen', 'shipped', 124.00),
    (2, 'Rohan Mehta', 'pending', 78.50), (3, 'Mina Park', 'shipped', 210.25),
    (4, 'Sam Rivera', 'cancelled', 42.00), (5, 'Tara Singh', 'pending', 95.75);
CREATE USER 'demo_reader'@'%' IDENTIFIED BY 'demo-read';
CREATE USER 'demo_writer'@'%' IDENTIFIED BY 'demo-write';
GRANT SELECT ON workspace_demo.orders TO 'demo_reader'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON workspace_demo.orders TO 'demo_writer'@'%';
