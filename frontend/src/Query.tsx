import { useEffect, useState } from 'react'
import type { Connection, Run, Schema } from './api'
import { api, cell, engineNames, errorMessage } from './api'

export function Status({ value }: { value: string }) {
  return <span className={'status status-' + value} title={value}>{value.replaceAll('_', ' ')}</span>
}

export function Preview({ run }: { run: Run }) {
  const { preview } = run
  if (!preview) return null
  return <div className="preview-content">
    <pre className="code">{preview.statement}</pre>
    {Object.keys(preview.parameters).length > 0 &&
      <details className="parameters"><summary>Query parameters</summary><pre>{JSON.stringify(preview.parameters, null, 2)}</pre></details>}
    {preview.before !== undefined &&
      <details className="parameters" open><summary>Record before change</summary><pre>{preview.before ? JSON.stringify(preview.before, null, 2) : 'No existing record'}</pre></details>}
  </div>
}

function Results({ run }: { run: Run }) {
  if (!run.rows) return null
  const keys = [...new Set(run.rows.flatMap(Object.keys))]
  return <section className="card results">
    <div className="card-heading">
      <h2>Results</h2>
      <span className="subtle">{run.rows.length} {run.rows.length === 1 ? 'row' : 'rows'} · {run.execution_ms} ms</span>
    </div>
    {run.rows.length === 0 ? <div className="empty">The query returned no rows.</div> :
      <div className="table-wrap">
        <table>
          <thead><tr>{keys.map((key) => <th scope="col" key={key}>{key}</th>)}</tr></thead>
          <tbody>{run.rows.map((row, index) =>
            <tr key={index}>{keys.map((key) => <td key={key}>{cell(row[key])}</td>)}</tr>)}</tbody>
        </table>
      </div>}
    {run.truncated && <p className="table-note">The result reached the row or response size limit.</p>}
  </section>
}

function SchemaPanel({ connection, onLoaded }: { connection: Connection; onLoaded: (value: Schema) => void }) {
  const [schema, setSchema] = useState<Schema | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    setSchema(null)
    setError('')
    api<Schema>('/connections/' + connection.id + '/schema' + (refresh ? '?refresh=true' : ''), 'GET', undefined, abort.signal)
      .then((catalog) => { if (!abort.signal.aborted) { setSchema(catalog); onLoaded(catalog) } })
      .catch((reason) => { if (!abort.signal.aborted) setError(errorMessage(reason)) })
    return () => abort.abort()
  }, [connection.id, refresh, onLoaded])
  return <aside className="card schema">
    <div className="card-heading">
      <h2>Schema</h2>
      <button className="button quiet small" onClick={() => setRefresh((value) => value + 1)}>Refresh</button>
    </div>
    <div className="schema-scope">{engineNames[connection.engine]} <span>/</span> {connection.namespace}</div>
    {error && <p className="notice error">{error}</p>}
    {!schema && !error && <p className="empty">Inspecting database…</p>}
    {schema && Object.keys(schema).length === 0 &&
      <p className="empty">{connection.include_all_objects ? 'No readable tables or collections were found.' : 'No configured fields were found.'}</p>}
    {schema && Object.entries(schema).map(([name, details]) =>
      <details className="schema-object" key={name} open>
        <summary>{name}<span>{Object.keys(details.fields).length}</span></summary>
        <ul>{Object.entries(details.fields).map(([field, info]) =>
          <li key={field}><span title={field}>{field}{details.primary_key.includes(field) && <small>PK</small>}</span>
            <span title={info.type}>{info.type.toLowerCase()}</span></li>)}</ul>
      </details>)}
  </aside>
}

const examples = ['Show the latest orders', 'How many orders are there?', 'Show total sales by status']

type QueryEditor = {
  format: 'sql' | 'plan'
  sql: string
  parameters: string
  plan: string
  sourceRunId: string | null
}

const sourceLabels = { cache: 'Cached plan', saved: 'Saved query', model: '', manual: 'Manual query', edited: 'Edited query' }

function blankEditor(connection: Connection, schema: Schema): QueryEditor {
  const objects = connection.include_all_objects
    ? Object.entries(schema).map(([name, object]) => [name, Object.keys(object.fields)] as const)
    : Object.entries(connection.objects)
  const [table, fields] = objects[0] ?? [connection.engine === 'mongodb' ? 'collection_name' : 'table_name', []]
  return {
    format: connection.engine === 'mongodb' ? 'plan' : 'sql',
    sql: '', parameters: '{}', sourceRunId: null,
    plan: JSON.stringify({ object: table, fields: fields.slice(0, 3), limit: 25 }, null, 2),
  }
}

function jsonObject(text: string, label: string): object {
  try {
    const value: unknown = JSON.parse(text)
    if (value && typeof value === 'object' && !Array.isArray(value)) return value
  } catch {
    throw new Error(label + ' must be a valid JSON object.')
  }
  throw new Error(label + ' must be a valid JSON object.')
}

export function QueryWorkspace({ connection, initialRun, onChange, onOpenApprovals }: {
  connection: Connection
  initialRun: Run | null
  onChange: () => void
  onOpenApprovals: () => void
}) {
  const [question, setQuestion] = useState(initialRun?.question ?? '')
  const [run, setRun] = useState<Run | null>(initialRun)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [editor, setEditor] = useState<QueryEditor | null>(null)
  const [schema, setSchema] = useState<Schema>({})
  const [validated, setValidated] = useState(false)
  const canWrite = connection.write_enabled && connection.roles.includes('requester')
  const hasPreview = Boolean(run && (!editor || validated))

  function updateEditor(values: Partial<QueryEditor>) {
    setEditor((current) => current && { ...current, ...values })
    setValidated(false)
    setError('')
    setNote('')
  }

  function chooseMode(manual: boolean) {
    setEditor(manual ? blankEditor(connection, schema) : null)
    setValidated(false)
    setError('')
    setNote('')
  }

  async function editQuery() {
    if (!run?.preview) return
    setBusy('Opening editor…')
    setError('')
    setNote('')
    try {
      const data = await api<{ plan: object }>('/queries/' + run.id + '/editor')
      setEditor({
        ...blankEditor(connection, schema), sql: run.preview.statement,
        parameters: JSON.stringify(run.preview.parameters, null, 2),
        plan: JSON.stringify(data.plan, null, 2), sourceRunId: run.id,
      })
      setValidated(false)
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy('')
    }
  }

  async function validateEditor() {
    if (!editor) return
    setBusy('Validating…')
    setError('')
    setNote('')
    try {
      const payload = editor.format === 'sql' ? {
        format: 'sql', statement: editor.sql.trim(),
        parameters: jsonObject(editor.parameters || '{}', 'SQL parameters'), source_run_id: editor.sourceRunId,
      } : {
        format: 'plan', plan: jsonObject(editor.plan, 'Query plan'), source_run_id: editor.sourceRunId,
      }
      const draft = await api<Run>('/connections/' + connection.id + '/manual-query', 'POST', payload)
      setRun(draft)
      setValidated(true)
      onChange()
    } catch (reason) {
      setValidated(false)
      setError(errorMessage(reason))
    } finally {
      setBusy('')
    }
  }

  async function generate() {
    if (question.trim().length < 3) return
    setError('')
    setNote('')
    setBusy('Generating…')
    setRun(null)
    try {
      const data = await api<Run | { clarification: string }>('/connections/' + connection.id + '/queries', 'POST', { question })
      if ('clarification' in data) setNote(data.clarification)
      else {
        setRun(data)
        onChange()
      }
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy('')
    }
  }

  async function submit() {
    if (!run || !hasPreview) return
    const read = run.operation === 'select'
    setBusy(read ? 'Running…' : 'Submitting…')
    setError('')
    setNote('')
    const path = '/queries/' + run.id
    try {
      const result = await api<Run>(path + (read ? '/run' : '/request-approval'), 'POST')
      setRun({ ...result, question: run.question })
      if (!read) setNote('Sent to the approval inbox. A different approver must review this change.')
      onChange()
    } catch (reason) {
      setError(errorMessage(reason))
      api<Run>(path).then(setRun).catch(() => undefined)
      onChange()
    } finally {
      setBusy('')
    }
  }

  return <div className="query-grid">
    <div className="query-main">
      <form className="card composer" onSubmit={(event) => {
        event.preventDefault()
        if (editor) void validateEditor()
        else void generate()
      }}>
        <div className="card-heading">
          <div className="query-modes" role="group" aria-label="Query input mode">
            <button className="button quiet small" type="button" aria-pressed={!editor}
              disabled={Boolean(busy)} onClick={() => { if (editor) chooseMode(false) }}>Ask a question</button>
            <button className="button quiet small" type="button" aria-pressed={Boolean(editor)}
              disabled={Boolean(busy)} onClick={() => { if (!editor) chooseMode(true) }}>Manual query</button>
          </div>
          <span className={'mode ' + (canWrite ? 'mode-write' : '')}>{canWrite ? 'Writes require approval' : 'Read only'}</span>
        </div>
        {editor ? <>
          <div className="manual-inputs">
            {editor.sourceRunId && <p className="subtle">Validate your edits to create a new draft.</p>}
            {connection.engine !== 'mongodb' && <label>Editor format
              <select value={editor.format} disabled={Boolean(busy)}
                onChange={(event) => updateEditor({ format: event.target.value as QueryEditor['format'] })}>
                <option value="sql">SQL</option><option value="plan">Query plan (JSON)</option>
              </select>
            </label>}
            {editor.format === 'sql' ? <>
              <label>SQL statement<textarea className="query-plan-input" value={editor.sql} rows={7}
                onChange={(event) => updateEditor({ sql: event.target.value })} disabled={Boolean(busy)}
                required maxLength={16000} spellCheck={false} placeholder="SELECT id, status FROM orders WHERE id = 2" /></label>
              <details className="parameters" open={editor.parameters.trim() !== '{}'}>
                <summary>Named SQL parameters</summary>
                <label>Values (JSON)<textarea className="query-plan-input" value={editor.parameters} rows={3}
                  onChange={(event) => updateEditor({ parameters: event.target.value })} disabled={Boolean(busy)}
                  spellCheck={false} placeholder={'{"id": 2}'} /></label>
              </details>
            </> : <label>{connection.engine === 'mongodb' ? 'MongoDB query plan (JSON)' : 'Query plan (JSON)'}
              <textarea className="query-plan-input" value={editor.plan} rows={10}
                onChange={(event) => updateEditor({ plan: event.target.value })} disabled={Boolean(busy)}
                spellCheck={false} required />
            </label>}
          </div>
          <div className="composer-actions">
            <span>Review the validated preview before running the query.</span>
            <button className="button primary" disabled={Boolean(busy) || !(editor.format === 'sql' ? editor.sql.trim() : editor.plan.trim())}>
              {busy === 'Validating…' ? busy : 'Validate & preview'}
            </button>
          </div>
        </> : <>
        <textarea id="question" aria-label="Question" placeholder="What would you like to find out?" value={question} maxLength={2000}
          onChange={(event) => setQuestion(event.target.value)} rows={4} />
        <div className="composer-actions">
          <span>Review the generated query before running it.</span>
          <button className="button primary" disabled={Boolean(busy) || question.trim().length < 3}>
            {busy === 'Generating…' ? busy : 'Generate query'} <span aria-hidden="true">→</span>
          </button>
        </div>
        {connection.objects.orders?.includes('total') && <div className="examples">
          {[...examples, ...(canWrite ? ['Change order 2 status to shipped'] : [])].map((example) =>
            <button className="example" type="button" key={example} onClick={() => setQuestion(example)}>{example}</button>)}
        </div>}
        </>}
      </form>
      {error && <p className="notice error" role="alert">{error}</p>}
      {note && <div className="notice" role="status">{note}{run?.status === 'pending' &&
        <> <button className="link-button" onClick={onOpenApprovals}>Open approvals</button></>}</div>}
      <section className="card output">
        <div className="card-heading"><h2>Query preview</h2>{run && hasPreview && <Status value={run.status} />}</div>
        {run && hasPreview ? <>
          <Preview run={run} />
          <div className="output-actions">
            <span className="subtle">{sourceLabels[run.plan_source] && sourceLabels[run.plan_source] + ' · '}{run.generation_ms} ms to prepare</span>
            <div className="model-form-actions">
              {run.preview && <button className="button secondary" onClick={() => void editQuery()} disabled={Boolean(busy)}>
                {busy === 'Opening editor…' ? busy : 'Edit query'}
              </button>}
              {run.status === 'draft' && <button className="button primary" onClick={() => void submit()} disabled={Boolean(busy)}>
                {(busy === 'Running…' || busy === 'Submitting…') ? busy : run.operation === 'select' ? 'Run query' : 'Request approval'}
              </button>}
            </div>
          </div>
        </> : <div className="empty large">{editor ? 'Validate your query to see the preview.' : 'Your generated query will appear here.'}</div>}
      </section>
      {run && hasPreview && <Results run={run} />}
    </div>
    <SchemaPanel connection={connection} onLoaded={setSchema} />
  </div>
}
