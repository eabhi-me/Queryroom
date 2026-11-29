import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { api, errorMessage } from './api'
import type { Connection, QueryCacheSettings, QuerySuggestion, SavedQuery, Schema } from './api'

function QueryCacheAdministration() {
  const [settings, setSettings] = useState<QueryCacheSettings | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    api<QueryCacheSettings>('/query-reuse/cache', 'GET', undefined, controller.signal)
      .then(setSettings).catch((reason) => { if (!controller.signal.aborted) setError(errorMessage(reason)) })
    return () => controller.abort()
  }, [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!settings) return
    const clear = ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null)?.value === 'clear'
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const next = await api<QueryCacheSettings>('/query-reuse/cache', 'PUT', {
        enabled: settings.enabled, ttl_minutes: settings.ttl_minutes, clear,
      })
      setSettings(next)
      setNotice(clear ? 'Cache reset. New runs will refill it.' : 'Query cache settings saved.')
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }

  return <section className="card">
    <div className="card-heading"><h2>Query cache</h2></div>
    {settings ? <form className="settings-form" onSubmit={(event) => void submit(event)}>
      {!settings.available && <p className="subtle">Connect Redis to cache plans. Saved query mappings are available now.</p>}
      <label className="checkbox"><input type="checkbox" checked={settings.enabled}
        onChange={(event) => setSettings({ ...settings, enabled: event.target.checked })} />
        Cache repeat questions
      </label>
      <label>Keep cached plans for (minutes)
        <input type="number" min={5} max={10080} step={1} required value={settings.ttl_minutes || ''}
          onChange={(event) => setSettings({ ...settings, ttl_minutes: event.target.valueAsNumber })} />
      </label>
      <p className="subtle">A successfully run read can skip model generation next time and fetch fresh rows when you run it.</p>
      <div className="model-form-actions">
        <button className="button primary" disabled={busy}>Save cache settings</button>
        <button className="button secondary" value="clear" disabled={busy || !settings.available}>Reset cache</button>
      </div>
      {notice && <p className="notice" role="status">{notice}</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
    </form> : error ? <p className="notice error" role="alert">{error}</p> : <p className="empty">Loading cache settings…</p>}
  </section>
}

type MappingDraft = { id: string | null; name: string; phrases: string; plan: string; enabled: boolean }

function emptyDraft(connection: Connection): MappingDraft {
  const table = Object.keys(connection.objects)[0] ?? (connection.engine === 'mongodb' ? 'collection_name' : 'table_name')
  return {
    id: null, name: '', phrases: '', enabled: true,
    plan: JSON.stringify({ object: table, fields: (connection.objects[table] ?? []).slice(0, 3) }, null, 2),
  }
}

function StarterQueries({ connection, disabled, onUse }: {
  connection: Connection; disabled: boolean; onUse: (draft: MappingDraft) => void
}) {
  const [schema, setSchema] = useState<Schema | null>(null)
  const [error, setError] = useState('')
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState('count')
  const [selected, setSelected] = useState('')
  const [selectedField, setSelectedField] = useState('')
  const object = selected || Object.keys(schema ?? {})[0] || ''
  const table = schema?.[object]
  const columns = Object.keys(table?.fields ?? {})
  const field = selectedField || columns[0] || ''

  useEffect(() => {
    if (!open || schema) return
    const controller = new AbortController()
    setError('')
    api<Schema>('/connections/' + connection.id + '/schema', 'GET', undefined, controller.signal)
      .then(setSchema).catch((reason) => { if (!controller.signal.aborted) setError(errorMessage(reason)) })
    return () => controller.abort()
  }, [connection.id, open, schema])

  function useStarter() {
    if (!table || (kind === 'filter' && !field)) return
    const count = kind === 'count'
    const filtered = kind === 'filter'
    const prefix = count ? 'Count ' : filtered ? 'Filter ' : 'List '
    const name = (prefix + object + (filtered ? ' by ' + field : '')).slice(0, 100)
    const phrases = count ? ['Count ' + object, 'How many rows are in ' + object + '?']
      : filtered ? ['Show ' + object + ' where ' + field + ' is {value}', 'Find ' + object + ' with ' + field + ' {value}']
      : ['List ' + object, 'Show rows from ' + object]
    const fields = filtered ? [field, ...columns.filter((column) => column !== field)].slice(0, 3) : columns.slice(0, 3)
    const plan = count ? { object, aggregates: [{ function: 'count', alias: 'row_count' }] } : {
      object, fields, limit: 10,
      ...(filtered ? { filters: [{ field, op: 'eq', value: '{value}' }] } : {}),
      ...(table.primary_key.length ? { order_by: table.primary_key.slice(0, 8).map((key) => ({ field: key, direction: 'asc' })) } : {}),
    }
    onUse({ id: null, name, phrases: phrases.join('\n'), plan: JSON.stringify(plan, null, 2), enabled: true })
  }

  return <details className="query-starters" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Start from a common query</summary>
    {error ? <p className="notice error" role="alert">{error}</p>
      : !schema ? <p className="subtle">Loading the connection schema…</p>
        : !object ? <p className="subtle">Add readable tables or collections to use a starter.</p>
          : <div className="query-starter-fields">
            <label>Starter<select value={kind} disabled={disabled} onChange={(event) => setKind(event.target.value)}>
              <option value="count">Count rows or documents</option>
              <option value="list">List up to 10 rows or documents</option>
              <option value="filter">Filter by a field value</option>
            </select></label>
            <label>{connection.engine === 'mongodb' ? 'Collection' : 'Table'}
              <select value={object} disabled={disabled} onChange={(event) => { setSelected(event.target.value); setSelectedField('') }}>
                {Object.keys(schema).map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
            {kind === 'filter' && <label>Filter field
              <select value={field} disabled={disabled} onChange={(event) => setSelectedField(event.target.value)}>
                {columns.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>}
            <button className="button secondary" type="button" disabled={disabled || (kind === 'filter' && !field)}
              onClick={useStarter}>Use starter</button>
          </div>}
  </details>
}

function SavedQueryAdministration({ connection }: { connection: Connection }) {
  const base = '/query-reuse/connections/' + connection.id
  const [rows, setRows] = useState<SavedQuery[]>([])
  const [suggestions, setSuggestions] = useState<QuerySuggestion[]>([])
  const [draft, setDraft] = useState(() => emptyDraft(connection))
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    Promise.all([
      api<SavedQuery[]>(base + '/mappings', 'GET', undefined, controller.signal),
      api<QuerySuggestion[]>(base + '/suggestions', 'GET', undefined, controller.signal),
    ]).then(([saved, recent]) => {
      setRows(saved)
      setSuggestions(recent)
    }).catch((reason) => { if (!controller.signal.aborted) setError(errorMessage(reason)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [base])

  function pickSuggestion(index: number) {
    const suggestion = suggestions[index]
    if (!suggestion) return
    setError('')
    setNotice('')
    setDraft({
      id: null, name: suggestion.question.slice(0, 100), phrases: suggestion.question, enabled: true,
      plan: JSON.stringify(suggestion.plan, null, 2),
    })
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setNotice('')
    let plan: unknown
    try { plan = JSON.parse(draft.plan) } catch {
      setError('Enter a valid JSON query plan.')
      return
    }
    setBusy(true)
    try {
      const row = await api<SavedQuery>(base + '/mappings' + (draft.id ? '/' + draft.id : ''), draft.id ? 'PUT' : 'POST', {
        name: draft.name, aliases: draft.phrases.split('\n').map((line) => line.trim()).filter(Boolean),
        plan, enabled: draft.enabled,
      })
      setRows((previous) => [...previous.filter((entry) => entry.id !== row.id), row])
      setDraft(emptyDraft(connection))
      setNotice('Saved query mapping updated.')
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    if (!draft.id) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await api(base + '/mappings/' + draft.id, 'DELETE')
      setRows((previous) => previous.filter((row) => row.id !== draft.id))
      setDraft(emptyDraft(connection))
      setNotice('Saved query mapping removed.')
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }

  return <section className="card">
    <div className="card-heading"><h2>Saved queries</h2><span className="subtle">{connection.name}</span></div>
    {loading ? <p className="empty">Loading saved queries…</p> :
      <form className="settings-form" onSubmit={(event) => void save(event)}>
        <label>Mapping<select value={draft.id ?? ''} disabled={busy} onChange={(event) => {
          const row = rows.find((entry) => entry.id === event.target.value)
          setError('')
          setNotice('')
          setDraft(row ? { id: row.id, name: row.name, phrases: row.aliases.join('\n'), enabled: row.enabled,
            plan: JSON.stringify(row.plan, null, 2) } : emptyDraft(connection))
        }}>
          <option value="">New mapping</option>
          {[...rows].sort((a, b) => b.hit_count - a.hit_count || a.name.localeCompare(b.name)).map((row) =>
            <option key={row.id} value={row.id}>{row.name} · {row.hit_count} {row.hit_count === 1 ? 'match' : 'matches'}</option>)}
        </select></label>
        {suggestions.length > 0 && <label>Use one of my recent reads
          <select value="" disabled={busy} onChange={(event) => {
            if (event.target.value) pickSuggestion(Number(event.target.value))
          }}>
            <option value="">Choose a question</option>
            {suggestions.map((row, index) => <option value={index} key={row.question}>{row.question} · {row.count} runs</option>)}
          </select>
        </label>}
        <StarterQueries connection={connection} disabled={busy} onUse={(starter) => {
          setError('')
          setNotice('Starter loaded. Review the phrases and plan, then save the mapping.')
          setDraft(starter)
        }} />
        <label>Name<input value={draft.name} required maxLength={100} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
        <label>Matching phrases, one per line
          <textarea value={draft.phrases} rows={3} required maxLength={1287} placeholder={'Show orders with status {status}\nList {status} orders'}
            onChange={(event) => setDraft({ ...draft, phrases: event.target.value })} />
        </label>
        <label>Read query plan (JSON)
          <textarea className="query-plan-input" value={draft.plan} rows={6} required spellCheck={false}
            onChange={(event) => setDraft({ ...draft, plan: event.target.value })} />
        </label>
        <p className="subtle">To reuse a value from a phrase, put the same placeholder in a filter value, such as <code>{'"value": "{status}"'}</code>.</p>
        <label className="checkbox"><input type="checkbox" checked={draft.enabled}
          onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })} /> Match questions on this connection</label>
        <div className="model-form-actions">
          <button className="button primary" disabled={busy}>Save mapping</button>
          {draft.id && <button className="button secondary" type="button" disabled={busy} onClick={() => void remove()}>Delete mapping</button>}
        </div>
        {error && <p className="notice error" role="alert">{error}</p>}
        {notice && <p className="notice" role="status">{notice}</p>}
      </form>}
  </section>
}

export function QueryLibrary({ connection, canAdminister }: { connection?: Connection; canAdminister: boolean }) {
  return <div className={canAdminister ? 'settings-grid' : 'about'}>
    {canAdminister && <div className="settings-stack">
      {connection ? <SavedQueryAdministration key={connection.id} connection={connection} />
        : <section className="card empty">Add a database connection in Administration to save reusable queries.</section>}
      <QueryCacheAdministration />
    </div>}
    <section className="card about-card" aria-labelledby="reuse-help">
      <h2 id="reuse-help">How Queryroom skips model calls</h2>
      <ol>
        <li><strong>Saved queries.</strong> Queryroom checks administrator-defined phrases first. One mapping can accept multiple phrases and a typed value, such as <code>Show orders where status is {'{value}'}</code>. Mappings are stored per connection in PostgreSQL and work with Redis disabled.</li>
        <li><strong>Repeat-question cache.</strong> An eligible successful generated read is stored as an encrypted plan. The key includes the exact question, user, connection revision, and schema. The default expiry is 24 hours. Relative-date questions bypass this cache.</li>
        <li><strong>Model.</strong> If neither source produces a valid plan, Queryroom asks the configured model. Every reused plan still goes through validation and preview. Running it fetches fresh data.</li>
      </ol>
      <h3>Save a query people ask often</h3>
      <p>An administrator can choose a recent read or use a starter for counting, listing, or filtering an actual table or collection. Review the JSON plan, enter one matching phrase per line, and click <strong>Save mapping</strong>. Ask a matching question in the Query workspace to see the <strong>Saved query</strong> label. <strong>Performance</strong> shows saved-query and cache hits.</p>
      <h3>Reference guides</h3>
      <ul className="query-library-links">
        <li><a href="https://www.postgresql.org/docs/16/sql-select.html">PostgreSQL SELECT</a></li>
        <li><a href="https://dev.mysql.com/doc/refman/8.4/en/select.html">MySQL SELECT</a></li>
        <li><a href="https://www.mongodb.com/docs/manual/reference/operator/aggregation/match/">MongoDB filters and counting</a></li>
      </ul>
    </section>
  </div>
}
