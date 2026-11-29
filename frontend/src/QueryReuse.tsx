import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { api, errorMessage } from './api'
import type { Connection, QueryCacheSettings, QuerySuggestion, SavedQuery } from './api'

export function QueryCacheAdministration({ onChange }: { onChange: () => void }) {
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
      onChange()
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }

  return <section className="card">
    <div className="card-heading"><h2>Query cache</h2></div>
    {settings ? <form className="settings-form" onSubmit={(event) => void submit(event)}>
      {!settings.available && <p className="subtle">Redis is required to cache plans.</p>}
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

export function SavedQueryAdministration({ connection, onChange }: { connection: Connection; onChange: () => void }) {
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
      onChange()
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
      onChange()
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
