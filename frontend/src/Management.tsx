import { useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { api, engineNames, errorMessage, when } from './api'
import type { ApprovalOverview, Audit, Connection, Engine, Grant, Metrics, Role, Run, TlsMode, User } from './api'
import { Preview, Status } from './Query'
import { ModelAdministration } from './ModelSettings'

function useData<T>(path: string | null, refresh = 0, pollMs = 0) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const abort = new AbortController()
    setData(null)
    setError('')
    const endpoint = path
    if (!endpoint) return
    let loading = false
    const load = async () => {
      if (loading || abort.signal.aborted) return
      loading = true
      try {
        const result = await api<T>(endpoint, 'GET', undefined, abort.signal)
        if (!abort.signal.aborted) {
          setData(result)
          setError('')
        }
      } catch (reason) {
        if (!abort.signal.aborted) setError(errorMessage(reason))
      } finally {
        loading = false
      }
    }
    void load()
    const timer = pollMs ? window.setInterval(load, pollMs) : undefined
    if (pollMs) window.addEventListener('focus', load)
    return () => {
      abort.abort()
      window.clearInterval(timer)
      if (pollMs) window.removeEventListener('focus', load)
    }
  }, [path, refresh, pollMs])
  return { data, error }
}

function Collection({ title, loading, error, empty, action, children }: {
  title: string; loading?: boolean; error?: string; empty?: string; action?: ReactNode; children?: ReactNode
}) {
  return <section className="card">
    <div className="card-heading"><h2>{title}</h2>{action}</div>
    {error ? <p className="notice error" role="alert">{error}</p> :
      loading ? <p className="empty">Loading…</p> : empty ? <p className="empty">{empty}</p> : children}
  </section>
}

export function History({ connection, refresh, onOpen }: {
  connection: Connection; refresh: number; onOpen: (run: Run) => void
}) {
  const { data, error } = useData<Run[]>('/connections/' + connection.id + '/history', refresh)
  return <Collection title="Recent queries" loading={!data} error={error} empty={data?.length === 0 ? 'Your generated queries will appear here.' : ''}>
    <div className="table-wrap"><table>
      <thead><tr><th>Question</th><th>Status</th><th>Execution</th><th>Created</th></tr></thead>
      <tbody>{data?.map((run) => <tr key={run.id}>
        <td><button className="link-button" onClick={() => onOpen(run)}>{run.question || run.operation}</button></td>
        <td><Status value={run.status} /></td>
        <td>{run.execution_ms === null ? '—' : run.execution_ms + ' ms'}</td>
        <td>{when(run.created_at)}</td>
      </tr>)}</tbody>
    </table></div>
  </Collection>
}

export function Performance({ connection, refresh }: { connection: Connection; refresh: number }) {
  const { data, error } = useData<Metrics>('/connections/' + connection.id + '/metrics', refresh)
  const figures = data ? [
    ['Query drafts', data.generated], ['Executed', data.executed], ['Rows returned', data.rows_returned],
    ['Cache hits', data.cache_hits], ['Saved query matches', data.saved_query_hits],
    ['Error rate', data.error_rate === null ? '—' : (data.error_rate * 100).toFixed(1) + '%'],
    ['Generation p95', data.generation_p95_ms === null ? '—' : data.generation_p95_ms + ' ms'],
    ['Execution p95', data.execution_p95_ms === null ? '—' : data.execution_p95_ms + ' ms'],
  ] : []
  return <Collection title={connection.name} loading={!data} error={error}>
    <div className="metrics">{figures.map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
    <p className="table-note">Based on the latest 1,000 query drafts and their execution outcomes.</p>
  </Collection>
}

export function Approvals({ connections, refresh, onChange }: {
  connections: Connection[]; refresh: number; onChange: () => void
}) {
  const { data, error } = useData<ApprovalOverview>('/approvals/overview', refresh, 5000)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [failure, setFailure] = useState('')
  const connectionName = (run: Run) => connections.find((item) => item.id === run.connection_id)?.name ?? 'Database'
  async function decision(run: Run, value: 'approve' | 'reject') {
    setBusy(run.id)
    setFailure('')
    setNotice('')
    try {
      const result = await api<Run>('/queries/' + run.id + '/decision', 'POST', { decision: value })
      setNotice(result.status === 'succeeded' ? 'The approved change was applied.' : 'The request was rejected.')
    } catch (reason) {
      setFailure(errorMessage(reason))
    } finally {
      setBusy('')
      onChange()
    }
  }
  return <div className="approval-stack">
    {notice && <p className="notice" role="status">{notice}</p>}
    {failure && <p className="notice error" role="alert">{failure}</p>}
    <Collection title="Pending review" loading={!data} error={error}
      action={<button className="button quiet small" onClick={onChange}>Refresh approvals</button>}
      empty={data?.incoming.length === 0 ? 'There are no write requests waiting for your review.' : ''}>
      <div className="approval-list">{data?.incoming.map((run) => <article key={run.id} className="approval-item">
        <div className="approval-header"><div><h3>{run.question}</h3>
          <span className="subtle">{connectionName(run)} · {run.operation.toUpperCase()}
            {run.expires_at && ' · Expires ' + when(run.expires_at)}</span></div><Status value={run.status} /></div>
        <Preview run={run} />
        <div className="approval-actions">
          <button className="button secondary" disabled={Boolean(busy)} onClick={() => void decision(run, 'reject')}>Reject</button>
          <button className="button primary" disabled={Boolean(busy)} onClick={() => void decision(run, 'approve')}>
            {busy === run.id ? 'Saving…' : 'Approve and execute'}
          </button>
        </div>
      </article>)}</div>
    </Collection>
    {data && !error && <>
      <ApprovalOutcomes title="My requests" empty="Your submitted write requests will appear here."
        runs={data.submitted} connectionName={connectionName} />
      {data.reviewed.length > 0 && <ApprovalOutcomes title="Recent reviews"
        runs={data.reviewed} connectionName={connectionName} />}
    </>}
  </div>
}

function ApprovalOutcomes({ title, empty, runs, connectionName }: {
  title: string; empty?: string; runs: Run[]; connectionName: (run: Run) => string
}) {
  return <Collection title={title} empty={runs.length === 0 ? empty : undefined}>
    <div className="approval-list">{runs.map((run) => <article key={run.id} className="approval-item">
      <div className="approval-header"><div>
        <h3>{run.question || run.operation.toUpperCase()}</h3>
        <span className="subtle">{connectionName(run)} · {run.operation.toUpperCase()}
          {run.status === 'pending' && run.expires_at ? ' · Expires ' + when(run.expires_at) : ' · ' + when(run.created_at)}
        </span>
      </div><Status value={run.status} /></div>
      {run.outcome_message && <p className="notice error">{run.outcome_message}</p>}
    </article>)}</div>
  </Collection>
}

function ScopeEditor({ connection, localWorkspace, onSaved, onDeleted }: {
  connection?: Connection; localWorkspace: boolean; onSaved: (connection: Connection) => void; onDeleted: (connection: Connection) => void
}) {
  const formRef = useRef<HTMLFormElement>(null)
  const [engine, setEngine] = useState<Engine>(connection?.engine ?? 'postgresql')
  const [namespace, setNamespace] = useState(connection?.namespace ?? 'public')
  const [tlsMode, setTlsMode] = useState<TlsMode>(connection?.tls_mode ?? 'auto')
  const [includeAll, setIncludeAll] = useState(connection?.include_all_objects ?? false)
  const [objectList, setObjectList] = useState(() => Object.entries(connection?.objects ?? {})
    .map(([name, fields]) => name + ': ' + fields.join(', ')).join('\n'))
  const [writes, setWrites] = useState(!localWorkspace && Boolean(connection?.write_enabled))
  const [error, setError] = useState('')
  const [tested, setTested] = useState<string[] | null>(null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [busy, setBusy] = useState<'save' | 'test' | 'delete' | null>(null)

  async function testConnection() {
    if (!formRef.current) return
    setError('')
    setTested(null)
    setBusy('test')
    try {
      const form = new FormData(formRef.current)
      const result = await api<{ objects: Record<string, string[]> }>('/connections/test', 'POST', {
        engine, namespace: namespace.trim(), tls_mode: tlsMode,
        read_dsn: form.get('read_dsn') || null, connection_id: connection?.id ?? null,
      })
      setTested(Object.keys(result.objects))
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(null)
    }
  }

  async function removeConnection() {
    if (!connection) return
    setError('')
    setBusy('delete')
    try {
      await api('/connections/' + connection.id, 'DELETE')
      onDeleted(connection)
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(null)
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    const form = new FormData(event.currentTarget)
    const names = includeAll ? [] : objectList.split('\n').filter((line) => line.trim())
    const objects: Record<string, string[]> = {}
    for (const line of names) {
      const [name, fields] = line.split(':').map((value) => value.trim())
      if (!name || !fields) {
        setError('List each table or collection with its fields, such as orders: id, total.')
        return
      }
      objects[name] = fields.split(',').map((field) => field.trim()).filter(Boolean)
    }
    const payload = {
      name: form.get('name'), engine, namespace: namespace.trim(), objects, include_all_objects: includeAll, tls_mode: tlsMode,
      read_dsn: form.get('read_dsn') || null,
      write_dsn: writes ? form.get('write_dsn') || null : null, disable_writes: !writes,
    }
    setBusy('save')
    try {
      const path = connection ? '/connections/' + connection.id : '/connections'
      onSaved(await api<Connection>(path, connection ? 'PUT' : 'POST', payload))
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(null)
    }
  }
  return <form className="settings-form" ref={formRef} onSubmit={(event) => void save(event)}>
    <label>Name<input name="name" defaultValue={connection?.name} required maxLength={100} placeholder="Sales database" /></label>
    <div className="form-row">
      <label>Engine<select value={engine} disabled={Boolean(busy)} onChange={(event) => {
        const value = event.target.value as Engine
        setEngine(value)
        setNamespace(value === 'postgresql' ? 'public' : '')
        setTested(null)
      }}>{Object.entries(engineNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label>
      <label>{engine === 'postgresql' ? 'Schema' : 'Database'}
        <input value={namespace} disabled={Boolean(busy)}
          onChange={(event) => { setNamespace(event.target.value); setTested(null) }} required maxLength={63} />
      </label>
    </div>
    <label>Object access
      <select value={includeAll ? 'all' : 'selected'} onChange={(event) => setIncludeAll(event.target.value === 'all')}>
        <option value="selected">{engine === 'mongodb' ? 'Selected collections' : 'Selected tables'}</option>
        <option value="all">{engine === 'mongodb' ? 'All accessible collections' : 'All accessible tables'}</option>
      </select>
    </label>
    {includeAll ? <p className="subtle">
      Queryroom discovers readable {engine === 'mongodb' ? 'collections' : 'tables'} and fields in this {engine === 'postgresql' ? 'schema' : 'database'}.
    </p> : <label>Allowed tables or collections
      <textarea name="objects" required rows={3} placeholder="orders: id, customer, status, total"
        value={objectList} onChange={(event) => setObjectList(event.target.value)} />
    </label>}
    <label>TLS mode
      <select value={tlsMode} disabled={Boolean(busy)}
        onChange={(event) => { setTlsMode(event.target.value as TlsMode); setTested(null) }}>
        <option value="auto">Automatic</option>
        <option value="verify">Verify TLS certificate</option>
        <option value="local">Local development</option>
      </select>
      <span className="subtle">Use Automatic for MongoDB Atlas. Use Local development for a trusted local database that runs without verified TLS.</span>
    </label>
    <label>Read connection URL<input type="password" name="read_dsn" autoComplete="new-password" required={!connection} disabled={Boolean(busy)}
      onChange={() => setTested(null)}
      placeholder={connection ? 'Leave blank to keep the saved URL' : 'Database URL with read-only credentials'} />
      {engine === 'mongodb' && <span className="subtle">For Atlas, paste the driver URL. Queryroom uses the Database field if the URL has an empty database path.</span>}
    </label>
    {localWorkspace ? <p className="subtle">This local workspace supports reads. For approval-gated writes, open Settings → Edit desktop settings to select PostgreSQL and enter the workspace URL.</p> :
      <label className="checkbox"><input type="checkbox" checked={writes} onChange={(event) => setWrites(event.target.checked)} />Enable approval-gated writes</label>}
    {writes && <label>Write connection URL<input type="password" name="write_dsn" autoComplete="new-password"
      required={!connection?.write_enabled} placeholder={connection?.write_enabled ? 'Leave blank to keep the saved URL' : 'Same database with a separate write account'} /></label>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {tested && <p className="notice" role="status">{tested.length
      ? 'Connected. Found ' + tested.length + ' readable ' + (engine === 'mongodb' ? 'collection' : 'table') +
        (tested.length === 1 ? '' : 's') + ' · ' + tested.slice(0, 5).join(', ') + (tested.length > 5 ? ', …' : '')
      : 'Connected. Check the schema or database name and read grants to make objects available.'}</p>}
    <div className="model-form-actions">
      <button className="button primary" disabled={Boolean(busy)}>{busy === 'save' ? 'Saving…' : 'Save connection'}</button>
      <button className="button secondary" type="button" disabled={Boolean(busy)} onClick={() => void testConnection()}>
        {busy === 'test' ? 'Testing…' : 'Test connection'}
      </button>
      {connection && !confirmDelete && <button className="button quiet" type="button" disabled={Boolean(busy)}
        onClick={() => setConfirmDelete(true)}>Delete connection</button>}
    </div>
    {connection && confirmDelete && <div className="connection-delete notice error">
      <p>Delete <strong>{connection.name}</strong> from Queryroom? This removes its saved credentials and mappings. The audit log is retained.</p>
      <div className="model-form-actions">
        <button className="button secondary" type="button" disabled={Boolean(busy)} onClick={() => setConfirmDelete(false)}>Cancel</button>
        <button className="button danger" type="button" disabled={Boolean(busy)} onClick={() => void removeConnection()}>
          {busy === 'delete' ? 'Deleting…' : 'Confirm deletion'}
        </button>
      </div>
    </div>}
  </form>
}

function Access({ connection, onChanged }: { connection?: Connection; onChanged: () => void }) {
  const [version, setVersion] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const users = useData<User[]>('/users', version)
  const grants = useData<Grant[]>(connection ? '/connections/' + connection.id + '/grants' : null, version)
  async function addUser(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    setError('')
    setNotice('')
    setBusy(true)
    try {
      await api<User>('/users', 'POST', { username: String(fields.get('username')).toLowerCase(), password: fields.get('password') })
      form.reset()
      setNotice('User created.')
      setVersion((value) => value + 1)
      onChanged()
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }
  async function setGrant(user: User, role: Role, enabled: boolean) {
    if (!connection) return
    setError('')
    setNotice('')
    setBusy(true)
    try {
      await api('/connections/' + connection.id + '/grants', 'PUT', { user_id: user.id, role, enabled })
      setVersion((value) => value + 1)
      onChanged()
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }
  return <Collection title="Users and access">
    <form className="settings-form" onSubmit={(event) => void addUser(event)}>
      <div className="form-row">
        <label>Username<input name="username" minLength={3} maxLength={64} autoComplete="off" required /></label>
        <label>Initial password<input name="password" type="password" minLength={12} maxLength={200} autoComplete="new-password" required /></label>
      </div>
      <button className="button secondary" disabled={busy}>Create user</button>
      {notice && <p className="notice" role="status">{notice}</p>}
      {(error || users.error || grants.error) && <p className="notice error" role="alert">{error || users.error || grants.error}</p>}
    </form>
    {connection && users.data && grants.data && <>
      <div className="inline-heading"><h3>Roles for {connection.name}</h3></div>
      <div className="table-wrap"><table>
        <thead><tr><th>User</th><th>Reader</th><th>Write requester</th><th>Approver</th></tr></thead>
        <tbody>{users.data.map((user) => <tr key={user.id}><td>{user.username}{user.is_admin ? ' · Admin' : ''}</td>
          {(['reader', 'requester', 'approver'] as Role[]).map((role) => <td key={role}>
            <input type="checkbox" aria-label={user.username + ' ' + role} disabled={busy}
              checked={grants.data?.some((grant) => grant.user_id === user.id && grant.role === role)}
              onChange={(event) => void setGrant(user, role, event.target.checked)} />
          </td>)}</tr>)}</tbody>
      </table></div>
    </>}
  </Collection>
}

export function Settings({ connections, active, localWorkspace, onSaved, onAccessChange, onDeleted }: {
  connections: Connection[]; active?: Connection; localWorkspace: boolean; onSaved: (connection: Connection) => void; onAccessChange: () => void
  onDeleted: (connection: Connection) => void
}) {
  const [selected, setSelected] = useState(active?.id ?? '')
  const [version, setVersion] = useState(0)
  const [saved, setSaved] = useState('')
  const connection = connections.find((item) => item.id === selected)
  const { data, error } = useData<Audit[]>('/audit', version)
  const users = useData<User[]>('/users', version)
  return <div className="settings-grid">
    <div className="settings-stack">
      <ModelAdministration onSaved={() => setVersion((value) => value + 1)} />
      <Collection title="Database connection">
        <div className="form-select"><label>Connection<select value={selected} onChange={(event) => {
          setSelected(event.target.value); setSaved('')
        }}><option value="">New connection</option>
          {connections.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label></div>
        {saved && <p className="notice" role="status">{saved}</p>}
        <ScopeEditor key={selected + ':' + version} connection={connection} localWorkspace={localWorkspace} onDeleted={(item) => {
          setSelected(''); setSaved('Connection deleted.'); setVersion((value) => value + 1); onDeleted(item)
        }} onSaved={(item) => {
          setSelected(item.id); setSaved('Connection saved.'); setVersion((value) => value + 1); onSaved(item)
        }} />
      </Collection>
      <Access key={selected} connection={connection} onChanged={() => {
        setVersion((value) => value + 1)
        onAccessChange()
      }} />
    </div>
    <Collection title="Audit log" loading={!data} error={error} empty={data?.length === 0 ? 'No audit events yet.' : ''}>
      <ul className="audit-list">{data?.map((entry) => <li key={entry.id}>
        <strong>{entry.action.replaceAll('_', ' ').replace('.', ' · ')}</strong>
        <span>{users.data?.find((user) => user.id === entry.actor_id)?.username ?? (entry.actor_id ? 'User' : 'System')}
          {entry.connection_id && ' · ' + (entry.connection_name ?? connections.find((item) => item.id === entry.connection_id)?.name ?? 'Connection')}</span>
        <time dateTime={entry.created_at}>{when(entry.created_at)}</time>
      </li>)}</ul>
      <button className="button quiet small audit-refresh" onClick={() => setVersion((value) => value + 1)}>Refresh log</button>
    </Collection>
  </div>
}
