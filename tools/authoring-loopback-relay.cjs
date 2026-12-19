// Docker Desktop may suppress the host port on an internal network.
// Forward only the local browser port to this explicitly named CGS API.
const net = require('node:net')
const { spawn } = require('node:child_process')

const container = process.env.CGS_AUTHORING_RELAY_CONTAINER || process.argv[2]
const port = Number(process.env.CGS_AUTHORING_RELAY_PORT || process.argv[3])
if (!/^cgs-authoring-[a-z0-9-]+-api-1$/.test(container || '') || !Number.isInteger(port) || port < 1024 || port > 65535) {
  throw new Error('Expected a dedicated authoring API container and loopback port.')
}

const bridge = String.raw`
import os, select, socket
with socket.create_connection(("127.0.0.1", 8000), timeout=10) as remote:
    remote.settimeout(None)
    inputs = [0, remote]
    while remote in inputs:
        ready, _, _ = select.select(inputs, [], [], 120)
        if not ready:
            break
        if 0 in ready:
            data = os.read(0, 65536)
            if not data:
                inputs.remove(0)
                remote.shutdown(socket.SHUT_WR)
            else:
                remote.sendall(data)
        if remote in ready:
            data = remote.recv(65536)
            if not data:
                break
            while data:
                data = data[os.write(1, data):]
`
const server = net.createServer(socket => {
  const child = spawn('docker', ['exec', '-i', container, 'python', '-u', '-c', bridge], {
    stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true,
  })
  const dispose = () => { if (child.exitCode === null) child.kill() }
  socket.pipe(child.stdin)
  child.stdout.pipe(socket)
  socket.on('error', dispose)
  socket.on('close', dispose)
  child.stdin.on('error', () => socket.destroy())
  child.on('error', () => socket.destroy())
  child.on('close', () => socket.end())
})
server.listen(port, '127.0.0.1', () => {
  console.log('RELAY_PORT=' + port)
  console.log('RELAY_PID=' + process.pid)
})
