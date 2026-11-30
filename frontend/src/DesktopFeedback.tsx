import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, api, errorMessage } from './api'

type Sharing = { configured: boolean; enabled: boolean; recorded: boolean }
const SUPPORT = '/desktop/support'
const address = '0testmailnoreply@gmail.com'

export function DesktopFeedback({ canAdminister }: { canAdminister: boolean }) {
  const [sharing, setSharing] = useState<Sharing | null>(null)
  const [message, setMessage] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    api<Sharing>(SUPPORT, 'GET', undefined, controller.signal).then(setSharing).catch((reason) => {
      if (!controller.signal.aborted && !(reason instanceof ApiError && reason.status === 404)) {
        setError(errorMessage(reason))
      }
    })
    return () => controller.abort()
  }, [])

  async function changeConsent(enabled: boolean) {
    setBusy(true)
    setError('')
    try {
      setSharing(await api<Sharing>(SUPPORT + '/install-sharing', 'PUT', { enabled }))
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }

  async function sendFeedback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!sharing?.configured) return
    setNotice('')
    setError('')
    setBusy(true)
    try {
      await api(SUPPORT + '/feedback', 'POST', { message: message.trim() })
      setMessage('')
      setNotice('Feedback sent.')
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(false)
    }
  }

  const draft = 'mailto:' + address + '?subject=Queryroom%20feedback&body=' + encodeURIComponent(message.trim())
  return <>
    <p>Tell us what happened or what would improve Queryroom. Keep credentials and private data out of your message.</p>
    <form className="settings-form feedback-form" onSubmit={(event) => void sendFeedback(event)}>
      <label>Feedback
        <textarea rows={5} value={message} minLength={3} maxLength={2000} required
          onChange={(event) => setMessage(event.target.value)} />
      </label>
      <div className="model-form-actions">
        {sharing?.configured && <button className="button primary" disabled={busy || message.trim().length < 3}>Send feedback</button>}
        <a className="button secondary" href={draft} target="_blank" rel="noopener">Open email draft</a>
      </div>
      <p className="subtle">Email recipient <strong>{address}</strong></p>
      {notice && <p className="notice" role="status">{notice}</p>}
    </form>
    {canAdminister && sharing && <>
      <h3>Optional install count</h3>
      <p>Install reporting shares one randomly generated identifier so this Windows profile is counted once.</p>
      {sharing.configured ? <label className="feedback-consent">
        <input type="checkbox" checked={sharing.enabled} disabled={busy}
          onChange={(event) => void changeConsent(event.target.checked)} />
        Share an anonymous first-use count
      </label> : <p>Install reporting is off. This build has no reporting service configured.</p>}
      {sharing.enabled && sharing.configured && <p role="status">{sharing.recorded ? 'This profile was counted.' : 'The count is pending and will retry on your next launch.'}</p>}
    </>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </>
}
