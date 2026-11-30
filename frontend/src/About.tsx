import { useState } from 'react'
import { DesktopFeedback } from './DesktopFeedback'

const sections = [
  ['features', 'Features'],
  ['manual', 'User manual'],
  ['connections', 'Connection guide'],
  ['rules', 'Setup rules'],
  ['feedback', 'Feedback'],
] as const

const features = [
  ['Database connections', 'Connect to PostgreSQL, MySQL, and MongoDB, including Atlas. Explore readable tables, collections, and fields in the Schema panel.'],
  ['Query generation and editing', 'Generate a query from a question, write SQL or a JSON query plan, or edit a generated draft before execution.'],
  ['Controlled execution', 'Queries are validated against the connection scope. Reads use the configured read account and supported writes require a separate approval.'],
  ['Model selection', 'Choose OpenAI, Google Gemini, local Ollama, or another OpenAI-compatible endpoint.'],
  ['Query reuse', 'Skip model calls with cached read plans or administrator-defined question mappings. Each read fetches fresh rows.'],
  ['Access and monitoring', 'Assign roles per connection, review queries in History, track latency and reuse in Performance, and inspect activity in the admin Audit log. Credentials are encrypted at rest.'],
]

function Features() {
  return <div className="about-features">
    {features.map(([title, detail]) => <div key={title}>
      <h3>{title}</h3>
      <p>{detail}</p>
    </div>)}
  </div>
}

function UserManual({ onOpenQuery }: { onOpenQuery: () => void }) {
  return <>
    <h3>Run a query</h3>
    <ol>
      <li>Open <strong>Query workspace</strong> and pick a connection. Select <strong>Refresh</strong> in the <strong>Schema</strong> panel to see available objects and fields.</li>
      <li>Use <strong>Ask a question</strong> and click <strong>Generate query</strong>. For your own query, choose <strong>Manual query</strong>, enter SQL or a JSON query plan, and click <strong>Validate &amp; preview</strong>.</li>
      <li>Review the query and its parameters. To make a change, click <strong>Edit query</strong>, then <strong>Validate &amp; preview</strong> to create a new draft.</li>
      <li>Click <strong>Run query</strong> for a read. Find its results in the workspace and revisit the run under <strong>History</strong>.</li>
    </ol>
    <details>
      <summary>Manual query examples</summary>
      <p>These examples use the demo orders data. Replace the object and field names for your own connection.</p>
      <h3>PostgreSQL or MySQL</h3>
      <pre className="code"><code>SELECT id, status FROM orders LIMIT 5</code></pre>
      <h3>MongoDB query plan</h3>
      <pre className="code"><code>{'{"object":"orders","fields":["_id","status"],"limit":5}'}</code></pre>
    </details>
    <h3>Request or review a write</h3>
    <ol>
      <li>With the <strong>Requester</strong> role, review the proposed change and select <strong>Request approval</strong>.</li>
      <li>A different user with the <strong>Approver</strong> role opens <strong>Approvals</strong>, reviews the affected record, and chooses <strong>Approve</strong> or <strong>Reject</strong>.</li>
      <li>Track the execution outcome under <strong>Approvals → My requests</strong>.</li>
    </ol>
    <button className="button secondary" type="button" onClick={onOpenQuery}>Open query workspace</button>
  </>
}

function ConnectionGuide() {
  return <>
    <h3>Add and test a connection</h3>
    <ol>
      <li>As an administrator, open <strong>Administration → Database connection → New connection</strong>. Give it a name and select the engine.</li>
      <li>Fill in the <strong>Schema</strong> or <strong>Database</strong> field, set <strong>TLS mode</strong>, and paste the URL for a dedicated read account. URL-encode reserved characters in the username and password. An <code>@</code> inside a password becomes <code>%40</code>.</li>
      <li>Under <strong>Object access</strong>, choose all accessible objects or list selected objects and fields, for example <code>orders: id, status, total</code>. Keep <strong>Enable approval-gated writes</strong> off for read-only setup.</li>
      <li>Click <strong>Test connection</strong> to check the login and see which objects the account can read. Click <strong>Save connection</strong>, then grant users roles under <strong>Users and access</strong>.</li>
    </ol>
    <dl className="about-list">
      <dt>PostgreSQL on Windows with Docker Desktop</dt>
      <dd>Use <code>host.docker.internal</code> in the URL. Put the database name in the URL and enter the schema in the form, often <code>public</code>. Choose <strong>Local development</strong> for a trusted local database without verified TLS.
        <pre className="code"><code>postgresql://reader:PASSWORD@host.docker.internal:5432/sales</code></pre>
      </dd>
      <dt>PostgreSQL on another server</dt>
      <dd>Use the reachable server hostname and port in the URL. For hosted SQL connections, choose <strong>Verify TLS certificate</strong> when the provider supports verified TLS and use its certificate hostname.</dd>
      <dt>MySQL</dt>
      <dd>Enter the same database name in the URL and the <strong>Database</strong> field. Use <code>host.docker.internal</code> for a Windows-hosted instance reached from Docker Desktop, or the reachable server address for a remote instance.
        <pre className="code"><code>mysql://reader:PASSWORD@mysql.example.com:3306/sales</code></pre>
      </dd>
      <dt>MongoDB and Atlas</dt>
      <dd>Enter the target database name under <strong>Database</strong>. If the URI already has a database path, it must match. For a self-hosted server, use its <code>mongodb://</code> URL and the appropriate authentication database. For Atlas, copy the <strong>Connect → Drivers</strong> URI, choose <strong>Automatic</strong> TLS, and add the API’s outbound IP to the Atlas IP access list when using a public endpoint. Queryroom fills an empty URI path from the form.
        <pre className="code"><code>mongodb+srv://reader:PASSWORD@cluster.example.mongodb.net/sales</code></pre>
      </dd>
    </dl>
    <details>
      <summary>Troubleshoot a connection</summary>
      <ul>
        <li><strong>Refused or timed out.</strong> Check the database listener, port, firewall, VPN, and provider allowlist from the API container’s network.</li>
        <li><strong>TLS failed.</strong> Use the database DNS name that matches its certificate and add the provider’s CA to the API if required.</li>
        <li><strong>Login rejected.</strong> Check the database account and password, reserved-character encoding, and the server’s client access rules. For MongoDB, check the authentication database.</li>
        <li><strong>Connected with no visible objects.</strong> Check the schema or database name, the account’s read grants, and the selected object scope.</li>
      </ul>
    </details>
    <h3>Remove a saved connection</h3>
    <p>Select it under <strong>Administration → Database connection</strong>, click <strong>Delete connection</strong>, and confirm. This removes its credentials, access grants, and saved query mappings from Queryroom. The audit log records the deletion.</p>
  </>
}

function SetupRules() {
  return <>
    <h3>Start the local app</h3>
    <p>With Python 3.12 or later and Docker Compose installed, run these commands from the project directory. Open <code>http://localhost:8080</code> and sign in with the bootstrap credentials in <code>.env</code>.</p>
    <pre className="code"><code>{'python scripts/init_env.py\ndocker compose up --build -d --wait'}</code></pre>

    <h3>Database access and query limits</h3>
    <ul>
      <li>Connect using a dedicated, least-privilege reader. Use the address reachable from the API container. For a remote database, scope firewall access to the API network and use the provider’s TLS settings.</li>
      <li>Allow only the tables, collections, and fields the workspace needs. Use a separate writer account on the same database endpoint when enabling writes.</li>
      <li>Manual SQL accepts one supported statement. Changes apply to a single record and require a visible primary key. Updates and deletes need an equality filter on that key. Commands such as <code>DROP</code>, <code>TRUNCATE</code>, and schema changes are blocked.</li>
    </ul>
    <h3>Roles</h3>
    <dl className="about-list">
      <dt>Reader</dt><dd>Inspect the schema and run reads on an assigned connection.</dd>
      <dt>Requester</dt><dd>Run reads and request supported changes.</dd>
      <dt>Approver</dt><dd>Review another user’s pending write request.</dd>
      <dt>Administrator</dt><dd>Manage connections, users, roles, models, cache, and audit logs. Requesting or approving writes requires the matching connection role.</dd>
    </dl>

    <h3>Query model and reuse</h3>
    <ul>
      <li>Under <strong>Administration → Query model</strong>, enter the provider’s model ID and API key if required. For Ollama running on the Docker Desktop host, use an installed model name and <code>http://host.docker.internal:11434/v1</code>. Click <strong>Test model</strong> and then <strong>Save model</strong>.</li>
      <li>The model receives the question, engine name, and scoped schema metadata. Keep secrets out of prompts.</li>
      <li>Open <strong>Query library</strong> to manage the repeat-question cache and create saved mappings for recurring questions.</li>
    </ul>

    <h3>Deploy beyond the local demo</h3>
    <p>Serve the workspace over HTTPS, set <code>COOKIE_SECURE=true</code> and <code>ALLOW_INSECURE_TARGETS=false</code>, disable demo seeding with <code>ENABLE_DEMO_SEED=false</code>, and keep <code>CREDENTIAL_KEYS</code> in a secret store.</p>
  </>
}

export function About({ canAdminister, onOpenQuery, onOpenAdministration }: {
  canAdminister: boolean; onOpenQuery: () => void; onOpenAdministration: () => void
}) {
  const [selected, setSelected] = useState<(typeof sections)[number][0]>('features')

  return <div className="about">
    <div className="about-navigation" role="group" aria-label="About sections">
      {sections.map(([id, label]) => <button className="button quiet" type="button" key={id}
        aria-pressed={selected === id} aria-controls="about-content" onClick={() => setSelected(id)}>{label}</button>)}
    </div>
    <section className="card about-card" id="about-content" aria-labelledby="about-section-title">
      <h2 id="about-section-title">{sections.find(([id]) => id === selected)?.[1]}</h2>
      {selected === 'features' && <Features />}
      {selected === 'manual' && <UserManual onOpenQuery={onOpenQuery} />}
      {selected === 'connections' && <ConnectionGuide />}
      {selected === 'rules' && <SetupRules />}
      {selected === 'feedback' && <DesktopFeedback canAdminister={canAdminister} />}
      {canAdminister && (selected === 'connections' || selected === 'rules') &&
        <button className="button secondary" type="button" onClick={onOpenAdministration}>Open Administration</button>}
    </section>
  </div>
}
