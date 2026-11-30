import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, api, errorMessage } from './api'
import type { Connection, Run, User } from './api'
import { About } from './About'
import { Approvals, History, Performance, Settings } from './Management'
import { QueryWorkspace } from './Query'
import { QueryLibrary } from './QueryReuse'

type View = 'query' | 'history' | 'approvals' | 'metrics' | 'library' | 'settings' | 'about'
const views: { id: View; label: string; icon: string; title: string; description: string }[] = [
  { id: 'query', label: 'Query workspace', icon: '⌘', title: 'Query workspace', description: 'Ask questions and explore your database.' },
  { id: 'history', label: 'History', icon: '◷', title: 'Query history', description: 'Review your generated queries and execution outcomes.' },
  { id: 'approvals', label: 'Approvals', icon: '✓', title: 'Approvals', description: 'Review pending changes and track your requests.' },
  { id: 'metrics', label: 'Performance', icon: '▥', title: 'Performance', description: 'Track query latency and execution outcomes.' },
  { id: 'library', label: 'Query library', icon: '≡', title: 'Query library', description: 'Reuse common queries and reduce model calls.' },
  { id: 'settings', label: 'Administration', icon: '⚙', title: 'Administration', description: 'Manage the query model, database connections, and access.' },
  { id: 'about', label: 'About', icon: 'ⓘ', title: 'About Queryroom', description: 'Learn how to query, connect, and configure your databases.' },
]

function Brand() {
  return <div className="brand"><span className="brand-icon" aria-hidden="true"><i /><i /><i /></span><span>Queryroom</span></div>
}

function SignIn({ onLogin, startupError }: { onLogin: (user: User) => void; startupError: string }) {
  const [error, setError] = useState(startupError)
  const [busy, setBusy] = useState(false)
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setBusy(true)
    const form = new FormData(event.currentTarget)
    try {
      onLogin(await api<User>('/session', 'POST', { username: form.get('username'), password: form.get('password') }))
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }
  return <main className="signin">
    <div className="signin-brand"><Brand /></div>
    <form className="card signin-card" onSubmit={(event) => void login(event)}>
      <h1>Sign in</h1>
      <p>Access your database workspace.</p>
      <label>Username<input name="username" autoComplete="username" required maxLength={64} /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required maxLength={200} /></label>
      {error && <p className="notice error" role="alert">{error}</p>}
      <button className="button primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
  </main>
}

function Workspace({ user, onLogout }: { user: User; onLogout: () => void }) {
  const [tab, setTab] = useState<View>('query')
  const [connections, setConnections] = useState<Connection[]>([])
  const [loaded, setLoaded] = useState(false)
  const [selected, setSelected] = useState('')
  const [initialRun, setInitialRun] = useState<Run | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const changed = useCallback(() => setRefresh((value) => value + 1), [])

  const loadConnections = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await api<Connection[]>('/connections', 'GET', undefined, signal)
      setConnections(data)
      setSelected((current) => data.some((item) => item.id === current) ? current
        : data.find((item) => user.is_admin || item.roles.includes('reader') || item.roles.includes('requester'))?.id ?? data[0]?.id ?? '')
      setLoaded(true)
    } catch (reason) {
      if (signal?.aborted) return
      if (reason instanceof ApiError && reason.status === 401) onLogout()
      else setError(errorMessage(reason))
    }
  }, [onLogout, user.is_admin])

  useEffect(() => {
    const controller = new AbortController()
    void loadConnections(controller.signal)
    return () => controller.abort()
  }, [loadConnections])

  const connection = connections.find((item) => item.id === selected)
  const canRead = Boolean(connection && (user.is_admin || connection.roles.some((role) => role !== 'approver')))
  const canApprove = connections.some((item) => item.roles.includes('approver'))
  const current = views.find((view) => view.id === tab)!
  const nav = views.filter((view) => view.id !== 'settings' || user.is_admin)

  async function openRun(run: Run) {
    try {
      const saved = await api<Run>('/queries/' + run.id)
      setInitialRun(saved)
      setSelected(saved.connection_id)
      setTab('query')
    } catch (reason) {
      setError(errorMessage(reason))
    }
  }

  async function signOut() {
    try {
      await api('/session', 'DELETE')
      onLogout()
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) onLogout()
      else setError(errorMessage(reason))
    }
  }

  return <div className="layout">
    <aside className="sidebar">
      <Brand />
      <nav aria-label="Workspace">
        {nav.map((view) => <button key={view.id} className={'nav-button ' + (tab === view.id ? 'active' : '')}
          aria-current={tab === view.id ? 'page' : undefined} onClick={() => {
            setTab(view.id); setError('')
            if (view.id === 'query' && tab !== 'query') setInitialRun(null)
          }}><span className="nav-icon" aria-hidden="true">{view.icon}</span>{view.label}</button>)}
      </nav>
      <div className="sidebar-footer">
        <span className="avatar" aria-hidden="true">{user.username.slice(0, 2).toUpperCase()}</span>
        <div className="identity"><strong>{user.username}</strong><span>{user.is_admin ? 'Administrator' : canApprove ? 'Approver' : 'Workspace user'}</span></div>
        <button className="signout" type="button" onClick={() => void signOut()}>Sign out</button>
      </div>
    </aside>
    <main className="main">
      <header className={tab === 'about' ? 'topbar about-topbar' : 'topbar'}>
        <div className="breadcrumbs">Workspace <span>/</span> <strong>{current.label}</strong></div>
        {connections.length > 0 && tab !== 'approvals' && tab !== 'about' && (tab !== 'library' || user.is_admin) && <label className="connection-picker">
          <span>Connection</span>
          <select value={selected} onChange={(event) => { setSelected(event.target.value); setInitialRun(null) }}>
            {connections.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>}
      </header>
      <div className="content">
        <header className="page-heading"><h1>{current.title}</h1><p>{current.description}</p></header>
        {error && <p className="notice error" role="alert">{error}</p>}
        {user.desktop_storage === 'fallback' &&
          <p className="notice">The configured PostgreSQL workspace is unavailable. You’re using the separate local workspace. Reopen Queryroom after PostgreSQL is available.</p>}
        {tab === 'query' && connection && canRead &&
          <QueryWorkspace key={connection.id + ':' + (initialRun?.id ?? '')} connection={connection} initialRun={initialRun}
            onChange={changed} onOpenApprovals={() => setTab('approvals')} />}
        {tab === 'history' && connection && canRead && <History connection={connection} refresh={refresh} onOpen={(run) => void openRun(run)} />}
        {tab === 'metrics' && connection && <Performance connection={connection} refresh={refresh} />}
        {tab === 'approvals' && <Approvals connections={connections} refresh={refresh} onChange={changed} />}
        {tab === 'library' && <QueryLibrary connection={connection} canAdminister={user.is_admin} />}
        {tab === 'about' && <About canAdminister={user.is_admin} onOpenQuery={() => {
          setInitialRun(null); setTab('query')
        }} onOpenAdministration={() => setTab('settings')} />}
        {tab === 'settings' && <Settings key={selected} connections={connections} active={connection} localWorkspace={Boolean(user.desktop_storage)}
          onAccessChange={() => void loadConnections()} onDeleted={(item) => {
          setConnections((previous) => previous.filter((entry) => entry.id !== item.id))
          void loadConnections()
        }} onSaved={(item) => {
          setConnections((previous) => [...previous.filter((entry) => entry.id !== item.id), item])
          setSelected(item.id)
          void loadConnections()
        }} />}
        {['query', 'history', 'metrics'].includes(tab) && loaded && !connection &&
          <section className="card empty large">No database connections are available.
            {user.is_admin && <button className="button primary" onClick={() => setTab('settings')}>Add a connection</button>}
          </section>}
        {['query', 'history'].includes(tab) && connection && !canRead &&
          <section className="card empty large">Your role on this connection is limited to approvals.
            <button className="button secondary" onClick={() => setTab('approvals')}>Open approvals</button>
          </section>}
      </div>
    </main>
  </div>
}

export function App() {
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const logout = useCallback(() => setUser(null), [])
  useEffect(() => {
    const controller = new AbortController()
    api<User>('/session', 'GET', undefined, controller.signal).then(setUser).catch((reason) => {
      if (!controller.signal.aborted && !(reason instanceof ApiError && reason.status === 401)) setError(errorMessage(reason))
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [])
  if (loading) return <main className="signin"><div className="signin-brand"><Brand /></div><p role="status">Loading workspace…</p></main>
  return user ? <Workspace user={user} onLogout={logout} /> : <SignIn onLogin={setUser} startupError={error} />
}
