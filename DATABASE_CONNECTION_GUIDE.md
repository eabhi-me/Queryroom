# Connect Queryroom to a remote database

Yes. Queryroom can connect to PostgreSQL, MySQL, and MongoDB on another machine or in a managed cloud service. Add the external database as a connection in **Administration**. Queryroom keeps its own users, audit log, and query history in its platform database.

## 1. Make the database reachable

The **Queryroom API container** connects to the database. Use a database hostname and port that are reachable from that container.

| Where the database runs | Address to use |
| --- | --- |
| On your Windows machine alongside Docker Desktop | Use `host.docker.internal` and the database port. [Docker Desktop networking](https://docs.docker.com/desktop/features/networking/networking-how-tos/) |
| On another server on your LAN or VPN | Use the server's private DNS name or IP. Configure the database to listen on the reachable interface and let the API host through the firewall. |
| In a managed cloud service | Copy the provider's database endpoint. For a private endpoint, run Queryroom on a network with access or connect its network over a VPN. For a public endpoint, allowlist the API's outbound public IP if the provider uses an IP allowlist. |

Common TCP ports are PostgreSQL `5432`, MySQL `3306`, and MongoDB `27017`. Use the actual port supplied by your administrator or provider. For MongoDB SRV connections, the cluster hostname publishes the node addresses and ports through DNS.

On a self-hosted PostgreSQL server, check `listen_addresses` and the `pg_hba.conf` rule for the database, reader account, and source IP the server sees. Use a `hostssl` rule when the server is configured for TLS, or a narrowly scoped `host` rule for trusted local development without server TLS. For MySQL or MongoDB, check the listener, the firewall, and the user permissions. Restrict incoming traffic to the API host or its trusted network. [PostgreSQL client authentication](https://www.postgresql.org/docs/current/auth-pg-hba-conf.html)

### Prepare a read account

Start with a dedicated database user that can read the intended tables or collections. In PostgreSQL, grant database access, schema usage, and `SELECT` on the tables the user needs. In MySQL, grant `SELECT` on the required tables and scope the MySQL account to the API host where practical. In MongoDB, give the user the `read` role on the target database or a custom role scoped to the intended collections. In Queryroom, you will also choose which fields the workspace exposes.

## 2. Choose the TLS mode

Set **TLS mode** separately for each connection in Administration.

- **Automatic** enables TLS for MongoDB Atlas and by default for MongoDB SRV URLs. It also uses supported TLS options in copied PostgreSQL and MySQL URLs. For connections without those options, `ALLOW_INSECURE_TARGETS` controls the default.
- **Verify TLS certificate** is appropriate for cloud SQL servers. Use the DNS hostname from the certificate. PostgreSQL uses `verify-full` and MySQL uses a certificate-verifying TLS context.
- **Local development** is appropriate for a trusted local database that lacks verified TLS. PostgreSQL tries TLS first and can use a plain connection if the server lacks TLS. MySQL and MongoDB use a plain connection in this mode.

To use certificate verification by default for URLs without TLS options, set `ALLOW_INSECURE_TARGETS=false` in the API environment. A saved connection can select the TLS mode that fits its own server.

- **PostgreSQL** uses system trust for `verify-full` with a recent libpq unless `PGSSLROOTCERT` specifies a CA bundle. Mount a provider CA if your database requires it. [PostgreSQL TLS verification](https://www.postgresql.org/docs/current/libpq-ssl.html) · [libpq environment variables](https://www.postgresql.org/docs/current/libpq-envars.html)
- **MySQL** uses Python's default TLS context. Use a server configured for TLS and add its trusted CA to the API container's trust store if required. [MySQL TLS options](https://dev.mysql.com/doc/refman/8.4/en/connection-options.html)
- **MongoDB** enables TLS, including for Atlas. A cluster with a certificate signed by a private CA needs that CA in the API container's trust store. [PyMongo TLS](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/security/tls/)

If you need a custom CA, save the public PEM bundle at `certs/queryroom-ca.pem` and create a local `compose.external.yaml` with the following content. Keep the file readable by the API container's user. Set `PGSSLROOTCERT` for PostgreSQL, or `SSL_CERT_FILE` for MySQL or MongoDB with a private CA. If your deployment needs both, use a bundle with the required roots, including the public roots needed by other TLS clients in the API.

~~~yaml
services:
  api:
    environment:
      PGSSLROOTCERT: /etc/queryroom/queryroom-ca.pem
      # SSL_CERT_FILE: /etc/queryroom/queryroom-ca.pem
    volumes:
      - ./certs/queryroom-ca.pem:/etc/queryroom/queryroom-ca.pem:ro
~~~

Recreate the API using the same Compose files each time you manage the deployment.

~~~powershell
docker compose -f compose.yaml -f compose.external.yaml up -d --no-deps --wait api
~~~

If the API needs only its built-in trust store and no Compose override, run `docker compose up -d --no-deps --wait api` after editing `.env`.

## 3. Add the connection in Queryroom

1. Open [Queryroom](http://localhost:8080) and sign in as an administrator.
2. Go to **Administration → Database connection → New connection**.
3. Enter a name, select the engine, and set the namespace as shown below.
4. Under **Object access**, choose **All accessible tables** or **All accessible collections** to discover the objects and fields the read account can access in this schema or database. To restrict access further, choose **Selected tables** or **Selected collections** and enter one object per line, followed by a colon and the fields to expose. For example, `orders: id, status, total` for SQL or `orders: _id, status, total` for MongoDB. Queryroom supports simple identifiers that begin with a letter or underscore and contain letters, digits, or underscores.
5. Paste the database URL into **Read connection URL** and click **Test connection**. The test checks the read login and reports the objects it can discover before saving. When it succeeds, click **Save connection**. Leave **Enable approval-gated writes** off for the initial connection.

Automatic discovery includes SQL base tables and regular MongoDB collections. Queryroom discovers MongoDB fields from collection validators and a sample of documents.

Replace every placeholder in these examples. URL-encode reserved characters in the username and password separately. For example, an `@` within a password becomes `%40`.

| Engine | Namespace field | Read connection URL example |
| --- | --- | --- |
| PostgreSQL | Schema, such as `public`. The database name goes in the URL. | `postgresql://query_reader:PASSWORD_URL_ENCODED@pg.example.com:5432/sales` |
| MySQL | Database name, matching the database in the URL. | `mysql://query_reader:PASSWORD_URL_ENCODED@mysql.example.com:3306/sales` |
| MongoDB | Database name, matching the database in the URL path. | `mongodb://query_reader:PASSWORD_URL_ENCODED@mongo.example.com:27017/sales?authSource=admin` |
| MongoDB Atlas | Database name, such as `sales`. | `mongodb+srv://query_reader:PASSWORD_URL_ENCODED@cluster0.example.mongodb.net/sales?authSource=admin` |

PostgreSQL URLs accept `sslmode`, `channel_binding`, and `sslrootcert=system`. MySQL accepts a single `ssl-mode` or `sslmode` option. Queryroom verifies the server certificate when the MySQL URI requests required or verified TLS. MongoDB supports `authSource`, `replicaSet`, `directConnection`, `tls` or `ssl`, and the usual Atlas `retryWrites`, `w=majority`, and `appName` options. Queryroom controls write retries itself.

### PostgreSQL installed on Windows

If Queryroom runs in Docker Desktop, replace the Windows client's `localhost` in the URL with `host.docker.internal`. For example, use `postgresql://query_reader:PASSWORD_URL_ENCODED@host.docker.internal:5432/sales` and set **Schema** to `public` if that is where your tables are. Choose **Local development** if the Windows server uses the default local SSL setup. If both Queryroom's API and PostgreSQL run directly on Windows, use `127.0.0.1`.

### Managed service examples

- **Supabase PostgreSQL.** Copy the direct endpoint from **Connect** if the API can reach it. If the API has IPv4-only access and the direct endpoint is IPv6, use the **Session pooler** endpoint and its username format. Keep the database from the provider URL, commonly `postgres`, and enter the actual schema in Queryroom, commonly `public`. Install the provider CA in the API when required. [Supabase database connection modes](https://supabase.com/docs/guides/database/connecting-to-postgres)
- **Amazon RDS PostgreSQL or MySQL.** Use the RDS database endpoint and port. Allow access from the Queryroom host's private network or security group when deployed in AWS, or use an authorized VPN route for a private instance. Install the RDS CA bundle in the API. [RDS network access](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_VPC.Scenarios.html) · [RDS TLS](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.SSL.html)
- **MongoDB Atlas.** Create a password-authenticated Atlas database user with read access to your database. Allowlist the API's outbound IP for a public connection. Copy the URI from **Connect → Drivers**, enter the actual database name under **Database**, and choose **Automatic** TLS. Queryroom fills in the database path if the copied URI leaves it empty. If the test reports a DNS or timeout error, check SRV resolution and TCP access to the cluster from the API network. [Atlas connection troubleshooting](https://www.mongodb.com/docs/atlas/troubleshoot-connection/) · [Atlas database users](https://www.mongodb.com/docs/atlas/security-add-mongodb-users/)

## 4. Test the connection

1. Select the new connection in the **Query workspace**.
2. Click **Refresh** in the **Schema** panel and check that the expected tables or collections and fields appear.
3. Select **Manual query** and run a small read using your own names. Choose **Validate & preview**, then **Run query**. This checks the connection independently of the configured language model.

~~~sql
SELECT id, status FROM orders LIMIT 5
~~~

For MongoDB, the equivalent example uses a JSON query plan.

~~~json
{"object":"orders","fields":["_id","status"],"limit":5}
~~~

To use the connection with another Queryroom user, grant that account the **Reader** role for this connection under **Users and access**. To allow supported writes, add a separate writer account on the same database endpoint and grant the appropriate requester and independent approver roles.

## Delete a saved connection

In **Administration → Database connection**, select the saved connection, click **Delete connection**, and confirm. Queryroom removes its stored database URLs, access grants, and saved query mappings. The audit log retains the connection name and records who deleted it. The database server and its data stay external to this action.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| **Test connection reports a timeout or refused port** | Test the hostname and port from the API container. Check VPN routing, the database listener, the firewall, and the provider's access list. If TCP works, check the endpoint protocol, TLS, credentials, and database grants. |
| **URL rejected when saving** | Check the URL scheme and percent-encoding. Confirm the MySQL or MongoDB database matches the namespace. Remove unsupported options. |
| **TLS or certificate verification fails** | Use the provider's DNS hostname and mount the correct CA in the API. Recreate the API with the relevant Compose file. |
| **Authentication failed** | Check the database username and password, the MySQL account's host rule, the PostgreSQL authentication rule, or MongoDB's `authSource`. |
| **No configured fields were found** | Check the namespace, case, and database grants. Use base tables or MongoDB collections and list their actual field names. |

Run this TCP check from the repository, substituting your database hostname and port. It sends no credentials. For a MongoDB SRV connection, use an actual node hostname and port from the cluster's SRV records.

~~~powershell
docker compose exec -T api python -c "import socket; s = socket.create_connection(('pg.example.com', 5432), timeout=5); s.close(); print('TCP reachable')"
~~~
