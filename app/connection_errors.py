import socket
import ssl

from cryptography.fernet import InvalidToken

from app.plans import Engine, PolicyError


def connection_error(error: Exception, engine: Engine) -> str:
    causes = []
    pending = [error]
    seen = set()
    while pending:
        cause = pending.pop()
        if id(cause) in seen:
            continue
        seen.add(id(cause))
        causes.append(cause)
        pending.extend(item for item in (
            getattr(cause, "orig", None), cause.__cause__, cause.__context__,
        ) if isinstance(item, Exception))

    if isinstance(error, PolicyError):
        return str(error)
    if any(isinstance(item, InvalidToken) for item in causes):
        return "Queryroom could not decrypt the saved database credentials. Enter the connection URL again or restore the original credential key."
    codes = {getattr(item, "sqlstate", None) or getattr(item, "code", None) for item in causes}
    codes.update(item.args[0] for item in causes if item.args and isinstance(item.args[0], int))
    text = " ".join(str(item).lower() for item in causes)
    if engine == "postgresql" and "pg_hba.conf" in text:
        return "PostgreSQL has no matching pg_hba.conf rule for the API's source address, database, user, and TLS mode."
    if codes & {"28P01", "28000", 18, 1045, 1130} or any(term in text for term in (
        "authentication failed", "bad auth", "password authentication failed", "access denied for user",
    )):
        return "The database rejected the login. Check the database username, password, and permitted client host."
    if codes & {"3D000", 1049} or "unknown database" in text or ("database " in text and "does not exist" in text):
        return "The database name was not found. Check the database name in the URL and connection settings."
    if codes & {"42501", 13, 1044, 1142}:
        return "The read account lacks permission to inspect the schema or collections. Check its read grants and database access."
    if codes & {2026, 3159} or any(isinstance(item, ssl.SSLError) for item in causes) or any(term in text for term in (
        "certificate", "ssl", "tls", "secure transport", "wrong version number",
    )):
        return "The TLS handshake failed. Check the connection's TLS mode, the database hostname, and its trusted CA."
    if any(isinstance(item, socket.gaierror) for item in causes) or any(term in text for term in (
        "could not translate host", "name or service not known", "dns", "getaddrinfo", "name resolution",
    )):
        return "The API could not resolve the database hostname. Check the hostname, DNS, and any VPN. Atlas SRV URLs require a working DNS SRV lookup."
    if any(isinstance(item, ConnectionRefusedError) for item in causes) or "connection refused" in text:
        if any(host in text for host in ("127.0.0.1", "localhost", "::1")):
            return "The loopback port refused the connection. For a Windows database and a Docker Desktop API, use host.docker.internal."
        return "The database port refused the connection. Check the host, port, and whether the database accepts TCP connections from the API."
    if any(isinstance(item, TimeoutError) for item in causes) or "timed out" in text or "timeout" in text:
        if engine == "mongodb":
            return "The MongoDB connection timed out. Check the Atlas IP access list or firewall, DNS, and TLS settings."
        return "The database connection timed out. Check the hostname, port, firewall rules, and network route from the API."
    if engine == "mongodb":
        return "Could not connect to MongoDB. Check the URI, database user, authentication database, and network access."
    return "Could not inspect the database. Check the endpoint, database credentials, TLS settings, and read grants."
