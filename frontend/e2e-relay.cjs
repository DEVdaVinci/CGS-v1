const { fork } = require('node:child_process')
const { dirname, resolve } = require('node:path')
const { createInterface } = require('node:readline')

if (require.main === module) {
  // Losing the Playwright process closes IPC even if Windows terminates it abruptly.
  process.once('disconnect', () => process.exit(0))
  require(process.argv[2])
} else {
  module.exports = async function startRelay() {
    const relayPath = resolve(process.env.CGS_E2E_RELAY_SCRIPT)
    const url = new URL(process.env.CGS_E2E_URL ?? '')
    if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || !url.port) {
      throw new Error('Set CGS_E2E_URL to the relay URL on 127.0.0.1 with an explicit port.')
    }

    const relay = fork(__filename, [relayPath], {
      cwd: dirname(relayPath),
      execArgv: [],
      stdio: ['ignore', 'pipe', 'inherit', 'ipc'],
      windowsHide: true,
    })
    const closed = new Promise(done => relay.once('close', done))
    const output = createInterface({ input: relay.stdout })
    const stop = async () => {
      if (relay.pid && relay.exitCode === null && relay.signalCode === null) {
        relay.kill('SIGKILL')
      }
      await closed
    }

    let startupTimeout
    try {
      await new Promise((ready, fail) => {
        relay.once('error', fail)
        closed.then(code => fail(new Error(`Browser test relay exited before startup (code ${code}).`)))
        startupTimeout = setTimeout(() => fail(new Error('Browser test relay did not report its port within 30 seconds.')), 30_000)
        output.on('line', line => {
          const reportedPort = /^RELAY_PORT=(\d+)$/.exec(line.trim())?.[1]
          if (!reportedPort) return
          if (reportedPort !== url.port) {
            fail(new Error(`Browser test relay opened port ${reportedPort}; expected ${url.port}.`))
          } else {
            ready()
          }
        })
      })
      return stop
    } catch (error) {
      await stop()
      throw error
    } finally {
      clearTimeout(startupTimeout)
      output.close()
      relay.stdout.resume()
    }
  }
}
