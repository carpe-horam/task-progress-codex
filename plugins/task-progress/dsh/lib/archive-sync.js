/** Synchronize only archive evidence tied to a verified host Session ID. */
export function startArchiveSync(ctx, bridge, bindings, reload) {
  const active = new Map()
  let reconciling = null
  const read = async () => reload ? await reload() : bindings
  const syncWith = async (hostSession, current) => {
    const taskSessions = current.get(hostSession)
    if (!taskSessions) return
    for (const taskSession of taskSessions) {
      try {
        await bridge.raw.request({jsonrpc:'2.0', id:0, method:'task-progress/sync-host-archive',
          params:{session_id:taskSession, host_session_id:hostSession}})
      } catch (error) {
        ctx.logger?.debug?.(`dsh-task-progress: archive sync failed: ${String(error)}`)
      }
    }
  }
  const sync = hostSession => {
    if (active.has(hostSession)) return active.get(hostSession)
    const run = (async () => {
      try { await syncWith(hostSession, await read()) }
      catch (error) { ctx.logger?.debug?.(`dsh-task-progress: binding read failed: ${String(error)}`) }
    })().finally(() => active.delete(hostSession))
    active.set(hostSession, run)
    return run
  }
  if (typeof ctx.on === 'function')
    ctx.on('workspace/session-archived', ({sessionId}) => { void sync(sessionId) }, {global:true})
  const reconcile = () => {
    if (reconciling) return reconciling
    reconciling = (async () => {
      try {
        const archived = ctx.get?.('workspaceRegistry')?.archivedSessionIds
        if (!Array.isArray(archived)) return
        // One database read and bounded serial RPCs per pass, even for a wide archive.
        const current = await read()
        for (const id of archived) await syncWith(id, current)
      } catch (error) {
        ctx.logger?.debug?.(`dsh-task-progress: archive reconciliation unavailable: ${String(error)}`)
      }
    })().finally(() => { reconciling = null })
    return reconciling
  }
  void reconcile()
  // Registry availability can lag plugin activation; retry shortly after startup
  // and periodically thereafter without making it a required host dependency.
  const startup = setTimeout(() => void reconcile(), 5000)
  startup.unref?.()
  const timer = setInterval(() => void reconcile(), 60000)
  timer.unref?.()
  ctx.effect(() => () => { clearTimeout(startup); clearInterval(timer) })
  return {sync, reconcile}
}
