import assert from 'node:assert/strict'
import { appendFile, mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium } from '../../../frontend/web/node_modules/playwright-core/index.mjs'

const production = 'https://govbiz.vercel.app'
const screens = [
  { name: 'home', path: '/', controls: ['textarea[aria-label="지원사업 검색어"]'] },
  { name: 'login', path: '/login', controls: ['input[type=email]', 'input[type=password]', 'button[type=submit]'] },
]
const viewports = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
}

// Decode screenshots in a separate blank tab. Never send the previous PNG to the inspected site.
async function compare(browser, before, after, path) {
  const tab = await browser.newPage()
  try {
    const { pixels, png } = await tab.evaluate(async images => {
      const [left, right] = await Promise.all(images.map(async data => {
        const image = new Image()
        image.src = 'data:image/png;base64,' + data
        await image.decode()
        return image
      }))
      if (left.width !== right.width || left.height !== right.height) throw Error('Viewport mismatch')
      const canvas = document.createElement('canvas')
      canvas.width = right.width
      canvas.height = right.height
      const ctx = canvas.getContext('2d', { willReadFrequently: true })
      const read = image => {
        ctx.drawImage(image, 0, 0)
        return ctx.getImageData(0, 0, canvas.width, canvas.height)
      }
      const old = read(left).data
      const result = read(right)
      const data = result.data
      let pixels = 0
      for (let i = 0; i < data.length; i += 4) {
        if (Math.abs(old[i] - data[i]) > 16 || Math.abs(old[i + 1] - data[i + 1]) > 16 ||
            Math.abs(old[i + 2] - data[i + 2]) > 16) {
          pixels++
          data[i] = 220
          data[i + 1] = 0
          data[i + 2] = 80
        } else {
          data[i + 3] = 48
        }
      }
      ctx.putImageData(result, 0, 0)
      return { pixels, png: canvas.toDataURL().split(',')[1] }
    }, [before, after].map(image => image.toString('base64')))
    await writeFile(path, Buffer.from(png, 'base64'))
    return pixels
  } finally {
    await tab.close()
  }
}

async function capture(browser, options, screen, device) {
  const { origin, phase, directory, sha, timeout } = options
  const id = screen.name + '-' + device
  const url = origin + screen.path
  const issues = new Set()
  const context = await browser.newContext({
    viewport: viewports[device], deviceScaleFactor: 1, isMobile: device === 'mobile',
    hasTouch: device === 'mobile', locale: 'ko-KR', timezoneId: 'Asia/Seoul',
    reducedMotion: 'reduce', serviceWorkers: 'block',
  })
  const page = await context.newPage()
  page.setDefaultTimeout(timeout)
  // Fresh anonymous pages only. No sign-in, submission, external redirects or paid AI calls.
  await context.route('**/*', route => {
    const request = route.request()
    if (new URL(request.url()).origin === origin && request.method() === 'GET') return route.continue()
    issues.add('unexpected request')
    return route.abort()
  })
  const session = origin + '/api/v1/auth/me'
  page.on('response', response => {
    const status = response.status()
    if (status === 401 && response.url() === session) return
    if (status >= 400) issues.add('HTTP ' + status)
  })
  page.on('requestfailed', request => {
    issues.add('resource ' + request.resourceType())
  })
  page.on('console', message => {
    if (message.type() !== 'error') return
    if (message.location().url === session && /^Failed to load resource: .*status of 401\b/.test(message.text())) return
    issues.add('console.error')
  })
  page.on('pageerror', () => issues.add('pageerror'))
  let screenshot
  let observedSha = null
  try {
    const response = await page.goto(url, { waitUntil: 'load' })
    if (response?.status() !== 200 || page.url() !== url) {
      issues.add('navigation')
    } else {
      observedSha = await page.locator('meta[name="govbiz-release"]').evaluateAll(tags =>
        tags.length === 1 && /^[0-9a-f]{40}$/.test(tags[0].content) ? tags[0].content : null)
      if (phase === 'after' && observedSha !== sha) issues.add('revision')
      // A visible shell can precede delayed API failures. Settle startup requests before checking controls.
      await page.waitForLoadState('networkidle')
      await page.waitForFunction(() => document.fonts.status === 'loaded')
      try {
        await Promise.all(screen.controls.map(async selector => {
          const control = page.locator(selector)
          await control.waitFor({ state: 'visible' })
          if (!await control.isEnabled() || !await control.evaluate(element =>
            element.checkVisibility({ opacityProperty: true, visibilityProperty: true }))) issues.add('controls')
        }))
      } catch {
        issues.add('controls')
      }
      if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)) issues.add('overflow')
      if (page.url() !== url) issues.add('navigation')
      else screenshot = await page.screenshot({ animations: 'disabled', caret: 'hide' })
    }
  } catch {
    issues.add('page load or capture')
  } finally {
    await context.close()
  }
  if (screenshot) await writeFile(join(directory, phase, id + '.png'), screenshot)
  return { id, observedSha, issues: [...issues], captured: Boolean(screenshot), changedPixels: null, changedPercent: null }
}

export async function checkWeb({ phase, directory, sha, origin = production, timeout = 12000 }) {
  assert.ok(['before', 'after'].includes(phase))
  assert.match(sha, /^[0-9a-f]{40}$/)
  assert.ok(origin === production || /^http:\/\/127\.0\.0\.1:\d+$/.test(origin))
  const channel = process.env.GOVBIZ_BROWSER_CHANNEL
  assert.ok(!channel || channel === 'chrome')
  await mkdir(join(directory, phase), { recursive: true })
  const browser = await chromium.launch({ channel, headless: true })
  try {
    const results = []
    for (const screen of screens) {
      for (const device of Object.keys(viewports)) {
        const options = { phase, directory, sha, origin, timeout }
        const row = await capture(browser, options, screen, device)
        results.push(row)
        if (phase !== 'after' || !row.captured) continue
        const file = row.id + '.png'
        const before = await readFile(join(directory, 'before', file)).catch(error => {
          if (error.code !== 'ENOENT') throw error
        })
        if (!before) continue
        await mkdir(join(directory, 'diff'), { recursive: true })
        const after = await readFile(join(directory, 'after', file))
        row.changedPixels = await compare(browser, before, after, join(directory, 'diff', file))
        const { width, height } = viewports[device]
        row.changedPercent = Number((row.changedPixels * 100 / (width * height)).toFixed(3))
      }
    }
    const report = { phase, origin, targetSha: sha, checkedAt: new Date().toISOString(), browser: browser.version(), results,
      passed: results.every(row => !row.issues.length && row.captured) }
    await writeFile(join(directory, phase, 'report.json'), JSON.stringify(report, null, 2) + '\n')
    return report
  } finally {
    await browser.close()
  }
}

if (import.meta.main) {
  const [, , phase, directory] = process.argv
  const report = await checkWeb({ phase, directory, sha: process.env.SOURCE_SHA })
  const summary = ['### GovBiz 웹 화면 검사 · ' + phase, '', '| 화면 | 오류 | 변경 픽셀 비율 |', '|---|---|---|']
  for (const row of report.results) {
    const change = row.changedPercent === null ? (phase === 'before' ? '—' : '비교 불가') : row.changedPercent + '%'
    summary.push('| ' + row.id + ' | ' + (row.issues.join(', ') || '없음') + ' | ' + change + ' |')
  }
  if (phase === 'after' && report.results.some(row => row.changedPixels === null)) {
    console.log('::warning::전후 화면 중 캡처가 없는 항목은 비교하지 못했습니다.')
  }
  if (!report.passed) {
    if (phase === 'before') console.log('::warning::기존 화면에서 이상을 발견했습니다. 전환 후 별도로 검증합니다.')
    else {
      console.log('::error::운영 전환 후 브라우저 검사 실패. 현재 운영 버전과 web-browser 결과를 확인하세요.')
      process.exitCode = 1
    }
  }
  console.log(summary.join('\n'))
  if (process.env.GITHUB_STEP_SUMMARY) await appendFile(process.env.GITHUB_STEP_SUMMARY, summary.join('\n') + '\n')
}
