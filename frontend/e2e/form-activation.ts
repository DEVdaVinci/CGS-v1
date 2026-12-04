import { expect, type Locator, type Page, type TestInfo } from '@playwright/test'
import { mkdir, writeFile } from 'node:fs/promises'

type Input = 'pointer' | 'keyboard'
type Probe = { label: string; form: Locator; usable: Locator; trigger: Locator; verify: () => Promise<void> }

const depth = process.env.CGS_E2E_FORM_ACTIVATION === 'matrix' ? 10 : process.env.CGS_E2E_FORM_ACTIVATION === 'pilot' ? 1 : 0
const inputOverride = process.env.CGS_E2E_FORM_INPUT
export const journeyInput = inputOverride === 'pointer' || inputOverride === 'keyboard' ? inputOverride : undefined
export const activationDiagnostic = depth > 0

export async function activate(button: Locator, input: Input) {
  if (input === 'keyboard') {
    await button.press('Enter')
    return
  }
  // Scrolling can move the button after the driver's initial location sample.
  await button.scrollIntoViewIfNeeded()
  await expect.poll(() => button.evaluate(async element => {
    const before = element.getBoundingClientRect()
    await new Promise(requestAnimationFrame)
    await new Promise(requestAnimationFrame)
    const bounds = element.getBoundingClientRect()
    const target = document.elementFromPoint(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2)
    return bounds.x === before.x && bounds.y === before.y && bounds.width === before.width
      && bounds.height === before.height && target !== null && element.contains(target)
  }), { timeout: 1000 }).toBe(true)
  await button.click()
}

export async function submitEditor(page: Page, wiki: string, form: Locator, button: Locator, input: Input) {
  const submissions: string[] = []
  function count(request: import('@playwright/test').Request) {
    if (request.method() === 'POST' && new URL(request.url()).pathname === wiki + '/changes') {
      submissions.push(request.headers()['idempotency-key'] ?? '')
    }
  }
  page.on('request', count)
  try {
    await activate(button, input)
    await expect(form).toHaveCount(0)
    expect(submissions).toHaveLength(1)
    expect(submissions[0]).toMatch(/^[0-9a-f-]{36}$/)
  } finally { page.off('request', count) }
}

export async function inspectActivation(page: Page, info: TestInfo, wiki: string, probe: Probe) {
  if (!depth) return
  const stock = await page.request.get(wiki)
  expect(stock.ok()).toBeTruthy()
  const edit = (await stock.json()).edit_counter
  const params = new URL(page.url()).searchParams
  const refreshRoute = wiki + (params.has('entry') ? '/entries/' + params.get('entry') : params.get('section') === 'timeline' ? '/timeline' : '')
  const events = ['pointerdown', 'pointerup', 'click', 'keydown']
  const samples: unknown[] = []
  const failed: string[] = []
  const errors: string[] = []
  const changeRequests: string[] = []
  const pageError = (error: Error) => errors.push(error.message)
  const submitted = (request: import('@playwright/test').Request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === wiki + '/changes') changeRequests.push(request.method())
  }
  page.on('pageerror', pageError)
  page.on('request', submitted)
  try {
    for (const mode of ['ordinary', 'concurrent-refresh'] as const) {
      for (let index = 1; index <= depth; index++) {
        for (const input of ['pointer', 'keyboard'] as const) {
          await expect(probe.trigger).toBeEnabled()
          await expect(probe.form).toHaveCount(0)
          const attempt = `${mode}-${input}-${index}`
          const readTrace = await probe.trigger.evaluateHandle((trigger, names) => {
            function geometry() {
              const { x, y, width, height } = trigger.getBoundingClientRect()
              return { x, y, width, height, scrollX, scrollY, connected: trigger.isConnected }
            }
            const start = geometry()
            const recorded: { type: string; target: string; intended: boolean; trusted: boolean; timestamp: number
              point: { x: number; y: number } | null; hit: string; trigger: ReturnType<typeof geometry> }[] = []
            let activation: number | null = null
            function trace(event: Event) {
              const target = event.target instanceof Element ? event.target : null
              const intended = !!target && trigger.contains(target)
              if (intended && event.isTrusted && (event.type === 'click' || event.type === 'keydown')) activation ??= performance.now()
              const point = event instanceof MouseEvent ? { x: event.clientX, y: event.clientY } : null
              recorded.push({ type: event.type, target: target?.closest('button')?.textContent?.trim() ?? target?.tagName ?? '',
                intended, trusted: event.isTrusted, timestamp: performance.timeOrigin + performance.now(), point,
                hit: target?.getAttribute('class') ?? '', trigger: geometry() })
            }
            for (const name of names) document.addEventListener(name, trace, true)
            return { finish() {
              for (const name of names) document.removeEventListener(name, trace, true)
              return { events: recorded, geometry: { start, finish: geometry() }, millisecondsFromActivation: activation === null ? null : performance.now() - activation,
                focus: document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.tagName ?? '' }
            } }
          }, events)
          let measuring = true
          const refreshWindows: { start: number; end: number }[] = []
          async function refresh() {
            for (let batch = 0; batch < 8 && measuring; batch++) {
              const start = Date.now()
              const response = await page.request.get(refreshRoute)
              refreshWindows.push({ start, end: Date.now() })
              expect(response.ok()).toBeTruthy()
              expect((await response.json()).edit_counter).toBe(edit)
            }
          }
          const requests = mode === 'concurrent-refresh' ? Promise.all([refresh(), refresh(), refresh()]) : undefined
          let error: string | undefined
          let secondOpened: boolean | undefined
          const begin = performance.now()
          let readyAt: number | null = null
          try {
            await activate(probe.trigger, input)
            await probe.usable.waitFor({ state: 'visible', timeout: 3500 })
            await expect(probe.usable).toBeEnabled({ timeout: 1000 })
            readyAt = performance.now()
            await expect(probe.form).toHaveCount(1)
            await probe.verify()
          } catch (failure) {
            error = String(failure)
            failed.push(attempt)
            await page.screenshot({ path: info.outputPath(`${probe.label}-${attempt}-first-failure.png`) })
          }
          measuring = false
          const trace = await readTrace.evaluate(read => read.finish())
          await readTrace.dispose()
          if (error && await probe.trigger.isVisible() && await probe.form.count() === 0) {
            try {
              await activate(probe.trigger, input)
              await probe.usable.waitFor({ state: 'visible', timeout: 3500 })
              secondOpened = true
            } catch { secondOpened = false }
          }
          await requests
          const focusExpected = trace.focus === 'Wiki content'
          const trusted = trace.events.filter(event => event.type === (input === 'pointer' ? 'click' : 'keydown') && event.intended && event.trusted)
          const refreshOverlapped = trusted.length > 0 && refreshWindows.some(window => window.start <= trusted[0].timestamp && trusted[0].timestamp <= window.end)
          if (!error && (!focusExpected || trusted.length !== 1 || mode === 'concurrent-refresh' && !refreshOverlapped)) failed.push(attempt)
          samples.push({ attempt, input, mode, edit, firstUsable: readyAt !== null, elapsedMs: readyAt === null ? null : readyAt - begin,
            refreshRoute: mode === 'concurrent-refresh' ? refreshRoute : null, refreshWindows, refreshOverlapped,
            trustedActivation: trusted.length, focusExpected, secondOpened, error, ...trace })
          if (await probe.form.count() === 1) {
            await probe.form.getByRole('button', { name: 'Cancel', exact: true }).click()
            await expect(probe.form).toHaveCount(0)
          }
        }
      }
    }
    const reopened = await page.request.get(wiki)
    expect((await reopened.json()).edit_counter).toBe(edit)
  } finally {
    page.off('pageerror', pageError)
    page.off('request', submitted)
    await mkdir(info.outputDir, { recursive: true })
    const path = info.outputPath(`${probe.label}-first-activations.json`)
    await writeFile(path, JSON.stringify({ edit, samples, failed, errors, changeRequests }, null, 2))
    await info.attach(`${probe.label}-first-activations.json`, {
      contentType: 'application/json', path,
    })
  }
  expect({ failed, errors, changeRequests }).toEqual({ failed: [], errors: [], changeRequests: [] })
}
