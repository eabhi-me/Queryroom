import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { api, errorMessage } from './api'
import type { ModelSelection, ModelSettings } from './api'

const providers = {
  environment: 'Environment defaults',
  openai: 'OpenAI',
  gemini: 'Google Gemini',
  ollama: 'Ollama (local)',
  compatible: 'OpenAI-compatible',
} as const

const ollamaUrl = 'http://host.docker.internal:11434/v1'

function initialFields(config: ModelSettings, provider: ModelSelection) {
  const profile = provider === 'environment' ? undefined : config.profiles[provider]
  return {
    model: profile?.model ?? (provider === 'openai' ? config.environment_model : ''),
    baseUrl: profile?.base_url ?? (provider === 'ollama' ? ollamaUrl : ''),
  }
}

function ModelForm({ initial, onSaved }: { initial: ModelSettings; onSaved: () => void }) {
  const [settings, setSettings] = useState(initial)
  const [provider, setProvider] = useState(initial.active_provider)
  const [fields, setFields] = useState(() => initialFields(initial, initial.active_provider))
  const [key, setKey] = useState('')
  const [clearKey, setClearKey] = useState(false)
  const [busy, setBusy] = useState<'save' | 'test' | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const profile = provider === 'environment' ? undefined : settings.profiles[provider]
  const custom = provider === 'ollama' || provider === 'compatible'
  const environmentKey = provider === 'openai' && settings.environment_openai_key
  const needsKey = (provider === 'gemini' || provider === 'openai') && !environmentKey && !profile?.has_key
  const activeLabel = settings.effective_provider === 'demo' ? 'Demo examples'
    : settings.effective_provider ? providers[settings.effective_provider] : 'No model configured'

  function changeProvider(value: ModelSelection) {
    setProvider(value)
    setFields(initialFields(settings, value))
    setKey('')
    setClearKey(false)
    setError('')
    setNotice('')
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const submitter = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null
    const action = submitter?.value === 'test' ? 'test' : 'save'
    const payload = {
      provider,
      model: provider === 'environment' ? null : fields.model.trim(),
      base_url: custom ? fields.baseUrl.trim() : null,
      api_key: provider === 'environment' || clearKey ? null : key.trim() || null,
      clear_key: provider !== 'environment' && clearKey,
    }
    setError('')
    setNotice('')
    setBusy(action)
    try {
      if (action === 'test') {
        const tested = await api<{ model: string }>('/llm-settings/test', 'POST', payload)
        setNotice(tested.model + ' generated a valid plan for the test question.')
      } else {
        setSettings(await api<ModelSettings>('/llm-settings', 'PUT', payload))
        setKey('')
        setClearKey(false)
        setNotice('Model settings saved. New queries will use this selection.')
        onSaved()
      }
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setBusy(null)
    }
  }

  return <form className="settings-form" onSubmit={(event) => void submit(event)}>
    <p className="subtle">Active model <strong>{activeLabel}{settings.effective_model && ' · ' + settings.effective_model}</strong></p>
    <fieldset className="model-form-fields" disabled={Boolean(busy)}>
      <label>Provider<select value={provider} onChange={(event) => changeProvider(event.target.value as ModelSelection)}>
        {Object.entries(providers).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      {provider !== 'environment' && <>
        <label>Model ID<input value={fields.model} required maxLength={200}
          placeholder={provider === 'gemini' ? 'Provider model ID, e.g. gemini-4-hydrogen'
            : provider === 'ollama' ? 'Installed model name, e.g. qwen3:4b' : 'Model ID from your provider'}
          onChange={(event) => setFields((previous) => ({ ...previous, model: event.target.value }))} /></label>
        {custom && <label>API base URL<input type="url" value={fields.baseUrl} required maxLength={1000}
          placeholder="http://host.docker.internal:1234/v1"
          onChange={(event) => setFields((previous) => ({ ...previous, baseUrl: event.target.value }))} />
          <span className="subtle">For LM Studio, vLLM, or other servers, enter the OpenAI-compatible base URL reachable from Queryroom.</span>
        </label>}
        <label>API key {custom && '(optional)'}<input type="password" value={key} maxLength={2000} disabled={clearKey}
          autoComplete="new-password" required={needsKey}
          onChange={(event) => setKey(event.target.value)}
          placeholder={profile?.has_key ? 'Leave blank to keep the saved key' : environmentKey ? 'Leave blank to use the environment key' : 'Enter the provider API key'} /></label>
        {profile?.has_key && (custom || environmentKey) && <label className="checkbox">
          <input type="checkbox" checked={clearKey} onChange={(event) => { setClearKey(event.target.checked); setKey('') }} />
          Clear the saved key
        </label>}
      </>}
      <div className="model-form-actions">
        <button className="button primary" type="submit" value="save">{busy === 'save' ? 'Saving…' : 'Save model'}</button>
        {(provider !== 'environment' || settings.environment_openai_key) &&
          <button className="button secondary" type="submit" value="test">{busy === 'test' ? 'Testing…' : 'Test model'}</button>}
      </div>
    </fieldset>
    {error && <p className="notice error" role="alert">{error}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
  </form>
}

export function ModelAdministration({ onSaved }: { onSaved: () => void }) {
  const [settings, setSettings] = useState<ModelSettings | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    setError('')
    api<ModelSettings>('/llm-settings', 'GET', undefined, abort.signal).then(setSettings).catch((reason) => {
      if (!abort.signal.aborted) setError(errorMessage(reason))
    })
    return () => abort.abort()
  }, [refresh])
  return <section className="card">
    <div className="card-heading">
      <h2>Query model</h2>
      {error && <button className="button quiet small" onClick={() => setRefresh((current) => current + 1)}>Retry</button>}
    </div>
    {error ? <p className="notice error" role="alert">{error}</p> : settings
      ? <ModelForm initial={settings} onSaved={onSaved} />
      : <p className="empty">Loading model settings…</p>}
  </section>
}
