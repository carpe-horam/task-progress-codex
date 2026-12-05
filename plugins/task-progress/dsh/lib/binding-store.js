import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const helper = fileURLToPath(new URL('./binding_store.py', import.meta.url))

/** A retry must reuse operation IDs: a timed-out child may already have committed. */
export function applyBindingOperations(file, operations = []) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.env.TASK_PROGRESS_PYTHON || 'python3', [helper],
      {stdio:['pipe','pipe','pipe'], windowsHide:true})
    let stdout = '', stderr = '', settled = false
    const finish = (error, value) => {
      if (settled) return
      settled = true; clearTimeout(timeout)
      if (error) reject(error); else resolve(value)
    }
    const timeout = setTimeout(() => { child.kill(); finish(new Error('Binding store timed out')) }, 8000)
    child.stdout.on('data', chunk => {
      stdout += chunk
      if (stdout.length > 8 * 1024 * 1024) { child.kill(); finish(new Error('Binding response too large')) }
    })
    child.stderr.on('data', chunk => { if (stderr.length < 4096) stderr += chunk })
    child.on('error', error => finish(error))
    child.on('close', code => {
      if (code !== 0) return finish(new Error(`Binding store failed: ${stderr.trim() || code}`))
      try { finish(null, JSON.parse(stdout)) } catch (error) { finish(error) }
    })
    child.stdin.on('error', () => {})
    child.stdin.end(JSON.stringify({file, operations}))
  })
}
