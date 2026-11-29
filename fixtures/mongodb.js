db = db.getSiblingDB("workspace_demo");
db.createCollection("orders", {
  validator: {
    $jsonSchema: {
      bsonType: "object",
      required: ["customer", "status", "total"],
      properties: {
        _id: { bsonType: "int" },
        customer: { bsonType: "string" },
        status: { bsonType: "string" },
        total: { bsonType: "decimal" },
      },
    },
  },
});
db.orders.insertMany([
  { _id: NumberInt(1), customer: "Avery Chen", status: "shipped", total: NumberDecimal("124.00") },
  { _id: NumberInt(2), customer: "Rohan Mehta", status: "pending", total: NumberDecimal("78.50") },
  { _id: NumberInt(3), customer: "Mina Park", status: "shipped", total: NumberDecimal("210.25") },
  { _id: NumberInt(4), customer: "Sam Rivera", status: "cancelled", total: NumberDecimal("42.00") },
  { _id: NumberInt(5), customer: "Tara Singh", status: "pending", total: NumberDecimal("95.75") },
]);
db.createRole({
  role: "ordersWriter",
  privileges: [{ resource: { db: "workspace_demo", collection: "orders" }, actions: ["find", "insert", "update", "remove"] }],
  roles: [],
});
db.createUser({ user: "demo_reader", pwd: "demo-read", roles: [{ role: "read", db: "workspace_demo" }] });
db.createUser({ user: "demo_writer", pwd: "demo-write", roles: [{ role: "ordersWriter", db: "workspace_demo" }] });
