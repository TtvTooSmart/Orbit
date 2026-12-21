'use strict'

const field = id => document.getElementById(id)
const answer = field('answer'), entry = field('entry'), model = field('model')
const statusLine = field('status'), send = field('send')
const secret = location.hash.slice(1)
history.replaceState(null, '', '/')
let active = null, turns = [], loading = false, preview = false, selected = ''

async function ask(op, data = {}) {
  const response = await fetch('/api/' + op, {
    method: 'POST',
    headers: {'X-Desk': secret, 'Content-Type': 'application/json'},
    body: JSON.stringify(data)
  })
  if (!response.ok) throw Error((await response.json()).error || 'Could not reach Orbit.')
  return response
}

const playback = new window.ReplyReader(item => {
  const follow = answer.scrollHeight - answer.scrollTop - answer.clientHeight < 80
  item.output.data = playback.text(item)
  if (follow) answer.scrollTop = answer.scrollHeight
  showRate(item)
})

function showRate(item) {
  field('reveal').hidden = !playback.waiting
  const rate = item.tps ? (item.final ? '' : '≈ ') + item.tps.toFixed(1) + ' tk/s' : ''
  field('rate').textContent = playback.waiting ? (rate ? 'Reading · ' + rate : 'Reading') : rate
}

function controls() {
  model.disabled = !!active || loading || !model.value
  field('refresh').disabled = !!active || loading
  field('clear').disabled = !!active || loading || answer.hidden
  send.textContent = active ? 'Stop' : 'Send'
  send.disabled = active ? !active.started || active.stopping : loading || !model.value || !entry.value.trim()
}

function clearChat() {
  playback.reset()
  turns = []
  answer.replaceChildren()
  answer.hidden = true
  field('empty').hidden = false
  entry.value = ''
  showRate({})
  statusLine.textContent = preview ? 'Preview' : 'Temporary chat'
  controls()
  entry.focus()
}

async function loadChoices() {
  if (active || loading) return
  loading = true
  controls()
  try {
    const config = await (await ask('quick')).json()
    preview = config.offline
    model.replaceChildren()
    for (const name of config.models) model.add(new Option(name, name))
    if (config.models.includes(selected)) model.value = selected
    if (!model.value) model.add(new Option('No local models', ''))
    if (selected && model.value !== selected) clearChat()
    selected = model.value
    field('hint').textContent = preview ? 'Try a sample reply without running a model.'
      : model.value ? 'Ask a local model. This chat stays in this tab.'
      : 'Install a model in Ollama, then refresh the list.'
    statusLine.textContent = preview ? 'Preview' : model.value ? 'Local · Temporary chat' : 'No models found'
  } catch (error) {
    model.replaceChildren(new Option('Unavailable', ''))
    field('hint').textContent = 'Start Ollama, then refresh the model list.'
    statusLine.textContent = error.message
  } finally {
    loading = false
    controls()
    entry.focus()
  }
}

function line(label, content) {
  const row = document.createElement('article')
  const author = document.createElement('strong'), text = document.createElement('p')
  if (label === 'You') row.className = 'user'
  author.textContent = label
  text.append(document.createTextNode(content))
  row.append(author, text)
  answer.append(row)
  return text.firstChild
}

async function* events(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  try {
    for (;;) {
      const {value, done} = await reader.read()
      const lines = (buffer + (value || '')).split('\n')
      buffer = done ? '' : lines.pop()
      for (const line of lines) if (line.trim()) yield JSON.parse(line)
      if (done) return
    }
  } finally {
    reader.releaseLock()
  }
}

async function submit() {
  if (active) {
    if (!active.started || active.stopping) return
    const run = active
    run.stopping = true
    controls()
    try {
      await ask('stop', {runId: run.id})
    } catch (error) {
      if (active === run) {
        statusLine.textContent = error.message
        run.stopping = false
        controls()
      }
    }
    return
  }
  const prompt = entry.value.trim()
  if (!prompt || !model.value || loading) return
  playback.reveal()
  active = {id: crypto.randomUUID(), started: false, stopping: false}
  entry.value = ''
  field('empty').hidden = true
  answer.hidden = false
  line('You', prompt)
  const item = {output: line(model.value, ''), content: ''}
  const pace = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : 18
  statusLine.textContent = 'Generating…'
  showRate(item)
  controls()
  answer.scrollTop = answer.scrollHeight
  try {
    const response = await ask('run', {runId: active.id, model: model.value, prompt, history: turns})
    for await (const event of events(response)) {
      if (event.type === 'start') {
        active.started = true
        controls()
      } else if (event.type === 'error') {
        throw Error(event.error)
      } else if (event.type === 'stopped') {
        playback.reveal()
        statusLine.textContent = 'Stopped'
        if (!item.content) item.output.data = 'Stopped before the first word.'
        return
      } else if (event.type === 'delta') {
        const follow = answer.scrollHeight - answer.scrollTop - answer.clientHeight < 80
        item.content += event.text
        playback.feed(item, pace)
        if (!playback.pending) {
          item.output.data = item.content
          if (follow) answer.scrollTop = answer.scrollHeight
        }
      } else if (event.type === 'speed') {
        item.tps = event.tps
        showRate(item)
      } else if (event.type === 'done') {
        const {text, tokens, tps, limited} = event.result
        Object.assign(item, {content: text, tokens, tps, final: true})
        turns = [...turns.slice(-4), {role: 'user', content: prompt}, {role: 'assistant', content: text}]
        playback.feed(item, pace, true)
        item.output.data = playback.text(item)
        showRate(item)
        statusLine.textContent = limited ? 'Output limit reached' : preview ? 'Preview complete' : 'Reply complete'
        return
      }
    }
    throw Error('The stream was interrupted.')
  } catch (error) {
    playback.reset()
    showRate({})
    item.output.data = item.content || 'No reply.'
    statusLine.textContent = error.message
    if (!entry.value) entry.value = prompt
  } finally {
    active = null
    controls()
    entry.focus()
  }
}

field('clear').onclick = clearChat
field('reveal').onclick = () => { playback.reveal(); entry.focus() }
field('refresh').onclick = loadChoices
model.onchange = () => { selected = model.value; clearChat() }
document.querySelector('form').onsubmit = event => { event.preventDefault(); submit() }
entry.oninput = controls
entry.onkeydown = event => {
  if (!active && event.key === 'Enter' && !event.isComposing && !event.shiftKey) {
    event.preventDefault()
    submit()
  }
}
window.addEventListener('pagehide', () => {
  if (!active) return
  fetch('/api/stop', {
    method: 'POST', keepalive: true, headers: {'X-Desk': secret, 'Content-Type': 'application/json'},
    body: JSON.stringify({runId: active.id})
  }).catch(() => {})
})
loadChoices()
